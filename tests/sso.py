"""以隔離 OIDC provider 驗證後端交換、JWT 拒絕與 HTTP session 邊界。"""

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from joserfc import jwt
from joserfc.jwk import RSAKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/fdc'))
from web import create_app
from werkzeug.serving import make_server


class Provider:
    def __init__(self):
        self.key = RSAKey.generate_key(2048, parameters={'kid': 'test-key'})
        self.claims = {}
        self.codes = {}
        self.authorizations = []
        self.without_refresh_token = False
        self.refresh_tokens = set()
        self.refresh_count = 0
        self.refresh_error = False
        self.refresh_extra = {}
        self.refresh_claims = None
        self.refresh_entered = threading.Event()
        self.refresh_release = threading.Event()
        self.refresh_release.set()
        self.userinfo_count = 0
        self.exchanges = []
        self.down = False
        self.profile = {'sub': 'usr_test', 'email': 'test@example.test', 'name': 'Test Engineer'}
        self.profile_status = 200
        self.userinfo_url = None
        self.client_secret = 'local-client-secret'
        self.basic_auth = []
        self.jwks_key = None
        self.alg = 'RS256'
        self.without_id_token = False
        self.expires_in = 900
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
                    owner.userinfo_count += 1
                    if self.headers.get('Authorization') != 'Bearer server-only-access-token':
                        return self.send_json(401, {'error': 'invalid_token'})
                    return self.send_json(owner.profile_status, owner.profile)
                if self.path == '/jwks':
                    return self.send_json(200, {'keys': [(owner.jwks_key or owner.key).as_dict()]})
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
                if body.get('grant_type') == ['refresh_token']:
                    owner.refresh_count += 1
                    owner.refresh_entered.set()
                    owner.refresh_release.wait(5)
                    old = body.get('refresh_token', [''])[0]
                    if owner.refresh_error or old not in owner.refresh_tokens:
                        return self.send_json(400, {'error':'invalid_grant'})
                    owner.refresh_tokens.remove(old)
                    fresh = secrets.token_urlsafe(32)
                    owner.refresh_tokens.add(fresh)
                    result = {'access_token':'server-only-access-token', 'token_type':'Bearer',
                              'expires_in':900, 'refresh_token':fresh}
                    if owner.refresh_claims is not None:
                        now = int(time.time())
                        claims = {'iss':owner.issuer, 'sub':'usr_test', 'aud':'array',
                                  'iat':now, 'exp':now+900, **owner.refresh_claims}
                        result['id_token'] = jwt.encode({'alg':owner.alg, 'kid':owner.key.as_dict()['kid']}, claims, owner.key)
                    return self.send_json(200, {**result, **owner.refresh_extra})
                auth = owner.codes.pop(body.get('code', [''])[0], None)
                verifier = body.get('code_verifier', [''])[0]
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
                if not auth or challenge != auth['code_challenge'][0] or body.get('redirect_uri') != auth['redirect_uri']:
                    return self.send_json(400, {'error': 'invalid_grant'})
                now = int(time.time())
                claims = {'iss': owner.issuer, 'sub': 'usr_test', 'aud': 'array', 'iat': now, 'exp': now+900,
                          'nonce': auth['nonce'][0], **owner.claims}
                token = jwt.encode({'alg': owner.alg, 'kid': owner.key.as_dict()['kid']}, claims, owner.key)
                refresh = secrets.token_urlsafe(32)
                owner.refresh_tokens.add(refresh)
                self.send_json(200, {**({} if owner.without_refresh_token else {'refresh_token':refresh}), 'access_token': 'server-only-access-token', **({} if owner.without_id_token else {'id_token': token}),
                                     'token_type': 'Bearer', 'expires_in': owner.expires_in})

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.issuer = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def authorize(self, url):
        params = parse_qs(urlsplit(url).query)
        self.authorizations.append(params)
        code = secrets.token_urlsafe(24)
        self.codes[code] = params
        return {'code': code, 'state': params['state'][0]}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class WebFixture:
    """隔離的 Authlib OIDC HTTP 服務，可由其他整合測試重用。"""
    def __init__(self, directory, provider, monitor=None, cache=None, engineers='usr_test'):
        import logging
        logging.getLogger('werkzeug').disabled = True
        self.app = create_app(monitor, {'APP_ORIGIN': 'http://127.0.0.1:1',
            'SSO_ISSUER': provider.issuer, 'SSO_CLIENT_ID': 'array',
            'SSO_CLIENT_SECRET': provider.client_secret, 'ALLOW_INSECURE_LOCAL': True,
            'SESSION_DIRECTORY': str(Path(directory)/'sessions'), 'SESSION_CACHELIB': cache, 'TESTING': True,
            'ENGINEER_SUBS': engineers})
        self.server = make_server('127.0.0.1', 0, self.app, threaded=True)
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.app.config['APP_ORIGIN'] = self.origin
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class RoleTest(unittest.TestCase):
    """登入即為 OPERATOR；ENGINEER_SUBS 以外的人不能複判放行、改門檻、操作配方或做追蹤決定。"""
    def test_operator_cannot_use_engineer_actions(self):
        import requests
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
        from equipment_monitor import FakeMes
        from monitor import Monitor
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        provider = Provider()
        self.addCleanup(provider.close)
        monitor = Monitor(str(Path(temp.name) / 'monitor.sqlite'), FakeMes())
        self.addCleanup(monitor.close)
        web = WebFixture(temp.name, provider, monitor, engineers='usr_someone_else, usr_other')
        self.addCleanup(web.close)
        client = requests.Session()
        client.trust_env = False
        self.addCleanup(client.close)
        client.get(web.origin + '/auth/login', timeout=10)
        identity = client.get(web.origin + '/api/auth/session', timeout=10).json()
        self.assertEqual(identity['roles'], ['OPERATOR'])
        headers = {'Origin': web.origin, 'X-CSRF-Token': identity['csrfToken']}
        def post(path, body=None):
            return client.post(web.origin + path, json=body or {}, headers=headers, timeout=10)
        self.assertEqual(post('/api/commands/new').status_code, 200)
        for path, body in (('/api/commands/release', {'reason': 'x'}), ('/api/commands/split', {'reason': 'x'}),
                           ('/api/commands/rework', {'reason': 'x'}), ('/api/commands/settings', {'lower': 20}),
                           ('/api/recipes/PH-DEMO-A/download', None), ('/api/recipes/PH-DEMO-A/versions/2/approve', None)):
            response = post(path, body)
            self.assertEqual((response.status_code, response.json()['error']), (403, 'forbidden_role'), path)
        self.assertIn('OPERATOR_COMMAND', [e['kind'] for e in monitor.snapshot()['events']])
        self.assertNotIn('release', [e.get('command') for e in monitor.snapshot()['events']])

        engineer = WebFixture(temp.name, provider, monitor, engineers='usr_test')
        self.addCleanup(engineer.close)
        other = requests.Session()
        other.trust_env = False
        self.addCleanup(other.close)
        other.get(engineer.origin + '/auth/login', timeout=10)
        self.assertEqual(other.get(engineer.origin + '/api/auth/session', timeout=10).json()['roles'], ['OPERATOR', 'ENGINEER'])


