"""放行後追蹤：案件建立與冪等、背景檢查與狀態轉換、證據收集、人工決定與 MES 呼叫，以及 monitor 的建立與轉呼叫。"""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/follow-up'))
sys.path.insert(0, str(ROOT / 'services/fdc'))
sys.path.insert(0, str(ROOT / 'tests'))
from followup import Store, Tracker
import followup_server
from service import Unavailable

TOKEN = 'test-quality-token-0123456789abcdef'
AUTH = {'Authorization': 'Bearer ' + TOKEN}


class Offline(Unavailable, ValueError):
    """品質服務用戶端丟 Unavailable；monitor 的 HttpJson 丟 ValueError 子類別。替身同時符合兩者。"""


class Fake:
    """以路徑設定回應的服務替身；down=True 模擬離線，posts 記錄寫入。"""
    def __init__(self, routes=None):
        self.routes, self.posts, self.down = routes or {}, [], False

    def get(self, path, **query):
        if self.down:
            raise Offline('offline')
        return self.routes.get(path, (404, {'error': 'not_found'}))

    def post(self, path, body):
        if self.down:
            raise Offline('offline')
        self.posts.append((path, body))
        return self.routes.get(('POST', path), (200, {}))


def case(**overrides):
    body = {'caseId': 'case1', 'lotId': 'LOT-1', 'trigger': 'RELEASE', 'actor': 'usr_1',
            'holdReason': '展示溫度超出設定上下限', 'releaseReason': '注入的模擬故障',
            'alarms': [{'code': 'MEASUREMENT_LIMIT', 'message': '展示溫度超出設定上下限', 'waferId': 'LOT-1-01',
                        'at': '2026-12-22T00:00:00Z'}]}
    body.update(overrides)
    return body


def review(status, violations=0):
    return (200, {'status': status, 'limits': {'ucl': 9.0}, 'violations': [{'waferId': f'W{i}'} for i in range(violations)]})


class TrackerTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(str(Path(self.temp.name) / 'follow-up.sqlite'))
        self.addCleanup(self.store.close)
        lot = {'status': 'ACTIVE', 'holdReason': None, 'history': [
            {'sequence': 1, 'type': 'CREATE', 'at': 't1'}, {'sequence': 2, 'type': 'HOLD', 'at': 't2', 'reason': 'x'},
            {'sequence': 3, 'type': 'RELEASE', 'at': 't3', 'reason': 'y'}]}
        self.mes = Fake({'/lots/LOT-1': (200, lot)})
        self.defects = Fake({'/lots/LOT-1': (200, {'waferCount': 1, 'defectCount': 2, 'panelYield': 0.8333,
                                                   'byType': {'OPEN': 1, 'MURA': 1},
                                                   'wafers': [{'waferId': 'LOT-1-01', 'defectCount': 2, 'ngPanels': 1,
                                                               'panelYield': 0.8333, 'extra': 1}]})})
        self.analytics = Fake({'/lots/LOT-1': review('IN_CONTROL'), '/summary': (200, {'lots': []})})
        self.tracker = Tracker(self.store, self.defects, self.analytics, self.mes)

    def test_release_case_collects_evidence_and_is_idempotent(self):
        opened, created = self.tracker.open(case())
        self.assertTrue(created)
        self.assertEqual(opened['status'], 'OPEN')
        evidence = opened['evidence']
        self.assertEqual([h['type'] for h in evidence['mes']['history']], ['CREATE', 'HOLD', 'RELEASE'])
        self.assertEqual(evidence['inspection']['wafers'][0], {'waferId': 'LOT-1-01', 'defectCount': 2, 'ngPanels': 1,
                                                                'panelYield': 0.8333})
        self.assertEqual(evidence['analytics']['status'], 'IN_CONTROL')
        again, created = self.tracker.open(case())
        self.assertFalse(created)
        self.assertEqual(again['openedAt'], opened['openedAt'])
        with self.assertRaises(Exception) as conflict:
            self.tracker.open(case(lotId='LOT-2'))
        self.assertEqual(conflict.exception.status, 409)

    def test_validation(self):
        for bad in (case(trigger='OTHER'), case(caseId='a b'), case(actor=''), case(extra=1),
                    case(alarms=[{'code': 'X'}]), case(releaseReason='x' * 513)):
            with self.assertRaises(Exception) as error:
                self.tracker.open(bad)
            self.assertEqual(error.exception.status, 400, bad)

    def test_check_moves_to_monitoring_then_requests_review_when_out_of_control(self):
        self.tracker.open(case())
        self.tracker.check()
        self.assertEqual(self.store.get('case1')['status'], 'MONITORING')
        self.tracker.check()
        self.assertEqual(len(self.store.get('case1')['timeline']), 2)  # 狀態未變不重複記錄
        self.analytics.routes['/lots/LOT-1'] = review('OUT_OF_CONTROL', 2)
        self.tracker.check()
        current = self.store.get('case1')
        self.assertEqual(current['status'], 'REVIEW_REQUESTED')
        self.assertIn('2 片超出 UCL', current['timeline'][-1]['comment'])

    def test_one_unavailable_source_does_not_block_other_evidence(self):
        self.defects.down = True
        opened, _ = self.tracker.open(case())
        self.assertEqual(opened['evidence']['errors'], {'inspection': 'offline'})
        self.assertIn('mes', opened['evidence'])

    def test_quality_scan_opens_one_case_for_an_unheld_out_of_control_lot(self):
        self.analytics.routes.update({'/summary': (200, {'lots': [{'lotId': 'LOT-1'}, {'lotId': 'LOT-2'}]}),
                                      '/lots/LOT-2': review('OUT_OF_CONTROL', 3)})
        self.tracker.check()
        self.tracker.check()
        cases = self.store.list()
        self.assertEqual([(c['lotId'], c['trigger'], c['status']) for c in cases], [('LOT-2', 'QUALITY', 'REVIEW_REQUESTED')])
        self.assertIn('3 片超出 UCL', cases[0]['holdReason'])

    def test_accept_closes_and_closed_cases_reject_further_decisions(self):
        self.tracker.open(case())
        closed = self.tracker.review('case1', {'actor': 'usr_2', 'decision': 'ACCEPT', 'comment': '確認無影響'})
        self.assertEqual((closed['status'], closed['conclusion']), ('CLOSED', 'ACCEPTED'))
        with self.assertRaises(Exception) as error:
            self.tracker.review('case1', {'actor': 'usr_2', 'decision': 'ACCEPT', 'comment': 'again'})
        self.assertEqual(error.exception.error, 'case_not_active')

    def test_hold_then_release_goes_through_the_mes(self):
        self.tracker.open(case())
        held = self.tracker.review('case1', {'actor': 'usr_2', 'decision': 'HOLD', 'comment': '缺陷偏高'})
        self.assertEqual(held['status'], 'HELD')
        self.assertEqual(self.mes.posts[-1], ('/lots/LOT-1/hold', {'reason': '品質複判：缺陷偏高', 'actor': 'usr_2'}))
        with self.assertRaises(Exception):
            self.tracker.review('case1', {'actor': 'usr_2', 'decision': 'ACCEPT', 'comment': 'x'})
        released = self.tracker.review('case1', {'actor': 'usr_3', 'decision': 'RELEASE', 'comment': '重測正常'})
        self.assertEqual((released['status'], released['conclusion']), ('CLOSED', 'RELEASED_AFTER_REVIEW'))
        self.assertEqual(self.mes.posts[-1][0], '/lots/LOT-1/release')

    def test_hold_on_a_completed_lot_escalates_and_errors_leave_the_case_unchanged(self):
        self.tracker.open(case())
        self.mes.routes[('POST', '/lots/LOT-1/hold')] = (409, {'error': 'already_held'})
        with self.assertRaises(Exception) as error:
            self.tracker.review('case1', {'actor': 'u', 'decision': 'HOLD', 'comment': 'x'})
        self.assertEqual(error.exception.error, 'already_held')
        self.mes.routes[('POST', '/lots/LOT-1/hold')] = (500, {'error': 'storage_error'})
        with self.assertRaises(Exception) as error:
            self.tracker.review('case1', {'actor': 'u', 'decision': 'HOLD', 'comment': 'x'})
        self.assertEqual(error.exception.status, 502)
        self.assertEqual(self.store.get('case1')['status'], 'OPEN')
        self.mes.routes[('POST', '/lots/LOT-1/hold')] = (409, {'error': 'lot_completed'})
        escalated = self.tracker.review('case1', {'actor': 'u', 'decision': 'HOLD', 'comment': '缺陷偏高'})
        self.assertEqual((escalated['status'], escalated['conclusion']), ('ESCALATED', 'QUARANTINE_RECOMMENDED'))

    def test_notes_and_decision_validation(self):
        self.tracker.open(case())
        noted = self.tracker.note('case1', {'actor': 'u', 'comment': '已通知製程工程師'})
        self.assertEqual(noted['timeline'][-1]['action'], 'NOTE')
        for body in ({'actor': 'u', 'decision': 'MAYBE', 'comment': 'x'}, {'actor': 'u', 'decision': 'ACCEPT'},
                     {'decision': 'ACCEPT', 'comment': 'x'}):
            with self.assertRaises(Exception) as error:
                self.tracker.review('case1', body)
            self.assertEqual(error.exception.status, 400)
        with self.assertRaises(Exception) as error:
            self.tracker.review('case1', {'actor': 'u', 'decision': 'RELEASE', 'comment': 'x'})
        self.assertEqual(error.exception.error, 'case_not_held')
        with self.assertRaises(Exception) as error:
            self.tracker.note('missing', {'actor': 'u', 'comment': 'x'})
        self.assertEqual(error.exception.status, 404)

    def test_http_endpoints(self):
        client = followup_server.create_app(self.tracker, TOKEN).test_client()
        self.assertEqual(client.get('/cases').status_code, 401)
        self.assertEqual(client.post('/cases', json=case(), headers=AUTH).status_code, 201)
        self.assertEqual(client.post('/cases', json=case(), headers=AUTH).status_code, 200)
        self.assertEqual(len(client.get('/cases?status=active', headers=AUTH).get_json()['cases']), 1)
        self.assertEqual(client.get('/cases?status=x', headers=AUTH).status_code, 400)
        self.assertEqual(client.get('/cases/case1', headers=AUTH).get_json()['lotId'], 'LOT-1')
        response = client.post('/cases/case1/review', json={'actor': 'u', 'decision': 'ACCEPT', 'comment': 'ok'}, headers=AUTH)
        self.assertEqual(response.get_json()['status'], 'CLOSED')
        self.assertEqual(client.get('/cases?status=active', headers=AUTH).get_json()['cases'], [])


