# Python SSO 測試

直接使用 **Authlib 1.9.3** 的 Flask client，與完整主程式共用登入設定。畫面沿用目前的 SSO 卡片。
oauth2 分支也用同一套 Authlib，兩邊 `auth.py` 結構相同，只差 provider 設定與身分來源。

## 串接在哪裡

`services/fdc/auth.py` 註冊 Authlib client，並寫 `/auth/login`、`/auth/callback` 兩個 view：

```python
from authlib.integrations.flask_client import OAuth

client = OAuth(app, cache=cache).register('oidc',
    client_id=client_id, client_secret=client_secret,
    server_metadata_url=issuer + '/.well-known/openid-configuration',
    client_kwargs={'scope': 'openid offline_access', 'code_challenge_method': 'S256',
                   'token_endpoint_auth_method': 'client_secret_basic'})

@app.get('/auth/login')
def oidc_login():
    return client.authorize_redirect(origin + '/auth/callback')

@app.get('/auth/callback')
def oidc_callback():
    token = client.authorize_access_token()      # 換碼＋驗證 ID token（簽章、iss、aud、nonce、exp）
    claims, user = token['userinfo'], client.userinfo(token=token)
    ...                                          # 核對 sub、建立本站 session
```

Authlib 負責 discovery、state、nonce、PKCE S256、Basic 換碼與 JWKS 簽章驗證，本站不自己寫這些。
Array 另外核對 discovery 端點與 issuer 同源、callback 的 `iss`、UserInfo sub 與 ID token 相同，
登入後旋轉 SID，並只開放具 Origin／CSRF 的 POST 登出。

`services/fdc/web.py` 是共用的 Flask／session／API 設定；`services/fdc/sso_test.py` 是啟動入口。

## 執行

需求：Python 3.11+，推薦在 IntelliJ Terminal 使用 [Poetry 本機啟動](local-development.md)。
只測登入不需要 Node.js、Java 或 MES。

```sh
poetry install
poetry run sso
```

先在 repo 根目錄 `.env` 填入 APP_ORIGIN、SSO_ISSUER、OIDC_CLIENT_ID、OIDC_CLIENT_SECRET。
沒有 `.env` 可從 `.env.local.example` 複製；不要覆寫既有 secrets。CLI 自動讀取 UTF-8 `.env`，環境變數優先。
Windows 若 poetry 不在 PATH，可改用 `py -m poetry`。不需額外 scope、client JSON 或 session secret。
預設 `127.0.0.1:8083`；`--host`、`--port`、`--session-directory` 與 `--env-file` 可調整。
Docker 仍可用 `docker compose -f compose.sso.yaml up --build -d`。

## Session 與驗證

- 由 `.env` 的 `OIDC_SCOPES` 設定（預設 `openid offline_access`），必須含 `openid`，其他選用；SSO 有回 Email／姓名就顯示，沒有也能登入。
- callback 為 `${APP_ORIGIN}/auth/callback`，沿用 auth-service 註冊。
- Cookie 只保存 Flask-Session 的隨機 SID；session 只有顯示用的使用者資料、CSRF 與效期，token 另存在後端 token vault。
- token 不出現在 HTML、API 回應、Cookie、session 資料或瀏覽器儲存空間。
- 登入後旋轉 SID；交易五分鐘到期；本站 session 最多一小時；access token 到期前由後端換新，不能更新時清除登入。
- 登出刪除伺服器 session，舊 Cookie 失效；保留 auth-service／Google 登入。
- HTML 表單／JSON 操作維持 Origin 與 CSRF 檢查。
- `/api/me` 回使用者及效期；測試頁不提供 MES 操作。

token vault（原生 `tokens.sqlite3`、Workers 為 D1）與 session 目錄一樣屬於憑證資料。
session 目錄預設 `data/sessions`，Compose 為 `/data/sessions`，須持久保存、限制存取並保護備份。
不沿用舊 `auth.sqlite`，也不自動刪除舊資料庫或備份。HTTP loopback 測試需明確設定 `SSO_ALLOW_INSECURE_LOCAL=1`。

驗證使用隔離 RSA provider／模擬 Google，包含登入路由、PKCE、Basic、錯誤 token、UserInfo sub、CSRF 與登出。
可直接部署 [Cloudflare Python Workers](python-workers.md) 測 SSO，不需本機常駐。
完整 Java／Python Demo 仍可用 [Tunnel](cloudflare-tunnel.md)。
正式網域尚未切換；`npm run deploy` 仍只部署舊 Worker。


## Refresh token

Python 原生主機與 Python Workers 使用相同更新流程。先在 auth-service 的 client 設定開放
`offline_access`，重新登入取得同意；既有 session 不會憑空取得 refresh token。
OIDC 分支依 `OIDC_SCOPES` 申請（空白或逗號分隔），包含 `offline_access` 時才要求 refresh token 與同意；OAuth2 分支請在既有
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

例如 `.env` 設定 `OIDC_SCOPES="openid email profile offline_access"`；只測基本登入可設 `OIDC_SCOPES=openid`。修改後重啟並重新登入。未設定時維持原預設，空白或缺少 openid 則啟動失敗。Workers 請用同名 vars，Docker Compose 已傳入此變數。


本機 auth-service（localhost:3000）：在根目錄 `.env` 設定 `SSO_ISSUER=http://localhost:3000`、
`SSO_ALLOW_INSECURE_LOCAL=1`、`APP_ORIGIN=http://127.0.0.1:8083`。OIDC 授權、換碼、JWKS、
UserInfo 等端點由設定的 issuer discovery 取得，程式不備援到正式 auth 網域；issuer 缺漏直接拒絕啟動。
callback 仍由 APP_ORIGIN 組合為 `/auth/callback`。`.env.example`／Wrangler 的正式網址只是可編輯的部署設定。
Docker 內 localhost 指容器本身，連主機的 auth-service 須另設容器可連線的網址，不能直接套用原生本機設定。


## 登入診斷 log

啟動的 terminal 預設顯示 `array.sso` 日誌：

- `startup.runtime`：git revision（無 git 時為 unavailable）、PID、Python、程式實際位置、工作目錄、.env 絕對路徑與是否存在。
- `startup.sources`：每個設定來自 terminal 環境、env_file 或 default，以及被環境變數蓋過的檔案欄位。
- `startup.config`：實際 issuer、client ID、scopes、本站 origin／callback，以及 secret 是否已設定（不顯示值）。
- `oidc.discovery.result`／`oidc.authorize`：實際探索結果與授權使用的公開設定。
- `auth.request`／`auth.response`／`auth.failure`：同一 request_id 的路由、狀態、錯誤類型與上游 HTTP 狀態；不印完整 URL query 或例外內容。

若改 .env 後仍使用舊值，先比對 code_root／revision 是否為最新專案，再看 sources 是否被 environment 覆蓋。
若啟動 PID 與預期不同，或服務啟動因 8083 已被占用失敗，確認實際占用該埠的舊程序。
重新從本站 `/auth/login` 開始，不使用舊的授權網址。提供以上日誌即可排查，不需貼 secret、token、code 或完整授權 URL。


登入入口 `/auth/login` 會先轉到 APP_ORIGIN，再建立 state 與 cookie，避免 localhost／127.0.0.1
混用造成 callback 無法帶回 session。`oidc.callback.state` 只記錄 cookie、session state、cache state
是否存在，不輸出其值；MismatchingStateError 是本站交易驗證失敗，與 Google 設定傳播不同。
缺少 state 或重放 callback 仍拒絕登入，不能關閉 CSRF 檢查來排除錯誤。
