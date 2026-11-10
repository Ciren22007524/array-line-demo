"""SSO-protected synthetic equipment/FDC monitor and same-origin dashboard."""

import argparse
from copy import deepcopy
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'simulator'))
from equipment import SENSORS, advance, new_run
from rules import DEFAULT_LIMITS, limits, measurement, timed_out
from auth import AuthenticationError, SSO


class Conflict(Exception):
    pass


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
        self.save()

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


def handler(monitor, auth):
    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, payload, cookies=()):
            data = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(data)))
            for cookie in cookies:
                self.send_header('Set-Cookie', cookie)
            self.end_headers()
            self.wfile.write(data)

        def redirect(self, location, cookies=()):
            self.send_response(303)
            self.send_header('Location', location)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            for cookie in cookies:
                self.send_header('Set-Cookie', cookie)
            self.send_header('Content-Length', '0')
            self.end_headers()

        def user_session(self):
            return auth.session(self.headers.get('Cookie'))

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == '/auth/login':
                try:
                    location, cookie = auth.begin(self.headers.get('Cookie'))
                    self.redirect(location, [cookie])
                except Exception:
                    self.reply(503, {'error': 'sso_unavailable'})
                return
            if path == '/auth/callback':
                try:
                    query = parse_qs(urlsplit(self.path).query, keep_blank_values=True, max_num_fields=10)
                    if any(len(values) != 1 for values in query.values()):
                        raise AuthenticationError('duplicate_parameter')
                    cookies = auth.callback(self.headers.get('Cookie'), {k: v[0] for k, v in query.items()})
                    self.redirect('/', cookies)
                except Exception:
                    self.redirect('/login?error=login_failed', [auth.cookie(auth.transaction_cookie, '', 0)])
                return
            session = self.user_session()
            if path.startswith('/api/') and not session:
                self.reply(401, {'error': 'login_required'})
                return
            if path == '/api/auth/session':
                self.reply(200, session)
                return
            if path == '/api/state':
                self.reply(200, monitor.snapshot())
                return
            if path == '/' and not session:
                self.redirect('/login')
                return
            allowed = {'/': 'index.html', '/login': 'login.html', '/login.js': 'login.js',
                       '/app.js': 'app.js', '/style.css': 'style.css', '/favicon.svg': 'favicon.svg'}
            if path not in allowed:
                self.reply(404, {'error': 'not_found'})
                return
            data = (ROOT / 'apps/equipment-monitor' / allowed[path]).read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'text/javascript; charset=utf-8' if path.endswith('.js') else
                             'text/css; charset=utf-8' if path.endswith('.css') else
                             'image/svg+xml' if path.endswith('.svg') else 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'same-origin')
            self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            session = self.user_session()
            if not session:
                self.reply(401, {'error': 'login_required'})
                return
            # 使用設定的外部 origin，不信任代理標頭或任意 Host。
            origin = self.headers.get('Origin')
            if origin != auth.origin:
                self.reply(403, {'error': 'origin_not_allowed'})
                return
            import secrets
            is_logout = urlsplit(self.path).path == '/auth/logout'
            form_logout = is_logout and self.headers.get('Content-Type', '').split(';')[0] == 'application/x-www-form-urlencoded'
            csrf = self.headers.get('X-CSRF-Token', '')
            if form_logout:
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 0 < length <= 2048:
                        raise ValueError('invalid_length')
                    fields = parse_qs(self.rfile.read(length).decode(), keep_blank_values=True, max_num_fields=10)
                    csrf = fields['csrf'][0] if len(fields.get('csrf', [])) == 1 else ''
                except (ValueError, UnicodeError):
                    self.reply(400, {'error': 'invalid_request'})
                    return
            if not csrf.isascii() or not secrets.compare_digest(csrf, session['csrfToken']):
                self.reply(403, {'error': 'csrf_failed'})
                return
            if is_logout:
                cookies = [auth.logout(self.headers.get('Cookie'))]
                if form_logout:
                    self.redirect('/', cookies)
                else:
                    self.reply(200, {'ok': True}, cookies)
                return
            try:
                if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                    self.reply(415, {'error': 'Use application/json'})
                    return
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 8192:
                    self.reply(413, {'error': 'body_too_large_or_empty'})
                    return
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError('Expected object')
                path = urlsplit(self.path).path
                if not path.startswith('/api/commands/'):
                    self.reply(404, {'error': 'not_found'})
                    return
                self.reply(200, monitor.command(path.removeprefix('/api/commands/'), payload, actor=session['user']['sub']))
            except Conflict as error:
                self.reply(409, {'error': str(error)})
            except (ValueError, TypeError) as error:
                self.reply(400, {'error': str(error)})
            except Exception as error:
                print('Monitor request failed:', type(error).__name__, file=sys.stderr)
                self.reply(500, {'error': 'monitor_storage_error'})

        def log_message(self, *_args):
            pass
    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8082)
    parser.add_argument('--database', default='data/equipment.sqlite')
    parser.add_argument('--mes-url', default='http://127.0.0.1:8081')
    parser.add_argument('--auth-database', default='data/auth.sqlite')
    args = parser.parse_args()
    Path(args.database).resolve().parent.mkdir(parents=True, exist_ok=True)
    Path(args.auth_database).resolve().parent.mkdir(parents=True, exist_ok=True)
    if len(os.environ.get('MES_SERVICE_TOKEN', '')) < 32:
        raise ValueError('MES_SERVICE_TOKEN must contain at least 32 characters')
    auth = SSO.from_env(args.auth_database)
    monitor = Monitor(args.database, MesClient(args.mes_url))
    server = ThreadingHTTPServer((args.host, args.port), handler(monitor, auth))
    stopping = threading.Event()

    def loop():
        while not stopping.wait(2):
            try:
                monitor.pulse()
            except Exception as error:
                print('Monitor pulse failed:', type(error).__name__, file=sys.stderr)

    worker = threading.Thread(target=loop, daemon=True)
    worker.start()
    print(f'Equipment monitor: http://{args.host}:{args.port} (SIMULATION ONLY)', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stopping.set()
        server.server_close()
        worker.join(timeout=20)
        if not worker.is_alive():
            monitor.close()
            auth.close()


if __name__ == '__main__':
    main()
