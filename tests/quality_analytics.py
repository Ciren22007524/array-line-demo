"""統計分析：Pareto、c 管制圖與判讀規則、批次評估、hold 統計，以及服務端點與資料來源快取。"""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/analytics'))
sys.path.insert(0, str(ROOT / 'services/fdc'))
sys.path.insert(0, str(ROOT / 'tests'))
from analytics import (c_chart, control_limits, hold_category, hold_statistics, lot_review, panel_heatmap, pareto,
                       violations, yield_by_lot)
import analytics_server
from service import Unavailable

TOKEN = 'test-quality-token-0123456789abcdef'
AUTH = {'Authorization': 'Bearer ' + TOKEN}


def wafer(lot, n, count, ng=0, minute=0, by_type=None, by_panel=None):
    return {'lotId': lot, 'waferId': f'{lot}-{n:02}', 'defectCount': count, 'goodPanels': 6 - ng, 'ngPanels': ng,
            'inspectedAt': f'2026-12-22T00:{minute:02}:{n:02}Z', 'byType': by_type or {'PARTICLE': count},
            'byPanel': by_panel or {}}


def baseline(lots=4):
    return [wafer(f'L{l}', n, (l + n) % 3, minute=l) for l in range(lots) for n in (1, 2, 3)]


class StatisticsTest(unittest.TestCase):
    def test_pareto_sorts_by_count_and_accumulates(self):
        result = pareto([wafer('A', 1, 3, by_type={'PARTICLE': 2, 'OPEN': 1}), wafer('A', 2, 2, by_type={'MURA': 2})])
        self.assertEqual(result['total'], 5)
        self.assertEqual([r['type'] for r in result['rows']], ['MURA', 'PARTICLE', 'OPEN'])
        self.assertEqual([r['cumulative'] for r in result['rows']], [0.4, 0.8, 1.0])
        self.assertEqual(pareto([]), {'total': 0, 'rows': []})

    def test_c_chart_limits_need_a_minimum_baseline(self):
        self.assertIsNone(control_limits([1, 2, 3, 4]))
        limits = control_limits([4, 4, 4, 4, 4])
        self.assertEqual((limits['center'], limits['ucl'], limits['lcl']), (4.0, 10.0, 0.0))
        self.assertEqual(control_limits([0] * 5)['ucl'], 0.0)

    def test_rules_flag_points_beyond_ucl_and_long_runs(self):
        limits = {'center': 2.0, 'ucl': 6.0, 'lcl': 0.0}
        points = [{'waferId': f'W{i}', 'defectCount': v} for i, v in enumerate([7, 1, 3, 3, 3, 3, 3, 3, 3, 3, 2])]
        found = violations(points, limits)
        self.assertEqual(found[0], {'index': 0, 'waferId': 'W0', 'rule': 'BEYOND_UCL'})
        runs = [v for v in found if v['rule'] == 'RUN_ABOVE_CENTER']
        self.assertEqual([v['index'] for v in runs], [9])  # 第 2..9 點連續 8 點在中心線上方；第 10 點等於中心線，連續中斷
        self.assertEqual(violations(points, None), [])

    def test_c_chart_orders_by_time_and_keeps_a_window(self):
        data = baseline() + [wafer('BAD', 1, 15, minute=59)]
        chart = c_chart(data, window=10)
        self.assertEqual(len(chart['points']), 10)
        self.assertEqual(chart['points'][-1]['waferId'], 'BAD-01')
        self.assertIn({'index': 9, 'waferId': 'BAD-01', 'rule': 'BEYOND_UCL'}, chart['violations'])

    def test_c_chart_can_exclude_the_lot_under_review_from_its_limits(self):
        data = baseline(2) + [wafer('BAD', n, 9, minute=59) for n in (1, 2, 3)]
        included = c_chart(data)
        excluded = c_chart(data, exclude_lot='BAD')
        self.assertEqual(included['violations'], [])  # 異常批次佔一半資料，把界限撐大
        self.assertEqual(excluded['limits']['excludedLot'], 'BAD')
        self.assertEqual([v['waferId'] for v in excluded['violations']], ['BAD-01', 'BAD-02', 'BAD-03'])

    def test_lot_review_uses_other_lots_as_the_baseline(self):
        data = baseline() + [wafer('BAD', n, 14, ng=2, minute=59) for n in (1, 2, 3)]
        review = lot_review('BAD', data)
        self.assertEqual(review['status'], 'OUT_OF_CONTROL')
        self.assertEqual(len(review['violations']), 3)
        self.assertEqual(review['panelYield'], round(12 / 18, 4))
        self.assertEqual(lot_review('L1', data)['status'], 'IN_CONTROL')
        self.assertEqual(lot_review('NONE', data)['status'], 'NO_DATA')
        self.assertEqual(lot_review('BAD', [wafer('BAD', 1, 14)])['status'], 'INSUFFICIENT_BASELINE')

    def test_yield_by_lot_and_panel_heatmap(self):
        rows = yield_by_lot([wafer('A', 1, 1, ng=1, by_panel={'P1': 1}), wafer('A', 2, 0, by_panel={'P1': 2, 'P2': 0}),
                             wafer('B', 1, 0, minute=5)])
        self.assertEqual([r['lotId'] for r in rows], ['A', 'B'])
        self.assertEqual(rows[0]['panelYield'], round(11 / 12, 4))
        self.assertEqual(panel_heatmap([wafer('A', 1, 1, by_panel={'P1': 1}), wafer('A', 2, 0, by_panel={'P1': 2, 'P2': 0})]),
                         {'P1': 3, 'P2': 0})

    def test_hold_statistics_from_mes_history(self):
        def entry(seq, kind, at, reason=''):
            return {'sequence': seq, 'type': kind, 'at': f'2026-12-22T00:00:{at:02}Z', 'reason': reason}
        lots = [
            {'status': 'COMPLETED', 'history': [entry(1, 'CREATE', 0), entry(2, 'HOLD', 10, '展示 FDC：展示溫度超出設定上下限'),
                                                entry(3, 'RELEASE', 40), entry(4, 'PASS', 50)]},
            {'status': 'COMPLETED', 'history': [entry(1, 'CREATE', 0), entry(2, 'PASS', 30)]},
            {'status': 'HELD', 'history': [entry(1, 'CREATE', 0), entry(2, 'HOLD', 5, '展示 FDC：配方檢查未通過')]},
        ]
        stats = hold_statistics(lots)
        self.assertEqual((stats['lots'], stats['heldLots'], stats['holds']), (3, 2, 2))
        self.assertEqual(stats['byCategory'], {'MEASUREMENT': 1, 'RECIPE': 1})
        self.assertEqual((stats['averageHoldSeconds'], stats['averageCycleSeconds']), (30.0, 40.0))
        self.assertEqual(hold_statistics([])['holdRate'], None)
        self.assertEqual(hold_category('展示 FDC：Sensor 心跳逾時'), 'STALE')
        self.assertEqual(hold_category('其他'), 'OTHER')


