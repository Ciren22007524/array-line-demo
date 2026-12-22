"""品質服務（缺陷檢查、統計分析、放行後追蹤）共用的 HTTP 骨架。

- 除 /health 外都要 `Authorization: Bearer <QUALITY_SERVICE_TOKEN>`；只供內部服務互相呼叫，不對外公開。
- 錯誤一律回 `{"error": "代碼", "message": "說明"}`，與 MES 相同。
- 呼叫其他內部服務不經代理（ProxyHandler({})），逾時短，失敗以 Unavailable 回報。
"""
from datetime import datetime, timedelta, timezone
import hmac
import json
import os
import re
import sys
import threading
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException

IDENTIFIER = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
MIN_TOKEN = 32


class ServiceError(Exception):
    def __init__(self, status, error, message=''):
        super().__init__(message or error)
        self.status, self.error, self.message = status, error, message


class Unavailable(ServiceError):
    def __init__(self, message):
        super().__init__(503, 'upstream_unavailable', message)


def bad_request(message):
    return ServiceError(400, 'invalid_request', message)


def identifier(value, name):
    if not isinstance(value, str) or not IDENTIFIER.match(value):
        raise bad_request(f'{name} 須為 1–64 個英數字元，可含 . _ -')
    return value


def service_token(environ=os.environ):
    token = environ.get('QUALITY_SERVICE_TOKEN', '')
    if len(token) < MIN_TOKEN:
        raise SystemExit(f'QUALITY_SERVICE_TOKEN 至少需要 {MIN_TOKEN} 個字元')
    return token


def create_service_app(name, token):
    app = Flask(name)
    app.config['MAX_CONTENT_LENGTH'] = 256 * 1024
    app.json.ensure_ascii = False
    expected = ('Bearer ' + token).encode()

    @app.before_request
    def authenticate():
        if request.path == '/health':
            return None
        supplied = request.headers.get('Authorization', '').encode()
        if not hmac.compare_digest(supplied, expected):
            return jsonify(error='unauthorized', message='需要內部服務 token'), 401
        if request.method == 'POST' and not request.is_json:
            return jsonify(error='unsupported_media_type', message='請使用 application/json'), 415
        return None

    @app.get('/health')
    def health():
        return {'service': name, 'status': 'up'}

    @app.errorhandler(ServiceError)
    def service_error(error):
        body = {'error': error.error}
        if error.message:
            body['message'] = error.message
        return jsonify(body), error.status

    @app.errorhandler(HTTPException)
    def http_error(error):
        codes = {404: 'not_found', 405: 'method_not_allowed', 413: 'body_too_large', 400: 'invalid_request'}
        return jsonify(error=codes.get(error.code, 'http_error'), message=error.description), error.code

    @app.after_request
    def no_store(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    return app


def json_body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise bad_request('本文須為 JSON 物件')
    return body


def page_args(default=50, maximum=200):
    try:
        limit = int(request.args.get('limit', default))
        offset = int(request.args.get('offset', 0))
    except ValueError:
        raise bad_request('limit／offset 須為整數') from None
    if not 1 <= limit <= maximum or offset < 0:
        raise bad_request(f'limit 須為 1–{maximum}，offset ≥ 0')
    return limit, offset


class Client:
    """呼叫內部 JSON 服務（品質服務彼此之間）或 MES（form 編碼）。"""

    def __init__(self, base, token, timeout=5, form=False):
        self.base = base.rstrip('/')
        self.token = token
        self.timeout = timeout
        self.form = form
        self.opener = build_opener(ProxyHandler({}))

    def call(self, method, path, body=None, query=None):
        url = self.base + path + ('?' + urlencode(query) if query else '')
        headers = {'Authorization': 'Bearer ' + self.token} if self.token else {}
        data = None
        if body is not None:
            data = (urlencode(body) if self.form else json.dumps(body)).encode()
            headers['Content-Type'] = 'application/x-www-form-urlencoded' if self.form else 'application/json'
        try:
            with self.opener.open(Request(url, data=data, headers=headers, method=method), timeout=self.timeout) as response:
                return response.status, json.loads(response.read() or b'{}')
        except HTTPError as error:
            try:
                return error.code, json.loads(error.read() or b'{}')
            except ValueError:
                return error.code, {}
        except (URLError, OSError, ValueError) as error:
            raise Unavailable(f'無法連線 {self.base}：{type(error).__name__}') from None

    def get(self, path, **query):
        return self.call('GET', path, query=query or None)

    def post(self, path, body):
        return self.call('POST', path, body)


def serve(app, host, port):
    from waitress import serve as waitress_serve
    waitress_serve(app, host=host, port=port, threads=4, ident=None)


PRUNE_BATCH = 5000


def retention_days(name, default):
    """保留天數：0 代表永久保留；其他值須為 1–3650。"""
    raw = os.environ.get(name, str(default))
    try:
        days = int(raw)
    except ValueError:
        raise SystemExit(f'{name} 須為整數天數') from None
    if not 0 <= days <= 3650:
        raise SystemExit(f'{name} 須為 0（永久保留）或 1–3650')
    return days


def iso_cutoff(days, now=None):
    """與 utc_now 同格式（毫秒、Z）的切點字串，可直接以字串比較。"""
    now = now or datetime.now(timezone.utc)
    return (now - timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def every(seconds, action, name):
    """背景定期執行；啟動時先跑一次。失敗只記錄，下個週期重試。"""
    def loop():
        stop = threading.Event()
        while True:
            try:
                action()
            except Exception as error:
                print(f'{name} failed:', type(error).__name__, error, file=sys.stderr, flush=True)
            if stop.wait(seconds):
                return
    threading.Thread(target=loop, daemon=True, name=name).start()
