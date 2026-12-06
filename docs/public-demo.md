# 線上公開展示（前後分離、免登入）

前端是 Cloudflare Pages 的靜態網頁，後端是 Cloudflare Containers 上的真實 Java MES＋Python monitor。
訪客開啟網頁即可操作，不需登入。

```mermaid
flowchart LR
  B["瀏覽器"] -- "HTML / JS" --> P["Cloudflare Pages<br/>build/pages"]
  B -- "fetch /api/*（CORS，無 cookie）" --> W["Worker<br/>array-demo-api"]
  W --> C["Container（單一實例）<br/>monitor :8080 ＋ MES 127.0.0.1:8081"]
```

## 行為與安全設計

| 項目 | 設計 |
| --- | --- |
| 登入 | `PUBLIC_DEMO=1` 時不經 SSO，所有操作記錄為 `public-demo-visitor`。 |
| 前後分離 | API 只對 `PUBLIC_DEMO_ORIGINS` 列出的前端 origin 回 CORS 標頭；POST 的 `Origin` 不在白名單就回 403。 |
| CSRF | 不使用 cookie，請求以 `credentials: 'omit'` 送出，沒有可被冒用的登入狀態；仍保留 Origin 白名單。 |
| 限流 | 指令每個來源 IP 每分鐘 30 次、全站 120 次，超過回 429 與 `Retry-After`（`PUBLIC_DEMO_CLIENT_RATE`／`PUBLIC_DEMO_TOTAL_RATE`）。 |
| 共用產線 | 所有訪客共用同一條模擬產線；畫面有「重置展示」按鈕。 |
| 自動重置 | 10 分鐘沒有任何指令就清空產線（`IDLE_RESET_SECONDS`）；容器 15 分鐘沒有請求會停止，磁碟不保留，下次開啟是全新狀態。 |
| MES token | 容器每次啟動產生隨機 service token，只在容器內使用；MES 不對外。 |
| 對外連線 | 容器關閉對外網路（`enableInternet = false`）。 |

這是展示環境：資料會被重置、可被任何訪客操作，不保存任何個人資料。正式站的 SSO 版本不受影響。

## 用 GitHub Actions 部署（建議）

本機不需要 Docker：映像在 GitHub Actions 的 runner 上建置。

1. Cloudflare 帳號啟用 Workers 付費方案（Containers 需要）。
2. 在 Cloudflare 建立 API token：以「Edit Cloudflare Workers」範本為基礎，另外加上 Cloudflare Pages: Edit
   （權限清單中若有 Containers 也設為 Edit），並記下 Account ID。
3. GitHub repo → Settings → Secrets and variables → Actions，新增 `CLOUDFLARE_API_TOKEN` 與 `CLOUDFLARE_ACCOUNT_ID`。
4. Actions → **Deploy public demo** → Run workflow，填入：
   - `api_origin`：`https://array-demo-api.<你的子網域>.workers.dev`（子網域在 Dashboard → Workers & Pages 右側）
   - `frontend_origin`：`https://array-demo.pages.dev`（若 Pages 專案名稱被占用，改用實際網址並重新執行）
5. workflow 會依序部署後端、建立並部署 Pages，最後對線上網址跑一次 demo 情境確認。

以下為在本機手動部署的方式。

## 部署步驟

需求：Cloudflare 帳號且啟用 Workers 付費方案（Containers 需要）、本機 Docker（wrangler 用它建置映像）、Node.js 22、Python 3。

### 1. 部署後端

```sh
cd cloudflare/public-demo
npm ci
npx wrangler login
```

編輯 `wrangler.jsonc` 的 `vars`：

- `API_ORIGIN`：後端自己的網址。使用 workers.dev 時為 `https://array-demo-api.<你的子網域>.workers.dev`
  （子網域在 Dashboard → Workers & Pages 右側可看到），或之後綁定的自訂網域。
- `FRONTEND_ORIGINS`：前端網址，預設 `https://array-demo.pages.dev`；若 Pages 專案名稱被占用，第 2 步會拿到實際網址，再回來修改。

```sh
npx wrangler deploy
```

第一次部署要建置並上傳映像，容器啟動需要幾分鐘。之後開啟 `<API_ORIGIN>/health` 應回 `{"service":"array-monitor","status":"up"}`。

### 2. 部署前端

在 repo 根目錄：

```sh
python3 scripts/build_pages.py https://array-demo-api.<你的子網域>.workers.dev
cd cloudflare/public-demo
npx wrangler pages deploy ../../build/pages --project-name array-demo
```

`build_pages.py` 會複製監控畫面、寫入 `config.js`（後端網址）與 `_headers`（CSP 只允許連到該後端）。
若 Pages 給的網址不是 `https://array-demo.pages.dev`，把實際網址填回 `wrangler.jsonc` 的 `FRONTEND_ORIGINS` 並重新 `npx wrangler deploy`。

### 3. 驗證

```sh
python3 tests/demo_scenario.py https://array-demo-api.<你的子網域>.workers.dev https://array-demo.pages.dev
```

腳本會重置產線，跑完「建立批次 → S04 超限 → MES hold → release → 完成」。也可以直接開啟前端網址手動操作。

## 更新與費用

- 後端程式更新：在 `cloudflare/public-demo` 執行 `npx wrangler deploy`；前端更新：重新執行第 2 步。
- 容器沒有請求 15 分鐘後停止，計費只在有人使用時發生；`max_instances` 固定為 1。
- CI 會建置同一個容器映像，以前後分離的 origin 實際跑完 demo 情境，並檢查 Worker 設定與 Pages 建置。

## 本機模擬前後分離

```sh
export MES_SERVICE_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(36))')
java --enable-native-access=ALL-UNNAMED -cp 'build/deps/*' services/mes/MesServer.java &
PUBLIC_DEMO=1 SSO_ALLOW_INSECURE_LOCAL=1 APP_ORIGIN=http://127.0.0.1:8090 PUBLIC_DEMO_ORIGINS=http://127.0.0.1:8091 \
  .venv/bin/python services/fdc/monitor.py --port 8090
```

另以任一靜態伺服器在 8091 提供 `apps/equipment-monitor`，並把 `config.js` 設為
`window.ARRAY_API_BASE = 'http://127.0.0.1:8090';`。`build_pages.py` 只接受 https 後端，本機需手動建立此檔。
