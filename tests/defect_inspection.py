"""缺陷檢查服務：面板判定、驗證、冪等、HTTP，以及 monitor 在兩種資料來源下的轉送（store-and-forward）。"""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/defect-inspection'))
sys.path.insert(0, str(ROOT / 'services/fdc'))
sys.path.insert(0, str(ROOT / 'simulator'))
sys.path.insert(0, str(ROOT / 'tests'))
from defects import PANELS, Store, judge, panel_of
import defects_server as defect_server
from eap_source import EapEventSource, EapUnavailable
from equipment_monitor import FakeMes
from inspection import inspect
from monitor import Monitor, quality_clients
from web import create_app

TOKEN = 'test-quality-token-0123456789abcdef'
AUTH = {'Authorization': 'Bearer ' + TOKEN}


def body(**overrides):
    item = {'inspectionId': 'insp-1', 'equipmentId': 'ARRAY-SIM-01', 'lotId': 'LOT-1', 'waferId': 'LOT-1-01',
            'inspectedAt': '2026-12-22T00:00:00Z', 'defects': [{'x': 100, 'y': 100, 'type': 'OPEN', 'sizeUm': 10}]}
    item.update(overrides)
    return item


class ServiceAdapter:
    """把 Flask test client 包成 monitor 使用的 HttpJson 介面；down=True 模擬服務離線。"""
    def __init__(self, client):
        self.client, self.down, self.posts = client, False, []

    def post(self, path, payload):
        if self.down:
            raise EapUnavailable('offline')
        self.posts.append((path, payload))
        response = self.client.post(path, json=payload, headers=AUTH)
        return response.status_code, response.get_json()

    def get(self, path):
        if self.down:
            raise EapUnavailable('offline')
        response = self.client.get(path, headers=AUTH)
        return response.status_code, response.get_json()


