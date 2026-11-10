"""Python 測試頁的實際 HTTP 登入、UserInfo、表單 CSRF 與登出，不需要 Java。"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import threading
import unittest
from urllib.parse import parse_qs, urlsplit

import requests

from sso import Provider, SSO
from sso_test import test_handler


class PythonPageTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix='array-python-page-')
        self.addCleanup(directory.cleanup)
        self.provider = Provider()
        self.addCleanup(self.provider.close)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), BaseHTTPRequestHandler)
        self.addCleanup(self.server.server_close)
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.auth = SSO(str(Path(directory.name)/'auth.sqlite'), self.provider.issuer, 'array', self.origin,
                        True, client_secret=self.provider.client_secret)
        self.addCleanup(self.auth.close)
        self.server.RequestHandlerClass = test_handler(self.auth)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.client = requests.Session()
        self.client.trust_env = False
        self.addCleanup(self.client.close)

    def get(self, path):
        return self.client.get(self.origin+path, timeout=10)

    def test_same_page_login_userinfo_and_form_logout(self):
        root = self.get('/')
        self.assertIn('測試集中式 SSO 登入', root.text)
        self.assertIn('Cloudflare SSO 測試入口', root.text)
        self.assertIn('Auth-Service 登入 →', root.text)
        self.assertEqual(root.headers['Referrer-Policy'], 'same-origin')
        self.assertEqual(self.get('/api/me').status_code, 401)
        self.provider.profile['name'] = '<script>profile()</script>'
        logged_in = self.get('/auth/login')
        self.assertEqual(logged_in.url, self.origin+'/')
        self.assertIn('後端 SSO 登入成功', logged_in.text)
        self.assertIn('test@example.test', logged_in.text)
        self.assertIn('&lt;script&gt;profile()&lt;/script&gt;', logged_in.text)
        self.assertNotIn('<script>profile()', logged_in.text)
        self.assertNotIn('server-only-access-token', logged_in.text)
        self.assertNotIn('client_secret', logged_in.text)
        csrf = re.search(r'name="csrf" value="([^"]+)"', logged_in.text)[1]
        identity = self.get('/api/me').json()
        self.assertEqual(identity['user'], self.provider.profile)
        self.assertNotIn('access_token', identity)
        result = self.client.post(self.origin+'/auth/logout', data={'csrf': csrf},
                                  headers={'Origin': self.origin}, allow_redirects=False, timeout=10)
        self.assertEqual(result.status_code, 303)
        self.assertEqual(result.headers['Location'], '/')
        self.assertIn('Max-Age=0', result.headers['Set-Cookie'])
        self.assertEqual(self.get('/api/me').status_code, 401)
        self.assertIn('Auth-Service 登入 →', self.get('/').text)

    def test_logout_rejects_wrong_origin_and_csrf(self):
        logged_in = self.get('/auth/login')
        csrf = re.search(r'name="csrf" value="([^"]+)"', logged_in.text)[1]
        for origin, fields in [
            ('https://evil.test', [('csrf', csrf)]), ('null', [('csrf', csrf)]),
            (self.origin, [('csrf', 'wrong')]), (self.origin, [('csrf', 'é')]),
            (self.origin, [('csrf', csrf), ('csrf', csrf)]),
        ]:
            with self.subTest(origin=origin, fields=fields):
                result = self.client.post(self.origin+'/auth/logout', data=fields,
                                          headers={'Origin': origin}, timeout=10)
                self.assertEqual(result.status_code, 403)
                self.assertEqual(self.get('/api/me').status_code, 200)

    def test_health_favicon_errors_and_no_mes_routes(self):
        self.assertEqual(self.get('/health').json()['status'], 'up')
        self.assertEqual(self.get('/favicon.svg').headers['Content-Type'], 'image/svg+xml')
        self.assertEqual(self.get('/api/state').status_code, 404)
        self.assertEqual(self.client.post(self.origin+'/api/commands/new', json={}, timeout=10).status_code, 404)
        self.assertIn('SSO_LOGIN_FAILED', self.get('/?error=anything-private').text)
        self.assertNotIn('anything-private', self.get('/?error=anything-private').text)

    def test_openid_only_missing_profile_and_failed_callback(self):
        self.provider.profile = {'sub': 'usr_test'}
        start = self.client.get(self.origin+'/auth/login', allow_redirects=False, timeout=10)
        self.assertEqual(parse_qs(urlsplit(start.headers['Location']).query)['scope'], ['openid'])
        logged_in = self.client.get(start.headers['Location'], timeout=10)
        self.assertEqual(logged_in.text.count('未提供'), 2)
        failed = self.get('/auth/callback?code=not-valid&state=wrong')
        self.assertIn('SSO_LOGIN_FAILED', failed.text)
        self.assertNotIn('not-valid', failed.text)


if __name__ == '__main__':
    unittest.main(verbosity=2)
