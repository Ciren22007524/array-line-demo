"""驗證同一個 Python 映像的 SSO／完整應用入口及必要網頁資產。"""
import subprocess
import time
import requests


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True).strip()


def check(mode):
    port = 8083 if mode == 'sso' else 8082
    command = ['run', '-d', '--rm', '--read-only', '--tmpfs', '/tmp',
        '--mount', 'type=volume,destination=/data', '-p', f'127.0.0.1::{port}',
        '-e', 'APP_ORIGIN=https://array.example.test',
        '-e', 'OAUTH2_AUTHORIZATION_URL=https://auth.example.test/auth',
        '-e', 'OAUTH2_TOKEN_URL=https://auth.example.test/token',
        '-e', 'OAUTH2_USERINFO_URL=https://api.example.test/user',
        '-e', 'OAUTH2_REDIRECT_URI=https://array.example.test/auth/callback',
        '-e', 'OAUTH2_SCOPES=email profile', '-e', 'SSO_CLIENT_ID=test-client',
        '-e', 'SSO_CLIENT_SECRET=isolated-test-secret',
        '-e', 'MES_SERVICE_TOKEN=isolated-mes-service-token-more-than-32-characters']
    if mode == 'sso':
        command += ['--entrypoint', 'python3']
    command += ['array-demo-ci']
    if mode == 'sso':
        command += ['services/fdc/sso_test.py', '--host', '0.0.0.0', '--session-directory', '/data/sessions']
    container = docker(*command)
    client = requests.Session()
    client.trust_env = False
    try:
        address = docker('port', container, f'{port}/tcp').splitlines()[0]
        origin = 'http://'+address
        for attempt in range(60):
            try:
                if client.get(origin+'/health', timeout=1).status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(0.25)
        else:
            raise AssertionError('Container did not become healthy: '+docker('logs', container))
        home = client.get(origin+'/', timeout=3)
        assert home.status_code == 200, home.text
        assert 'SSO' in home.text or 'Auth-Service' in home.text
        assert client.get(origin+'/favicon.svg', timeout=3).status_code == 200
        assert client.get(origin+'/api/me', timeout=3).status_code == 401
        if mode == 'monitor':
            for asset in ('app.js', 'login.js', 'style.css'):
                assert client.get(origin+'/'+asset, timeout=3).status_code == 200, asset
        print(f'Docker {mode}: Waitress startup, page, assets and protected API passed')
    finally:
        client.close()
        subprocess.run(['docker', 'stop', container], check=False, stdout=subprocess.DEVNULL)


if __name__ == '__main__':
    check('sso')
    check('monitor')
