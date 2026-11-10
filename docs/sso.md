# Array 主程式後端 SSO

主程式為 Python 監控後端、Java 25 MES 與單機 SQLite；Cloudflare SSO Worker 是獨立測試入口。
兩者使用同一份標準 OIDC 契約，但不共用 session 或資料庫。
主程式的正式部署位置尚待定案，這次未替換線上的 SSO Worker。

## 註冊與設定

在 auth-service 的 `/register` 選擇「有後端」，回呼必須是主程式的完整 HTTPS `/auth/callback`。
若未來使用 `https://array.cirenjhong.com`，回呼為 `https://array.cirenjhong.com/auth/callback`。
同一 hostname 的回呼必須由當次登入所屬的後端處理，不可任意在 Worker 與 Python 間分流。

| 執行環境變數 | 值／用途 |
| --- | --- |
| `APP_ORIGIN` | 主程式外部 HTTPS origin，不加路徑 |
| `SSO_ISSUER` | `https://auth.cirenjhong.com` |
| `SSO_CLIENT_ID` | auth-service 註冊回傳的 ID，無預設 `array` |
| `SSO_CLIENT_SECRET` | 同一後端 client 的 secret，僅注入 Python 後端 |
| `SSO_SCOPES` | 選用；預設只請求 `openid`，需額外資料時填已允許的 scope（如 `email profile`） |
| `MES_SERVICE_TOKEN` | 至少 32 字元隨機值，僅 Python／Java 共用 |

登入僅需要 `openid`，不要求 auth-service 開放 `email`／`profile`。
如需這些資料，先由使用者選擇允許範圍，再用 `SSO_SCOPES` 要求對應 scope；程式自動補 `openid`、去除重複，不擅自加入其他範圍。
此流程是使用者登入後的授權碼交換，沒有使用 `client_credentials`、`api` 或 `offline_access`。
`/api/*` 使用本站 session 與 CSRF 驗證，不宣稱已實作 OAuth API scope／角色授權。

缺少 origin、client ID、client secret 或內部 token 時拒絕啟動。
Cloudflare Worker 後台的變數不會自動傳到 Python 執行環境；完整主程式部署時須另行注入。
不要將 secret 寫入前端、Git 或建置指令。`.env.example` 只提供欄位，實際 `.env` 已忽略。

## 登入與使用者資料

1. 未登入開啟 `/` 導向 `/login`；按「Auth-Service 登入」前往集中式登入服務。
2. Python 保存 5 分鐘一次性 state、nonce、S256 PKCE verifier，並綁定登入交易 cookie。
3. 回呼原子消耗交易；以 `client_secret_basic` 和 PKCE verifier 在後端交換授權碼。
4. 驗證 ID token 的 RS256 簽章、issuer、audience、nonce、效期與 iat。
5. 用 access token 呼叫 discovery 指定的 UserInfo，核對 `sub` 必須與 ID token 相同。
6. 只保存使用者 sub、Email、姓名與本站 session 資料；不保存或下發 token。
7. 登入後進入產線總覽，顯示使用者姓名；未提供時依序顯示 Email、sub。懸停可看 Email／sub。

Discovery、JWKS、token 與 UserInfo 端點必須與 issuer 同源，不跟隨 redirect。
UserInfo 故障或身分不一致拒絕登入；缺少選用欄位留空。修改 scope 後需登出再登入。
JWKS／discovery 快取五分鐘；簽章／kid 失敗只刷新一次，失敗仍拒絕登入。

## API、Session 與操作履歷

| 端點 | 行為 |
| --- | --- |
| `GET /login` | 公開登入頁，無產線資料 |
| `GET /auth/login` | 建立登入交易，導向 auth-service |
| `GET /auth/callback` | 後端換碼、驗證、UserInfo、建立 session，導回主畫面 |
| `GET /api/auth/session` | user、CSRF token、效期；不回傳 access／ID token |
| `GET /api/state` | 登入後可讀產線資料及最近 80 筆事件 |
| `POST /api/commands/*` | 需 session、正確 Origin 與 `X-CSRF-Token` |
| `POST /auth/logout` | 需 session、Origin 與 CSRF；立即撤銷本站 session |

