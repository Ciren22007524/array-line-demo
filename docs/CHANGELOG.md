# 變更紀錄

依里程碑整理本專案的演進。每段包含新增內容、設計考量與驗證方式。

## MES 與 SQLite 儲存層

**新增**
- Java 25 MES：批次、片號、依路線過站、hold／release 與成功操作履歷。
- SQLite 儲存層：資料庫版本檢查、唯一鍵／外鍵與原子交易。
- 批次清單與履歷分頁，批次快照最多載入最近 100 筆履歷。
- 固定版本 SQLite JDBC（3.51.1.0），下載與 Docker 建置都做 SHA-256 校驗。
- Compose named volume、可設定資料庫路徑，以及[備份與空間管理](storage.md)說明。

**設計考量**
- 使用單機 SQLite，不需 Maven、Gradle 或獨立資料庫服務；不支援跨主機共用 WAL 資料庫。
- 寫入鎖逾時回 503，未知資料庫版本拒絕啟動且不重置資料。
- 容器以非 root、唯讀 rootfs 執行；建置時擷取已驗證的原生函式庫，`/tmp` 維持 noexec。

**驗證**
- 12 個 HTTP 案例在原始碼啟動、編譯後啟動與 Docker Compose 三種模式各執行一次。
- `tests/persistence_mes.py`：重啟保存、強制中止恢復、履歷寫入失敗回滾、鎖逾時 503、未知版本拒絕啟動。
- 容器移除後重建，狀態、片號、路線與履歷一致；`integrity_check` 與 `foreign_key_check` 通過。

## Sensor 流片監控與 FDC 閉環

**新增**
- 六站 sensor 路徑、ON/OFF 狀態與逐片位置；站間只顯示搬送，不推算精確座標。
- 三片流片模擬，可注入 S03 卡片、S04 展示溫度超限、sensor 心跳斷線，門檻可設定。
- FDC 規則：溫度上下限、占用逾時、心跳逾時、量測超限。
- 透過真實 MES API 整批 hold、人工填原因 release、全片出料後完成；不自動 release 外部 hold。
- 同源監控畫面：逐片清單、FDC 趨勢、複判原因、最近 80 筆事件與 JSON 匯出。
- [事件與 API 契約](../contracts/equipment-monitor.md)與[畫面截圖](equipment-monitor.png)。

**設計考量**
- monitor 以 SQLite 保存狀態、事件與「待同步的目標狀態」：hold 意圖先持久化，再呼叫 MES。
- MES 回應遺失時先 GET 讀取實際狀態再決定是否重送，避免重複操作（冪等）。
- 服務重啟後一律暫停流片，由操作人員確認後再開始。
- Sensor 站位標籤可由設定檔調整，與 FDC 規則分離。

**驗證**
- `tests/equipment_monitor.py`：位置與邊緣、互斥占用、卡片、超限、心跳逾時、人工 release、外部 hold、
  回應遺失、重啟與離線重試、門檻、HTTP 與 SQLite 完整性。
- Chromium 實際操作：真實 MES hold／release／完成三片、斷線顯示 UNKNOWN、監控離線時停用控制、390px 無橫向溢出。

## 後端 SSO 與人工操作履歷

**新增**
- 監控與 SSO 測試頁串接集中式 auth-service：後端 Authorization Code＋PKCE S256、`client_secret_basic` 換碼、
  ID token 驗證，並以 UserInfo 取得選用的 Email／姓名。
- 頁面與 API 需要 session，寫入操作另驗 CSRF 與 Origin；登出立即撤銷本站 session。
- 人工命令事件記錄登入者 `sub` 與 lotId；MES 建批與人工 release 使用登入身分，自動 FDC hold 與模擬過站保留服務身分。
- MES 要求至少 32 字元的內部服務 token；Compose 不發布 MES 8081，避免繞過登入。

**設計考量**
- 瀏覽器只持有不透明的 HttpOnly／Secure／SameSite=Lax cookie（隨機 SID），token 不進入 HTML、API 或瀏覽器儲存。
- 只有 `openid` 是必要 scope；Email／姓名缺漏不阻擋登入。
- 首頁使用 `Referrer-Policy: same-origin`，避免表單 POST 送出 `Origin: null` 被同源檢查拒絕；回呼維持 `no-referrer`。
- 瀏覽器不能以 `actor`／`user` 欄位覆蓋身分。

