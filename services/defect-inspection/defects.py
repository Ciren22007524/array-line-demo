"""缺陷檢查：接收檢查站結果、依面板判定 OK／NG，提供片級缺陷圖與批次分布。

基板與面板配置、判定規則都是展示值，不是真實產品規格。座標單位 mm，原點在基板左下角。
"""
from collections import Counter
from datetime import datetime, timezone
import json
import sqlite3
import threading
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'common'))
from service import ServiceError, bad_request, identifier

SUBSTRATE = {'width': 1500, 'height': 1850}
# 2 欄 × 3 列，P1 在左下角，依列由下往上編號。
PANELS = [{'id': f'P{row * 2 + col + 1}', 'x': 50 + col * 750, 'y': 50 + row * 600, 'width': 650, 'height': 550}
          for row in range(3) for col in range(2)]
TYPES = ('PARTICLE', 'MURA', 'OPEN', 'SHORT')
MAX_DEFECTS = 500
# 展示判定：線路斷開／短路必定 NG；大顆微粒（≥ 50 µm）NG；同一面板 3 顆以上 MURA 視為 NG。
KILLER_TYPES = {'OPEN', 'SHORT'}
PARTICLE_KILL_UM = 50
MURA_LIMIT = 3


def utc_now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def panel_of(defect):
    for panel in PANELS:
        if (panel['x'] <= defect['x'] < panel['x'] + panel['width']
                and panel['y'] <= defect['y'] < panel['y'] + panel['height']):
            return panel['id']
    return None  # 落在切割道或邊緣，不影響面板


def judge(defects):
    """回傳每片面板的判定與 NG 原因；缺陷清單同時標上所在面板。"""
    panels = {p['id']: {**p, 'defects': 0, 'judgement': 'OK', 'reasons': []} for p in PANELS}
    mura = Counter()
    for defect in defects:
        panel_id = defect['panel'] = panel_of(defect)
        if panel_id is None:
            continue
        panel = panels[panel_id]
        panel['defects'] += 1
        reason = None
        if defect['type'] in KILLER_TYPES:
            reason = defect['type']
        elif defect['type'] == 'PARTICLE' and defect['sizeUm'] >= PARTICLE_KILL_UM:
            reason = f'PARTICLE≥{PARTICLE_KILL_UM}µm'
        elif defect['type'] == 'MURA':
            mura[panel_id] += 1
            if mura[panel_id] == MURA_LIMIT:
                reason = f'MURA×{MURA_LIMIT}'
        if reason:
            panel['judgement'] = 'NG'
            if reason not in panel['reasons']:
                panel['reasons'].append(reason)
    return list(panels.values())


def validate(body):
    inspection_id = identifier(body.get('inspectionId'), 'inspectionId')
    lot_id = identifier(body.get('lotId'), 'lotId')
    wafer_id = identifier(body.get('waferId'), 'waferId')
    equipment_id = identifier(body.get('equipmentId'), 'equipmentId')
    inspected_at = body.get('inspectedAt')
    if not isinstance(inspected_at, str) or not 1 <= len(inspected_at) <= 40:
        raise bad_request('inspectedAt 須為 ISO 8601 時間字串')
    try:
        datetime.fromisoformat(inspected_at.replace('Z', '+00:00'))
    except ValueError:
        raise bad_request('inspectedAt 須為 ISO 8601 時間字串') from None
    defects = body.get('defects')
    if not isinstance(defects, list) or len(defects) > MAX_DEFECTS:
        raise bad_request(f'defects 須為最多 {MAX_DEFECTS} 筆的清單')
    clean = []
    for item in defects:
        if not isinstance(item, dict) or set(item) != {'x', 'y', 'type', 'sizeUm'}:
            raise bad_request('每筆缺陷須含 x、y、type、sizeUm')
        for key, high in (('x', SUBSTRATE['width']), ('y', SUBSTRATE['height']), ('sizeUm', 1000)):
            value = item[key]
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= high:
                raise bad_request(f'{key} 須為 0–{high} 的整數')
        if item['type'] not in TYPES:
            raise bad_request('type 須為 ' + '／'.join(TYPES))
        clean.append({'x': item['x'], 'y': item['y'], 'type': item['type'], 'sizeUm': item['sizeUm']})
    unknown = set(body) - {'inspectionId', 'lotId', 'waferId', 'equipmentId', 'inspectedAt', 'defects'}
    if unknown:
        raise bad_request('不接受的欄位：' + ', '.join(sorted(unknown)))
    return {'inspectionId': inspection_id, 'lotId': lot_id, 'waferId': wafer_id, 'equipmentId': equipment_id,
            'inspectedAt': inspected_at, 'defects': clean}


def summarize(record, detail=False):
    panels = judge(record['defects'])
    good = sum(p['judgement'] == 'OK' for p in panels)
    result = {key: record[key] for key in ('inspectionId', 'lotId', 'waferId', 'equipmentId', 'inspectedAt', 'receivedAt')}
    result.update(defectCount=len(record['defects']), byType=dict(Counter(d['type'] for d in record['defects'])),
                  byPanel={p['id']: p['defects'] for p in panels},
                  goodPanels=good, ngPanels=len(panels) - good, panelYield=round(good / len(panels), 4))
    if detail:
        result.update(defects=record['defects'], panels=panels)
    return result


