# main（OIDC）與 oauth2（OAuth 2.0）分支比較

- 比較基準：`main` @ `a10eacd`（PR #37）、`oauth2` @ `a968a93`（PR #39）
- 整體差異：32 個檔案，+518 / −474 行；程式碼差異集中在 `services/fdc/auth.py` 與 `web.py` 的協定與設定欄位
- 比較日期：2026-11-23

## 1. 總覽

| 項目 | main：OIDC | oauth2：OAuth 2.0 |
| --- | --- | --- |
| 協定 | OpenID Connect（Authorization Code＋PKCE） | 純 OAuth 2.0（Authorization Code＋PKCE） |
| 套件 | Authlib 1.9.3 Flask client | Authlib 1.9.3 Flask client |
| 依賴 | 與 oauth2 完全相同（`poetry.lock`、`requirements.txt` 無差異） | 同左 |
| 端點來源 | `SSO_ISSUER` discovery（`/.well-known/openid-configuration`） | 明確填寫授權／換碼／資料 API URL，不讀 discovery |
| 身分依據 | Authlib 驗證的 ID token（JWT），再核對 UserInfo `sub` | Bearer token 呼叫 UserInfo API 取得 `sub` |
| `auth.py` 行數 | 71 | 82 |
| `web.py` 行數 | 158 | 160 |
| 診斷日誌 | 有，事件前綴 `oidc.*` | 有，事件前綴 `oauth2.*` |

## 2. 完全相同的部分

以下檔案兩分支內容一致，後續修改應同步：

- `services/fdc/token_lifecycle.py`：token vault、refresh lease、輪替與失敗清除
- `.env.example`、`.env.local.example`：兩分支共用同一份 `.env`
- `poetry.lock`、`services/fdc/requirements.txt`、`cloudflare/python-app/pyproject.toml`
- `services/fdc/sso_test.py`、`monitor.py`、`scripts/build_python_worker.py`（都用 `load_environment`，Worker 打包含 `diagnostics.py`）
- `services/fdc/diagnostics.py` 只差記錄的設定欄位清單（oauth2 版依 `client_settings.MODE` 選擇，可直接套回 main）

兩邊行為一致的部分：

- PKCE S256、`client_secret_basic`、逾時 8 秒、leeway 0、state 有效 5 分鐘
- 有 `offline_access` 時加 `prompt=consent`，並要求 provider 必須發 refresh token
- `/auth/login` 先導回 `APP_ORIGIN`，避免 localhost／127.0.0.1 別名遺失 state cookie
- callback 每個參數只能出現一次
- 登入後清空並旋轉 SID；session 只存 `sub`／`email`／`name`、CSRF 與效期（最多 1 小時）
- token 只存在後端 token vault（原生 `tokens.sqlite3`、Workers 為 D1），不進 session、Cookie 或瀏覽器
- 只接受具 Origin＋CSRF 的 `POST /auth/logout`；`GET` 回 405
- `/api/me`、`/api/auth/session`、`/api/state`、`/api/commands/*` 與安全標頭

## 3. `auth.py`：登入流程差異

| 步驟 | main：OIDC | oauth2：OAuth 2.0 |
| --- | --- | --- |
| 啟動檢查 | `OIDC_SCOPES` 必須含 `openid`；支援空白或逗號分隔並去重 | 四個 URL 必須是 HTTPS（本機旗標才允許 loopback HTTP），`REDIRECT_URI` 必須等於 `APP_ORIGIN + /auth/callback`；`OAUTH2_SCOPES` 必填、不可含 `openid`，只用空白分隔 |
| `register()` | `server_metadata_url=issuer + '/.well-known/openid-configuration'` | `authorize_url`、`access_token_url` |
| 路由名稱 | `oidc_login`、`oidc_callback` | `oauth_login`、`oauth_callback` |
| `/auth/login` | 讀 discovery，檢查 issuer 與各端點同源，記錄診斷，再轉址 | 記錄授權設定後直接轉址 |
| callback 參數 | 另外檢查 `iss` 必須等於 issuer | 不檢查 `iss` |
| 換碼 | `authorize_access_token()`，Authlib 同時驗證 ID token 的簽章（JWKS）、`iss`、`aud`、`nonce`、`exp` | 同一個函式；回應含 `id_token` 就拒絕，並自行檢查 `expires_at` |
| 取得使用者 | `client.userinfo()`，`sub` 必須等於 ID token 的 `sub` | `client.get(OAUTH2_USERINFO_URL)`，必須 200、回物件、有非空 `sub` |
| refresh 驗證 | 新 ID token 會再驗證，`sub`／`nonce`／`auth_time` 不可改變 | 新回應含 ID token 就拒絕 |

精簡後的核心差異：

```python
# main
client = OAuth(app, cache=cache).register('oidc', ...,
    server_metadata_url=issuer + '/.well-known/openid-configuration', client_kwargs={...})
token = client.authorize_access_token()
claims, user = token['userinfo'], client.userinfo(token=token)   # 兩者 sub 必須相同

# oauth2
client = OAuth(app, cache=cache).register('oauth2', ...,
    authorize_url=AUTHORIZATION_URL, access_token_url=TOKEN_URL, client_kwargs={...})
token = client.authorize_access_token()                          # 不可含 id_token
user = client.get(USERINFO_URL, token=token).json()               # 必須有 sub
```

## 4. `web.py` 與診斷

兩邊的 request_id 追蹤、`auth.request`／`auth.response`／`auth.canonical_redirect`／`auth.failure` 完全相同，差異只剩：