**驗證**
- 隔離的 RSA OIDC provider 與模擬 Google：錯誤 state／issuer／nonce／audience／簽章、重放、選用資料缺漏。
- 故意略過 claims 驗證時，issuer／audience／nonce 拒絕測試會失敗，確認檢查有效。
- 真實 Java MES＋Python 主程式 HTTP 整合；Chromium 登入、建批、超限 hold、人工 release、履歷身分與登出。

## Python 登入實作：Flask＋Authlib

**新增**
- 登入流程統一使用 Authlib 的 Flask client：`register`、`authorize_redirect`、`authorize_access_token`、`userinfo`。
- Flask-Session＋CacheLib 管理伺服器端 session；登入後旋轉 SID。
- `services/fdc/sso_test.py` 提供獨立 SSO 測試頁，與主程式共用 `auth.py` 與版型（`apps/sso-test/page.json`）。

**設計考量**
- state、nonce、PKCE、JWKS 簽章驗證交給套件，本站只保留 discovery 同源檢查、`iss`、UserInfo sub 核對與 session 建立。
- 曾評估 Flask-OIDC 2.4.0：它需要覆寫 token 檢查、連接 signals、借用套件回呼 view，並把 token 放進 session，
  最後改回直接使用 Authlib，程式更短且 token 只存在後端 token vault。
- 已登記的 `/auth/callback` 維持不變。

**驗證**
- `tests/sso.py`、`tests/python_sso_page.py`、`tests/main_app_sso.py` 與真實 Java MES 回歸。

## Refresh token 與 token vault

**新增**
- 申請 `offline_access` 時，後端自動更新 access token 並輪替 refresh token。
- 原生環境使用 session 目錄下的私有 SQLite，Python Workers 使用 D1。

**設計考量**
- SQL 原子 lease 避免多實例同時使用同一個輪替憑證；競爭請求回 503 與 `Retry-After: 1`。
- 換新失敗或回應不明時刪除本站 grant 並要求重新登入，不重試舊 token。
- 換新不更新個資；新的 ID token 仍驗證簽章、issuer、audience，並核對原登入 sub。
- 申請了 `offline_access` 卻沒有收到 refresh token 時拒絕登入，避免假裝支援更新。

**驗證**
- `tests/refresh_token.py`：換新、輪替、並行 lease、失敗清除、登出後不可恢復；CI 另在 Workers／D1 驗證重啟持久化。

## 部署入口：Docker、Cloudflare Tunnel 與 Python Workers

**新增**
- `compose.sso.yaml`（只含 SSO 測試頁）與 `compose.tunnel.yaml`（cloudflared connector）。
- Waitress 3.0.2 作為 Windows／Linux 共用的 WSGI 伺服器；依 `APP_ORIGIN` 決定外部 scheme。
- `cloudflare/python-app`：以 Workers 的 WSGI adaptor 打包同一份 `web.py`／`auth.py`，session 與 OIDC state 存於 D1。

**設計考量**
- Tunnel 只作 HTTPS／WAF 入口，登入仍由同一套 Flask 處理；不信任任意 forwarded header。
- Workers 啟動階段不能取 entropy，加密套件改在請求內載入，沒有假造隨機數或跳過驗證。
- Workers 入口目前只提供 SSO 測試；Java MES 與背景模擬沒有搬進 Workers。

**驗證**
- CI 建置 Python 映像並實際啟動兩個入口；Workers 在真實 workerd／Pyodide／D1 驗證 PKCE、Basic、UserInfo、登出與 Cookie 重放拒絕。
- 舊 JavaScript Worker（`array-sso-test`）保留為回退，詳見 [Cloudflare SSO 測試](cloudflare-sso-test.md)。

## 本機開發：Poetry 與 .env

**新增**
- 根目錄 `pyproject.toml`／`poetry.lock`，`poetry run sso`、`poetry run monitor` 與 IDE 可直接執行的 `main.py`。
- CLI 自動讀取根目錄 UTF-8 `.env`（支援 BOM），已存在的環境變數優先，可用 `--env-file` 指定。
- 啟動與登入診斷日誌（`array.sso`）：設定來源、revision／PID、request_id 追蹤、callback state 存在性與錯誤類型。

**設計考量**
- Docker 的 `requirements.txt` 由 Poetry lock 匯出，CI 檢查兩者一致。
- 診斷日誌只記錄允許的公開欄位，不印 secret、token、授權碼或完整查詢字串。
- `/auth/login` 先導向 `APP_ORIGIN` 再建立 state，避免 localhost／127.0.0.1 混用讓 callback 遺失 cookie。

