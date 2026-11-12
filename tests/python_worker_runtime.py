"""在真正 workerd／Pyodide／D1 runtime 驗證共用 Flask OAuth2。"""
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
from sso import Provider
from client_settings import MODE

project = ROOT/'cloudflare/python-app'
provider = Provider()
provider.expires_in = 10
client = requests.Session()
client.trust_env = False
origin = 'http://127.0.0.1:8790'
variables = project/'.dev.vars'
if variables.exists():
    raise RuntimeError('Refusing to overwrite an existing .dev.vars file')
prefix = MODE.upper()
other = 'OAUTH2' if prefix == 'OIDC' else 'OIDC'
variables.write_text(f'APP_ORIGIN="{origin}"\n'+
                     ''.join(f'{key}="{value}"\n' for key,value in provider.settings(origin).items())+
                     f'{prefix}_CLIENT_ID="array"\n{prefix}_CLIENT_SECRET="{provider.client_secret}"\n'
                     f'{other}_CLIENT_ID="wrong-client"\n{other}_CLIENT_SECRET="wrong-secret"\n'
                     'SSO_ALLOW_INSECURE_LOCAL="1"\n')
command = ['uv', 'run', '--directory', str(project), 'pywrangler']
def stop_worker(process):
    if process is None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def start_worker(log):
    process = subprocess.Popen(command+['dev','--port','8790'], stdout=log,
                               stderr=subprocess.STDOUT, start_new_session=True)
    for attempt in range(180):
        if process.poll() is not None:
            break
        try:
            if client.get(origin+'/health', timeout=2).status_code == 200:
                return process
        except requests.RequestException:
            pass
        time.sleep(1)
    stop_worker(process)
    log.seek(0)
    raise RuntimeError('Python Worker did not start: '+log.read()[-18000:])


process = None
try:
    subprocess.run(command+['d1','migrations','apply','SESSION_DB','--local'], check=True)
    with tempfile.TemporaryFile(mode='w+') as log:
        process = start_worker(log)
        try:
            assert 'OAuth 2.0' in client.get(origin+'/').text
            assert client.get(origin+'/favicon.svg').status_code == 200
            response = client.get(origin+'/auth/login', timeout=20)
            assert response.url == origin+'/', (response.url, response.text)
            identity = client.get(origin+'/api/auth/session').json()
            assert identity.get('user') == provider.profile, (identity, provider.refresh_count, [list(body) for body in provider.exchanges])
            assert 'code_verifier' in provider.exchanges[0]
            assert provider.refresh_count == 1, provider.exchanges
            assert provider.exchanges[-1]['grant_type'] == ['refresh_token']
            assert provider.userinfo_count == 1
            assert provider.basic_auth[-1].startswith('Basic ')
            assert 'access_token' not in client.get(origin+'/api/me').text
            # 重啟真正 workerd，登入資料必須由 D1 保留。
            stop_worker(process)
            process = start_worker(log)
            assert client.get(origin+'/api/me').json()['user'] == provider.profile
            assert provider.refresh_count == 1  # 重啟後使用 D1 的新 token，不再次輪替。
            sid = client.cookies.get('array_oauth2_dev_session')
            result = client.post(origin+'/auth/logout', json={}, headers={
                'Origin':origin, 'X-CSRF-Token':identity['csrfToken']})
            assert result.status_code == 200, result.text
            client.cookies.set('array_oauth2_dev_session', sid, domain='127.0.0.1', path='/')
            assert client.get(origin+'/api/me').status_code == 401
            provider.profile = {'sub':'usr_test'}
            client.get(origin+'/auth/login', timeout=20)
            assert client.get(origin+'/api/me').json()['user'] == {'sub':'usr_test','email':'','name':''}
            provider.extra_token = {'id_token':'unexpected-id-token'}
            assert 'error=login_failed' in client.get(origin+'/auth/login', timeout=20).url
            assert client.get(origin+'/api/me').status_code == 401
            provider.extra_token = {}
            provider.profile = {}
            assert 'error=login_failed' in client.get(origin+'/auth/login', timeout=20).url
            assert client.get(origin+'/api/me').status_code == 401
            assert provider.authorizations[-1]['scope'] == ['email profile offline_access']
            assert 'nonce' not in provider.authorizations[-1]
            assert provider.jwks_requests == 0
            assert provider.discovery_requests == 0
            print('Actual Python Workers: OAuth2, D1 session/state, PKCE, Basic, profile, logout without openid/ID token passed')
        except Exception:
            time.sleep(1)  # 等 Wrangler 將該請求的錯誤日誌送到 pipe。
            log.seek(0)
            print(log.read()[-18000:])
            raise
finally:
    stop_worker(process)
    variables.unlink()
    client.close()
    provider.close()
