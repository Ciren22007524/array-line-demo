"""SSO-protected synthetic equipment/FDC monitor and same-origin dashboard."""

import argparse
from diagnostics import load_environment
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'simulator'))
from equipment import SENSORS, advance, new_run
from inspection import inspect
from equipment_state import classify, summarize
from rules import DEFAULT_LIMITS, limits, measurement, timed_out


class Conflict(ValueError):
    status = 409


class MesClient:
    def __init__(self, base):
        self.base = base.rstrip('/')
        # MES is an explicit local/container service, never an Internet destination.
        self.opener = build_opener(ProxyHandler({}))
        self.service_token = os.environ.get('MES_SERVICE_TOKEN', '')

    def request(self, path, fields=None):
        request = Request(self.base + path, data=urlencode(fields).encode() if fields else None,
                          headers={'Content-Type': 'application/x-www-form-urlencoded',
                                   **({'Authorization': 'Bearer ' + self.service_token} if self.service_token else {})})
        try:
            response = self.opener.open(request, timeout=7)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)


class Monitor:
    def __init__(self, database, mes, clock=time.time, source=None, eap=None, control=None, quality=None,
                 retention_days=0):
        """source 為 None 時使用內建模擬器（預設）；EapEventSource 時改由 EAP 事件推進產線，
        eap 為 EAP 指令 HTTP，control 為機台的展示用故障注入介面。
        quality 為品質服務的 HTTP 用戶端：{'defects': 缺陷檢查, ...}；未設定的服務不轉送。"""
        self.lock = threading.RLock()
        self.clock = clock
        self.mes = mes
        self.source = source
        self.eap = eap
        self.control = control
        self.quality = quality or {}
        # 保留天數：0 永久保留；否則每小時刪除較舊的事件與設備狀態轉換（每次最多 5000 筆）。
        self.retention_days = retention_days
        self.pruned_at = None
        self.outbox_pending = []
        self.outbox_retry_at = 0.0
        self.pause_requested = False
        self.db = sqlite3.connect(database, check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        version = self.db.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0, 1, 2, 3):
            self.db.close()
            raise ValueError('Unsupported monitor schema version')
        self.db.execute('CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, at REAL NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL)')
        # 轉送給品質服務的訊息先與狀態同一交易寫入，再由 pulse 送出（store-and-forward）。
        self.db.execute('CREATE TABLE IF NOT EXISTS outbox (id INTEGER PRIMARY KEY, target TEXT NOT NULL, '
                        'path TEXT NOT NULL, body TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0)')
        # 設備狀態轉換（equipment_state.py）；只在狀態改變時新增一筆。
        self.db.execute('CREATE TABLE IF NOT EXISTS equipment_states (id INTEGER PRIMARY KEY, state TEXT NOT NULL, '
                        'reason TEXT NOT NULL, started_at REAL NOT NULL)')
        self.db.execute('PRAGMA user_version=3')
        row = self.db.execute('SELECT value FROM state WHERE id=1').fetchone()
        self.state = json.loads(row[0]) if row else {
            'settings': dict(DEFAULT_LIMITS), 'run': None, 'alarms': [],
            'mes': {'actual': None, 'desired': 'ACTIVE', 'error': None},
        }
        # Reopening does not resume motion. A restart never refreshes sensor timestamps.
        if self.state['run']:
            self.state['run']['running'] = False
        self.pending = []
        self.state_pending = []
        self.last_command_at = self.clock()
        if self.db.execute('SELECT 1 FROM equipment_states LIMIT 1').fetchone() is None:
            self.state.pop('equipmentState', None)  # 新表（含舊版資料庫升級）從目前狀態開始記錄
        self.track_state()
        self.save()

    def reset_demo(self, reason):
        """公開展示用：清除產線狀態回到初始；事件履歷保留，MES 上的舊批次不再同步。"""
        with self.lock:
            self.state = {'settings': dict(DEFAULT_LIMITS), 'run': None, 'alarms': [],
                          'mes': {'actual': None, 'desired': 'ACTIVE', 'error': None}}
            self.event('DEMO_RESET', reason=reason)
            self.last_command_at = self.clock()
            self.save()

    def reset_if_idle(self, idle_seconds):
        with self.lock:
            if self.state['run'] and self.clock() - self.last_command_at >= idle_seconds:
                self.reset_demo('idle')
                return True
        return False

    def event(self, kind, **detail):
        self.pending.append((self.clock(), kind, json.dumps(detail, ensure_ascii=False)))

    def save(self):
        with self.db:
            self.db.execute('INSERT INTO state VALUES(1,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value',
                            (json.dumps(self.state, ensure_ascii=False),))
            self.db.executemany('INSERT INTO events(at,kind,detail) VALUES(?,?,?)', self.pending)
            self.db.executemany('INSERT INTO outbox(target,path,body) VALUES(?,?,?)', self.outbox_pending)
            self.db.executemany('INSERT INTO equipment_states(state,reason,started_at) VALUES(?,?,?)', self.state_pending)
        self.pending.clear()
        self.outbox_pending.clear()
        self.state_pending.clear()

    def track_state(self):
        """狀態或原因改變時記錄轉換；與其他狀態在同一個交易寫入。"""
        current, reason = classify(self.state)
        previous = self.state.get('equipmentState')
        if previous and (previous['state'], previous['reason']) == (current, reason):
            return
        self.state['equipmentState'] = {'state': current, 'reason': reason, 'since': self.clock()}
        self.state_pending.append((current, reason, self.clock()))
        if previous is None or previous['state'] != current:
            self.event('EQUIPMENT_STATE', state=current, reason=reason, previous=previous and previous['state'])

    def prune(self, force=False, limit=5000):
        """刪除超過保留天數的事件與設備狀態轉換。設備狀態保留跨越切點的最後一筆，時間軸起點才正確。"""
        now = self.clock()
        if not self.retention_days or (not force and self.pruned_at is not None and now - self.pruned_at < 3600):
            return None
        self.pruned_at = now
        cutoff = now - self.retention_days * 86400
        with self.db:
            events = self.db.execute('DELETE FROM events WHERE id IN (SELECT id FROM events WHERE at<? ORDER BY id LIMIT ?)',
                                     (cutoff, limit)).rowcount
            anchor = self.db.execute('SELECT MAX(id) FROM equipment_states WHERE started_at<=?', (cutoff,)).fetchone()[0]
            states = self.db.execute('DELETE FROM equipment_states WHERE id IN (SELECT id FROM equipment_states '
                                     'WHERE id<? ORDER BY id LIMIT ?)', (anchor or 0, limit)).rowcount
        if events or states:
            self.event('RETENTION_PRUNED', days=self.retention_days, events=events, equipmentStates=states)
            self.save()
        return {'events': events, 'equipmentStates': states}

    def equipment_states(self, window=3600):
        now = self.clock()
        first = self.db.execute('SELECT MAX(id) FROM equipment_states WHERE started_at<=?', (now - window,)).fetchone()[0] or 0
        rows = self.db.execute('SELECT state,reason,started_at FROM equipment_states WHERE id>=? ORDER BY id',
                               (first,)).fetchall()
        return summarize(rows, now, window)

    def send_later(self, target, path, body):
        if target in self.quality:
            self.outbox_pending.append((target, path, json.dumps(body, ensure_ascii=False)))

    def flush_outbox(self, limit=20):
        """依序送出；遇到失敗就停下並退避，下次 pulse 從同一筆重送（接收端以 id 冪等）。"""
        if not self.quality or self.clock() < self.outbox_retry_at:
            return
        rows = self.db.execute('SELECT id,target,path,body,attempts FROM outbox ORDER BY id LIMIT ?', (limit,)).fetchall()
        for row_id, target, path, body, attempts in rows:
            client = self.quality.get(target)
            status = None
            if client is not None:
                try:
                    status, reply = client.post(path, json.loads(body))
                except ValueError as error:
                    reply = {'error': str(error)[:200]}
            if client is None or status in (200, 201) or (status is not None and 400 <= status < 500 and status != 429):
                # 4xx 代表內容被拒絕，重送也不會成功：記錄後丟棄，避免卡住後面的訊息。
                if client is not None and status not in (200, 201):
                    self.event('QUALITY_REJECTED', target=target, path=path, status=status, error=reply.get('error'))
                with self.db:
                    self.db.execute('DELETE FROM outbox WHERE id=?', (row_id,))
                continue
            with self.db:
                self.db.execute('UPDATE outbox SET attempts=attempts+1 WHERE id=?', (row_id,))
            self.outbox_retry_at = self.clock() + min(30, 2 ** min(attempts, 5))
            return

    def open_follow_up(self, lot_id, release):
        """MES 確認 release 後建立放行後追蹤案件；證據由追蹤服務向 MES、缺陷檢查與統計分析收集。"""
        resolved = [a for a in self.state['alarms'] if a['resolvedAt']]
        iso = lambda seconds: datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace('+00:00', 'Z')
        self.send_later('followup', '/cases', {
            'caseId': uuid4().hex, 'lotId': lot_id, 'trigger': 'RELEASE', 'actor': release['actor'],
            'holdReason': '；'.join(a['message'] for a in resolved)[:512], 'releaseReason': release['reason'],
            'alarms': [{'code': a['code'], 'message': a['message'], 'waferId': a['waferId'], 'at': iso(a['at'])}
                       for a in resolved[-20:]],
        })

    def outbox_size(self):
        return self.db.execute('SELECT COUNT(*) FROM outbox').fetchone()[0]

    def inspection(self, wafer_id, defects, inspection_id=None, inspected_at=None):
        """檢查站結果：畫面只保留缺陷數，完整清單轉送缺陷檢查服務判定面板。"""
        run = self.state['run']
        counts = {}
        for defect in defects:
            counts[defect['type']] = counts.get(defect['type'], 0) + 1
        run.setdefault('inspections', {})[wafer_id] = len(defects)
        self.event('INSPECTION', waferId=wafer_id, defectCount=len(defects), byType=counts)
        equipment_id = self.source.equipment_id if self.source is not None else 'ARRAY-SIM-01'
        self.send_later('defects', '/inspections', {
            'inspectionId': inspection_id or uuid4().hex, 'equipmentId': equipment_id, 'lotId': run['lotId'],
            'waferId': wafer_id, 'defects': defects,
            'inspectedAt': inspected_at or datetime.fromtimestamp(self.clock(), timezone.utc).isoformat().replace('+00:00', 'Z'),
        })

    def alarm(self, code, message, wafer_id=None):
        if any(a['code'] == code and a['waferId'] == wafer_id and not a['resolvedAt']
               for a in self.state['alarms']):
            return
        item = {'id': uuid4().hex, 'code': code, 'message': message, 'waferId': wafer_id,
                'at': self.clock(), 'resolvedAt': None}
        self.state['alarms'].append(item)
        self.state['run']['running'] = False
        self.state['mes']['desired'] = 'HELD'
        # EAP 模式：FDC 要求 hold 時同時暫停機台，人工 release 後再以 RESUME 繼續。
        if self.source is not None and self.state['run'].get('equipmentStarted'):
            self.pause_requested = True
        self.event('ALARM', alarmId=item['id'], **{key: value for key, value in item.items() if key != 'id'})

    def evaluate(self):
        run = self.state['run']
        if not run or all(w['completed'] for w in run['wafers']):
            return
        now = self.clock()
        settings = self.state['settings']
        if timed_out(now, run['lastSeen'], settings['staleSeconds']):
            self.alarm('SENSOR_STALE', 'Sensor 心跳逾時，位置資料已過期')
        if run['running']:
            for wafer in run['wafers']:
                if wafer['position'] >= 0 and wafer['position'] % 2 == 0 and not wafer['completed']:
                    if timed_out(now, wafer['since'], settings['dwellSeconds']):
                        self.alarm('DWELL_TIMEOUT', 'Sensor 持續占用超過設定秒數', wafer['id'])

    def synchronize(self):
        """Persisted desired state is retried; read MES before each idempotent action."""
        run = self.state['run']
        if not run:
            return
        mes = self.state['mes']
        try:
            path = '/lots/' + run['lotId']
            status, lot = self.mes.request(path)
            if status == 404:
                status, lot = self.mes.request('/lots', {
                    'lotId': run['lotId'], 'waferIds': ','.join(w['id'] for w in run['wafers']),
                    'route': 'DEMO-SENSOR', 'actor': mes.get('createActor', 'demo-simulator'),
                })
                if status == 409:
                    status, lot = self.mes.request(path)
                elif status == 201:
                    status = 200
            if status != 200:
                raise RuntimeError(f'MES HTTP {status}')
            mes['actual'] = lot['status']
            desired = mes['desired']
            action = None
            fields = {'actor': 'demo-fdc'}
            if desired == 'HELD' and lot['status'] == 'ACTIVE':
                action = 'hold'
                fields['reason'] = '展示 FDC：' + next(a['message'] for a in self.state['alarms'] if not a['resolvedAt'])
            elif desired == 'ACTIVE' and lot['status'] == 'HELD' and mes.get('releaseRequested'):
                # Only an explicit release command can set desired back to ACTIVE.
                action = 'release'
                fields.update(actor=mes.get('releaseActor', 'demo-operator'), reason=mes.get('releaseReason', '展示人工複判'))
            elif desired == 'COMPLETED' and lot['status'] == 'ACTIVE':
                action = 'pass'
                fields.update(actor='demo-simulator', stationId='DEMO-SENSOR')
            if action:
                status, lot = self.mes.request(path + '/' + action, fields)
                if status != 200:
                    raise RuntimeError(f'MES {action}: HTTP {status}; 將重新核對狀態')
                mes['actual'] = lot['status']
                self.event('MES_' + action.upper(), lotId=run['lotId'], status=lot['status'],
                           actor=fields['actor'])
                if action == 'release':
                    mes['releaseRequested'] = False
                    self.open_follow_up(run['lotId'], fields)
            if mes['actual'] != desired:
                raise RuntimeError(f'MES 狀態 {mes["actual"]}，預期 {desired}；需人工確認')
            mes['error'] = None
        except (OSError, ValueError, RuntimeError, KeyError, StopIteration) as error:
            mes['error'] = str(error)[:240]
            run['running'] = False

    def step(self):
        run = self.state['run']
        if not run or not run['running'] or not run['connected']:
            return
        if self.state['mes']['actual'] != 'ACTIVE' or self.state['mes']['error']:
            run['running'] = False
            return
        for transition in advance(run, self.clock()):
            self.event('SENSOR', **transition)
            if transition['sensorId'] == 'S04' and transition['edge'] == 'ON':
                value = 38.0 if run['fault'] == 'measurement' else 24.0 + (run['tick'] % 5) * 0.4
                run['measurement'] = {'value': value, 'unit': '°C', 'at': self.clock(),
                                      'waferId': transition['waferId']}
                self.event('MEASUREMENT', **run['measurement'])
                if measurement(value, self.state['settings']):
                    self.alarm('MEASUREMENT_LIMIT', '展示溫度超出設定上下限', transition['waferId'])
            if transition['sensorId'] == 'S05' and transition['edge'] == 'ON':
                self.inspection(transition['waferId'], inspect(transition['waferId'], run['fault'] == 'particle'))
        if all(w['completed'] for w in run['wafers']):
            run['running'] = False
            self.state['mes']['desired'] = 'COMPLETED'
            self.event('RUN_COMPLETE', lotId=run['lotId'])

    def apply_eap_events(self):
        """把 EAP 事件套用到目前批次；位置、量測與心跳都來自事件，FDC 判斷沿用同一套規則。"""
        run = self.state['run']
        now = self.clock()
        for item in self.source.drain():
            kind = item['kind']
            if kind in ('REJECTED', 'EAP_RESTARTED', 'SEQ_GAP'):
                self.event('EAP_' + kind if kind != 'EAP_RESTARTED' else kind,
                           **{k: v for k, v in item.items() if k != 'kind'})
                continue
            if kind in ('STATUS', 'CONNECTION'):
                connected = item.get('state') == 'ONLINE' if kind == 'STATUS' else bool(item.get('connected'))
                self.event('EAP_' + kind, connected=connected, epoch=item.get('epoch'))
                # 斷線不推測位置；心跳停止後由既有的 SENSOR_STALE 規則判斷。
                if run and not connected:
                    run['connected'] = False
                elif run and kind == 'CONNECTION':
                    run['connected'], run['lastSeen'] = True, now
                continue
            if kind in ('PROCESS_STARTED', 'PROCESS_STATE'):
                self.track_equipment(kind, item)
            if not run:
                continue
            if kind == 'HEARTBEAT':
                run['connected'], run['lastSeen'] = True, now
                continue
            if kind in ('ALARM_SET', 'ALARM_CLEAR'):
                self.event('EQUIPMENT_' + kind, alid=item.get('alid'), alarmText=item.get('alarmText'))
                if kind == 'ALARM_SET':
                    self.alarm('EQUIPMENT_ALARM', f"機台警報 {item.get('alarmText')}（ALID {item.get('alid')}）")
                continue
            if item.get('lotId') not in (None, '', run['lotId']):
                continue  # 其他批次的事件不套用到目前畫面上的批次
            run['lastSeen'] = now
            if kind == 'SENSOR':
                wafer = next((w for w in run['wafers'] if w['id'] == item.get('waferId')), None)
                sensor = next((i for i, s in enumerate(SENSORS) if s['id'] == item.get('sensorId')), None)
                if wafer is None or sensor is None or item.get('edge') not in ('ON', 'OFF'):
                    self.event('EAP_REJECTED', reason='unknown_wafer_or_sensor', eventId=item.get('eventId'))
                    continue
                # 偶數為 sensor ON；離開 sensor 為站間搬送；離開最後一站即出料。
                position = sensor * 2 if item['edge'] == 'ON' else sensor * 2 + 1
                wafer['position'] = 12 if position >= 11 else position
                wafer['completed'] = wafer['position'] >= 12
                wafer['since'] = now
                self.event('SENSOR', waferId=wafer['id'], sensorId=item['sensorId'], edge=item['edge'])
            elif kind == 'MEASUREMENT' and isinstance(item.get('value'), (int, float)):
                run['measurement'] = {'value': float(item['value']), 'unit': item.get('unit') or '°C', 'at': now,
                                      'waferId': item.get('waferId')}
                self.event('MEASUREMENT', **run['measurement'])
                if measurement(run['measurement']['value'], self.state['settings']):
                    self.alarm('MEASUREMENT_LIMIT', '展示溫度超出設定上下限', item.get('waferId'))
            elif kind in ('PROCESS_STARTED', 'PROCESS_STATE'):
                self.event('EAP_' + kind, processState=item.get('processState'), ppid=item.get('ppid'))
                if item.get('processState'):
                    run['equipmentState'] = item['processState']
            elif kind == 'INSPECTION':
                defects = item.get('defects')
                wafer_ids = {w['id'] for w in run['wafers']}
                if (item.get('waferId') not in wafer_ids or not isinstance(defects, list)
                        or not all(isinstance(d, dict) and {'x', 'y', 'type', 'sizeUm'} <= set(d) for d in defects)):
                    self.event('EAP_REJECTED', reason='invalid_inspection', eventId=item.get('eventId'))
                    continue
                self.inspection(item['waferId'], [{k: d[k] for k in ('x', 'y', 'type', 'sizeUm')} for d in defects],
                                inspection_id=item['eventId'].replace('-', ''), inspected_at=item.get('equipmentTime'))
            elif kind == 'RMS_CHECK':
                self.event('EAP_RMS_CHECK', ok=item.get('ok'), ppid=item.get('ppid'), reason=item.get('reason'))
                if item.get('ok') is False:
                    self.alarm('RECIPE_MISMATCH', f"配方檢查未通過：{item.get('reason')}")
            elif kind == 'RECIPE':
                # RMS 配方管理動作（上傳、核准、下載）只記錄履歷，不影響批次狀態。
                self.event('EAP_RECIPE', ppid=item.get('ppid'), action=item.get('action'),
                           version=item.get('recipeVersion'), actor=item.get('actor'), reason=item.get('reason'))
        # 全部出料後才完成；若仍有待複判異常或 release 尚未同步，等人工 release 完成後再完成，不覆蓋 hold。
        mes = self.state['mes']
        if (run and all(w['completed'] for w in run['wafers']) and mes['desired'] == 'ACTIVE'
                and not mes.get('releaseRequested') and not any(not a['resolvedAt'] for a in self.state['alarms'])):
            run['running'] = False
            self.state['mes']['desired'] = 'COMPLETED'
            self.event('RUN_COMPLETE', lotId=run['lotId'])

    def pulse(self):
        with self.lock:
            if self.source is not None:
                self.apply_eap_events()
            # A connected paused simulator still emits heartbeat, but never moves a wafer.
            elif self.state['run'] and self.state['run']['connected']:
                self.state['run']['lastSeen'] = self.clock()
            self.evaluate()
            if self.source is None:
                self.step()
            elif self.pause_requested and self.eap is not None:
                self.pause_requested = False
                try:
                    status, reply = self.eap.post('/commands/pause', {'lotId': self.state['run']['lotId']})
                    self.event('EAP_AUTO_PAUSE', status=status, hcack=reply.get('hcack'), reason=reply.get('reason'))
                except ValueError as error:
                    self.event('EAP_AUTO_PAUSE', status=None, reason=str(error))
            self.track_state()
            self.save()  # persist hold intent before any MES network operation
            self.synchronize()
            self.flush_outbox()
            self.track_state()
            self.save()
            self.prune()

    def command(self, name, payload, actor=None):
        with self.lock:
            before = deepcopy(self.state)
            pending = list(self.pending)
            try:
                self._command(name, payload, actor)
                self.track_state()
                self.last_command_at = self.clock()
                if actor:
                    self.event('OPERATOR_COMMAND', command=name, actor=actor,
                               lotId=self.state['run']['lotId'] if self.state['run'] else None)
                    if name == 'new':
                        self.state['mes']['createActor'] = actor
                    if name == 'release':
                        self.state['mes']['releaseActor'] = actor
                self.save()
            except Exception:
                self.state = before
                self.pending = pending
                raise
            self.synchronize()
            self.save()
            return self.snapshot()

    def _command(self, name, payload, actor=None):
        run = self.state['run']
        if name == 'new':
            if run and not (all(w['completed'] for w in run['wafers'])
                            and self.state['mes']['actual'] == 'COMPLETED'):
                raise Conflict('請先完成目前批次；不可用新建批次清除異常')
            lot_id = 'SIM-' + datetime.now(timezone.utc).strftime('%m%d-') + uuid4().hex[:8]
            self.state['run'] = new_run(lot_id, self.clock())
            self.state['alarms'] = []  # durable alarm history remains in events
            self.state['mes'] = {'actual': None, 'desired': 'ACTIVE', 'error': None}
            self.event('RUN_CREATED', lotId=lot_id)
            if self.source is not None:
                run = self.state['run']
                self.eap_command('/lots', {'lotId': lot_id, 'waferIds': [w['id'] for w in run['wafers']], 'ppid': 'PH-DEMO-A'})
                run['ppid'] = 'PH-DEMO-A'
            return
        if name == 'settings':
            if run and (run['running'] or any(not a['resolvedAt'] for a in self.state['alarms'])):
                raise Conflict('請暫停並處理異常後再修改門檻')
            self.state['settings'] = limits(payload)
            self.event('SETTINGS', **self.state['settings'])
            return
        if not run:
            raise Conflict('請先建立展示批次')
        if name == 'start':
            if (any(not a['resolvedAt'] for a in self.state['alarms']) or not run['connected']
                    or self.state['mes']['actual'] != 'ACTIVE' or self.state['mes']['error']):
                raise Conflict('請確認 sensor 連線、MES 連線並先處理異常')
            if all(w['completed'] for w in run['wafers']):
                raise Conflict('批次已完成')
            if self.source is not None:
                # 第一次開工走 RMS 檢查＋S2F41 START；hold 後繼續則送 RESUME。
                command = 'resume' if run.get('equipmentStarted') else 'start'
                equipment = self.state.get('equipment') or {}
                busy_lot = equipment.get('lotId')
                if (command == 'start' and equipment.get('processState') not in (None, 'IDLE')
                        and busy_lot not in (None, run['lotId'])):
                    raise Conflict(f'機台仍在處理上一批（{busy_lot}），請等機台回到待機再開始')
                # HCACK 5（已在執行）只有在確認機台跑的就是這一批時才算完成，例如上次回覆遺失後重送；
                # 否則機台可能還在跑上一批，當成成功會讓畫面顯示已開始、實際卻沒有流片。
                already_ok = command == 'resume' or busy_lot == run['lotId']
                self.eap_command('/commands/' + command, {'lotId': run['lotId']}, already_ok=already_ok)
                run['equipmentStarted'] = True
            # Operator pause time is not machine dwell time. Fresh window on explicit resume.
            for wafer in run['wafers']:
                wafer['since'] = self.clock()
            run['running'] = True
            self.event('START')
        elif name == 'pause':
            if self.source is not None and run.get('equipmentStarted'):
                self.eap_command('/commands/pause', {'lotId': run['lotId']}, already_ok=True)
            run['running'] = False
            self.event('PAUSE')
        elif name == 'fault' and self.source is not None:
            fault = payload.get('type')
            if fault not in ('jam', 'measurement', 'particle', 'disconnect', 'recipe-tamper', 'clear'):
                raise ValueError('Unknown fault')
            if self.control is None:
                raise Conflict('未設定機台控制介面，無法注入展示故障')
            status, reply = self.control.post('/faults', {'type': fault})
            if status != 200:
                raise Conflict(f"機台控制介面拒絕：{reply.get('error') or status}")
            # 展示用故障注入；真實 EAP 不會有此介面。
            run['fault'] = None if fault == 'clear' else fault
            self.event('FAULT', type=fault, target='equipment')
        elif name == 'fault':
            fault = payload.get('type')
            if fault not in ('jam', 'measurement', 'particle', 'disconnect', 'clear'):
                raise ValueError('Unknown fault')
            if fault == 'clear':
                run['fault'] = None
                run['connected'] = True
                run['lastSeen'] = self.clock()
            elif fault == 'disconnect':
                run['connected'] = False
                run['fault'] = fault
            else:
                run['fault'] = fault
            self.event('FAULT', type=fault)
        elif name in ('split', 'rework'):
            self.disposition(name, run, payload, actor or 'demo-operator')
        elif name == 'release':
            reason = payload.get('reason')
            if not isinstance(reason, str) or not reason.strip() or len(reason) > 512:
                raise ValueError('請輸入 1–512 字複判原因')
            if run['fault'] or not run['connected']:
                raise Conflict('請先解除模擬故障，再確認 release')
            if self.state['mes']['actual'] != 'HELD' or self.state['mes']['error']:
                raise Conflict('MES 尚未確認 hold，請待連線恢復與同步完成')
            if not any(not a['resolvedAt'] for a in self.state['alarms']):
                raise Conflict('沒有待複判異常')
            for alarm in self.state['alarms']:
                if not alarm['resolvedAt']:
                    alarm['resolvedAt'] = self.clock()
            self.state['mes']['desired'] = 'ACTIVE'
            self.state['mes']['releaseReason'] = reason.strip()
            self.state['mes']['releaseRequested'] = True
            run['running'] = False
            self.event('RELEASE_REQUEST', reason=reason.strip())
        else:
            raise ValueError('Unknown command')

    def disposition(self, name, run, payload, actor):
        """hold 批次的另外兩種處置：拆出異常片號成子批（子批維持 hold），或整批回本站重工。
        兩者都直接呼叫 MES，成功後才改本地狀態；EAP 模式的片號在實體機台上，需實際搬運，暫不支援。"""
        label = '拆批' if name == 'split' else '重工'
        if self.source is not None:
            raise Conflict(f'EAP 模式尚未支援{label}：機台上的片號需實際搬運')
        reason = payload.get('reason')
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 512:
            raise ValueError(f'請輸入 1–512 字{label}原因')
        reason = reason.strip()
        open_alarms = [a for a in self.state['alarms'] if not a['resolvedAt']]
        if self.state['mes']['actual'] != 'HELD' or self.state['mes']['error'] or not open_alarms:
            raise Conflict(f'只有 MES 已確認 hold 且有待複判異常的批次可{label}')
        lot_id = run['lotId']
        if name == 'split':
            active = [w for w in run['wafers'] if not w.get('splitLot')]
            flagged = [w['id'] for w in active if w['id'] in {a.get('waferId') for a in open_alarms}]
            if not flagged:
                raise Conflict('待複判異常沒有對應片號（例如 sensor 逾時），無法拆批')
            if len(flagged) == len(active):
                raise Conflict('異常片號涵蓋整批，請改用重工或 release')
            child = f"{lot_id}.H{len(run.get('splits', [])) + 1}"
            status, reply = self.mes_call(f'/lots/{lot_id}/split', {
                'childLotId': child, 'waferIds': ','.join(flagged), 'reason': reason, 'actor': actor})
            if status == 409 and reply.get('error') == 'lot_exists':
                # 上次 MES 已完成但回應遺失：子批的母批與片號相符才視為同一次拆批。
                status, reply = self.mes_call('/lots/' + child)
                if status != 200 or reply.get('parentLotId') != lot_id or reply.get('waferIds') != flagged:
                    raise Conflict(f'MES 已有子批 {child}，但內容不符；請人工確認')
            elif status != 201:
                raise Conflict(f"MES 拒絕拆批：{reply.get('error') or status}")
            for wafer in run['wafers']:
                if wafer['id'] in flagged:
                    wafer.update(splitLot=child, completed=True, since=self.clock())
            run.setdefault('splits', []).append({'lotId': child, 'waferIds': flagged, 'reason': reason, 'at': self.clock()})
            self.event('LOT_SPLIT', lotId=lot_id, childLotId=child, waferIds=flagged, reason=reason, actor=actor)
            return
        if run['fault'] or not run['connected']:
            raise Conflict('請先解除模擬故障，再送重工')
        status, reply = self.mes_call(f'/lots/{lot_id}/rework', {'stationId': 'DEMO-SENSOR', 'reason': reason, 'actor': actor})
        if status != 200:
            raise Conflict(f"MES 拒絕重工：{reply.get('error') or status}")
        now = self.clock()
        for alarm in open_alarms:
            alarm['resolvedAt'] = now
        for wafer in run['wafers']:
            if not wafer.get('splitLot'):
                wafer.update(position=-1, completed=False, since=now)
        run.update(tick=0, running=False, reworkCount=reply.get('reworkCount', run.get('reworkCount', 0) + 1))
        self.state['mes'].update(actual=reply.get('status', 'ACTIVE'), desired='ACTIVE', releaseRequested=False)
        self.event('LOT_REWORK', lotId=lot_id, stationId='DEMO-SENSOR', reworkCount=run['reworkCount'],
                   reason=reason, actor=actor)

    def mes_call(self, path, fields=None):
        try:
            return self.mes.request(path, fields)
        except (OSError, ValueError) as error:
            raise Conflict(f'MES 連線失敗，請重新整理確認狀態：{type(error).__name__}') from None

    def track_equipment(self, kind, item):
        """記錄機台目前在跑哪一批；PROCESS_STATE 報告不帶批號，回到 IDLE 時才清掉。"""
        equipment = self.state.setdefault('equipment', {'processState': None, 'lotId': None})
        if kind == 'PROCESS_STARTED':
            equipment['lotId'] = item.get('lotId') or None
            equipment['processState'] = item.get('processState') or 'EXECUTING'
        elif item.get('processState'):
            equipment['processState'] = item['processState']
            if item['processState'] == 'IDLE':
                equipment['lotId'] = None

    def eap_command(self, path, body, already_ok=False):
        """呼叫 EAP 指令 HTTP；機台拒絕（HCACK≠0）或 RMS 未通過時以 409 回報原因。"""
        if self.eap is None:
            raise Conflict('未設定 EAP 指令介面')
        from eap_source import EapUnavailable
        status, reply = self.eap.post(path, body)
        if status == 200:
            return reply
        if already_ok and status == 409 and reply.get('hcack') == 5:
            return reply  # 機台已在目標狀態（例如已在加工），視為完成
        reason = reply.get('reason') or reply.get('error') or f'HTTP {status}'
        if status == 409 and reply.get('error') == 'rms_failed':
            raise Conflict(f'RMS 擋下開工：{reason}')
        if status == 409:
            raise Conflict(f"機台拒絕：HCACK {reply.get('hcack')}（{reason}）")
        raise EapUnavailable(f'EAP 無法執行：{reason}')

    def snapshot(self):
        with self.lock:
            result = deepcopy(self.state)
            result['now'] = self.clock()
            result['mode'] = 'SIMULATION' if self.source is None else 'EAP'
            result['layout'] = deepcopy(SENSORS)
            result['quality'] = {'services': sorted(self.quality), 'outbox': self.outbox_size()}
            result['equipmentStates'] = self.equipment_states()
            result['events'] = [dict(json.loads(row[3]), id=row[0], at=row[1], kind=row[2])
                                for row in self.db.execute('SELECT id,at,kind,detail FROM events ORDER BY id DESC LIMIT 80')]
            return result

    def close(self):
        with self.lock:
            self.db.close()


