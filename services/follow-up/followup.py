"""放行後追蹤：release 之後持續追蹤批次，關聯證據，品質異常時要求再次複判。

案件來源：
- RELEASE：monitor 在 MES 確認 release 後建立（FDC hold → 人工複判 → release 之後）。
- QUALITY：背景檢查發現某批超出缺陷管制界限，但沒有對應案件（從未 hold 的品質異常）。

狀態：
    OPEN ──背景檢查──▶ MONITORING ──超出管制界限──▶ REVIEW_REQUESTED
      └──────────────────┴──────────────人工 ACCEPT──▶ CLOSED
    REVIEW_REQUESTED ──人工 HOLD──▶ HELD（MES 再次 hold）──人工 RELEASE──▶ CLOSED
                     └─批次已完工、MES 不可 hold──▶ ESCALATED（建議隔離，需線下處理）
"""
from datetime import datetime, timezone
import json
import sqlite3
import sys
import threading
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'common'))
from service import ServiceError, Unavailable, bad_request, identifier

TRIGGERS = ('RELEASE', 'QUALITY')
ACTIVE = ('OPEN', 'MONITORING', 'REVIEW_REQUESTED')
SYSTEM_ACTOR = 'follow-up'


def utc_now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def text(value, name, limit, required=True):
    if value is None and not required:
        return ''
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c) < 32 for c in value):
        raise bad_request(f'{name} 須為 1–{limit} 字、不含控制字元')
    return value.strip()


def validate_case(body):
    unknown = set(body) - {'caseId', 'lotId', 'trigger', 'holdReason', 'releaseReason', 'actor', 'alarms'}
    if unknown:
        raise bad_request('不接受的欄位：' + ', '.join(sorted(unknown)))
    if body.get('trigger') not in TRIGGERS:
        raise bad_request('trigger 須為 RELEASE 或 QUALITY')
    alarms = body.get('alarms', [])
    if not isinstance(alarms, list) or len(alarms) > 20 or not all(isinstance(a, dict) for a in alarms):
        raise bad_request('alarms 須為最多 20 筆的清單')
    clean = [{'code': text(a.get('code'), 'alarm code', 64), 'message': text(a.get('message'), 'alarm message', 256),
              'waferId': a.get('waferId') if isinstance(a.get('waferId'), str) else None,
              'at': a.get('at') if isinstance(a.get('at'), str) else None} for a in alarms]
    return {'caseId': identifier(body.get('caseId'), 'caseId'), 'lotId': identifier(body.get('lotId'), 'lotId'),
            'trigger': body['trigger'], 'holdReason': text(body.get('holdReason'), 'holdReason', 512, required=False),
            'releaseReason': text(body.get('releaseReason'), 'releaseReason', 512, required=False),
            'actor': text(body.get('actor'), 'actor', 128), 'alarms': clean}


