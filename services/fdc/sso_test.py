"""只啟動 Flask SSO 測試頁，不需要 Java 或 MES。"""

import argparse
from pathlib import Path
from dotenv import load_dotenv
from urllib.parse import urlsplit
from waitress import serve
from web import create_app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8083)
    parser.add_argument('--session-directory', default='data/sessions')
    parser.add_argument('--env-file', default=str(Path(__file__).resolve().parents[2] / '.env'))
    args = parser.parse_args()
    load_dotenv(args.env_file, encoding='utf-8-sig', override=False)
    app = create_app(config={'SESSION_DIRECTORY': args.session_directory})
    print(f'SSO test: http://{args.host}:{args.port}', flush=True)
    serve(app, host=args.host, port=args.port, url_scheme=urlsplit(app.config['APP_ORIGIN']).scheme)


if __name__ == '__main__':
    main()
