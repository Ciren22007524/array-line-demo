"""以 HTTP 跑完 README 的 demo 情境：建立批次 → 流片 → S04 溫度超限 → FDC 要求 MES hold → 人工 release → 完成。

只用標準函式庫，對 DEMO_MODE 或 PUBLIC_DEMO 的 monitor 執行：
    python3 tests/demo_scenario.py [後端網址] [前端 origin] [--scenario measurement|disconnect|recipe|particle|split|rework]

particle：S05 檢查站微粒污染 → 缺陷檢查服務判定 NG 面板（不會 hold，品質異常由放行後的分析處理）。
有設定缺陷檢查服務時，每個情境結束都確認三片的檢查結果已轉送並可從畫面查詢。

split／rework（內建模擬器）：S04 超限 hold 後，不直接 release，而是
- split：把觸發異常的片號拆成子批（子批在 MES 維持 hold），母批 release 後完成其餘兩片
- rework：整批回本站重工（MES 重工次數加一並解除 hold），重新開始後三片完成

disconnect 與 recipe 需要 EQUIPMENT_SOURCE=eap（C# 模擬機台＋EAP）：
- disconnect：機台斷線 → 心跳逾時 SENSOR_STALE → MES hold → 機台恢復、EAP 自動重連 → release → 完成
- recipe：竄改配方 → 開始被 RMS 擋下 → RECIPE_MISMATCH → MES hold → 清除 → release → 正常開工 → 完成
"""
import argparse
from http.cookiejar import CookieJar
import json
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

parser = argparse.ArgumentParser()
parser.add_argument('base', nargs='?', default='http://127.0.0.1:8082')
parser.add_argument('origin', nargs='?')
parser.add_argument('--scenario', choices=('measurement', 'disconnect', 'recipe', 'particle', 'split', 'rework'), default='measurement')
ARGS = parser.parse_args()
BASE = ARGS.base.rstrip('/')
ORIGIN = (ARGS.origin or BASE).rstrip('/')
opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
csrf = None


