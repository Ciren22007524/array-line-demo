"""Execute a synthetic MES scenario against a running local MES instance."""

import json
import os
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4


def main():
    opener = build_opener(ProxyHandler({}))
    lot = 'DEMO-' + uuid4().hex[:12]

    def post(path, expected=200, **fields):
        fields['actor'] = 'demo-operator'
        request = Request('http://127.0.0.1:8081' + path, data=urlencode(fields).encode(),
                          headers={'Content-Type': 'application/x-www-form-urlencoded', 'Authorization': 'Bearer ' + os.environ.get('MES_SERVICE_TOKEN', '')})
        try:
            response = opener.open(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            payload = json.load(response)
            if response.status != expected:
                raise RuntimeError(f'Expected HTTP {expected}, got {response.status}: {payload}')
            return payload

    path = '/lots/' + lot
    post('/lots', expected=201, lotId=lot, waferIds=f'{lot}-01,{lot}-02', route='ARRAY-01,ARRAY-02')
    print(f'1. 建立測試批次 {lot}，含兩片測試片號')
    post(path + '/pass', stationId='ARRAY-01')
    print('2. 完成 ARRAY-01，下一站 ARRAY-02')
    post(path + '/hold', reason='測試資料：量測異常待複判')
    error = post(path + '/pass', expected=409, stationId='ARRAY-02')
    if error.get('error') != 'lot_held':
        raise RuntimeError(f'Unexpected hold response: {error}')
    print('3. hold 成功，ARRAY-02 過站被阻擋（HTTP 409 lot_held）')
    post(path + '/release', reason='測試資料：複判通過')
    result = post(path + '/pass', stationId='ARRAY-02')
    if result['status'] != 'COMPLETED' or len(result['history']) != 5:
        raise RuntimeError(f'Unexpected final state: {result}')
    print('4. release 後恢復過站，整批完成；保留 5 筆成功操作履歷')
    print(json.dumps(result, ensure_ascii=False, indent=2))

    lot = 'DEMO-' + uuid4().hex[:12]
    path = '/lots/' + lot
    wafers = [f'{lot}-0{n}' for n in range(1, 4)]
    post('/lots', expected=201, lotId=lot, waferIds=','.join(wafers), route='ARRAY-01,ARRAY-02')
    post(path + '/pass', stationId='ARRAY-01')
    post(path + '/hold', reason='測試資料：第 3 片膜厚異常')
    child = post(path + '/split', expected=201, childLotId=lot + '.H1', waferIds=wafers[2], reason='測試資料：隔離異常片')
    if child['status'] != 'HELD' or child['parentLotId'] != lot:
        raise RuntimeError(f'Unexpected child lot: {child}')
    print(f'5. 第二批 {lot} 在 ARRAY-02 前 hold，第 3 片拆成子批 {child["lotId"]}（維持 HELD）')
    result = post(path + '/rework', stationId='ARRAY-01', reason='測試資料：其餘兩片回 ARRAY-01 重做')
    if result['status'] != 'ACTIVE' or result['nextStation'] != 'ARRAY-01' or result['reworkCount'] != 1:
        raise RuntimeError(f'Unexpected rework result: {result}')
    post(path + '/pass', stationId='ARRAY-01')
    result = post(path + '/pass', stationId='ARRAY-02')
    if result['status'] != 'COMPLETED' or result['waferIds'] != wafers[:2]:
        raise RuntimeError(f'Unexpected final state: {result}')
    print('6. 母批回 ARRAY-01 重工（重工次數 1），兩片重新過站後完成；子批仍待處置')


if __name__ == '__main__':
    main()