**驗證**
- `tests/local_startup.py`、`tests/sso_diagnostics.py`；CI 的 poetry-local job 檢查 lock、短指令與實際登入。

## OIDC 與 OAuth 2.0 對照分支

**新增**
- `main` 使用 OIDC（discovery＋ID token），`oauth2` 分支使用純 OAuth 2.0（明確端點＋UserInfo API）。
- 兩分支共用同一份 `.env`：`main` 讀 `OIDC_CLIENT_*`，`oauth2` 讀 `OAUTH2_CLIENT_*`，舊 `SSO_CLIENT_*` 整組相容。

**設計考量**
- 兩邊使用相同套件與相同的 `auth.py` 結構，差異只在 provider 設定與身分來源，方便對照。
- 填了新組 client 任一欄位就要求整組填齊，不混用舊 secret；Cookie 與 session 前綴分開，切換分支不會誤用對方的登入。
- 差異細節見 [分支比較](branch-comparison.md)。

## 本機展示模式

**新增**
- `DEMO_MODE=1`：monitor 不經 SSO，以固定 actor `demo-operator` 記錄人工操作，log 與畫面標示 DEMO MODE。
- `compose.demo.yaml`：不需 `.env`，一行指令啟動 MES＋monitor，畫面在 `http://127.0.0.1:8082`。
- MES 映像在建置時下載並校驗 JDBC，主機不需先執行 `scripts/fetch_deps.py`。
- `tests/demo_scenario.py`：以 HTTP 跑完 README 的 demo 情境。

**設計考量**
- DEMO_MODE 只接受 loopback 的 `APP_ORIGIN`，只綁 `127.0.0.1`；容器內須另設 `DEMO_CONTAINER=1` 才能綁 `0.0.0.0`，
  且 compose 只把埠發布到主機的 `127.0.0.1`。
- CSRF 與 Origin 檢查在 DEMO_MODE 下維持不變；未開 DEMO_MODE 時 SSO 保護完全不變。
- compose 內的 service token 是公開的展示值，只用於 compose 內部網路。

**驗證**
- `tests/demo_mode.py`：綁定限制、非 loopback origin 拒絕、demo actor、CSRF／Origin、非 DEMO_MODE 時的 SSO 保護。
- 原生 Java MES＋DEMO_MODE monitor 跑完 demo 情境；CI 對 `compose.demo.yaml` 實際啟動並執行同一腳本。

## 線上公開展示（前後分離）

**新增**
- `PUBLIC_DEMO=1`：免登入、不使用 cookie 的公開展示模式，所有操作記錄為 `public-demo-visitor`。
- 前端可由 `config.js` 指定後端 API 網址；`scripts/build_pages.py` 產生 Cloudflare Pages 的靜態檔與 CSP。
- `cloudflare/public-demo`：Worker＋Container 設定，單一容器內執行 Java MES 與 Python monitor。
- 「重置展示」指令與閒置自動重置。

**設計考量**
- CORS 只對設定的前端 origin 開放，POST 另檢查 Origin；不用 cookie，因此沒有 CSRF 可利用的登入狀態。
- 指令依來源 IP 與全站各自限流；所有訪客共用一條產線，以重置取代多產線隔離，保持 monitor 單一產線的設計。
- 容器每次啟動產生只在內部使用的 MES token，並關閉對外網路；容器閒置停止後資料自然清空。
- 與本機 `DEMO_MODE`（只綁 loopback、有 session 與 CSRF token）分開，兩者不能同時啟用。

**驗證**
- `tests/public_demo.py`：設定檢查、CORS 白名單與 preflight、無 Set-Cookie、Origin 拒絕、限流、重置與閒置重置。
- 原生 MES＋PUBLIC_DEMO 後端與另一個 origin 的前端：demo 情境腳本完成；Chromium 跨來源操作、無 cookie、無 console 錯誤。
- CI 建置容器映像並以前後分離的 origin 跑完 demo 情境，另檢查 Worker 設定與 Pages 建置。

## EAP 機台通訊層（HSMS 連線）