| 項目 | main | oauth2 |
| --- | --- | --- |
| 讀取設定 | `SSO_ISSUER`、`OIDC_SCOPES` | 五個 `OAUTH2_*` |
| 啟動檢查 origin | `SSO_ISSUER` 與 `APP_ORIGIN` | 只檢查 `APP_ORIGIN`（URL 在 `auth.py` 檢查） |
| `startup.config` | `mode=oidc`，記錄 issuer、callback | `mode=oauth2`，記錄四個 URL（去掉 query） |
| `startup.sources` 欄位 | `SSO_ISSUER`、`OIDC_SCOPES`、`OIDC_CLIENT_*` | 五個 `OAUTH2_*`、`OAUTH2_CLIENT_*` |
| 登入流程事件 | `oidc.discovery.start`／`oidc.discovery.result`／`oidc.authorize`／`oidc.callback.state`／`oidc.login.success` | `oauth2.authorize`／`oauth2.callback.state`／`oauth2.token.start`／`oauth2.userinfo.result`／`oauth2.login.success` |
| Cookie 名稱 | `__Host-array_session`／`array_dev_session` | `__Host-array_oauth2_session`／`array_oauth2_dev_session` |
| Session key 前綴 | 預設 `session:` | `oauth2-session:` |

兩邊都不記錄 secret、token、授權碼、state、PKCE、email 或完整查詢字串。

## 5. 設定與部署

| 項目 | main | oauth2 |
| --- | --- | --- |
| `client_settings.MODE` | `oidc`，讀 `OIDC_CLIENT_ID`／`OIDC_CLIENT_SECRET` | `oauth2`，讀 `OAUTH2_CLIENT_ID`／`OAUTH2_CLIENT_SECRET` |
| `.env` 必填 | `APP_ORIGIN`、`SSO_ISSUER` | `APP_ORIGIN`、`OAUTH2_AUTHORIZATION_URL`、`OAUTH2_TOKEN_URL`、`OAUTH2_USERINFO_URL`、`OAUTH2_REDIRECT_URI`、`OAUTH2_SCOPES` |
| scopes 預設 | `openid offline_access` | 無預設，範例為 `email profile offline_access` |
| `compose*.yaml` | `SSO_ISSUER` 必填、`OIDC_SCOPES` 有預設 | 五個 `OAUTH2_*` 全部必填 |
| Python Worker 名稱 | `array-python-demo` | `array-python-oauth2-demo` |
| D1 資料庫 | `array-python-sessions` | `array-oauth2-sessions` |
| CI workflow | `Main app SSO`、`Python Workers`；push 觸發 `main` | `Main app OAuth2`、`Python Workers OAuth2`；push 觸發 `oauth2` |
| 頁面標題 | 「後端 SSO 登入成功」 | 「OAuth 2.0 登入成功」 |

兩組 client 可以登記同一個 callback（`/auth/callback`）。Cookie 與 session 前綴不同，切換分支不會誤用對方的登入。

## 6. 測試差異

| 只在 main | 只在 oauth2 |
| --- | --- |
| `test_requested_offline_scope_requires_refresh_token` | `test_explicit_user_api_url_and_no_discovery`（discovery／JWKS 呼叫為零） |
| ID token 竄改：`iss`／`aud`／`nonce`／`exp` | `test_invalid_userinfo_and_expired_token_are_rejected` |
| `test_scopes_from_environment_and_optional_refresh` | `test_oauth_scopes_and_missing_optional_fields` |
| `test_missing_issuer_does_not_fall_back_to_production` | `test_oidc_session_namespace_is_not_accepted`（不接受 OIDC 的 session） |
| `test_cross_origin_userinfo_endpoint_is_rejected` | `test_short_access_lifetime_refreshes_only_through_vault` |
| `test_auth_routes_and_get_logout_rejected` | `test_missing_requested_refresh_token_rejects_login` |
| ID token 簽章演算法／缺 token：`test_signature_algorithm_missing_token_and_expired_state` | `test_expired_state_is_rejected` |

`tests/sso_diagnostics.py` 兩邊都有：main 驗證 discovery 與 503 失敗日誌；oauth2 驗證 `OAUTH2_*` 設定來源、`mismatching_state`、資料 API 503，以及 discovery 呼叫為零。

共同測試：PKCE／Basic、錯誤 state／缺 cookie／重放、CSRF 與登出、APP_ORIGIN 導向、refresh、完整 Java MES 與 Workers runtime。

## 7. 安全模型差異

| 面向 | main：OIDC | oauth2：OAuth 2.0 |
| --- | --- | --- |
| 身分證明 | provider 簽章的 ID token，可離線驗證來源與對象 | 只能信任 UserInfo API 的回應 |
| 防混用 | `aud` 綁定本 client、`nonce` 綁定本次登入 | 依賴 state＋PKCE 與 TLS |
| 回呼 mix-up | 檢查 `iss` | 不檢查（單一固定授權服務） |
| 端點信任 | discovery 結果必須與 issuer 同源 | 由設定者明確填寫，不做同源限制 |

這是協定本身的差別，不是實作缺陷。

## 8. 尚可統一的地方（選用）

1. **`diagnostics.py` 完全統一**：oauth2 版依 `client_settings.MODE` 選欄位，main 換成同一份後兩邊檔案即相同。
2. **scopes 解析**：main 支援逗號與去重，oauth2 只用空白分隔，可統一成同一種寫法。
3. **反向隔離測試**：oauth2 有「不接受 OIDC session」的測試，main 沒有對應的反向測試。
4. **既有 CI 失敗**：Cloudflare `Workers Builds: array-sso-test`（舊 JavaScript Worker）在兩分支都失敗，與本次改動無關，需另外處理。