def call(path, payload=None, expect=200):
    headers = {}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers = {'Content-Type': 'application/json', 'Origin': ORIGIN, 'X-CSRF-Token': csrf}
    try:
        with opener.open(Request(BASE + path, data=data, headers=headers), timeout=10) as response:
            if expect != 200:
                raise AssertionError(f'{path}: expected HTTP {expect}, got 200')
            return json.loads(response.read() or b'{}')
    except HTTPError as error:
        body = error.read().decode(errors="replace")
        if error.code == expect:
            return json.loads(body or '{}')
        raise AssertionError(f'{path}: HTTP {error.code} {body}') from None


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

    # EAP 模式：上一批出料、MES COMPLETED 後，機台要再一個週期才回到待機；在那之前開工會被拒絕。
    wait('equipment idle', lambda s: (s.get('equipment') or {}).get('processState') in (None, 'IDLE'))
    step('建立展示批次，MES 建立批次與片號')
    for attempt in range(30):
        # compose 剛啟動時 EAP 可能還沒開始監聽（monitor 回 503）；稍候重試。
        try:
            call('/api/commands/new', {})
            break
        except AssertionError as error:
            if 'HTTP 503' not in str(error) or attempt == 29:
                raise
            time.sleep(1)
    state = wait('MES lot ACTIVE', lambda s: s['mes']['actual'] == 'ACTIVE')
    lot = state['run']['lotId']
    if ARGS.scenario == 'particle':
        step(f'批次 {lot}：注入 S05 檢查站微粒污染，開始流片')
        call('/api/commands/fault', {'type': 'particle'})
        call('/api/commands/start', {})
        state = wait('lot COMPLETED', lambda s: s['mes']['actual'] == 'COMPLETED', timeout=240)
        assert not state['alarms'], state['alarms']
        call('/api/commands/fault', {'type': 'clear'})  # EAP 模式下機台端的故障也要清除，避免影響下一批
        summary = check_quality(state, lot)
        assert summary and all(w['defectCount'] >= 12 for w in summary['wafers']), summary
        step(f'三片出料、MES COMPLETED；缺陷檢查服務判定面板良率 {summary["panelYield"]:.1%}')
        return
    alarm_code = {'measurement': 'MEASUREMENT_LIMIT', 'split': 'MEASUREMENT_LIMIT', 'rework': 'MEASUREMENT_LIMIT', 'disconnect': 'SENSOR_STALE', 'recipe': 'RECIPE_MISMATCH'}[ARGS.scenario]
    if ARGS.scenario in ('measurement', 'split', 'rework'):
        step(f'批次 {lot}：注入 S04 展示溫度超限，開始流片')
        call('/api/commands/fault', {'type': 'measurement'})
        call('/api/commands/start', {})
    elif ARGS.scenario == 'recipe':
        step(f'批次 {lot}：竄改機台上的配方，按開始')
        call('/api/commands/fault', {'type': 'recipe-tamper'})
        rejected = call('/api/commands/start', {}, expect=409)
        assert 'RMS' in rejected.get('error', ''), rejected
        step(rejected['error'])
    else:
        step(f'批次 {lot}：開始流片，片子進入產線後讓機台斷線')
        call('/api/commands/start', {})
        wait('first wafer moving', lambda s: s['run']['wafers'][0]['position'] >= 2)
        call('/api/commands/fault', {'type': 'disconnect'})
    state = wait(f'{alarm_code} and MES HELD', lambda s: s['mes']['actual'] == 'HELD'
                 and any(a['code'] == alarm_code and not a['resolvedAt'] for a in s['alarms']))
    step(f'FDC 判定 {alarm_code}，MES 已 hold')
    if ARGS.scenario == 'disconnect':
        wait('EAP reconnected', lambda s: s['run']['connected'], timeout=120)
        step('機台恢復，EAP 自動重連並補送斷線期間的事件')
    if ARGS.scenario == 'recipe':
        recover_recipe()
    call('/api/commands/fault', {'type': 'clear'})
    wafers = 3
    if ARGS.scenario == 'split':
        state = call('/api/commands/split', {'reason': '展示：隔離量測超限片'})
        split = [w for w in state['run']['wafers'] if w.get('splitLot')]
        assert len(split) == 1 and split[0]['splitLot'] == lot + '.H1', state['run']['wafers']
        assert state['mes']['actual'] == 'HELD' and not state['mes']['error'], state['mes']
        step(f'拆批：{split[0]["id"]} 拆成子批 {split[0]["splitLot"]}（MES 維持 hold），母批仍待複判')
        wafers = 2
    if ARGS.scenario == 'rework':
        state = call('/api/commands/rework', {'reason': '展示：重新量測'})
        assert state['run']['reworkCount'] == 1 and state['mes']['actual'] == 'ACTIVE', (state['run'], state['mes'])
        assert all(w['position'] == -1 for w in state['run']['wafers']), state['run']['wafers']
        step('重工：MES 重工次數 1、解除 hold，三片回到入料匣重新流片')
        call('/api/commands/start', {})
    else:
        call('/api/commands/release', {'reason': f'展示複判：{alarm_code} 為注入的模擬故障'})
    wait('MES ACTIVE after release', lambda s: s['mes']['actual'] == 'ACTIVE' and not s['mes'].get('releaseRequested'))
    state = call('/api/state')
    if ARGS.scenario == 'rework':
        pass
    elif all(w['completed'] for w in state['run']['wafers']):
        # 斷線期間機台仍把手上的批次跑完；補送的事件到齊後，release 完成即結案，不需再開始。
        step('人工複判 release，MES 恢復 ACTIVE；機台已在斷線期間完成出料')
    else:
        step('人工複判 release，MES 恢復 ACTIVE，繼續流片')
        call('/api/commands/start', {})
    state = wait('lot COMPLETED', lambda s: s['mes']['actual'] == 'COMPLETED', timeout=240)
    check_equipment_states(state)
    actors = {e.get('actor') for e in state['events'] if e['kind'] == 'OPERATOR_COMMAND'}
    assert actors == {session['user']['sub']}, actors
    step(f'{wafers} 片出料，MES 批次 {lot} COMPLETED；人工操作記錄為 {session["user"]["sub"]}')
    check_quality(state, lot, wafers)


