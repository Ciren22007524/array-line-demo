"""EQUIPMENT_SOURCE=eap：以 EAP 事件推進 monitor，FDC 規則與 MES 同步與模擬器模式相同。"""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/fdc'))
sys.path.insert(0, str(ROOT / 'simulator'))
sys.path.insert(0, str(ROOT / 'tests'))
from eap_source import EapEventSource
from equipment import advance, new_run
from equipment_monitor import FakeMes
from monitor import Conflict, Monitor

EQUIPMENT = 'ARRAY-DEMO-01'


class FakeHttp:
    """EAP 指令 HTTP／機台控制介面的替身：記錄呼叫並依序回覆。"""
    def __init__(self):
        self.calls = []
        self.replies = {}

    def post(self, path, body):
        self.calls.append((path, body))
        queue = self.replies.get(path)
        return queue.pop(0) if queue else (200, {'ok': True, 'hcack': 0})

    def call(self, method, path, body=None):
        if method == 'POST':
            return self.post(path, body)
        self.calls.append((path, None))
        queue = self.replies.get(path)
        return queue.pop(0) if queue else (200, {})


class EapSourceTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1000.0
        self.mes = FakeMes()
        self.source = EapEventSource(EQUIPMENT)
        self.eap, self.control = FakeHttp(), FakeHttp()
        self.monitor = Monitor(str(Path(self.temp.name) / 'monitor.sqlite'), self.mes, lambda: self.now,
                               source=self.source, eap=self.eap, control=self.control)
        self.addCleanup(self.monitor.close)
        self.epoch, self.seq = 'epoch-a', 0

    def send(self, kind, epoch=None, seq=None, event_id=None, **fields):
        if seq is None:
            self.seq += 1
            seq = self.seq
        payload = {'eventId': event_id or str(uuid4()), 'epoch': epoch or self.epoch, 'seq': seq,
                   'equipmentId': EQUIPMENT, 'kind': kind, 'receivedAt': '2026-11-30T00:00:00.000Z', **fields}
        self.source.submit(self.source.events_topic, json.dumps(payload).encode())
        return payload

    def pulse(self, seconds=2):
        self.now += seconds
        self.monitor.pulse()
        return self.monitor.snapshot()

    def start(self):
        self.monitor.command('new', {}, actor='usr_test')
        self.monitor.command('start', {}, actor='usr_test')
        self.lot = self.monitor.snapshot()['run']['lotId']
        self.send('CONNECTION', connected=True)
        self.send('PROCESS_STARTED', lotId=self.lot, ppid='PH-DEMO-A')
        return self.lot

    def replay(self, measurement_value=None, stop_when=None):
        """以 Python 模擬器產生與 C# 機台相同的事件序列（逐 tick）。"""
        run = new_run(self.lot, 0.0)
        for tick in range(1, 40):
            for transition in advance(run, float(tick)):
                self.send('SENSOR', lotId=self.lot, **transition)
                if transition['sensorId'] == 'S04' and transition['edge'] == 'ON':
                    value = measurement_value if measurement_value is not None else 24.0 + run['tick'] % 5 * 0.4
                    self.send('MEASUREMENT', lotId=self.lot, waferId=transition['waferId'], value=value, unit='°C')
            self.send('HEARTBEAT')
            state = self.pulse()
            if stop_when and stop_when(state):
                return state
            if all(w['completed'] for w in run['wafers']):
                self.send('PROCESS_COMPLETED', lotId=self.lot)
                return self.pulse()
        return state

    def test_events_move_wafers_like_the_simulator_and_complete_the_lot(self):
        self.start()
        state = self.replay()
        self.assertEqual(state['mode'], 'EAP')
        self.assertTrue(all(w['completed'] and w['position'] == 12 for w in state['run']['wafers']))
        self.assertEqual(state['mes']['actual'], 'COMPLETED')
        self.assertEqual(state['alarms'], [])
        kinds = [e['kind'] for e in state['events']]
        self.assertIn('RUN_COMPLETE', kinds)
        self.assertIn('MEASUREMENT', kinds)
        self.assertNotIn('EAP_REJECTED', kinds)

    def test_positions_match_python_simulator_tick_by_tick(self):
        self.start()
        run = new_run(self.lot, 0.0)
        for tick in range(1, 12):
            for transition in advance(run, float(tick)):
                self.send('SENSOR', lotId=self.lot, **transition)
            self.send('HEARTBEAT')
            state = self.pulse()
            self.assertEqual([w['position'] for w in state['run']['wafers']], [w['position'] for w in run['wafers']])

    def test_measurement_over_limit_requests_mes_hold(self):
        self.start()
        state = self.replay(measurement_value=38.0, stop_when=lambda s: s['mes']['actual'] == 'HELD')
        self.assertEqual(state['mes']['actual'], 'HELD')
        alarm = state['alarms'][0]
        self.assertEqual(alarm['code'], 'MEASUREMENT_LIMIT')
        self.assertTrue(any(path.endswith('/hold') for path, _ in self.mes.calls))

    def test_completion_waits_for_release_while_held(self):
        self.start()
        state = self.replay(measurement_value=38.0)
        # 機台在 hold 期間仍跑完；monitor 不以完成覆蓋 hold。
        self.assertTrue(all(w['completed'] for w in state['run']['wafers']))
        self.assertEqual(state['mes']['actual'], 'HELD')
        self.monitor.command('release', {'reason': '展示複判'}, actor='usr_test')
        self.send('HEARTBEAT')
        self.pulse()
        self.send('HEARTBEAT')
        state = self.pulse()
        self.assertEqual(state['mes']['actual'], 'COMPLETED')

    def test_duplicate_event_and_regressed_seq_are_ignored(self):
        self.start()
        first = self.send('SENSOR', lotId=self.lot, waferId=f'{self.lot}-01', sensorId='S01', edge='ON')
        self.pulse()
        self.source.submit(self.source.events_topic, json.dumps(first).encode())
        self.send('SENSOR', seq=1, lotId=self.lot, waferId=f'{self.lot}-01', sensorId='S02', edge='ON')
        state = self.pulse()
        self.assertEqual(state['run']['wafers'][0]['position'], 0)
        rejected = [e for e in state['events'] if e['kind'] == 'EAP_REJECTED']
        self.assertEqual({e['reason'] for e in rejected}, {'duplicate', 'seq_regressed'})

    def test_new_epoch_is_accepted_after_eap_restart(self):
        self.start()
        self.send('SENSOR', lotId=self.lot, waferId=f'{self.lot}-01', sensorId='S01', edge='ON')
        self.send('SENSOR', epoch='epoch-b', seq=1, lotId=self.lot, waferId=f'{self.lot}-01', sensorId='S01', edge='OFF')
        state = self.pulse()
        self.assertEqual(state['run']['wafers'][0]['position'], 1)
        self.assertIn('EAP_RESTARTED', [e['kind'] for e in state['events']])

    def test_disconnect_or_offline_leads_to_stale_hold(self):
        for kind, fields in (('CONNECTION', {'connected': False}), ('STATUS', None)):
            with self.subTest(kind=kind):
                self.setUp()
                self.start()
                self.send('HEARTBEAT')
                self.pulse()
                if kind == 'STATUS':
                    self.source.submit(self.source.status_topic, json.dumps({'state': 'OFFLINE', 'epoch': self.epoch}).encode())
                else:
                    self.send(kind, **fields)
                state = self.pulse()
                self.assertFalse(state['run']['connected'])
                state = self.pulse(seconds=10)
                self.assertEqual(state['alarms'][0]['code'], 'SENSOR_STALE')
                self.pulse()
                self.assertEqual(self.monitor.snapshot()['mes']['actual'], 'HELD')

    def test_equipment_alarm_requests_hold(self):
        self.start()
        self.send('HEARTBEAT')
        self.send('ALARM_SET', alid=1, alarmText='WAFER_JAM')
        state = self.pulse()
        self.pulse()
        state = self.monitor.snapshot()
        self.assertEqual(state['alarms'][0]['code'], 'EQUIPMENT_ALARM')
        self.assertIn('WAFER_JAM', state['alarms'][0]['message'])
        self.assertEqual(state['mes']['actual'], 'HELD')

    def test_other_lot_and_invalid_events_are_not_applied(self):
        self.start()
        self.send('SENSOR', lotId='SIM-OTHER', waferId='SIM-OTHER-01', sensorId='S01', edge='ON')
        self.source.submit(self.source.events_topic, b'not json')
        self.source.submit(self.source.events_topic, json.dumps({'kind': 'SENSOR'}).encode())
        state = self.pulse()
        self.assertTrue(all(w['position'] == -1 for w in state['run']['wafers']))
        self.assertEqual({e['reason'] for e in state['events'] if e['kind'] == 'EAP_REJECTED'}, {'invalid_json', 'invalid_event'})

    def test_new_and_start_go_through_eap_with_rms_and_hcack(self):
        self.monitor.command('new', {}, actor='usr_test')
        lot = self.monitor.snapshot()['run']['lotId']
        path, body = self.eap.calls[0]
        self.assertEqual(path, '/lots')
        self.assertEqual(body, {'lotId': lot, 'waferIds': [f'{lot}-01', f'{lot}-02', f'{lot}-03'], 'ppid': 'PH-DEMO-A'})
        self.monitor.command('start', {}, actor='usr_test')
        self.assertEqual(self.eap.calls[-1], ('/commands/start', {'lotId': lot}))
        self.monitor.command('pause', {}, actor='usr_test')
        self.assertEqual(self.eap.calls[-1][0], '/commands/pause')
        self.monitor.command('start', {}, actor='usr_test')
        self.assertEqual(self.eap.calls[-1][0], '/commands/resume')
        # 已在目標狀態（HCACK 5）視為完成；其他 HCACK 回 409 並顯示原因。
        self.eap.replies['/commands/pause'] = [(409, {'error': 'equipment_rejected', 'hcack': 5, 'reason': 'already'}),
                                               (409, {'error': 'equipment_rejected', 'hcack': 2, 'reason': 'cannot perform now'})]
        self.monitor.command('pause', {}, actor='usr_test')
        self.monitor.command('start', {}, actor='usr_test')
        with self.assertRaises(Conflict) as raised:
            self.monitor.command('pause', {}, actor='usr_test')
        self.assertIn('HCACK 2', str(raised.exception))
        self.assertTrue(self.monitor.snapshot()['run']['running'])  # 失敗的指令不改變狀態

    def test_start_waits_until_equipment_finishes_the_previous_lot(self):
        # 上一批出料、MES COMPLETED 後，機台要到下一個 tick 才回到 IDLE；這段期間開工會被機台以 HCACK 5 拒絕。
        previous = self.start()
        self.assertEqual(self.replay()['mes']['actual'], 'COMPLETED')
        self.monitor.command('new', {}, actor='usr_test')
        with self.assertRaises(Conflict) as raised:
            self.monitor.command('start', {}, actor='usr_test')
        self.assertIn(previous, str(raised.exception))
        self.assertNotIn(('/commands/start', {'lotId': self.monitor.snapshot()['run']['lotId']}), self.eap.calls)
        self.assertFalse(self.monitor.snapshot()['run']['running'])

        self.send('PROCESS_STATE', processState='IDLE')
        self.pulse()
        self.monitor.command('start', {}, actor='usr_test')
        self.assertTrue(self.monitor.snapshot()['run']['running'])

    def test_already_executing_counts_as_started_only_for_the_same_lot(self):
        self.monitor.command('new', {}, actor='usr_test')
        lot = self.monitor.snapshot()['run']['lotId']
        busy = (409, {'error': 'equipment_rejected', 'hcack': 5, 'reason': 'already executing'})
        # 機台狀態未知時，HCACK 5 不能當成功：可能是別批還在跑。
        self.eap.replies['/commands/start'] = [busy]
        with self.assertRaises(Conflict) as raised:
            self.monitor.command('start', {}, actor='usr_test')
        self.assertIn('HCACK 5', str(raised.exception))
        self.assertFalse(self.monitor.snapshot()['run'].get('equipmentStarted'))
        # 上次回覆遺失、機台其實已開始這一批：重送收到 HCACK 5 視為完成。
        self.send('PROCESS_STARTED', lotId=lot, ppid='PH-DEMO-A')
        self.pulse()
        self.eap.replies['/commands/start'] = [busy]
        self.monitor.command('start', {}, actor='usr_test')
        self.assertTrue(self.monitor.snapshot()['run']['running'])

    def test_rms_failure_blocks_start_and_requests_hold(self):
        self.monitor.command('new', {}, actor='usr_test')
        self.lot = self.monitor.snapshot()['run']['lotId']
        self.send('CONNECTION', connected=True)
        self.pulse()
        self.eap.replies['/commands/start'] = [(409, {'error': 'rms_failed', 'reason': 'recipe PH-DEMO-A checksum mismatch'})]
        with self.assertRaises(Conflict) as raised:
            self.monitor.command('start', {}, actor='usr_test')
        self.assertIn('RMS', str(raised.exception))
        self.assertFalse(self.monitor.snapshot()['run'].get('equipmentStarted'))
        self.send('RMS_CHECK', lotId=self.lot, ppid='PH-DEMO-A', ok=False, reason='recipe PH-DEMO-A checksum mismatch')
        self.send('HEARTBEAT')
        self.pulse()
        state = self.pulse()
        self.assertEqual(state['alarms'][0]['code'], 'RECIPE_MISMATCH')
        self.assertEqual(state['mes']['actual'], 'HELD')
        # 沒開工就不需要暫停機台。
        self.assertNotIn('/commands/pause', [path for path, _ in self.eap.calls])

    def test_recipe_events_are_recorded_without_touching_the_lot(self):
        self.start()
        self.send('RECIPE', ppid='PH-DEMO-A', action='DOWNLOADED', recipeVersion=1, actor='usr_eng', reason='S7F3 下載 golden v1 到機台')
        state = self.pulse()
        recipe = next(e for e in state['events'] if e['kind'] == 'EAP_RECIPE')
        self.assertEqual((recipe['ppid'], recipe['action'], recipe['version'], recipe['actor']), ('PH-DEMO-A', 'DOWNLOADED', 1, 'usr_eng'))
        self.assertFalse(state['alarms'])

    def test_recipe_routes_proxy_to_the_eap_with_the_signed_in_actor(self):
        from web import create_app
        base = 'http://127.0.0.1:8082'
        app = create_app(self.monitor, {'DEMO_MODE': True, 'SESSION_DIRECTORY': self.temp.name + '/sessions', 'APP_ORIGIN': base})
        client = app.test_client()
        client.get('/', base_url=base).close()
        csrf = client.get('/api/auth/session', base_url=base).get_json()['csrfToken']
        headers = {'Origin': base, 'X-CSRF-Token': csrf}
        self.eap.replies['/recipes'] = [(200, {'recipes': []})]
        self.assertEqual(client.get('/api/recipes', base_url=base).get_json(), {'recipes': []})
        self.eap.replies['/recipes/PH-DEMO-A/download'] = [(409, {'error': 'equipment_rejected', 'reason': 'S7F4 ACKC7=1'})]
        response = client.post('/api/recipes/PH-DEMO-A/download', base_url=base, headers=headers, json={'actor': 'spoofed'})
        self.assertEqual((response.status_code, response.get_json()['error']), (409, 'equipment_rejected'))
        self.assertEqual(self.eap.calls[-1], ('/recipes/PH-DEMO-A/download', {'actor': 'demo-operator'}))
        self.assertEqual(client.post('/api/recipes/PH-DEMO-A/versions/2/approve', base_url=base, headers=headers, json={}).status_code, 200)
        self.assertEqual(self.eap.calls[-1], ('/recipes/PH-DEMO-A/versions/2/approve', {'actor': 'demo-operator'}))
        for path in ('/api/recipes/PH-DEMO-A/delete', '/api/recipes/PH-DEMO-A/versions/2/download', '/api/recipes/PH%20A/upload'):
            self.assertEqual(client.post(path, base_url=base, headers=headers, json={}).status_code, 404, path)
        self.assertEqual(client.post('/api/recipes/PH-DEMO-A/upload', base_url=base, json={}).status_code, 403)

    def test_fdc_hold_pauses_the_equipment(self):
        self.start()
        self.replay(measurement_value=38.0, stop_when=lambda s: s['mes']['actual'] == 'HELD')
        self.assertIn(('/commands/pause', {'lotId': self.lot}), self.eap.calls)
        self.assertIn('EAP_AUTO_PAUSE', [e['kind'] for e in self.monitor.snapshot()['events']])

    def test_faults_are_forwarded_to_the_equipment_control_interface(self):
        self.start()
        self.monitor.command('fault', {'type': 'recipe-tamper'}, actor='usr_test')
        self.assertEqual(self.control.calls[-1], ('/faults', {'type': 'recipe-tamper'}))
        self.assertEqual(self.monitor.snapshot()['run']['fault'], 'recipe-tamper')
        self.monitor.command('fault', {'type': 'clear'}, actor='usr_test')
        self.assertIsNone(self.monitor.snapshot()['run']['fault'])
        with self.assertRaises(ValueError):
            self.monitor.command('fault', {'type': 'meltdown'}, actor='usr_test')
        self.control.replies['/faults'] = [(400, {'error': 'unknown_fault'})]
        with self.assertRaises(Conflict):
            self.monitor.command('fault', {'type': 'jam'}, actor='usr_test')


if __name__ == '__main__':
    unittest.main(verbosity=2)
