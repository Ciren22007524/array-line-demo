"""同一個 Flask app 提供測試頁或產線 API；OIDC 由 Authlib 提供。"""

from datetime import timedelta
from collections import deque
import os
import re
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
DEMO_ACTOR = {'sub': 'demo-operator', 'email': '', 'name': 'Demo Operator'}
PUBLIC_ACTOR = {'sub': 'public-demo-visitor', 'email': '', 'name': 'Demo Visitor'}
# 角色：登入即為 OPERATOR；ENGINEER_SUBS 列出的 SSO sub 另有 ENGINEER（複判放行、門檻、配方、追蹤決定）。
# 展示模式與公開展示只有一個身分，同時具備兩種角色。
ENGINEER_COMMANDS = {'release', 'settings', 'split', 'rework'}


QUALITY_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')


class RateLimiter:
    """公開展示的指令限流：每個來源與全站各自一個滑動視窗。"""
    def __init__(self, per_client, total, window=60.0, clock=time.monotonic):
        self.per_client, self.total, self.window, self.clock = per_client, total, window, clock
        self.clients, self.all = {}, deque()

    def hit(self, client):
        now = self.clock()
        bucket = self.clients.setdefault(client, deque())
        for queue in (bucket, self.all):
            while queue and queue[0] <= now - self.window:
                queue.popleft()
        if len(bucket) >= self.per_client or len(self.all) >= self.total:
            oldest = bucket[0] if len(bucket) >= self.per_client else self.all[0]
            return max(1, int(oldest + self.window - now) + 1)
        bucket.append(now)
        self.all.append(now)
        if len(self.clients) > 10000:
            self.clients = {key: value for key, value in self.clients.items() if value}
        return 0