def check_demo_bind(host, environ):
    """DEMO_MODE 不需登入，只能綁 loopback；容器內綁 0.0.0.0 需另設 DEMO_CONTAINER=1。"""
    if environ.get('DEMO_MODE') != '1':
        return
    if host == '127.0.0.1' or (host == '0.0.0.0' and environ.get('DEMO_CONTAINER') == '1'):
        return
    raise ValueError('DEMO_MODE only binds to 127.0.0.1 (or 0.0.0.0 inside the demo container with DEMO_CONTAINER=1)')


QUALITY_SERVICES = {'defects': 'DEFECT_INSPECTION_URL', 'analytics': 'ANALYTICS_URL', 'followup': 'FOLLOW_UP_URL'}


def quality_clients(environ):
    """有設定網址的品質服務才啟用；共用 QUALITY_SERVICE_TOKEN（至少 32 字元）。"""
    urls = {name: environ.get(variable, '').strip() for name, variable in QUALITY_SERVICES.items()}
    if not any(urls.values()):
        return {}
    token = environ.get('QUALITY_SERVICE_TOKEN', '')
    if len(token) < 32:
        raise ValueError('QUALITY_SERVICE_TOKEN must contain at least 32 characters when quality services are configured')
    from eap_source import HttpJson
    return {name: HttpJson(url, token, timeout=4) for name, url in urls.items() if url}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8082)
    parser.add_argument('--database', default='data/equipment.sqlite')
    parser.add_argument('--mes-url', default='http://127.0.0.1:8081')
    parser.add_argument('--session-directory', default='data/sessions')
    parser.add_argument('--env-file', default=str(ROOT / '.env'))
    args = parser.parse_args()
    load_environment(args.env_file)
    check_demo_bind(args.host, os.environ)
    Path(args.database).resolve().parent.mkdir(parents=True, exist_ok=True)
    if len(os.environ.get('MES_SERVICE_TOKEN', '')) < 32:
        raise ValueError('MES_SERVICE_TOKEN must contain at least 32 characters')
    source = eap = control = None
    if os.environ.get('EQUIPMENT_SOURCE', 'simulator') == 'eap':
        from eap_source import EapEventSource, HttpJson, start_mqtt
        token = os.environ.get('EAP_SERVICE_TOKEN', '')
        if len(token) < 32:
            raise ValueError('EAP_SERVICE_TOKEN must contain at least 32 characters in eap mode')
        eap = HttpJson(os.environ.get('EAP_URL', 'http://127.0.0.1:8085'), token)
        control = HttpJson(os.environ.get('EQUIPMENT_CONTROL_URL', 'http://127.0.0.1:8084'))
        source = EapEventSource()
        host, _, port = os.environ.get('MQTT_BROKER', '127.0.0.1:1883').partition(':')
        start_mqtt(source, host, int(port or 1883))
        print(f'Equipment source: EAP via MQTT {host}:{port or 1883} ({source.events_topic})', flush=True)
    elif os.environ.get('EQUIPMENT_SOURCE', 'simulator') != 'simulator':
        raise ValueError('EQUIPMENT_SOURCE must be simulator or eap')
    quality = quality_clients(os.environ)
    try:
        retention = int(os.environ.get('MONITOR_RETENTION_DAYS', '30'))
    except ValueError:
        raise SystemExit('MONITOR_RETENTION_DAYS 須為整數天數') from None
    if not 0 <= retention <= 3650:
        raise SystemExit('MONITOR_RETENTION_DAYS 須為 0（永久保留）或 1–3650')
    monitor = Monitor(args.database, MesClient(args.mes_url), source=source, eap=eap, control=control, quality=quality,
                      retention_days=retention)
    from web import create_app
    from waitress import create_server
    from urllib.parse import urlsplit
    app = create_app(monitor, {'SESSION_DIRECTORY': args.session_directory})
    server = create_server(app, host=args.host, port=args.port,
                           url_scheme=urlsplit(app.config['APP_ORIGIN']).scheme)
    stopping = threading.Event()

    idle_reset = app.config['PUBLIC_DEMO_IDLE_RESET'] if app.config['PUBLIC_DEMO'] else None

    def loop():
        while not stopping.wait(2):
            try:
                if idle_reset:
                    monitor.reset_if_idle(idle_reset)
                monitor.pulse()
            except Exception as error:
                print('Monitor pulse failed:', type(error).__name__, file=sys.stderr)

    worker = threading.Thread(target=loop, daemon=True)
    worker.start()
    print(f'Equipment monitor: http://{args.host}:{args.port} (SIMULATION ONLY)', flush=True)
    if app.config['PUBLIC_DEMO']:
        print(f'*** PUBLIC DEMO: no login, shared simulated line, idle reset after {idle_reset}s; '
              f'frontend origins {app.config["PUBLIC_DEMO_ORIGINS"]} ***', flush=True)
    if app.config['DEMO_MODE']:
        print(f'*** DEMO MODE: SSO disabled, operator actions recorded as demo-operator. Open {app.config["APP_ORIGIN"]} ***', flush=True)
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    finally:
        stopping.set()
        server.close()
        worker.join(timeout=20)
        if not worker.is_alive():
            monitor.close()


if __name__ == '__main__':
    main()