class Store:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        if self.db.execute('PRAGMA user_version').fetchone()[0] not in (0, 1):
            raise ValueError('Unsupported follow-up schema version')
        with self.db:
            self.db.execute('''CREATE TABLE IF NOT EXISTS cases (
                seq INTEGER PRIMARY KEY, case_id TEXT NOT NULL UNIQUE, lot_id TEXT NOT NULL, trigger TEXT NOT NULL,
                status TEXT NOT NULL, opened_at TEXT NOT NULL, updated_at TEXT NOT NULL, data TEXT NOT NULL)''')
            self.db.execute('CREATE INDEX IF NOT EXISTS cases_lot ON cases(lot_id)')
            self.db.execute('PRAGMA user_version=1')

    def _load(self, row):
        data = json.loads(row[6])
        data.update(caseId=row[0], lotId=row[1], trigger=row[2], status=row[3], openedAt=row[4], updatedAt=row[5])
        return data

    COLUMNS = 'case_id,lot_id,trigger,status,opened_at,updated_at,data'

    def get(self, case_id):
        with self.lock:
            row = self.db.execute(f'SELECT {self.COLUMNS} FROM cases WHERE case_id=?', (case_id,)).fetchone()
        return self._load(row) if row else None

    def list(self, limit=50, status=None):
        query = f'SELECT {self.COLUMNS} FROM cases'
        args = []
        if status == 'active':
            query += f' WHERE status IN ({",".join("?" * len(ACTIVE))})'
            args = list(ACTIVE)
        with self.lock:
            rows = self.db.execute(query + ' ORDER BY seq DESC LIMIT ?', (*args, limit)).fetchall()
        return [self._load(row) for row in rows]

    def has_case_for_lot(self, lot_id):
        with self.lock:
            return self.db.execute('SELECT 1 FROM cases WHERE lot_id=? LIMIT 1', (lot_id,)).fetchone() is not None

    def create(self, case):
        """caseId 是冪等鍵：重送相同案件回傳既有案件。"""
        with self.lock, self.db:
            existing = self.get(case['caseId'])
            if existing:
                if existing['lotId'] != case['lotId'] or existing['trigger'] != case['trigger']:
                    raise ServiceError(409, 'case_conflict', '相同 caseId 的內容不同')
                return existing, False
            now = utc_now()
            data = {'holdReason': case['holdReason'], 'releaseReason': case['releaseReason'], 'alarms': case['alarms'],
                    'evidence': {}, 'conclusion': None,
                    'timeline': [{'at': now, 'actor': case['actor'], 'action': 'OPENED',
                                  'comment': case['releaseReason'] or case['holdReason']}]}
            status = 'REVIEW_REQUESTED' if case['trigger'] == 'QUALITY' else 'OPEN'
            self.db.execute(f'INSERT INTO cases({self.COLUMNS}) VALUES(?,?,?,?,?,?,?)',
                            (case['caseId'], case['lotId'], case['trigger'], status, now, now,
                             json.dumps(data, ensure_ascii=False)))
            return self.get(case['caseId']), True

    def save(self, case):
        data = {k: case[k] for k in ('holdReason', 'releaseReason', 'alarms', 'evidence', 'conclusion', 'timeline')}
        case['updatedAt'] = utc_now()
        with self.lock, self.db:
            self.db.execute('UPDATE cases SET status=?, updated_at=?, data=? WHERE case_id=?',
                            (case['status'], case['updatedAt'], json.dumps(data, ensure_ascii=False), case['caseId']))
        return case

    def prune(self, cutoff, limit=5000):
        """刪除最後更新早於 cutoff 的已結案案件；進行中與 ESCALATED（待線下處理）不刪。"""
        with self.lock, self.db:
            return self.db.execute('DELETE FROM cases WHERE seq IN (SELECT seq FROM cases WHERE status=? AND updated_at<? '
                                   'ORDER BY seq LIMIT ?)', ('CLOSED', cutoff, limit)).rowcount

    def close(self):
        with self.lock:
            self.db.close()


def add_timeline(case, actor, action, comment=''):
    case['timeline'].append({'at': utc_now(), 'actor': actor, 'action': action, 'comment': comment})


