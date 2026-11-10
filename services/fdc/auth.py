"""Flask-OIDC 自動提供登入與回呼；本站只設定 provider 和登入後的資料。"""

import logging
import secrets
import time

from flask_oidc import OpenIDConnect
from flask_oidc.signals import after_authorize, before_authorize, before_login_redirect
from flask import jsonify, redirect, request, session


def configure_auth(app):
    """套件代管登入路由；只請求 openid，沿用既有 callback URL。"""
    issuer = app.config['SSO_ISSUER'].rstrip('/')
    app.config.update(
        OIDC_CLIENT_SECRETS={'web': {'issuer': issuer, 'client_id': app.config['SSO_CLIENT_ID'],
                                    'client_secret': app.config['SSO_CLIENT_SECRET']}},
        OIDC_SCOPES='openid', OIDC_INTROSPECTION_AUTH_METHOD='client_secret_basic',
        OIDC_OVERWRITE_REDIRECT_URI=app.config['APP_ORIGIN'] + '/auth/callback')
    # 套件的 INFO refresh 訊息會含 token，正式日誌不啟用它。
    logging.getLogger('flask_oidc').setLevel(logging.WARNING)
    oidc = OpenIDConnect(app, prefix='/auth')
    client = oidc.oauth.oidc
    client.client_kwargs.update(code_challenge_method='S256', default_timeout=8, leeway=0)
    client.framework.cache = app.config['SESSION_CACHELIB']
    client.framework.expires_in = 300
    app.extensions['array_oidc'] = oidc

    def prepare_login(sender, **kwargs):
        metadata = sender.load_server_metadata()
        if metadata.get('issuer') != issuer or any(not metadata.get(key, '').startswith(issuer + '/')
                for key in ('authorization_endpoint', 'token_endpoint', 'jwks_uri', 'userinfo_endpoint')):
            raise ValueError('Invalid OIDC provider metadata')
        next_url = session.get('next', '/')
        session.clear()
        session['next'] = next_url

    def validate_callback(sender, **kwargs):
        if request.args.get('iss', issuer) != issuer or any(len(request.args.getlist(key)) != 1 for key in request.args):
            raise ValueError('Invalid callback parameters')

    def signed_in(sender, token, **kwargs):
        claims, user = token['userinfo'], session['oidc_auth_profile']
        if not isinstance(claims.get('sub'), str) or not claims['sub'] or user.get('sub') != claims['sub'] or claims['exp'] <= time.time():
            raise ValueError('Invalid user identity')
        session.clear()
        session.update(oidc_auth_token=token, oidc_auth_profile=user,
            user={key: user.get(key, '') if isinstance(user.get(key, ''), str) else ''
                  for key in ('sub', 'email', 'name')}, csrfToken=secrets.token_urlsafe(32),
            expiresAt=min(claims['exp'], token['expires_at'], time.time() + 3600))
        session.permanent = True
        app.session_interface.regenerate(session)

    # 套件的公開 signals；不重寫 state、nonce、PKCE、換碼或 JWT 驗證。
    before_login_redirect.connect(prepare_login, sender=client, weak=False)
    before_authorize.connect(validate_callback, sender=client, weak=False)
    after_authorize.connect(signed_in, sender=client, weak=False)

    # 沿用已註冊的 callback URL，直接使用套件的回呼 view。
    app.add_url_rule('/auth/callback', 'oidc_callback', app.view_functions['oidc_auth.authorize'])

    @app.post('/auth/logout')
    def logout():
        session.clear()
        return jsonify(ok=True) if request.is_json else redirect('/')
