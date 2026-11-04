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


if __name__ == '__main__':
    main()