class Tracker:
    """證據收集、背景檢查與人工決定。clients：defects、analytics（品質服務），mes（form 編碼）。"""

    def __init__(self, store, defects, analytics, mes):
        self.store, self.defects, self.analytics, self.mes = store, defects, analytics, mes
        self.lock = threading.Lock()

    def evidence(self, lot_id):
        """各來源分別收集；單一來源失敗只記錄錯誤，不影響其他證據。"""
        result = {'collectedAt': utc_now()}
        status, lot = self._get(self.mes, '/lots/' + lot_id, result, 'mes')
        if status == 200:
            result['mes'] = {'status': lot['status'], 'holdReason': lot.get('holdReason'),
                             'history': [h for h in lot.get('history', []) if h['type'] in ('HOLD', 'RELEASE', 'CREATE')]
                             + [h for h in lot.get('history', []) if h['type'] == 'PASS'][-1:]}
        status, summary = self._get(self.defects, '/lots/' + lot_id, result, 'inspection')
        if status == 200:
            result['inspection'] = {k: summary[k] for k in ('waferCount', 'defectCount', 'panelYield', 'byType')}
            result['inspection']['wafers'] = [{k: w[k] for k in ('waferId', 'defectCount', 'ngPanels', 'panelYield')}
                                              for w in summary['wafers']]
        status, review = self._get(self.analytics, '/lots/' + lot_id, result, 'analytics')
        if status == 200:
            result['analytics'] = {k: review[k] for k in ('status', 'violations', 'limits')}
        return result

    @staticmethod
    def _get(client, path, result, name):
        try:
            status, body = client.get(path)
        except Unavailable as error:
            result.setdefault('errors', {})[name] = error.message
            return None, None
        if status != 200:
            result.setdefault('errors', {})[name] = f'HTTP {status}'
        return status, body

    def open(self, case_body):
        case, created = self.store.create(validate_case(case_body))
        if created:
            case['evidence'] = self.evidence(case['lotId'])
            self.store.save(case)
        return case, created

    def check(self):
        """背景檢查：更新進行中案件的證據；超出管制界限時要求再次複判；找出沒有案件的品質異常批次。"""
        with self.lock:
            for case in self.store.list(limit=200, status='active'):
                case['evidence'] = self.evidence(case['lotId'])
                review = case['evidence'].get('analytics') or {}
                if case['status'] in ('OPEN', 'MONITORING') and review.get('status') == 'OUT_OF_CONTROL':
                    case['status'] = 'REVIEW_REQUESTED'
                    add_timeline(case, SYSTEM_ACTOR, 'REVIEW_REQUESTED',
                                 f'放行後缺陷超出管制界限：{len(review["violations"])} 片超出 UCL，請再次複判')
                elif case['status'] == 'OPEN':
                    case['status'] = 'MONITORING'
                    add_timeline(case, SYSTEM_ACTOR, 'MONITORING', '開始追蹤：收集 MES 履歷、檢查結果與管制圖判讀')
                self.store.save(case)
            self._scan_quality()

    def _scan_quality(self):
        try:
            status, summary = self.analytics.get('/summary')
        except Unavailable:
            return
        if status != 200:
            return
        for lot in summary.get('lots', []):
            lot_id = lot['lotId']
            if self.store.has_case_for_lot(lot_id):
                continue
            try:
                status, review = self.analytics.get('/lots/' + lot_id)
            except Unavailable:
                return
            if status == 200 and review.get('status') == 'OUT_OF_CONTROL':
                self.open({'caseId': 'Q' + uuid4().hex, 'lotId': lot_id, 'trigger': 'QUALITY', 'actor': SYSTEM_ACTOR,
                           'holdReason': f'缺陷超出管制界限：{len(review["violations"])} 片超出 UCL（批次未曾 hold）'})

    def note(self, case_id, body):
        case = self._case(case_id)
        add_timeline(case, text(body.get('actor'), 'actor', 128), 'NOTE', text(body.get('comment'), 'comment', 512))
        return self.store.save(case)

    def review(self, case_id, body):
        """人工決定：ACCEPT 結案；HOLD 請 MES 再次 hold；RELEASE 解除本服務造成的 hold 後結案。"""
        with self.lock:
            case = self._case(case_id)
            actor = text(body.get('actor'), 'actor', 128)
            comment = text(body.get('comment'), 'comment', 512)
            decision = body.get('decision')
            if decision == 'ACCEPT':
                if case['status'] not in ACTIVE:
                    raise ServiceError(409, 'case_not_active', f'案件狀態為 {case["status"]}')
                case['status'], case['conclusion'] = 'CLOSED', 'ACCEPTED'
                add_timeline(case, actor, 'ACCEPTED', comment)
            elif decision == 'HOLD':
                if case['status'] not in ACTIVE:
                    raise ServiceError(409, 'case_not_active', f'案件狀態為 {case["status"]}')
                status, reply = self.mes.post(f'/lots/{case["lotId"]}/hold',
                                              {'reason': f'品質複判：{comment}'[:512], 'actor': actor})
                if status == 200:
                    case['status'] = 'HELD'
                    add_timeline(case, actor, 'HELD', comment)
                elif status == 409 and reply.get('error') in ('lot_completed', 'already_held'):
                    if reply['error'] == 'already_held':
                        raise ServiceError(409, 'already_held', 'MES 批次已在 hold，請先由原操作來源處理')
                    case['status'], case['conclusion'] = 'ESCALATED', 'QUARANTINE_RECOMMENDED'
                    add_timeline(case, actor, 'ESCALATED', f'{comment}（批次已完工，MES 不可 hold；建議隔離，需線下處理）')
                else:
                    raise ServiceError(502, 'mes_rejected', f'MES 回應 HTTP {status}：{reply.get("error")}')
            elif decision == 'RELEASE':
                if case['status'] != 'HELD':
                    raise ServiceError(409, 'case_not_held', '只有本服務 hold 的案件可以由此 release')
                status, reply = self.mes.post(f'/lots/{case["lotId"]}/release',
                                              {'reason': f'品質複判放行：{comment}'[:512], 'actor': actor})
                if status != 200 and not (status == 409 and reply.get('error') == 'not_held'):
                    raise ServiceError(502, 'mes_rejected', f'MES 回應 HTTP {status}：{reply.get("error")}')
                case['status'], case['conclusion'] = 'CLOSED', 'RELEASED_AFTER_REVIEW'
                add_timeline(case, actor, 'RELEASED', comment)
            else:
                raise bad_request('decision 須為 ACCEPT、HOLD 或 RELEASE')
            case['evidence'] = self.evidence(case['lotId'])
            return self.store.save(case)

    def _case(self, case_id):
        case = self.store.get(identifier(case_id, 'caseId'))
        if case is None:
            raise ServiceError(404, 'case_not_found', '找不到案件')
        return case
