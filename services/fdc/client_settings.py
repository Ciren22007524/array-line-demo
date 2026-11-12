"""兩個分支共用 .env，依本分支模式選擇整組 client，避免混用 secret。"""
MODE = "oauth2"


def client_config(get):
    selected = tuple(get(MODE.upper()+suffix) or '' for suffix in ('_CLIENT_ID', '_CLIENT_SECRET'))
    if not any(selected):
        selected = tuple(get('SSO'+suffix) or '' for suffix in ('_CLIENT_ID', '_CLIENT_SECRET'))
    return dict(zip(('SSO_CLIENT_ID', 'SSO_CLIENT_SECRET'), selected))
