"""模擬 Tunnel 的 HTTP upstream，驗證 Waitress 對外 HTTPS 登入與登出。"""
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

import requests
from waitress import create_server

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sso import Provider, create_app


class TunnelWSGITest(unittest.TestCase):
    def test_https_origin_over_http_upstream(self):
        with TemporaryDirectory() as directory:
            provider = Provider()
            self.addCleanup(provider.close)
            origin = 'https://array.example.test'
            app = create_app(config={'APP_ORIGIN': origin, 'SSO_ISSUER': provider.issuer,
                'SSO_CLIENT_ID': 'array', 'SSO_CLIENT_SECRET': provider.client_secret,
                'SESSION_DIRECTORY': directory, 'ALLOW_INSECURE_LOCAL': True})
            server = create_server(app, host='127.0.0.1', port=0, url_scheme='https')
            worker = threading.Thread(target=server.run, daemon=True)
            worker.start()
            client = requests.Session()
            client.trust_env = False
            upstream = f'http://127.0.0.1:{server.effective_port}'
            headers = {'Host': 'array.example.test'}
            try:
                start = client.get(upstream+'/auth/login', headers=headers, allow_redirects=False)
                self.assertEqual(start.status_code, 302)
                self.assertIn('Secure', start.headers['Set-Cookie'])
                sid = client.cookies.get('__Host-array_oauth2_session')
                headers['Cookie'] = '__Host-array_oauth2_session='+sid
                params = provider.authorize(start.headers['Location'])
                self.assertEqual(next(iter(provider.codes.values()))['redirect_uri'], [origin+'/auth/callback'])
                callback = client.get(upstream+'/auth/callback?'+urlencode(params), headers=headers, allow_redirects=False)
                self.assertEqual(callback.headers['Location'], origin+'/')
                self.assertEqual(callback.headers['Referrer-Policy'], 'no-referrer')
                headers['Cookie'] = '__Host-array_oauth2_session='+client.cookies.get('__Host-array_oauth2_session')
                identity = client.get(upstream+'/api/auth/session', headers=headers).json()
                self.assertEqual(identity['user']['sub'], 'usr_test')
                logout = client.post(upstream+'/auth/logout', headers={**headers, 'Origin': origin,
                    'X-CSRF-Token': identity['csrfToken']}, json={})
                self.assertEqual(logout.status_code, 200)
                self.assertEqual(client.get(upstream+'/api/me', headers=headers).status_code, 401)
            finally:
                client.close()
                server.close()
                worker.join(timeout=3)


if __name__ == '__main__':
    unittest.main(verbosity=2)
