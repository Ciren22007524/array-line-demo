"""同一份 Flask app 的 Workers 入口，不啟動另一份登入流程。"""
import sys
from pathlib import Path
from workers import WorkerEntrypoint, wsgi

sys.path.insert(0, str(Path(__file__).parent))


def execute(sql, params):
    from flask import request
    from pyodide.ffi import run_sync
    statement = request.environ['workers.env'].SESSION_DB.prepare(sql).bind(*params)
    if sql.startswith('SELECT') or ' RETURNING ' in sql:
        row = run_sync(statement.first())
        if not row:
            return None
        return row if isinstance(row, dict) else row.to_py()
    run_sync(statement.run())


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        # cryptography 的初始化需要真實請求的 entropy context。
        from web import create_app
        from client_settings import client_config
        from sql_cache import SqlCache
        from embedded_assets import FAVICON
        if not hasattr(self, 'app'):
            self.app = create_app(config={
                'APP_ORIGIN': self.env.APP_ORIGIN,
                **client_config(lambda key: getattr(self.env, key, '')),
                **{key:getattr(self.env, key, '') for key in ('OAUTH2_AUTHORIZATION_URL', 'OAUTH2_TOKEN_URL',
                    'OAUTH2_USERINFO_URL', 'OAUTH2_REDIRECT_URI', 'OAUTH2_SCOPES')},
                'ALLOW_INSECURE_LOCAL': getattr(self.env, 'SSO_ALLOW_INSECURE_LOCAL', '0') == '1',
                'SESSION_CACHELIB': SqlCache(execute), 'FAVICON_SVG': FAVICON,
            })
        return await wsgi.fetch(self.app, request, self.env)
