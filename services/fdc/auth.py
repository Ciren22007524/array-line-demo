"""OIDC Authorization Code＋PKCE；Authlib 負責 discovery、state／nonce 與 ID token 驗證。"""

import secrets
import time

from authlib.integrations.flask_client import OAuth
from flask import g, jsonify, redirect, request, session
from token_lifecycle import TokenLifecycle
from diagnostics import event, safe_url


def configure_auth(app):
    scopes = list(dict.fromkeys(app.config['OIDC_SCOPES'].replace(',', ' ').split()))
    if 'openid' not in scopes:
        raise ValueError('OIDC_SCOPES must include openid')
    app.config['OIDC_SCOPES'] = ' '.join(scopes)
    issuer = app.config['SSO_ISSUER'].rstrip('/')
    client = OAuth(app, cache=app.config['SESSION_CACHELIB']).register('oidc',
        client_id=app.config['SSO_CLIENT_ID'], client_secret=app.config['SSO_CLIENT_SECRET'],
        server_metadata_url=issuer + '/.well-known/openid-configuration',
        client_kwargs={'scope':app.config['OIDC_SCOPES'], 'code_challenge_method':'S256',
                       'token_endpoint_auth_method':'client_secret_basic', 'default_timeout':8, 'leeway':0})
    client.framework.expires_in = 300
    lifecycle = TokenLifecycle(app, client, oidc=True, refresh_required='offline_access' in scopes)

    @app.get('/auth/login')
    def oidc_login():
        trace, callback = g.sso_request_id, app.config['APP_ORIGIN'] + '/auth/callback'
        event('oidc.discovery.start', request_id=trace, issuer=safe_url(issuer))
        metadata = client.load_server_metadata()
        event('oidc.discovery.result', request_id=trace, **{key:safe_url(metadata.get(key))
            for key in ('issuer', 'authorization_endpoint', 'token_endpoint', 'jwks_uri', 'userinfo_endpoint')})
        event('oidc.authorize', request_id=trace, client_id=client.client_id, scopes=app.config['OIDC_SCOPES'],
              callback=safe_url(callback))
        if metadata.get('issuer') != issuer or any(not metadata.get(key, '').startswith(issuer + '/')
                for key in ('authorization_endpoint', 'token_endpoint', 'jwks_uri', 'userinfo_endpoint')):
            raise ValueError('Invalid OIDC provider metadata')
        lifecycle.clear()
        return client.authorize_redirect(callback, **({'prompt':'consent'} if 'offline_access' in scopes else {}))

    @app.get('/auth/callback')
    def oidc_callback():
        state = request.args.get('state')
        key = f'_state_oidc_{state}' if state else ''
        event('oidc.callback.state', request_id=g.sso_request_id,
              origin=safe_url(request.host_url), expected_origin=safe_url(app.config['APP_ORIGIN']),
              session_cookie_present=app.config['SESSION_COOKIE_NAME'] in request.cookies,
              state_received=bool(state), session_state_present=bool(state and key in session),
              cached_state_present=bool(state and client.framework.cache.get(key)))
        if request.args.get('iss', issuer) != issuer or any(len(request.args.getlist(key)) != 1 for key in request.args):
            raise ValueError('Invalid callback parameters')
        # Authlib 換碼並驗證 ID token 的簽章、iss、aud、nonce 與 exp，結果放在 token['userinfo']。
        token = client.authorize_access_token(allow_redirects=False)
        claims, user = token['userinfo'], client.userinfo(token=token)
        if not isinstance(claims.get('sub'), str) or not claims['sub'] or user.get('sub') != claims['sub'] or claims['exp'] <= time.time():
            raise ValueError('Invalid user identity')
        session.clear()
        session.update(user={key: user.get(key, '') if isinstance(user.get(key, ''), str) else ''
                             for key in ('sub', 'email', 'name')},
                       csrfToken=secrets.token_urlsafe(32), expiresAt=time.time() + 3600)
        lifecycle.save(token)
        event('oidc.login.success', request_id=g.sso_request_id,
              refresh_token_received=bool(token.get('refresh_token')))
        session.permanent = True
        app.session_interface.regenerate(session)
        return redirect(app.config['APP_ORIGIN'] + '/')

    @app.post('/auth/logout')
    def logout():
        lifecycle.clear()
        return jsonify(ok=True) if request.is_json else redirect('/')
