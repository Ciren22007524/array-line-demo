"""Real Java MES + Python monitor + isolated RSA OIDC provider, no production access."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import requests

from sso import Provider, WebFixture
from monitor import MesClient, Monitor

ROOT = Path(__file__).resolve().parents[1]


class LocalStack:
    """Disposable services for HTTP tests and local browser verification."""
    def __enter__(self):
        self.cleanup = ExitStack()
        try:
            self.directory = Path(self.cleanup.enter_context(TemporaryDirectory(prefix='array-main-sso-')))
            self.http = requests.Session()
            self.http.trust_env = False
            self.cleanup.callback(self.http.close)
            self.token = secrets.token_urlsafe(32)
            java = str(Path(os.environ['JAVA_HOME']) / 'bin/java') if os.environ.get('JAVA_HOME') else shutil.which('java')
            self.mes = subprocess.Popen([
                java, '--enable-native-access=ALL-UNNAMED', '-cp', str(ROOT/'build/deps/sqlite-jdbc.jar'),
                str(ROOT/'services/mes/MesServer.java'),
            ], cwd=ROOT, env=dict(os.environ, MES_SERVICE_TOKEN=self.token,
                                 MES_DB_PATH=str(self.directory/'mes.sqlite')),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.cleanup.callback(self.stop_mes)
            for _ in range(200):
                if self.mes.poll() is not None:
                    raise RuntimeError('Java MES failed to start; port 8081 must be free')
                try:
                    if self.http.get('http://127.0.0.1:8081/health', timeout=1).status_code == 200:
                        break
                except requests.RequestException:
                    pass
                time.sleep(.1)
            else:
                raise RuntimeError('MES readiness timeout')
            self.provider = Provider()
            self.cleanup.callback(self.provider.close)
            self.now = time.time()
            with patch.dict(os.environ, MES_SERVICE_TOKEN=self.token):
                self.monitor = Monitor(str(self.directory/'monitor.sqlite'), MesClient('http://127.0.0.1:8081'),
                                       clock=lambda: self.now)
            self.cleanup.callback(self.monitor.close)
            self.web = WebFixture(self.directory, self.provider, self.monitor)
            self.origin = self.web.origin
            self.cleanup.callback(self.web.close)
            return self
        except BaseException:
            self.cleanup.close()
            raise

    def stop_mes(self):
        if self.mes.poll() is None:
            self.mes.terminate()
        self.mes.wait(timeout=15)

    def __exit__(self, *_args):
        self.cleanup.close()

    def pulse(self):
        self.now += 2
        self.monitor.pulse()

    def lot(self, lot_id):
        result = self.http.get('http://127.0.0.1:8081/lots/'+lot_id,
                               headers={'Authorization': 'Bearer '+self.token}, timeout=5)
        result.raise_for_status()
        return result.json()


class MainAppTest(unittest.TestCase):
    def test_login_commands_identity_history_expiry_and_logout(self):
        with LocalStack() as app:
            user = requests.Session()
            user.trust_env = False
            self.addCleanup(user.close)
            def get(path, **options):
                return user.get(app.origin+path, timeout=10, **options)
            def post(command, payload=None, **headers):
                return user.post(app.origin+'/api/commands/'+command, json=payload or {}, timeout=10,
                                 headers={'Origin': app.origin, 'X-CSRF-Token': csrf, **headers})
            self.assertEqual(get('/', allow_redirects=False).headers['Location'], '/login')
            for path in ('/api/state', '/api/auth/session'):
                self.assertEqual(get(path).status_code, 401)
            self.assertEqual(user.post(app.origin+'/api/commands/new', json={}).status_code, 401)
            # Real HTTP redirects through the isolated OIDC provider and backend callback.
            login = get('/auth/login')
            self.assertEqual(login.status_code, 200)
            self.assertIn('流片監控', login.text)
            identity = get('/api/auth/session').json()
            self.assertEqual(identity['user'], app.provider.profile)
            self.assertNotIn('access_token', json.dumps(identity))
            self.assertNotIn('server-only-access-token', login.text)
            csrf = identity['csrfToken']
            for headers in ({'X-CSRF-Token': ''}, {'Origin': 'null'}, {'Origin': 'https://evil.test'}):
                self.assertEqual(post('new', **headers).status_code, 403)
            self.assertIsNone(get('/api/state').json()['run'])
            # Browser-provided actor/identity cannot override the authenticated subject.
            created = post('new', {'actor': 'forged-admin', 'user': {'sub': 'forged-admin'}})
            self.assertEqual(created.status_code, 200, created.text)
            lot_id = created.json()['run']['lotId']
            self.assertEqual(app.lot(lot_id)['history'][0]['actor'], 'usr_test')
            for command in ('start', 'pause'):
                self.assertEqual(post(command).status_code, 200)
            self.assertEqual(post('fault', {'type': 'measurement'}).status_code, 200)
            self.assertEqual(post('start').status_code, 200)
            for _ in range(20):
                app.pulse()
                if app.monitor.state['mes']['actual'] == 'HELD':
                    break
            self.assertEqual(app.monitor.state['mes']['actual'], 'HELD')
            self.assertEqual(post('fault', {'type': 'clear'}).status_code, 200)
            released = post('release', {'reason': '本機 SSO 複判', 'actor': 'forged-admin'})
            self.assertEqual(released.status_code, 200, released.text)
            history = app.lot(lot_id)['history']
            self.assertEqual(next(e for e in history if e['type']=='HOLD')['actor'], 'demo-fdc')
            release = next(e for e in history if e['type']=='RELEASE')
            self.assertEqual(release['actor'], 'usr_test')
            self.assertEqual(release['reason'], '本機 SSO 複判')
            events = get('/api/state').json()['events']
            commands = [e for e in events if e['kind']=='OPERATOR_COMMAND']
            self.assertTrue({'new','start','pause','fault','release'} <= {e['command'] for e in commands})
            self.assertTrue(all(e['actor']=='usr_test' and e['lotId']==lot_id for e in commands))
            with sqlite3.connect(app.directory/'monitor.sqlite') as database:
                records = database.execute("SELECT detail FROM events WHERE kind='OPERATOR_COMMAND'").fetchall()
                self.assertEqual(len(records), len(commands))
                self.assertTrue(all(json.loads(row[0])['actor']=='usr_test' for row in records))
            # Expiry blocks both reading and commands without adding an audit record.
            cache_client = app.web.app.test_client()
            cache_client.set_cookie('array_oauth2_dev_session', user.cookies.get('array_oauth2_dev_session'))
            with cache_client.session_transaction() as saved:
                saved['expiresAt'] = 0
            self.assertEqual(get('/api/state').status_code, 401)
            self.assertEqual(post('pause').status_code, 401)
            self.assertEqual(len(app.monitor.snapshot()['events']), len(events))
            self.assertEqual(get('/auth/login').status_code, 200)
            csrf = get('/api/auth/session').json()['csrfToken']
            result = user.post(app.origin+'/auth/logout', json={},
                               headers={'Origin': app.origin, 'X-CSRF-Token': csrf}, timeout=10)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(get('/api/state').status_code, 401)
            self.assertEqual(post('start').status_code, 401)
            self.assertEqual(get('/', allow_redirects=False).headers['Location'], '/login')


if __name__ == '__main__':
    unittest.main(verbosity=2)