class FakeClient:
    def __init__(self, routes):
        self.routes, self.calls, self.down = routes, 0, False

    def get(self, path, **query):
        self.calls += 1
        if self.down:
            raise Unavailable('offline')
        return self.routes[path]


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        data = baseline() + [wafer('BAD', n, 14, ng=2, minute=59) for n in (1, 2, 3)]
        self.defects = FakeClient({'/inspections': (200, {'inspections': data})})
        lot = {'lotId': 'L1', 'status': 'COMPLETED', 'history': [
            {'sequence': 1, 'type': 'CREATE', 'at': '2026-12-22T00:00:00Z'},
            {'sequence': 2, 'type': 'PASS', 'at': '2026-12-22T00:01:00Z'}]}
        self.mes = FakeClient({'/lots': (200, {'lots': [{'lotId': 'L1'}]}), '/lots/L1': (200, lot)})
        sources = analytics_server.Sources(self.defects, self.mes, clock=lambda: self.now)
        self.client = analytics_server.create_app(sources, TOKEN).test_client()

    def test_summary_combines_quality_and_mes(self):
        self.assertEqual(self.client.get('/summary').status_code, 401)
        body = self.client.get('/summary', headers=AUTH).get_json()
        self.assertEqual(body['waferCount'], 15)
        self.assertEqual(body['holds']['averageCycleSeconds'], 60.0)
        self.assertTrue(any(v['rule'] == 'BEYOND_UCL' for v in body['cChart']['violations']))
        self.assertIsNone(body['mesError'])

    def test_results_are_cached_briefly(self):
        self.client.get('/summary', headers=AUTH)
        self.client.get('/lots/BAD', headers=AUTH)
        self.assertEqual(self.defects.calls, 1)
        self.now += 6
        self.client.get('/lots/BAD', headers=AUTH)
        self.assertEqual(self.defects.calls, 2)

    def test_mes_outage_keeps_quality_statistics_and_defect_outage_is_503(self):
        self.mes.down = True
        body = self.client.get('/summary', headers=AUTH).get_json()
        self.assertIsNone(body['holds'])
        self.assertIn('offline', body['mesError'])
        self.defects.down = True
        self.now += 10
        response = self.client.get('/summary', headers=AUTH)
        self.assertEqual((response.status_code, response.get_json()['error']), (503, 'upstream_unavailable'))

    def test_summary_limits_exclude_the_requested_lot(self):
        body = self.client.get('/summary?lotId=BAD', headers=AUTH).get_json()
        self.assertEqual(body['cChart']['limits']['excludedLot'], 'BAD')
        self.assertEqual(self.client.get('/summary?lotId=../x', headers=AUTH).status_code, 400)

    def test_lot_review_endpoint(self):
        body = self.client.get('/lots/BAD', headers=AUTH).get_json()
        self.assertEqual(body['status'], 'OUT_OF_CONTROL')
        self.assertEqual(self.client.get('/lots/..bad', headers=AUTH).status_code, 400)


