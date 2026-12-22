# Array Python SSO

> 共用 `.env`：main 讀 OIDC_CLIENT_ID／OIDC_CLIENT_SECRET；oauth2 讀 OAUTH2_CLIENT_ID／OAUTH2_CLIENT_SECRET。
> APP_ORIGIN 與本機開關共用；SSO_ISSUER 僅供 OIDC 使用，oauth2 另外明確設定授權／換碼／資料 API／callback／scopes；舊 SSO_CLIENT_ID／SECRET 仍相容。填入新組任一欄位後，必須成對填齊，不會混用舊 secret。

本機展示不需要 SSO，見 README 的快速開始（`compose.demo.yaml`／`DEMO_MODE=1`）。正式部署入口：

- [純 Cloudflare 的 Python SSO 測試](python-workers.md)：不需本機常駐或 Tunnel，D1 保存 session。
- [IntelliJ／Poetry 本機啟動](local-development.md)：設定一次 `.env`，以 `poetry run sso` 啟動。
- [完整流片 Demo＋Tunnel](cloudflare-tunnel.md)：Java MES 與 Python 主程式；完整 Demo 的全 Cloudflare 部署尚未定案。
- [舊 JavaScript Worker](cloudflare-sso-test.md)：保留為回退，不再作新登入整合入口。`npm run deploy` 只部署這個舊 Worker；
  Python Workers 使用 pywrangler 指令。
- [OIDC 與 OAuth 2.0 分支比較](branch-comparison.md)

主程式與測試頁統一直接使用 Authlib Flask client，設定在 `services/fdc/auth.py`。
Authlib 負責 discovery、Basic＋PKCE、state／nonce 與 ID token 驗證；本站寫登入／回呼兩個 view，
核對 UserInfo sub，維持既有 API、SID 旋轉和錯誤畫面。
最小套件用法與啟動步驟見 [Python SSO 測試](python-sso-test.md)。

## 設定

| 環境變數 | 用途 |
| --- | --- |
| `APP_ORIGIN` | 完整主程式的外部 HTTPS origin，不加路徑 |
| `SSO_ISSUER` | 預設 `https://auth.cirenjhong.com` |
| `OIDC_CLIENT_ID` | 已註冊後端 client ID |
| `OIDC_CLIENT_SECRET` | 同一 client 的 secret，僅由後端使用 |
| `MES_SERVICE_TOKEN` | 完整主程式才需要，至少 32 字元，Python／Java 共用 |
| `ENGINEER_SUBS` | 具工程師角色的 SSO sub，逗號分隔；未列入者只有操作員角色 |

固定只請求 `openid`，不使用 `SSO_SCOPES`。Email／姓名直接採用 UserInfo 回應，缺少不影響登入。
UserInfo sub 必須與 Authlib 已驗證的 ID token 相同；端點限 issuer 同源。

## 啟動完整主程式

需求：Java 25、Python 3.11+，本機推薦 [Poetry＋.env](local-development.md)。Python CLI 自動讀取 repo 根目錄 `.env`，Java MES 仍須注入 MES_SERVICE_TOKEN。

```sh
poetry install
poetry run python scripts/fetch_deps.py
# 兩個終端依序啟動：
java --enable-native-access=ALL-UNNAMED -cp 'build/deps/*' services/mes/MesServer.java
poetry run monitor
```

或 `docker compose --profile monitor up --build -d`。
主程式監聽 `127.0.0.1:8082`，TLS 代理將完整 origin（含 `/auth/*`、`/api/*`）導向 Python。
不公開 MES 8081；Cloudflare Worker 的變數不會自動傳給 Python。

## Session 與 API

Flask-Session＋CacheLib 管理伺服器端 session；Cookie 只有隨機 SID。
正式 Cookie 為 `__Host-array_session`、Secure、HttpOnly、SameSite=Lax、Path=/，無 Domain。
登入後旋轉 SID，session 最多一小時且不超過 ID／access token exp；到期讀取與操作回 401。
登出刪除伺服器 session，保留 auth-service／Google 登入，不是跨系統單點登出。
沒有新增 session secret 變數。session 只有使用者顯示資料、CSRF 與效期，Cookie 只有 SID；
token 另存在後端 token vault，登出／到期一併刪除，不回傳給前端。session 目錄與備份須按憑證資料保護。

session 檔案預設 `data/sessions`，可用 `--session-directory` 調整，Compose 為 `/data/sessions`。
目錄私有，須持久保存並按登入資料管理備份。舊 `auth.sqlite` 不再使用，升級後重新登入；不自動刪除舊檔案。

| 端點 | 行為 |
| --- | --- |
| `GET /login` | 主程式登入頁 |
| `GET /auth/login` | 先導回 APP_ORIGIN，再以 Authlib 產生 state／nonce／PKCE 並轉址 |
| `GET /auth/callback` | Authlib 換碼與驗證 ID token，沿用已登記 URL |
| `GET /api/auth/session` | user、效期及 CSRF token |
| `GET /api/me` | user 與效期 |
| `GET /api/state` | 已登入可讀產線與最近 80 筆事件 |
| `POST /api/commands/*` | session、Origin、CSRF 驗證後操作 |
| `POST /auth/logout` | JSON／表單均可，需 Origin 與 CSRF |

所有登入者共用展示產線，角色分兩級（見 [監控 API](../contracts/equipment-monitor.md#角色)）；沒有申請 `api`／`offline_access` 或實作 refresh。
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
