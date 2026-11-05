# Cloudflare：只測試 SSO

這是獨立的 Worker 登入測試入口，不部署 Java、Python、MES 或設備畫面。
登入與 token 交換仍為 backend-to-backend，瀏覽器只持不透明 session cookie。

## Workers Builds 設定

在 Cloudflare 的 **Workers & Pages → Create → Import a repository** 選擇
`Ciren22007524/array-line-demo`，建立 **Worker**。

| 欄位 | 填入 |
| --- | --- |
| Worker 名稱 | `array-sso-test`（與 wrangler 設定一致） |
| Production branch | `main` |
| Root directory | repo 根目錄，保留預設 |
| Node version／建置變數 `NODE_VERSION` | `22.22.0` |
| Build command | `npm run build` |
| Deploy command | `npm run deploy` |

repo 根目錄的 `package.json` 與 `package-lock.json` 會讓建置系統安裝固定依賴；
兩個指令都明確使用 `cloudflare/sso-test/wrangler.jsonc`。
Node 是建置工具版本；線上程式執行於 Workers runtime。
此版不使用 Pages 靜態輸出目錄，也不執行 Java 或 Docker。

## 網址與儲存

- 正式網址：`https://array.cirenjhong.com`。
- client id：auth-service 自助註冊回傳的 `client_id`。
- callback：`https://array.cirenjhong.com/auth/callback`，不加尾斜線。
- auth-service：`https://auth.cirenjhong.com`；在 `/register` 選擇「有後端」，登記上述 callback。
- 設定以 Worker custom domain 綁定正式網址；需同一 Cloudflare 帳號具備該網域權限。
  若該 hostname 已綁其他服務，先確認現有用途；不要直接刪除既有 DNS／服務。
- `workers.dev` 與 preview URL 不啟用，避免它們與已登記的正式 callback 不一致。

