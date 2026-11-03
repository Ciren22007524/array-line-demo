# MES API（demo v1）

服務監聽 8081。所有回應為 UTF-8 JSON；寫入請求使用
`application/x-www-form-urlencoded`，可用 curl `--data-urlencode`。
無外部套件、資料庫或身分驗證，僅供可信任環境展示，資料在服務重啟後清空。
`actor` 是展示用操作人員標記，並非經驗證的身分。

## 識別與限制

- lotId、waferIds 中每個片號及 route 中每個站號：1–64 個 ASCII 字元，
  開頭為英文字母或數字，其後允許字母、數字、`.`、`_`、`-`。
- waferIds 與 route 是逗號分隔清單，不可空白、重複或帶空項。
  批次最多 100 片、路線最多 50 站；同一片號在服務生命週期內不可屬於不同批次。
- actor 必填，去除首尾空白後記錄，輸入最多 128 字元。
- hold／release 的 reason 必填、最多 512 字元；不接受控制字元。
- 請求本文最多 64 KiB，拒絕未知或重複欄位。

## 端點

| 方法與路徑 | 欄位 | 成功 |
| --- | --- | --- |
| `GET /health` | 無 | 200，`{"service":"mes","status":"up"}` |
| `POST /lots` | lotId、waferIds、route、actor | 201，批次快照；Location 指向新批次 |
| `GET /lots` | 無 | 200，`{"lots":[批次快照…]}` |
| `GET /lots/{lotId}` | 無 | 200，批次快照 |
| `POST /lots/{lotId}/pass` | stationId、actor | 200，過站後的批次快照 |
| `POST /lots/{lotId}/hold` | reason、actor | 200，暫停後的批次快照 |
| `POST /lots/{lotId}/release` | reason、actor | 200，恢復後的批次快照 |

路線由建立批次時明確指定，例如 `ARRAY-01,ARRAY-02` 是**測試站號**。
一次 pass 表示整批所有片號共同完成一站；尚未支援片級拆批、重工、設備派工或 track-in。

## 狀態與一致性

- 建立後為 `ACTIVE`，`nextStation` 指向第一站，`completedStations` 為 0。
- pass 必須指定目前 nextStation；成功後完成數加 1，指向下一站。
- hold 將未完成批次改為 `HELD`，保留下一站，記錄 holdReason。
- HELD 的 pass 一律回 409；release 改回 ACTIVE，清空 holdReason，保留下一站。
- 完成最後一站後為 `COMPLETED`，nextStation 為 null；不可再 pass 或 hold。
- 重複 hold、未 hold 時 release、跳站、重複批次與片號都回 409。
- 每次成功變更附加 history，含 sequence、type、actor、reason、stationId、at（UTC ISO 8601）。
  type 為 CREATE／PASS／HOLD／RELEASE。失敗請求不改變批次或成功操作履歷。
- 建立批次、片號占用與狀態變更以單一鎖原子處理；並行 hold 和 pass 以實際取得鎖的順序執行。
  同站並行 pass 僅一個可成功。此保證限單一 MES 程序，不適用多副本。
- 未實作冪等鍵；客戶端在寫入逾時後應先 GET 核對狀態，不盲目重試。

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
| 409 | lot_exists、wafer_exists、wrong_station、lot_held、lot_completed、already_held、not_held |
| 413 | body_too_large |
| 415 | unsupported_media_type |
| 500 | internal_error |

目前沒有持久化、分頁、存量上限或權限控管；長時間展示需重啟服務清空資料。