class JudgementTest(unittest.TestCase):
    def test_panel_layout_is_inside_the_substrate_and_has_no_overlap(self):
        self.assertEqual([p['id'] for p in PANELS], ['P1', 'P2', 'P3', 'P4', 'P5', 'P6'])
        for panel in PANELS:
            self.assertLessEqual(panel['x'] + panel['width'], 1500)
            self.assertLessEqual(panel['y'] + panel['height'], 1850)
        self.assertEqual(panel_of({'x': 50, 'y': 50}), 'P1')
        self.assertEqual(panel_of({'x': 1449, 'y': 1799}), 'P6')
        self.assertIsNone(panel_of({'x': 725, 'y': 300}))  # 切割道

    def test_killer_defects_large_particles_and_repeated_mura_make_a_panel_ng(self):
        panels = {p['id']: p for p in judge([
            {'x': 100, 'y': 100, 'type': 'SHORT', 'sizeUm': 5},
            {'x': 900, 'y': 100, 'type': 'PARTICLE', 'sizeUm': 49},
            {'x': 100, 'y': 700, 'type': 'PARTICLE', 'sizeUm': 50},
            *({'x': 900 + i, 'y': 700, 'type': 'MURA', 'sizeUm': 30} for i in range(3)),
            *({'x': 100 + i, 'y': 1300, 'type': 'MURA', 'sizeUm': 30} for i in range(2)),
        ])}
        self.assertEqual(panels['P1']['reasons'], ['SHORT'])
        self.assertEqual(panels['P2']['judgement'], 'OK')
        self.assertEqual(panels['P3']['reasons'], ['PARTICLE≥50µm'])
        self.assertEqual(panels['P4']['reasons'], ['MURA×3'])
        self.assertEqual(panels['P5']['judgement'], 'OK')
        self.assertEqual(panels['P6']['defects'], 0)


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(str(Path(self.temp.name) / 'defects.sqlite'))
        self.addCleanup(self.store.close)
        self.client = defect_server.create_app(self.store, TOKEN).test_client()

    def post(self, payload, headers=AUTH):
        return self.client.post('/inspections', json=payload, headers=headers)

    def test_health_is_public_but_everything_else_needs_the_service_token(self):
        self.assertEqual(self.client.get('/health').get_json(), {'service': 'defect-inspection', 'status': 'up'})
        self.assertEqual(self.client.get('/layout').status_code, 401)
        self.assertEqual(self.post(body(), {'Authorization': 'Bearer wrong'}).status_code, 401)
        response = self.client.post('/inspections', data='x', headers=AUTH)
        self.assertEqual(response.status_code, 415)

    def test_inspection_is_stored_judged_and_idempotent(self):
        created = self.post(body())
        self.assertEqual(created.status_code, 201)
        result = created.get_json()
        self.assertEqual((result['defectCount'], result['ngPanels'], result['panelYield']), (1, 1, 0.8333))
        self.assertEqual(result['defects'][0]['panel'], 'P1')
        again = self.post(body())
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.get_json()['receivedAt'], result['receivedAt'])
        conflict = self.post(body(defects=[]))
        self.assertEqual((conflict.status_code, conflict.get_json()['error']), (409, 'inspection_conflict'))
        other_lot = self.post(body(inspectionId='insp-2', lotId='LOT-2'))
        self.assertEqual(other_lot.get_json()['error'], 'wafer_in_other_lot')

    def test_validation_rejects_bad_identifiers_coordinates_types_and_fields(self):
        for bad in (body(waferId='../x'), body(defects=[{'x': 1501, 'y': 0, 'type': 'OPEN', 'sizeUm': 1}]),
                    body(defects=[{'x': 1, 'y': 0, 'type': 'SCRATCH', 'sizeUm': 1}]),
                    body(defects=[{'x': True, 'y': 0, 'type': 'OPEN', 'sizeUm': 1}]),
                    body(defects=[{'x': 1, 'y': 0, 'type': 'OPEN'}]), body(extra=1), body(inspectedAt='yesterday'),
                    body(defects=[{'x': 1, 'y': 1, 'type': 'MURA', 'sizeUm': 1}] * 501)):
            response = self.post(bad)
            self.assertEqual(response.status_code, 400, bad)
            self.assertEqual(response.get_json()['error'], 'invalid_request')

    def test_latest_result_per_wafer_lot_summary_and_recent_list(self):
        self.post(body())
        self.post(body(inspectionId='insp-1b', defects=[]))  # 重測，以最新為準
        self.post(body(inspectionId='insp-2', waferId='LOT-1-02',
                       defects=[{'x': 900, 'y': 1300, 'type': 'PARTICLE', 'sizeUm': 80},
                                {'x': 10, 'y': 10, 'type': 'MURA', 'sizeUm': 5}]))
        wafer = self.client.get('/wafers/LOT-1-01', headers=AUTH).get_json()
        self.assertEqual((wafer['inspectionId'], wafer['defectCount']), ('insp-1b', 0))
        lot = self.client.get('/lots/LOT-1', headers=AUTH).get_json()
        self.assertEqual(lot['waferCount'], 2)
        self.assertEqual(lot['byType'], {'PARTICLE': 1, 'MURA': 1})
        self.assertEqual(lot['byPanel']['P6'], 1)
        self.assertEqual(lot['panelYield'], round(11 / 12, 4))
        recent = self.client.get('/inspections?limit=1', headers=AUTH).get_json()
        self.assertEqual((recent['total'], recent['inspections'][0]['waferId']), (2, 'LOT-1-02'))
        self.assertEqual(self.client.get('/wafers/NONE', headers=AUTH).status_code, 404)
        self.assertEqual(self.client.get('/lots/LOT-0', headers=AUTH).get_json()['panelYield'], None)
        self.assertEqual(self.client.get('/inspections?limit=0', headers=AUTH).status_code, 400)


class MonitorForwardingTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(str(Path(self.temp.name) / 'defects.sqlite'))
        self.addCleanup(self.store.close)
        self.defects = ServiceAdapter(defect_server.create_app(self.store, TOKEN).test_client())
        self.now = 1000.0
        self.mes = FakeMes()

    def monitor(self, **kwargs):
        monitor = Monitor(str(Path(self.temp.name) / 'monitor.sqlite'), self.mes, lambda: self.now,
                          quality={'defects': self.defects}, **kwargs)
        self.addCleanup(monitor.close)
        return monitor

    def run_lot(self, monitor, fault=None):
        monitor.command('new', {})
        if fault:
            monitor.command('fault', {'type': fault})
        monitor.command('start', {})
        for _ in range(60):
            self.now += 2
            monitor.pulse()
            if monitor.snapshot()['mes']['actual'] == 'COMPLETED':
                break
        return monitor.snapshot()

    def test_simulator_mode_forwards_each_inspected_wafer(self):
        monitor = self.monitor()
        state = self.run_lot(monitor)
        lot = state['run']['lotId']
        self.assertEqual(len(self.defects.posts), 3)
        self.assertEqual(set(state['run']['inspections']), {f'{lot}-0{n}' for n in (1, 2, 3)})
        summary = self.store.lot(lot)
        self.assertEqual([r['defects'] for r in summary], [inspect(f'{lot}-0{n}') for n in (1, 2, 3)])
        self.assertEqual(state['quality'], {'services': ['defects'], 'outbox': 0})
        kinds = [e['kind'] for e in state['events']]
        self.assertEqual(kinds.count('INSPECTION'), 3)

    def test_particle_fault_produces_a_defect_cluster(self):
        state = self.run_lot(self.monitor(), fault='particle')
        counts = state['run']['inspections'].values()
        self.assertTrue(all(count >= 12 for count in counts))

    def test_outbox_survives_an_offline_service_and_restart(self):
        self.defects.down = True
        monitor = self.monitor()
        state = self.run_lot(monitor)
        self.assertEqual(state['quality']['outbox'], 3)
        monitor.close()
        self.defects.down = False
        reopened = self.monitor()
        self.now += 60
        reopened.pulse()
        self.assertEqual(reopened.snapshot()['quality']['outbox'], 0)
        self.assertEqual(len(self.store.lot(state['run']['lotId'])), 3)

    def test_rejected_message_is_logged_and_does_not_block_the_queue(self):
        monitor = self.monitor()
        monitor.command('new', {})
        monitor.send_later('defects', '/inspections', body(waferId='bad id'))
        monitor.send_later('defects', '/inspections', body())
        monitor.save()
        monitor.pulse()
        self.assertEqual(monitor.snapshot()['quality']['outbox'], 0)
        self.assertIn('QUALITY_REJECTED', [e['kind'] for e in monitor.snapshot()['events']])
        self.assertIsNotNone(self.store.latest_for_wafer('LOT-1-01'))

    def test_eap_inspection_event_is_forwarded_with_its_event_id(self):
        source = EapEventSource('ARRAY-DEMO-01')

        class Eap:
            def post(self, path, payload):
                return 200, {'ok': True, 'hcack': 0}

        monitor = self.monitor(source=source, eap=Eap(), control=Eap())
        monitor.command('new', {})
        lot = monitor.snapshot()['run']['lotId']
        event_id = str(uuid4())
        defects = inspect(f'{lot}-01', particle=True)
        for seq, (kind, extra) in enumerate([('INSPECTION', {'waferId': f'{lot}-01', 'defects': defects, 'eventId': event_id}),
                                             ('INSPECTION', {'waferId': 'OTHER', 'defects': []})], start=1):
            payload = {'eventId': str(uuid4()), 'epoch': 'e', 'seq': seq, 'equipmentId': 'ARRAY-DEMO-01', 'kind': kind,
                       'receivedAt': '2026-12-22T00:00:00.000Z', 'equipmentTime': '2026-12-22T00:00:01.25Z',
                       'lotId': lot, **extra}
            source.submit(source.events_topic, json.dumps(payload).encode())
        self.now += 2
        monitor.pulse()
        self.assertEqual(len(self.defects.posts), 1)
        sent = self.defects.posts[0][1]
        self.assertEqual(sent['inspectionId'], event_id.replace('-', ''))
        self.assertEqual((sent['equipmentId'], sent['inspectedAt']), ('ARRAY-DEMO-01', '2026-12-22T00:00:01.25Z'))
        self.assertEqual(sent['defects'], defects)
        self.assertIn('EAP_REJECTED', [e['kind'] for e in monitor.snapshot()['events']])

    def test_dashboard_reads_quality_through_the_monitor(self):
        monitor = self.monitor()
        state = self.run_lot(monitor)
        lot = state['run']['lotId']
        app = create_app(monitor, {'DEMO_MODE': True, 'SESSION_DIRECTORY': self.temp.name + '/sessions',
                                   'APP_ORIGIN': 'http://127.0.0.1:8082'})
        client = app.test_client()
        base = 'http://127.0.0.1:8082'
        client.get('/', base_url=base)
        self.assertEqual(client.get('/api/quality/layout', base_url=base).get_json()['substrate']['width'], 1500)
        self.assertEqual(client.get(f'/api/quality/lots/{lot}', base_url=base).get_json()['waferCount'], 3)
        self.assertEqual(client.get(f'/api/quality/wafers/{lot}-02', base_url=base).status_code, 200)
        self.assertEqual(client.get('/api/quality/other/x', base_url=base).status_code, 404)
        self.assertEqual(client.get('/api/quality/lots/..%2Fx', base_url=base).status_code, 404)
        self.defects.down = True
        self.assertEqual(client.get('/api/quality/layout', base_url=base).status_code, 503)

    def test_quality_clients_require_a_long_token_only_when_configured(self):
        self.assertEqual(quality_clients({}), {})
        with self.assertRaises(ValueError):
            quality_clients({'DEFECT_INSPECTION_URL': 'http://x:8086', 'QUALITY_SERVICE_TOKEN': 'short'})
        clients = quality_clients({'DEFECT_INSPECTION_URL': 'http://x:8086', 'QUALITY_SERVICE_TOKEN': TOKEN})
        self.assertEqual(list(clients), ['defects'])


if __name__ == '__main__':
    unittest.main()
