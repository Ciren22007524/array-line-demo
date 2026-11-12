"""OAuth 2.0 Authorization Code／PKCE；使用 auth-service 的使用者資料 API。"""
import math
import secrets
import time

from authlib.integrations.flask_client import OAuth
from flask import jsonify, redirect, request, session


def configure_auth(app):
    issuer = app.config['SSO_ISSUER'].rstrip('/')
    scopes = app.config.get('OAUTH_SCOPES', 'email profile').split()
    if not scopes or 'openid' in scopes:
        raise ValueError('OAuth 2.0 branch requires scopes without openid')
    client = OAuth(app, cache=app.config['SESSION_CACHELIB']).register('oauth2',
        client_id=app.config['SSO_CLIENT_ID'], client_secret=app.config['SSO_CLIENT_SECRET'],
        server_metadata_url=issuer+'/.well-known/openid-configuration',
        client_kwargs={'scope':' '.join(scopes), 'code_challenge_method':'S256',
                       'token_endpoint_auth_method':'client_secret_basic', 'default_timeout':8})
    client.framework.expires_in = 300

    @app.get('/auth/login')
    def oauth_login():
        metadata = client.load_server_metadata()
        if metadata.get('issuer') != issuer or any(not metadata.get(key, '').startswith(issuer+'/')
                for key in ('authorization_endpoint', 'token_endpoint', 'userinfo_endpoint')):
            raise ValueError('Invalid authorization server metadata')
        session.clear()
        return client.authorize_redirect(app.config['APP_ORIGIN']+'/auth/callback')

    @app.get('/auth/callback')
    def oauth_callback():
        if request.args.get('iss', issuer) != issuer or any(len(request.args.getlist(key)) != 1 for key in request.args):
            raise ValueError('Invalid callback parameters')
        token = client.authorize_access_token(allow_redirects=False)
        # 純 OAuth 2.0；不以 ID token／nonce／JWT 當登入依據。
        expires = token.get('expires_at', 0)
        if 'id_token' in token or not isinstance(expires, (int, float)) or not math.isfinite(expires) or expires <= time.time():
            raise ValueError('Invalid OAuth token response')
        user = client.userinfo(token=token, allow_redirects=False)
        if not isinstance(user.get('sub'), str) or not user['sub']:
            raise ValueError('Missing stable user identity')
        session.clear()
        session.update(user={key:user.get(key, '') if isinstance(user.get(key, ''), str) else ''
                             for key in ('sub', 'email', 'name')},
                       csrfToken=secrets.token_urlsafe(32), expiresAt=min(expires, time.time()+3600))
        session.permanent = True
        app.session_interface.regenerate(session)
        return redirect(app.config['APP_ORIGIN']+'/')

    @app.post('/auth/logout')
    def logout():
        session.clear()
        return jsonify(ok=True) if request.is_json else redirect('/')
