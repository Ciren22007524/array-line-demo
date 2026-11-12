"""選擇正確分支 client，保留舊設定且不混用兩組 secret。"""
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'services/fdc'))
from client_settings import MODE, client_config


class ClientConfigTest(unittest.TestCase):
    def test_selects_branch_pair_when_both_present(self):
        values = {'OIDC_CLIENT_ID':'oidc-id', 'OIDC_CLIENT_SECRET':'oidc-secret',
                  'OAUTH2_CLIENT_ID':'oauth2-id', 'OAUTH2_CLIENT_SECRET':'oauth2-secret',
                  'SSO_CLIENT_ID':'legacy-id', 'SSO_CLIENT_SECRET':'legacy-secret'}
        self.assertEqual(client_config(values.get),
                         {'SSO_CLIENT_ID':MODE+'-id', 'SSO_CLIENT_SECRET':MODE+'-secret'})

    def test_legacy_fallback(self):
        self.assertEqual(client_config({'SSO_CLIENT_ID':'old', 'SSO_CLIENT_SECRET':'secret'}.get),
                         {'SSO_CLIENT_ID':'old', 'SSO_CLIENT_SECRET':'secret'})

    def test_partial_new_pair_does_not_mix_legacy_secret(self):
        values = {MODE.upper()+'_CLIENT_ID':'new', 'SSO_CLIENT_SECRET':'old-secret'}
        self.assertEqual(client_config(values.get), {'SSO_CLIENT_ID':'new', 'SSO_CLIENT_SECRET':''})


if __name__ == '__main__':
    unittest.main(verbosity=2)
