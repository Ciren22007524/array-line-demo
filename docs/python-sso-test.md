# Python SSO 測試入口

以 Python 提供目前的 SSO 登入／成功畫面，不啟動 Java MES 或機台模擬器。
入口為 `services/fdc/sso_test.py`，所有 OIDC、UserInfo、SQLite session 都沿用主程式的
`services/fdc/auth.py`；登入／回呼／Origin／CSRF 驗證沿用既有 HTTP handler，不另寫第三套 OIDC。

Worker 與 Python 共用 `apps/sso-test/page.json` 的 HTML／CSS 版型，保留使用者指定的文字、圖標與欄位。
版型中的「Cloudflare SSO 測試入口」是既有畫面文案，不代表 Python 執行於 Workers。

## 設定與啟動

需求：Python 3.11+，不需要 Node.js、Java 或 `MES_SERVICE_TOKEN`。
由執行環境安全注入以下變數，密鑰不寫入指令、Git 或聊天：

| 變數 | 值 |
| --- | --- |
| `APP_ORIGIN` | 對外 HTTPS origin，例如 `https://array.cirenjhong.com` |
| `SSO_ISSUER` | `https://auth.cirenjhong.com` |
| `SSO_CLIENT_ID` | 已註冊後端 client ID |
| `SSO_CLIENT_SECRET` | 同一 client 的 secret |

固定只請求 `openid`；SSO UserInfo 提供 Email／姓名就顯示，沒有不阻擋登入。
不需要 scope 變數。回呼固定為 `${APP_ORIGIN}/auth/callback`。

```sh
python3 -m venv .venv
.venv/bin/pip install -r services/fdc/requirements.txt
# 環境已注入設定後：
.venv/bin/python services/fdc/sso_test.py
```

預設監聽 `127.0.0.1:8083`，SQLite 放 `data/sso-test.sqlite`。
可用 `--host`、`--port`、`--auth-database` 調整。
一般測試可執行 `.venv/bin/python tests/python_sso_page.py`，使用隔離 provider／模擬 Google，不需正式帳號或 secret。

正式 SSO 的回呼須與登記完全相同；直接在本機 HTTP 登入不代表正式 client 已允許 localhost。
`SSO_ALLOW_INSECURE_LOCAL=1` 只供已明確設定的 loopback 開發／測試，不能讓公開來源降級 HTTP。

## 只部署 Python 的 Compose

注入相同設定或提供已忽略的 `.env` 後：

```sh
docker compose -f compose.sso.yaml up --build -d
```

此檔案只啟動 Python，不讀取主程式 Compose 的 Java／MES 設定。
服務只公開本機 `127.0.0.1:8083`，由 HTTPS 代理將完整 origin（含 `/auth/*`、`/api/me`）導到 Python。
`sso-test-data` 保存登入交易與 session；不要以 `down -v` 清除希望保留的 volume。

## 行為

- `/`：未登入顯示原登入卡片；登入後顯示固定 ID、Email、姓名及「登出本站」。
- `/auth/login`、`/auth/callback`：沿用 Python 的 Basic + PKCE、RS256／claims 驗證與同 sub UserInfo。
- `/api/me`：登入後只回 user 與 expiresAt；未登入回 401，不回傳 token。
- `/auth/logout`：原生 HTML 表單 POST，需正確 Origin 與 CSRF，成功撤銷本站 session 並回首頁。
- `/health`、`/favicon.svg`：健康檢查及網站圖標。
- 不提供 MES／產線 API，`/api/state` 與機台操作回 404。
- 不在瀏覽器儲存 token；Python 未取得／驗證資料時仍保留原有拒絕機制。
- Python 回呼錯誤目前顯示一般 `SSO_LOGIN_FAILED`，Worker 的詳細錯誤分類與原生 Rate Limiting bindings 未搬入 Python。

## 從 Worker 切換

同一正式 origin 與 callback 不變時，可以沿用同一個註冊，不需重建 client ID／secret。
先在選定的 Python 主機注入設定並驗收，再把該 origin 完整切到 Python；不要讓登入與 callback 分別落在不同後端。
兩者不共用 session，切換後須重新登入。Cloudflare 的 DNS／HTTPS 代理可繼續放在前方，
但目前 Worker custom domain 綁定與後端路由須在切換時一併調整。

本次只完成程式與本機驗收，尚未選擇 Python 主機或更動正式域名。
`npm run deploy` 仍部署舊 Worker，不會自動改為 Python；此 Python 使用一般 Python／容器執行環境。
