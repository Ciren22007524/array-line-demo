"""Flask-OIDC 自動提供登入與回呼；本站只設定 provider 和登入後的資料。"""

import logging
import secrets
import time

from flask_oidc import OpenIDConnect
from flask_oidc.signals import after_authorize, before_authorize, before_login_redirect
from flask import g, jsonify, redirect, request, session
from token_lifecycle import TokenLifecycle
from diagnostics import event, safe_url


class SessionOIDC(OpenIDConnect):
    def check_token_expiry(self):
        # web.protect 已由共享 token vault 處理，避免套件從舊 session 再換一次。
        return None


def configure_auth(app):
    """套件代管登入路由；依設定申請 scopes，沿用既有 callback URL。"""
    scopes = list(dict.fromkeys(app.config['OIDC_SCOPES'].replace(',', ' ').split()))
    if 'openid' not in scopes:
        raise ValueError('OIDC_SCOPES must include openid')
    issuer = app.config['SSO_ISSUER'].rstrip('/')
    app.config.update(
        OIDC_CLIENT_SECRETS={'web': {'issuer': issuer, 'client_id': app.config['SSO_CLIENT_ID'],
                                    'client_secret': app.config['SSO_CLIENT_SECRET']}},
        OIDC_SCOPES=' '.join(scopes), OIDC_INTROSPECTION_AUTH_METHOD='client_secret_basic',
        OIDC_OVERWRITE_REDIRECT_URI=app.config['APP_ORIGIN'] + '/auth/callback')
    # 套件的 INFO refresh 訊息會含 token，正式日誌不啟用它。
    logging.getLogger('flask_oidc').setLevel(logging.WARNING)
    oidc = SessionOIDC(app, prefix='/auth')
    client = oidc.oauth.oidc
    client.client_kwargs.update(code_challenge_method='S256', default_timeout=8, leeway=0)
    client.framework.cache = app.config['SESSION_CACHELIB']
    client.framework.expires_in = 300
    client.authorize_params = {'prompt':'consent'} if 'offline_access' in scopes else {}
    lifecycle = TokenLifecycle(app, client, oidc=True, refresh_required='offline_access' in scopes)
    app.extensions['array_oidc'] = oidc

    def prepare_login(sender, **kwargs):
        trace = getattr(g, 'sso_request_id', None)
        event('oidc.discovery.start', request_id=trace, issuer=safe_url(issuer))
        metadata = sender.load_server_metadata()
        event('oidc.discovery.result', request_id=trace, **{key:safe_url(metadata.get(key))
            for key in ('issuer', 'authorization_endpoint', 'token_endpoint', 'jwks_uri', 'userinfo_endpoint')})
        event('oidc.authorize', request_id=trace, client_id=sender.client_id, scopes=app.config['OIDC_SCOPES'],
              callback=safe_url(app.config['OIDC_OVERWRITE_REDIRECT_URI']))
        if metadata.get('issuer') != issuer or any(not metadata.get(key, '').startswith(issuer + '/')
                for key in ('authorization_endpoint', 'token_endpoint', 'jwks_uri', 'userinfo_endpoint')):
            raise ValueError('Invalid OIDC provider metadata')
        next_url = session.get('next', '/')
        lifecycle.clear()
        session['next'] = next_url

    def validate_callback(sender, **kwargs):
        state = request.args.get('state')
        key = f'_state_oidc_{state}' if state else ''
        event('oidc.callback.state', request_id=getattr(g, 'sso_request_id', None),
              origin=safe_url(request.host_url), expected_origin=safe_url(app.config['APP_ORIGIN']),
              session_cookie_present=app.config['SESSION_COOKIE_NAME'] in request.cookies,
              state_received=bool(state), session_state_present=bool(state and key in session),
              cached_state_present=bool(state and sender.framework.cache.get(key)))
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
            expiresAt=time.time() + 3600)
        lifecycle.save(token)
        event('oidc.login.success', request_id=getattr(g, 'sso_request_id', None),
              refresh_token_received=bool(token.get('refresh_token')))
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
        lifecycle.clear()
        return jsonify(ok=True) if request.is_json else redirect('/')
