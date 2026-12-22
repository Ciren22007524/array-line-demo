"""放行後追蹤服務（:8088）。

    QUALITY_SERVICE_TOKEN=… MES_SERVICE_TOKEN=… python3 services/follow-up/followup_server.py \\
        --database data/follow-up.sqlite --defects-url http://127.0.0.1:8086 \\
        --analytics-url http://127.0.0.1:8087 --mes-url http://127.0.0.1:8081

端點見 contracts/quality-api.md。
"""
import argparse
import os
from pathlib import Path
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'common'))
from flask import request
from service import Client, bad_request, create_service_app, every, iso_cutoff, json_body, retention_days, serve, service_token
from followup import Store, Tracker

CHECK_SECONDS = 10


def create_app(tracker, token):
    app = create_service_app('follow-up', token)

    @app.post('/cases')
    def open_case():
        case, created = tracker.open(json_body())
        return case, 201 if created else 200

    @app.get('/cases')
    def cases():
        status = request.args.get('status')
        if status not in (None, 'active'):
            raise bad_request('status 只接受 active')
        return {'cases': tracker.store.list(limit=50, status=status)}

    @app.get('/cases/<case_id>')
    def case(case_id):
        return tracker._case(case_id)

    @app.post('/cases/<case_id>/notes')
    def note(case_id):
        return tracker.note(case_id, json_body())

    @app.post('/cases/<case_id>/review')
    def review(case_id):
        return tracker.review(case_id, json_body())

    return app


def main():
    parser = argparse.ArgumentParser(description='Follow-up service (demo data only)')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8088)
    parser.add_argument('--database', default='follow-up.sqlite')
    parser.add_argument('--defects-url', default='http://127.0.0.1:8086')
    parser.add_argument('--analytics-url', default='http://127.0.0.1:8087')
    parser.add_argument('--mes-url', default='http://127.0.0.1:8081')
    args = parser.parse_args()
    token = service_token()
    mes_token = os.environ.get('MES_SERVICE_TOKEN', '')
    if len(mes_token) < 32:
        raise SystemExit('MES_SERVICE_TOKEN 至少需要 32 個字元')
    days = retention_days('FOLLOW_UP_RETENTION_DAYS', 180)
    Path(args.database).parent.mkdir(parents=True, exist_ok=True)
    tracker = Tracker(Store(args.database), Client(args.defects_url, token), Client(args.analytics_url, token),
                      Client(args.mes_url, mes_token, form=True))

    def loop():
        stop = threading.Event()
        while not stop.wait(CHECK_SECONDS):
            try:
                tracker.check()
            except Exception as error:  # 背景檢查失敗不影響 HTTP 服務，下個週期重試
                print('Follow-up check failed:', type(error).__name__, error, file=sys.stderr, flush=True)

    threading.Thread(target=loop, daemon=True).start()
    if days:
        def prune():
            removed = tracker.store.prune(iso_cutoff(days))
            if removed:
                print(f'Follow-up retention: removed {removed} closed cases older than {days} days', flush=True)
        every(3600, prune, 'follow-up-retention')
    serve(create_app(tracker, token), args.host, args.port)


if __name__ == '__main__':
    main()
