"""同一 SQL cache 的 TTL、跨 app 登入交易與 session 撤銷。"""
import sys
from pathlib import Path
import sqlite3
import threading
import time
import unittest
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sso import Provider, WebFixture
from sql_cache import SqlCache
import requests


class SqlCacheTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:', check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript((Path(__file__).resolve().parents[1] /
            'cloudflare/python-app/migrations/0001_auth_cache.sql').read_text())
        self.addCleanup(self.db.close)
        self.lock = threading.Lock()
        self.cache = SqlCache(self.execute)

    def execute(self, sql, params):
        with self.lock:
            cursor = self.db.execute(sql, params)
            row = cursor.fetchone()
            self.db.commit()
            return dict(row) if row else None

    def test_json_ttl_and_delete(self):
        self.cache.set('key', {'unicode':'玻璃', 'flag':True}, 5)
        self.assertEqual(self.cache.get('key'), {'unicode':'玻璃', 'flag':True})
        with patch('sql_cache.time.time', return_value=time.time()+6):
            self.assertIsNone(self.cache.get('key'))
            self.cache.set('other', 'state', 5)
        self.cache.delete('other')
        self.assertIsNone(self.cache.get('other'))

    def test_login_callback_on_another_instance_and_shared_revocation(self):
        with TemporaryDirectory() as directory:
            provider = Provider()
            self.addCleanup(provider.close)
            first = WebFixture(directory, provider, cache=self.cache)
            self.addCleanup(first.close)
            second = WebFixture(directory, provider, cache=SqlCache(self.execute))
            self.addCleanup(second.close)
            client = requests.Session()
            client.trust_env = False
            self.addCleanup(client.close)
            start = client.get(first.origin+'/auth/login', allow_redirects=False)
            params = provider.authorize(start.headers['Location'])
            callback = client.get(second.origin+'/auth/callback?'+urlencode(params))
            self.assertNotIn('error=', callback.url)
            for app in (first, second):
                self.assertEqual(client.get(app.origin+'/api/me').json()['user']['sub'], 'usr_test')
            backend = second.app.test_client()
            for name, value in client.cookies.get_dict().items():
                backend.set_cookie(name, value)
            with backend.session_transaction() as saved:
                key = saved['tokenGrant']
            manager = second.app.extensions['token_lifecycle']
            token = manager.store.get(key)
            token['expires_at'] = time.time()+1
            manager.store.set(key, token, 300)
            self.assertEqual(client.get(second.origin+'/api/me').status_code, 200)
            self.assertEqual(client.get(first.origin+'/api/me').status_code, 200)
            self.assertEqual(provider.refresh_count, 1)
            identity = client.get(second.origin+'/api/auth/session').json()
            sid = client.cookies.get('array_oauth2_dev_session')
            result = client.post(second.origin+'/auth/logout', json={}, headers={
                'Origin':second.origin, 'X-CSRF-Token':identity['csrfToken']})
            self.assertEqual(result.status_code, 200)
            client.cookies.set('array_oauth2_dev_session', sid, domain='127.0.0.1', path='/')
            self.assertEqual(client.get(first.origin+'/api/me').status_code, 401)


if __name__ == '__main__':
    unittest.main(verbosity=2)