class MonitorTest(unittest.TestCase):
    def setUp(self):
        from equipment_monitor import FakeMes
        from monitor import Monitor
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1000.0
        self.followup = Fake({('POST', '/cases'): (201, {})})
        self.monitor = Monitor(str(Path(self.temp.name) / 'monitor.sqlite'), FakeMes(), lambda: self.now,
                               quality={'followup': self.followup})
        self.addCleanup(self.monitor.close)

    def tick(self, count=1):
        for _ in range(count):
            self.now += 2
            self.monitor.pulse()

    def test_release_confirmed_by_mes_opens_a_follow_up_case(self):
        self.monitor.command('new', {}, actor='usr_a')
        self.monitor.command('fault', {'type': 'measurement'})
        self.monitor.command('start', {})
        for _ in range(30):
            self.tick()
            if self.monitor.snapshot()['mes']['actual'] == 'HELD':
                break
        self.monitor.command('fault', {'type': 'clear'})
        self.assertEqual(self.followup.posts, [])
        self.monitor.command('release', {'reason': '注入的模擬故障'}, actor='usr_b')
        self.tick()
        self.assertEqual(len(self.followup.posts), 1)
        path, body = self.followup.posts[0]
        lot = self.monitor.snapshot()['run']['lotId']
        self.assertEqual((path, body['lotId'], body['trigger'], body['actor']), ('/cases', lot, 'RELEASE', 'usr_b'))
        self.assertEqual(body['releaseReason'], '注入的模擬故障')
        self.assertEqual(body['alarms'][0]['code'], 'MEASUREMENT_LIMIT')
        self.assertTrue(body['alarms'][0]['at'].endswith('Z'))

    def test_dashboard_routes_inject_the_signed_in_actor(self):
        from web import create_app
        base = 'http://127.0.0.1:8082'
        app = create_app(self.monitor, {'DEMO_MODE': True, 'SESSION_DIRECTORY': self.temp.name + '/sessions',
                                        'APP_ORIGIN': base})
        client = app.test_client()
        client.get('/', base_url=base).close()
        csrf = client.get('/api/auth/session', base_url=base).get_json()['csrfToken']
        self.followup.routes['/cases'] = (200, {'cases': []})
        self.assertEqual(client.get('/api/follow-up/cases', base_url=base).get_json(), {'cases': []})
        headers = {'Origin': base, 'X-CSRF-Token': csrf}
        response = client.post('/api/follow-up/cases/c1/review', base_url=base, headers=headers,
                               json={'decision': 'ACCEPT', 'comment': 'ok', 'actor': 'spoofed'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.followup.posts[-1], ('/cases/c1/review', {'comment': 'ok', 'decision': 'ACCEPT',
                                                                         'actor': 'demo-operator'}))
        self.assertEqual(client.post('/api/follow-up/cases/c1/review', base_url=base, json={}).status_code, 403)
        self.assertEqual(client.post('/api/follow-up/cases/c1/delete', base_url=base, headers=headers, json={}).status_code, 404)
        self.followup.down = True
        self.assertEqual(client.post('/api/follow-up/cases/c1/notes', base_url=base, headers=headers,
                                     json={'comment': 'x'}).status_code, 503)


if __name__ == '__main__':
    unittest.main()
