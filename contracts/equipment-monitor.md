# 流片監控與 FDC 展示契約

資料來源有兩種：預設 `EQUIPMENT_SOURCE=simulator` 為內建軟體模擬；`EQUIPMENT_SOURCE=eap` 改由 C# 模擬機台經 SECS/GEM 與 EAP 送來的事件推進（見 [EAP 事件契約](eap-events.md)）。兩者都不接 PLC、OPC UA 或真實 sensor。
位置、片號與 24–38°C 溫度均為展示資料；不得視為真實製程門檻。

## Sensor 與位置

設備 `ARRAY-DEMO-01` 使用固定順序的六個 presence sensor：

| Sensor | 預設站位 | 行為 |
| --- | --- | --- |
| S01 | 入料 | 批次中的片號依槽位進料 |
| S02 | 搬送 | 搬送段 presence |
| S03 | 製程入口 | 卡片展示固定於此，保持 ON |
| S04 | 製程出口 | 每片產生一次展示溫度量測 |
| S05 | 檢查 | 檢查段 presence，未實作缺陷檢測 |
| S06 | 出料 | 離開後計為完成 |

`simulator/layout.json` 可設定六站的中文名稱與模組名稱；sensor ID 與順序必須維持
S01–S06。修改後需重新啟動（容器須重新建置）；既有批次保留建立當下的站位名稱。
增加站位數、機台分岔或多軸 robot 需要另定配置契約，不可僅改標籤代表完成硬體整合。

每兩秒模擬一個時間步：先 ON，再 OFF；OFF 到下一個 ON 之間顯示「移動中」，
不推算片子精確座標。片號由模擬器確定關聯，每個站位最多一片。
真實 presence sensor 通常只有布林值，不能自行辨識片號；未來接機需結合 carrier/slot、
進出片順序或設備追蹤事件，才能建立片號關聯。

## 異常與 MES

- 門檻：預設溫度 20–30°C（包含邊界），占用逾時 12 秒，心跳逾時 8 秒。
- 卡片：S03 持續 ON；運轉中的占用到達逾時秒數即觸發異常。
- 量測超限：S04 回報展示值 38°C；是否超限依當下設定判定。
- Sensor 斷線：停止移動與心跳；畫面立即將位置標示為最後已知位置，
  到達心跳逾時秒數後產生異常並要求 hold。
- 監控 HTTP 連線中斷：前端保留最後資料、明確標示未知狀態並停用控制。
  關閉瀏覽器不會停止後端模擬；僅前端斷線不代表機台已暫停。
- 每個異常先保存到監控 SQLite，再要求 MES 整批 hold；畫面分開呈現異常與 MES 實際狀態。
- MES 連線失敗會暫停模擬，保留同步目標；恢復後先 GET 核對再操作，
  已成功但回應遺失的 hold 不重複寫入履歷。
- 解除模擬故障不會清除異常或自動 release。
  需 MES 已確認 HELD、解除故障、填寫原因後人工 release，再按開始恢復流片。
- 不自動 release 外部操作造成的 MES hold；由原操作來源確認與放行。
- 全部三片出料後才將 MES 批次的 `DEMO-SENSOR` 站過站完成；片號不分開過站，要分開處理時先拆批。

## 拆批與重工

hold 的批次除了 release，還有兩種處置，都只在 MES 已確認 HELD、有待複判異常時可用：

- **拆批**：只拆出異常有對應片號的片子（例如 S04 超限那片；sensor 逾時沒有片號，不能拆）。
  MES 建立子批後，片號從產線移出、顯示「已拆批」，母批仍待複判，release 後其餘片號繼續。
  異常涵蓋整批時不能拆，請改用重工或 release。MES 回應遺失後重送，若子批的母批與片號相符就視為同一次拆批。
- **重工**：故障解除後，MES 把批次退回 `DEMO-SENSOR` 重做並解除 hold；monitor 關閉異常、未拆出的片號回到入料匣，
  記錄 `reworkCount`，需手動重新開始。
