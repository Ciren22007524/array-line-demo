# Python SSO 測試

使用 **Flask-OIDC 2.4.0**，與完整主程式共用登入設定。畫面沿用目前的 SSO 卡片。
這是 Fedora 維護的 [Flask-OIDC](https://flask-oidc.readthedocs.io/en/latest/)，底層使用 Authlib。

## 串接在哪裡

`services/fdc/auth.py` 設定 Flask-OIDC；登入與回呼 view 由套件註冊。
不再自行呼叫 `authorize_redirect`、`authorize_access_token`、`userinfo` 實作登入流程。

套件的基本用法如下（Flask app 與伺服器端 session 已建立）：

```python
from flask import g
from flask_oidc import OpenIDConnect

app.config.update(
    OIDC_CLIENT_SECRETS={'web': {
        'issuer': issuer, 'client_id': client_id, 'client_secret': client_secret,
    }},
    OIDC_SCOPES='openid',
    OIDC_INTROSPECTION_AUTH_METHOD='client_secret_basic',
)
oidc = OpenIDConnect(app)
oidc.oauth.oidc.client_kwargs['code_challenge_method'] = 'S256'

@app.get('/private')
@oidc.require_login
def private():
    return {'sub': g.oidc_user.unique_id}
```

套件自動提供 `/login`、`/authorize`、`/logout`，不需要自己寫換碼或 JWT 驗證。
Array 另外設定 `/auth` prefix、沿用已登記的 `/auth/callback`，並只開放具 Origin／CSRF 的 POST 登出。
實際程式透過套件 signals 核對 UserInfo sub、旋轉 SID，保留原有 API 與錯誤畫面。
Flask-OIDC 2.4.0 沒有預設啟用 PKCE，也沒有核對 UserInfo sub，因此這兩點仍須在整合時補上；不是完全零設定。

`services/fdc/web.py` 是共用的 Flask／session／API 設定；`services/fdc/sso_test.py` 是啟動入口。

## 執行

需求：Python 3.11+，推薦在 IntelliJ Terminal 使用 [Poetry 本機啟動](local-development.md)。
只測登入不需要 Node.js、Java 或 MES。

```sh
poetry install
poetry run python services/fdc/sso_test.py
```

先在 repo 根目錄 `.env` 填入 APP_ORIGIN、SSO_ISSUER、SSO_CLIENT_ID、SSO_CLIENT_SECRET。
沒有 `.env` 可從 `.env.local.example` 複製；不要覆寫既有 secrets。CLI 自動讀取 UTF-8 `.env`，環境變數優先。
Windows 若 poetry 不在 PATH，可改用 `py -m poetry`。不需額外 scope、client JSON 或 session secret。
預設 `127.0.0.1:8083`；`--host`、`--port`、`--session-directory` 與 `--env-file` 可調整。
Docker 仍可用 `docker compose -f compose.sso.yaml up --build -d`。

## Session 與驗證

- 固定只要求 `openid`；SSO 有回 Email／姓名就顯示，沒有也能登入。
- callback 為 `${APP_ORIGIN}/auth/callback`，沿用 auth-service 註冊。
- Cookie 只保存 Flask-Session 的隨機 SID；Flask-OIDC 的 token 與使用者資料保存在私有的伺服器端 session。
- token 不出現在 HTML、API 回應、Cookie 或瀏覽器儲存空間。套件可能含 token 的 INFO 日誌不啟用。
- 登入後旋轉 SID；交易五分鐘到期；本站 session 最多一小時且不超過 ID／access token 效期。
- 登出刪除伺服器 session，舊 Cookie 失效；保留 auth-service／Google 登入。
- HTML 表單／JSON 操作維持 Origin 與 CSRF 檢查。
- `/api/me` 回使用者及效期；測試頁不提供 MES 操作。

**相較先前 Authlib 直接整合，Flask-OIDC 會在伺服器 session 保存 token**，這是套件的正常行為。
session 目錄預設 `data/sessions`，Compose 為 `/data/sessions`，須持久保存、限制存取並保護備份。
不沿用舊 `auth.sqlite`，也不自動刪除舊資料庫或備份。HTTP loopback 測試需明確設定 `SSO_ALLOW_INSECURE_LOCAL=1`。

驗證使用隔離 RSA provider／模擬 Google，包含套件自動路由與 `@oidc.require_login`、PKCE、Basic、錯誤 token、UserInfo sub、CSRF 與登出。
可直接部署 [Cloudflare Python Workers](python-workers.md) 測 SSO，不需本機常駐。
完整 Java／Python Demo 仍可用 [Tunnel](cloudflare-tunnel.md)。
正式網域尚未切換；`npm run deploy` 仍只部署舊 Worker。
