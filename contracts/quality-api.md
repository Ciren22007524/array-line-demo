# 品質服務 API（demo v1）

品質服務是 monitor 之後的內部服務（缺陷檢查、統計分析），彼此與 monitor 之間以 JSON over HTTP 呼叫。所有資料都是展示用的模擬值。

- 除 `GET /health` 外都需要 `Authorization: Bearer <QUALITY_SERVICE_TOKEN>`（至少 32 字元，三個服務共用）。
- POST 只接受 `application/json`，本文上限 256 KiB；未知欄位回 400。
- 識別碼（lotId、waferId、inspectionId、equipmentId）：1–64 個 ASCII 字元，開頭為英數字，其後可含 `.`、`_`、`-`。
- 錯誤本文為 `{"error":"代碼","message":"說明"}`：400 invalid_request、401 unauthorized、404 not_found、
  409 衝突（各端點列出）、413 body_too_large、415 unsupported_media_type、503 upstream_unavailable。
- 監控畫面不直接呼叫品質服務，而是經 monitor 的同源 `GET /api/quality/...` 轉呼叫，沿用 SSO 或公開展示的限制。

## 缺陷檢查（:8086）

| 方法與路徑 | 說明 |
| --- | --- |
| `GET /health` | `{"service":"defect-inspection","status":"up"}` |
| `POST /inspections` | 新增檢查結果；201 新增、200 重送相同內容（冪等）；409 `inspection_conflict`（同 id 內容不同）、`wafer_in_other_lot` |
| `GET /inspections` | query：limit（1–500，預設 50）、offset；每片最新一筆的摘要，新到舊 |
| `GET /wafers/{waferId}` | 該片最新一筆：缺陷清單（含所在面板）、6 片面板判定與 NG 原因；404 `wafer_not_found` |
| `GET /lots/{lotId}` | 批次內每片摘要、缺陷種類與面板位置分布、面板良率（無資料時為 null） |
| `GET /layout` | 基板尺寸與面板配置 |

`POST /inspections` 本文：

```json
{
  "inspectionId": "3f2a…",
  "equipmentId": "ARRAY-DEMO-01",
  "lotId": "SIM-1222-45ac070b",
  "waferId": "SIM-1222-45ac070b-01",
  "inspectedAt": "2026-12-22T05:40:01.25Z",
  "defects": [{"x": 412, "y": 1288, "type": "PARTICLE", "sizeUm": 63}]
}
```

- x：0–1500、y：0–1850（mm，原點左下）；sizeUm：0–1000；type：PARTICLE／MURA／OPEN／SHORT；每筆最多 500 顆。

片摘要（`GET /inspections`、`GET /lots/{lotId}` 的 wafers）：

```json
{"inspectionId": "…", "lotId": "…", "waferId": "…", "equipmentId": "…", "inspectedAt": "…", "receivedAt": "…",
 "defectCount": 3, "byType": {"PARTICLE": 2, "OPEN": 1}, "byPanel": {"P1": 1, "P2": 0, …}, "goodPanels": 5, "ngPanels": 1, "panelYield": 0.8333}
```

`GET /wafers/{waferId}` 另含 `defects`（每筆加上 `panel`，切割道為 null）與 `panels`
（id、x、y、width、height、defects、judgement OK／NG、reasons）。

## 統計分析（:8087）

只讀取缺陷檢查服務與 MES，不保存資料；結果快取 5 秒。

| 方法與路徑 | 說明 |
| --- | --- |
| `GET /health` | `{"service":"analytics","status":"up"}` |
| `GET /summary` | query：lotId（選填，管制界限排除此批）；整體良率、Pareto、c 管制圖、面板位置分布、近期批次、hold 統計 |
| `GET /lots/{lotId}` | 以其他批次為基準評估此批：status、limits、violations、panelYield |

`GET /summary` 主要欄位：

```json
{
  "waferCount": 12, "defectCount": 85, "panelYield": 0.875,
  "pareto": {"total": 85, "rows": [{"type": "PARTICLE", "count": 79, "share": 0.9294, "cumulative": 0.9294}]},
  "cChart": {
    "points": [{"waferId": "…", "lotId": "…", "defectCount": 15, "inspectedAt": "…"}],
    "limits": {"center": 5.111, "ucl": 11.893, "lcl": 0.0, "baseline": 9, "excludedLot": "…"},
    "violations": [{"index": 3, "waferId": "…", "rule": "BEYOND_UCL"}]
  },
  "panelHeatmap": {"P1": 13, "P2": 2},
  "lots": [{"lotId": "…", "waferCount": 3, "defectCount": 39, "panelYield": 0.8333, "lastInspectedAt": "…"}],
  "holds": {"lots": 4, "heldLots": 2, "holdRate": 0.5, "holds": 2, "byCategory": {"MEASUREMENT": 1},
            "averageHoldSeconds": 41.5, "averageCycleSeconds": 36.0, "completedLots": 4},
  "mesError": null
}
```

- limits 在基準少於 5 片時為 null，violations 為空。rule：BEYOND_UCL、BELOW_LCL、RUN_ABOVE_CENTER、RUN_BELOW_CENTER。
- hold 原因分類：MEASUREMENT、DWELL、STALE、EQUIPMENT_ALARM、RECIPE、QUALITY、OTHER。
- `GET /lots/{lotId}` 的 status：IN_CONTROL、OUT_OF_CONTROL、INSUFFICIENT_BASELINE（其他批次少於 5 片）、NO_DATA。