def create_app(monitor=None, config=None):
    app = Flask(__name__, static_folder=None)
    app.config.update(APP_ORIGIN=os.environ.get('APP_ORIGIN', ''),
        OIDC_SCOPES=os.environ.get('OIDC_SCOPES', 'openid offline_access'),
        SSO_ISSUER=os.environ.get('SSO_ISSUER', ''),
        SESSION_DIRECTORY='data/sessions', MAX_CONTENT_LENGTH=8192,
        ALLOW_INSECURE_LOCAL=os.environ.get('SSO_ALLOW_INSECURE_LOCAL') == '1',
        DEMO_MODE=os.environ.get('DEMO_MODE') == '1',
        PUBLIC_DEMO=os.environ.get('PUBLIC_DEMO') == '1',
        PUBLIC_DEMO_ORIGINS=os.environ.get('PUBLIC_DEMO_ORIGINS', ''),
        PUBLIC_DEMO_IDLE_RESET=int(os.environ.get('PUBLIC_DEMO_IDLE_RESET', '600')),
        ENGINEER_SUBS=os.environ.get('ENGINEER_SUBS', ''),
        PUBLIC_DEMO_RATE=(int(os.environ.get('PUBLIC_DEMO_CLIENT_RATE', '30')), int(os.environ.get('PUBLIC_DEMO_TOTAL_RATE', '120'))))
    app.config.update(client_config(os.environ.get))
    app.config.update(config or {})
    demo, public = app.config['DEMO_MODE'], app.config['PUBLIC_DEMO']
    engineers = {value.strip() for value in app.config['ENGINEER_SUBS'].split(',') if value.strip()}
    origins = []

    def current_user():
        return g.user if public else session['user']

    def roles(user):
        if demo or public or user['sub'] in engineers:
            return ['OPERATOR', 'ENGINEER']
        return ['OPERATOR']

    def forbidden_unless_engineer():
        if 'ENGINEER' in roles(current_user()):
            return None
        return jsonify(error='forbidden_role', message='需要工程師權限（ENGINEER）'), 403
    if public:
        # 公開展示：前後分離、免登入、不使用 cookie；只接受設定的前端 origin，指令限流。
        if demo:
            raise ValueError('PUBLIC_DEMO and DEMO_MODE cannot be enabled together')
        if monitor is None:
            raise ValueError('PUBLIC_DEMO is only available for the equipment monitor')
        origins = [value.strip().rstrip('/') for value in app.config['PUBLIC_DEMO_ORIGINS'].split(',') if value.strip()]
        if not origins:
            raise ValueError('PUBLIC_DEMO_ORIGINS must list the frontend origin')
        allowed = {app.config['APP_ORIGIN'], *origins}
        limiter = RateLimiter(*app.config['PUBLIC_DEMO_RATE'])
        event('startup.public_demo', app_origin=safe_url(app.config['APP_ORIGIN']),
              frontend_origins=[safe_url(value) for value in origins], actor=PUBLIC_ACTOR['sub'],
              idle_reset_seconds=app.config['PUBLIC_DEMO_IDLE_RESET'], rate_per_minute=app.config['PUBLIC_DEMO_RATE'],
              warning='PUBLIC DEMO: no login; all visitors share one simulated line')
    elif demo:
        # 本機展示：不經 SSO，以固定 actor 記錄人工操作；只允許 loopback HTTP origin。
        if monitor is None:
            raise ValueError('DEMO_MODE is only available for the equipment monitor')
        app.config['APP_ORIGIN'] = app.config['APP_ORIGIN'] or 'http://127.0.0.1:8082'
        if urlsplit(app.config['APP_ORIGIN']).hostname not in ('127.0.0.1', 'localhost'):
            raise ValueError('DEMO_MODE requires a loopback APP_ORIGIN')
        app.config['ALLOW_INSECURE_LOCAL'] = True
        event('startup.demo_mode', app_origin=safe_url(app.config['APP_ORIGIN']), actor=DEMO_ACTOR['sub'],
              warning='DEMO MODE: SSO is disabled; bind to loopback only')
    else:
        event('startup.config', mode='oidc', issuer=safe_url(app.config['SSO_ISSUER']),
              app_origin=safe_url(app.config['APP_ORIGIN']), callback=safe_url(app.config['APP_ORIGIN']+'/auth/callback'),
              client_id=app.config['SSO_CLIENT_ID'], client_secret_configured=bool(app.config['SSO_CLIENT_SECRET']),
              scopes=app.config['OIDC_SCOPES'], allow_insecure_local=app.config['ALLOW_INSECURE_LOCAL'],
              client_pair='OIDC' if os.environ.get('OIDC_CLIENT_ID') or os.environ.get('OIDC_CLIENT_SECRET') else 'SSO/config')
    issuer = app.config['SSO_ISSUER'].rstrip('/')
    for value in ((app.config['APP_ORIGIN'],) if demo else (app.config['APP_ORIGIN'], *origins) if public
                  else (issuer, app.config['APP_ORIGIN'])):
        uri = urlsplit(value)
        local = app.config.get('ALLOW_INSECURE_LOCAL') and uri.hostname in ('127.0.0.1', 'localhost')
        if uri.scheme not in (('https', 'http') if local else ('https',)) or not uri.netloc or uri.path or uri.query or uri.fragment or uri.username or uri.password:
            raise ValueError('SSO URLs must be HTTPS origins; explicit loopback development only')
    if not (demo or public) and (not app.config['SSO_CLIENT_ID'] or not app.config['SSO_CLIENT_SECRET'].strip()):
        raise ValueError('SSO client ID and secret are required')
    cache = app.config.get('SESSION_CACHELIB')
    if cache is None:
        directory = Path(app.config['SESSION_DIRECTORY'])
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        cache = FileSystemCache(str(directory))
    secure = app.config['APP_ORIGIN'].startswith('https:')
    app.config.update(SESSION_TYPE='cachelib', SESSION_CACHELIB=cache,
                      SESSION_COOKIE_NAME='__Host-array_session' if secure else 'array_dev_session',
                      SESSION_COOKIE_SECURE=secure, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE='Lax', SESSION_REFRESH_EACH_REQUEST=False,
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=1))
    Session(app)

    @app.before_request
    def protect():
        if public:
            if request.path == '/login' or request.path.startswith('/auth/'):
                return redirect('/') if request.method == 'GET' else (jsonify(error='not_found'), 404)
            if not request.path.startswith('/api/'):
                return None
            origin = request.headers.get('Origin')
            if request.method == 'OPTIONS':
                return (Response(status=204) if origin in allowed else (jsonify(error='origin_not_allowed'), 403))
            g.user = PUBLIC_ACTOR
            if request.method == 'POST':
                # 不使用 cookie，CSRF 無從利用；仍只接受前端 origin，並限制指令頻率。
                if origin not in allowed:
                    return jsonify(error='origin_not_allowed'), 403
                # Worker 是唯一入口並帶入 CF-Connecting-IP；容器不直接對外。
                retry = limiter.hit(request.headers.get('CF-Connecting-IP') or request.remote_addr or 'unknown')
                if retry:
                    response = jsonify(error='rate_limited')
                    response.status_code = 429
                    response.headers['Retry-After'] = str(retry)
                    return response
            return None
        if demo:
            if request.method == 'GET' and request.path in ('/', '/login', '/auth/login'):
                # 統一用 APP_ORIGIN 開啟，避免 localhost／127.0.0.1 混用讓 Origin 檢查失敗。
                if request.host_url.rstrip('/') != app.config['APP_ORIGIN'] or request.path != '/':
                    return redirect(app.config['APP_ORIGIN'] + '/')
            if not session.get('user') or session.get('expiresAt', 0) <= time.time():
                session.clear()
                session.update(user=dict(DEMO_ACTOR), csrfToken=secrets.token_urlsafe(32), expiresAt=time.time() + 3600)
                session.permanent = True
        if request.path.startswith('/auth/'):
            g.sso_request_id = secrets.token_hex(6)
            event('auth.request', request_id=g.sso_request_id, method=request.method, path=request.path,
                  origin=safe_url(request.host_url), session_cookie_present=app.config['SESSION_COOKIE_NAME'] in request.cookies)
        if request.path == '/auth/login' and request.method == 'GET' and request.host_url.rstrip('/') != app.config['APP_ORIGIN']:
            event('auth.canonical_redirect', request_id=g.sso_request_id, origin=safe_url(app.config['APP_ORIGIN']))
            return redirect(app.config['APP_ORIGIN'] + request.full_path.rstrip('?'))
        if request.path == '/auth/logout' and request.method != 'POST':
            return jsonify(error='method_not_allowed'), 405
        if request.path != '/auth/logout' and not demo:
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

    if public:
        pass
    elif demo:
        @app.post('/auth/logout')
        def logout():
            session.clear()
            return jsonify(ok=True) if request.is_json else redirect('/')
    else:
        configure_auth(app)

    @app.after_request
    def secure(response):
        if public and request.path.startswith('/api/') and request.headers.get('Origin') in allowed:
            response.headers.update({'Access-Control-Allow-Origin': request.headers['Origin'], 'Vary': 'Origin',
                'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
                'Access-Control-Allow-Headers': 'Content-Type, X-CSRF-Token', 'Access-Control-Max-Age': '600'})
        if hasattr(g, 'sso_request_id'):
            event('auth.response', request_id=g.sso_request_id, status=response.status_code,
                  location=safe_url(response.headers['Location']) if 'Location' in response.headers else None)
        response.headers.update({'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
            'X-Frame-Options': 'DENY', 'Referrer-Policy': 'no-referrer' if request.endpoint == 'oidc_callback' else 'same-origin',
            'Content-Security-Policy': "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})
        return response

    @app.errorhandler(Exception)
    def http_error(error):
        if request.endpoint in ('oidc_login', 'oidc_callback'):
            failure(error, request_id=getattr(g, 'sso_request_id', None), endpoint=request.endpoint)
            session.clear()
            return (jsonify(error='sso_unavailable'), 503) if request.endpoint == 'oidc_login' else redirect('/?error=login_failed')
        if isinstance(error, HTTPException):
            return jsonify(error=error.name.lower().replace(' ', '_')), error.code
        app.logger.error('Unhandled application error', exc_info=error)
        return jsonify(error='internal_server_error'), 500

    @app.get('/')
    @app.get('/login')
    def home():
        if monitor is None:
            return page(session if session.get('user') else None, 'error' in request.args)
        if request.path == '/' and not public and not session.get('user'):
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
        if public:
            return jsonify(user=PUBLIC_ACTOR, expiresAt=None, csrfToken='', demoMode=True, publicDemo=True,
                           idleResetSeconds=app.config['PUBLIC_DEMO_IDLE_RESET'], roles=roles(PUBLIC_ACTOR))
        data = {key: session[key] for key in ('user', 'expiresAt')}
        data['roles'] = roles(session['user'])
        if demo:
            data['demoMode'] = True
        if request.path == '/api/auth/session':
            data['csrfToken'] = session['csrfToken']
        return jsonify(data)

    if monitor is not None:
        @app.get('/api/state')
        def state():
            return jsonify(monitor.snapshot())

        def quality_get(target, path):
            """畫面讀取品質服務：同源經 monitor 轉呼叫（沿用同一套登入或公開展示限制），只開放 GET。"""
            client = monitor.quality.get(target)
            if client is None:
                return jsonify(error='quality_disabled', message='未設定此品質服務'), 404
            try:
                status, body = client.get(path)
            except ValueError as error:
                return jsonify(error='quality_unavailable', message=str(error)), 503
            return jsonify(body), status

        @app.get('/api/quality/layout')
        def quality_layout():
            return quality_get('defects', '/layout')

        @app.get('/api/analytics/summary')
        def analytics_summary():
            lot_id = request.args.get('lotId', '')
            if lot_id and not QUALITY_ID.match(lot_id):
                return jsonify(error='not_found'), 404
            return quality_get('analytics', '/summary' + (f'?lotId={lot_id}' if lot_id else ''))

        @app.get('/api/analytics/lots/<lot_id>')
        def analytics_lot(lot_id):
            if not QUALITY_ID.match(lot_id):
                return jsonify(error='not_found'), 404
            return quality_get('analytics', f'/lots/{lot_id}')

        @app.get('/api/follow-up/cases')
        def follow_up_cases():
            return quality_get('followup', '/cases')

        @app.get('/api/follow-up/cases/<case_id>')
        def follow_up_case(case_id):
            if not QUALITY_ID.match(case_id):
                return jsonify(error='not_found'), 404
            return quality_get('followup', f'/cases/{case_id}')

        @app.post('/api/follow-up/cases/<case_id>/<action>')
        def follow_up_action(case_id, action):
            """人工註記與複判決定；actor 一律取自登入身分（或公開展示的固定身分），不採用前端送來的值。"""
            client = monitor.quality.get('followup')
            if client is None:
                return jsonify(error='quality_disabled', message='未設定放行後追蹤服務'), 404
            if action not in ('notes', 'review') or not QUALITY_ID.match(case_id):
                return jsonify(error='not_found'), 404
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict):
                return jsonify(error='Expected object'), 400
            if action == 'review' and (denied := forbidden_unless_engineer()):
                return denied
            body = {key: payload[key] for key in ('comment', 'decision') if key in payload}
            body['actor'] = current_user()['sub']
            try:
                status, reply = client.post(f'/cases/{case_id}/{action}', body)
            except ValueError as error:
                return jsonify(error='quality_unavailable', message=str(error)), 503
            return jsonify(reply), status

        def eap_recipes(method, path, body=None):
            if monitor.eap is None:
                return jsonify(error='recipes_unavailable', message='配方管理只在 EAP 模式提供'), 404
            try:
                status, reply = monitor.eap.call(method, path, body)
            except ValueError as error:
                return jsonify(error='eap_unavailable', message=str(error)), 503
            return jsonify(reply), status

        @app.get('/api/recipes')
        def recipes():
            return eap_recipes('GET', '/recipes')

        @app.post('/api/recipes/<ppid>/<action>')
        @app.post('/api/recipes/<ppid>/versions/<int:version>/<action>')
        def recipe_action(ppid, action, version=None):
            """RMS 操作；actor 一律取自登入身分（或公開展示的固定身分），不採用前端送來的值。"""
            allowed = ('approve',) if version is not None else ('upload', 'download')
            if action not in allowed or not QUALITY_ID.match(ppid) or (version is not None and not 0 < version < 100000):
                return jsonify(error='not_found'), 404
            if denied := forbidden_unless_engineer():
                return denied
            actor = current_user()['sub']
            path = f'/recipes/{ppid}/versions/{version}/approve' if version is not None else f'/recipes/{ppid}/{action}'
            return eap_recipes('POST', path, {'actor': actor})

        @app.get('/api/quality/<kind>/<item_id>')
        def quality_item(kind, item_id):
            if kind not in ('wafers', 'lots') or not QUALITY_ID.match(item_id):
                return jsonify(error='not_found'), 404
            return quality_get('defects', f'/{kind}/{item_id}')

        @app.post('/api/commands/<name>')
        def command(name):
            if not request.is_json:
                return jsonify(error='Use application/json'), 415
            payload = request.get_json()
            if not isinstance(payload, dict):
                return jsonify(error='Expected object'), 400
            if name in ENGINEER_COMMANDS and (denied := forbidden_unless_engineer()):
                return denied
            try:
                if public and name == 'reset':
                    monitor.reset_demo('visitor')
                    return jsonify(monitor.snapshot())
                return jsonify(monitor.command(name, payload, actor=current_user()['sub']))
            except (ValueError, TypeError) as error:
                return jsonify(error=str(error)), getattr(error, 'status', 400)
            except Exception:
                return jsonify(error='monitor_storage_error'), 500

        @app.get('/config.js')
        def frontend_config():
            # 同源提供時 API 走相對路徑；Cloudflare Pages 版本由建置腳本寫入後端網址。
            return Response("window.ARRAY_API_BASE = '';\n", mimetype='text/javascript')

        @app.get('/<asset>')
        def asset(asset):
            if asset not in ('app.js', 'style.css', 'login.js'):
                return jsonify(error='not_found'), 404
            return send_file(ROOT / 'apps/equipment-monitor' / asset)
    return app
