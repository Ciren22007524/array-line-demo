> 此文件對應 oauth2 分支；main 保留 OIDC。詳見 [兩版本比較](oauth2.md)。

# Flask SSO 直接部署 Cloudflare Python Workers

**Flask 可以直接部署 Workers。** 本入口打包 `services/fdc/web.py`、`auth.py`、`pages.py` 與既有頁面資產，
與本機版本共用 Authlib OAuth2；不使用 Tunnel，也不重新寫 JavaScript 登入。
主機用 Waitress，Workers 用官方 WSGI adaptor，儲存透過 CacheLib 介面切換。
OAuth2 使用明確的五個設定欄位，不讀取任何 discovery；完整設定見 [OAuth2 設定](oauth2.md)。

## 本次範圍

- 已提供原版型的 OAuth2 畫面、登入／回呼、Email／姓名、本站登出、`/api/me` 與 `/health`。
- 主機保留私有檔案 session；Workers 用 D1 保存 session 與五分鐘 OAuth2 state，Cookie 都只有 SID。
- OAuth2 預設要求 `email profile`（不含 openid），個資缺漏不阻擋登入。PKCE／Basic 與 state 由 Authlib 處理；不使用 ID token／nonce／JWKS。
- 不把 session 放在 Workers 暫存檔案，不用 KV 的最終一致性處理登出撤銷。
- 共用 Python 套件在請求內載入，避免 Workers 啟動階段的 entropy 限制；沒有假造隨機數或停用驗證。
- **本入口是 SSO 測試，不是完整流片 Demo**：Java MES 與背景模擬尚未搬進 Workers。
  保留 Java 的全 Cloudflare 部署可另用付費方案的 Containers；不在這個改動裡重寫 MES。

## 工具與首次部署

需要 Node.js 22.22+ 與 uv 0.13.4+（CI 為 0.13.7），應用仍是 Python。
Windows 可用 `winget install --id astral-sh.uv --exact` 安裝 uv，重開 IntelliJ Terminal 後確認 `uv --version`。
以下指令都從 repo 根目錄執行；pywrangler 會處理 Python Workers 的依賴與 runtime。

```sh
python scripts/build_python_worker.py
uv run --directory cloudflare/python-app pywrangler login
uv run --directory cloudflare/python-app pywrangler d1 create array-oauth2-sessions
```

將輸出的 database ID 填入 `cloudflare/python-app/wrangler.jsonc` 的 `database_id`，取代全零佔位值。
保留 binding 名稱 `SESSION_DB`。這是新 session 資料庫，不要指向 MES／auth-service 資料庫。

```sh
uv run --directory cloudflare/python-app pywrangler d1 migrations apply SESSION_DB --remote
uv run --directory cloudflare/python-app pywrangler secret put OAUTH2_CLIENT_ID
uv run --directory cloudflare/python-app pywrangler secret put OAUTH2_CLIENT_SECRET
uv run --directory cloudflare/python-app pywrangler deploy
```

Secret 指令以互動方式輸入，不要把 secret 寫進指令、Git 或聊天。
新 Worker 名稱 `array-python-oauth2-demo`；它與原 `array-sso-test` 的 secrets 不共用。
若首次上傳 secret 時工具詢問是否建立 Worker，依提示建立同名 Worker；也可先在 Dashboard 建立同名 Worker 再填 secrets。

manifest 預設：

```text
APP_ORIGIN=https://array.cirenjhong.com
OAUTH2_AUTHORIZATION_URL=https://auth.cirenjhong.com/oidc/auth
OAUTH2_TOKEN_URL=https://auth.cirenjhong.com/oidc/token
OAUTH2_USERINFO_URL=https://auth.cirenjhong.com/oidc/userinfo
OAUTH2_REDIRECT_URI=https://array.cirenjhong.com/auth/callback
OAUTH2_SCOPES="email profile offline_access"
```

auth-service 的後端 client 必須登記相同 callback：

```text
https://array.cirenjhong.com/auth/callback
```

不需要 `SSO_SCOPES`、session secret 或 Tunnel token。若使用另一個測試網域，APP_ORIGIN／OAUTH2_REDIRECT_URI／註冊 callback 要同步修改。
不要在公開環境啟用 `SSO_ALLOW_INSECURE_LOCAL`。

## 網域切換

目前設定**不自動綁定正式網域**、不發布 workers.dev／preview URL，避免部署時搶走既有服務。

1. 先完成新 Worker、D1 migration 與 secrets。
2. 停用舊 Worker 的 Git 自動部署，避免舊 wrangler routes 再綁回網域。
3. 移除舊 Worker 或 Tunnel 對 `array.cirenjhong.com` 的 hostname 綁定，再把該 Custom Domain 加到 `array-python-oauth2-demo`。
4. 開 `https://array.cirenjhong.com/health`，再從首頁測登入與登出。

過程有短暫切換，其他子服務不需要動。舊服務先保留作回退，不同時處理同一 hostname。
本次開發沒有更動正式 Cloudflare、D1、auth-service 或 DNS。
`npm run deploy` 仍指舊 JavaScript Worker；部署這個版本請用本文件的 pywrangler 指令。
後續程式更新前，重新執行打包指令，避免部署舊的 `.worker-build` 產物。

## 本機開發與主機運行

原來的 `services/fdc/sso_test.py`／`monitor.py` 及 Docker 方式不變。
若要本機開發 Python Workers，在 `cloudflare/python-app/.dev.vars` 設定四個 SSO 變數後：

```sh
python scripts/build_python_worker.py
uv run --directory cloudflare/python-app pywrangler d1 migrations apply SESSION_DB --local
uv run --directory cloudflare/python-app pywrangler dev
```

本機 HTTP 測試可將 APP_ORIGIN 設為 `http://127.0.0.1:8787`、加入 `SSO_ALLOW_INSECURE_LOCAL="1"`，
OAUTH2_REDIRECT_URI 也要填 `http://127.0.0.1:8787/auth/callback`，auth-service 必須登記同一個值。若註冊端不允許本機 callback，使用正式 HTTPS 測試網域。
`.dev.vars`、Python venv、vendor 與打包產物已加入 Git ignore。
D1 的 auth_cache 包含 session 個資／PKCE 交易，須限制管理權限並保護匯出／備份；到期不再接受，寫入時清除過期紀錄。

## 驗證

CI 實際啟動 workerd／Pyodide 與本機 D1，使用隔離 OAuth2 provider 測試純授權碼／資料 API，並保留主機版完整回歸。
這比只用 CPython mock 更能確認套件相容，但不等於已用正式 auth-service 和公開 Cloudflare 帳號完成上線驗收。
開發執行環境不允許 `index.pyodide.org`，因此 Workers runtime 驗證在標準 GitHub hosted runner 執行。

參考：[Cloudflare 官方 Flask 支援](https://developers.cloudflare.com/workers/languages/python/packages/flask/)。

Workers 也會依本分支選擇對應 client；舊 SSO_CLIENT_ID／SECRET 仍相容，不能混搭新 ID 與舊 secret。
