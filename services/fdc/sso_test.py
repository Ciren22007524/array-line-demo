"""Python SSO 測試入口；沿用主程式 SSO 與 HTTP 驗證，不啟動 MES 或模擬器。"""

import argparse
from html import escape
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from auth import SSO
from monitor import ROOT, handler

TEMPLATE = json.loads((ROOT / 'apps/sso-test/page.json').read_text())['html']


def page(session, error=False):
    """僅將已驗證 session 的顯示資料填入共用版型，不輸出 token。"""
    user = session['user'] if session else None
    if user:
        content = ''.join([
            '<dl><dt>固定使用者 ID</dt><dd>', escape(user['sub']), '</dd>',
            '<dt>Email</dt><dd>', escape(user.get('email') or '未提供'), '</dd>',
            '<dt>姓名</dt><dd>', escape(user.get('name') or '未提供'), '</dd></dl>',
            '<form method="post" action="/auth/logout"><input type="hidden" name="csrf" value="',
            escape(session['csrfToken'], quote=True), '"><button type="submit">登出本站</button></form>',
        ])
    else:
        content = '<a href="/auth/login">Auth-Service 登入 →</a>'
    parts = {
        'heading': '後端 SSO 登入成功' if user else '測試集中式 SSO 登入',
        'description': '' if user else '<p>Cloudflare SSO 測試入口</p>',
        'error': '<p class="error" role="alert">登入未完成，請重新登入。<br><small>SSO_LOGIN_FAILED</small></p>' if error else '',
        'content': content,
        'footer': '' if user else '<footer>登出本站會撤銷本站 session，保留集中式 SSO 與 Google 登入。</footer>',
    }
    return re.sub(r'\{\{(\w+)\}\}', lambda match: parts[match[1]], TEMPLATE)


def test_handler(auth):
    """只增加測試頁與 /api/me；登入、回呼、Cookie、Origin／CSRF 沿用主程式。"""
    class Handler(handler(None, auth)):
        def do_GET(self):
            path = urlsplit(self.path).path
            if path in ('/', '/login'):
                try:
                    error = 'error' in parse_qs(urlsplit(self.path).query, max_num_fields=10)
                except ValueError:
                    self.reply(400, {'error': 'invalid_request'})
                    return
                data = page(self.user_session(), error).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Referrer-Policy', 'same-origin')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('X-Frame-Options', 'DENY')
                self.send_header('Content-Security-Policy', "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
                self.end_headers()
                self.wfile.write(data)
                return
            if path == '/health':
                self.reply(200, {'service': 'array-sso-test', 'status': 'up'})
                return
            if path == '/api/me':
                session = self.user_session()
                self.reply(200 if session else 401,
                           {'user': session['user'], 'expiresAt': session['expiresAt']} if session else
                           {'error': 'login_required'})
                return
            if path not in ('/auth/login', '/auth/callback', '/favicon.svg'):
                self.reply(404, {'error': 'not_found'})
                return
            super().do_GET()

        def do_POST(self):
            if urlsplit(self.path).path != '/auth/logout':
                self.reply(404, {'error': 'not_found'})
                return
            super().do_POST()
    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8083)
    parser.add_argument('--auth-database', default='data/sso-test.sqlite')
    args = parser.parse_args()
    Path(args.auth_database).resolve().parent.mkdir(parents=True, exist_ok=True)
    auth = SSO.from_env(args.auth_database)
    server = ThreadingHTTPServer((args.host, args.port), test_handler(auth))
    print(f'Python SSO test: http://{args.host}:{args.port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        auth.close()


if __name__ == '__main__':
    main()