**新增**
- `services/eap`：C#／.NET 10 方案，使用 secs4net 3.1.0。
- `Equipment.Simulator`：模擬曝光機 `ARRAY-DEMO-01`（HSMS Passive），片子移動規則移植自 `simulator/equipment.py`；
  支援 S1F1、S1F3、S1F13、S1F17，未建立通訊回 SxF0，不支援的訊息回 S9F3／S9F5。
- `Eap.Host`：HSMS Active，依序 S1F13 → S1F17 → S1F3 交握，每 2 秒 S1F1 心跳並啟用 HSMS Linktest。
- 結構化 JSON 日誌：每則訊息記錄方向、SxFy、SystemBytes、SML 與回覆耗時；T3 逾時另記一筆。

**設計考量**
- 選 .NET 10：secs4net 3.1.0 只支援 net8.0／net10.0，.NET 8 已於 2026-11 結束支援，.NET 10 為目前的 LTS。
- 重連由 EAP 自行控制：任何失敗都丟棄整個 HSMS 連線，依 1、2、4… 秒（上限 30 秒）等待後重建，再從 S1F13 完整交握。
- 機台端斷線即回到「未建立通訊」，避免 EAP 跳過 S1F13 直接送其他訊息。
- 機台訊息處理與 socket 分離，可直接單元測試；整合測試在同一 process 起真實 TCP 的兩端。

**驗證**
- `dotnet test`：Python 對照（逐 tick）、訊息處理、完整交握與心跳、S9F3／S9F5、機台重啟後自動重連、指數退避、T3 逾時。
- `scripts/export_equipment_trace.py --check` 確認對照資料與 Python 模擬器一致；新增 `.github/workflows/eap.yml`。

## EAP 事件報告、警報與 MQTT

**新增**
- 機台端支援 GEM 動態事件報告：S2F33 定義報告、S2F35 連結事件、S2F37 啟用事件，以及 S5F3／S5F5 警報設定與查詢。
- 機台加工時送出 S6F11（CEID 100／101 sensor、200／201 開工與完工、300 量測、400 製程狀態）與 S5F1（WAFER_JAM 設定／解除）。
- EAP 每次交握後重新下載報告定義，把 S6F11／S5F1 轉成 JSON，以 MQTT 發布到 `array/{equipmentId}/events`；
  `status` topic 為 retained，並以 Last Will 表示 EAP 異常離線。
- monitor 新增 `EQUIPMENT_SOURCE=eap`：訂閱 MQTT，去重、檢查序號後推進產線；預設仍為內建模擬器。
- 事件契約 [contracts/eap-events.md](../contracts/eap-events.md)。

**設計考量**
- 報告內容由 EAP 定義、連線後下載，機台端不寫死報告；新增欄位只需改 EAP。
- 序號採 epoch＋seq：EAP 每次啟動換 epoch，monitor 能辨識重啟，EAP 不需保存磁碟狀態。
- EAP 不做 FDC 判斷；量測超限仍由 monitor 的 `rules.py` 決定，機台警報則轉成 `EQUIPMENT_ALARM` 要求 hold。
- 機台在 hold 期間跑完時，monitor 等人工 release 後才完成批次，不以完成覆蓋 hold。
- MQTT 發布在 broker 斷線時暫存並補送；正常結束時先送完佇列再發布 OFFLINE。

**驗證**
- `dotnet test`：事件設定與 E5 錯誤碼、完整批次事件序列、卡片警報、EAP 轉換，以及經 in-process MQTT broker 的端到端事件順序與 retained 狀態。
- `tests/eap_mode.py`：以 Python 模擬器產生相同事件序列驅動 monitor，位置逐 tick 一致；超限 hold、hold 中完成、去重、序號倒退、EAP 重啟、斷線 stale、機台警報。
- 實際以 mosquitto 串起 C# 機台、C# EAP 與 Python 訂閱端，一批 65 筆事件全部接收，無拒絕與跳號。

## EAP 遠端指令、RMS 與故障注入

**新增**
- 機台支援 S2F41 START／PAUSE／RESUME（HCACK 與 CPACK）、S7F19 配方清單、S7F5 配方下載，並保存兩個展示配方。
- EAP 指令 HTTP（ASP.NET Core minimal API，Bearer service token，預設 127.0.0.1:8085）：登記批次、開工、暫停、繼續。
- RMS：START 前以 S7F19／S7F5 確認配方存在並比對 golden SHA-256，不通過就不開工並發布 `RMS_CHECK`。
- 機台展示用故障注入 HTTP（127.0.0.1:8084）：jam、measurement、disconnect、recipe-tamper、clear。
- monitor eap 模式：建立批次、開始、暫停經 EAP 轉成 S2F41；故障按鈕轉送機台；RMS 未通過產生 `RECIPE_MISMATCH` 並 hold；
  FDC hold 時自動暫停機台，release 後以 RESUME 繼續。
