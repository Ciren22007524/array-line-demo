"""診斷真實設定來源與 OAuth2 登入流程，確認日誌不洩露憑證或 OAuth 查詢參數。"""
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
                'OAUTH2_AUTHORIZATION_URL=http://127.0.0.1:3000/oidc/auth\n'
                'OAUTH2_TOKEN_URL=http://127.0.0.1:3000/oidc/token\n'
                'OAUTH2_USERINFO_URL=http://127.0.0.1:3000/oidc/userinfo?debug=private-query\n'
                'OAUTH2_REDIRECT_URI=http://127.0.0.1:8083/auth/callback\nOAUTH2_SCOPES="email profile"\n'
                f'OAUTH2_CLIENT_ID=new-client\nOAUTH2_CLIENT_SECRET={secret}\n', encoding='utf-8-sig')
            with patch.dict(os.environ, {'OAUTH2_AUTHORIZATION_URL':'http://localhost:3000/stale/auth',
                    'SSO_CLIENT_ID':'old-client', 'SSO_CLIENT_SECRET':'old-secret-sentinel'}, clear=True), \
                    self.assertLogs('array.sso', level='INFO') as captured:
                load_environment(path)
                create_app(config={'SESSION_DIRECTORY':str(Path(directory)/'sessions')})
            events = {record.getMessage().split(' ',1)[0]:json.loads(record.getMessage().split(' ',1)[1])
                      for record in captured.records}
            runtime, sources, config = (events[key] for key in ('startup.runtime','startup.sources','startup.config'))
            self.assertEqual(runtime['env_file'], str(path))
            self.assertTrue(runtime['env_file_exists'])
            self.assertTrue(runtime['pid'])
            self.assertTrue(runtime['code_root'])
            self.assertEqual(sources['sources']['OAUTH2_AUTHORIZATION_URL'], 'environment')
            self.assertIn('OAUTH2_AUTHORIZATION_URL', sources['overridden_file_keys'])
            self.assertEqual(sources['sources']['OAUTH2_CLIENT_SECRET'], 'env_file')
            self.assertNotIn('SSO_ISSUER', sources['sources'])
            self.assertEqual(config['mode'], 'oauth2')
            self.assertEqual(config['oauth2_authorization_url'], 'http://localhost:3000/stale/auth')
            self.assertEqual(config['oauth2_userinfo_url'], 'http://127.0.0.1:3000/oidc/userinfo')
            self.assertEqual(config['client_id'], 'new-client')
            self.assertEqual(config['client_pair'], 'OAUTH2')
            self.assertTrue(config['client_secret_configured'])
            for private in (secret, 'old-secret-sentinel', 'private-query'):
                self.assertNotIn(private, '\n'.join(captured.output))

    def test_missing_env_file_is_visible(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                self.assertLogs('array.sso', level='INFO') as captured:
            load_environment(Path(directory)/'missing.env')
        self.assertIn('"env_file_exists": false', '\n'.join(captured.output))

    def test_http_login_and_safe_failure_logs(self):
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
                # callback 沒有原本的 session cookie：state 只存在 cache。
                start = client.get(web.origin+'/auth/login', allow_redirects=False)
                params = provider.authorize(start.headers['Location'])
                with requests.Session() as anonymous:
                    anonymous.trust_env = False
                    failed = anonymous.get(web.origin+'/auth/callback', params=params)
                    self.assertIn('error=login_failed', failed.url)
                # 使用者資料 API 故障：記錄 HTTP 狀態，不記錄回應內容。
                start = client.get(web.origin+'/auth/login', allow_redirects=False)
                provider.profile_status = 503
                failed = client.get(start.headers['Location'], timeout=10)
                self.assertIn('error=login_failed', failed.url)
            log = '\n'.join(captured.output)
            for event in ('auth.request', 'oauth2.authorize', 'oauth2.callback.state', 'oauth2.token.start',
                          'oauth2.userinfo.result', 'oauth2.login.success', 'auth.failure', 'auth.response'):
                self.assertIn(event, log)
            self.assertNotIn('oidc.', log)
            self.assertIn(provider.issuer+'/authorize', log)
            self.assertIn('"oauth_error": "mismatching_state"', log)
            self.assertIn('"status": 503', log)
            self.assertIn('"session_state_present": false', log)
            self.assertIn('"cached_state_present": true', log)
            self.assertEqual(provider.discovery_requests, 0)
            self.assertNotIn(params['state'], log)
            self.assertNotIn(params['code'], log)
            for private in (provider.client_secret, 'server-only-access-token', provider.profile['email'],
                            provider.authorizations[0]['state'][0],
                            provider.authorizations[0]['code_challenge'][0], *provider.refresh_tokens):
                self.assertNotIn(private, log)

    def test_url_redacts_credentials_query_and_fragment(self):
        self.assertEqual(safe_url('https://name:secret@auth.example.test/path?code=private#token'),
                         'https://auth.example.test/path')
        self.assertEqual(safe_url('http://[::1]:3000/path?a=1'), 'http://[::1]:3000/path')


if __name__ == '__main__':
    unittest.main(verbosity=2)
