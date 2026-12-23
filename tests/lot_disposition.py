"""hold 批次的拆批與重工：monitor 處置邏輯與 MES 呼叫（假 MES）。"""

from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/fdc'))
sys.path.insert(0, str(ROOT / 'tests'))
from equipment_monitor import FakeMes
from monitor import Conflict, Monitor


class DispositionMes(FakeMes):
    """在 FakeMes 上加 split／rework；lose_split 模擬 MES 已拆批但回應遺失。"""

    def __init__(self):
        super().__init__()
        self.lose_split = False

    def request(self, path, fields=None):
        action = path.split('/')[-1]
        if fields and action == 'split':
            self.calls.append((path, fields))
            parent = path.split('/')[2]
            child = fields['childLotId']
            if child in self.lots:
                return 409, {'error': 'lot_exists'}
            self.lots[child] = {'status': 'HELD', 'parentLotId': parent, 'waferIds': fields['waferIds'].split(',')}
            if self.lose_split:
                self.lose_split = False
                raise OSError('response lost after commit')
            return 201, deepcopy(self.lots[child])
        if fields and action == 'rework':
            self.calls.append((path, fields))
            lot = self.lots[path.split('/')[2]]
            if lot['status'] != 'HELD':
                return 409, {'error': 'not_held'}
            lot.update(status='ACTIVE', reworkCount=lot.get('reworkCount', 0) + 1)
            return 200, deepcopy(lot)
        return super().request(path, fields)


class DispositionTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1000.0
        self.mes = DispositionMes()
        self.monitor = Monitor(str(Path(self.temp.name) / 'monitor.sqlite'), self.mes, lambda: self.now)
        self.addCleanup(self.monitor.close)
        self.monitor.command('new', {})

    def tick(self, count=1):
        for _ in range(count):
            self.now += 2
            self.monitor.pulse()

    def command(self, name, **payload):
        return self.monitor.command(name, payload, actor='usr_engineer')

    def call(self, action):
        return next(c for c in reversed(self.mes.calls) if c[0].endswith('/' + action))

    def hold_on_measurement(self):
        self.command('fault', type='measurement')
        self.command('start')
        self.tick(8)
        self.assertEqual(self.monitor.state['mes']['actual'], 'HELD')
        alarm = next(a for a in self.monitor.state['alarms'] if a['code'] == 'MEASUREMENT_LIMIT')
        self.command('fault', type='clear')
        return alarm['waferId']

    def test_split_isolates_the_flagged_wafer_and_the_rest_completes_after_release(self):
        flagged = self.hold_on_measurement()
        lot = self.monitor.state['run']['lotId']
        self.command('split', reason='隔離量測超限片')
        child = lot + '.H1'
        path, fields = self.call('split')
        self.assertEqual((path, fields['childLotId'], fields['waferIds'], fields['actor']),
                         (f'/lots/{lot}/split', child, flagged, 'usr_engineer'))
        run = self.monitor.state['run']
        split = [w for w in run['wafers'] if w.get('splitLot')]
        self.assertEqual([(w['id'], w['splitLot'], w['completed']) for w in split], [(flagged, child, True)])
        self.assertEqual(run['splits'][0]['waferIds'], [flagged])
        self.assertEqual(self.monitor.state['mes']['actual'], 'HELD')  # 母批仍待複判
        event = next(e for e in self.monitor.snapshot()['events'] if e['kind'] == 'LOT_SPLIT')
        self.assertEqual((event['childLotId'], event['waferIds']), (child, [flagged]))
        with self.assertRaises(Conflict):  # 已拆出的片號不再拆
            self.command('split', reason='again')
        self.command('release', reason='其餘片號正常')
        self.command('start')
        self.tick(30)
        self.assertEqual(self.monitor.state['mes']['actual'], 'COMPLETED')
        self.assertEqual(self.mes.lots[child]['status'], 'HELD')

    def test_split_recovers_when_the_mes_response_was_lost(self):
        flagged = self.hold_on_measurement()
        self.mes.lose_split = True
        with self.assertRaises(Conflict):
            self.command('split', reason='隔離')
        self.assertFalse(any(w.get('splitLot') for w in self.monitor.state['run']['wafers']))
        self.command('split', reason='隔離')  # 重送：MES 回 lot_exists，內容相符視為成功
        self.assertEqual([w['id'] for w in self.monitor.state['run']['wafers'] if w.get('splitLot')], [flagged])

    def test_rework_resolves_alarms_and_reruns_the_station(self):
        self.hold_on_measurement()
        lot = self.monitor.state['run']['lotId']
        self.command('rework', reason='重新量測')
        self.assertEqual(self.call('rework')[1]['stationId'], 'DEMO-SENSOR')
        run = self.monitor.state['run']
        self.assertTrue(all(w['position'] == -1 and not w['completed'] for w in run['wafers']))
        self.assertEqual((run['reworkCount'], run['running']), (1, False))
        self.assertFalse([a for a in self.monitor.state['alarms'] if not a['resolvedAt']])
        self.assertEqual(self.monitor.state['mes'], {**self.monitor.state['mes'], 'actual': 'ACTIVE', 'desired': 'ACTIVE'})
        self.command('start')
        self.tick(30)
        self.assertEqual(self.monitor.state['mes']['actual'], 'COMPLETED')
        kinds = [e['kind'] for e in self.monitor.snapshot()['events']]
        self.assertIn('LOT_REWORK', kinds)
        self.assertEqual(self.mes.lots[lot]['reworkCount'], 1)

    def test_preconditions(self):
        with self.assertRaises(Conflict):  # 未 hold
            self.command('rework', reason='r')
        self.hold_on_measurement()
        for name in ('split', 'rework'):
            with self.assertRaises(ValueError):
                self.command(name, reason=' ')
        self.command('fault', type='jam')
        with self.assertRaises(Conflict):  # 故障未解除不可重工
            self.command('rework', reason='r')
        self.monitor.source = object()  # EAP 模式
        with self.assertRaises(Conflict):
            self.command('split', reason='r')

    def test_split_needs_a_wafer_alarm(self):
        self.command('start')
        self.tick(2)
        self.command('fault', type='disconnect')
        self.tick(8)
        self.assertEqual(self.monitor.state['alarms'][0]['code'], 'SENSOR_STALE')
        with self.assertRaises(Conflict):
            self.command('split', reason='r')


if __name__ == '__main__':
    unittest.main()