class MonitorProxyTest(unittest.TestCase):
    def test_dashboard_reads_analytics_through_the_monitor(self):
        from tempfile import TemporaryDirectory
        from equipment_monitor import FakeMes
        from monitor import Monitor, quality_clients
        from web import create_app

        class Analytics:
            def __init__(self):
                self.paths = []

            def get(self, path):
                self.paths.append(path)
                return 200, {'path': path}

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        fake = Analytics()
        monitor = Monitor(str(Path(temp.name) / 'monitor.sqlite'), FakeMes(), lambda: 1000.0, quality={'analytics': fake})
        self.addCleanup(monitor.close)
        client = create_app(monitor, {'DEMO_MODE': True, 'SESSION_DIRECTORY': temp.name + '/sessions',
                                      'APP_ORIGIN': 'http://127.0.0.1:8082'}).test_client()
        base = 'http://127.0.0.1:8082'
        client.get('/', base_url=base).close()
        self.assertEqual(client.get('/api/analytics/summary', base_url=base).get_json(), {'path': '/summary'})
        self.assertEqual(client.get('/api/analytics/summary?lotId=L-1', base_url=base).get_json(), {'path': '/summary?lotId=L-1'})
        self.assertEqual(client.get('/api/analytics/summary?lotId=a%26b', base_url=base).status_code, 404)
        self.assertEqual(client.get('/api/analytics/lots/L-1', base_url=base).get_json(), {'path': '/lots/L-1'})
        self.assertEqual(client.get('/api/analytics/lots/.x', base_url=base).status_code, 404)
        self.assertEqual(client.get('/api/quality/layout', base_url=base).status_code, 404)  # 缺陷檢查未設定
        self.assertEqual(list(quality_clients({'ANALYTICS_URL': 'http://a:8087', 'QUALITY_SERVICE_TOKEN': TOKEN})),
                         ['analytics'])


if __name__ == '__main__':
    unittest.main()