def check_quality(state, lot, wafers=3):
    """有缺陷檢查服務時：等待轉送完成，確認各片的檢查結果可經 monitor 查詢（拆出的片號不在母批）。"""
    if 'defects' not in (state.get('quality') or {}).get('services', []):
        return None
    wait('inspection results forwarded', lambda s: s['quality']['outbox'] == 0, timeout=60)
    summary = call(f'/api/quality/lots/{lot}')
    assert summary['waferCount'] == wafers, summary
    wafer = call(f'/api/quality/wafers/{summary["wafers"][0]["waferId"]}')
    assert len(wafer['panels']) == 6, wafer
    step(f'缺陷檢查：{wafers} 片已判定，缺陷 {summary["defectCount"]} 顆，面板良率 {summary["panelYield"]:.1%}')
    if 'analytics' in state['quality']['services']:
        overview = call('/api/analytics/summary')
        assert any(p['lotId'] == lot for p in overview['cChart']['points']), 'lot missing from c chart'
        assert overview['holds'] is not None, overview.get('mesError')
        review = call(f'/api/analytics/lots/{lot}')
        step(f'統計分析：累計 {overview["waferCount"]} 片，本批管制圖判讀 {review["status"]}，'
             f'hold {overview["holds"]["heldLots"]}/{overview["holds"]["lots"]} 批')
        if 'followup' in state['quality']['services']:
            check_follow_up(state, lot, review['status'])
    return summary


def check_equipment_states(state):
    """設備狀態時間軸要包含生產與待複判；斷線情境另有非計畫停機。"""
    summary = state['equipmentStates']
    seen = {s['state'] for s in summary['segments']}
    expected = {'ENGINEERING'} | ({'UNSCHEDULED_DOWN'} if ARGS.scenario == 'disconnect' else set())
    expected |= set() if ARGS.scenario == 'recipe' else {'PRODUCTIVE'}
    assert expected <= seen, (expected, seen)
    if ARGS.scenario == 'disconnect':
        assert summary['failures'] >= 1 and summary['mttrSeconds'], summary
    step(f'設備狀態：可用率 {summary["availability"]:.1%}、停機 {summary["failures"]} 次、'
         f'MTTR {summary["mttrSeconds"] or "—"} 秒；時間軸 {"、".join(sorted(seen))}')


def recover_recipe():
    """RMS：上傳被改的機台配方存成草稿（留證據、不核准），以 S7F3 下載 golden 後確認一致。"""
    bad = [r for r in call('/api/recipes')['recipes'] if r['matchesGolden'] is False]
    assert len(bad) == 1, bad
    ppid = bad[0]['ppid']
    uploaded = call(f'/api/recipes/{ppid}/upload', {})
    assert uploaded['version']['status'] == 'DRAFT', uploaded
    golden = call(f'/api/recipes/{ppid}/download', {})['version']
    recipe = next(r for r in call('/api/recipes')['recipes'] if r['ppid'] == ppid)
    assert recipe['matchesGolden'] and recipe['equipmentVersion'] == golden['version'], recipe
    step(f'RMS：機台配方上傳為草稿 v{uploaded["version"]["version"]}，S7F3 下載 golden v{golden["version"]} 後機台配方一致')


def find_case(lot, trigger, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        cases = [c for c in call('/api/follow-up/cases')['cases'] if c['lotId'] == lot and c['trigger'] == trigger]
        if cases:
            return cases[0]
        time.sleep(2)
    raise AssertionError(f'no {trigger} follow-up case for {lot}')


def check_follow_up(state, lot, review_status):
    """release 過的批次要有 RELEASE 案件並可結案；超出管制界限的未 hold 批次要有 QUALITY 案件。"""
    released = any(e['kind'] == 'MES_RELEASE' for e in state['events'])
    if released:
        case = find_case(lot, 'RELEASE')
        assert case['evidence'].get('mes', {}).get('history'), case['evidence']
        closed = call(f'/api/follow-up/cases/{case["caseId"]}/review', {'decision': 'ACCEPT', 'comment': '展示：放行後追蹤確認無影響'})
        assert closed['status'] == 'CLOSED', closed
        step(f'放行後追蹤：release 後建立案件並收集證據，人工確認後結案')
    elif review_status == 'OUT_OF_CONTROL':
        case = find_case(lot, 'QUALITY')
        assert case['status'] == 'REVIEW_REQUESTED', case
        decided = call(f'/api/follow-up/cases/{case["caseId"]}/review', {'decision': 'HOLD', 'comment': '展示：缺陷群集，要求再次 hold'})
        assert decided['status'] in ('HELD', 'ESCALATED'), decided
        if decided['status'] == 'HELD':
            decided = call(f'/api/follow-up/cases/{case["caseId"]}/review', {'decision': 'RELEASE', 'comment': '展示：確認後放行'})
        step(f'放行後追蹤：品質異常批次自動建立案件，再次複判結果 {decided["status"]}（{decided.get("conclusion")}）')

if __name__ == '__main__':
    main()
