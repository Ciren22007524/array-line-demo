"""公開展示 PUBLIC_DEMO：前後分離、免登入、不用 cookie、CORS 白名單、指令限流與閒置重置。"""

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
from monitor import Monitor
from web import RateLimiter, create_app

API = 'https://array-demo-api.example.test'
FRONTEND = 'https://array-demo.example.test'


class PublicDemoTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1000.0
        self.mes = FakeMes()
        self.monitor = Monitor(str(Path(self.temp.name)/'monitor.sqlite'), self.mes, lambda: self.now)
        self.addCleanup(self.monitor.close)

    def app(self, **config):
        with patch.dict(os.environ, {}, clear=True):
            return create_app(self.monitor, {'PUBLIC_DEMO': True, 'APP_ORIGIN': API, 'PUBLIC_DEMO_ORIGINS': FRONTEND,
                                             'SESSION_DIRECTORY': self.temp.name+'/sessions', 'TESTING': True, **config})

    def post(self, client, name, payload=None, origin=FRONTEND, ip='198.51.100.7'):
        headers = {'CF-Connecting-IP': ip}
        if origin:
            headers['Origin'] = origin
        return client.post('/api/commands/'+name, json=payload or {}, headers=headers, base_url=API)

    def test_configuration_is_explicit(self):
        for config in ({'PUBLIC_DEMO_ORIGINS': ''}, {'DEMO_MODE': True}, {'APP_ORIGIN': 'http://array-demo-api.example.test'},
                       {'PUBLIC_DEMO_ORIGINS': 'http://array-demo.example.test'},
                       {'PUBLIC_DEMO_ORIGINS': FRONTEND+'/path'}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                self.app(**config)
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError):
            create_app(None, {'PUBLIC_DEMO': True, 'APP_ORIGIN': API, 'PUBLIC_DEMO_ORIGINS': FRONTEND,
                              'SESSION_DIRECTORY': self.temp.name+'/sso'})

    def test_cross_origin_api_without_login_or_cookies(self):
        with self.assertLogs('array.sso', level='INFO') as captured:
            app = self.app()
        self.assertIn('startup.public_demo', '\n'.join(captured.output))
        self.assertNotIn('oidc_login', app.view_functions)
        client = app.test_client()
        session = client.get('/api/auth/session', headers={'Origin': FRONTEND}, base_url=API)
        self.assertEqual(session.status_code, 200)
        self.assertTrue(session.get_json()['publicDemo'])
        self.assertEqual(session.headers['Access-Control-Allow-Origin'], FRONTEND)
        self.assertNotIn('Access-Control-Allow-Credentials', session.headers)
        state = client.get('/api/state', headers={'Origin': 'https://evil.example.test'}, base_url=API)
        self.assertEqual(state.status_code, 200)
        self.assertNotIn('Access-Control-Allow-Origin', state.headers)
        preflight = client.options('/api/commands/new', headers={'Origin': FRONTEND,
            'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': 'content-type'}, base_url=API)
        self.assertEqual(preflight.status_code, 204)
        self.assertIn('POST', preflight.headers['Access-Control-Allow-Methods'])
        self.assertEqual(client.options('/api/commands/new', headers={'Origin': 'https://evil.example.test'},
                                        base_url=API).status_code, 403)
        created = self.post(client, 'new')
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(next(f for p, f in self.mes.calls if p == '/lots')['actor'], 'public-demo-visitor')
        for response in (session, state, preflight, created, client.get('/', base_url=API)):
            self.assertNotIn('Set-Cookie', response.headers)
        self.assertEqual(client.get('/login', base_url=API).headers['Location'], '/')
        self.assertEqual(client.get('/auth/login', base_url=API).headers['Location'], '/')
        self.assertEqual(client.post('/auth/logout', base_url=API).status_code, 404)
        self.assertIn(b"ARRAY_API_BASE = ''", client.get('/config.js', base_url=API).data)

    def test_commands_require_frontend_origin(self):
        client = self.app().test_client()
        for origin in (None, 'https://evil.example.test', 'null'):
            with self.subTest(origin=origin):
                result = self.post(client, 'new', origin=origin)
                self.assertEqual(result.status_code, 403)
                self.assertEqual(result.get_json()['error'], 'origin_not_allowed')
        self.assertEqual(self.mes.calls, [])
        self.assertEqual(self.post(client, 'new', origin=API).status_code, 200)

    def test_rate_limit_per_client_and_total(self):
        client = self.app(PUBLIC_DEMO_RATE=(3, 5)).test_client()
        statuses = [self.post(client, 'pause').status_code for _ in range(4)]
        self.assertEqual(statuses[:3], [409, 409, 409])
        limited = self.post(client, 'pause')
        self.assertEqual(limited.status_code, 429)
        self.assertGreaterEqual(int(limited.headers['Retry-After']), 1)
        # 另一個來源不受前一個來源影響；全站上限 5 筆（3＋1＋1）後才拒絕。
        self.assertEqual(self.post(client, 'pause', ip='198.51.100.8').status_code, 409)
        self.assertEqual(self.post(client, 'pause', ip='198.51.100.9').status_code, 409)
        self.assertEqual(self.post(client, 'pause', ip='198.51.100.10').status_code, 429)
        clock = [0.0]
        limiter = RateLimiter(2, 10, window=60, clock=lambda: clock[0])
        self.assertEqual([limiter.hit('a'), limiter.hit('a')], [0, 0])
        self.assertGreater(limiter.hit('a'), 0)
        clock[0] = 61
        self.assertEqual(limiter.hit('a'), 0)

    def test_reset_command_and_idle_reset(self):
        client = self.app().test_client()
        self.post(client, 'new')
        self.post(client, 'fault', {'type': 'measurement'})
        self.assertIsNotNone(self.monitor.snapshot()['run'])
        reset = self.post(client, 'reset')
        self.assertEqual(reset.status_code, 200)
        self.assertIsNone(reset.get_json()['run'])
        self.assertIn('DEMO_RESET', [e['kind'] for e in reset.get_json()['events']])
        self.assertEqual(self.post(client, 'new').status_code, 200)
        self.now += 599
        self.assertFalse(self.monitor.reset_if_idle(600))
        self.now += 1
        self.assertTrue(self.monitor.reset_if_idle(600))
        self.assertIsNone(self.monitor.snapshot()['run'])
        self.assertFalse(self.monitor.reset_if_idle(600))

    def test_reset_is_not_available_outside_public_demo(self):
        with patch.dict(os.environ, {}, clear=True):
            app = create_app(self.monitor, {'DEMO_MODE': True, 'SESSION_DIRECTORY': self.temp.name+'/local', 'TESTING': True})
        client = app.test_client()
        origin = 'http://127.0.0.1:8082'
        token = client.get('/api/auth/session', base_url=origin).get_json()['csrfToken']
        headers = {'Origin': origin, 'X-CSRF-Token': token}
        self.assertEqual(client.post('/api/commands/new', json={}, headers=headers, base_url=origin).status_code, 200)
        result = client.post('/api/commands/reset', json={}, headers=headers, base_url=origin)
        self.assertEqual(result.status_code, 400)
        self.assertIsNotNone(self.monitor.snapshot()['run'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
