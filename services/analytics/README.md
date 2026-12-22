# Analytics（統計分析）

結合缺陷檢查結果與 MES 履歷，提供良率、缺陷 Pareto、c 管制圖與 hold 統計。服務本身不保存資料，
每次向缺陷檢查服務（`GET /inspections`）與 MES（`GET /lots`、`GET /lots/{lotId}`）取資料後計算，結果快取 5 秒。

```
缺陷檢查 :8086 ──┐
                 ├──▶ 統計分析 :8087 ──▶ monitor（同源 /api/analytics/...）──▶ 監控畫面
MES :8081 ───────┘
```

## 啟動

```bash
QUALITY_SERVICE_TOKEN=… MES_SERVICE_TOKEN=… python3 services/analytics/analytics_server.py \
  --defects-url http://127.0.0.1:8086 --mes-url http://127.0.0.1:8081
```

monitor 設定 `ANALYTICS_URL=http://127.0.0.1:8087` 後畫面顯示「統計分析」區塊。`compose.demo.yaml` 與公開展示容器已預設啟用。

## 計算方式

| 項目 | 方法 |
| --- | --- |
| 面板良率 | OK 面板數 ÷ 面板總數，取每片最新一筆檢查結果 |
| 缺陷 Pareto | 依缺陷種類計數由大到小排序，附累計百分比 |
| c 管制圖 | 每片缺陷數，最近 50 片依檢查時間排列；CL = c̄、UCL／LCL = c̄ ± 3√c̄（LCL 不小於 0），至少 5 片才計算 |
| 判讀規則 | 超出 UCL／低於 LCL（Western Electric 規則 1）；連續 8 點在中心線同一側（規則 4） |
| 批次評估 | 以「其他批次」計算界限再判讀指定批次：IN_CONTROL、OUT_OF_CONTROL、INSUFFICIENT_BASELINE、NO_DATA |
| 面板位置 | 各面板位置累計缺陷數，看缺陷是否集中在基板某一區 |
| Hold 統計 | 由 MES 履歷計算曾 hold 的批次比例、HOLD → RELEASE 平均時間、CREATE → 完工平均時間；hold 原因依文字分類 |

**為什麼評估某批時要排除該批**：管制界限應該來自正常狀態的基準資料。若把異常批次一起算進界限，
平均值與 UCL 會被撐大，異常點反而落在界限內。畫面的管制圖也以同一個基準（排除正在檢視的批次）計算，
圖上的判讀和批次評估結果一致。

## 可靠性

- MES 無法連線時，品質統計照常回傳，`holds` 為 null 並附 `mesError`；缺陷檢查服務無法連線時回 503。
- 只讀取，不呼叫任何寫入 API；不保存資料，重啟不影響結果。

API 見 [品質服務 API](../../contracts/quality-api.md)；測試見 `tests/quality_analytics.py`。
