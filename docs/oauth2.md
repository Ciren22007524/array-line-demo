# OAuth 2.0 對照版本：完整明確設定

`oauth2` 是純 OAuth 2.0 分支；`main` 保留 OIDC，兩邊都用 `poetry run sso` 或 IDE Run main.py。

**本分支不讀取 OIDC discovery，也不讀取 OAuth metadata，不會自動推導授權／換碼／資料 API／callback。**
先前採用 OIDC discovery 的版本不符合使用者要求，已移除；這是對前一版設計的修正。

## .env：兩版共用一份，OAuth2 欄位明確填寫

```dotenv
APP_ORIGIN=http://127.0.0.1:8083
SSO_ALLOW_INSECURE_LOCAL=1

# 只供 main／OIDC 使用，oauth2 不讀這個值。
SSO_ISSUER=https://auth.cirenjhong.com
OIDC_CLIENT_ID=
OIDC_CLIENT_SECRET=

# OAuth2 client 註冊資料
OAUTH2_CLIENT_ID=
OAUTH2_CLIENT_SECRET=
OAUTH2_AUTHORIZATION_URL=https://auth.cirenjhong.com/oidc/auth
OAUTH2_TOKEN_URL=https://auth.cirenjhong.com/oidc/token
OAUTH2_USERINFO_URL=https://auth.cirenjhong.com/oidc/userinfo
OAUTH2_REDIRECT_URI=http://127.0.0.1:8083/auth/callback
OAUTH2_SCOPES="email profile offline_access"
```

auth-service 也在本機時，三個服務 URL 改為該服務的實際 HTTP origin＋路徑；本機開關只允許 loopback HTTP。
網址中的 `/oidc/*` 是 auth-service 既有共用路由名稱，不代表此分支執行 OIDC。
使用者資料 API、email／profile scopes 與固定 sub 是 auth-service 的 API 契約，不是 OAuth2 通用的身分標準。
授權服務以外的資料 API 網域亦可明確設定，不透過 discovery 限制或替換。

五個 OAuth2 設定欄位都是必填，缺少時啟動會指出欄位，不會回退到 SSO_ISSUER 或程式預設值。
OAUTH2_REDIRECT_URI 必須與 APP_ORIGIN＋`/auth/callback` 及 client 註冊值完全相同。
OAUTH2_SCOPES 明確填寫允許的資料範圍；不能含 openid。沒有 Email／姓名資料仍可登入，固定 sub 必須存在。
舊 OAUTH_SCOPES 不再使用。既有 SSO_CLIENT_ID／SECRET 僅保留整組憑證相容，不提供任何 endpoint fallback。
不自動覆寫已有 `.env`，請將上述欄位加入現有檔案後重啟。

## 實際流程

1. Authlib 以明確的 AUTHORIZATION_URL 產生 code flow、state 與 PKCE S256。
2. callback 驗證一次性 state，使用 TOKEN_URL、原 verifier、明確的 redirect URI 和 Basic client 認證換 access token。
3. 後端以 Bearer token GET USERINFO_URL，核對成功回應與固定 sub，再建立本站 session。
4. 不請求 openid／nonce，不使用 ID token，不下載 JWKS；遇到 ID token 拒絕，避免模式誤用。

Basic 認證與 PKCE S256 是這份 auth-service 後端 client 的要求，由程式明確設定；不提供關閉 PKCE 的開關。
只支援這一個固定的授權服務設定，不提供動態多授權服務登入選擇。
Access token 僅留在後端本次換碼／資料讀取請求，不存入 session 或瀏覽器。

## 啟動與兩分支比較

```powershell
git switch oauth2
poetry install
poetry run sso
```

| | main：OIDC | oauth2：OAuth 2.0 |
| --- | --- | --- |
| 套件 | Authlib Flask client（與 oauth2 相同） | Authlib Flask client |
| 端點設定 | issuer discovery | 授權／換碼／資料 API URL 明確必填 |
| callback | 程式依 APP_ORIGIN 組合 | OAUTH2_REDIRECT_URI 明確必填 |
| scopes | OIDC_SCOPES，必須含 openid，預設 openid offline_access | OAUTH2_SCOPES 明確必填，不含 openid |
| 身分資料 | 驗證 ID token 並核對 UserInfo | auth-service Bearer 資料 API |
| refresh | 有 offline_access 時後端換新 | 相同 |
| 登入入口 | 先導回 APP_ORIGIN 再建立 state | 相同 |
| 診斷日誌 | `array.sso`，`oidc.*` 事件 | `array.sso`，`oauth2.*` 事件，不記錄 secret／token／code |
| 啟動 | poetry run sso／main.py | poetry run sso／main.py |

兩組 client 可登記同一個 callback，輪流在 8083 測試；同時啟動則使用不同端口並明確調整 APP_ORIGIN／redirect URI／註冊值。
Cookie 與 session key prefix 仍與 OIDC 隔離；Origin／CSRF、效期、SID 旋轉與登出撤銷不變。

## 部署與驗證

Docker 同樣要求傳入五個明確的 OAuth2 設定。Python Worker 的 vars 也列出完整值，沒有 SSO issuer fallback。
Worker 名稱 array-python-oauth2-demo、D1 名稱 array-oauth2-sessions；舊 npm deploy 仍是 OIDC JavaScript Worker，不可用它部署此版。

測試伺服器的 discovery 與 JWKS 都回 404；仍須完成後端授權碼／API／登出與重啟持久性，並斷言兩種呼叫皆為零。
覆蓋明確 URL／callback／scopes 缺漏拒絕、API 錯誤、state／PKCE／Basic、過期／重放與兩版 cookie 隔離。
Native Poetry、完整 Java／Python、Docker、真正 Workers／D1 皆納入回歸；不以改名字或只有畫面成功當作完成。
正式 auth-service 部署、client 權限與網域尚未由本輪修改或驗收。
