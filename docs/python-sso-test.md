# Python OAuth2 測試

本分支為 [OAuth2 明確設定版](oauth2.md)，main 保留 OIDC。

```sh
poetry install
poetry run sso
```

也可以 IDE Run main.py。先在 `.env` 填兩組 client 及 OAuth2 的完整授權 URL、token URL、資料 API、callback、scopes。
完整範例見 [OAuth2 設定](oauth2.md)；沒有任何 discovery 或 endpoint fallback。

`services/fdc/auth.py` 的 OAuth2 client 使用 Authlib：

```python
client = OAuth(app, cache=cache).register(
    'oauth2', client_id=client_id, client_secret=client_secret,
    authorize_url=authorization_url,
    access_token_url=token_url,
    client_kwargs={'scope':scopes, 'code_challenge_method':'S256',
                   'token_endpoint_auth_method':'client_secret_basic'},
)
# 登入：明確的 callback
client.authorize_redirect(redirect_uri)
# 回呼：換 access token，再讀明確設定的 API
access_token = client.authorize_access_token()
response = client.get(userinfo_url, token=access_token, allow_redirects=False)
user = response.json()
```

套件處理 state／PKCE／Basic，本站核對設定、效期與 API 回傳的固定 sub，再建立 session。
不使用 openid、ID token、nonce、JWKS 或 discovery；OAuth2 資料欄位依 auth-service API 契約。
