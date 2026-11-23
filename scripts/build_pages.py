"""產生 Cloudflare Pages 用的前端靜態檔：同一份監控畫面，API 指向公開展示後端。

    python3 scripts/build_pages.py https://array-demo-api.example.workers.dev
輸出到 build/pages；Pages 專案的 build output directory 設為 build/pages。
"""
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'apps/equipment-monitor'
TARGET = ROOT / 'build/pages'


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    api = sys.argv[1].rstrip('/')
    uri = urlsplit(api)
    if uri.scheme != 'https' or not uri.netloc or uri.path or uri.query or uri.fragment or uri.username:
        raise SystemExit('API origin must be an https origin without path, e.g. https://array-demo-api.example.workers.dev')
    if TARGET.exists():
        shutil.rmtree(TARGET)
    TARGET.mkdir(parents=True)
    for name in ('index.html', 'app.js', 'style.css', 'favicon.svg'):
        shutil.copyfile(SOURCE / name, TARGET / name)
    (TARGET / 'config.js').write_text(f"window.ARRAY_API_BASE = {api!r};\n", encoding='utf-8')
    (TARGET / '_headers').write_text(
        '/*\n'
        f"  Content-Security-Policy: default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; "
        f"connect-src {api}; frame-ancestors 'none'; base-uri 'none'; form-action 'self'\n"
        '  X-Content-Type-Options: nosniff\n'
        '  X-Frame-Options: DENY\n'
        '  Referrer-Policy: same-origin\n', encoding='utf-8')
    print(f'Pages files written to {TARGET.relative_to(ROOT)} (API {api})')


if __name__ == '__main__':
    main()
