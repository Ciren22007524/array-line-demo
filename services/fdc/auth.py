"""後端 OIDC、一次性登入交易與不透明 session；token 不交給瀏覽器。"""

import hashlib
from http.cookies import SimpleCookie
import json
import math
import os
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import urlsplit

from authlib.integrations.requests_client import OAuth2Session
from authlib.oidc.core import CodeIDToken
from joserfc import jwt
from joserfc.jwk import KeySet
import requests


class AuthenticationError(Exception):
    pass


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class SSO:
    def __init__(self, database, issuer, client_id, origin, insecure_local=False, clock=time.time,
                 *, client_secret='', scopes=''):
        self.clock = clock
        self.issuer = issuer.rstrip('/')
        self.origin = origin.rstrip('/')
        self.client_id = client_id
        self.redirect_uri = self.origin + '/auth/callback'
        self.secure = urlsplit(self.origin).scheme == 'https'
        for value in (self.origin, self.issuer):
            uri = urlsplit(value)
            local = insecure_local and uri.scheme == 'http' and uri.hostname in ('localhost', '127.0.0.1')
            if (not uri.netloc or uri.path or uri.query or uri.fragment or uri.username or uri.password
                    or not (uri.scheme == 'https' or local)):
                raise ValueError('SSO URLs must be HTTPS origins; explicit loopback development only')
        if not client_id or len(client_id) > 128:
            raise ValueError('SSO client id required')
        if not isinstance(client_secret, str) or not client_secret.strip():
            raise ValueError('SSO client secret required')
        if not isinstance(scopes, str) or any(not re.fullmatch(r'[\x21\x23-\x5B\x5D-\x7E]+', value) for value in scopes.split()):
            raise ValueError('Invalid SSO scopes')
        self.scopes = ' '.join(dict.fromkeys(['openid', *scopes.split()]))
        self.client_secret = client_secret
        self.cookie_name = '__Host-array_session' if self.secure else 'array_dev_session'
        self.transaction_cookie = '__Host-array_login' if self.secure else 'array_dev_login'
        self.lock = threading.RLock()
        self.db = sqlite3.connect(database, check_same_thread=False)
        os.chmod(database, 0o600)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('CREATE TABLE IF NOT EXISTS login (id TEXT PRIMARY KEY, state TEXT, nonce TEXT, verifier TEXT, expires REAL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, identity TEXT, csrf TEXT, token TEXT, expires REAL)')
        # Older builds stored tokens; no current operation needs to retain them.
        self.db.execute('UPDATE sessions SET token=NULL WHERE token IS NOT NULL')
        self.db.commit()
        self.metadata = None
        self.metadata_until = 0
        self.keys = None
        self.keys_until = 0

    @classmethod
    def from_env(cls, database):
        # 未設定時拒絕啟動，不以展示模式略過登入。
        return cls(database, os.environ.get('SSO_ISSUER', 'https://auth.cirenjhong.com'),
                   os.environ.get('SSO_CLIENT_ID', ''), os.environ.get('APP_ORIGIN', ''),
                   os.environ.get('SSO_ALLOW_INSECURE_LOCAL') == '1',
                   client_secret=os.environ.get('SSO_CLIENT_SECRET', ''),
                   scopes=os.environ.get('SSO_SCOPES', ''))

    def cookie(self, name, value, seconds):
        return f'{name}={value}; Path=/; Max-Age={seconds}; HttpOnly; SameSite=Lax' + ('; Secure' if self.secure else '')

    def read_cookie(self, header, name):
        try:
            cookies = SimpleCookie()
            cookies.load(header or '')
            value = cookies[name].value if name in cookies else ''
            return value if len(value) <= 128 else ''
        except Exception:
            return ''

    def provider(self):
        with self.lock:
            if self.metadata and self.clock() < self.metadata_until:
                return self.metadata
            response = requests.get(self.issuer + '/.well-known/openid-configuration', timeout=8,
                                    allow_redirects=False)
            response.raise_for_status()
            if response.status_code != 200:
                raise AuthenticationError('discovery_unavailable')
            result = response.json()
            if result.get('issuer') != self.issuer:
                raise AuthenticationError('issuer_mismatch')
            for name in ('authorization_endpoint', 'token_endpoint', 'jwks_uri', 'userinfo_endpoint'):
                endpoint = urlsplit(result.get(name, ''))
                if (endpoint.scheme, endpoint.netloc) != (urlsplit(self.issuer).scheme, urlsplit(self.issuer).netloc) or endpoint.fragment or endpoint.username or endpoint.password:
                    raise AuthenticationError('invalid_provider_endpoint')
            if ('S256' not in result.get('code_challenge_methods_supported', [])
                    or 'RS256' not in result.get('id_token_signing_alg_values_supported', [])
                    or 'client_secret_basic' not in result.get('token_endpoint_auth_methods_supported', [])):
                raise AuthenticationError('unsupported_provider')
            self.metadata, self.metadata_until = result, self.clock() + 300
            return result

    def keyset(self, force=False):
        with self.lock:
            if force or self.keys is None or self.clock() >= self.keys_until:
                response = requests.get(self.provider()['jwks_uri'], timeout=8, allow_redirects=False)
                response.raise_for_status()
                if response.status_code != 200:
                    raise AuthenticationError('jwks_unavailable')
                self.keys = KeySet.import_key_set(response.json())
                self.keys_until = self.clock() + 300
            return self.keys

    def begin(self, cookie_header):
        metadata = self.provider()
        transaction, state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(4))
        client = OAuth2Session(self.client_id, self.client_secret, redirect_uri=self.redirect_uri,
                               scope=self.scopes, code_challenge_method='S256',
                               token_endpoint_auth_method='client_secret_basic')
        url, _ = client.create_authorization_url(metadata['authorization_endpoint'], state=state,
                                                 nonce=nonce, code_verifier=verifier)
        old = self.read_cookie(cookie_header, self.transaction_cookie)
        with self.lock, self.db:
            self.db.execute('DELETE FROM login WHERE expires<=? OR id=?', (self.clock(), digest(old)))
            self.db.execute('DELETE FROM sessions WHERE expires<=?', (self.clock(),))
            self.db.execute('INSERT INTO login VALUES(?,?,?,?,?)',
                            (digest(transaction), state, nonce, verifier, self.clock() + 300))
        return url, self.cookie(self.transaction_cookie, transaction, 300)

    def callback(self, cookie_header, params):
        transaction = self.read_cookie(cookie_header, self.transaction_cookie)
        with self.lock, self.db:
            row = self.db.execute('SELECT state,nonce,verifier,expires FROM login WHERE id=?',
                                  (digest(transaction),)).fetchone()
            # 任一回呼都消耗交易，禁止授權碼重放及錯誤後重試同一交易。
            self.db.execute('DELETE FROM login WHERE id=?', (digest(transaction),))
        if (not row or row[3] <= self.clock() or not isinstance(params.get('state'), str)
                or not secrets.compare_digest(row[0], params['state']) or 'error' in params
                or ('iss' in params and params['iss'] != self.issuer)
                or not isinstance(params.get('code'), str) or not params['code'] or len(params['code']) > 4096):
            raise AuthenticationError('invalid_login_transaction')
        client = OAuth2Session(self.client_id, self.client_secret, redirect_uri=self.redirect_uri,
                               token_endpoint_auth_method='client_secret_basic', default_timeout=8)
        token = client.fetch_token(self.provider()['token_endpoint'], code=params['code'],
                                   code_verifier=row[2], grant_type='authorization_code', allow_redirects=False)
        if not isinstance(token.get('id_token'), str) or not isinstance(token.get('access_token'), str):
            raise AuthenticationError('invalid_token_response')
        try:
            decoded = jwt.decode(token['id_token'], self.keyset(), algorithms=['RS256'])
        except Exception:
            # 金鑰輪替只重抓一次；失敗仍拒絕登入。
            decoded = jwt.decode(token['id_token'], self.keyset(force=True), algorithms=['RS256'])
        claims = CodeIDToken(decoded.claims, decoded.header,
                             options={'iss': {'essential': True, 'value': self.issuer},
                                      'aud': {'essential': True, 'value': self.client_id}},
                             params={'nonce': row[1], 'client_id': self.client_id,
                                     'access_token': token['access_token']})
        claims.validate(now=int(self.clock()), leeway=30)
        for key in ('iat', 'exp'):
            if isinstance(claims.get(key), bool) or not isinstance(claims.get(key), (int, float)) or not math.isfinite(claims[key]):
                raise AuthenticationError('invalid_claim_type')
        if (not isinstance(claims.get('sub'), str) or not claims['sub']
                or claims['iat'] > self.clock() + 30 or claims['exp'] <= self.clock()):
            raise AuthenticationError('invalid_identity')
        response = requests.get(self.provider()['userinfo_endpoint'], timeout=8, allow_redirects=False,
                                headers={'Authorization': 'Bearer ' + token['access_token']})
        if response.status_code != 200:
            raise AuthenticationError('userinfo_unavailable')
        profile = response.json()
        if (not isinstance(profile, dict) or not isinstance(profile.get('sub'), str)
                or profile['sub'] != claims['sub']):
            raise AuthenticationError('userinfo_subject_mismatch')
        identity = {'sub': claims['sub'], 'email': profile.get('email') if isinstance(profile.get('email'), str) else '',
                    'name': profile.get('name') if isinstance(profile.get('name'), str) else ''}
        session, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        expires = min(claims['exp'], self.clock() + 3600)
        old = self.read_cookie(cookie_header, self.cookie_name)
        with self.lock, self.db:
            self.db.execute('DELETE FROM sessions WHERE id=?', (digest(old),))
            self.db.execute('INSERT INTO sessions VALUES(?,?,?,?,?)',
                            (digest(session), json.dumps(identity), csrf, None, expires))
        return [self.cookie(self.cookie_name, session, int(expires - self.clock())),
                self.cookie(self.transaction_cookie, '', 0)]

    def session(self, header):
        value = self.read_cookie(header, self.cookie_name)
        with self.lock:
            row = self.db.execute('SELECT identity,csrf,expires FROM sessions WHERE id=?', (digest(value),)).fetchone()
        return dict(user=json.loads(row[0]), csrfToken=row[1], expiresAt=row[2]) if row and row[2] > self.clock() else None

    def logout(self, header):
        value = self.read_cookie(header, self.cookie_name)
        with self.lock, self.db:
            self.db.execute('DELETE FROM sessions WHERE id=?', (digest(value),))
        return self.cookie(self.cookie_name, '', 0)

    def close(self):
        self.db.close()
