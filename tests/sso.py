"""以隔離 OAuth2 server 驗證後端交換、純 OAuth2 與錯誤拒絕與 HTTP session 邊界。"""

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
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/fdc'))
from web import create_app
from werkzeug.serving import make_server


class Provider:
    def __init__(self):
        self.codes = {}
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
        self.authorizations = []
        self.jwks_requests = 0
        self.discovery_requests = 0
        self.expires_in = 900
        self.extra_token = {}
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
                if self.path in ('/userinfo', '/custom-profile'):
                    owner.userinfo_count += 1
                    if self.headers.get('Authorization') != 'Bearer server-only-access-token':
                        return self.send_json(401, {'error': 'invalid_token'})
                    return self.send_json(owner.profile_status, owner.profile)
                if self.path == '/jwks':
                    owner.jwks_requests += 1
                    return self.send_json(404, {'error':'no_jwks'})
                if self.path.startswith('/authorize?'):
                    params = owner.authorize(owner.issuer+self.path)
                    uri = parse_qs(urlsplit(self.path).query)['redirect_uri'][0]
                    from urllib.parse import urlencode
                    self.send_response(303)
                    self.send_header('Location', uri+'?'+urlencode(params, doseq=True))
                    self.end_headers()
                    return
                if self.path.startswith('/.well-known/'):
                    owner.discovery_requests += 1
                self.send_json(404, {'error':'discovery_not_supported'})

            def do_POST(self):
                if self.path != '/token':
                    return self.send_json(404, {})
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
                    return self.send_json(200, {**result, **owner.refresh_extra})
                auth = owner.codes.pop(body.get('code', [''])[0], None)
                verifier = body.get('code_verifier', [''])[0]
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
                if not auth or challenge != auth['code_challenge'][0] or body.get('redirect_uri') != auth['redirect_uri']:
                    return self.send_json(400, {'error': 'invalid_grant'})
                refresh = secrets.token_urlsafe(32)
                owner.refresh_tokens.add(refresh)
                self.send_json(200, {'refresh_token':refresh, 'access_token': 'server-only-access-token',
                                     'token_type': 'Bearer', 'expires_in': owner.expires_in, **owner.extra_token})

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.issuer = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def settings(self, origin):
        return {'OAUTH2_AUTHORIZATION_URL':self.issuer+'/authorize',
                'OAUTH2_TOKEN_URL':self.issuer+'/token',
                'OAUTH2_USERINFO_URL':self.issuer+'/userinfo',
                'OAUTH2_REDIRECT_URI':origin+'/auth/callback', 'OAUTH2_SCOPES':'email profile offline_access'}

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
    """隔離的 Flask OAuth2 HTTP 服務，可由其他整合測試重用。"""
    def __init__(self, directory, provider, monitor=None, cache=None):
        import logging
        logging.getLogger('werkzeug').disabled = True
        self.app = create_app(monitor, {'APP_ORIGIN': 'http://127.0.0.1:1',
            **provider.settings('http://127.0.0.1:1'), 'SSO_CLIENT_ID': 'array',
            'SSO_CLIENT_SECRET': provider.client_secret, 'ALLOW_INSECURE_LOCAL': True,
            'SESSION_DIRECTORY': str(Path(directory)/'sessions'), 'SESSION_CACHELIB': cache, 'TESTING': True})
        self.server = make_server('127.0.0.1', 0, self.app, threaded=True)
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.app.config['APP_ORIGIN'] = self.origin
        self.app.config['OAUTH2_REDIRECT_URI'] = self.origin + '/auth/callback'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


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
        cookie = self.client.cookies.get('array_oauth2_dev_session')
        self.assertNotIn('usr_test', cookie)
        self.assertNotIn('server-only-access-token', cookie)
        # token 保存在專用後端儲存；不放在瀏覽器或 Flask session 檔。
        self.assertTrue(all(b'server-only-access-token' not in record.read_bytes()
                            for record in Path(self.temp.name, 'sessions').iterdir() if record.name != 'tokens.sqlite3'))
        params = self.provider.authorizations[-1]
        self.assertEqual(params['scope'], ['email profile offline_access'])
        self.assertNotIn('nonce', params)
        self.assertEqual(self.provider.jwks_requests, 0)
        self.assertEqual(self.provider.discovery_requests, 0)

    def test_missing_requested_refresh_token_rejects_login(self):
        self.provider.extra_token = {'refresh_token':None}
        self.assertIn('error=login_failed', self.login().url)
        self.assertEqual(self.user().status_code, 401)

    def test_short_access_lifetime_refreshes_only_through_vault(self):
        self.provider.expires_in = 10
        response = self.login()
        self.assertEqual(response.url, self.web.origin+'/')
        self.assertEqual(self.user().status_code, 200)
        self.assertEqual(self.provider.refresh_count, 1)
        self.assertEqual(self.provider.userinfo_count, 1)

    def test_wrong_state_missing_cookie_and_replay_are_rejected(self):
        from urllib.parse import urlencode
        for kind in ('state', 'cookie', 'duplicate'):
            start = self.client.get(self.web.origin+'/auth/login', allow_redirects=False)
            params = self.provider.authorize(start.headers['Location'])
            if kind == 'cookie': self.client.cookies.clear()
            elif kind == 'duplicate': params['code'] = [params['code'], 'duplicate']
            else: params['state'] = 'wrong'
            result = self.client.get(self.web.origin+'/auth/callback?'+urlencode(params, doseq=True))
            self.assertIn('error=login_failed', result.url)
            self.assertEqual(self.user().status_code, 401)
        start = self.client.get(self.web.origin+'/auth/login', allow_redirects=False)
        callback = self.web.origin+'/auth/callback?'+urlencode(self.provider.authorize(start.headers['Location']))
        self.assertNotIn('error=', self.client.get(callback).url)
        self.assertIn('error=login_failed', self.client.get(callback).url)
        self.assertEqual(len(self.provider.exchanges), 1)

    def test_invalid_userinfo_and_expired_token_are_rejected(self):
        for profile, status in [({},200), ({'sub':''},200), ({'sub':1},200), ({},401), ({},503)]:
            self.provider.profile, self.provider.profile_status = profile, status
            with self.subTest(profile=profile, status=status):
                self.assertIn('error=login_failed', self.login().url)
                self.assertEqual(self.user().status_code, 401)
        self.provider.profile, self.provider.profile_status = {'sub':'api_user'}, 200
        self.provider.expires_in = 0
        self.assertIn('error=login_failed', self.login().url)
        self.provider.expires_in = 900
        self.provider.extra_token = {'id_token':'unexpected-oidc-token'}
        self.assertIn('error=login_failed', self.login().url)
        self.assertEqual(self.user().status_code, 401)

    def test_expired_state_is_rejected(self):
        start = self.client.get(self.web.origin+'/auth/login', allow_redirects=False)
        params = self.provider.authorize(start.headers['Location'])
        from urllib.parse import urlencode
        with patch('cachelib.file.time', return_value=time.time()+301):
            result = self.client.get(self.web.origin+'/auth/callback?'+urlencode(params, doseq=True))
        self.assertIn('error=login_failed', result.url)
        self.assertEqual(self.provider.exchanges, [])

    def test_wrong_secret_and_provider_failure(self):
        self.provider.client_secret = 'rotated-secret'
        self.assertIn('error=login_failed', self.login().url)
        self.assertEqual(self.user().status_code, 401)
        self.provider.down = True
        # 授權導向不需要連 discovery；資料 API 失敗仍拒絕建立 session。
        start = self.client.get(self.web.origin+'/auth/login', allow_redirects=False)
        self.assertIn(start.status_code, (302, 503))

    def test_logout_revokes_old_cookie_and_expiry_blocks_access(self):
        self.login()
        cookie = self.client.cookies.get('array_oauth2_dev_session')
        identity = self.client.get(self.web.origin+'/api/auth/session').json()
        result = self.client.post(self.web.origin+'/auth/logout', json={},
            headers={'Origin': self.web.origin, 'X-CSRF-Token':identity['csrfToken']})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.user().status_code, 401)
        self.client.cookies.set('array_oauth2_dev_session', cookie, domain='127.0.0.1', path='/')
        self.assertEqual(self.user().status_code, 401)
        self.login()
        client = self.web.app.test_client()
        client.set_cookie('array_oauth2_dev_session', self.client.cookies.get('array_oauth2_dev_session'))
        with client.session_transaction() as saved: saved['expiresAt'] = 0
        self.assertEqual(self.user().status_code, 401)

    def test_oauth_scopes_and_missing_optional_fields(self):
        self.provider.profile = {'sub':'usr_test'}
        start = self.client.get(self.web.origin+'/auth/login', allow_redirects=False)
        self.assertEqual(parse_qs(urlsplit(start.headers['Location']).query)['scope'], ['email profile offline_access'])
        self.client.get(start.headers['Location'])
        self.assertEqual(self.user().json()['user'], {'sub':'usr_test','email':'','name':''})

    def test_hostname_alias_is_canonicalized_before_login_state(self):
        client = self.web.app.test_client()
        alias = self.web.origin.replace('127.0.0.1', 'localhost')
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

    def test_production_cookie_and_required_configuration(self):
        config = {'APP_ORIGIN':'https://array.example.test',
                  **self.provider.settings('https://array.example.test'),
                  'SSO_CLIENT_ID':'array', 'SSO_CLIENT_SECRET':'test-secret',
                  'SESSION_DIRECTORY':str(Path(self.temp.name)/'production'), 'TESTING':True}
        for key in ('OAUTH2_AUTHORIZATION_URL', 'OAUTH2_TOKEN_URL', 'OAUTH2_USERINFO_URL'):
            config[key] = 'https://auth.example.test/'+key.lower()
        for changes in [{'APP_ORIGIN':'http://array.example.test'}, {'SSO_CLIENT_ID':''},
                        {'SSO_CLIENT_SECRET':''}, {'OAUTH2_SCOPES':'openid'}, {'OAUTH2_TOKEN_URL':''},
                        {'OAUTH2_AUTHORIZATION_URL':''}, {'OAUTH2_USERINFO_URL':''},
                        {'OAUTH2_REDIRECT_URI':'https://evil.test/auth/callback'}, {'OAUTH2_SCOPES':''}]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                create_app(config={**config, **changes})
        app = create_app(config=config)
        client = app.test_client()
        with client.session_transaction() as saved:
            saved.update(user={'sub':'usr_test'}, csrfToken='test', expiresAt=time.time()+300)
            saved['tokenGrant'] = app.extensions['token_lifecycle'].prefix+'test'
            app.extensions['token_lifecycle'].store.set(saved['tokenGrant'], {'access_token':'backend-only', 'token_type':'Bearer', 'expires_at':time.time()+900}, 300)
        result = client.get('/api/me')
        self.assertEqual(result.status_code, 200)
        cookie = client.get_cookie('__Host-array_oauth2_session')
        self.assertTrue(cookie.secure)
        self.assertTrue(cookie.http_only)
        self.assertTrue(cookie.origin_only)
        self.assertEqual(cookie.same_site, 'Lax')
        self.assertEqual(cookie.path, '/')
        self.assertNotIn('Set-Cookie', result.headers)

    def test_oidc_session_namespace_is_not_accepted(self):
        sid = secrets.token_urlsafe(32)
        self.web.app.config['SESSION_CACHELIB'].set('session:'+sid,
            {'user':{'sub':'old-oidc-user'}, 'expiresAt':time.time()+300}, 300)
        self.client.cookies.set('array_oauth2_dev_session', sid, domain='127.0.0.1', path='/')
        self.assertEqual(self.user().status_code, 401)

    def test_explicit_user_api_url_and_no_discovery(self):
        self.web.app.config['OAUTH2_USERINFO_URL'] = self.provider.issuer+'/custom-profile'
        self.assertEqual(self.login().url, self.web.origin+'/')
        self.assertEqual(self.user().json()['user'], self.provider.profile)
        self.assertEqual(self.provider.discovery_requests, 0)
        self.assertEqual(self.provider.jwks_requests, 0)



if __name__ == '__main__':
    unittest.main(verbosity=2)
