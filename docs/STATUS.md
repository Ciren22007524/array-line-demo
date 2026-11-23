# 專案進度

更新日期：2026-11-10

## 已完成

- Java 25 monorepo 與 MES 批次、片號、過站、hold／release、成功操作履歷。
- SQLite 儲存層、資料庫版本檢查、唯一鍵／外鍵與原子交易。
- 批次清單分頁與履歷分頁，批次快照最多載入最近 100 筆履歷。
- 固定版本 SQLite JDBC、SHA-256 校驗下載腳本與 Docker 校驗。
- Compose named volume、可設定資料庫路徑、備份與空間管理說明。
- API 契約、展示腳本、原有流程測試與新增持久化／回滾／鎖競爭測試。

## 進行中

- SSO Worker 與完整主程式均已接入後端 Basic + PKCE、UserInfo；主程式本機整合完成，容器部署位置待定。
- 機台圖像與整線改版暫緩；使用者要求先完成 SSO。

## SSO Worker 入口限流（2026-11-04）

實作與驗證：[PR #6](https://github.com/Ciren22007524/array-line-demo/pull/6)。

依使用者同意，新增 Array SSO Worker 的 IP 限流：全入口 120／分鐘、登入 10／分鐘、回呼 30／分鐘。
超額回 429 與 Retry-After 60；設定／服務失敗回 503。檢查在 session／交易 DO 與上游請求之前，
不以 cookie、query、state 或 X-Forwarded-For 計數。部署會自動帶入三個 rate-limit bindings。

9 組 Node 測試通過；真實 workerd、SQLite Durable Objects 與 rate-limit binding 實測登入、
重放拒絕、登出及登入超額 429 通過，Wrangler dry-run 打包成功。
故意略過入口 guard 時，DO／上游拒絕測試會失敗。
尚未由 agent 操作正式 Cloudflare；需等 main 部署生效後驗收。
這是各機房近似的 IP 限流，不是全域流量／費用上限；429 仍計入 Worker 請求。
未變更 Butler、auth-service 或網域 WAF。部署界線與門檻見 [說明](cloudflare-sso-test.md#入口限流)。

## Cloudflare SSO 獨立測試入口（2026-11-04）

實作與驗證：[PR #5](https://github.com/Ciren22007524/array-line-demo/pull/5)。

使用者目前只要在 Cloudflare 測試 SSO，因此新增 Worker，不啟動 Java／Python／MES。
根目錄已加入固定依賴的 package.json／package-lock.json。

- Worker 名稱 `array-sso-test`，根目錄建置，Node `22.22.0`。
- Build：`npm run build`；Deploy：`npm run deploy`。
- 固定正式來源 `https://array.cirenjhong.com` 與 callback `/auth/callback`，沿用已登記的 `array` client。
- 標準 oauth4webapi 後端換碼、PKCE S256、RS256 簽章／claims 驗證；token 驗證後不保存或下發。
- SQLite-backed Durable Object 保存一次性交易與 session；原子消耗、逾時清除、登出立即撤銷。
- 不需要 D1 ID、Google／client／MES secret；不啟用 workers.dev／preview URL。
- 四組 Node 測試涵蓋正向登入／API／登出、錯誤 claims／簽章／PKCE、瀏覽器綁定、重放、逾時與故障。
- Workers runtime + SQLite Durable Objects 實測登入、後端換碼、簽章、身分、拒絕重放與登出通過。
- Wrangler dry-run 打包成功；故意移除簽章驗證時，負向測試失敗。未部署至使用者 Cloudflare，也未驗收真實 Google 登入。

實際可填的欄位與驗收步驟見 [Cloudflare SSO 測試部署](cloudflare-sso-test.md)。
完整設備應用程式仍保留在原目錄；本 Worker 僅為 SSO 測試，不代表 Java／Python 已能在 Workers 執行。

## 後端 SSO（2026-11-04）

程式 PR：[Array #4](https://github.com/Ciren22007524/array-line-demo/pull/4)；
登入 client 登記：[auth-service #33](https://github.com/Ciren22007524/auth-service/pull/33)。

使用者指定正式網址 `https://array.cirenjhong.com`，串接既有 auth-service。
已查核 auth-service main `b6d99c3` 的現行標準 OIDC 契約；該 repo 另以
`feature-array-client` 登記 `array` 與精確 `/auth/callback`，未修改登入提供者核心邏輯。

- 瀏覽器導向 SSO，Array 後端處理 state／nonce／PKCE S256、授權碼交換與 RS256 ID token 驗證。
- 瀏覽器僅持不透明 HttpOnly／Secure／SameSite=Lax cookie；token 保存於後端獨立 SQLite。
- 頁面與 API 需 session，寫入另驗 CSRF／Origin；登出立即撤銷本站 session，SSO／Google 登入保留。
- Session 不超過 ID token 效期，無 refresh／offline_access；以固定 sub 記錄人工操作與 release actor。
- MES 強制要求至少 32 字元內部服務 token；Compose 不再發布 MES 8081，避免繞過登入。
- 缺少來源或服務 token 時拒絕啟動；TLS 代理、機密注入與資料庫保存見 [SSO 設定](sso.md)。
- [登入畫面](sso-login.png) 已加入，尚未部署 Array 應用程式、設定 DNS 或驗收真實 Google 登入。

驗證：14 項 SSO 測試、13 項監控回歸、原生 MES 12 項 HTTP 與 5 項持久化測試通過；
另驗證 MES 無／錯誤 token 回 401、正確 token 可用。Chromium 隔離 OIDC 實測登入、操作、
登出後 401、無前端 token／localStorage 與 390px 登入頁通過。
監控 Docker 映像含固定依賴建置成功；完整 Java Compose 不在本次重建範圍。
故意略過 OIDC claims 驗證時，issuer／audience／nonce 拒絕測試失敗，證明檢查有效。

尚待實機驗收：auth-service 的 Array client 登記部署生效、Array HTTPS 代理與服務機密配置，
以及真實 Google 登入／回呼／API／登出。未完成前不宣稱正式 SSO 已可用。

## Sensor 流片監控里程碑（2026-11-04）

使用者已同意以展示量測完成「模擬機台 → FDC 超限 → MES hold → 人工 release」，
並要求根據 sensor 感應位置顯示流片畫面。本次已完成：

- 六站 sensor 路徑、ON/OFF 狀態與逐片位置；站間顯示搬送，不推算精確座標。
- 三片流片模擬、S03 卡片、S04 展示溫度超限、sensor 心跳斷線與可設定門檻。
- 真實 MES API 整批 hold／人工 release／全片出料後完成展示站；不自動 release 外部 hold。
- 監控 SQLite 保存狀態、事件與待同步目標；MES 回應遺失時先讀狀態再重試，重啟後先暫停。
- 同源監控畫面、逐片清單、FDC 趨勢、複判原因、最近 80 筆事件與 JSON 匯出。
- Sensor 站位標籤配置、Python 標準函式庫服務、Compose 可選 monitor profile 與獨立 named volume。
- 操作文件、[事件與 API 契約](../contracts/equipment-monitor.md) 及 [畫面截圖](equipment-monitor.png)。

| 本次驗證 | 結果 |
| --- | --- |
| `python3 tests/equipment_monitor.py` | 13 項通過：位置與邊緣、互斥占用、卡片、超限、心跳逾時、人工 release、外部 hold、遺失回應、重啟與離線重試、門檻、HTTP 與 SQLite 完整性。 |
| 原有 MES smoke／workflow | Temurin 25.0.5 原始碼啟動，3 + 9 項通過，使用隔離 SQLite。 |
| Chromium 實際操作 | 六站顯示、真實 MES hold／release／完成三片、斷線 UNKNOWN、監控離線停用控制、複判文字安全顯示均通過；390px 無整頁橫向溢出。 |
| 監控 Docker | 映像建置、非 root／唯讀 rootfs 啟動、連接原生 MES、named volume 重啟保留批次並暫停均通過。 |
| Compose 設定、JS 語法、差異空白 | 通過。 |
| 完整 Compose 重新建置 | MES 映像建置因本工作區磁碟不足未完成；已回收本次失敗快取。原 MES Dockerfile 未修改，本次監控容器與原生 MES 整合已通過。 |

本次自動測試合計 25 項通過，另完成上述瀏覽器及監控容器驗證；下方 41 次為 SQLite
前一里程碑紀錄，不表示本次重跑其全部三種模式。所有本次服務使用隔離測試資料。
未發布應用程式；畫面開啟方式見 [操作介面](../apps/README.md)。

## SQLite 里程碑驗證紀錄

| 檢查 | 結果 |
| --- | --- |
| SHA-256 下載與快取驗證 | 通過，固定 SQLite JDBC 3.51.1.0。 |
| Java 25 原始碼直接啟動 | 3 項 smoke test、9 項流程／分頁測試通過，展示成功。 |
| Java 25 編譯後啟動 | 編譯成功，3 項 smoke test、9 項流程／分頁測試通過，展示成功。 |
| Docker Compose | 建置成功，3 項 smoke test、9 項流程／分頁測試通過，展示成功。 |
| `tests/persistence_mes.py` | 5 項通過：重啟保存、強制中止恢復、履歷插入失敗回滾、寫入鎖逾時 503、未知版本拒絕啟動且不重置。 |
| Compose volume 保留 | 容器移除後重建，狀態、片號、路線與履歷一致，release 後可繼續過站。 |
| SQLite 完整性檢查 | 隔離原生測試資料庫 integrity_check 與 foreign_key_check 通過。 |
| Compose 設定、差異空白檢查 | 通過。 |

共 12 個 HTTP 案例在三種模式各執行一次（36 次），另 5 項持久化測試，共 41 次通過。
測試均使用隔離資料庫／新建測試 volume，結束後已清理並停止服務。

容器驗證曾發現 JDBC 套件目錄權限及 `/tmp` noexec 問題；已設定必要讀取／目錄權限，
並在建置時擷取已驗證的原生函式庫，從唯讀映像載入。修正後容器驗證全數通過，
未放寬 `/tmp` 的執行限制。

## 限制與下一步

- SQLite 資料仍會占磁碟；不自動刪除履歷，需另定封存與保留期限。
- 單機本機檔案；不支援跨主機共用 WAL 資料庫。
- 人工操作以 SSO sub 記錄，角色分級尚未實作；整批共同過站，未支援拆批與重工。
- 機台模擬器、FDC 與流片監控展示已實作；真實 sensor adapter 尚未實作。
## GitHub 交付狀態

- SQLite 里程碑已透過 [PR #1](https://github.com/Ciren22007524/array-line-demo/pull/1) 以一般 merge 合併至 `main`。
- 合併提交：`577b540ef740fb23f73c39c111d0de31e898cd61`，已核對遠端 `main`。
- 上述 41 次通過為前次實作驗證紀錄；PR 交付時未重新執行測試，亦無 GitHub 狀態檢查紀錄。
- 前次 SQLite 交付時 Git HTTP 代理無法連接，改用 GitHub 連接器完成。本次已恢復 Git fetch／push，PR 透過連接器操作。
- Sensor 流片監控實作與驗證見 [PR #3](https://github.com/Ciren22007524/array-line-demo/pull/3)。
- 未發布應用程式或環境。

## 下一階段待辦與決策

SQLite 與 sensor 監控展示均已完成；以下為接入真實設備前需要確認的產品範圍。

| 項目 | 現況 | 開始前所需決策 |
| --- | --- | --- |
| 真實機台拓樸 | 六站展示已完成，標籤可設定 | 真實 sensor ID、站位圖、流向、分岔、robot 與可同時容納片數 |
| Sensor 與片號關聯 | 模擬器已知每片 slot 與感應事件 | 真實介面協定、事件順序／序號、斷線補報；presence sensor 如何與 carrier／slot 或設備追蹤事件關聯 |
| 量測與超限規格 | 展示溫度 20–30°C，邊界合格，可設定 | 真實量測名稱、單位、配方上下限、設備安全連鎖與放行權限 |
| 超限後處置 | 展示自動 hold、人工填原因 release 已完成 | 正式環境的角色、複判證據與原設備故障復歸程序 |
| 履歷封存與保留 | 持續保存，已有一致性備份說明 | 保留期限、封存目的地與可否刪除；定案前維持不自動刪除 |
| 角色分級、拆批與重工 | SSO 已整合；細分角色、拆批與重工尚未實作 | 是否納入後續里程碑；本階段不視為 SQLite 缺陷 |
| 多機部署 | 目前限定單機本機 SQLite | 只有確認需要多機部署時，才評估服務型資料庫 |

展示閉環已完成。真實製程量測值、sensor 拓樸與接入、正式保留政策及身分權限需另行定案。
定案前維持模擬資料、不自動刪除履歷，也不發布服務。

## 2026-11-05：Cloudflare SSO 後端 client

依使用者已完成的自助註冊改用 `SSO_CLIENT_ID` 與 Secret `SSO_CLIENT_SECRET`，
以 client_secret_basic 交換授權碼，保留 PKCE、state、nonce 與 ID token 驗證。
移除 repo 固定 client ID 並啟用 keep_vars，避免覆蓋後台設定；缺少 secret 回 503。
此變更限 Cloudflare SSO Worker，完整 MES Python 登入流程未遷移。
正式部署及真實 Google 登入仍需驗收。

驗證：11 組 Node 測試、workerd + SQLite Durable Object 登入／登出／限流測試及 Wrangler dry-run 打包通過。
測試涵蓋 Basic 認證、錯誤與缺少 secret，未讀取正式 secret。

## 2026-11-05：瀏覽器登出 Origin 修正

Chromium 實測重現首頁 no-referrer 導致表單 POST Origin=null，被同源檢查拒絕。
首頁改為 same-origin，跨站仍不送 Referer；回呼與其餘回應保留 no-referrer。
保留嚴格 Origin 與 CSRF 驗證，不接受 null Origin。
驗證：Chromium 實際點擊登出、11 組 Node 測試、workerd + SQLite runtime 測試。

依使用者要求精簡首頁，只顯示登入狀態、實際取得的使用者資料與操作；移除技術說明及缺漏欄位。

## 2026-11-05：修正文字精簡範圍

依使用者澄清還原登入前門面，登入後保留原標題、固定使用者 ID、Email／姓名（含未提供）、登出本站。
只刪除登入後的獨立測試入口說明、token 驗證技術說明及頁尾；保留登出 Origin 修正。
驗證登入前 HTML 與精簡前逐字相同（含錯誤狀態），11 組 Node 測試與 workerd runtime 測試通過。

## 2026-11-05：入口文案微調

依使用者指定將入口描述改為「Cloudflare SSO 測試入口」、按鈕改為「Auth-Service 登入」，
移除 Token／HttpOnly 說明，保留原登出提示與其餘畫面及行為。

## 2026-11-05：網站圖標

Cloudflare SSO 入口新增青綠 A／玻璃基板 SVG favicon，登入前後共用。
圖標同源提供、可快取，不讀取 session 或上游；CSP 僅增加同源圖片許可。

## 2026-11-05：圖標辨識調整

依使用者回饋移除 A 字母與基板疊線，改為玻璃基板矩陣、中央感應格與右上定位點，保留青綠配色。
僅替換 SVG 圖形，網站與認證行為不變。

## 2026-11-05：從 UserInfo 取得 Email／姓名

auth-service 已支援 client scope 管理。Array 保持請求 openid email profile，
新增後端 UserInfo 呼叫並以已驗證 ID token 的 sub 核對回傳身分，再保存 Email／姓名。
不保存或下發 access token；UserInfo 僅限 issuer 同源，請求失敗或身分不同拒絕登入。
使用者需在「我的子系統」開放 email/profile，並登出再登入更新本站 session。
驗證：14 組 Node 測試（含缺資料、身分錯置、上游失敗與跨來源拒絕），workerd + SQLite runtime 個人資料與登入登出通過。

## 2026-11-06：主程式 SSO 與人工操作履歷整合

依使用者同意繼續，將 Python 主程式升級為目前 auth-service 自助註冊的 confidential client，
必填 SSO_CLIENT_ID／SSO_CLIENT_SECRET，Basic + PKCE 換碼後驗證 ID token 並呼叫同源 UserInfo。
僅保存 user／session；啟動時清空舊 token 欄位，不讀取正式機密。Compose 與 .env.example 已同步。

登入後回到流片監控、顯示姓名與 Email／sub。所有 API 與人工操作維持 session／Origin／CSRF 保護；
首頁 referrer policy 改 same-origin，避免瀏覽器送出 null Origin，回呼仍保留 no-referrer。
人工命令事件加入 lotId，主畫面事件履歷顯示 actor；MES 建批與人工放行使用登入 sub，
自動 FDC hold／模擬過站保留服務身分。瀏覽器不能以 actor／user 欄位覆蓋身分。

驗證：19 個 SSO 測試、13 個監控回歸與真實 Java + Python + RSA OIDC HTTP 整合通過。
新增 Main app SSO GitHub Actions，涵蓋上述整合及 MES／SQLite 回歸；本機另有 12 個 MES API、5 個 SQLite 持久化測試通過。
Chromium 實際登入、個人資料、建批、流片、超限 HOLD、人工 RELEASE、履歷身分、390px 與登出通過。

本次不修改 Cloudflare SSO Worker、正式 auth-service 或 DNS，不表示主程式已上線。
下一個必要決策為主程式容器／持久磁碟的部署平台；未選平台前維持本機整合，不改寫 Java／Python 到 Workers。

## 2026-11-10：SSO 失敗診斷

使用者回報正式 Worker 重複顯示一般 login_failed。核對 auth-service main b0a96a7，
既有 OIDC 端點與 Basic／PKCE 契約仍相容；新增停用 client 管理，但沒有證據認定是正式失敗原因。
此環境未能讀取正式站或 Worker 執行紀錄，不能據截圖宣稱已找到根因。

Array callback 新增固定階段／HTTP 狀態錯誤碼，區分 Cookie／交易逾時、scope、client 認證、
換碼、簽章、UserInfo 與 session 儲存；只回傳白名單代碼與固定提示，不輸出上游描述或憑證。
首頁與成功流程維持原樣；原 login_failed 網址相容，需重新發起登入才有新代碼。
所有驗證與限流保留，不自動重試、重註冊或更改 secret。

驗證：18 組 Node 測試涵蓋原登入保護、錯誤分類、scope 拒絕、HTTP 401/403/429/503、
連線例外、未知／惡意原因與上游描述不洩漏；workerd + SQLite runtime 驗證診斷頁及原登入登出流程。
Chromium 驗證安全錯誤碼、一般錯誤 fallback、登入連結及 390px 無橫向溢出。
正式根因與修復仍待新部署後的錯誤碼及使用者確認最近的 client 變更。

使用者澄清未修改 Array 註冊，但 auth-service 有多次程式更新。另以獨立 worktree 的
auth-service b0a96a7（PR #50）和目前 Array Worker 完成實際 oidc-provider 的隔離互通：
confidential client、Basic／PKCE、ID token 簽章及 UserInfo Email／姓名全部通過，使用模擬 Google。
未修改或推送 auth-service 原 checkout，沒有依此宣稱正式部署／D1 設定相同。

## 2026-11-10：修正額外 scope 被當作登入必要條件

正式錯誤碼 SSO_AUTHORIZATION_SCOPE 已確認請求範圍被拒絕。使用者指出從未要求
email/profile 必選；先前為顯示個人資料而寫死 openid email profile，是 Array 端不當限制。
Cloudflare Worker 與 Python 主程式改為預設僅 openid；選用 SSO_SCOPES 決定額外範圍，
只自動補 openid 並去重，不自動加入 email/profile，也不在 scope 拒絕後偷偷改範圍重試。
缺少 Email／姓名不阻擋登入，保留原欄位與未提供文字；錯誤提示不再要求必選它們。
Compose、.env.example 與兩份串接文件同步修正。現有 client ID／secret 不需重新建立。

驗證：20 組 Worker 測試與 20 組 Python SSO 測試，包含最小 scope、個別選用、去重與非法值；
workerd + SQLite runtime 及真實 Java／Python 主程式 HTTP 整合通過。
另以 auth-service b0a96a7 的實際 oidc-provider 與 Array 交叉驗證兩個 client：
只允許 openid 與允許 openid email profile，兩者均可登入；只有後者取得 Email／姓名。
使用模擬 Google 與隔離資料，未修改正式 auth-service、client 權限或 Cloudflare 變數。

## 2026-11-10：依使用者澄清移除 Array 的 scope 設定

使用者要求只有 openid 必須，其他資料直接接收 SSO 提供的內容。
移除 Worker／Python 的 SSO_SCOPES 解析、Compose／範例欄位與額外設定步驟；
固定只請求 openid，照常接收已驗證且 sub 一致的 UserInfo Email／姓名，缺少不阻擋登入。
舊 Worker 變數被忽略，不要求使用者清除或重新註冊；修正 scope 錯誤提示。
這是對上一筆「額外 scope 變數」設計的取代，不將額外欄位當成必填。

驗證：20 組 Worker、20 組 Python SSO 測試，涵蓋只請求 openid、接收 SSO 選用資料、
缺少欄位與忽略舊 scope 設定；workerd runtime 與主程式整合驗證。

## 2026-11-10：Python 提供相同 SSO 測試畫面

依使用者要求新增 services/fdc/sso_test.py，只負責測試頁與 api/me；
OIDC／UserInfo／session 重用主程式 auth.py，登入／回呼與登出驗證重用既有 handler。
不是第三套 OIDC 實作，不啟動 MES、Java 或模擬器，也不要求 MES_SERVICE_TOKEN。

HTML／CSS 抽到 apps/sso-test/page.json，Python 與 Worker 共用原版型與文案。
主程式 handler 增加原生表單登出，保持 Origin／CSRF／body 上限及 JSON 登出相容；
新增只含 Python 的 compose.sso.yaml、部署文件與 CI 路徑／測試。

驗證：20 組 Worker、20 組 Python SSO、4 組 Python 頁面 HTTP 與 13 組監控測試；
workerd 打包／runtime 與 Chromium 的 Python-only 登入、個人資料、原生表單登出及 390px 通過。
登入前／後的 Python 與 Worker 正常 HTML 另做逐字比對，結果完全相同；原 Java／Python 主程式整合仍通過。
畫面與驗證流程已完成本機驗收；尚未選擇 Python 主機，不變更正式 Cloudflare／DNS。
Python 暫為一般錯誤碼，未移植 Worker 原生限流；詳細部署界線見 python-sso-test.md。

## 2026-11-10：依使用者要求改用 Flask＋Authlib 從簡

以 Authlib 的 Flask 整合取代低階 OAuth2Session、自寫 state／PKCE 保存、JWT／JWKS 驗證及 SQLite 登入交易。
登入核心為 OAuth.register、authorize_redirect、authorize_access_token、userinfo；測試頁與主程式共用。
Flask-Session＋CacheLib 管理伺服器端 session，Cookie 只有隨機 SID，沒有新增必填變數。
登入後旋轉 SID，登出撤銷舊 Cookie，保留 Origin／CSRF 與效期檢查；不保存 token。
移除自訂 HTTP handler，Flask 提供原 API；版型與登入後畫面不變。

原 auth.py 約 200 行精簡為約 80 行（含設定、session 與資料檢查），OIDC 標準流程交給套件。
session 改為私有檔案目錄，Compose／CLI 使用 --session-directory；不沿用或刪除舊 auth.sqlite。
使用者升級後重新登入，Cloudflare 原測試 Worker 與正式環境均未切換。

驗證：9 組 Flask OIDC 測試（含多組錯誤 state／issuer／nonce／audience／簽章與選用資料缺漏情境）、
4 組測試頁、13 組監控與真實 Java／Flask HTTP 整合通過。另以 Chromium 驗證測試頁與主程式登入、
UserInfo、FDC hold／release、人工履歷、390px 與登出；pip check、Compose 與 CLI 檢查通過。
Cookie 只保存 SID，不保存 token；唯讀請求不刷新／重寫 session，保持到期與登出撤銷行為。

## 2026-11-10：採用專門的 Flask-OIDC 套件

依使用者要求比較 Python OIDC 登入套件，採用 Fedora 維護的 Flask-OIDC 2.4.0，保留 Flask／Python 架構。
Flask-pyoidc 3.14.3 的 OIDC 登入未自動整合 PKCE；Django 套件需更換應用框架，未採用。
不是新增另一套登入流程：移除 Array 直接呼叫 Authlib 登入／換碼／UserInfo 的 view，改用套件自動註冊的 view。
沿用 /auth/login 與已登記的 /auth/callback，套件的 @oidc.require_login 與返回原頁流程另有實測。
原本的畫面、API、變數、openid-only 與選用個資行為保持一致。

Flask-OIDC 2.4.0 預設未啟用 PKCE，且未核對 UserInfo sub；以 client 設定與公開 signals 補上，
沒有停用 state／nonce／issuer／audience／簽章驗證，也沒有重新實作協定。
保留 SID 旋轉、效期、同源端點、錯誤回呼清除 session、Origin／CSRF 與 POST 登出。
一般 Flask-Session 設定放在 web.py；auth.py 只放 OIDC 設定、資料檢查與本站登出。
不以搬移 session 設定宣稱總程式碼大幅減少；改善在於登入／回呼由現成 OIDC extension 接管。

行為差異：套件正常運作需將 token 保存在伺服器 session；因此取代上一版「不保存 token」的做法。
Cookie 仍只有隨機 SID，不向 HTML／API／瀏覽器提供 token；session 檔案與備份須按憑證保護。
停用套件可能記錄完整 token 的 INFO 日誌；session 最多一小時且不超過 ID／access token 效期。

驗證：10 組 OIDC、4 組頁面、13 組監控及真實 Java／Python 整合通過；
Chromium 測試 SSO 卡片、姓名／Email、原生表單登出、390px，以及主程式 FDC hold／release 與人工履歷。
Python 主機尚未選定，未修改正式 auth-service、Cloudflare、DNS 或原測試 Worker。

## 2026-11-11：統一 Python 主程式，Cloudflare Tunnel 提供 Demo 入口

依使用者決定，Cloudflare 僅作 HTTPS／WAF／Tunnel 入口，導向 IntelliJ／本機或未來主機上的同一套 Flask／Flask-OIDC。
新增 compose.tunnel.yaml，搭配既有 SSO／完整主程式 Compose；connector token 僅交給 cloudflared。
舊 Worker 暫留回退用途，README 不再推薦新增 Worker 部署；完成實際網域切換後才移除舊實作。
沒有修改正式 Cloudflare、DNS、WAF、auth-service 或註冊資料。
切換步驟包含停用舊 Worker 自動部署，避免既有 wrangler routes 在後續 main push 時重新綁定網域。

Python 的兩個 CLI 改用 Waitress 3.0.2，Windows／Linux 共用；依 APP_ORIGIN 設定外部 scheme，
讓 Tunnel HTTP upstream 下仍回傳 HTTPS callback／返回頁，Cookie 維持 Secure，不任意信任 forwarded headers。
保留 OIDC、openid-only、session、Origin／CSRF 與業務 API，不另寫代理登入。
修正 Docker ignore 漏掉 SSO JSON 與 SVG；Compose 增加重啟策略，資料與 session 沿用 persistent volumes。

新增 cloudflare-tunnel.md：Windows IntelliJ 雙 Terminal、Dashboard Service 對照、Docker 啟動、
Worker Custom Domain 切換與回退，以及備份搬遷。提醒本機停機即停止 Demo、Tunnel 不解決 Python 出站問題，
同一 Tunnel 多 connector 不同步本機 SQLite／session，搬遷不能同時分流到兩套獨立資料。

本機驗證：OIDC、SSO 頁面、Waitress 模擬 Tunnel HTTPS／Secure Cookie／登出、真實 Java／Python HTTP 整合，
兩種 Compose 組合解析通過。cloudflared 2026.10.2 映像已下載並實際執行 --version。
本機 Python Docker build 遭執行環境磁碟限制，已清理暫存；CI 新增映像建置與兩入口實際啟動／資產／API 驗證。
公開 Tunnel 端到端仍需使用者在 Cloudflare 建立 connector 與切換 hostname；不能以本機代理測試宣稱已對外上線。

## 2026-11-11：更正 Flask／Workers 支援，新增共用 Python Workers SSO 入口

先前將 Flask 判定為不能直接部署 Workers 不正確。官方已提供 WSGI adaptor；本次依使用者指示實際適配，
不將 Tunnel 當作唯一方式，也不新增另一套 JavaScript 登入。
cloudflare/python-app 的入口打包共用 web.py／auth.py／pages.py，主機版仍用原 Waitress 啟動。
新增 SQL JSON cache 與 D1 migration，透過既有 CacheLib 介面保存 session／OIDC state；主機原檔案後端不變。
保留 openid-only、PKCE、Basic、UserInfo sub、CSRF、SID 旋轉與登出撤銷，不把 token 放入瀏覽器。

實際相容性修復：cryptography 在啟動期呼叫 entropy 會讓 runtime panic，改在請求 context 內載入，
不假造 entropy、不跳過簽章；D1 Row／null 在 runtime 會轉為 Python 值，轉接處兼容這些值。
頁面 JSON／favicon 由 build script 從原資產產生 Python bundle，沒有第二份手工維護的頁面。

CI 已在真實 workerd／Pyodide／D1 測通 PKCE、Basic、UserInfo、openid-only、登出與 Cookie 重放拒絕；
並持續驗證主機版與 Docker。runtime 重啟持久性、錯誤 nonce／UserInfo sub 的回歸也已通過。
本機受 index.pyodide.org 網域限制，改在 GitHub hosted runner 驗證，不繞過本機網路政策。

這個 Workers 入口目前只提供 SSO 測試，不宣稱完整 Java MES／背景流片模擬已移植。
完整 Demo 保留 Java 可考慮需付費方案的 Cloudflare Containers，正等待使用者定案。
未發布新 Worker、建立正式 D1、綁定網域或修改 auth-service；設定不含正式 routes，舊服務暫留回退。
部署步驟與界線見 docs/python-workers.md。

## 2026-11-12：Poetry 本機啟動與 .env 設定

依使用者要求新增根目錄 pyproject.toml、poetry.lock 與專案內 .venv 設定。
本機以 poetry install／poetry run python services/fdc/sso_test.py 啟動；同樣可執行 monitor.py。
保留現有 Flask-OIDC／畫面／主機與 Workers 架構，不增加另一套登入。

兩個本機 CLI 自動讀 repo 根目錄 .env，支援 UTF-8／BOM；已存在的環境變數優先，另可用 --env-file。
新增 .env.local.example，固定本機 8083 與 explicit loopback 開關；不覆寫既有 secrets 或變更註冊資料。
Poetry 不會自動啟動 Java MES，也不改變 auth-service 連線或 callback 要求。

Docker requirements 改由 Poetry lock 透過宣告的 export plugin 匯出，CI 檢查兩者同步；
Workers 的 uv／pywrangler 專案保留獨立依賴，不把 dotenv 或 Poetry 加進 Workers runtime。
README 與 IntelliJ／SSO／Tunnel 文件同步更新，Windows 可用 py -m poetry 避開 PATH 問題。

驗證：Poetry check／install／export、插件缺少時自動安裝、Poetry 啟動真實 CLI 從 UTF-8 BOM .env 完成登入，
以及環境變數優先序、原頁面與真實 Java／Python 整合。CI 加入獨立 Poetry 本機啟動驗證。
沒有修改 Cloudflare、DNS、auth-service、正式變數或本機使用者的 .env。

## 2026-11-12：簡化專案啟動入口

使用者要求不再輸入 services/fdc 的內部路徑。Poetry 正式安裝專案的 console entrypoints：
poetry run sso 與 poetry run monitor；補上根目錄 main.py，IDE 選 Poetry interpreter 後可直接 Run。
短入口只委派到既有服務 main，不複製登入、設定或模擬邏輯。

升級後執行一次 poetry install 即可註冊指令，仍自動讀 .env；沒有加入額外任務 runner 或啟動插件。
封裝設定包含原 Python／模擬器與網頁資產，避免入口安裝後缺少實際服務檔案。
更新文件與 CI；本機 dotenv 登入測試改為執行已安裝的 sso 指令，而非透過原檔案路徑。

驗證：Poetry 安裝、lock 檢查、兩個短指令 --help，以及短指令的實際 Waitress／OIDC 登入與環境優先序。
完整 monitor 仍需先啟動 Java MES，該依賴沒有被短指令自動省略或隱藏。

## 2026-11-13：補建 OAuth 2.0 對照分支

先前漏做使用者要求的 OAuth2 串接，本輪從最新 main 建立長期 oauth2 分支，另以 feature PR 合併到 oauth2，
不覆蓋 main 的 OIDC。Poetry／短指令／main.py／dotenv／Docker／Workers 配套均從 main 一起帶入。

依 auth-service 最新 main 的純 OAuth2 契約：共用 /oidc/auth、/oidc/token，資料 API /oidc/userinfo；
預設 email profile，可用 OAUTH_SCOPES 選其中一項。不帶 openid／nonce，不取得 ID token，不讀 JWKS。
Authlib 管理 state／PKCE S256／Basic 換碼；後端使用 Bearer 資料 API 建立 session，access token 不持久保存。
Cookie／session prefix 與 OIDC 分開，切換模式不接受另一版的登入；使用者資料缺漏仍顯示未提供。

移除本分支的 Flask-OIDC 依賴；保持同一 UI 版型並在 Python 頁面標示 OAuth2。
舊 JavaScript Worker 仍是 OIDC，未冒充 OAuth2；Python Worker／D1 名稱另行區分，不自動綁正式網域。
新增 oauth2.md 與更新本分支文件，Poetry／dotenv 與 main 的操作一致。

驗證涵蓋 scope／無 nonce／不讀 JWKS／無 ID token、Basic／PKCE、錯誤 state／secret／資料 API、
過期／重放、Cookie 隔離、選用資料缺漏、跨實例 session、真實 Java／Python 與 Workers／D1 回歸。
正式 auth-service 新版部署與 client 授權範圍仍須實際驗收，本輪未修改其程式、正式變數或 client。


## 2026-11-13：兩分支共用設定檔、分別選擇 client

main 使用 OIDC_CLIENT_ID／OIDC_CLIENT_SECRET；oauth2 使用 OAUTH2_CLIENT_ID／OAUTH2_CLIENT_SECRET。
.env 範例在兩分支保持相同，APP_ORIGIN／SSO_ISSUER／本機開關共用；輪流啟動可登記同一 callback。
保留舊 SSO_CLIENT_ID／SECRET 整組相容；只要填了新組任一欄就要求完整新組，絕不混用舊 secret。
相同選擇邏輯供本機 Flask、Docker 與 Python Workers 使用，不改登入協定或啟動方式。
驗證包含雙組選擇、舊設定、部分設定防混用、真實 CLI dotenv 登入及 Workers runtime。
未改使用者 .env、正式 secrets 或 auth-service client 註冊。

## 2026-11-13：完整移除 OAuth2 的 OIDC discovery 與隱藏端點設定

使用者明確指出 OAuth2 對照版不應默默讀取 OIDC discovery；先前交付未符合要求，本輪完整修正。
OAuth2 client 改為直接使用明確的 OAUTH2_AUTHORIZATION_URL／TOKEN_URL／USERINFO_URL／REDIRECT_URI／SCOPES。
五欄皆必填，缺少即啟動失敗，不從 SSO_ISSUER 推導、不讀 metadata、不對 endpoint 做靜默補值。
維持 state／PKCE S256／Basic、API 固定 sub、session／CSRF 與登出；不使用 ID token／nonce／JWKS。
callback URL 明確核對本站路由與 APP_ORIGIN。資料 API 是 auth-service 的契約，並非宣稱為 OAuth2 通用身分規格。

同步 Native、Poetry、Docker、Workers vars／入口、範例與操作文件；兩組 client 的共享選擇邏輯不變。
測試 provider 不再提供 OIDC metadata／JWT；discovery 與 JWKS 回 404，另斷言呼叫為零，
並以明確端點完成 CLI、頁面、完整 Java／Python、Workers／D1 與重啟／登出回歸。
既有 .env 不自動改寫；使用者須新增五個明確欄位，OAUTH_SCOPES 不再使用。
main 的 OIDC 執行邏輯不變；共享 env 範例另同步新增 OAuth2 明確欄位。


## Python refresh token（2026-11-13）

兩分支新增後端 access token 更新、refresh token 輪替、SQL 多實例競爭控制與失敗清除。
登入資料不在換新時同步；OIDC 新 ID token 仍驗證，不使用它更新個資。
原生 SQLite 與 Python Workers D1 共用流程；既有 JavaScript Worker 未變更。
client 必須開放 offline_access 並重新同意，詳見 [設定與行為](python-sso-test.md#refresh-token)。

## auth-service 本機設定（2026-11-13）

OAuth2 授權／換碼／UserInfo／callback 均已從環境設定讀取，沒有程式內正式主機 fallback；本機 .env 範例改為 localhost:3000。

## oauth2 對齊 main 的 Authlib 結構（2026-11-13）

main 改用 Authlib 後，兩分支 `auth.py` 結構與依賴一致。本輪移植 main 的登入入口修正：
`/auth/login` 先導回 APP_ORIGIN，避免 localhost／127.0.0.1 別名在 callback 遺失 state cookie，並新增對應測試。
`token_lifecycle.py` 移除 Flask-OIDC 時代的 session 同步，與 main 完全相同。
共用 env 範例與 main 一致；修正文件中 main scopes、refresh 與 scopes 範例的過時描述。診斷日誌仍只在 main。

## oauth2 移植登入診斷日誌（2026-11-15）

從 main 移植 `diagnostics.py`：啟動設定來源、revision／PID、request_id 追蹤、callback state 存在性與安全錯誤摘要。
設定欄位依 `client_settings.MODE` 選擇，oauth2 記錄五個 `OAUTH2_*` 與 OAuth2 client；事件改用 `oauth2.*` 前綴，
並新增換碼端點與資料 API HTTP 狀態。仍只記錄允許的公開欄位，不印 secret／token／授權碼／完整查詢字串。
`sso_test.py`、`monitor.py` 與 Python Worker 打包共用；新增 tests/sso_diagnostics.py 並加入 CI。
