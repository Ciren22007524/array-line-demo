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
    def __init__(self, database, mes, clock=time.time):
        self.lock = threading.RLock()
        self.clock = clock
        self.mes = mes
        self.db = sqlite3.connect(database, check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        version = self.db.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0, 1):
            self.db.close()
            raise ValueError('Unsupported monitor schema version')
        self.db.execute('CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, at REAL NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL)')
        self.db.execute('PRAGMA user_version=1')
        row = self.db.execute('SELECT value FROM state WHERE id=1').fetchone()
        self.state = json.loads(row[0]) if row else {
            'settings': dict(DEFAULT_LIMITS), 'run': None, 'alarms': [],
            'mes': {'actual': None, 'desired': 'ACTIVE', 'error': None},
        }
        # Reopening does not resume motion. A restart never refreshes sensor timestamps.
        if self.state['run']:
            self.state['run']['running'] = False
        self.pending = []
        self.last_command_at = self.clock()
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
        self.pending.clear()

    def alarm(self, code, message, wafer_id=None):
        if any(a['code'] == code and a['waferId'] == wafer_id and not a['resolvedAt']
               for a in self.state['alarms']):
            return
        item = {'id': uuid4().hex, 'code': code, 'message': message, 'waferId': wafer_id,
                'at': self.clock(), 'resolvedAt': None}
        self.state['alarms'].append(item)
        self.state['run']['running'] = False
        self.state['mes']['desired'] = 'HELD'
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
        if all(w['completed'] for w in run['wafers']):
            run['running'] = False
            self.state['mes']['desired'] = 'COMPLETED'
            self.event('RUN_COMPLETE', lotId=run['lotId'])

    def pulse(self):
        with self.lock:
            # A connected paused simulator still emits heartbeat, but never moves a wafer.
            if self.state['run'] and self.state['run']['connected']:
                self.state['run']['lastSeen'] = self.clock()
            self.evaluate()
            self.step()
            self.save()  # persist hold intent before any MES network operation
            self.synchronize()
            self.save()

    def command(self, name, payload, actor=None):
        with self.lock:
            before = deepcopy(self.state)
            pending = list(self.pending)
            try:
                self._command(name, payload)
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

    def _command(self, name, payload):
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
            # Operator pause time is not machine dwell time. Fresh window on explicit resume.
            for wafer in run['wafers']:
                wafer['since'] = self.clock()
            run['running'] = True
            self.event('START')
        elif name == 'pause':
            run['running'] = False
            self.event('PAUSE')
        elif name == 'fault':
            fault = payload.get('type')
            if fault not in ('jam', 'measurement', 'disconnect', 'clear'):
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

    def snapshot(self):
        with self.lock:
            result = deepcopy(self.state)
            result['now'] = self.clock()
            result['mode'] = 'SIMULATION'
            result['layout'] = deepcopy(SENSORS)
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
    monitor = Monitor(args.database, MesClient(args.mes_url))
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
