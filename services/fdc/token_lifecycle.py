"""後端 token 更新；SQL 原子 lease 避免多實例重複使用輪替憑證。"""
from contextlib import closing
import json
import math
from pathlib import Path
import secrets
import sqlite3
import time

from flask import current_app, jsonify, session
from sql_cache import SqlCache


def native_store(directory):
    path = Path(directory) / 'tokens.sqlite3'
    def execute(sql, params):
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('CREATE TABLE IF NOT EXISTS auth_cache (key TEXT PRIMARY KEY, value TEXT NOT NULL, expires REAL NOT NULL)')
            row = db.execute(sql, params).fetchone()
            return dict(row) if row else None
    # 目錄由 web.py 以 0700 建立；token 資料不放在瀏覽器 cookie。
    cache = SqlCache(execute)
    execute('SELECT 1', ())
    path.chmod(0o600)
    return cache


class TokenLifecycle:
    def __init__(self, app, client, oidc=False, refresh_required=False):
        self.client, self.oidc = client, oidc
        self.refresh_required = oidc or refresh_required
        cache = app.config['SESSION_CACHELIB']
        self.store = cache if isinstance(cache, SqlCache) else native_store(app.config['SESSION_DIRECTORY'])
        self.prefix = app.config.get('SESSION_KEY_PREFIX', 'session:') + 'grant:'
        app.extensions['token_lifecycle'] = self

    @staticmethod
    def validate(token):
        expires = token.get('expires_at')
        if (not isinstance(expires, (int, float)) or not math.isfinite(expires)
                or expires <= time.time() or not isinstance(token.get('access_token'), str)
                or not token['access_token'] or token.get('token_type', '').lower() != 'bearer'):
            raise ValueError('Invalid token response')

    def save(self, token):
        self.validate(token)
        if self.refresh_required and (not isinstance(token.get('refresh_token'), str) or not token['refresh_token']):
            raise ValueError('Provider did not issue the requested refresh token')
        key = self.prefix + secrets.token_urlsafe(32)
        self.store.set(key, dict(token), timeout=max(1, session['expiresAt'] - time.time()))
        session['tokenGrant'] = key

    def clear(self):
        key = session.get('tokenGrant')
        if key:
            self.store.delete(key)
        session.clear()

    def protect(self):
        if not session.get('user'):
            return
        key = session.get('tokenGrant')
        if session.get('expiresAt', 0) <= time.time() or not key or not key.startswith(self.prefix):
            self.clear()
            return
        token = self.store.get(key)
        if not token:
            self.clear()
            return
        if token['expires_at'] <= time.time() + 30:
            if not token.get('refresh_token'):
                if token['expires_at'] <= time.time():
                    self.clear()
                return
            lease = key + ':lease'
            owner = secrets.token_urlsafe(24)
            acquired = self.store.execute(
                'INSERT INTO auth_cache(key,value,expires) VALUES(?,?,?) '
                'ON CONFLICT(key) DO UPDATE SET value=excluded.value,expires=excluded.expires '
                'WHERE auth_cache.expires <= ? RETURNING value',
                (lease, owner, time.time()+60, time.time()))
            if not acquired:
                response = jsonify(error='token_refresh_in_progress')
                response.status_code = 503
                response.headers['Retry-After'] = '1'
                return response
            stage = 'load'
            try:
                # 另一請求可能已在取得 lease 前完成換新。
                current = self.store.get(key)
                if not current:
                    self.clear()
                    return
                if current['expires_at'] > time.time()+30:
                    token = current
                else:
                    stage = 'exchange'
                    fresh = self.client.fetch_access_token(grant_type='refresh_token',
                        refresh_token=current['refresh_token'], allow_redirects=False)
                    stage = 'validate'
                    self.validate(fresh)
                    if 'refresh_token' in fresh and (not isinstance(fresh['refresh_token'], str) or not fresh['refresh_token']):
                        raise ValueError('Invalid refresh token')
                    if not self.oidc and 'id_token' in fresh:
                        raise ValueError('Unexpected ID token')
                    if self.oidc and fresh.get('id_token'):
                        claims = self.client.parse_id_token(fresh, nonce=None, leeway=0)
                        original = current['userinfo']
                        if (claims['sub'] != session['user']['sub'] or
                                ('nonce' in claims and claims['nonce'] != original.get('nonce')) or
                                ('auth_time' in claims and 'auth_time' in original and claims['auth_time'] != original['auth_time'])):
                            raise ValueError('Refresh identity changed')
                    token = dict(current, **fresh)
                    if self.oidc:
                        token['userinfo'] = current['userinfo']
                    # 不把新 ID claims 當作個資同步；原始登入身分保持固定。
                    stage = 'save'
                    row = self.store.execute('UPDATE auth_cache SET value=? WHERE key=? AND value=? AND expires>? RETURNING value',
                        (json.dumps(token), key, json.dumps(current), time.time()))
                    if not row:
                        current_app.logger.warning('Refresh persistence rejected')
                        self.clear()
                        return
            except Exception as error:
                current_app.logger.warning('Token refresh failed: stage=%s type=%s', stage, type(error).__name__)
                # 回應不明時不可重用可能已被輪替的 refresh token。
                self.clear()
                return
            finally:
                self.store.execute('DELETE FROM auth_cache WHERE key=? AND value=?', (lease, owner))
        if self.oidc and session.get('oidc_auth_token') != token:
            session['oidc_auth_token'] = token