class SSOTest(unittest.TestCase):
    def setUp(self):
        import requests
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.provider = Provider()
        self.addCleanup(self.provider.close)
        self.web = WebFixture(self.temp.name, self.provider)
        self.addCleanup(self.web.close)
        self.client = requests.Session()
        self.client.trust_env = False
        self.addCleanup(self.client.close)

    def login(self):
        return self.client.get(self.web.origin+'/auth/login', timeout=10)

    def user(self):
        return self.client.get(self.web.origin+'/api/me', timeout=10)

    def test_framework_login_pkce_profile_and_no_browser_tokens(self):
        response = self.login()
        self.assertEqual(response.url, self.web.origin+'/')
        self.assertEqual(self.user().json()['user'], self.provider.profile)
        self.assertNotIn('server-only-access-token', response.text)
        self.assertNotIn('access_token', self.user().text)
        self.assertIn('Basic ', self.provider.basic_auth[0])
        self.assertNotIn('client_secret', self.provider.exchanges[0])
        self.assertIn('code_verifier', self.provider.exchanges[0])
        cookie = self.client.cookies.get('array_dev_session')
        self.assertNotIn('usr_test', cookie)
        self.assertNotIn('server-only-access-token', cookie)
        # token 只在後端 token vault，不放進 Cookie 或 session 資料。
        records = list(Path(self.temp.name, 'sessions').iterdir())
        self.assertFalse(any(b'server-only-access-token' in record.read_bytes()
                             for record in records if record.name != 'tokens.sqlite3'))
        self.assertIn(b'server-only-access-token', Path(self.temp.name, 'sessions', 'tokens.sqlite3').read_bytes())

    def test_auth_routes_and_get_logout_rejected(self):
        self.assertEqual(self.web.app.view_functions['oidc_login'].__module__, 'auth')
        self.assertEqual(self.web.app.view_functions['oidc_callback'].__module__, 'auth')
        self.assertNotIn('oidc_auth.authorize', self.web.app.view_functions)
        self.login()
        # GET logout 不開放；本站只接受具 Origin／CSRF 的 POST。
        self.assertEqual(self.client.get(self.web.origin+'/auth/logout').status_code, 405)
        self.assertEqual(self.user().status_code, 200)

    def test_wrong_state_missing_cookie_and_replay_are_rejected(self):
        from urllib.parse import urlencode
        for kind in ('state', 'cookie', 'issuer'):
            start = self.client.get(self.web.origin+'/auth/login', allow_redirects=False)
            params = self.provider.authorize(start.headers['Location'])
            if kind == 'cookie': self.client.cookies.clear()
            elif kind == 'issuer': params['iss'] = 'https://evil.test'
            else: params['state'] = 'wrong'
            result = self.client.get(self.web.origin+'/auth/callback?'+urlencode(params))
            self.assertIn('error=login_failed', result.url)
            self.assertEqual(self.user().status_code, 401)
        start = self.client.get(self.web.origin+'/auth/login', allow_redirects=False)
        callback = self.web.origin+'/auth/callback?'+urlencode(self.provider.authorize(start.headers['Location']))
        self.assertNotIn('error=', self.client.get(callback).url)
        self.assertIn('error=login_failed', self.client.get(callback).url)
        self.assertEqual(len(self.provider.exchanges), 1)

    def test_invalid_id_token_and_userinfo_are_rejected(self):
        for claims in [{'iss':'https://evil.test'}, {'aud':'another-app'}, {'nonce':'wrong'},
                       {'exp':1}, {'sub':''}, {'iat':int(time.time())+1000}]:
            with self.subTest(claims=claims):
                self.provider.claims = claims
                self.assertIn('error=login_failed', self.login().url)
                self.assertEqual(self.user().status_code, 401)
        self.provider.claims = {}
        for profile, status in [({'sub':'other-user'},200), ({},200), ({},401), ({},503)]:
            self.provider.profile, self.provider.profile_status = profile, status
            with self.subTest(profile=profile, status=status):
                self.assertIn('error=login_failed', self.login().url)
                self.assertEqual(self.user().status_code, 401)

    def test_signature_algorithm_missing_token_and_expired_state(self):
        from joserfc.jwk import OctKey
        original = self.provider.key
        self.provider.jwks_key = original
        for key, alg, missing in [(RSAKey.generate_key(2048, parameters={'kid':'test-key'}), 'RS256', False),
                                 (OctKey.generate_key(256, parameters={'kid':'test-key'}), 'HS256', False),
                                 (original, 'RS256', True)]:
            self.provider.key, self.provider.alg, self.provider.without_id_token = key, alg, missing
            self.assertIn('error=login_failed', self.login().url)
            self.assertEqual(self.user().status_code, 401)
        self.provider.key, self.provider.alg, self.provider.without_id_token = original, 'RS256', False
        start = self.client.get(self.web.origin+'/auth/login', allow_redirects=False)
        params = self.provider.authorize(start.headers['Location'])
        from urllib.parse import urlencode
        exchanges = len(self.provider.exchanges)
        with patch('cachelib.file.time', return_value=time.time()+301):
            result = self.client.get(self.web.origin+'/auth/callback?'+urlencode(params))
        self.assertIn('error=login_failed', result.url)
        self.assertEqual(len(self.provider.exchanges), exchanges)

    def test_wrong_secret_and_provider_failure(self):
        self.provider.client_secret = 'rotated-secret'
        self.assertIn('error=login_failed', self.login().url)
        self.assertEqual(self.user().status_code, 401)
        self.provider.down = True
        # Metadata may already be cached, but token/JWKS/UserInfo failures still reject login.
        start = self.client.get(self.web.origin+'/auth/login', allow_redirects=False)
        self.assertIn(start.status_code, (302, 503))

    def test_logout_revokes_old_cookie_and_expiry_blocks_access(self):
        self.login()
        cookie = self.client.cookies.get('array_dev_session')
        identity = self.client.get(self.web.origin+'/api/auth/session').json()
        result = self.client.post(self.web.origin+'/auth/logout', json={},
            headers={'Origin': self.web.origin, 'X-CSRF-Token':identity['csrfToken']})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.user().status_code, 401)
        self.client.cookies.set('array_dev_session', cookie, domain='127.0.0.1', path='/')
        self.assertEqual(self.user().status_code, 401)
        self.login()
        client = self.web.app.test_client()
        client.set_cookie('array_dev_session', self.client.cookies.get('array_dev_session'))
        with client.session_transaction() as saved: saved['expiresAt'] = 0
        self.assertEqual(self.user().status_code, 401)

    def test_only_openid_and_missing_optional_fields(self):
        self.provider.profile = {'sub':'usr_test'}
        start = self.client.get(self.web.origin+'/auth/login', allow_redirects=False)
        self.assertEqual(parse_qs(urlsplit(start.headers['Location']).query)['scope'], ['openid offline_access'])
        self.client.get(start.headers['Location'])
        self.assertEqual(self.user().json()['user'], {'sub':'usr_test','email':'','name':''})

    def test_requested_offline_scope_requires_refresh_token(self):
        self.provider.without_refresh_token = True
        self.assertIn('error=login_failed', self.login().url)
        self.assertEqual(self.provider.authorizations[-1]['prompt'], ['consent'])
        self.assertEqual(self.user().status_code, 401)

    def test_scopes_from_environment_and_optional_refresh(self):
        self.provider.without_refresh_token = True
        for configured, expected in [('openid', 'openid'),
                ('openid,email,profile', 'openid email profile'),
                ('openid email,profile openid', 'openid email profile')]:
            with self.subTest(scopes=configured), patch.dict(os.environ, OIDC_SCOPES=configured):
                app = create_app(config={'APP_ORIGIN':self.web.origin, 'SSO_ISSUER':self.provider.issuer,
                    'SSO_CLIENT_ID':'array', 'SSO_CLIENT_SECRET':self.provider.client_secret,
                    'ALLOW_INSECURE_LOCAL':True, 'SESSION_DIRECTORY':self.temp.name+'/scope-sessions'})
                client = app.test_client()
                start = client.get('/auth/login', base_url=self.web.origin)
                params = parse_qs(urlsplit(start.headers['Location']).query)
                self.assertEqual(params['scope'], [expected])
                self.assertNotIn('prompt', params)
                callback = self.provider.authorize(start.headers['Location'])
                result = client.get('/auth/callback', query_string=callback, base_url=self.web.origin)
                self.assertNotIn('error=', result.headers['Location'])
                self.assertEqual(client.get('/api/me', base_url=self.web.origin).status_code, 200)
        for configured in ('', 'email profile', 'offline_access'):
            with self.subTest(scopes=configured), patch.dict(os.environ, OIDC_SCOPES=configured), self.assertRaises(ValueError):
                create_app(config={'APP_ORIGIN':self.web.origin, 'SSO_ISSUER':self.provider.issuer,
                    'SSO_CLIENT_ID':'array', 'SSO_CLIENT_SECRET':self.provider.client_secret,
                    'ALLOW_INSECURE_LOCAL':True, 'SESSION_DIRECTORY':self.temp.name+'/invalid-scopes'})

    def test_missing_issuer_does_not_fall_back_to_production(self):
        with patch.dict(os.environ):
            os.environ.pop('SSO_ISSUER', None)
            with self.assertRaises(ValueError):
                create_app(config={'APP_ORIGIN':self.web.origin, 'SSO_CLIENT_ID':'array',
                    'SSO_CLIENT_SECRET':self.provider.client_secret, 'ALLOW_INSECURE_LOCAL':True,
                    'SESSION_DIRECTORY':self.temp.name+'/missing-issuer'})

    def test_hostname_alias_is_canonicalized_before_login_state(self):
        client = self.web.app.test_client()
        alias = self.web.origin.replace('127.0.0.1', 'localhost')
        with self.assertLogs('array.sso', level='INFO') as captured:
            first = client.get('/auth/login', base_url=alias)
            self.assertEqual(first.status_code, 302)
            self.assertEqual(first.headers['Location'], self.web.origin+'/auth/login')
            self.assertNotIn('Set-Cookie', first.headers)
            self.assertEqual(len(self.provider.codes), 0)
            start = client.get('/auth/login', base_url=self.web.origin)
            params = self.provider.authorize(start.headers['Location'])
            callback = client.get('/auth/callback', query_string=params, base_url=self.web.origin)
            self.assertNotIn('error=', callback.headers['Location'])
            self.assertEqual(client.get('/api/me', base_url=self.web.origin).status_code, 200)
        self.assertIn('auth.canonical_redirect', '\n'.join(captured.output))
        self.assertIn('"session_state_present": true', '\n'.join(captured.output))
        self.assertIn('"cached_state_present": true', '\n'.join(captured.output))
        self.assertNotIn(params['state'], '\n'.join(captured.output))

    def test_production_cookie_and_required_configuration(self):
        config = {'APP_ORIGIN':'https://array.example.test', 'SSO_ISSUER':'https://auth.example.test',
                  'SSO_CLIENT_ID':'array', 'SSO_CLIENT_SECRET':'test-secret',
                  'SESSION_DIRECTORY':str(Path(self.temp.name)/'production'), 'TESTING':True}
        for changes in [{'APP_ORIGIN':'http://array.example.test'}, {'SSO_CLIENT_ID':''},
                        {'SSO_CLIENT_SECRET':''}]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                create_app(config={**config, **changes})
        app = create_app(config=config)
        client = app.test_client()
        with client.session_transaction() as saved:
            saved.update(user={'sub':'usr_test'}, csrfToken='test', expiresAt=time.time()+300)
            saved['tokenGrant'] = app.extensions['token_lifecycle'].prefix+'test'
            app.extensions['token_lifecycle'].store.set(saved['tokenGrant'],
                {'access_token':'backend-only', 'token_type':'Bearer', 'expires_at':time.time()+900}, 300)
        result = client.get('/api/me')
        self.assertEqual(result.status_code, 200)
        cookie = client.get_cookie('__Host-array_session')
        self.assertTrue(cookie.secure)
        self.assertTrue(cookie.http_only)
        self.assertTrue(cookie.origin_only)
        self.assertEqual(cookie.same_site, 'Lax')
        self.assertEqual(cookie.path, '/')
        self.assertNotIn('Set-Cookie', result.headers)

    def test_cross_origin_userinfo_endpoint_is_rejected(self):
        self.provider.userinfo_url = 'https://evil.test/me'
        self.assertEqual(self.login().status_code, 503)
        self.assertEqual(self.provider.exchanges, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