- 兩者都直接呼叫 MES，MES 成功後才改本地狀態；失敗時本地狀態不變（回 409 並說明原因）。
  事件分別記 `LOT_SPLIT`、`LOT_REWORK`。
- EAP 模式暫不支援：片號在實體機台上，拆批或重工需要實際搬運與機台端的配合。
- 人工暫停期間不計占用逾時；再次開始時重開計時窗口。斷線心跳逾時仍生效。

## HTTP

正式來源為 `https://array.cirenjhong.com`，同源介面由本機 8082 經 TLS 代理提供；使用 Python 3 監控服務與 Authlib OIDC client。
MES 繼續由 Java 25 服務提供，不改變原有 API。

| 方法與路徑 | JSON body / 回應 |
| --- | --- |
| `GET /api/state` | mode、now、layout、settings、run、alarms、mes、quality、equipmentState、equipmentStates 與最近 80 筆 events |
| `GET /api/quality/layout`、`/api/quality/lots/{lotId}`、`/api/quality/wafers/{waferId}` | 轉呼叫缺陷檢查服務（見[品質服務 API](quality-api.md)）；未設定時 404 `quality_disabled`，服務離線 503 |
| `GET /api/analytics/summary?lotId=…`、`/api/analytics/lots/{lotId}` | 轉呼叫統計分析服務，規則同上 |
| `GET /api/recipes` | EAP 模式：轉呼叫 EAP `GET /recipes`（配方版本與機台現況）；模擬器模式 404 `recipes_unavailable`，EAP 離線 503 |
| `POST /api/recipes/{ppid}/upload`、`…/download`、`…/versions/{version}/approve` | 轉呼叫 EAP 配方操作；actor 由登入身分填入，不採用前端的值 |
| `GET /api/follow-up/cases`、`/api/follow-up/cases/{caseId}` | 轉呼叫放行後追蹤服務，規則同上 |
| `POST /api/follow-up/cases/{caseId}/notes`、`…/review` | body 只取 comment、decision；actor 一律由登入身分（公開展示為固定身分）填入。受 CSRF、Origin 與公開展示頻率限制保護 |
| `POST /api/commands/new` | `{}`；建立三片展示批次並同步 MES；未完成批次不可覆蓋 |
| `POST /api/commands/start` | `{}`；異常未處理或 MES 未確認 ACTIVE 時拒絕 |
| `POST /api/commands/pause` | `{}`；暫停位置步進，保持心跳 |
| `POST /api/commands/fault` | `{"type":"jam"}`；允許 jam、measurement、particle、disconnect、clear（EAP 模式另有 recipe-tamper） |
| `POST /api/commands/release` | `{"reason":"展示複判正常"}`；人工確認原因 1–512 字 |
| `POST /api/commands/split` | `{"reason":"隔離異常片"}`；把待複判異常對應的片號拆成子批 `{lotId}.H{n}`，子批在 MES 維持 hold |
| `POST /api/commands/rework` | `{"reason":"重新量測"}`；整批回 `DEMO-SENSOR` 重工，解除異常並回到入料匣，需手動重新開始 |
| `POST /api/commands/settings` | `{"lower":20,"upper":30,"dwellSeconds":12,"staleSeconds":8}` |

POST 只接受 `application/json`，body 上限 8 KiB；跨來源瀏覽器寫入回 403，
錯誤輸入回 400，未滿足狀態條件回 409。成功回傳當前 state。
`mes.error` 不為 null 表示操作已在監控端記錄，但 MES 尚未確認；不可當作 hold 已完成。
溫度必須是有限數字且 -100 ≤ lower < upper ≤ 200；timeout 為 4–300 秒。
運轉或待處理異常期間不可改門檻，避免藉此繞過異常。

