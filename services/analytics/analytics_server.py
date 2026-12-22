"""統計分析服務（:8087）：向缺陷檢查服務與 MES 取資料後計算，不保存自己的資料庫。

    QUALITY_SERVICE_TOKEN=… MES_SERVICE_TOKEN=… python3 services/analytics/analytics_server.py \\
        --defects-url http://127.0.0.1:8086 --mes-url http://127.0.0.1:8081

端點見 contracts/quality-api.md。
"""
import argparse
import os
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'common'))
from flask import request
from service import Client, Unavailable, create_service_app, identifier, serve, service_token
from analytics import c_chart, hold_statistics, lot_review, panel_heatmap, pareto, yield_by_lot

CACHE_SECONDS = 5
MAX_INSPECTIONS = 500
MAX_LOTS = 100


class Sources:
    """取資料並短暫快取：畫面每次刷新不必重新讀取全部履歷。"""

    def __init__(self, defects, mes, clock=time.monotonic):
        self.defects, self.mes, self.clock = defects, mes, clock
        self.lock = threading.Lock()
        self.cache = {}

    def _cached(self, key, load):
        with self.lock:
            hit = self.cache.get(key)
            if hit and self.clock() - hit[0] < CACHE_SECONDS:
                return hit[1]
        value = load()
        with self.lock:
            self.cache[key] = (self.clock(), value)
        return value

    def inspections(self):
        def load():
            status, body = self.defects.get('/inspections', limit=MAX_INSPECTIONS)
            if status != 200:
                raise Unavailable(f'缺陷檢查服務回應 HTTP {status}')
            return body['inspections']
        return self._cached('inspections', load)

    def lots(self):
        """MES 最近的批次快照（含最近 100 筆履歷）；MES 無法連線時回傳 None，其餘統計照常提供。"""
        def load():
            status, body = self.mes.get('/lots', limit=MAX_LOTS)
            if status != 200:
                raise Unavailable(f'MES 回應 HTTP {status}')
            snapshots = []
            for summary in body['lots']:
                status, lot = self.mes.get('/lots/' + summary['lotId'])
                if status == 200:
                    snapshots.append(lot)
            return snapshots
        try:
            return self._cached('lots', load), None
        except Unavailable as error:
            return None, error.message


def create_app(sources, token):
    app = create_service_app('analytics', token)

    @app.get('/summary')
    def summary():
        lot_id = request.args.get('lotId')
        if lot_id is not None:
            identifier(lot_id, 'lotId')
        inspections = sources.inspections()
        lots, mes_error = sources.lots()
        good = sum(i['goodPanels'] for i in inspections)
        panels = sum(i['goodPanels'] + i['ngPanels'] for i in inspections)
        return {'waferCount': len(inspections), 'defectCount': sum(i['defectCount'] for i in inspections),
                'panelYield': round(good / panels, 4) if panels else None,
                'pareto': pareto(inspections), 'cChart': c_chart(inspections, exclude_lot=lot_id), 'panelHeatmap': panel_heatmap(inspections),
                'lots': yield_by_lot(inspections), 'holds': hold_statistics(lots) if lots is not None else None,
                'mesError': mes_error}

    @app.get('/lots/<lot_id>')
    def lot(lot_id):
        return lot_review(identifier(lot_id, 'lotId'), sources.inspections())

    return app


def main():
    parser = argparse.ArgumentParser(description='Analytics service (demo data only)')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8087)
    parser.add_argument('--defects-url', default='http://127.0.0.1:8086')
    parser.add_argument('--mes-url', default='http://127.0.0.1:8081')
    args = parser.parse_args()
    token = service_token()
    mes_token = os.environ.get('MES_SERVICE_TOKEN', '')
    if len(mes_token) < 32:
        raise SystemExit('MES_SERVICE_TOKEN 至少需要 32 個字元')
    sources = Sources(Client(args.defects_url, token), Client(args.mes_url, mes_token))
    serve(create_app(sources, token), args.host, args.port)


if __name__ == '__main__':
    main()
