# MES API（demo v1）

服務監聽 8081。所有回應為 UTF-8 JSON；寫入請求使用
`application/x-www-form-urlencoded`，可用 curl `--data-urlencode`。
使用 SQLite 持久化批次與履歷，重啟後保留；除 health 外需 `Authorization: Bearer <MES_SERVICE_TOKEN>`，僅供內部展示。
`actor` 是展示用操作人員標記，並非經驗證的身分。

## 識別與限制

- lotId、waferIds 中每個片號及 route 中每個站號：1–64 個 ASCII 字元，
  開頭為英文字母或數字，其後允許字母、數字、`.`、`_`、`-`。
- waferIds 與 route 是逗號分隔清單，不可空白、重複或帶空項。
  批次最多 100 片、路線最多 50 站；同一片號在同一資料庫內不可屬於不同批次。
- actor 必填，去除首尾空白後記錄，輸入最多 128 字元。
- hold／release／split／rework 的 reason 必填、最多 512 字元；不接受控制字元。
- 請求本文最多 64 KiB，拒絕未知或重複欄位。

## 端點

| 方法與路徑 | 欄位 | 成功 |
| --- | --- | --- |
| `GET /health` | 無 | 200，`{"service":"mes","status":"up"}` |
| `POST /lots` | lotId、waferIds、route、actor | 201，批次快照；Location 指向新批次 |
| `GET /lots` | query：limit（預設 50，1–100）、offset（預設 0） | 200，lots 摘要清單、total、limit、offset；不含 history／historyTruncated |
| `GET /lots/{lotId}` | 無 | 200，批次快照，含最近 100 筆履歷 |
| `GET /lots/{lotId}/history` | query：limit（預設 100，1–100）、offset（預設 0） | 200，history、total、limit、offset；按 sequence 遞增分頁 |
| `POST /lots/{lotId}/pass` | stationId、actor | 200，過站後的批次快照 |
| `POST /lots/{lotId}/hold` | reason、actor | 200，暫停後的批次快照 |
| `POST /lots/{lotId}/release` | reason、actor | 200，恢復後的批次快照 |
| `POST /lots/{lotId}/split` | childLotId、waferIds、reason、actor | 201，子批快照；Location 指向子批 |
| `POST /lots/{lotId}/rework` | stationId、reason、actor | 200，重工後的批次快照 |

路線由建立批次時明確指定，例如 `ARRAY-01,ARRAY-02` 是**測試站號**。
一次 pass 表示整批所有片號共同完成一站；片號要分開處理時先拆批。尚未支援合批、設備派工或 track-in。

## 拆批與重工

- **split**：把母批的指定片號移到新子批。子批沿用路線、目前站點、hold 狀態與原因，`parentLotId` 指向母批；
  之後兩批各自過站、hold、release。未完成的批次（ACTIVE 或 HELD）才能拆，母批至少留一片。
  母批記 `SPLIT`、子批記 `SPLIT_FROM`，reason 附上對方批號與片號，兩筆履歷與片號移動在同一個交易完成。
- **rework**：只接受 HELD 批次（重工是異常處置的一種）。stationId 須在路線上，且為目前站或已完成的站；
  成功後 nextStation 回到該站、解除 hold、`reworkCount` 加 1，記 `REWORK`。之後照常依序過站。
- 兩者都未實作冪等鍵：回應遺失時先 GET 核對，split 重送同一個 childLotId 會回 409 lot_exists。

## 狀態與一致性

- 建立後為 `ACTIVE`，`nextStation` 指向第一站，`completedStations` 為 0。
- pass 必須指定目前 nextStation；成功後完成數加 1，指向下一站。
- hold 將未完成批次改為 `HELD`，保留下一站，記錄 holdReason。
- HELD 的 pass 一律回 409；release 改回 ACTIVE，清空 holdReason，保留下一站。
- 完成最後一站後為 `COMPLETED`，nextStation 為 null；不可再 pass 或 hold。
- 重複 hold、未 hold 時 release、跳站、重複批次與片號都回 409。
- 每次成功變更附加 history，含 sequence、type、actor、reason、stationId、at（UTC ISO 8601）。
  type 為 CREATE／PASS／HOLD／RELEASE／SPLIT／SPLIT_FROM／REWORK。失敗請求不改變批次或成功操作履歷。
- 建立批次、片號占用與狀態變更以 SQLite 交易與檔案鎖原子處理；並行 hold 和 pass 以實際取得鎖的順序執行。
  同站並行 pass 僅一個可成功。單一程序以同步鎖保護 JDBC 連線；不同程序以 SQLite 寫入鎖序列化，同機本機檔案適用，不支援跨主機共用 WAL 資料庫。
- 未實作冪等鍵；客戶端在寫入逾時後應先 GET 核對狀態，不盲目重試。
- 資料庫 schema 版本 2（加入 parent_id、rework_count）；版本 1 的資料庫啟動時自動升級並保留既有批次，未知版本拒絕啟動。

## 批次快照

```json
{
  "lotId": "DEMO-001",
  "waferIds": ["DEMO-001-01", "DEMO-001-02"],
  "route": ["ARRAY-01", "ARRAY-02"],
  "status": "ACTIVE",
  "completedStations": 0,
  "nextStation": "ARRAY-01",
  "holdReason": null,
  "parentLotId": null,
  "reworkCount": 0,
  "historyTotal": 1,
  "historyTruncated": false,
  "history": [
    {"sequence": 1, "type": "CREATE", "actor": "demo-operator", "reason": "", "stationId": "", "at": "2026-11-03T00:00:00Z"}
  ]
}
```

## 錯誤

本文為 `{"error":"代碼","message":"說明"}`，內部錯誤僅含 error。

| HTTP | error |
| --- | --- |
| 400 | invalid_request |
| 404 | not_found、lot_not_found |
| 405 | method_not_allowed（含 Allow header） |
| 409 | lot_exists、wafer_exists、wrong_station、lot_held、lot_completed、already_held、not_held、wafer_not_in_lot、split_all_wafers、station_not_in_route、station_not_reached |
| 413 | body_too_large |
| 415 | unsupported_media_type |
| 500 | internal_error、storage_error |
| 503 | storage_busy（資料庫忙碌超過 5 秒；先查狀態再決定是否重試） |

快照的 history 最多包含最近 100 筆，按 sequence 遞增排列，historyTotal 為全部履歷筆數，
historyTruncated 表示有較舊履歷未包含。完整履歷以 history 端點逐頁取得。
分頁 offset 允許 0–999999999，未知／重複 query 欄位回 400。
清單按建立順序回傳；沒有刪除功能，因此既有資料不會因重啟消失或自動清除。
目前未實作存量上限或權限控管；備份與磁碟空間管理見 [儲存說明](../docs/storage.md)。

MES 不接受 SSO cookie。監控後端以服務 token 呼叫，人工 release 身分由已驗證 session 的 sub 填入。
