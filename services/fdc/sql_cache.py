"""JSON SQL cache；用於 Workers 的 session／OAuth2 state，不包含登入協定。"""
import json
import time
from cachelib import BaseCache


class SqlCache(BaseCache):
    def __init__(self, execute):
        super().__init__(default_timeout=300)
        self.execute = execute

    def get(self, key):
        row = self.execute('SELECT value FROM auth_cache WHERE key = ? AND expires > ?',
                           (key, time.time()))
        return json.loads(row['value']) if row else None

    def set(self, key, value, timeout=None):
        timeout = self.default_timeout if timeout is None else timeout
        self.execute('INSERT INTO auth_cache(key,value,expires) VALUES(?,?,?) '
                     'ON CONFLICT(key) DO UPDATE SET value=excluded.value,expires=excluded.expires',
                     (key, json.dumps(value), time.time()+timeout))
        self.execute('DELETE FROM auth_cache WHERE expires <= ?', (time.time(),))
        return True

    def delete(self, key):
        self.execute('DELETE FROM auth_cache WHERE key = ?', (key,))
        return True