class Store:
    """SQLite；同一個 inspectionId 重送視為同一筆（冪等），同一片重測以最新一筆為準。"""

    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        if self.db.execute('PRAGMA user_version').fetchone()[0] not in (0, 1):
            raise ValueError('Unsupported defect-inspection schema version')
        with self.db:
            self.db.execute('''CREATE TABLE IF NOT EXISTS inspections (
                seq INTEGER PRIMARY KEY, inspection_id TEXT NOT NULL UNIQUE, equipment_id TEXT NOT NULL,
                lot_id TEXT NOT NULL, wafer_id TEXT NOT NULL, inspected_at TEXT NOT NULL,
                received_at TEXT NOT NULL, defects TEXT NOT NULL)''')
            self.db.execute('CREATE INDEX IF NOT EXISTS inspections_lot ON inspections(lot_id, seq)')
            self.db.execute('CREATE INDEX IF NOT EXISTS inspections_wafer ON inspections(wafer_id, seq)')
            self.db.execute('PRAGMA user_version=1')

    def prune(self, cutoff, limit=5000):
        """刪除 received_at 早於 cutoff（ISO 字串）的檢查紀錄，每次最多 limit 筆；回傳刪除筆數。"""
        with self.lock, self.db:
            return self.db.execute('DELETE FROM inspections WHERE seq IN '
                                   '(SELECT seq FROM inspections WHERE received_at<? ORDER BY seq LIMIT ?)',
                                   (cutoff, limit)).rowcount

    @staticmethod
    def _record(row):
        return {'seq': row[0], 'inspectionId': row[1], 'equipmentId': row[2], 'lotId': row[3], 'waferId': row[4],
                'inspectedAt': row[5], 'receivedAt': row[6], 'defects': json.loads(row[7])}

    COLUMNS = 'seq,inspection_id,equipment_id,lot_id,wafer_id,inspected_at,received_at,defects'

    def add(self, item):
        with self.lock, self.db:
            row = self.db.execute(f'SELECT {self.COLUMNS} FROM inspections WHERE inspection_id=?',
                                  (item['inspectionId'],)).fetchone()
            if row:
                existing = self._record(row)
                same = all(existing[k] == item[k] for k in ('lotId', 'waferId', 'equipmentId', 'defects'))
                if not same:
                    raise ServiceError(409, 'inspection_conflict', '相同 inspectionId 的內容不同')
                return existing, False
            other = self.db.execute('SELECT lot_id FROM inspections WHERE wafer_id=? AND lot_id<>? LIMIT 1',
                                    (item['waferId'], item['lotId'])).fetchone()
            if other:
                raise ServiceError(409, 'wafer_in_other_lot', f'片號已屬於批次 {other[0]}')
            received = utc_now()
            cursor = self.db.execute(
                'INSERT INTO inspections(inspection_id,equipment_id,lot_id,wafer_id,inspected_at,received_at,defects) '
                'VALUES(?,?,?,?,?,?,?)', (item['inspectionId'], item['equipmentId'], item['lotId'], item['waferId'],
                                          item['inspectedAt'], received, json.dumps(item['defects'])))
            return dict(item, seq=cursor.lastrowid, receivedAt=received), True

    def latest_for_wafer(self, wafer_id):
        with self.lock:
            row = self.db.execute(f'SELECT {self.COLUMNS} FROM inspections WHERE wafer_id=? ORDER BY seq DESC LIMIT 1',
                                  (wafer_id,)).fetchone()
        return self._record(row) if row else None

    def lot(self, lot_id):
        """每片取最新一筆。"""
        with self.lock:
            rows = self.db.execute(f'SELECT {self.COLUMNS} FROM inspections WHERE seq IN ('
                                   'SELECT MAX(seq) FROM inspections WHERE lot_id=? GROUP BY wafer_id) ORDER BY wafer_id',
                                   (lot_id,)).fetchall()
        return [self._record(row) for row in rows]

    def recent(self, limit, offset):
        """依收到順序（新到舊）列出每片最新一筆，供統計分析使用。"""
        with self.lock:
            total = self.db.execute('SELECT COUNT(DISTINCT wafer_id) FROM inspections').fetchone()[0]
            rows = self.db.execute(f'SELECT {self.COLUMNS} FROM inspections WHERE seq IN ('
                                   'SELECT MAX(seq) FROM inspections GROUP BY wafer_id) ORDER BY seq DESC LIMIT ? OFFSET ?',
                                   (limit, offset)).fetchall()
        return [self._record(row) for row in rows], total

    def close(self):
        with self.lock:
            self.db.close()


def lot_summary(lot_id, records):
    wafers = [summarize(r) for r in records]
    panels = sum(w['goodPanels'] + w['ngPanels'] for w in wafers)
    good = sum(w['goodPanels'] for w in wafers)
    by_type = Counter()
    by_panel = Counter()
    for record in records:
        by_type.update(d['type'] for d in record['defects'])
        by_panel.update(p for p in (panel_of(d) for d in record['defects']) if p)
    return {'lotId': lot_id, 'wafers': wafers, 'waferCount': len(wafers),
            'defectCount': sum(w['defectCount'] for w in wafers), 'byType': dict(by_type),
            'byPanel': {p['id']: by_panel.get(p['id'], 0) for p in PANELS},
            'panelYield': round(good / panels, 4) if panels else None}
