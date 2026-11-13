"""診斷真實設定來源與登入流程，確認日誌不洩露憑證或 OAuth 查詢參數。"""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sso import Provider, WebFixture
from diagnostics import load_environment, safe_url
from web import create_app
import requests


class DiagnosticsTest(unittest.TestCase):
    def test_env_file_source_and_environment_override_without_secrets(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)/'.env'
            secret = 'private-secret-sentinel-never-log'
            path.write_text('APP_ORIGIN=http://127.0.0.1:8083\nSSO_ALLOW_INSECURE_LOCAL=1\n'
                'SSO_ISSUER=http://127.0.0.1:3000\nOIDC_CLIENT_ID=new-client\n'
                f'OIDC_CLIENT_SECRET={secret}\nOIDC_SCOPES=openid,email,profile\n', encoding='utf-8-sig')
            with patch.dict(os.environ, {'SSO_ISSUER':'https://stale.example.test',
                    'SSO_CLIENT_ID':'old-client', 'SSO_CLIENT_SECRET':'old-secret-sentinel'}, clear=True), \
                    self.assertLogs('array.sso', level='INFO') as captured:
                load_environment(path)
                app = create_app(config={'SESSION_DIRECTORY':str(Path(directory)/'sessions')})
            events = {record.getMessage().split(' ',1)[0]:json.loads(record.getMessage().split(' ',1)[1])
                      for record in captured.records}
            runtime, sources, config = (events[key] for key in ('startup.runtime','startup.sources','startup.config'))
            self.assertEqual(runtime['env_file'], str(path))
            self.assertTrue(runtime['env_file_exists'])
            self.assertTrue(runtime['pid'])
            self.assertTrue(runtime['code_root'])
            self.assertEqual(sources['sources']['SSO_ISSUER'], 'environment')
            self.assertIn('SSO_ISSUER', sources['overridden_file_keys'])
            self.assertEqual(sources['sources']['OIDC_CLIENT_SECRET'], 'env_file')
            self.assertEqual(config['issuer'], 'https://stale.example.test')
            self.assertEqual(config['client_id'], 'new-client')
            self.assertEqual(app.config['OIDC_SCOPES'], 'openid email profile')
            self.assertTrue(config['client_secret_configured'])
            for private in (secret, 'old-secret-sentinel'):
                self.assertNotIn(private, '\n'.join(captured.output))

    def test_missing_env_file_is_visible(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                self.assertLogs('array.sso', level='INFO') as captured:
            load_environment(Path(directory)/'missing.env')
        self.assertIn('"env_file_exists": false', '\n'.join(captured.output))

    def test_http_login_discovery_and_safe_failure_logs(self):
        with TemporaryDirectory() as directory:
            provider = Provider()
            self.addCleanup(provider.close)
            web = WebFixture(directory, provider)
            self.addCleanup(web.close)
            client = requests.Session()
            client.trust_env = False
            self.addCleanup(client.close)
            with self.assertLogs('array.sso', level='INFO') as captured:
                response = client.get(web.origin+'/auth/login', timeout=10)
                self.assertEqual(response.url, web.origin+'/')
                start = client.get(web.origin+'/auth/login', allow_redirects=False)
                params = provider.authorize(start.headers['Location'])
                with requests.Session() as anonymous:
                    anonymous.trust_env = False
                    failed = anonymous.get(web.origin+'/auth/callback', params=params)
                    self.assertIn('error=login_failed', failed.url)
                provider.down = True
                web.app.extensions['authlib.integrations.flask_client'].oidc.server_metadata.clear()
                self.assertEqual(client.get(web.origin+'/auth/login').status_code, 503)
            log = '\n'.join(captured.output)
            for event in ('auth.request', 'oidc.discovery.start', 'oidc.discovery.result',
                          'oidc.authorize', 'oidc.callback.state', 'oidc.login.success', 'auth.failure', 'auth.response'):
                self.assertIn(event, log)
            self.assertIn(provider.issuer+'/authorize', log)
            self.assertIn('"upstream_status": 503', log)
            self.assertIn('"session_state_present": false', log)
            self.assertIn('"cached_state_present": true', log)
            self.assertNotIn(params['state'], log)
            self.assertNotIn(params['code'], log)
            for private in (provider.client_secret, 'server-only-access-token', provider.profile['email'],
                            provider.authorizations[0]['state'][0], provider.authorizations[0]['nonce'][0],
                            provider.authorizations[0]['code_challenge'][0], *provider.refresh_tokens):
                self.assertNotIn(private, log)

    def test_url_redacts_credentials_query_and_fragment(self):
        self.assertEqual(safe_url('https://name:secret@auth.example.test/path?code=private#token'),
                         'https://auth.example.test/path')
        self.assertEqual(safe_url('http://[::1]:3000/path?a=1'), 'http://[::1]:3000/path')


if __name__ == '__main__':
    unittest.main(verbosity=2)
