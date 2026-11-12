# Array Python SSO

主程式與測試頁統一使用 Flask-OIDC，設定在 `services/fdc/auth.py`。
套件自動註冊登入／回呼，底層 Authlib 負責 discovery、Basic＋PKCE、state／nonce 與 ID token 驗證。
本站使用套件 signals 核對 UserInfo sub，維持既有 API、SID 旋轉和錯誤畫面。
最小套件用法與啟動步驟見 [Python SSO 測試](python-sso-test.md)。

## 設定

| 環境變數 | 用途 |
| --- | --- |
| `APP_ORIGIN` | 完整主程式的外部 HTTPS origin，不加路徑 |
| `SSO_ISSUER` | 預設 `https://auth.cirenjhong.com` |
| `SSO_CLIENT_ID` | 已註冊後端 client ID |
| `SSO_CLIENT_SECRET` | 同一 client 的 secret，僅由後端使用 |
| `MES_SERVICE_TOKEN` | 完整主程式才需要，至少 32 字元，Python／Java 共用 |

固定只請求 `openid`，不使用 `SSO_SCOPES`。Email／姓名直接採用 UserInfo 回應，缺少不影響登入。
UserInfo sub 必須與 Authlib 已驗證的 ID token 相同；端點限 issuer 同源。

## 啟動完整主程式

需求：Java 25、Python 3.11+，本機推薦 [Poetry＋.env](local-development.md)。Python CLI 自動讀取 repo 根目錄 `.env`，Java MES 仍須注入 MES_SERVICE_TOKEN。

```sh
poetry install
poetry run python scripts/fetch_deps.py
# 兩個終端依序啟動：
java --enable-native-access=ALL-UNNAMED -cp 'build/deps/*' services/mes/MesServer.java
poetry run python services/fdc/monitor.py
```

或 `docker compose --profile monitor up --build -d`。
主程式監聽 `127.0.0.1:8082`，TLS 代理將完整 origin（含 `/auth/*`、`/api/*`）導向 Python。
不公開 MES 8081；Cloudflare Worker 的變數不會自動傳給 Python。

## Session 與 API

Flask-Session＋CacheLib 管理伺服器端 session；Cookie 只有隨機 SID。
正式 Cookie 為 `__Host-array_session`、Secure、HttpOnly、SameSite=Lax、Path=/，無 Domain。
登入後旋轉 SID，session 最多一小時且不超過 ID／access token exp；到期讀取與操作回 401。
登出刪除伺服器 session，保留 auth-service／Google 登入，不是跨系統單點登出。
沒有新增 session secret 變數。Flask-OIDC 將 token 與個人資料保存在私有的伺服器 session，Cookie 只有 SID；
這與先前不持久保存 token 的直接 Authlib 整合不同。登出／到期會撤銷 session，不將 token 回傳給前端。
套件可能含 token 的 INFO 日誌不啟用；session 目錄與備份須按憑證資料保護。

session 檔案預設 `data/sessions`，可用 `--session-directory` 調整，Compose 為 `/data/sessions`。
目錄私有，須持久保存並按登入資料管理備份。舊 `auth.sqlite` 不再使用，升級後重新登入；不自動刪除舊檔案。

| 端點 | 行為 |
| --- | --- |
| `GET /login` | 主程式登入頁 |
| `GET /auth/login` | Flask-OIDC 自動提供登入 view |
| `GET /auth/callback` | Flask-OIDC 的回呼 view，沿用已登記 URL |
| `GET /api/auth/session` | user、效期及 CSRF token |
| `GET /api/me` | user 與效期 |
| `GET /api/state` | 已登入可讀產線與最近 80 筆事件 |
| `POST /api/commands/*` | session、Origin、CSRF 驗證後操作 |
| `POST /auth/logout` | JSON／表單均可，需 Origin 與 CSRF |

所有登入者目前共用展示產線，尚未定義細分角色；沒有申請 `api`／`offline_access` 或實作 refresh。
人工命令記錄 session sub 與 lot ID；MES 建批與 RELEASE 使用該 sub，瀏覽器不能覆蓋 actor。
自動 HOLD／過站保留 `demo-fdc`／`demo-simulator`。被拒絕的請求不記成功履歷。

## 驗證與部署界線

```sh
.venv/bin/python tests/sso.py
.venv/bin/python tests/python_sso_page.py
.venv/bin/python tests/equipment_monitor.py
.venv/bin/python tests/main_app_sso.py
```

測試使用隔離 RSA provider、模擬 Google 及暫存 session；完整整合另啟動真實 Java MES。
GitHub Actions 會執行上述測試及 MES／SQLite 回歸。
明確的 HTTP loopback 開發仍可用 `SSO_ALLOW_INSECURE_LOCAL=1`，不讓公開來源降級 HTTP。
回呼與代理 access log 不應記錄 query／Cookie／Authorization；本機入口停用 Werkzeug URL access log。

SSO 可用 [Python Workers](python-workers.md) 純 Cloudflare 部署；完整 Demo 可用 [Tunnel](cloudflare-tunnel.md)。
正式 Cloudflare／DNS 尚未切換。
測試頁與主程式共用 Python 整合；原 Worker 暫保留，切換時須讓登入與 callback 落在同一後端。
