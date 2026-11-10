"""同一個 Flask app 提供測試頁或產線 API；OIDC 由 Authlib 設定。"""

import os
from pathlib import Path
import secrets
import time

from flask import Flask, jsonify, redirect, request, send_file, session
from werkzeug.exceptions import HTTPException
from auth import configure_auth
from pages import page

ROOT = Path(__file__).resolve().parents[2]


def create_app(monitor=None, config=None):
    app = Flask(__name__, static_folder=None)
    app.config.update(APP_ORIGIN=os.environ.get('APP_ORIGIN', ''),
        SSO_ISSUER=os.environ.get('SSO_ISSUER', 'https://auth.cirenjhong.com'),
        SSO_CLIENT_ID=os.environ.get('SSO_CLIENT_ID', ''), SSO_CLIENT_SECRET=os.environ.get('SSO_CLIENT_SECRET', ''),
        SESSION_DIRECTORY='data/sessions', MAX_CONTENT_LENGTH=8192,
        ALLOW_INSECURE_LOCAL=os.environ.get('SSO_ALLOW_INSECURE_LOCAL') == '1')
    app.config.update(config or {})
    configure_auth(app)

    @app.before_request
    def protect():
        if session.get('user') and session.get('expiresAt', 0) <= time.time():
            session.clear()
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

    @app.after_request
    def secure(response):
        response.headers.update({'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
            'X-Frame-Options': 'DENY', 'Referrer-Policy': 'no-referrer' if request.path == '/auth/callback' else 'same-origin',
            'Content-Security-Policy': "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})
        return response

    @app.errorhandler(HTTPException)
    def http_error(error):
        return jsonify(error=error.name.lower().replace(' ', '_')), error.code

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
