"""啟動隔離 Java MES，確認不能繞過內部 token，並重跑既有 HTTP 流程。"""

from pathlib import Path
import json
import os
import secrets
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
java = str(Path(os.environ['JAVA_HOME'])/'bin/java') if os.environ.get('JAVA_HOME') else shutil.which('java')
opener = build_opener(ProxyHandler({}))


def main():
    with TemporaryDirectory(prefix='array-mes-auth-') as directory:
        env = dict(os.environ, MES_SERVICE_TOKEN=secrets.token_urlsafe(32), MES_DB_PATH=str(Path(directory)/'mes.sqlite'))
        process = subprocess.Popen([java, '--enable-native-access=ALL-UNNAMED', '-cp', str(ROOT/'build/deps/sqlite-jdbc.jar'),
                                    str(ROOT/'services/mes/MesServer.java')], cwd=ROOT, env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(200):
                if process.poll() is not None:
                    raise RuntimeError('Java MES failed to start')
                try:
                    with opener.open('http://127.0.0.1:8081/health', timeout=1):
                        break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError('MES readiness timeout')
            for token in ('', 'wrong-token'):
                try:
                    opener.open(Request('http://127.0.0.1:8081/lots', headers={'Authorization': 'Bearer '+token}))
                except HTTPError as error:
                    assert error.code == 401
                    assert json.load(error)['error'] == 'service_auth_required'
                else:
                    raise AssertionError('MES accepted unauthorized request')
            with opener.open(Request('http://127.0.0.1:8081/lots', headers={'Authorization':'Bearer '+env['MES_SERVICE_TOKEN']})) as response:
                assert response.status == 200
            for script in ('tests/smoke_mes.py', 'tests/mes_workflow.py'):
                subprocess.run([sys.executable, script], cwd=ROOT, env=env, check=True)
            print('MES service authentication: absent/wrong rejected; valid accepted; 12 existing HTTP tests passed')
        finally:
            process.terminate()
            process.wait(timeout=15)


if __name__ == '__main__':
    main()
