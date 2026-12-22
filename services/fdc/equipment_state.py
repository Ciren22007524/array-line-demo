"""設備狀態履歷（依 SEMI E10 精神簡化）：把設備時間分成四類，計算可用率、MTBF、MTTR。

| 狀態 | 條件（依序判斷） |
| --- | --- |
| UNSCHEDULED_DOWN | 通訊中斷、機台回報 ALARM、模擬器卡片故障 |
| ENGINEERING | 有待複判的 FDC 異常或 MES hold（設備正常，等工程師處置） |
| PRODUCTIVE | 批次加工中 |
| STANDBY | 其他（沒有批次、等待開始） |

只描述展示產線，不是完整的 E10 狀態模型（沒有 SCHEDULED_DOWN、NON_SCHEDULED 等）。
"""

STATES = ('PRODUCTIVE', 'STANDBY', 'ENGINEERING', 'UNSCHEDULED_DOWN')
DOWN = 'UNSCHEDULED_DOWN'


def classify(state):
    """由 monitor 狀態判斷目前設備狀態，回傳 (state, reason)。"""
    run = state.get('run')
    equipment = state.get('equipment') or {}
    open_alarms = [a for a in state.get('alarms', []) if not a['resolvedAt']]
    if run and not run.get('connected', True):
        return DOWN, '通訊中斷'
    if equipment.get('processState') == 'ALARM':
        return DOWN, '機台警報'
    if run and run.get('fault') == 'jam':
        return DOWN, '機台卡片'
    if open_alarms:
        return 'ENGINEERING', '待複判：' + open_alarms[0]['message']
    if state.get('mes', {}).get('actual') == 'HELD':
        return 'ENGINEERING', 'MES hold 待 release'
    if run and run.get('running'):
        return 'PRODUCTIVE', f"加工 {run.get('lotId')}"
    return 'STANDBY', '待機'


def summarize(rows, now, window):
    """rows：依時間排序的 (state, reason, started_at)，第一筆可早於視窗起點。

    回傳視窗內各狀態秒數、停機次數（視窗內開始的 UNSCHEDULED_DOWN）、可用率、MTBF、MTTR 與時間軸片段。
    MTBF = 生產時間 ÷ 停機次數；MTTR = 停機時間 ÷ 停機次數；沒有停機時兩者為 null。
    """
    start = now - window
    durations = dict.fromkeys(STATES, 0.0)
    segments = []
    failures = 0
    for index, (state, reason, started_at) in enumerate(rows):
        ended_at = rows[index + 1][2] if index + 1 < len(rows) else now
        begin, end = max(started_at, start), min(ended_at, now)
        if end <= begin:
            continue
        durations[state] = durations.get(state, 0.0) + end - begin
        segments.append({'state': state, 'reason': reason, 'from': begin, 'to': end})
        if state == DOWN and started_at >= start:
            failures += 1
    observed = sum(durations.values())
    down = durations[DOWN]
    return {
        'window': window,
        'observedSeconds': round(observed, 1),
        'seconds': {key: round(value, 1) for key, value in durations.items()},
        'availability': round(1 - down / observed, 4) if observed else None,
        'utilization': round(durations['PRODUCTIVE'] / observed, 4) if observed else None,
        'failures': failures,
        'mtbfSeconds': round(durations['PRODUCTIVE'] / failures, 1) if failures else None,
        'mttrSeconds': round(down / failures, 1) if failures else None,
        'segments': segments[-200:],
    }
