"""HTTP integration tests; start a MES instance first, then run this file."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4


class MesWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.lot = 'TEST-' + uuid4().hex
        self.wafers = [self.lot + '-01', self.lot + '-02']

    def request(self, path, fields=None, raw=None, content_type=None, method=None):
        data = raw if raw is not None else urlencode(fields).encode() if fields is not None else None
        headers = {'Authorization': 'Bearer ' + os.environ.get('MES_SERVICE_TOKEN', '')}
        if data is not None:
            headers['Content-Type'] = content_type or 'application/x-www-form-urlencoded'
        request = Request('http://127.0.0.1:8081' + path, data=data, headers=headers, method=method)
        opener = build_opener(ProxyHandler({}))
        try:
            response = opener.open(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def create(self, **overrides):
        fields = dict(lotId=self.lot, waferIds=','.join(self.wafers), route='S1,S2', actor='test-operator')
        fields.update(overrides)
        return self.request('/lots', fields)

    def action(self, action, **fields):
        return self.request(f'/lots/{self.lot}/{action}', dict(actor='test-operator', **fields))

    def get(self):
        status, lot = self.request('/lots/' + self.lot)
        self.assertEqual(status, 200)
        return lot

    def test_full_hold_release_flow(self):
        status, lot = self.create()
        self.assertEqual(status, 201)
        self.assertEqual(lot['waferIds'], self.wafers)
        self.assertEqual(lot['status'], 'ACTIVE')
        self.assertEqual(lot['nextStation'], 'S1')
        status, lot = self.action('pass', stationId='S1')
        self.assertEqual(status, 200)
        self.assertEqual(lot['nextStation'], 'S2')
        reason = '測試異常 "尺寸" \\ evidence'
        status, lot = self.action('hold', reason=reason)
        self.assertEqual(status, 200)
        self.assertEqual(lot['status'], 'HELD')
        self.assertEqual(lot['holdReason'], reason)
        before = self.get()
        status, error = self.action('pass', stationId='S2')
        self.assertEqual((status, error['error']), (409, 'lot_held'))
        self.assertEqual(self.get(), before)
        status, lot = self.action('release', reason='複判通過')
        self.assertEqual(status, 200)
        self.assertEqual(lot['status'], 'ACTIVE')
        self.assertIsNone(lot['holdReason'])
        self.assertEqual(lot['nextStation'], 'S2')
        status, lot = self.action('pass', stationId='S2')
        self.assertEqual(status, 200)
        self.assertEqual(lot['status'], 'COMPLETED')
        self.assertIsNone(lot['nextStation'])
        self.assertEqual(lot['completedStations'], 2)
        self.assertEqual([e['type'] for e in lot['history']], ['CREATE', 'PASS', 'HOLD', 'RELEASE', 'PASS'])
        self.assertEqual([e['sequence'] for e in lot['history']], list(range(1, 6)))
        self.assertTrue(all(e['actor'] == 'test-operator' and e['at'] for e in lot['history']))
        self.assertEqual(lot['history'][2]['reason'], reason)

    def test_duplicate_ids_and_atomic_creation(self):
        self.assertEqual(self.create()[0], 201)
        self.assertEqual(self.create()[1]['error'], 'lot_exists')
        other = self.lot + '-OTHER'
        fresh_wafer = other + '-01'
        status, error = self.create(lotId=other, waferIds=fresh_wafer + ',' + self.wafers[0])
        self.assertEqual((status, error['error']), (409, 'wafer_exists'))
        self.assertEqual(self.request('/lots/' + other)[0], 404)
        # A failed create must not reserve the fresh wafer from its partial input.
        self.assertEqual(self.create(lotId=other, waferIds=fresh_wafer)[0], 201)

    def test_wrong_station_and_completed_lot(self):
        self.assertEqual(self.create()[0], 201)
        before = self.get()
        status, error = self.action('pass', stationId='S2')
        self.assertEqual((status, error['error']), (409, 'wrong_station'))
        self.assertEqual(self.get(), before)
        self.assertEqual(self.action('pass', stationId='S1')[0], 200)
        self.assertEqual(self.action('pass', stationId='S2')[0], 200)
        before = self.get()
        for action, fields in [('pass', dict(stationId='S2')), ('hold', dict(reason='test'))]:
            with self.subTest(action=action):
                status, error = self.action(action, **fields)
                self.assertEqual((status, error['error']), (409, 'lot_completed'))
                self.assertEqual(self.get(), before)

    def test_hold_release_state_and_required_reason(self):
        self.assertEqual(self.create()[0], 201)
        self.assertEqual(self.action('release', reason='test')[1]['error'], 'not_held')
        for fields in ({}, {'reason': ''}, {'reason': ' '}, {'reason': 'x' * 513}):
            with self.subTest(fields=fields):
                before = self.get()
                self.assertEqual(self.action('hold', **fields)[0], 400)
                self.assertEqual(self.get(), before)
        self.assertEqual(self.action('hold', reason='test')[0], 200)
        self.assertEqual(self.action('hold', reason='test')[1]['error'], 'already_held')
        before = self.get()
        self.assertEqual(self.action('release', reason='')[0], 400)
        self.assertEqual(self.get(), before)
        self.assertEqual(self.action('release', reason='ok')[0], 200)
        self.assertEqual(self.action('release', reason='ok')[1]['error'], 'not_held')

    def test_invalid_create_inputs(self):
        for fields in [dict(waferIds=''), dict(waferIds='W1,W1'), dict(route=''), dict(route='S1,S1'),
                       dict(route='S1,'), dict(lotId='../bad'), dict(actor=''), dict(actor='x' * 129),
                       dict(waferIds=','.join('W' + str(i) for i in range(101)))]:
            with self.subTest(fields=fields):
                self.assertEqual(self.create(**fields)[0], 400)
        self.assertEqual(self.request('/lots/' + self.lot)[0], 404)

    def test_media_encoding_size_and_fields(self):
        for raw, content_type, expected in [
            (b'{}', 'application/json', 415),
            (b'actor=a&actor=b', None, 400),
            (b'unknown=x', None, 400),
            (b'lotId=%XX', None, 400),
            (b'lotId=' + b'x' * 65536, None, 413),
        ]:
            with self.subTest(expected=expected, raw_length=len(raw)):
                self.assertEqual(self.request('/lots', raw=raw, content_type=content_type)[0], expected)

    def test_unknown_lot_and_list(self):
        self.assertEqual(self.get_missing_error(), 'lot_not_found')
        self.assertEqual(self.action('pass', stationId='S1')[0], 404)
        self.assertEqual(self.create()[0], 201)
        status, payload = self.request('/lots')
        self.assertEqual(status, 200)
        self.assertGreaterEqual(payload['total'], 1)
        status, last = self.request('/lots?limit=1&offset=' + str(payload['total'] - 1))
        self.assertEqual(status, 200)
        self.assertEqual(last['lots'][0]['lotId'], self.lot)

    def test_list_and_history_pagination(self):
        self.assertEqual(self.create()[0], 201)
        status, page = self.request('/lots?limit=1&offset=0')
        self.assertEqual(status, 200)
        self.assertEqual(len(page['lots']), 1)
        self.assertNotIn('history', page['lots'][0])
        self.assertEqual(page['limit'], 1)
        self.assertEqual(self.request('/lots?limit=1&offset=999999999')[1]['lots'], [])
        for query in ('limit=0', 'limit=101', 'offset=-1', 'limit=x', 'limit=1&limit=2', 'unknown=1'):
            self.assertEqual(self.request('/lots?' + query)[0], 400)
        for _ in range(52):
            self.assertEqual(self.action('hold', reason='test')[0], 200)
            self.assertEqual(self.action('release', reason='test')[0], 200)
        lot = self.get()
        self.assertEqual(lot['historyTotal'], 105)
        self.assertTrue(lot['historyTruncated'])
        self.assertEqual(len(lot['history']), 100)
        self.assertEqual(lot['history'][0]['sequence'], 6)
        status, page = self.request(f'/lots/{self.lot}/history?limit=2&offset=0')
        self.assertEqual(status, 200)
        self.assertEqual(page['total'], 105)
        self.assertEqual([e['sequence'] for e in page['history']], [1, 2])
        self.assertEqual(self.request(f'/lots/{self.lot}/history?limit=2&offset=104')[1]['history'][0]['sequence'], 105)
        self.assertEqual(self.request(f'/lots/{self.lot}/history?offset=105')[1]['history'], [])
        self.assertEqual(self.request(f'/lots/{self.lot}/history?limit=101')[0], 400)

    def get_missing_error(self):
        status, error = self.request('/lots/' + self.lot)
        self.assertEqual(status, 404)
        return error['error']

    def test_concurrent_station_pass_is_atomic(self):
        self.assertEqual(self.create()[0], 201)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.action('pass', stationId='S1'), range(8)))
        self.assertEqual(sum(status == 200 for status, _ in results), 1)
        self.assertEqual(sum(status == 409 for status, _ in results), 7)
        lot = self.get()
        self.assertEqual(lot['completedStations'], 1)
        self.assertEqual([e['type'] for e in lot['history']], ['CREATE', 'PASS'])


    def test_split_moves_wafers_to_a_child_lot_with_history(self):
        self.wafers = [self.lot + f'-0{n}' for n in range(1, 4)]
        self.assertEqual(self.create(route='S1,S2,S3')[0], 201)
        self.action('pass', stationId='S1')
        self.action('hold', reason='量測異常')
        child = self.lot + '.H1'
        status, lot = self.action('split', childLotId=child, waferIds=self.wafers[2], reason='隔離異常片')
        self.assertEqual(status, 201)
        self.assertEqual((lot['lotId'], lot['parentLotId'], lot['waferIds']), (child, self.lot, [self.wafers[2]]))
        self.assertEqual((lot['status'], lot['nextStation'], lot['holdReason']), ('HELD', 'S2', '量測異常'))
        self.assertEqual(lot['history'][0]['type'], 'SPLIT_FROM')
        parent = self.get()
        self.assertEqual(parent['waferIds'], self.wafers[:2])
        self.assertEqual(parent['history'][-1]['type'], 'SPLIT')
        self.assertIn(child, parent['history'][-1]['reason'])
        self.assertIsNone(parent['parentLotId'])
        # 子批獨立：母批 release 不影響子批
        self.action('release', reason='其餘片號正常')
        self.assertEqual(self.request('/lots/' + child)[1]['status'], 'HELD')
        for fields, code in ((dict(childLotId=child, waferIds=self.wafers[0]), 'lot_exists'),
                             (dict(childLotId=child + 'X', waferIds=self.wafers[2]), 'wafer_not_in_lot'),
                             (dict(childLotId=child + 'X', waferIds=','.join(self.wafers[:2])), 'split_all_wafers')):
            status, error = self.action('split', reason='r', **fields)
            self.assertEqual((status, error['error']), (409, code))
        self.assertEqual(self.get()['waferIds'], self.wafers[:2])

    def test_rework_returns_a_held_lot_to_an_earlier_station(self):
        self.create(route='S1,S2,S3,S4')
        self.action('pass', stationId='S1')
        self.action('pass', stationId='S2')
        status, error = self.action('rework', stationId='S1', reason='重做')
        self.assertEqual((status, error['error']), (409, 'not_held'))
        self.action('hold', reason='膜厚異常')
        for station, code in (('S9', 'station_not_in_route'), ('S4', 'station_not_reached')):
            status, error = self.action('rework', stationId=station, reason='重做')
            self.assertEqual((status, error['error']), (409, code))
        status, lot = self.action('rework', stationId='S2', reason='剝膜重鍍')
        self.assertEqual(status, 200)
        self.assertEqual((lot['status'], lot['nextStation'], lot['completedStations'], lot['reworkCount']),
                         ('ACTIVE', 'S2', 1, 1))
        self.assertEqual((lot['history'][-1]['type'], lot['history'][-1]['stationId']), ('REWORK', 'S2'))
        self.assertEqual(self.action('pass', stationId='S3')[1]['error'], 'wrong_station')
        self.action('pass', stationId='S2')
        self.action('hold', reason='再次異常')
        self.assertEqual(self.action('rework', stationId='S1', reason='整批重來')[1]['reworkCount'], 2)
        self.assertEqual(self.action('rework', stationId='S1', reason='')[0], 400)


if __name__ == '__main__':
    unittest.main(verbosity=2)