Cookie 為 `__Host-array_session`，Secure、HttpOnly、SameSite=Lax、Path=/，無 Domain。
Session 最多一小時且不超過 ID token exp；到期的讀取與操作回 401，畫面導回登入。
登出保留 auth-service／Google session；不做跨系統單點登出或逐請求中央撤銷查詢。
所有登入者目前共用展示產線，不是已完成 viewer／operator 的角色分級。

- 建批、啟動、暫停、修改門檻、模擬故障與複判放行，記錄驗證後 session 的 sub 與所屬 lot ID。
- 事件履歷顯示操作與 actor；JSON 匯出也包含這些欄位。
- MES 建立批次及人工 RELEASE 使用該 sub；瀏覽器傳入的 actor／user 欄位不能覆蓋身分。
- 自動 HOLD 使用 `demo-fdc`，自動過站使用 `demo-simulator`，區分人工與服務操作。
- 同步重試保留原操作身分；被登入／CSRF／Origin 拒絕的請求不寫入成功操作履歷。

登入資料存於獨立 `data/auth.sqlite`（Compose `/data/auth.sqlite`），模式 0600。
舊版本 token 欄位於啟動時清空，新 session 不保存 token；SQLite 舊頁面及歷史備份仍需按機密資料管理。
重啟保留尚未到期 session。還原舊備份後應清空登入交易與 session，避免已撤銷 session 復活。
回呼、代理及 access log 不應記錄 query、Cookie 或 Authorization。

## 本機整合與驗證

需求：Java 25 JDK、Python 3.11+。在 repo 根目錄：

```sh
python3 -m venv .venv
.venv/bin/pip install -r services/fdc/requirements.txt
python3 scripts/fetch_deps.py
.venv/bin/python tests/sso.py
.venv/bin/python tests/equipment_monitor.py
.venv/bin/python tests/main_app_sso.py
```

`tests/main_app_sso.py` 啟動隔離 RSA OIDC provider、真實 Java MES（8081 必須空閒）與 Python 監控，
走完整 HTTP 登入、UserInfo、CSRF／Origin 拒絕、建批、流片、FDC HOLD、人工 RELEASE、履歷、到期與登出。
所有資料放在暫存目錄，結束清除；不連正式 auth-service／Google，也不讀取正式 secret。
可設定 `JAVA_HOME` 指向 JDK 25；GitHub Actions 的 Main app SSO workflow 自動執行這些測試及 MES 回歸。

要實際使用正式 SSO 在本機開發，需先登記可用的回呼與 TLS 代理；
`SSO_ALLOW_INSECURE_LOCAL=1` 僅允許明確的 HTTP loopback 開發來源，不能讓公開 hostname 降級 HTTP。
測試 fixture 使用此開關，不代表正式 client 已允許 localhost 回呼。

## 完整主程式啟動與部署界線

注入上述變數後，在兩個終端依序啟動：

```sh
java --enable-native-access=ALL-UNNAMED -cp 'build/deps/*' services/mes/MesServer.java
.venv/bin/python services/fdc/monitor.py
```

或執行 `docker compose --profile monitor up --build -d`。
Compose 不公開 MES 8081，監控只綁 `127.0.0.1:8082`；TLS 代理須將主程式完整來源
（含 `/auth/*`、`/api/*`）轉到 Python，保留 Origin。資料卷須持久保存並備份。

主程式需要可執行 Java／Python 容器與持久磁碟的環境，不能直接以 `npm run deploy` 部署到 Workers。
目前未選擇容器平台、公開主程式或變更正式網域；定案後再配置代理、secret、資料卷及正式登入驗收。
