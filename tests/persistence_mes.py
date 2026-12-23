"""Isolated SQLite tests. Stop MES first; requires Java 25 and fetched JDBC."""

import json
import secrets
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

os.environ.setdefault('MES_SERVICE_TOKEN', secrets.token_urlsafe(32))

REPO = Path(__file__).resolve().parents[1]
JAVA = str(Path(os.environ['JAVA_HOME']) / 'bin/java') if os.environ.get('JAVA_HOME') else shutil.which('java')
COMMAND = [JAVA, '--enable-native-access=ALL-UNNAMED', '-cp', str(REPO / 'build/deps/sqlite-jdbc.jar'),
           str(REPO / 'services/mes/MesServer.java')]


class PersistenceTest(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory(prefix='mes-sqlite-test-')
        self.addCleanup(self.temporary.cleanup)
        self.db = Path(self.temporary.name) / 'nested/mes.sqlite'
        self.log = Path(self.temporary.name) / 'server.log'
        self.process = None
        self.opener = build_opener(ProxyHandler({}))

    def tearDown(self):
        self.stop()
        if self.db.exists():
            with sqlite3.connect(self.db) as connection:
                self.assertEqual(connection.execute('PRAGMA integrity_check').fetchall(), [('ok',)])
                self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])

    def spawn(self):
        try:
            with socket.create_connection(('127.0.0.1', 8081), timeout=1):
                raise RuntimeError('Stop the existing MES before running persistence tests')
        except ConnectionRefusedError:
            pass
        environment = os.environ.copy()
        environment['MES_DB_PATH'] = str(self.db)
        with self.log.open('a') as log:
            self.process = subprocess.Popen(COMMAND, cwd=REPO, env=environment, stdout=log, stderr=log)

    def start(self):
        self.spawn()
        for _ in range(200):
            if self.process.poll() is not None:
                self.fail(self.log.read_text())
            try:
                with self.opener.open('http://127.0.0.1:8081/health', timeout=1) as response:
                    if response.status == 200:
                        return
            except OSError:
                time.sleep(0.1)
        self.fail('MES readiness timeout: ' + self.log.read_text())

    def stop(self, force=False):
        if self.process is not None:
            if self.process.poll() is None:
                if force:
                    self.process.kill()
                else:
                    self.process.terminate()
                try:
                    self.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            self.process = None

    def request(self, path, **fields):
        data = urlencode(fields).encode() if fields else None
        request = Request('http://127.0.0.1:8081' + path, data=data,
                          headers={'Content-Type': 'application/x-www-form-urlencoded', 'Authorization': 'Bearer ' + os.environ['MES_SERVICE_TOKEN']})
        try:
            response = self.opener.open(request, timeout=10)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def create(self):
        status, lot = self.request('/lots', lotId='PERSIST', waferIds='PERSIST-01,PERSIST-02',
                                   route='S1,S2', actor='test')
        self.assertEqual(status, 201)
        return lot

    def action(self, action, **fields):
        return self.request('/lots/PERSIST/' + action, actor='test', **fields)

    def snapshot(self):
        status, lot = self.request('/lots/PERSIST')
        self.assertEqual(status, 200)
        return lot

    def test_restart_retains_state_history_and_unique_ids(self):
        self.start()
        self.create()
        self.assertEqual(self.action('pass', stationId='S1')[0], 200)
        self.assertEqual(self.action('hold', reason='測試待複判')[0], 200)
        before = self.snapshot()
        self.stop()
        self.start()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.action('pass', stationId='S2')[1]['error'], 'lot_held')
        status, error = self.request('/lots', lotId='OTHER', waferIds='FRESH,PERSIST-01', route='S1', actor='test')
        self.assertEqual((status, error['error']), (409, 'wafer_exists'))
        self.assertEqual(self.action('release', reason='測試通過')[0], 200)
        self.assertEqual(self.action('pass', stationId='S2')[1]['status'], 'COMPLETED')
        final = self.snapshot()
        self.stop()
        self.start()
        self.assertEqual(self.snapshot(), final)
        with sqlite3.connect(self.db) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM wafers WHERE id='FRESH'").fetchone()[0], 0)

    def test_forced_kill_recovers_acknowledged_transaction(self):
        self.start()
        self.create()
        self.assertEqual(self.action('hold', reason='crash test')[0], 200)
        before = self.snapshot()
        self.stop(force=True)
        self.start()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.action('release', reason='recovered')[0], 200)

    def test_history_insert_failure_rolls_back_state(self):
        self.start()
        self.create()
        before = self.snapshot()
        with sqlite3.connect(self.db) as connection:
            connection.execute("CREATE TRIGGER fail_pass BEFORE INSERT ON events WHEN NEW.type='PASS' BEGIN SELECT RAISE(ABORT, 'injected test failure'); END")
        status, error = self.action('pass', stationId='S1')
        self.assertEqual((status, error['error']), (500, 'storage_error'))
        self.assertEqual(self.snapshot(), before)
        with sqlite3.connect(self.db) as connection:
            self.assertEqual(connection.execute("SELECT station_index,event_count FROM lots WHERE id='PERSIST'").fetchone(), (0, 1))
            connection.execute('DROP TRIGGER fail_pass')
        self.assertEqual(self.action('pass', stationId='S1')[0], 200)

    def test_busy_database_returns_503_without_changes(self):
        self.start()
        self.create()
        before = self.snapshot()
        with sqlite3.connect(self.db) as connection:
            connection.execute('BEGIN IMMEDIATE')
            try:
                status, error = self.action('hold', reason='blocked by other writer')
                self.assertEqual((status, error['error']), (503, 'storage_busy'))
            finally:
                connection.rollback()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.action('hold', reason='retry after lock released')[0], 200)

    def test_v1_database_is_migrated_with_lots_kept(self):
        self.db.parent.mkdir(parents=True)
        with sqlite3.connect(self.db) as connection:
            connection.executescript('''
                CREATE TABLE lots (id TEXT PRIMARY KEY, station_index INTEGER NOT NULL DEFAULT 0, held INTEGER NOT NULL DEFAULT 0 CHECK(held IN (0,1)), hold_reason TEXT, event_count INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE wafers (id TEXT PRIMARY KEY, lot_id TEXT NOT NULL REFERENCES lots(id), position INTEGER NOT NULL, UNIQUE(lot_id, position));
                CREATE TABLE route (lot_id TEXT NOT NULL REFERENCES lots(id), position INTEGER NOT NULL, station TEXT NOT NULL, PRIMARY KEY(lot_id, position), UNIQUE(lot_id, station));
                CREATE TABLE events (lot_id TEXT NOT NULL REFERENCES lots(id), sequence INTEGER NOT NULL, type TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL, station TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(lot_id, sequence));
                INSERT INTO lots(id, event_count) VALUES('PERSIST', 1);
                INSERT INTO wafers VALUES('PERSIST-01','PERSIST',0),('PERSIST-02','PERSIST',1);
                INSERT INTO route VALUES('PERSIST',0,'S1'),('PERSIST',1,'S2');
                INSERT INTO events VALUES('PERSIST',1,'CREATE','old','','','2026-01-01T00:00:00Z');
                PRAGMA user_version=1;''')
        self.start()
        lot = self.snapshot()
        self.assertEqual((lot['parentLotId'], lot['reworkCount'], lot['historyTotal']), (None, 0, 1))
        self.action('hold', reason='after upgrade')
        self.assertEqual(self.action('split', childLotId='PERSIST.H1', waferIds='PERSIST-02', reason='isolate')[0], 201)
        self.stop()
        self.start()
        self.assertEqual(self.request('/lots/PERSIST.H1')[1]['parentLotId'], 'PERSIST')
        with sqlite3.connect(self.db) as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 2)

    def test_unknown_schema_refuses_start_without_reset(self):
        self.db.parent.mkdir(parents=True)
        with sqlite3.connect(self.db) as connection:
            connection.execute('PRAGMA user_version=99')
            connection.execute('CREATE TABLE preserved(value TEXT)')
            connection.execute("INSERT INTO preserved VALUES('keep')")
        self.spawn()
        self.assertNotEqual(self.process.wait(timeout=20), 0)
        with sqlite3.connect(self.db) as connection:
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 99)
            self.assertEqual(connection.execute('SELECT value FROM preserved').fetchall(), [('keep',)])


if __name__ == '__main__':
    unittest.main(verbosity=2)