登入交易與 session 使用 SQLite-backed Durable Object `AuthState`，
namespace 由 `new_sqlite_classes` migration 自動建立，不必另填 D1 Database ID。
SQLite-backed Durable Objects 可用於 Workers Free，仍受帳號配額限制。
[Cloudflare 官方說明](https://developers.cloudflare.com/durable-objects/)

在 **array-sso-test → Settings → Variables and Secrets** 設定：

| 名稱 | 類型 | 值 |
| --- | --- | --- |
| `SSO_CLIENT_ID` | Variable | 註冊回傳的 client ID |
| `SSO_CLIENT_SECRET` | Secret | 同次註冊回傳的 client secret |

兩者必須屬於同一個後端 client，完成設定後重新部署。
在 auth-service「我的子系統」確認此 client 已開放 `email`、`profile`；Array 登入請求為 `openid email profile`。缺少 secret 回 503，不降級為 public client。
`keep_vars: true` 保留後台變數；repo 不再寫死 `SSO_CLIENT_ID=array`，避免部署覆蓋註冊結果。
不要把 secret 寫入 wrangler vars、前端、建置命令或 Git。
Google 登入仍由 auth-service 管理；Worker 用 `client_secret_basic` 在後端交換 token，並保留 S256 PKCE。
不需要新增 Google Secret、MES_SERVICE_TOKEN 或 session 簽章 Secret。
沒有放寬 auth-service 的帳號白名單。

## 驗收

1. 確認本 Worker 部署成功，開啟 `https://array.cirenjhong.com/health`：應回 200。
2. 未登入開啟 `/api/me`：應回 401。
3. 首頁按「Auth-Service 登入」，在 auth-service／Google 完成登入。
4. 回到 Array 首頁後應顯示「後端 SSO 登入成功」、固定使用者 ID、Email 與姓名；未取得的欄位顯示「未提供」。
5. 開啟 `/api/me`：只回使用者與 session 效期，不回傳 access token 或 ID token。
6. 按「登出本站」；再開啟 `/api/me`，應回 401。重新登入可能沿用 SSO／Google 登入狀態。

若登入失敗，首頁只顯示固定訊息。先確認 auth-service discovery／JWKS、client 登記、
正式網域與 callback 一致，以及允許的 Google 帳號。不要將 token、Cookie 或私鑰貼到對話。
本次不讀寫正式 Secrets 或 auth-service D1；真正 Google 登入須於部署後由使用者驗收。

## 行為與邊界

- 一次性 state／nonce／PKCE 交易綁定瀏覽器 cookie，5 分鐘到期；回呼原子消耗，拒絕重放。
- `oauth4webapi` 處理標準協定，明確驗證 RS256 簽章及 issuer／audience／exp／nonce，另拒絕未來 iat。
- 後端驗證 ID token 後，用 access token 呼叫 discovery 的 UserInfo endpoint；核對 `sub` 必須相同，從 UserInfo 取得 Email／姓名。
- UserInfo endpoint 必須與 issuer 同源；取資料失敗或 sub 不一致拒絕登入。缺少的欄位維持「未提供」。
- token 僅在後端換碼／驗證及 UserInfo 請求中使用，完成後不另保存或下發。
- 舊 session 不自動更新個人資料；部署或修改 scope 後請登出再登入。
- session 隨機 ID 僅以 SHA-256 作為 Durable Object 名稱；只保存使用者、CSRF 與效期。
- Cookie 為 `__Host-`、Secure、HttpOnly、SameSite=Lax，無 Domain。
- 登入後旋轉 session，效期最多一小時且不超過 ID token exp；DO alarm 清除到期資料。
- 登出需正確 Origin、session 與 CSRF；立即移除本站 session，不做跨系統單點登出。
- 未申請 refresh／offline_access；停用帳號後既有本站 session 可持續至 exp。
- 沒有業務權限、MES、流片或其他帳號資料的讀寫功能。
- Observability 預設關閉，避免回呼 query 被一般請求紀錄收集；不要開啟含 query／Cookie 的額外 access log。

## 入口限流

Worker 部署時自動建立以下 Rate Limiting bindings，不需另外購買 WAF 規則或填入 secret。

| 範圍（每個 IP） | 每 60 秒門檻 | 綁定／namespace |
| --- | --- | --- |
| 全部請求（含首頁、health、API、登出） | 120 次 | REQUEST_LIMITER／441001 |
| GET /auth/login | 10 次 | LOGIN_LIMITER／441002 |
| GET /auth/callback | 30 次 | CALLBACK_LIMITER／441003 |

先檢查全入口，再檢查登入／回呼的獨立門檻；超額回 `429 rate_limited`、
`Retry-After: 60` 與 `Cache-Control: no-store`。請等待約一分鐘再重試。
缺少綁定或限流服務故障回 `503 rate_limit_unavailable`，不略過保護。

- 在任何 session／登入交易 DO 存取與上游請求之前執行，避免超額請求消耗這些資源。
- 以 Cloudflare 邊緣提供的 CF-Connecting-IP 計數；不使用 X-Forwarded-For、cookie、state 或 query 當計數鍵。
- 同一 IP（例如共用公司出口或電信 NAT）會共用額度；不同 IP 分開計數。
- namespace id 在同一 Cloudflare 帳號會共享計數，這三個 namespace 應專供此 Worker。
  若已被其他服務使用，須在 wrangler 中換成未使用的正整數 id；避免與 auth-service 的 1001 共用。
- Cloudflare binding 是各機房的近似限流，可能短暫超過門檻；不是全域嚴格計數，無法擋住所有分散式攻擊。
- 429 請求仍會執行 Worker 並計入請求量。這項修改保護 DO／上游，不能保證 Workers 配額或費用上限；
  Cloudflare 邊緣 WAF／DDoS 防護仍須保留。
- 未修改網域 WAF、DNS、auth-service 或 Butler；Butler webhook 的來源簽章仍由該服務驗證。

規格依據：[Cloudflare Rate Limiting binding](https://developers.cloudflare.com/workers/runtime-apis/bindings/rate-limit/)。
正式部署後可適量驗收：同一 IP 一分鐘內多次發起登入，預期超額回 429；不要對其他子服務做壓力測試。

## 本機檢查

```sh
npm ci
npm run test:sso-worker
npm run test:sso-runtime
npm run build
```

測試使用隔離 fetch 與真實 RSA 簽章，不呼叫正式 Google。
本設定鎖定正式 HTTPS origin，本機 wrangler HTTP URL 不用作登入回呼；
不透過允許任意 callback 或關閉驗證來讓 localhost 冒用正式站。

未來上線完整 MES 時，需另行決定 Java／Python 後端的部署位置與網址路由；
此 Worker 是目前的 SSO 測試入口，不能同時當作完整設備應用程式。
