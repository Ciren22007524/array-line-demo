"""Flask＋Authlib 的 OIDC 登入；標準流程交給套件，本站只保存使用者資料。"""

from datetime import timedelta
from pathlib import Path
import secrets
import time
from urllib.parse import urlsplit

from authlib.integrations.flask_client import OAuth
from cachelib import FileSystemCache
from flask import jsonify, redirect, request, session
from flask_session import Session


def configure_auth(app):
    """登記 OIDC 與伺服器端 session；沒有額外 scope 或 session secret 變數。"""
    issuer = app.config['SSO_ISSUER'].rstrip('/')
    for value in (issuer, app.config['APP_ORIGIN']):
        uri = urlsplit(value)
        local = app.config.get('ALLOW_INSECURE_LOCAL') and uri.hostname in ('127.0.0.1', 'localhost')
        if uri.scheme not in (('https', 'http') if local else ('https',)) or not uri.netloc or uri.path or uri.query or uri.fragment or uri.username or uri.password:
            raise ValueError('SSO URLs must be HTTPS origins; explicit loopback development only')
    if not app.config['SSO_CLIENT_ID'] or not app.config['SSO_CLIENT_SECRET'].strip():
        raise ValueError('SSO client ID and secret are required')
    directory = Path(app.config['SESSION_DIRECTORY'])
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    secure = app.config['APP_ORIGIN'].startswith('https:')
    app.config.update(SESSION_TYPE='cachelib', SESSION_CACHELIB=FileSystemCache(str(directory)),
                      SESSION_COOKIE_NAME='__Host-array_session' if secure else 'array_dev_session',
                      SESSION_COOKIE_SECURE=secure, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE='Lax', SESSION_REFRESH_EACH_REQUEST=False,
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=1))
    Session(app)
    oidc = OAuth(app, cache=app.config['SESSION_CACHELIB']).register('sso', client_id=app.config['SSO_CLIENT_ID'],
        client_secret=app.config['SSO_CLIENT_SECRET'],
        server_metadata_url=issuer + '/.well-known/openid-configuration',
        client_kwargs={'scope': 'openid', 'code_challenge_method': 'S256',
                       'token_endpoint_auth_method': 'client_secret_basic', 'default_timeout': 8})
    oidc.framework.expires_in = 300

    def check_provider():
        metadata = oidc.load_server_metadata()
        if metadata.get('issuer') != issuer or any(not metadata.get(key, '').startswith(issuer + '/')
                for key in ('authorization_endpoint', 'token_endpoint', 'jwks_uri', 'userinfo_endpoint')):
            raise ValueError('Invalid OIDC provider metadata')

    @app.get('/auth/login')
    def login():
        try:
            check_provider()
            session.clear()
            return oidc.authorize_redirect(app.config['APP_ORIGIN'] + '/auth/callback')
        except Exception:
            return jsonify(error='sso_unavailable'), 503

    @app.get('/auth/callback')
    def callback():
        try:
            if request.args.get('iss', issuer) != issuer or any(len(request.args.getlist(key)) != 1 for key in request.args):
                raise ValueError('Duplicate callback parameter')
            check_provider()
            token = oidc.authorize_access_token(claims_options={'iss': {'value': issuer}},
                                                leeway=30, allow_redirects=False)
            claims = token['userinfo']  # Authlib 已驗證 ID token、state 與 nonce。
            user = oidc.userinfo(token=token, allow_redirects=False)
            if not isinstance(claims.get('sub'), str) or not claims['sub'] or user.get('sub') != claims['sub'] or claims['exp'] <= time.time():
                raise ValueError('Invalid user identity')
            session.clear()
            session.update(user={key: user.get(key, '') if isinstance(user.get(key, ''), str) else ''
                                 for key in ('sub', 'email', 'name')}, csrfToken=secrets.token_urlsafe(32),
                           expiresAt=min(claims['exp'], time.time() + 3600))
            session.permanent = True
            app.session_interface.regenerate(session)
            return redirect('/')
        except Exception:
            session.clear()
            return redirect('/?error=login_failed')

    @app.post('/auth/logout')
    def logout():
        session.clear()
        return jsonify(ok=True) if request.is_json else redirect('/')
