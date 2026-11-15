"""只記錄允許的診斷欄位；不輸出設定檔內容、憑證或完整 OAuth URL。"""
import json
import logging
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

LOGGER = logging.getLogger('array.sso')
LOGGER.setLevel(logging.INFO)
if not LOGGER.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter('%(asctime)s %(name)s %(message)s'))
    LOGGER.addHandler(handler)
LOGGER.propagate = False


def event(name, **fields):
    LOGGER.info('%s %s', name, json.dumps(fields, ensure_ascii=True, default=str))


def safe_url(value):
    try:
        uri = urlsplit(value or '')
        if not uri.hostname:
            return '[unset or invalid URL]'
        host = '['+uri.hostname+']' if ':' in uri.hostname else uri.hostname
        return urlunsplit((uri.scheme, host+(':'+str(uri.port) if uri.port else ''), uri.path, '', ''))
    except ValueError:
        return '[invalid URL]'


def load_environment(filename):
    from dotenv import dotenv_values, load_dotenv
    import subprocess
    import sys
    path = Path(filename).resolve()
    root = Path(__file__).resolve().parents[2]
    before = set(os.environ)
    file_keys = set(dotenv_values(path, encoding='utf-8-sig', interpolate=False)) if path.is_file() else set()
    load_dotenv(path, encoding='utf-8-sig', override=False)
    revision = 'unavailable'
    try:
        result = subprocess.run(['git', '-C', str(root), 'rev-parse', '--short', 'HEAD'],
                                capture_output=True, text=True, timeout=1)
        if result.returncode == 0:
            revision = result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    event('startup.runtime', revision=revision, pid=os.getpid(), python=sys.executable,
          code_root=str(root), cwd=str(Path.cwd()), env_file=str(path), env_file_exists=path.is_file())
    from client_settings import MODE
    keys = ('APP_ORIGIN', 'SSO_ALLOW_INSECURE_LOCAL', *{
        'oidc': ('SSO_ISSUER', 'OIDC_SCOPES', 'OIDC_CLIENT_ID', 'OIDC_CLIENT_SECRET'),
        'oauth2': ('OAUTH2_AUTHORIZATION_URL', 'OAUTH2_TOKEN_URL', 'OAUTH2_USERINFO_URL', 'OAUTH2_REDIRECT_URI',
                   'OAUTH2_SCOPES', 'OAUTH2_CLIENT_ID', 'OAUTH2_CLIENT_SECRET')}[MODE],
        'SSO_CLIENT_ID', 'SSO_CLIENT_SECRET')
    event('startup.sources', precedence='environment > env_file > default',
          sources={key:('environment' if key in before else 'env_file' if key in file_keys and key in os.environ
                        else 'unset/default') for key in keys},
          overridden_file_keys=[key for key in keys if key in before and key in file_keys],
          dotenv_disabled=os.environ.get('PYTHON_DOTENV_DISABLED', '').lower() in ('1', 'true', 'yes', 'on'))


def failure(error, **fields):
    response = getattr(error, 'response', None)
    code = getattr(error, 'error', None)
    allowed = {'invalid_client', 'invalid_scope', 'invalid_grant', 'invalid_request', 'access_denied',
               'unauthorized_client', 'server_error', 'temporarily_unavailable', 'mismatching_state'}
    event('auth.failure', **fields, error_type=type(error).__name__,
          oauth_error=code if code in allowed else None,
          upstream_status=getattr(response, 'status_code', None),
          http_status=getattr(error, 'code', None) if isinstance(getattr(error, 'code', None), int) else None)
