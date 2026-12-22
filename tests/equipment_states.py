"""設備狀態履歷：狀態分類、視窗內時間與 MTBF／MTTR 計算、monitor 記錄轉換與舊版資料庫升級。"""

from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/fdc'))
sys.path.insert(0, str(ROOT / 'tests'))
from equipment_state import classify, summarize
from equipment_monitor import FakeMes
from monitor import Monitor


def state(run=None, alarms=(), mes='ACTIVE', equipment=None):
    return {'run': run, 'alarms': list(alarms), 'mes': {'actual': mes}, 'equipment': equipment or {}}


class ClassifyTest(unittest.TestCase):
    def test_order_of_precedence(self):
        running = {'connected': True, 'running': True, 'lotId': 'L1', 'fault': None}
        alarm = {'message': '展示溫度超出設定上下限', 'resolvedAt': None}
        self.assertEqual(classify(state()), ('STANDBY', '待機'))
        self.assertEqual(classify(state(running)), ('PRODUCTIVE', '加工 L1'))
        self.assertEqual(classify(state(running, [alarm]))[0], 'ENGINEERING')
        self.assertEqual(classify(state(running, [dict(alarm, resolvedAt=1)], mes='HELD')), ('ENGINEERING', 'MES hold 待 release'))
        self.assertEqual(classify(state(dict(running, connected=False), [alarm])), ('UNSCHEDULED_DOWN', '通訊中斷'))
        self.assertEqual(classify(state(running, equipment={'processState': 'ALARM'})), ('UNSCHEDULED_DOWN', '機台警報'))
        self.assertEqual(classify(state(dict(running, fault='jam', running=False))), ('UNSCHEDULED_DOWN', '機台卡片'))


class SummarizeTest(unittest.TestCase):
    def test_window_clipping_and_reliability_metrics(self):
        rows = [('STANDBY', '待機', 0), ('PRODUCTIVE', 'L1', 100), ('UNSCHEDULED_DOWN', '機台卡片', 400),
                ('ENGINEERING', '待複判', 460), ('PRODUCTIVE', 'L1', 500), ('UNSCHEDULED_DOWN', '通訊中斷', 800),
                ('PRODUCTIVE', 'L1', 840)]
        result = summarize(rows, now=1000, window=950)  # 視窗從 50 開始
        self.assertEqual(result['seconds'], {'STANDBY': 50, 'PRODUCTIVE': 760, 'ENGINEERING': 40, 'UNSCHEDULED_DOWN': 100})
        self.assertEqual((result['failures'], result['mtbfSeconds'], result['mttrSeconds']), (2, 380, 50))
        self.assertAlmostEqual(result['availability'], 1 - 100 / 950, places=4)
        self.assertEqual(result['segments'][0], {'state': 'STANDBY', 'reason': '待機', 'from': 50, 'to': 100})
        self.assertEqual(result['segments'][-1]['to'], 1000)

    def test_down_that_started_before_the_window_is_not_counted_as_a_failure(self):
        result = summarize([('UNSCHEDULED_DOWN', 'x', 0), ('PRODUCTIVE', 'L', 200)], now=400, window=300)
        self.assertEqual((result['failures'], result['mtbfSeconds'], result['seconds']['UNSCHEDULED_DOWN']), (0, None, 100))

    def test_empty(self):
        result = summarize([], now=10, window=60)
        self.assertEqual((result['availability'], result['observedSeconds'], result['segments']), (None, 0, []))


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / 'monitor.sqlite')
        self.now = 1000.0
        self.monitor = Monitor(self.path, FakeMes(), lambda: self.now)

    def tick(self, count=1):
        for _ in range(count):
            self.now += 2
            self.monitor.pulse()

    def test_transitions_are_recorded_and_summarized(self):
        self.monitor.command('new', {}, actor='usr_a')
        self.monitor.command('start', {}, actor='usr_a')
        self.tick(3)
        self.assertEqual(self.monitor.snapshot()['equipmentState']['state'], 'PRODUCTIVE')
        self.monitor.command('fault', {'type': 'jam'}, actor='usr_a')
        self.tick(5)
        self.assertEqual(self.monitor.snapshot()['equipmentState']['state'], 'UNSCHEDULED_DOWN')
        self.monitor.command('fault', {'type': 'clear'}, actor='usr_a')
        self.tick()
        snapshot = self.monitor.snapshot()
        states = [s['state'] for s in snapshot['equipmentStates']['segments']]
        self.assertEqual(states[:2], ['PRODUCTIVE', 'UNSCHEDULED_DOWN'])  # 開始前的 STANDBY 長度為 0，不成片段
        self.assertNotEqual(states[-1], 'UNSCHEDULED_DOWN')
        summary = snapshot['equipmentStates']
        self.assertEqual(summary['failures'], 1)
        self.assertGreater(summary['mttrSeconds'], 0)
        self.assertIn('EQUIPMENT_STATE', [e['kind'] for e in snapshot['events']])
        rows = self.monitor.db.execute('SELECT COUNT(*) FROM equipment_states').fetchone()[0]
        self.tick(3)
        self.assertLessEqual(self.monitor.db.execute('SELECT COUNT(*) FROM equipment_states').fetchone()[0], rows + 1)
        self.monitor.close()

    def test_version_2_database_is_upgraded(self):
        self.monitor.close()
        db = sqlite3.connect(self.path)
        db.execute('DROP TABLE equipment_states')
        db.execute('PRAGMA user_version=2')
        db.commit()
        db.close()
        reopened = Monitor(self.path, FakeMes(), lambda: self.now)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.db.execute('PRAGMA user_version').fetchone()[0], 3)
        self.now += 10
        self.assertEqual(reopened.snapshot()['equipmentStates']['segments'][-1]['state'], 'STANDBY')


if __name__ == '__main__':
    unittest.main()