- HSMS 中斷期間的事件暫存並於重連後補送。

**設計考量**
- 機台狀態機明確：EXECUTING 收 START 回 5、PAUSED／ALARM 收 START 回 2；HCACK 5 在 monitor 端視為已達目標。
- RMS 放在 EAP：開工前的把關屬於通訊層責任；判斷結果以事件交給 monitor，由 monitor 決定是否 hold。
- EAP 不直接呼叫 MES；hold／release 一律由 monitor 決定。
- 指令 HTTP 使用 8085，避開 SSO 測試頁的 8083；故障注入介面只綁本機，畫面與文件標示為展示用。

**驗證**
- `dotnet test`（35 項）：HCACK 狀態機、CPACK、RMS 通過與失敗、ALARM 中拒絕 START、斷線 503、spool 補送、HTTP token。
- `tests/eap_mode.py`（13 項）：指令轉送與 HCACK 處理、RMS 失敗 hold、FDC hold 自動暫停、故障轉送。
- 實際串起 Java MES、mosquitto、C# 機台與 EAP、Python monitor：量測超限、機台斷線、配方竄改三個情境以 `tests/demo_scenario.py` 全部跑完。

## 整合展示

**新增**
- `compose.demo.yaml` 預設啟動整套：MES、mosquitto、C# 模擬機台、C# EAP 與 monitor（`EQUIPMENT_SOURCE=eap`）；
  `EQUIPMENT_SOURCE=simulator` 切回內建模擬器。
- `services/eap/Dockerfile.equipment`、`Dockerfile.eap`。
- README 架構圖改為含 EAP 的版本，新增 SECS/GEM 訊息流程圖、EAP 設計重點與 demo GIF（`docs/demo.gif`）。

**設計考量**
- 只有監控畫面發布到主機 loopback；HSMS、MQTT、EAP 指令與故障注入都只在 compose 內部網路。
- compose 中的 service token 都是公開的展示值。

**驗證**
- README 與文件中的 Mermaid 圖以 mermaid 11.4.0 實際渲染確認語法。
- 兩個 Dockerfile 的 `dotnet publish` 與容器啟動參數在本機以相同指令執行確認；GIF 由 Playwright 操作實際整套服務錄製。
- CI 設定兩個步驟實際建置映像並跑 compose 端到端（EAP 模式三個情境、模擬器模式一個情境）。

## 缺陷檢查

**新增**
- 檢查站（S05）的片級缺陷：機台以 S6F11 CEID 500 回報，報告帶 DefectCount（U2）與巢狀清單 DefectList
  （`<L <L[4] <U2 x> <U2 y> <A type> <U2 size>>…>`），EAP 轉成 `INSPECTION` 事件。
- `simulator/inspection.py` 與 C# `Inspection.cs` 以相同演算法（FNV-1a 種子＋xorshift32）產生展示缺陷，
  `scripts/export_equipment_trace.py` 產生 fixture 做雙語言對照；新增故障 `particle`（檢查站集中微粒）。
- 缺陷檢查服務（`services/defect-inspection`，:8086，Flask＋SQLite）：面板 OK／NG 判定、片級缺陷圖、批次分布與面板良率。
- monitor：兩種資料來源都把檢查結果寫入 outbox，週期性轉送；畫面新增缺陷分布圖、面板良率與缺陷種類分布。
- `services/common`：品質服務共用的內部 token 驗證、錯誤格式與服務間呼叫；共用 Docker 映像。
- `compose.demo.yaml` 與公開展示容器加入缺陷檢查服務；公開展示的內部 token 每次啟動隨機產生。

**設計考量**
- 機台只回報座標、種類與尺寸，面板判定在缺陷檢查服務；調整判定規則不必改機台或 EAP。
- 檢查結果和產線狀態在同一個 SQLite 交易寫入 outbox（store-and-forward），服務離線或 monitor 重啟都不遺失；
  `inspectionId` 為冪等鍵，重送不重複；4xx 代表內容被拒絕，記錄後丟棄以免卡住佇列。
