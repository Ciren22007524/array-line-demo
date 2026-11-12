# OAuth 2.0 對照版本

這是 `oauth2` 分支，`main` 繼續使用 Flask-OIDC。兩邊都有相同的 Poetry／IDE 啟動入口，
不是要求使用者自行搬移啟動改動，也不把 OAuth2 實作合併覆蓋 main 的 OIDC。

| | main：OIDC | oauth2：OAuth 2.0 |
| --- | --- | --- |
| Python 套件 | Flask-OIDC（底層 Authlib） | Authlib Flask client |
| scope | 固定 openid | 預設 email profile，可設定 OAUTH_SCOPES |
| 身分來源 | 驗證 ID token，核對 UserInfo sub | auth-service 的 Bearer 使用者資料 API |
| ID token／nonce／JWKS | 驗證 | 不請求、不使用；出現 ID token 視為錯誤模式 |
| state／PKCE S256／Basic | 套件處理 | 套件處理 |
| 本機啟動 | poetry run sso／main.py | poetry run sso／main.py |

OAuth 2.0 本身沒有標準登入身分或 UserInfo 契約，本分支明確使用 auth-service 提供的資料 API。
不是將 ID token 驗證刪掉後繼續請求 openid，也不是把舊 OIDC Worker 換標題當成 OAuth2。

## 啟動與切換

```powershell
git switch oauth2
git pull
poetry install
poetry run sso
```

第一次沒有本機 oauth2 branch 時，可用 `git fetch origin`、`git switch --track origin/oauth2`。
也可以在 IntelliJ 直接 Run 根目錄 main.py，Python interpreter 選 Poetry 的 `.venv`。
`.env` 沿用相同的 APP_ORIGIN、SSO_ISSUER、OAUTH2_CLIENT_ID／OAUTH2_CLIENT_SECRET；不覆寫你的檔案。
切回 OIDC 時執行 `git switch main`、`poetry install`，再用相同指令啟動。

預設本機 `http://127.0.0.1:8083`，callback 為 `http://127.0.0.1:8083/auth/callback`。
HTTPS 與 Cloudflare 模式仍依 APP_ORIGIN 產生完全相同的 callback。

## auth-service 契約

依 auth-service main 的「純 OAuth 2.0 串接」：

- authorization endpoint：`/oidc/auth`
- token endpoint：`/oidc/token`
- 使用者資料：`/oidc/userinfo`，Bearer access token
- scopes：`email profile`，亦可只選其中一項；不帶 `openid`、`api` 或 `resource`
- confidential client 使用 `client_secret_basic`，兩種模式均使用 PKCE S256

程式從同源 discovery 讀取這些 endpoint；使用 discovery 不等於使用 OIDC 身分驗證。
後端以 access token 取得固定 sub、Email／姓名，session 只保存顯示身分與效期，不保存 access／ID token。
Email／姓名沒有提供也能顯示「未提供」；固定 sub 必須存在。

若要單獨試一個 scope，在 `.env` 設定：

```dotenv
OAUTH_SCOPES=profile
```

這是 OAuth2 分支的資料授權範圍；main 的 OIDC 分支仍固定 openid，不增加額外設定。
client 在 auth-service 必須允許你請求的範圍。可以共用一個允許 openid／email／profile 的 client，
或分開註冊兩個測試 client；client ID／secret／callback 必須對應，無須重新修改 auth-service 程式。
正式 auth-service 是否已部署這個新 API 需另行確認，本輪不更動正式服務或 client 權限。

## Session 與部署

OAuth2 與 OIDC 使用不同 cookie／session key prefix，避免切分支時把另一模式的既有登入視為測試成功。
OAuth2 本機 cookie 為 `array_oauth2_dev_session`，正式為 `__Host-array_oauth2_session`。
伺服器 session、SID 旋轉、Origin／CSRF、到期與本站登出策略共用；登出不關閉中央 SSO／Google。

Poetry、main.py、主機／Docker、Tunnel、Python Workers 均保留。
Python Worker 名稱為 `array-python-oauth2-demo`，D1 預設 `array-oauth2-sessions`，與 OIDC 測試站分離。
只有一個站可擁有同一個 Custom Domain；若要同時開兩站，選不同網域並同步 APP_ORIGIN／callback。
`npm run deploy` 仍是舊 OIDC JavaScript Worker，**不能用它部署 OAuth2 版**；請依 Python Workers 文件操作。

驗證包含不含 openid／nonce、不發 ID token、不讀 JWKS、Basic／PKCE、UserInfo、狀態過期／重放、
錯誤 token／資料 API、缺少選用欄位、Cookie 模式隔離、跨實例 session 與登出，並保留真實 Workers／D1 和主程式回歸。
