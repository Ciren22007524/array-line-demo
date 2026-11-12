"""對真實 HTTP token endpoint 驗證輪替、競爭、失敗與 session 撤銷。"""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sso import Provider, WebFixture
import requests


class RefreshTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.provider = Provider()
        self.addCleanup(self.provider.close)
        self.web = WebFixture(self.temp.name, self.provider)
        self.addCleanup(self.web.close)
        self.client = requests.Session()
        self.client.trust_env = False
        self.addCleanup(self.client.close)
        result = self.client.get(self.web.origin+'/auth/login', timeout=10)
        self.assertNotIn('error=', result.url)
        self.cookies = self.client.cookies.get_dict()
        self.backend = self.web.app.test_client()
        for name, value in self.cookies.items():
            self.backend.set_cookie(name, value)
        with self.backend.session_transaction() as saved:
            self.key = saved['tokenGrant']
        self.manager = self.web.app.extensions['token_lifecycle']

    def due(self):
        token = self.manager.store.get(self.key)
        token['expires_at'] = time.time()+1
        self.manager.store.set(self.key, token, 300)
        return token

    def me(self):
        return self.client.get(self.web.origin+'/api/me', timeout=10)

    def test_rotation_repeated_refresh_and_no_userinfo_sync(self):
        original = self.me().json()['user']
        self.provider.profile['name'] = 'Changed upstream'
        count = self.provider.userinfo_count
        for expected in (1, 2):
            previous = self.due()['refresh_token']
            result = self.me()
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()['user'], original)
            self.assertNotIn('access_token', result.text)
            current = self.manager.store.get(self.key)
            self.assertNotEqual(current['refresh_token'], previous)
            self.assertNotIn(previous, self.provider.refresh_tokens)
            self.assertEqual(self.provider.refresh_count, expected)
        self.assertEqual(self.provider.userinfo_count, count)
        self.assertEqual(self.provider.exchanges[-1]['grant_type'], ['refresh_token'])
        self.assertNotIn('code', self.provider.exchanges[-1])
        self.assertIn('Basic ', self.provider.basic_auth[-1])

    def test_failure_invalidates_session_and_does_not_retry_old_refresh(self):
        self.due()
        self.provider.refresh_error = True
        self.assertEqual(self.me().status_code, 401)
        self.assertIsNone(self.manager.store.get(self.key))
        self.assertEqual(self.me().status_code, 401)
        self.assertEqual(self.provider.refresh_count, 1)

    def test_no_refresh_token_expires_without_attempt(self):
        token = self.due()
        token.pop('refresh_token')
        token['expires_at'] = time.time()-1
        self.manager.store.set(self.key, token, 300)
        self.assertEqual(self.me().status_code, 401)
        self.assertEqual(self.provider.refresh_count, 0)

    def test_concurrent_refresh_is_single_use(self):
        self.due()
        self.provider.refresh_release.clear()
        result = []
        worker = threading.Thread(target=lambda:result.append(requests.get(
            self.web.origin+'/api/me', cookies=self.cookies, timeout=10)))
        worker.start()
        try:
            self.assertTrue(self.provider.refresh_entered.wait(5))
            busy = self.me()
            self.assertEqual(busy.status_code, 503)
            self.assertEqual(busy.headers['Retry-After'], '1')
        finally:
            self.provider.refresh_release.set()
            worker.join(10)
        self.assertEqual(result[0].status_code, 200)
        self.assertEqual(self.me().status_code, 200)
        self.assertEqual(self.provider.refresh_count, 1)

    def test_logout_during_refresh_cannot_restore_grant(self):
        identity = self.client.get(self.web.origin+'/api/auth/session').json()
        self.due()
        self.provider.refresh_release.clear()
        result = []
        worker = threading.Thread(target=lambda:result.append(requests.get(
            self.web.origin+'/api/me', cookies=self.cookies, timeout=10)))
        worker.start()
        try:
            self.assertTrue(self.provider.refresh_entered.wait(5))
            logout = self.client.post(self.web.origin+'/auth/logout', json={}, headers={
                'Origin':self.web.origin, 'X-CSRF-Token':identity['csrfToken']})
            self.assertEqual(logout.status_code, 200)
        finally:
            self.provider.refresh_release.set()
            worker.join(10)
        self.assertEqual(result[0].status_code, 401)
        replay = requests.get(self.web.origin+'/api/me', cookies=self.cookies, timeout=10)
        self.assertEqual(replay.status_code, 401)
        self.assertIsNone(self.manager.store.get(self.key))

    def test_invalid_refresh_response_invalidates_login(self):
        self.due()
        self.provider.refresh_extra = {'expires_in':0}
        self.assertEqual(self.me().status_code, 401)
        self.assertIsNone(self.manager.store.get(self.key))

    def test_oidc_refresh_rejects_invalid_claims(self):
        if not hasattr(self.provider, 'key'):
            self.skipTest('OAuth2 has no ID token')
        for claims in ({'iss':'https://wrong.test'}, {'aud':'wrong-client'}, {'exp':0},
                       {'nonce':'wrong'}, {'auth_time':0}):
            with self.subTest(claims=claims):
                self.provider.refresh_claims = None
                self.provider.claims = {'auth_time':int(time.time())-5}
                login = self.client.get(self.web.origin+'/auth/login', timeout=10)
                self.assertNotIn('error=', login.url)
                for name, value in self.client.cookies.get_dict().items():
                    self.backend.set_cookie(name, value)
                with self.backend.session_transaction() as saved:
                    self.key = saved['tokenGrant']
                self.provider.refresh_claims = claims
                self.due()
                self.assertEqual(self.me().status_code, 401)

    def test_absolute_session_expiry_does_not_refresh(self):
        with self.backend.session_transaction() as saved:
            saved['expiresAt'] = 0
        self.assertEqual(self.me().status_code, 401)
        self.assertEqual(self.provider.refresh_count, 0)

    def test_oidc_refreshed_id_token_validation(self):
        if not hasattr(self.provider, 'key'):
            self.skipTest('OAuth2 has no ID token')
        self.provider.refresh_claims = {'auth_time':int(time.time())-5}
        self.due()
        self.assertEqual(self.me().status_code, 200)
        self.provider.refresh_claims = {'sub':'another-user'}
        self.due()
        self.assertEqual(self.me().status_code, 401)


if __name__ == '__main__':
    unittest.main(verbosity=2)