- 缺陷不會觸發 hold：即時異常（FDC）與放行後的品質分析分開處理。
- 畫面經 monitor 的同源 `GET /api/quality/...` 讀取，品質服務不對外公開、沿用既有的登入與限流。

**驗證**
- `dotnet test`（45 項）：新增檢查結果雙語言對照、微粒群集範圍、CEID 500 轉換與 DefectCount 不符時拒絕。
- `tests/defect_inspection.py`（13 項）：面板判定、輸入驗證、冪等與衝突、最新結果、批次彙總、
  兩種資料來源的轉送、服務離線與重啟後補送、拒收不阻塞、畫面轉呼叫與 token 設定。
- 整套 compose（EAP 模式）跑完量測超限、機台斷線、配方竄改、微粒污染四個情境，每個情境都確認三片檢查結果已轉送；
  模擬器模式跑量測超限與微粒污染。畫面以 Chromium 在 1440px 與 390px 截圖確認，無 console 錯誤與橫向捲動。

## 統計分析

**新增**
- 統計分析服務（`services/analytics`，:8087）：讀取缺陷檢查服務與 MES，計算面板良率、缺陷 Pareto、
  c 管制圖（CL = c̄、UCL／LCL = c̄ ± 3√c̄）與判讀規則（超出界限、連續 8 點同側）、面板位置分布、近期批次良率，
  以及由 MES 履歷算出的 hold 比例、原因分類、平均 hold 時間與平均完工時間。
- 批次評估 `GET /lots/{lotId}`：以其他批次為基準判斷該批是否超出管制界限。
- 畫面新增「統計分析」區塊：指標卡、管制圖（超出規則的點標紅、本批加框）、Pareto、面板位置熱圖、近期批次與 hold 原因。
- compose 與公開展示容器加入統計分析服務；`tests/demo_scenario.py` 在每個情境結束確認管制圖與 hold 統計。

**設計考量**
- 不保存資料、只讀取，結果快取 5 秒；重啟不影響結果，也不會和來源資料不一致。
- 管制界限排除正在檢視的批次：異常批次若算進基準，界限會被撐大而看不出異常；圖與批次評估用同一個基準。
- MES 離線時品質統計照常提供，只有 hold 統計缺席並附原因。

**驗證**
- `tests/quality_analytics.py`（14 項）：Pareto 排序與累計、界限最少樣本、兩條判讀規則、時間排序與視窗、
  排除本批前後的差異、批次評估四種狀態、hold 統計、快取、MES／缺陷服務離線、monitor 轉呼叫與參數檢查。
- 整套 compose 跑兩批正常、兩批微粒污染：第二批微粒污染判定 OUT_OF_CONTROL，管制圖與判讀一致；Chromium 1440px／390px 截圖確認。

## 放行後追蹤

**新增**
- 放行後追蹤服務（`services/follow-up`，:8088）：monitor 在 MES 確認 release 後經 outbox 建立案件，
  服務向 MES、缺陷檢查與統計分析收集證據，背景每 10 秒更新；放行後缺陷超出管制界限時轉「待再次複判」。
- 背景檢查找出從未 hold、但缺陷超出管制界限的批次，主動建立品質案件。
- 人工決定：確認放行並結案、再次 hold（MES）、解除本服務造成的 hold；批次已完工時標示建議隔離（ESCALATED）。
- 畫面新增「放行後追蹤」區塊：案件清單、證據（觸發原因、MES 履歷、檢查結果、管制圖判讀）、FDC 異常、處理紀錄與操作。
- README「後續規劃」改為「品質閉環」：三個規劃項目都已完成。

**設計考量**
- release 成功與建立案件寫在同一個交易（outbox），追蹤服務離線不會漏案；caseId 冪等。
- 背景檢查不自動 hold，寫 MES 一律由登入者決定；actor 由 monitor 依登入身分填入，不採用前端送來的值。
- 只解除自己造成的 hold，MES 已在 hold 時拒絕，避免和 FDC 複判流程互相覆蓋。

**驗證**
- `tests/follow_up.py`（12 項）：冪等與衝突、欄位檢查、狀態轉換、單一來源離線、品質案件只建一次、三種決定與 MES 呼叫、
  MES 錯誤時狀態不變、已完工轉 ESCALATED、HTTP 端點、monitor 在 release 後建立案件、畫面路由覆寫 actor 與 CSRF。
