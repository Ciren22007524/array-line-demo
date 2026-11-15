"""同一個 Flask app 提供測試頁或產線 API；OAuth 2.0 由 Authlib 提供。"""

from datetime import timedelta
import os
from pathlib import Path
import secrets
import time
from urllib.parse import urlsplit

from cachelib import FileSystemCache
from flask_session import Session

from flask import Flask, Response, g, jsonify, redirect, request, send_file, session
from werkzeug.exceptions import HTTPException
from auth import configure_auth
from client_settings import client_config
from pages import page
from diagnostics import event, failure, safe_url

ROOT = Path(__file__).resolve().parents[2]


def create_app(monitor=None, config=None):
    app = Flask(__name__, static_folder=None)
    app.config.update(APP_ORIGIN=os.environ.get('APP_ORIGIN', ''),
        **{key:os.environ.get(key, '') for key in ('OAUTH2_AUTHORIZATION_URL', 'OAUTH2_TOKEN_URL',
            'OAUTH2_USERINFO_URL', 'OAUTH2_REDIRECT_URI', 'OAUTH2_SCOPES')},
        SESSION_DIRECTORY='data/sessions', MAX_CONTENT_LENGTH=8192,
        ALLOW_INSECURE_LOCAL=os.environ.get('SSO_ALLOW_INSECURE_LOCAL') == '1')
    app.config.update(client_config(os.environ.get))
    app.config.update(config or {})
    event('startup.config', mode='oauth2', app_origin=safe_url(app.config['APP_ORIGIN']),
          **{key.lower():safe_url(app.config[key]) for key in ('OAUTH2_AUTHORIZATION_URL', 'OAUTH2_TOKEN_URL',
             'OAUTH2_USERINFO_URL', 'OAUTH2_REDIRECT_URI')},
          client_id=app.config['SSO_CLIENT_ID'], client_secret_configured=bool(app.config['SSO_CLIENT_SECRET']),
          scopes=app.config['OAUTH2_SCOPES'], allow_insecure_local=app.config['ALLOW_INSECURE_LOCAL'],
          client_pair='OAUTH2' if os.environ.get('OAUTH2_CLIENT_ID') or os.environ.get('OAUTH2_CLIENT_SECRET') else 'SSO/config')
    for value in (app.config['APP_ORIGIN'],):
        uri = urlsplit(value)
        local = app.config.get('ALLOW_INSECURE_LOCAL') and uri.hostname in ('127.0.0.1', 'localhost')
        if uri.scheme not in (('https', 'http') if local else ('https',)) or not uri.netloc or uri.path or uri.query or uri.fragment or uri.username or uri.password:
            raise ValueError('SSO URLs must be HTTPS origins; explicit loopback development only')
    if not app.config['SSO_CLIENT_ID'] or not app.config['SSO_CLIENT_SECRET'].strip():
        raise ValueError('SSO client ID and secret are required')
    cache = app.config.get('SESSION_CACHELIB')
    if cache is None:
        directory = Path(app.config['SESSION_DIRECTORY'])
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        cache = FileSystemCache(str(directory))
    secure = app.config['APP_ORIGIN'].startswith('https:')
    app.config.update(SESSION_TYPE='cachelib', SESSION_CACHELIB=cache,
                      SESSION_COOKIE_NAME='__Host-array_oauth2_session' if secure else 'array_oauth2_dev_session',
                      SESSION_KEY_PREFIX='oauth2-session:',
                      SESSION_COOKIE_SECURE=secure, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE='Lax', SESSION_REFRESH_EACH_REQUEST=False,
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=1))
    Session(app)

    @app.before_request
    def protect():
        if request.path.startswith('/auth/'):
            g.sso_request_id = secrets.token_hex(6)
            event('auth.request', request_id=g.sso_request_id, method=request.method, path=request.path,
                  origin=safe_url(request.host_url), session_cookie_present=app.config['SESSION_COOKIE_NAME'] in request.cookies)
        # 先導回 APP_ORIGIN，避免 localhost／127.0.0.1 別名讓 state cookie 在 callback 遺失。
        if request.path == '/auth/login' and request.method == 'GET' and request.host_url.rstrip('/') != app.config['APP_ORIGIN']:
            event('auth.canonical_redirect', request_id=g.sso_request_id, origin=safe_url(app.config['APP_ORIGIN']))
            return redirect(app.config['APP_ORIGIN'] + request.full_path.rstrip('?'))
        if request.path == '/auth/logout' and request.method != 'POST':
            return jsonify(error='method_not_allowed'), 405
        if request.path != '/auth/logout':
            response = app.extensions['token_lifecycle'].protect()
            if response is not None:
                return response
        if request.url_rule and (request.path.startswith('/api/') or request.path == '/auth/logout'):
            if not session.get('user'):
                return jsonify(error='login_required'), 401
            if request.method == 'POST':
                if request.headers.get('Origin') != app.config['APP_ORIGIN']:
                    return jsonify(error='origin_not_allowed'), 403
                csrf = request.headers.get('X-CSRF-Token') or (
                    request.form.get('csrf', '') if len(request.form.getlist('csrf')) == 1 else '')
                if not csrf or not csrf.isascii() or not secrets.compare_digest(csrf, session.get('csrfToken', '')):
                    return jsonify(error='csrf_failed'), 403

    configure_auth(app)

    @app.after_request
    def secure(response):
        if hasattr(g, 'sso_request_id'):
            event('auth.response', request_id=g.sso_request_id, status=response.status_code,
                  location=safe_url(response.headers['Location']) if 'Location' in response.headers else None)
        response.headers.update({'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
            'X-Frame-Options': 'DENY', 'Referrer-Policy': 'no-referrer' if request.endpoint == 'oauth_callback' else 'same-origin',
            'Content-Security-Policy': "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})
        return response

    @app.errorhandler(Exception)
    def http_error(error):
        if request.endpoint in ('oauth_login', 'oauth_callback'):
            failure(error, request_id=getattr(g, 'sso_request_id', None), endpoint=request.endpoint)
            session.clear()
            return (jsonify(error='sso_unavailable'), 503) if request.endpoint == 'oauth_login' else redirect('/?error=login_failed')
        if isinstance(error, HTTPException):
            return jsonify(error=error.name.lower().replace(' ', '_')), error.code
        app.logger.error('Unhandled application error', exc_info=error)
        return jsonify(error='internal_server_error'), 500

    @app.get('/')
    @app.get('/login')
    def home():
        if monitor is None:
            return page(session if session.get('user') else None, 'error' in request.args)
        if request.path == '/' and not session.get('user'):
            return redirect('/login')
        return send_file(ROOT / 'apps/equipment-monitor' / ('index.html' if request.path == '/' else 'login.html'))

    @app.get('/health')
    def health():
        return jsonify(service='array-sso-test' if monitor is None else 'array-monitor', status='up')

    @app.get('/favicon.svg')
    def favicon():
        if app.config.get('FAVICON_SVG'):
            return Response(app.config['FAVICON_SVG'], mimetype='image/svg+xml')
        return send_file(ROOT / 'apps/equipment-monitor/favicon.svg')

    @app.get('/api/me')
    @app.get('/api/auth/session')
    def identity():
        data = {key: session[key] for key in ('user', 'expiresAt')}
        if request.path == '/api/auth/session':
            data['csrfToken'] = session['csrfToken']
        return jsonify(data)

    if monitor is not None:
        @app.get('/api/state')
        def state():
            return jsonify(monitor.snapshot())

        @app.post('/api/commands/<name>')
        def command(name):
            if not request.is_json:
                return jsonify(error='Use application/json'), 415
            payload = request.get_json()
            if not isinstance(payload, dict):
                return jsonify(error='Expected object'), 400
            try:
                return jsonify(monitor.command(name, payload, actor=session['user']['sub']))
            except (ValueError, TypeError) as error:
                return jsonify(error=str(error)), getattr(error, 'status', 400)
            except Exception:
                return jsonify(error='monitor_storage_error'), 500

        @app.get('/<asset>')
        def asset(asset):
            if asset not in ('app.js', 'style.css', 'login.js'):
                return jsonify(error='not_found'), 404
            return send_file(ROOT / 'apps/equipment-monitor' / asset)
    return app
