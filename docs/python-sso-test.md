# Python OAuth 2.0 測試

本分支為 [OAuth2 對照版本](oauth2.md)，main 保留 OIDC。

```sh
poetry install
poetry run sso
```

或 IntelliJ 直接 Run 根目錄 main.py。設定仍自動讀 repo `.env`，本機啟動細節見 [本機開發](local-development.md)。
畫面標示「OAuth 2.0 登入成功」，顯示固定使用者 ID、Email／姓名；未提供選用資料不阻擋登入。

## 實際串接

services/fdc/auth.py 使用 Authlib 的四個標準 client 操作：

```python
client = OAuth(app, cache=cache).register(
    'oauth2', client_id=client_id, client_secret=client_secret,
    server_metadata_url=issuer+'/.well-known/openid-configuration',
    client_kwargs={'scope':'email profile', 'code_challenge_method':'S256',
                   'token_endpoint_auth_method':'client_secret_basic'},
)
# 登入
client.authorize_redirect(origin+'/auth/callback')
# 回呼
access_token = client.authorize_access_token()
user = client.userinfo(token=access_token)
```

登入資料來自 auth-service 的 OAuth 使用者資料 API，不驗證 ID token 或 nonce，不下載 JWKS。
state／PKCE／Basic 由套件處理；本站仍核對 issuer／端點、一次性交易、效期、固定 sub 與 session 安全。
這不是 OAuth2 對所有服務通用的 UserInfo 規格，端點與欄位依 auth-service 契約。
完整 scopes、cookie 隔離及部署差異見 [OAuth2 文件](oauth2.md)。