- 整套 compose 跑 measurement、disconnect、recipe（release 案件建立並結案）與 particle（品質案件、再次 hold → ESCALATED）；
  Chromium 1440px／390px 截圖確認。

## GEM spooling

**變更**
- 事件暫存改為 GEM 流程：重連後機台持續暫存，直到 EAP 以 S6F23 要求補送（RSDC=0）或清除（RSDC=1）；
  不再於 S2F37 啟用事件後自動補送。S6F24 回 RSDA 0／1／2，RSDC 不合法送 S9F7。
- 新增狀態變數 1007 SpoolCountActual、1008 SpoolCountTotal（U4）；EAP 重連後先以 S1F3 查詢，有暫存才送 S6F23，
  Total 大於 Actual 時記錄 `eap.spool_overflow`（暫存超過上限而丟棄）。
- EAP 先發布 CONNECTION 再要求補送，monitor 收到的順序固定為「連線恢復 → 斷線期間的事件」，原本兩者順序不固定。

**驗證**
- `dotnet test` 47 項：S6F23 四種回應與 S9F7、暫存計數以 U4 讀取且不影響原本 S1F3 全部 SVID 的解析、
  真實 HSMS 斷線後補送 36 筆 sensor 事件且全部排在連線恢復之後、補送後計數歸零。
- compose 的 disconnect 情境：斷線期間的事件在重連後補送，批次完成、MES 狀態一致。

## RMS 配方版本管理

**新增**
- EAP 配方主檔（`RecipeStore`）：每個 PPID 保存版本（DRAFT、APPROVED、SUPERSEDED），核准的版本為 golden；
  設定 `EAP_RECIPE_STORE` 時以 JSON 保存，compose 掛 volume。
- EAP HTTP：`GET /recipes`（主檔與機台現況）、上傳（S7F5 → 草稿，內容相同不重複建立）、核准、下載（S7F3）。
- 模擬機台支援 S7F3：只接受覆寫既有 PPID；正在加工的配方回 ACKC7=1、長度不合 2、PPID 不存在 4、格式錯誤 S9F7。
- 新事件 `RECIPE`（action、版本、sha256、actor），monitor 記錄為 `EAP_RECIPE`；monitor 轉呼叫配方 API，actor 取登入身分。
- 畫面新增「配方管理」區塊（EAP 模式）：golden 版本、機台雜湊是否一致、版本清單與上傳／核准／下載操作。
- recipe 情境改為真實復原流程：RMS 擋下 → 上傳被改的配方存成草稿 → S7F3 下載 golden → 確認一致 → release。

**設計考量**
- 被改的配方不直接丟棄，上傳成草稿留作證據；只有核准才會改變 golden。
- 配方交易與 START 共用序列鎖，不會在開工檢查中途被覆寫；正在加工的配方機台拒絕覆寫。

**驗證**
- `dotnet test` 52 項：S7F3 各種 ACKC7 與 S9F7、主檔去重／核准／持久化、真實 HSMS 下的上傳→下載→開工、
  加工中下載被拒、核准後新 golden 生效、HTTP 錯誤碼。
- `tests/eap_mode.py`：RECIPE 事件記錄、配方路由覆寫 actor、CSRF 與路徑檢查。
- compose：recipe 情境完整通過；EAP 容器重啟後版本仍在；Chromium 1440px／390px 截圖確認。

## 設備狀態與稼動指標

**新增**
- monitor 依 SEMI E10 精神判斷設備狀態：非計畫停機（通訊中斷、機台警報、卡片）、工程（待複判／MES hold）、生產、待機；
  狀態或原因改變時寫入 SQLite `equipment_states` 表並記 `EQUIPMENT_STATE` 事件。
- `/api/state` 新增 `equipmentState` 與 `equipmentStates`：最近 60 分鐘各狀態時間、可用率、生產時間比例、停機次數、MTBF、MTTR 與時間軸片段。
- 畫面新增「設備狀態」區塊：目前狀態與持續時間、四張指標卡、60 分鐘時間軸；事件履歷顯示狀態轉換與 RMS 事件。
- monitor 資料庫 schema 升到 3，v2 資料庫開啟時自動建立新表並從目前狀態開始記錄。

**設計考量**
- 「設備停機」與「等工程師複判」分開計算：FDC hold 時設備本身正常，不應拉低可用率；斷線、機台警報才算非計畫停機。
- 停機次數只算視窗內開始的停機，避免視窗邊界讓 MTBF 忽大忽小；只在狀態改變時寫入，資料量與時間長短無關。

