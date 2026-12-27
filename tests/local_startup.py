"""以實際 CLI／Waitress 驗證 dotenv 與既有環境變數優先序。"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
import time
import unittest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sso import Provider, ROOT
from client_settings import MODE


class LocalStartupTest(unittest.TestCase):
    def scenario(self, override):
        provider = Provider()
        self.addCleanup(provider.close)
        provider.profile['name'] = '測試工程師'
        with socket.socket() as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        origin = f'http://127.0.0.1:{port}'
        env = os.environ.copy()
        for name in ('APP_ORIGIN', 'SSO_ISSUER', 'SSO_CLIENT_ID', 'SSO_CLIENT_SECRET', 'SSO_ALLOW_INSECURE_LOCAL', 'OIDC_SCOPES'):
            env.pop(name, None)
        prefix = MODE.upper()
        other = 'OAUTH2' if prefix == 'OIDC' else 'OIDC'
        for name in ('OIDC_CLIENT_ID', 'OIDC_CLIENT_SECRET', 'OAUTH2_CLIENT_ID', 'OAUTH2_CLIENT_SECRET'):
            env.pop(name, None)
        if override:
            env[prefix+'_CLIENT_SECRET'] = provider.client_secret
            env['OIDC_SCOPES'] = 'openid profile'
        with TemporaryDirectory() as directory, TemporaryFile(mode='w+') as log:
            path = Path(directory)/'.env'
            path.write_text('# 本機設定\n'+f'APP_ORIGIN={origin}\nSSO_ISSUER={provider.issuer}\n'
                f'{other}_CLIENT_ID=wrong-client\n{other}_CLIENT_SECRET=wrong-secret\n'+
                f'{prefix}_CLIENT_ID=array\n'+f'{prefix}_CLIENT_SECRET="{"wrong" if override else provider.client_secret}"\n'
                'SSO_ALLOW_INSECURE_LOCAL=1\nOIDC_SCOPES=openid,email,profile,offline_access\n', encoding='utf-8-sig')
            command = [str(Path(sys.executable).parent / ('sso.exe' if os.name == 'nt' else 'sso')), '--port', str(port),
                       '--env-file', str(path), '--session-directory', str(Path(directory)/'sessions')]
            process = subprocess.Popen(command, cwd=directory, env=env, stdout=log, stderr=subprocess.STDOUT)
            client = requests.Session()
            client.trust_env = False
            try:
                for attempt in range(60):
                    if process.poll() is not None:
                        log.seek(0)
                        self.fail(log.read())
                    try:
                        if client.get(origin+'/health', timeout=1).status_code == 200:
                            break
                    except requests.RequestException:
                        pass
                    time.sleep(0.1)
                else:
                    self.fail('CLI failed to become healthy')
                response = client.get(origin+'/auth/login', timeout=10)
                self.assertEqual(response.url, origin+'/')
                self.assertEqual(provider.authorizations[-1]['scope'],
                    ['openid profile' if override else 'openid email profile offline_access'])
                self.assertEqual(client.get(origin+'/api/me').json()['user'], provider.profile)
                self.assertNotIn(provider.client_secret, response.text)
                log.seek(0)
                diagnostics = log.read()
                self.assertIn('startup.runtime', diagnostics)
                self.assertIn(json.dumps(str(path)), diagnostics)
                self.assertIn('startup.sources', diagnostics)
                self.assertIn('oidc.authorize', diagnostics)
                self.assertNotIn(provider.client_secret, diagnostics)
            finally:
                client.close()
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    def test_cli_loads_utf8_env_file(self):
        self.scenario(False)

    def test_explicit_environment_overrides_env_file(self):
        self.scenario(True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
