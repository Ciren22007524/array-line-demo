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


## Refresh token

Python 原生主機與 Python Workers 使用相同更新流程。先在 auth-service 的 client 設定開放
`offline_access`，重新登入取得同意；既有 session 不會憑空取得 refresh token。
OIDC 分支申請 `openid offline_access`，不強制 email／profile；OAuth2 分支請在既有
`OAUTH2_SCOPES` 加上 `offline_access`，登入會帶 `prompt=consent`，不使用 discovery 或 ID token。

每次有登入使用者的請求，後端會檢查 access token；剩餘 30 秒內以
`grant_type=refresh_token`、`client_secret_basic` 換新，保留最新 refresh token。
這是請求時更新，沒有背景計時器；本站 session 仍有一小時的絕對期限。
OAuth2 未申請 offline_access 時，access token 到期就需重新登入。已申請卻未收到 refresh token 則拒絕建立登入，避免假裝支援更新。

Token 只保存在後端：原生環境使用 session 目錄下的私有 SQLite，Workers 使用原有 D1。
多實例須共用該儲存與 session。SQL lease 防止同時輪替；競爭請求回 503、Retry-After: 1，
下一次請求使用新 token。更新失敗或回應不明時刪除本站 grant，API 回 401，重新登入；不重試舊 token。
登出刪除本站 grant，進行中的換新不能恢復登入；不登出 auth-service／Google，
也不呼叫提供端 revocation endpoint。儲存不可公開或提交版本庫。

換新不重新呼叫 userinfo、不同步姓名或 email。OIDC 若回傳新 ID token，仍由 Authlib
驗證簽章、issuer、audience、效期，另外核對原登入 sub，以及有回傳時的 nonce／auth_time；
沒有新 ID token 也可接受。OAuth2 不接收 ID token。

驗證：`poetry run python tests/refresh_token.py`。CI 另驗證真實 Workers 的 D1 持久化與換新。


本機 auth-service 使用 localhost:3000 時，在根目錄 `.env` 設定：

```dotenv
APP_ORIGIN=http://127.0.0.1:8083
SSO_ALLOW_INSECURE_LOCAL=1
OAUTH2_AUTHORIZATION_URL=http://localhost:3000/oidc/auth
OAUTH2_TOKEN_URL=http://localhost:3000/oidc/token
OAUTH2_USERINFO_URL=http://localhost:3000/oidc/userinfo
OAUTH2_REDIRECT_URI=http://127.0.0.1:8083/auth/callback
```

以上端點都從設定讀取，程式不備援到正式 auth 網域。根目錄的 `.env.local.example` 已提供本機值；
`.env.example` 與 Wrangler 的正式網址只是可編輯的部署設定。修改 `.env` 後重啟並重新登入。
Docker 內 localhost 指容器本身；連主機上的 auth-service 須設容器可連線的網址。


## 登入診斷 log

啟動的 terminal 預設顯示 `array.sso` 日誌，欄位與 main 相同，只是事件改用 `oauth2.` 前綴：

- `startup.runtime`：git revision（無 git 時為 unavailable）、PID、Python、程式實際位置、工作目錄、.env 絕對路徑與是否存在。
- `startup.sources`：每個 `OAUTH2_*`／client 設定來自 terminal 環境、env_file 或 default，以及被環境變數蓋過的檔案欄位。
- `startup.config`：實際授權／換碼／資料 API／callback URL（去掉 query）、client ID、scopes，以及 secret 是否已設定（不顯示值）。
- `oauth2.authorize`／`oauth2.token.start`／`oauth2.userinfo.result`：授權使用的公開設定、換碼端點與資料 API 的 HTTP 狀態。
- `oauth2.callback.state`：只記錄 cookie、session state、cache state 是否存在，不輸出其值。
- `auth.request`／`auth.response`／`auth.failure`：同一 request_id 的路由、狀態、錯誤類型與上游 HTTP 狀態；不印完整 URL query 或例外內容。

若改 .env 後仍使用舊值，先比對 code_root／revision，再看 sources 是否被 environment 覆蓋。
`mismatching_state` 是本站交易驗證失敗（多半是 localhost／127.0.0.1 混用或舊授權網址），重新從 `/auth/login` 開始。
提供以上日誌即可排查，不需貼 secret、token、code 或完整授權 URL。
