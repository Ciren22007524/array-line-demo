"""缺陷檢查服務（:8086）。

    QUALITY_SERVICE_TOKEN=… python3 services/defect-inspection/defects_server.py --database data/defects.sqlite

端點見 contracts/quality-api.md。
"""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'common'))
from service import (ServiceError, create_service_app, every, identifier, iso_cutoff, json_body, page_args,
                     retention_days, serve, service_token)
from defects import PANELS, SUBSTRATE, Store, lot_summary, summarize, validate


def create_app(store, token):
    app = create_service_app('defect-inspection', token)

    @app.post('/inspections')
    def add():
        record, created = store.add(validate(json_body()))
        return summarize(record, detail=True), 201 if created else 200

    @app.get('/inspections')
    def recent():
        limit, offset = page_args(default=50, maximum=500)
        records, total = store.recent(limit, offset)
        return {'inspections': [summarize(r) for r in records], 'total': total, 'limit': limit, 'offset': offset}

    @app.get('/wafers/<wafer_id>')
    def wafer(wafer_id):
        record = store.latest_for_wafer(identifier(wafer_id, 'waferId'))
        if record is None:
            raise ServiceError(404, 'wafer_not_found', '此片尚無檢查結果')
        return summarize(record, detail=True)

    @app.get('/lots/<lot_id>')
    def lot(lot_id):
        return lot_summary(identifier(lot_id, 'lotId'), store.lot(lot_id))

    @app.get('/layout')
    def layout():
        return {'substrate': SUBSTRATE, 'panels': PANELS}

    return app


def main():
    parser = argparse.ArgumentParser(description='Defect inspection service (demo data only)')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8086)
    parser.add_argument('--database', default='defects.sqlite')
    args = parser.parse_args()
    token = service_token()
    days = retention_days('DEFECT_RETENTION_DAYS', 90)
    Path(args.database).parent.mkdir(parents=True, exist_ok=True)
    store = Store(args.database)
    if days:
        def prune():
            removed = store.prune(iso_cutoff(days))
            if removed:
                print(f'Defect retention: removed {removed} inspections older than {days} days', flush=True)
        every(3600, prune, 'defect-retention')
    serve(create_app(store, token), args.host, args.port)


if __name__ == '__main__':
    main()
