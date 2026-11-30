"""本機 DEMO_MODE：不需 SSO、只綁 loopback，且 CSRF／Origin 檢查不變。"""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/fdc'))
sys.path.insert(0, str(ROOT / 'tests'))
from equipment_monitor import FakeMes
from monitor import Monitor, check_demo_bind
from web import create_app

ORIGIN = 'http://127.0.0.1:8082'


class DemoModeTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.mes = FakeMes()
        self.monitor = Monitor(str(Path(self.temp.name)/'monitor.sqlite'), self.mes, lambda: 1000.0)
        self.addCleanup(self.monitor.close)

    def app(self, **config):
        with patch.dict(os.environ, {}, clear=True):
            return create_app(self.monitor, {'DEMO_MODE': True, 'SESSION_DIRECTORY': self.temp.name+'/sessions',
                                             'TESTING': True, **config})

    def test_bind_restricted_to_loopback(self):
        demo = {'DEMO_MODE': '1'}
        check_demo_bind('127.0.0.1', demo)
        check_demo_bind('0.0.0.0', {**demo, 'DEMO_CONTAINER': '1'})
        for host, extra in [('0.0.0.0', {}), ('192.168.1.20', {}), ('::', {}), ('localhost', {}),
                            ('192.168.1.20', {'DEMO_CONTAINER': '1'})]:
            with self.subTest(host=host, extra=extra), self.assertRaises(ValueError):
                check_demo_bind(host, {**demo, **extra})
        # 未開 DEMO_MODE 時不限制綁定位址（由既有 SSO 保護）。
        check_demo_bind('0.0.0.0', {})

    def test_non_loopback_origin_and_sso_page_are_rejected(self):
        for origin in ('https://array.example.test', 'http://192.168.1.20:8082'):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                self.app(APP_ORIGIN=origin)
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError):
            create_app(None, {'DEMO_MODE': True, 'SESSION_DIRECTORY': self.temp.name+'/sso'})

    def test_demo_session_without_sso_and_demo_actor(self):
        with self.assertLogs('array.sso', level='INFO') as captured:
            app = self.app()
        self.assertIn('startup.demo_mode', '\n'.join(captured.output))
        self.assertNotIn('oidc_login', app.view_functions)
        client = app.test_client()
        self.assertEqual(client.get('/', base_url=ORIGIN).status_code, 200)
        alias = client.get('/', base_url='http://localhost:8082')
        self.assertEqual(alias.headers['Location'], ORIGIN+'/')
        self.assertEqual(client.get('/login', base_url=ORIGIN).headers['Location'], ORIGIN+'/')
        session = client.get('/api/auth/session', base_url=ORIGIN).get_json()
        self.assertTrue(session['demoMode'])
        self.assertEqual(session['user']['sub'], 'demo-operator')
        headers = {'Origin': ORIGIN, 'X-CSRF-Token': session['csrfToken']}
        result = client.post('/api/commands/new', json={}, headers=headers, base_url=ORIGIN)
        self.assertEqual(result.status_code, 200)
        created = next(fields for path, fields in self.mes.calls if path == '/lots')
        self.assertEqual(created['actor'], 'demo-operator')
        operator = [e for e in result.get_json()['events'] if e['kind'] == 'OPERATOR_COMMAND']
        self.assertEqual(operator[0]['actor'], 'demo-operator')

    def test_csrf_and_origin_checks_still_apply(self):
        client = self.app().test_client()
        token = client.get('/api/auth/session', base_url=ORIGIN).get_json()['csrfToken']
        for headers, error in [({'Origin': ORIGIN}, 'csrf_failed'),
                               ({'Origin': ORIGIN, 'X-CSRF-Token': 'wrong'}, 'csrf_failed'),
                               ({'Origin': 'http://evil.test', 'X-CSRF-Token': token}, 'origin_not_allowed'),
                               ({'X-CSRF-Token': token}, 'origin_not_allowed')]:
            with self.subTest(headers=headers):
                result = client.post('/api/commands/new', json={}, headers=headers, base_url=ORIGIN)
                self.assertEqual(result.status_code, 403)
                self.assertEqual(result.get_json()['error'], error)
        self.assertEqual(self.mes.calls, [])

    def test_without_demo_mode_sso_protection_is_unchanged(self):
        with patch.dict(os.environ, {'DEMO_MODE': ''}, clear=True), self.assertRaises(ValueError):
            create_app(self.monitor, {'APP_ORIGIN': ORIGIN, 'ALLOW_INSECURE_LOCAL': True,
                                      'SESSION_DIRECTORY': self.temp.name+'/no-client'})
        from sso import Provider
        provider = Provider()
        self.addCleanup(provider.close)
        with patch.dict(os.environ, {}, clear=True):
            app = create_app(self.monitor, {'APP_ORIGIN': ORIGIN, 'SSO_ISSUER': provider.issuer,
                'SSO_CLIENT_ID': 'array', 'SSO_CLIENT_SECRET': provider.client_secret, 'ALLOW_INSECURE_LOCAL': True,
                'SESSION_DIRECTORY': self.temp.name+'/sso-sessions', 'TESTING': True})
        client = app.test_client()
        self.assertIn('oidc_login', app.view_functions)
        self.assertEqual(client.get('/', base_url=ORIGIN).headers['Location'], '/login')
        self.assertEqual(client.get('/api/state', base_url=ORIGIN).status_code, 401)
        self.assertEqual(client.get('/api/auth/session', base_url=ORIGIN).status_code, 401)
        self.assertEqual(self.mes.calls, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
