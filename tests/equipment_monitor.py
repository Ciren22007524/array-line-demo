"""Deterministic domain, persistence and HTTP tests; no network or production data."""

from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/fdc'))
from monitor import Conflict, Monitor
from web import create_app
from rules import DEFAULT_LIMITS, limits, measurement


class FakeMes:
    def __init__(self):
        self.lots = {}
        self.calls = []
        self.offline = False
        self.fail_after_hold = False

    def request(self, path, fields=None):
        if self.offline:
            raise OSError('offline')
        self.calls.append((path, fields))
        if path == '/lots':
            self.lots[fields['lotId']] = {'status': 'ACTIVE'}
            return 201, deepcopy(self.lots[fields['lotId']])
        lot_id = path.split('/')[2]
        if lot_id not in self.lots:
            return 404, {}
        lot = self.lots[lot_id]
        if fields:
            action = path.split('/')[-1]
            lot['status'] = {'hold': 'HELD', 'release': 'ACTIVE', 'pass': 'COMPLETED'}[action]
            if action == 'hold' and self.fail_after_hold:
                self.fail_after_hold = False
                raise OSError('response lost after commit')
        return 200, deepcopy(lot)


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1000.0
        self.mes = FakeMes()
        self.path = str(Path(self.temp.name) / 'monitor.sqlite')
        self.monitor = Monitor(self.path, self.mes, lambda: self.now)
        self.addCleanup(lambda: self.monitor.close())
        self.monitor.command('new', {})

    def tick(self, count=1):
        for _ in range(count):
            self.now += 2
            self.monitor.pulse()

    def command(self, name, **payload):
        return self.monitor.command(name, payload)

    def test_normal_sensor_edges_positions_and_mes_completion(self):
        self.command('start')
        self.tick()
        self.assertEqual(self.monitor.state['run']['wafers'][0]['position'], 0)
        self.tick()
        self.assertEqual(self.monitor.state['run']['wafers'][0]['position'], 1)
        self.tick(22)
        self.assertTrue(all(w['completed'] for w in self.monitor.state['run']['wafers']))
        self.assertEqual(self.monitor.state['mes']['actual'], 'COMPLETED')
        events = self.monitor.snapshot()['events']
        self.assertEqual(sum(e['kind'] == 'MEASUREMENT' for e in events), 3)
        sensor_edges = [e for e in events if e['kind'] == 'SENSOR']
        self.assertEqual(len(sensor_edges), 36)
        self.assertFalse(self.monitor.state['alarms'])

    def test_jam_stays_at_sensor_and_holds_only_once(self):
        self.command('fault', type='jam')
        self.command('start')
        self.tick(15)
        run = self.monitor.state['run']
        self.assertFalse(run['running'])
        self.assertEqual(run['wafers'][0]['position'], 4)
        self.assertEqual(self.monitor.state['mes']['actual'], 'HELD')
        self.assertTrue(all(isinstance(e['id'], int) for e in self.monitor.snapshot()['events']))
        self.tick(6)
        self.assertEqual(sum(path.endswith('/hold') for path, _ in self.mes.calls), 1)
        self.assertEqual(len([a for a in self.monitor.state['alarms'] if a['code'] == 'DWELL_TIMEOUT']), 1)

    def test_disconnect_preserves_last_position_and_causes_stale_hold(self):
        self.command('start')
        self.tick(2)
        before = deepcopy(self.monitor.state['run']['wafers'])
        last_seen = self.monitor.state['run']['lastSeen']
        self.command('fault', type='disconnect')
        self.tick(5)
        self.assertEqual(self.monitor.state['run']['wafers'], before)
        self.assertEqual(self.monitor.state['run']['lastSeen'], last_seen)
        self.assertEqual(self.monitor.state['alarms'][0]['code'], 'SENSOR_STALE')
        self.assertEqual(self.monitor.state['mes']['actual'], 'HELD')

    def test_out_of_range_holds_until_manual_release(self):
        self.command('fault', type='measurement')
        self.command('start')
        self.tick(8)
        self.assertEqual(self.monitor.state['mes']['actual'], 'HELD')
        with self.assertRaises(Conflict):
            self.command('start')
        with self.assertRaises(Conflict):
            self.command('release', reason='not cleared')
        self.command('fault', type='clear')
        with self.assertRaises(ValueError):
            self.command('release', reason='')
        self.command('release', reason='展示檢查正常，可繼續')
        self.assertEqual(self.monitor.state['mes']['actual'], 'ACTIVE')
        self.assertFalse(self.monitor.state['run']['running'])
        self.assertTrue(all(a['resolvedAt'] for a in self.monitor.state['alarms']))
        self.command('start')
        self.tick(20)
        self.assertEqual(self.monitor.state['mes']['actual'], 'COMPLETED')

    def test_limits_are_inclusive_and_invalid_limits_are_rejected(self):
        self.assertFalse(measurement(20, DEFAULT_LIMITS))
        self.assertFalse(measurement(30, DEFAULT_LIMITS))
        self.assertTrue(measurement(30.1, DEFAULT_LIMITS))
        for patch in ({'lower': 31}, {'upper': float('nan')}, {'dwellSeconds': 0}, {'staleSeconds': True}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                limits(dict(DEFAULT_LIMITS, **patch))
        self.command('settings', **dict(DEFAULT_LIMITS, upper=45))
        self.command('fault', type='measurement')
        self.command('start')
        self.tick(24)
        self.assertFalse(self.monitor.state['alarms'])

    def test_lost_hold_response_retries_by_read_without_duplicate_hold(self):
        self.mes.fail_after_hold = True
        self.command('fault', type='measurement')
        self.command('start')
        self.tick(7)
        self.assertIsNotNone(self.monitor.state['mes']['error'])
        self.tick()
        self.assertEqual(self.monitor.state['mes']['actual'], 'HELD')
        self.assertIsNone(self.monitor.state['mes']['error'])
        self.assertEqual(sum(path.endswith('/hold') for path, _ in self.mes.calls), 1)

    def test_pending_hold_persists_across_restart_and_mes_outage(self):
        self.command('fault', type='measurement')
        self.command('start')
        self.mes.offline = True
        # The offline error pauses the simulator; simulate the already persisted sensor alarm.
        self.monitor.alarm('TEST_LIMIT', '展示超限')
        self.monitor.save()
        self.monitor.synchronize()
        self.monitor.save()
        self.monitor.close()
        self.monitor = Monitor(self.path, self.mes, lambda: self.now)
        self.assertFalse(self.monitor.state['run']['running'])
        self.assertEqual(self.monitor.state['mes']['desired'], 'HELD')
        self.mes.offline = False
        self.tick()
        self.assertEqual(self.monitor.state['mes']['actual'], 'HELD')
        self.assertTrue(any(e['kind'] == 'ALARM' for e in self.monitor.snapshot()['events']))

    def test_external_mes_hold_is_never_automatically_released(self):
        self.mes.lots[self.monitor.state['run']['lotId']]['status'] = 'HELD'
        self.tick()
        self.assertEqual(self.monitor.state['mes']['actual'], 'HELD')
        self.assertIsNotNone(self.monitor.state['mes']['error'])
        self.assertFalse(any(path.endswith('/release') for path, _ in self.mes.calls))

    def test_cannot_clear_alarm_with_new_run_or_settings(self):
        self.command('fault', type='measurement')
        self.command('start')
        self.tick(7)
        for name, payload in [('new', {}), ('settings', DEFAULT_LIMITS)]:
            with self.subTest(name=name), self.assertRaises(Conflict):
                self.monitor.command(name, payload)

    def test_pause_does_not_cause_false_dwell_timeout(self):
        self.command('start')
        self.tick()
        self.command('pause')
        self.tick(30)
        self.assertFalse(self.monitor.state['alarms'])
        self.command('start')
        self.tick()
        self.assertFalse(self.monitor.state['alarms'])

    def test_no_duplicate_sensor_occupancy_and_no_repeated_completion(self):
        self.command('start')
        for _ in range(26):
            self.tick()
            occupied = [w['position'] for w in self.monitor.state['run']['wafers']
                        if 0 <= w['position'] < 12]
            self.assertEqual(len(occupied), len(set(occupied)))
        self.assertEqual(sum(path.endswith('/pass') for path, _ in self.mes.calls), 1)

    def test_http_serves_ui_rejects_cross_origin_and_bad_payload(self):
        import time
        base = 'https://array.example.test'
        app = create_app(self.monitor, {'APP_ORIGIN':base, 'OAUTH2_AUTHORIZATION_URL':'https://auth.example.test/auth',
            'OAUTH2_TOKEN_URL':'https://auth.example.test/token', 'OAUTH2_USERINFO_URL':'https://auth.example.test/user',
            'OAUTH2_REDIRECT_URI':base+'/auth/callback', 'OAUTH2_SCOPES':'email profile',
            'SSO_CLIENT_ID':'test', 'SSO_CLIENT_SECRET':'test-secret',
            'SESSION_DIRECTORY':str(Path(self.temp.name)/'sessions'), 'TESTING':True})
        client = app.test_client()
        with client.session_transaction() as saved:
            saved.update(user={'sub':'test-operator'}, csrfToken='test-csrf', expiresAt=time.time()+300)
            saved['tokenGrant'] = app.extensions['token_lifecycle'].prefix+'test'
            app.extensions['token_lifecycle'].store.set(saved['tokenGrant'], {'access_token':'backend-only', 'token_type':'Bearer', 'expires_at':time.time()+900}, 300)
        response = client.get('/')
        self.assertIn('流片監控', response.text)
        self.assertIn("frame-ancestors 'none'", response.headers['Content-Security-Policy'])
        response.close()
        self.assertEqual(client.get('/api/state').json['mode'], 'SIMULATION')
        for data, headers, expected in [
            (b'{}', {'Content-Type':'application/json', 'Origin':'http://evil.test'}, 403),
            (b'{}', {'Content-Type':'text/plain', 'Origin':base, 'X-CSRF-Token':'test-csrf'}, 415),
            (b'[]', {'Content-Type':'application/json', 'Origin':base, 'X-CSRF-Token':'test-csrf'}, 400),
        ]:
            with self.subTest(expected=expected):
                self.assertEqual(client.post('/api/commands/start', data=data, headers=headers).status_code, expected)

    def test_database_integrity(self):
        self.command('start')
        self.tick(25)
        self.assertEqual(self.monitor.db.execute('PRAGMA integrity_check').fetchall(), [('ok',)])


if __name__ == '__main__':
    unittest.main(verbosity=2)
