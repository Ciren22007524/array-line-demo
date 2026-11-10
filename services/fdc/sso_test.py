"""只啟動 Flask SSO 測試頁，不需要 Java 或 MES。"""

import argparse
import logging
from web import create_app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8083)
    parser.add_argument('--session-directory', default='data/sessions')
    args = parser.parse_args()
    logging.getLogger('werkzeug').disabled = True  # 不記錄含授權碼的 callback URL。
    create_app(config={'SESSION_DIRECTORY': args.session_directory}).run(host=args.host, port=args.port, debug=False)


if __name__ == '__main__':
    main()
