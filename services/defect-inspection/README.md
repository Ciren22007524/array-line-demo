# Defect inspection（缺陷檢查）

接收檢查站（S05）的片級缺陷結果，依面板判定 OK／NG，提供缺陷分布圖與批次統計。
所有座標、面板配置、缺陷種類與判定規則都是展示值，不是真實產品規格或 AOI 資料。

```
機台 S05 檢查 ──S6F11 CEID 500──▶ EAP ──MQTT INSPECTION──▶ monitor ──POST /inspections──▶ 缺陷檢查（:8086）
（模擬器模式由 monitor 內建的 simulator/inspection.py 產生相同結果）                              │
監控畫面 ◀──── GET /api/quality/... （monitor 同源轉呼叫，沿用登入／公開展示限制） ◀──────────┘
```

## 啟動

```bash
QUALITY_SERVICE_TOKEN=至少32字元的內部token python3 services/defect-inspection/defects_server.py --database data/defects.sqlite
```

monitor 設定 `DEFECT_INSPECTION_URL=http://127.0.0.1:8086` 與相同的 `QUALITY_SERVICE_TOKEN` 後才會轉送；
沒設定時 monitor 照常運作，只是畫面不顯示缺陷檢查區塊。`compose.demo.yaml` 與公開展示容器已預設啟用。

## 基板與判定（展示規則）

- 基板 1500 × 1850 mm，原點在左下角；2 欄 × 3 列共 6 片面板（P1 左下、P6 右上），面板之間是切割道。
- 缺陷種類：PARTICLE、MURA、OPEN、SHORT；座標 mm、尺寸 µm，皆為整數。
- 面板 NG 條件：有 OPEN 或 SHORT；PARTICLE ≥ 50 µm；同一面板 MURA 達 3 顆。落在切割道的缺陷不影響面板。
- 面板良率 = OK 面板數 ÷ 面板總數。同一片重測時以最新一筆為準。

機台只回報「看到什麼」（座標、種類、尺寸），判定放在缺陷檢查服務：調整判定規則不必改機台或 EAP，
與「FDC 不放在 EAP」是同一個原則。

## 可靠性

- monitor 收到檢查結果時，先和產線狀態同一個 SQLite 交易寫進 outbox，再由背景週期送出（store-and-forward）。
  服務離線或 monitor 重啟都不會遺失；恢復後依序補送，失敗時 1、2、4… 秒（上限 30 秒）退避。
- `inspectionId` 是冪等鍵：EAP 模式用事件的 `eventId`，重送同一筆回 200；同一個 id 內容不同回 409。
- 服務回 4xx（內容被拒絕）時，monitor 記錄 `QUALITY_REJECTED` 事件後丟棄該筆，不阻塞後面的訊息。

API 見 [品質服務 API](../../contracts/quality-api.md)；測試見 `tests/defect_inspection.py`。

保留期限：`DEFECT_RETENTION_DAYS`（預設 90 天，0 為永久保留）到期的檢查紀錄每小時清除一次，見 [儲存](../../docs/storage.md)。
