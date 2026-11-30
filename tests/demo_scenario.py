"""以 HTTP 跑完 README 的 demo 情境：建立批次 → 流片 → S04 溫度超限 → FDC 要求 MES hold → 人工 release → 完成。

只用標準函式庫，對 DEMO_MODE 或 PUBLIC_DEMO 的 monitor 執行：
    python3 tests/demo_scenario.py [後端網址] [前端 origin，PUBLIC_DEMO 前後分離時使用]
"""
from http.cookiejar import CookieJar
import json
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

BASE = sys.argv[1].rstrip('/') if len(sys.argv) > 1 else 'http://127.0.0.1:8082'
ORIGIN = sys.argv[2].rstrip('/') if len(sys.argv) > 2 else BASE
opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
csrf = None


def call(path, payload=None):
    headers = {}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers = {'Content-Type': 'application/json', 'Origin': ORIGIN, 'X-CSRF-Token': csrf}
    try:
        with opener.open(Request(BASE + path, data=data, headers=headers), timeout=10) as response:
            return json.loads(response.read() or b'{}')
    except HTTPError as error:
        raise AssertionError(f'{path}: HTTP {error.code} {error.read().decode(errors="replace")}') from None


def wait(description, predicate, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = call('/api/state')
        if predicate(state):
            return state
        time.sleep(1)
    raise AssertionError(f'Timed out waiting for {description}: {json.dumps(state, ensure_ascii=False)[:800]}')


def step(text):
    print(f'[demo] {text}', flush=True)


def main():
    global csrf
    for _ in range(120):
        try:
            if call('/health').get('status') == 'up':
                break
        except (URLError, ConnectionError, AssertionError, OSError):
            pass
        time.sleep(1)
    else:
        raise AssertionError(f'{BASE} did not become healthy')
    session = call('/api/auth/session')
    assert session.get('demoMode'), 'monitor is not running in DEMO_MODE or PUBLIC_DEMO'
    csrf = session['csrfToken']
    if session.get('publicDemo'):
        step('公開展示共用同一條產線：先重置')
        call('/api/commands/reset', {})

    step('建立展示批次，MES 建立批次與片號')
    call('/api/commands/new', {})
    state = wait('MES lot ACTIVE', lambda s: s['mes']['actual'] == 'ACTIVE')
    lot = state['run']['lotId']
    step(f'批次 {lot}：注入 S04 展示溫度超限，開始流片')
    call('/api/commands/fault', {'type': 'measurement'})
    call('/api/commands/start', {})
    state = wait('FDC MEASUREMENT_LIMIT and MES HELD', lambda s: s['mes']['actual'] == 'HELD'
                 and any(a['code'] == 'MEASUREMENT_LIMIT' and not a['resolvedAt'] for a in s['alarms']))
    step('FDC 判定 MEASUREMENT_LIMIT，MES 已 hold')
    call('/api/commands/fault', {'type': 'clear'})
    call('/api/commands/release', {'reason': '展示複判：量測值為注入的模擬故障'})
    wait('MES ACTIVE after release', lambda s: s['mes']['actual'] == 'ACTIVE' and not s['mes'].get('releaseRequested'))
    step('人工複判 release，MES 恢復 ACTIVE，繼續流片')
    call('/api/commands/start', {})
    state = wait('lot COMPLETED', lambda s: s['mes']['actual'] == 'COMPLETED', timeout=240)
    actors = {e.get('actor') for e in state['events'] if e['kind'] == 'OPERATOR_COMMAND'}
    assert actors == {session['user']['sub']}, actors
    step(f'三片出料，MES 批次 {lot} COMPLETED；人工操作記錄為 {session["user"]["sub"]}')


if __name__ == '__main__':
    main()
