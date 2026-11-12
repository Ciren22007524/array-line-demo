"""測試頁只負責顯示；HTML／CSS 與現有 Worker 共用。"""

from html import escape
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
try:
    from embedded_assets import TEMPLATE
except ImportError:
    TEMPLATE = json.loads((ROOT / 'apps/sso-test/page.json').read_text(encoding='utf-8'))['html']

TEMPLATE = TEMPLATE.replace('ARRAY / SSO TEST', 'ARRAY / OAUTH 2.0 TEST').replace('ARRAY · SSO 測試', 'ARRAY · OAuth 2.0 測試')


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
        'heading': 'OAuth 2.0 登入成功' if user else '測試 OAuth 2.0 登入',
        'description': '' if user else '<p>OAuth 2.0 測試入口</p>',
        'error': '<p class="error" role="alert">登入未完成，請重新登入。<br><small>SSO_LOGIN_FAILED</small></p>' if error else '',
        'content': content,
        'footer': '' if user else '<footer>登出本站會撤銷本站 session，保留集中式 SSO 與 Google 登入。</footer>',
    }
    return re.sub(r'\{\{(\w+)\}\}', lambda match: parts[match[1]], TEMPLATE)

