"""HTTP integration tests; start a MES instance first, then run this file."""

from concurrent.futures import ThreadPoolExecutor
import json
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
        headers = {}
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
        self.assertIn(self.lot, [lot['lotId'] for lot in payload['lots']])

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


if __name__ == '__main__':
    unittest.main(verbosity=2)