**驗證**
- `tests/equipment_states.py`（6 項）：分類優先順序、視窗裁切與 MTBF／MTTR、視窗前開始的停機不計次、monitor 轉換紀錄、v2 升級。
- compose 四個情境：measurement 可用率 100%（只有待複判）、disconnect 出現非計畫停機並算出 MTTR；Chromium 截圖確認。

## 角色分級

**新增**
- 兩級角色：登入即為 OPERATOR；`ENGINEER_SUBS` 列出的 SSO sub 另有 ENGINEER。
- 需要 ENGINEER：複判 release、修改 FDC 門檻、配方上傳／核准／下載、追蹤案件的決定；不足時 403 `forbidden_role`。
- `/api/auth/session` 回傳 `roles`；畫面停用操作員不能用的按鈕，並在使用者名稱旁標示「操作員」。
- 展示模式與公開展示只有一個身分，具備兩種角色，展示流程不受影響。

**設計考量**
- 角色由部署設定決定，不修改認證服務；檢查在伺服器端，前端停用按鈕只是提示。

**驗證**
- `tests/sso.py` 新增角色測試：真實 OIDC 登入的操作員可建立批次，但 release、門檻、配方下載與核准都被 403；
  列入 `ENGINEER_SUBS` 的使用者 roles 含 ENGINEER。`tests/main_app_sso.py`（Java MES）照常通過。

## 資料保留期限

**新增**
- monitor `MONITOR_RETENTION_DAYS`（預設 30）：清除舊事件與設備狀態轉換，保留跨越切點的最後一筆狀態；清除時記 `RETENTION_PRUNED`。
- 缺陷檢查 `DEFECT_RETENTION_DAYS`（預設 90）、放行後追蹤 `FOLLOW_UP_RETENTION_DAYS`（預設 180，只刪已結案案件）。
- 0 代表永久保留，超出 0–3650 啟動即失敗；每小時清除一次，每次最多 5000 筆。

**設計考量**
- MES 履歷是批次的正式紀錄，不自動刪除，也不修改 MES。
- 分批刪除避免長時間鎖住 SQLite；進行中與待線下處理的追蹤案件不因時間被刪。

**驗證**
- `tests/retention.py`（5 項）：monitor 清除與時間軸起點、每小時一次與 0 不清除、缺陷分批清除、只刪舊的已結案案件、設定檢查。

## 拆批與重工

**新增**
- MES `POST /lots/{id}/split`：指定片號移到子批，子批沿用路線、站點與 hold，記錄母批；母批至少留一片。
- MES `POST /lots/{id}/rework`：HELD 批次退回目前站或已完成的站，解除 hold、重工次數加一。
- 批次快照新增 `parentLotId`、`reworkCount`；履歷新增 SPLIT／SPLIT_FROM／REWORK；schema 升到版本 2，版本 1 自動升級。
- monitor 指令 `split`（拆出異常片號成 `{lotId}.H{n}`）與 `rework`（整批回本站重跑），需要工程師角色；畫面加兩個按鈕。

**設計考量**
- 只新增端點，既有建立、過站、hold、release 的行為不變。
- 子批沿用 hold：拆出的是異常片，不能因為拆批就被放行；母批 release 不影響子批。
- monitor 在 MES 成功後才改本地狀態；拆批回應遺失時，以子批的母批與片號核對是否為同一次操作。
- EAP 模式暫不支援：片號在實體機台上，需要搬運與機台端配合。

**驗證**
- `tests/mes_workflow.py` 新增拆批與重工 2 項、`tests/persistence_mes.py` 新增版本 1 升級 1 項（對 Java MES）。
- `tests/lot_disposition.py`（5 項）：拆批後其餘片號完成、回應遺失後重送、重工後重跑完成、前置條件、無片號異常不可拆。
- `tests/demo_scenario.py --scenario split|rework` 在公開展示容器（模擬器＋Java MES）通過。

## 已知限制

- MES 生產履歷不自動刪除，封存方式尚未定義；只支援單機。
- 人工操作以 SSO sub 記錄，角色只分操作員與工程師兩級，由部署設定指定。
- 拆批與重工只在內建模擬器模式可從監控操作；未支援合批，MES 寫入沒有冪等鍵。
- 機台、sensor 與量測全部是模擬資料，尚未接真實機台介面。
