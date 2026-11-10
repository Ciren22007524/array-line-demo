"""以隔離 OIDC provider 驗證後端交換、JWT 拒絕與 HTTP session 邊界。"""

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import build_opener, ProxyHandler, Request
from unittest.mock import patch

from joserfc import jwt
from joserfc.jwk import RSAKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/fdc'))
from auth import AuthenticationError, SSO
from monitor import handler


class Provider:
    def __init__(self):
        self.key = RSAKey.generate_key(2048, parameters={'kid': 'test-key'})
        self.claims = {}
        self.codes = {}
        self.exchanges = []
        self.down = False
        self.profile = {'sub': 'usr_test', 'email': 'test@example.test', 'name': 'Test Engineer'}
        self.profile_status = 200
        self.userinfo_url = None
        self.client_secret = 'local-client-secret'
        self.basic_auth = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def send_json(self, status, value):
                data = json.dumps(value).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if owner.down:
                    return self.send_json(503, {})
                if self.path == '/userinfo':
                    if self.headers.get('Authorization') != 'Bearer server-only-access-token':
                        return self.send_json(401, {'error': 'invalid_token'})
                    return self.send_json(owner.profile_status, owner.profile)
                if self.path == '/jwks':
                    return self.send_json(200, {'keys': [owner.key.as_dict()]})
                if self.path.startswith('/authorize?'):
                    params = owner.authorize(owner.issuer+self.path)
                    uri = parse_qs(urlsplit(self.path).query)['redirect_uri'][0]
                    from urllib.parse import urlencode
                    self.send_response(303)
                    self.send_header('Location', uri+'?'+urlencode(params))
                    self.end_headers()
                    return
                self.send_json(200, {'issuer': owner.issuer, 'authorization_endpoint': owner.issuer+'/authorize',
                                    'token_endpoint': owner.issuer+'/token', 'jwks_uri': owner.issuer+'/jwks',
                                    'userinfo_endpoint': owner.userinfo_url or owner.issuer+'/userinfo',
                                    'code_challenge_methods_supported': ['S256'],
                                    'id_token_signing_alg_values_supported': ['RS256'],
                                    'token_endpoint_auth_methods_supported': ['client_secret_basic']})

            def do_POST(self):
                body = parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode())
                owner.exchanges.append(body)
                basic = self.headers.get('Authorization', '')
                owner.basic_auth.append(basic)
                if basic != 'Basic ' + base64.b64encode(('array:' + owner.client_secret).encode()).decode():
                    return self.send_json(401, {'error': 'invalid_client'})
                auth = owner.codes.pop(body.get('code', [''])[0], None)
                verifier = body.get('code_verifier', [''])[0]
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
                if not auth or challenge != auth['code_challenge'][0] or body.get('redirect_uri') != auth['redirect_uri']:
                    return self.send_json(400, {'error': 'invalid_grant'})
                now = int(time.time())
                claims = {'iss': owner.issuer, 'sub': 'usr_test', 'aud': 'array', 'iat': now, 'exp': now+900,
                          'nonce': auth['nonce'][0], **owner.claims}
                token = jwt.encode({'alg': 'RS256', 'kid': owner.key.as_dict()['kid']}, claims, owner.key)
                self.send_json(200, {'access_token': 'server-only-access-token', 'id_token': token,
                                     'token_type': 'Bearer', 'expires_in': 900})

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.issuer = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def authorize(self, url):
        params = parse_qs(urlsplit(url).query)
        code = secrets.token_urlsafe(24)
        self.codes[code] = params
        return {'code': code, 'state': params['state'][0]}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class SSOTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.provider = Provider()
        self.addCleanup(self.provider.close)
        self.database = str(Path(self.temp.name)/'auth.sqlite')
        self.auth = SSO(self.database, self.provider.issuer, 'array', 'http://127.0.0.1:8082', True, client_secret=self.provider.client_secret, scopes='email profile')
        self.addCleanup(lambda: self.auth.close())

    def login(self):
        url, cookie = self.auth.begin(None)
        return self.auth.callback(cookie, self.provider.authorize(url))

    def test_success_pkce_tokens_never_enter_browser_session_response(self):
        cookies = self.login()
        session = self.auth.session(cookies[0])
        self.assertEqual(session['user'], self.provider.profile)
        self.assertIsNone(self.auth.db.execute('SELECT token FROM sessions').fetchone()[0])
        self.assertNotIn('access_token', json.dumps(session))
        self.assertNotIn('id_token', json.dumps(session))
        self.assertNotIn('server-only-access-token', str(cookies))
        self.assertIn('HttpOnly', cookies[0])
        self.assertIn('SameSite=Lax', cookies[0])
        self.assertEqual(len(self.provider.exchanges), 1)
        self.assertNotIn('client_secret', self.provider.exchanges[0])

    def test_wrong_state_and_browser_binding_rejected_before_token_exchange(self):
        url, cookie = self.auth.begin(None)
        params = self.provider.authorize(url)
        with self.assertRaises(AuthenticationError):
            self.auth.callback('array_dev_login=other-browser', params)
        with self.assertRaises(AuthenticationError):
            self.auth.callback(cookie, dict(params, state='wrong'))
        self.assertEqual(self.provider.exchanges, [])

    def test_expired_transaction_rejected(self):
        url, cookie = self.auth.begin(None)
        with self.auth.db:
            self.auth.db.execute('UPDATE login SET expires=0')
        with self.assertRaises(AuthenticationError):
            self.auth.callback(cookie, self.provider.authorize(url))

    def test_callback_replay_rejected(self):
        url, cookie = self.auth.begin(None)
        params = self.provider.authorize(url)
        self.auth.callback(cookie, params)
        with self.assertRaises(AuthenticationError):
            self.auth.callback(cookie, params)
        self.assertEqual(len(self.provider.exchanges), 1)

    def test_wrong_pkce_and_missing_id_token_rejected(self):
        url, cookie = self.auth.begin(None)
        with self.auth.db:
            self.auth.db.execute("UPDATE login SET verifier='wrong-verifier'")
        with self.assertRaises(Exception):
            self.auth.callback(cookie, self.provider.authorize(url))
        url, cookie = self.auth.begin(None)
        with patch('auth.OAuth2Session.fetch_token', return_value={'access_token':'opaque'}):
            with self.assertRaises(AuthenticationError):
                self.auth.callback(cookie, self.provider.authorize(url))

    def test_non_rs256_tokens_rejected(self):
        from joserfc.jwk import OctKey
        key = OctKey.generate_key(256)
        url, cookie = self.auth.begin(None)
        nonce = parse_qs(urlsplit(url).query)['nonce'][0]
        claims = {'iss':self.provider.issuer, 'aud':'array', 'sub':'usr_test',
                  'iat':int(time.time()), 'exp':int(time.time())+900, 'nonce':nonce}
        token = jwt.encode({'alg':'HS256'}, claims, key)
        with patch('auth.OAuth2Session.fetch_token', return_value={'access_token':'opaque', 'id_token':token}):
            with self.assertRaises(Exception):
                self.auth.callback(cookie, self.provider.authorize(url))

    def test_invalid_issuer_audience_nonce_expiry_and_subject_rejected(self):
        for invalid in [{'iss': 'https://evil.test'}, {'aud': 'planner'}, {'nonce': 'wrong'},
                        {'exp': 1}, {'sub': ''}, {'iat': int(time.time())+1000}, {'exp': True}]:
            with self.subTest(invalid=invalid), self.assertRaises(Exception):
                self.provider.claims = invalid
                self.login()
        self.assertEqual(self.auth.db.execute('SELECT count(*) FROM sessions').fetchone()[0], 0)

    def test_invalid_signature_is_rejected_with_cached_public_keys(self):
        self.auth.keyset()
        self.provider.key = RSAKey.generate_key(2048, parameters={'kid':'test-key'})
        # 保持原始 JWKS，模擬攻擊者用不同私鑰簽章。
        with patch.object(self.auth, 'keyset', return_value=self.auth.keys):
            with self.assertRaises(Exception):
                self.login()

    def test_provider_unavailable_fails_closed(self):
        self.provider.down = True
        with self.assertRaises(Exception):
            self.auth.begin(None)
        self.assertIsNone(self.auth.session('array_dev_session=forged'))

    def test_key_rotation_refreshes_jwks(self):
        self.auth.keyset()
        self.provider.key = RSAKey.generate_key(2048, parameters={'kid':'rotated-key'})
        self.assertEqual(self.auth.session(self.login()[0])['user']['sub'], 'usr_test')

    def test_session_expiry_logout_and_restart(self):
        cookie = self.login()[0]
        self.auth.close()
        self.auth = SSO(self.database, self.provider.issuer, 'array', 'http://127.0.0.1:8082', True, client_secret=self.provider.client_secret, scopes='email profile')
        self.assertIsNotNone(self.auth.session(cookie))
        self.auth.logout(cookie)
        self.assertIsNone(self.auth.session(cookie))
        cookie = self.login()[0]
        with self.auth.db:
            self.auth.db.execute('UPDATE sessions SET expires=0')
        self.assertIsNone(self.auth.session(cookie))

    def test_success_rotates_existing_session(self):
        old = self.login()[0]
        url, transaction = self.auth.begin(old)
        new = self.auth.callback(old.split(';')[0]+'; '+transaction.split(';')[0], self.provider.authorize(url))[0]
        self.assertIsNone(self.auth.session(old))
        self.assertIsNotNone(self.auth.session(new))

    def test_production_cookie_https_and_configuration_validation(self):
        other = SSO(str(Path(self.temp.name)/'prod.sqlite'), 'https://auth.cirenjhong.com', 'array', 'https://array.cirenjhong.com', client_secret=self.provider.client_secret, scopes='email profile')
        self.addCleanup(other.close)
        self.assertEqual(other.redirect_uri, 'https://array.cirenjhong.com/auth/callback')
        cookie = other.cookie(other.cookie_name, 'opaque', 900)
        for flag in ('__Host-', 'Secure', 'HttpOnly', 'SameSite=Lax', 'Path=/'):
            self.assertIn(flag, cookie)
        self.assertNotIn('Domain=', cookie)
        for origin in ('http://array.cirenjhong.com', 'https://array.cirenjhong.com/evil', 'https://a:b@array.cirenjhong.com'):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                SSO(':memory:', 'https://auth.cirenjhong.com', 'array', origin)

    def test_optional_scopes_default_openid_and_explicit_selection(self):
        for configured, expected in [('', 'openid'), ('email', 'openid email'),
                                     ('profile', 'openid profile'),
                                     ('email profile openid email', 'openid email profile')]:
            with self.subTest(scopes=configured):
                instance = SSO(str(Path(self.temp.name)/'scope.sqlite'), self.provider.issuer,
                               'array', 'http://127.0.0.1:8082', True,
                               client_secret=self.provider.client_secret, scopes=configured)
                try:
                    url, _ = instance.begin(None)
                    self.assertEqual(parse_qs(urlsplit(url).query)['scope'], [expected])
                finally:
                    instance.close()

    def test_required_client_secret_and_wrong_secret_rejected(self):
        for secret in ('', '   ', None):
            with self.subTest(secret=secret), self.assertRaises(ValueError):
                SSO(self.database, self.provider.issuer, 'array', 'http://127.0.0.1:8082', True,
                    client_secret=secret)
        self.auth.client_secret = 'wrong-secret'
        with self.assertRaises(Exception):
            self.login()
        self.assertEqual(self.auth.db.execute('SELECT count(*) FROM sessions').fetchone()[0], 0)

    def test_userinfo_subject_and_failure_rejected(self):
        for profile, status in [({'sub': 'another-user'}, 200), ({'email': 'missing-sub'}, 200),
                                ({}, 401), ({}, 503), ([], 200)]:
            with self.subTest(profile=profile, status=status), self.assertRaises(AuthenticationError):
                self.provider.profile, self.provider.profile_status = profile, status
                self.login()
        self.assertEqual(self.auth.db.execute('SELECT count(*) FROM sessions').fetchone()[0], 0)

    def test_userinfo_missing_profile_keeps_empty_fields(self):
        self.provider.profile = {'sub': 'usr_test'}
        self.provider.claims = {'email': 'not-granted@example.test', 'name': 'Not Granted'}
        self.assertEqual(self.auth.session(self.login()[0])['user'],
                         {'sub': 'usr_test', 'email': '', 'name': ''})

    def test_userinfo_cannot_send_tokens_to_other_origin(self):
        self.provider.userinfo_url = 'https://evil.test/userinfo'
        with self.assertRaises(AuthenticationError):
            self.auth.begin(None)
        self.assertEqual(self.provider.exchanges, [])

    def test_legacy_stored_tokens_removed_on_restart(self):
        cookie = self.login()[0]
        with self.auth.db:
            self.auth.db.execute("UPDATE sessions SET token='old-access-token'")
        self.auth.close()
        self.auth = SSO(self.database, self.provider.issuer, 'array', 'http://127.0.0.1:8082', True,
                        client_secret=self.provider.client_secret, scopes='email profile')
        self.assertIsNone(self.auth.db.execute('SELECT token FROM sessions').fetchone()[0])
        self.assertEqual(self.auth.session(cookie)['user']['sub'], 'usr_test')

    def test_http_api_requires_session_and_post_requires_csrf_and_origin(self):
        class FakeMonitor:
            def snapshot(self):
                return {'safe': True}

        server = ThreadingHTTPServer(('127.0.0.1', 0), handler(FakeMonitor(), self.auth))
        self.auth.origin = f'http://127.0.0.1:{server.server_port}'
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        opener = build_opener(ProxyHandler({}))
        base = self.auth.origin
        with self.assertRaises(HTTPError) as error:
            opener.open(base+'/api/state')
        self.assertEqual(error.exception.code, 401)
        with opener.open(base+'/login') as response:
            self.assertIn('Auth-Service 登入', response.read().decode())
        cookie = self.login()[0].split(';')[0]
        session = self.auth.session(cookie)
        for origin, csrf in [(base, ''), ('https://evil.test', session['csrfToken'])]:
            with self.subTest(origin=origin), self.assertRaises(HTTPError) as error:
                opener.open(Request(base+'/auth/logout', data=b'{}', headers={
                    'Cookie':cookie, 'Origin':origin, 'X-CSRF-Token':csrf, 'Content-Type':'application/json'}))
            self.assertEqual(error.exception.code, 403)
        with opener.open(Request(base+'/auth/logout', data=b'{}', headers={
            'Cookie':cookie, 'Origin':base, 'X-CSRF-Token':session['csrfToken'], 'Content-Type':'application/json'})) as response:
            self.assertEqual(response.status, 200)
        self.assertIsNone(self.auth.session(cookie))


if __name__ == '__main__':
    unittest.main(verbosity=2)