`run.wafers[].position`：-1 待進料，0/2/4/6/8/10 為 S01–S06 ON，
1/3/5/7/9/11 為站間搬送，12 為出料完成。顯示位置時必須同時核對心跳新鮮度。
Sensor 事件帶 waferId、sensorId、edge（ON/OFF）與伺服器時間；事件 ID 由持久層遞增。
片子到 S05 時產生 `INSPECTION` 事件（waferId、defectCount、byType），`run.inspections` 記錄各片缺陷數；
完整缺陷清單經 outbox 轉送缺陷檢查服務。`quality.services` 列出已設定的品質服務，`quality.outbox` 為尚未送出的筆數。

## 設備狀態

依 SEMI E10 精神簡化的四種狀態（`services/fdc/equipment_state.py`），依序判斷：

| 狀態 | 條件 |
| --- | --- |
| `UNSCHEDULED_DOWN` | 通訊中斷、機台回報 ALARM、模擬器卡片故障 |
| `ENGINEERING` | 有待複判的 FDC 異常或 MES hold（設備正常，等工程師處置） |
| `PRODUCTIVE` | 批次加工中 |
| `STANDBY` | 其他 |

- `equipmentState`：`{state, reason, since}` 目前狀態與開始時間。
- `equipmentStates`：最近 60 分鐘的統計：`seconds`（各狀態秒數）、`availability`（1 − 非計畫停機 ÷ 觀察時間）、
  `utilization`（生產 ÷ 觀察時間）、`failures`（視窗內開始的停機次數）、`mtbfSeconds`（生產時間 ÷ 停機次數）、
  `mttrSeconds`（停機時間 ÷ 停機次數）、`segments`（時間軸片段，最多 200 段）。沒有停機時 MTBF／MTTR 為 null。
- 狀態或原因改變時寫入 monitor SQLite 的 `equipment_states` 表（與其他狀態同一交易），並記一筆 `EQUIPMENT_STATE` 事件。
此 API 不接受外部 sensor 回報；真實設備的事件序號、去重、亂序與時間校正需要後續 adapter。

## 保存與邊界

監控預設存於 `data/equipment.sqlite`，Compose 使用獨立 `monitor-data` volume；
MES 批次、狀態與履歷仍存於原有 MES 資料庫。兩者不直接共用 SQLite 檔案。
重啟後保留片號位置、異常、設定與待同步目標，模擬一律先暫停，由操作人員手動開始。
重新連上的模擬器會恢復心跳，不會自動移動片子。
事件依 `MONITOR_RETENTION_DAYS` 保留（預設 30 天，見 [儲存](../docs/storage.md)），畫面只讀最近 80 筆；匯出按鈕只匯出畫面目前取得的事件，並非完整備份。
監控資料庫同樣可用 SQLite backup API 備份。

同一監控資料庫只啟動一個監控程序。SSO 保護頁面與 API，寫入另驗 CSRF／Origin，MES 使用內部服務 token。
未提供工業安全連鎖或真實設備控制。

## 角色

| 角色 | 取得方式 | 可以做 |
| --- | --- | --- |
| `OPERATOR` | 登入即有 | 建立批次、開始、暫停、注入展示故障、追蹤案件註記、檢視全部資料 |
| `ENGINEER` | SSO sub 列在 `ENGINEER_SUBS` | 另可複判 release、拆批、重工、修改 FDC 門檻、配方上傳／核准／下載、追蹤案件的確認放行／再次 hold／解除 |

- 角色只在伺服器端判斷，不足時回 403 `forbidden_role`；`/api/auth/session` 回傳 `roles`，畫面據此停用按鈕。
- 角色來自部署設定而不是 SSO token：不需要修改認證服務，也不會因前端送來的欄位而提升權限。
- 展示模式（`DEMO_MODE`）與公開展示只有一個身分，同時具備兩種角色。
MES 與監控資料庫的備份需於服務停止時一併製作，以保留跨服務一致的展示狀態。
正式設備接入、門檻、位置拓樸、故障復歸與權限均需另行定案。

登入端點、cookie 與效期見 [後端 SSO](../docs/sso.md)。
