"""統計分析：結合缺陷檢查結果與 MES 履歷，計算良率、缺陷 Pareto、c 管制圖與 hold 統計。

全部是純函式，輸入為已取得的資料，方便測試；資料來源與快取在 analytics_server.py。
管制界限與判讀規則是統計品管的標準做法，門檻數值仍是展示用。
"""
from collections import Counter
from datetime import datetime
import math

TYPES = ('PARTICLE', 'MURA', 'OPEN', 'SHORT')
MIN_BASELINE = 5   # 少於這個點數不計算管制界限
RUN_LENGTH = 8     # 連續 8 點在中心線同一側（Western Electric 規則 4）


def parse_time(text):
    return datetime.fromisoformat(text.replace('Z', '+00:00'))


def pareto(inspections):
    counts = Counter()
    for item in inspections:
        counts.update(item.get('byType') or {})
    total = sum(counts.values())
    rows, running = [], 0
    for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        running += count
        rows.append({'type': name, 'count': count, 'share': round(count / total, 4),
                     'cumulative': round(running / total, 4)})
    return {'total': total, 'rows': rows}


def control_limits(counts):
    """c 管制圖（每片缺陷數）：CL = c̄，UCL／LCL = c̄ ± 3√c̄，LCL 不小於 0。"""
    if len(counts) < MIN_BASELINE:
        return None
    center = sum(counts) / len(counts)
    sigma = math.sqrt(center)
    return {'center': round(center, 3), 'ucl': round(center + 3 * sigma, 3),
            'lcl': round(max(0.0, center - 3 * sigma), 3), 'baseline': len(counts)}


def violations(points, limits):
    """規則 1：超出 UCL／低於 LCL；規則 4：連續 RUN_LENGTH 點在中心線同一側（只標記第 RUN_LENGTH 點起）。"""
    if limits is None:
        return []
    found = []
    side, run = 0, 0
    for index, point in enumerate(points):
        value = point['defectCount']
        if value > limits['ucl']:
            found.append({'index': index, 'waferId': point['waferId'], 'rule': 'BEYOND_UCL'})
        elif value < limits['lcl']:
            found.append({'index': index, 'waferId': point['waferId'], 'rule': 'BELOW_LCL'})
        current = 1 if value > limits['center'] else -1 if value < limits['center'] else 0
        run = run + 1 if current and current == side else (1 if current else 0)
        side = current
        if run >= RUN_LENGTH:
            found.append({'index': index, 'waferId': point['waferId'],
                          'rule': 'RUN_ABOVE_CENTER' if side > 0 else 'RUN_BELOW_CENTER'})
    return found


def c_chart(inspections, window=50, exclude_lot=None):
    """依檢查時間由舊到新排列最近 window 片。

    exclude_lot：計算管制界限時排除的批次（通常是正在檢視的批次），與 lot_review 使用相同基準，
    避免異常批次把界限撐大；該批的點仍畫在圖上並依同一組界限判讀。
    """
    ordered = sorted(inspections, key=lambda i: (i['inspectedAt'], i['waferId']))[-window:]
    points = [{'waferId': i['waferId'], 'lotId': i['lotId'], 'defectCount': i['defectCount'],
               'inspectedAt': i['inspectedAt']} for i in ordered]
    limits = control_limits([p['defectCount'] for p in points if p['lotId'] != exclude_lot])
    if limits:
        limits['excludedLot'] = exclude_lot
    return {'points': points, 'limits': limits, 'violations': violations(points, limits)}


def lot_review(lot_id, inspections):
    """以其他批次為基準評估指定批次：避免異常批次把自己的管制界限撐大而看不出異常。"""
    own = [i for i in inspections if i['lotId'] == lot_id]
    baseline = [i['defectCount'] for i in inspections if i['lotId'] != lot_id]
    limits = control_limits(baseline)
    flagged = []
    if limits:
        flagged = [{'waferId': i['waferId'], 'defectCount': i['defectCount'], 'rule': 'BEYOND_UCL'}
                   for i in sorted(own, key=lambda i: i['waferId']) if i['defectCount'] > limits['ucl']]
    panels = sum(i['goodPanels'] + i['ngPanels'] for i in own)
    good = sum(i['goodPanels'] for i in own)
    return {'lotId': lot_id, 'waferCount': len(own), 'defectCount': sum(i['defectCount'] for i in own),
            'panelYield': round(good / panels, 4) if panels else None, 'limits': limits,
            'outOfControl': bool(flagged), 'violations': flagged,
            'status': 'NO_DATA' if not own else 'INSUFFICIENT_BASELINE' if limits is None
            else 'OUT_OF_CONTROL' if flagged else 'IN_CONTROL'}


def yield_by_lot(inspections, limit=20):
    lots = {}
    for item in inspections:
        lot = lots.setdefault(item['lotId'], {'lotId': item['lotId'], 'waferCount': 0, 'defectCount': 0,
                                              'goodPanels': 0, 'panels': 0, 'lastInspectedAt': ''})
        lot['waferCount'] += 1
        lot['defectCount'] += item['defectCount']
        lot['goodPanels'] += item['goodPanels']
        lot['panels'] += item['goodPanels'] + item['ngPanels']
        lot['lastInspectedAt'] = max(lot['lastInspectedAt'], item['inspectedAt'])
    rows = sorted(lots.values(), key=lambda l: l['lastInspectedAt'])[-limit:]
    for row in rows:
        row['panelYield'] = round(row['goodPanels'] / row['panels'], 4) if row['panels'] else None
        del row['goodPanels'], row['panels']
    return rows


def hold_category(reason):
    """MES hold 原因的分類；monitor 送出的格式為「展示 FDC：訊息」。"""
    text = reason or ''
    for key, label in (('溫度', 'MEASUREMENT'), ('占用', 'DWELL'), ('心跳', 'STALE'), ('機台警報', 'EQUIPMENT_ALARM'),
                       ('配方', 'RECIPE'), ('品質', 'QUALITY')):
        if key in text:
            return label
    return 'OTHER'


def hold_statistics(lots):
    """lots：MES 批次快照（含完整 history）。計算 hold 次數、原因分類、平均 hold 時間與完工週期。"""
    holds, durations, cycles = Counter(), [], []
    held_lots = 0
    for lot in lots:
        history = sorted(lot.get('history') or [], key=lambda h: h['sequence'])
        opened = None
        lot_held = False
        for entry in history:
            if entry['type'] == 'HOLD':
                holds[hold_category(entry.get('reason'))] += 1
                opened, lot_held = parse_time(entry['at']), True
            elif entry['type'] == 'RELEASE' and opened is not None:
                durations.append((parse_time(entry['at']) - opened).total_seconds())
                opened = None
        held_lots += lot_held
        if lot.get('status') == 'COMPLETED' and history:
            cycles.append((parse_time(history[-1]['at']) - parse_time(history[0]['at'])).total_seconds())
    average = lambda values: round(sum(values) / len(values), 1) if values else None
    return {'lots': len(lots), 'heldLots': held_lots,
            'holdRate': round(held_lots / len(lots), 4) if lots else None,
            'holds': sum(holds.values()), 'byCategory': dict(holds.most_common()),
            'averageHoldSeconds': average(durations), 'averageCycleSeconds': average(cycles),
            'completedLots': len(cycles)}


def panel_heatmap(inspections):
    """各面板位置累計缺陷數，看缺陷是否集中在基板某一區（例如機台某個位置的污染）。"""
    counts = Counter()
    for item in inspections:
        counts.update(item.get('byPanel') or {})
    return dict(sorted(counts.items()))
