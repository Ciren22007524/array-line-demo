# Array 後端 SSO

正式來源：`https://array.cirenjhong.com`。登入服務：`https://auth.cirenjhong.com`。
參照 auth-service main 的 `docs/oidc-integration.md`（本次查核提交 `b6d99c3`），
使用標準 OIDC Authorization Code + PKCE S256，client id 為 `array`。

```mermaid
sequenceDiagram
    participant B as 瀏覽器
    participant A as Array 後端
    participant S as auth-service
    B->>A: GET /auth/login
    A->>A: 保存 state、nonce、PKCE verifier
    A-->>B: 導向 SSO 授權頁
    B->>S: 使用集中式 SSO 登入
    S-->>B: 授權碼與 state
    B->>A: GET /auth/callback
    A->>S: 後端以 code + verifier 換 token
    S-->>A: ID token 與 access token
    A->>A: 驗證 RS256、iss、aud、exp、nonce
    A-->>B: 本站不透明 HttpOnly session cookie
    B->>A: session cookie + CSRF 呼叫監控 API
```

## 註冊與設定

auth-service 的 CLIENTS 須包含：

```json
{
  "id": "array",
  "origins": ["https://array.cirenjhong.com"],
  "redirectUris": ["https://array.cirenjhong.com/auth/callback"]
}
```

沿用現有 public client 註冊，`token_endpoint_auth_method=none`。
後端仍負責全部 token 交換與保存，沒有把 token 下發前端；不使用尚未提供的
client secret 模式，也不是無使用者的 client_credentials。

執行環境請設定 `.env.example` 的 APP_ORIGIN、SSO_ISSUER、SSO_CLIENT_ID 及
至少 32 字元的隨機 MES_SERVICE_TOKEN。後者只給 MES 與監控後端共用，
由秘密管理工具注入，不放版本庫、瀏覽器或對話。缺少 origin／內部 token 時拒絕啟動。

原生安裝：

```sh
python3 -m venv .venv
.venv/bin/pip install -r services/fdc/requirements.txt
# 由執行環境注入上述設定，再啟動 Java MES 與監控後端。
.venv/bin/python services/fdc/monitor.py
```

Compose：設定環境後執行 `docker compose --profile monitor up --build -d`。
MES 不再發布 8081，僅由容器網路提供內部 API；監控仍綁 `127.0.0.1:8082`。
TLS 反向代理必須將 `https://array.cirenjhong.com/`（含 `/auth/*`、`/api/*`）
轉送至監控後端，保留原始 Origin。後端以設定的 APP_ORIGIN 驗證來源，不信任任意代理標頭。
不要將 MES 額外公開到網際網路。

Docker 使用固定版本的 Authlib、joserfc、requests 與其相依套件。受管理環境若使用 TLS
代理，建置可透過 BuildKit `--secret id=proxy_ca,src=...` 提供 CA；一般環境無需此 secret。
建置不關閉 TLS 驗證，CA 不保留於映像。

## Session 與 API

| 端點 | 行為 |
| --- | --- |
| `GET /login` | 公開登入頁，不顯示監控資料 |
| `GET /auth/login` | 建立 5 分鐘一次性交易並導向 auth-service |
| `GET /auth/callback` | 比對綁定瀏覽器的 state、消耗交易、後端換碼及驗證 ID token |
| `GET /api/auth/session` | 已登入時回 user、CSRF token、效期；無 access／ID token |
| `POST /auth/logout` | 撤銷本站 session；需 session、正確 Origin、X-CSRF-Token |
| 其他 `/api/*` | 未登入回 401；寫入另檢查 Origin 與 CSRF，不以登入畫面代替 API 保護 |

- Cookie：`__Host-array_session`，Secure、HttpOnly、SameSite=Lax、Path=/、無 Domain。
- 身分以驗證後的 `sub` 為準；姓名／email 只顯示，不接受瀏覽器傳入的身分。
- Session 上限一小時且不得超過 ID token 的 exp；不申請 offline_access，不做 refresh。
  到期重新走 SSO，是否再問 Google 由集中式 SSO session 決定。
- 登入後旋轉本站 session；登出立即刪除該 session。此版是本站登出，未做跨系統單點登出。
- 帳號停用後既有本站 session 最遲於 exp 失效；未提供逐請求中央撤銷查詢。
- 所有登入使用者共用產線展示資料；尚未定義 viewer／operator 分級，不宣稱登入已完成角色權限設計。
- 操作事件記錄後端 session 的 sub，人工 release 的 MES actor 同步使用該 sub；模擬器自動操作保留服務身分。
- JWKS 與 discovery 快取五分鐘，簽章／kid 失敗只刷新一次；驗證失敗拒絕登入。
- 登入回呼與代理的 access log 應避免記錄 query、Cookie 或 Authorization；程式不輸出這些資料。

登入交易與 session 保存於獨立 `data/auth.sqlite`（Compose `/data/auth.sqlite`），
資料庫模式為 0600；含後端 token，應限制 volume／備份存取並以部署平台提供磁碟加密。
session key 在資料庫只存 SHA-256。重啟保留尚未到期 session。
恢復舊備份後應清空登入交易與 session 並重新 SSO，避免讓已登出的舊 session 復活。
過期 session／登入交易在新登入時清除；這不涉及刪除生產履歷。

## 本機驗證與正式驗收

```sh
.venv/bin/python tests/sso.py
.venv/bin/python tests/equipment_monitor.py
```

SSO 測試啟動隔離的本機 OIDC provider，使用真實 RSA 簽章、PKCE 及 HTTP 換碼；
不呼叫 Google、不使用正式 token。`SSO_ALLOW_INSECURE_LOCAL=1` 只允許明確的
http loopback 開發來源，正式來源仍必須 HTTPS。正式 client 未登記 localhost callback。

正式上線另需：auth-service 註冊版本部署生效、Array TLS 代理完成、discovery／JWKS 可達，
以及真實 Google 登入、callback、API 拒絕與登出驗收。未完成上述項目，不宣稱正式 SSO 已可用。
