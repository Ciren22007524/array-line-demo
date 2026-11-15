"""打包共用 Flask 程式與現有頁面資產，不複製維護另一份登入。"""
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
target = ROOT / 'cloudflare/python-app/.worker-build'
target.mkdir(parents=True, exist_ok=True)
for name in ('web.py', 'client_settings.py', 'auth.py', 'pages.py', 'sql_cache.py', 'token_lifecycle.py', 'diagnostics.py'):
    shutil.copyfile(ROOT / 'services/fdc' / name, target / name)
shutil.copyfile(ROOT / 'cloudflare/python-app/worker.py', target / 'worker.py')
html = json.loads((ROOT / 'apps/sso-test/page.json').read_text(encoding='utf-8'))['html']
svg = (ROOT / 'apps/equipment-monitor/favicon.svg').read_text(encoding='utf-8')
(target / 'embedded_assets.py').write_text(f'TEMPLATE = {html!r}\nFAVICON = {svg!r}\n', encoding='utf-8')
print('Packaged shared Flask sources and existing SSO assets')
