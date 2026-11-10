# Python SSO 測試

使用 Flask＋Authlib，與完整主程式共用同一份登入整合。畫面沿用目前的 SSO 卡片。

## 串接在哪裡

`services/fdc/auth.py` 的核心是：

```python
sso = OAuth(app).register(
    'sso',
    client_id=client_id,
    client_secret=client_secret,
    server_metadata_url=issuer + '/.well-known/openid-configuration',
    client_kwargs={'scope': 'openid', 'code_challenge_method': 'S256',
                   'token_endpoint_auth_method': 'client_secret_basic'},
)

# 登入：Authlib 建立 state、nonce、PKCE，並導向 SSO。
return sso.authorize_redirect(origin + '/auth/callback')

# 回呼：Authlib 換碼並驗證 ID token、state 與 nonce。
token = sso.authorize_access_token()
user = sso.userinfo(token=token)
```

實際程式另保留本站 session、UserInfo sub 核對及錯誤處理；沒有自行實作 JWT 解碼、JWKS 快取或 SQL 登入交易。
`services/fdc/web.py` 提供頁面與 API；`services/fdc/sso_test.py` 只是啟動入口。

## 執行

需求：Python 3.11+。只測登入不需要 Node.js、Java 或 MES。
由環境注入 `APP_ORIGIN`、`SSO_ISSUER`、`SSO_CLIENT_ID`、`SSO_CLIENT_SECRET`，沿用原本名稱。
不需要額外的 scope 或 session secret 變數。

```sh
python3 -m venv .venv
.venv/bin/pip install -r services/fdc/requirements.txt
.venv/bin/python services/fdc/sso_test.py
```

預設 `127.0.0.1:8083`。可用 `--host`、`--port`、`--session-directory` 調整。
或執行 `docker compose -f compose.sso.yaml up --build -d`，只啟動 Python。

## 保留的行為

- 固定只要求 `openid`；SSO 有回 Email／姓名就顯示，沒有也能登入。
- callback 為 `${APP_ORIGIN}/auth/callback`，與 auth-service 註冊完全一致。
- Cookie 只保存 Flask-Session 產生的隨機 SID，登入資料由 CacheLib 放在伺服器端檔案。
- 不把 access／ID token 放進 Cookie 或保存到 session；登出刪除伺服器 session，舊 Cookie 隨即失效。
- 登入後旋轉 SID；交易由 Authlib 管理，五分鐘到期；本站 session 最多一小時且不超過 ID token 效期。
- HTML 表單／JSON 操作維持 Origin 與 CSRF 檢查。
- `/api/me` 回使用者及效期；登入／失敗／登出畫面不變，不提供 MES 操作。

session 目錄預設 `data/sessions`，Compose 為 `/data/sessions`，需持久保存並限制存取。
這次不沿用舊 `auth.sqlite` session，升級後重新登入即可；不自動刪除舊資料庫或備份。
HTTP loopback 測試仍需明確的 `SSO_ALLOW_INSECURE_LOCAL=1`；正式 origin 使用 HTTPS。

本機驗證：`tests/sso.py`、`tests/python_sso_page.py`，使用隔離 provider／模擬 Google。
尚未選擇 Python 主機或切換正式網域；`npm run deploy` 仍部署原 Worker。
