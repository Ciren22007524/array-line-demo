"""OAuth 2.0 Authorization Code／PKCE；使用 auth-service 的使用者資料 API。"""
import math
import secrets
import time
from urllib.parse import urlsplit

from authlib.integrations.flask_client import OAuth
from flask import g, jsonify, redirect, request, session
from token_lifecycle import TokenLifecycle
from diagnostics import event, safe_url


def configure_auth(app):
    for key in ('OAUTH2_AUTHORIZATION_URL', 'OAUTH2_TOKEN_URL', 'OAUTH2_USERINFO_URL', 'OAUTH2_REDIRECT_URI'):
        uri = urlsplit(app.config[key])
        local = app.config.get('ALLOW_INSECURE_LOCAL') and uri.hostname in ('127.0.0.1', 'localhost')
        if uri.scheme not in (('https', 'http') if local else ('https',)) or not uri.netloc or uri.username or uri.password or uri.fragment:
            raise ValueError(f'{key} must be an explicit HTTPS URL; loopback HTTP requires the local flag')
    if app.config['OAUTH2_REDIRECT_URI'] != app.config['APP_ORIGIN']+'/auth/callback':
        raise ValueError('OAUTH2_REDIRECT_URI must match APP_ORIGIN and the /auth/callback route')
    scopes = app.config['OAUTH2_SCOPES'].split()
    if not scopes or 'openid' in scopes:
        raise ValueError('Set OAUTH2_SCOPES explicitly, without openid')
    client = OAuth(app, cache=app.config['SESSION_CACHELIB']).register('oauth2',
        client_id=app.config['SSO_CLIENT_ID'], client_secret=app.config['SSO_CLIENT_SECRET'],
        authorize_url=app.config['OAUTH2_AUTHORIZATION_URL'],
        access_token_url=app.config['OAUTH2_TOKEN_URL'],
        client_kwargs={'scope':' '.join(scopes), 'code_challenge_method':'S256',
                       'token_endpoint_auth_method':'client_secret_basic', 'default_timeout':8, 'leeway':0})
    client.framework.expires_in = 300
    lifecycle = TokenLifecycle(app, client, refresh_required='offline_access' in scopes)

    @app.get('/auth/login')
    def oauth_login():
        event('oauth2.authorize', request_id=g.sso_request_id, client_id=client.client_id, scopes=' '.join(scopes),
              authorization_url=safe_url(app.config['OAUTH2_AUTHORIZATION_URL']),
              callback=safe_url(app.config['OAUTH2_REDIRECT_URI']))
        lifecycle.clear()
        return client.authorize_redirect(app.config['OAUTH2_REDIRECT_URI'], **({'prompt':'consent'} if 'offline_access' in scopes else {}))

    @app.get('/auth/callback')
    def oauth_callback():
        state = request.args.get('state')
        key = f'_state_oauth2_{state}' if state else ''
        event('oauth2.callback.state', request_id=g.sso_request_id,
              origin=safe_url(request.host_url), expected_origin=safe_url(app.config['APP_ORIGIN']),
              session_cookie_present=app.config['SESSION_COOKIE_NAME'] in request.cookies,
              state_received=bool(state), session_state_present=bool(state and key in session),
              cached_state_present=bool(state and client.framework.cache.get(key)))
        if any(len(request.args.getlist(key)) != 1 for key in request.args):
            raise ValueError('Invalid callback parameters')
        event('oauth2.token.start', request_id=g.sso_request_id, token_url=safe_url(app.config['OAUTH2_TOKEN_URL']))
        token = client.authorize_access_token(allow_redirects=False)
        # 純 OAuth 2.0；不以 ID token／nonce／JWT 當登入依據。
        expires = token.get('expires_at', 0)
        if 'id_token' in token or not isinstance(expires, (int, float)) or not math.isfinite(expires) or expires <= time.time():
            raise ValueError('Invalid OAuth token response')
        response = client.get(app.config['OAUTH2_USERINFO_URL'], token=token, allow_redirects=False, timeout=8)
        event('oauth2.userinfo.result', request_id=g.sso_request_id,
              userinfo_url=safe_url(app.config['OAUTH2_USERINFO_URL']), status=response.status_code)
        if response.status_code != 200:
            raise ValueError('OAuth2 user API did not return 200')
        user = response.json()
        if not isinstance(user, dict):
            raise ValueError('OAuth2 user API must return an object')
        if not isinstance(user.get('sub'), str) or not user['sub']:
            raise ValueError('Missing stable user identity')
        session.clear()
        session.update(user={key:user.get(key, '') if isinstance(user.get(key, ''), str) else ''
                             for key in ('sub', 'email', 'name')},
                       csrfToken=secrets.token_urlsafe(32), expiresAt=time.time()+3600)
        lifecycle.save(token)
        event('oauth2.login.success', request_id=g.sso_request_id,
              refresh_token_received=bool(token.get('refresh_token')))
        session.permanent = True
        app.session_interface.regenerate(session)
        return redirect(app.config['APP_ORIGIN']+'/')

    @app.post('/auth/logout')
    def logout():
        lifecycle.clear()
        return jsonify(ok=True) if request.is_json else redirect('/')
