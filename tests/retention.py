"""資料保留期限：monitor 事件與設備狀態、缺陷檢查紀錄、已結案追蹤案件；設定檢查。"""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/fdc'))
sys.path.insert(0, str(ROOT / 'services/defect-inspection'))
sys.path.insert(0, str(ROOT / 'services/follow-up'))
sys.path.insert(0, str(ROOT / 'tests'))
from equipment_monitor import FakeMes
from monitor import Monitor
import defects  # 載入時把 services/common 加進 sys.path
import followup
from service import iso_cutoff, retention_days

DAY = 86400


class MonitorRetentionTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1_000_000.0

    def open(self, days):
        monitor = Monitor(str(Path(self.temp.name) / 'monitor.sqlite'), FakeMes(), lambda: self.now, retention_days=days)
        self.addCleanup(monitor.close)
        return monitor

    def test_old_events_and_states_are_removed_but_the_anchor_state_is_kept(self):
        monitor = self.open(7)
        monitor.command('new', {}, actor='usr_a')
        monitor.command('start', {}, actor='usr_a')
        for _ in range(3):
            self.now += 2
            monitor.pulse()
        old_events = monitor.db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
        self.now += 8 * DAY
        monitor.command('fault', {'type': 'jam'}, actor='usr_a')  # 切點之後的新事件與狀態
        self.now += 2
        monitor.pulse()  # 距上次清除超過一小時，pulse 自動清除
        events = monitor.snapshot()['events']
        pruned = next(e for e in events if e['kind'] == 'RETENTION_PRUNED')
        self.assertEqual((pruned['days'], pruned['events']), (7, old_events))
        kinds = [e['kind'] for e in events]
        self.assertNotIn('RUN_CREATED', kinds)
        rows = monitor.db.execute('SELECT state, started_at FROM equipment_states ORDER BY id').fetchall()
        self.assertLessEqual(rows[0][1], self.now - 7 * DAY)  # 跨越切點的那一筆仍在
        self.assertEqual(rows[-1][0], 'UNSCHEDULED_DOWN')
        self.assertEqual(monitor.prune(force=True), {'events': 0, 'equipmentStates': 0})

    def test_pulse_prunes_at_most_hourly_and_zero_keeps_everything(self):
        monitor = self.open(1)
        monitor.command('new', {}, actor='usr_a')
        self.now += 2 * DAY
        monitor.pulse()
        self.assertIn('RETENTION_PRUNED', [e['kind'] for e in monitor.snapshot()['events']])
        first = monitor.pruned_at
        self.now += 60
        monitor.pulse()
        self.assertEqual(monitor.pruned_at, first)
        keep = Monitor(str(Path(self.temp.name) / 'keep.sqlite'), FakeMes(), lambda: self.now, retention_days=0)
        self.addCleanup(keep.close)
        keep.command('new', {}, actor='usr_a')
        self.now += 400 * DAY
        self.assertIsNone(keep.prune(force=True))


class ServiceRetentionTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def test_defect_inspections_older_than_cutoff_are_removed_in_batches(self):
        store = defects.Store(str(Path(self.temp.name) / 'defects.sqlite'))
        self.addCleanup(store.db.close)
        for index, received in enumerate(('2026-01-01T00:00:00.000Z', '2026-01-02T00:00:00.000Z', '2026-12-01T00:00:00.000Z')):
            store.db.execute('INSERT INTO inspections(inspection_id,equipment_id,lot_id,wafer_id,inspected_at,received_at,defects) '
                             'VALUES(?,?,?,?,?,?,?)', (f'i{index}', 'EQ', 'L', f'W{index}', received, received, '[]'))
        self.assertEqual(store.prune('2026-06-01T00:00:00.000Z', limit=1), 1)
        self.assertEqual(store.prune('2026-06-01T00:00:00.000Z'), 1)
        self.assertEqual([r[0] for r in store.db.execute('SELECT inspection_id FROM inspections')], ['i2'])

    def test_only_old_closed_follow_up_cases_are_removed(self):
        store = followup.Store(str(Path(self.temp.name) / 'follow-up.sqlite'))
        self.addCleanup(store.close)
        for case_id, status, updated in (('c1', 'CLOSED', '2026-01-01T00:00:00.000Z'), ('c2', 'ESCALATED', '2026-01-01T00:00:00.000Z'),
                                         ('c3', 'MONITORING', '2026-01-01T00:00:00.000Z'), ('c4', 'CLOSED', '2026-12-01T00:00:00.000Z')):
            store.db.execute(f'INSERT INTO cases({store.COLUMNS}) VALUES(?,?,?,?,?,?,?)',
                             (case_id, 'L', 'RELEASE', status, updated, updated, '{}'))
        self.assertEqual(store.prune('2026-06-01T00:00:00.000Z'), 1)
        self.assertEqual([r[0] for r in store.db.execute('SELECT case_id FROM cases ORDER BY seq')], ['c2', 'c3', 'c4'])

    def test_settings_and_cutoff_format(self):
        from datetime import datetime, timezone
        self.assertEqual(iso_cutoff(1, datetime(2026, 12, 22, tzinfo=timezone.utc)), '2026-12-21T00:00:00.000Z')
        self.assertEqual(followup.utc_now()[-1], 'Z')
        self.assertEqual(len(iso_cutoff(1)), len(followup.utc_now()))
        with patch.dict(os.environ, {'X_DAYS': '0'}):
            self.assertEqual(retention_days('X_DAYS', 30), 0)
        for bad in ('-1', '3651', 'ten'):
            with patch.dict(os.environ, {'X_DAYS': bad}), self.assertRaises(SystemExit):
                retention_days('X_DAYS', 30)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('X_DAYS', None)
            self.assertEqual(retention_days('X_DAYS', 30), 30)


if __name__ == '__main__':
    unittest.main()
