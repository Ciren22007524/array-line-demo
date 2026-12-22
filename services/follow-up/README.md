# Follow-up（放行後追蹤）

批次 release 之後不代表問題結束。追蹤服務為每個放行的批次建立案件，向 MES、缺陷檢查與統計分析收集證據，
背景每 10 秒更新一次；放行後缺陷超出管制界限時，要求工程師再次複判。也會找出「從未 hold、但缺陷超出管制界限」
的批次，主動建立品質案件。

```
monitor ──release 成功（outbox）──▶ 放行後追蹤 :8088 ──讀取──▶ MES · 缺陷檢查 · 統計分析
   ▲                                     │
   └──── 畫面 /api/follow-up/... ◀───────┘──再次 hold／release（人工決定）──▶ MES
```

## 案件狀態

| 狀態 | 意義 | 下一步 |
| --- | --- | --- |
| OPEN | monitor 在 MES 確認 release 後建立 | 背景檢查後轉 MONITORING |
| MONITORING | 追蹤中，持續更新證據 | 超出管制界限 → REVIEW_REQUESTED；人工確認 → CLOSED |
| REVIEW_REQUESTED | 放行後缺陷超出管制界限，或未 hold 批次的品質異常 | 人工確認放行、或再次 hold |
| HELD | 人工決定再次 hold，MES 已 hold | 人工 release → CLOSED |
| ESCALATED | 要再次 hold 時批次已完工，MES 不可 hold | 結論 QUARANTINE_RECOMMENDED，需線下隔離處理 |
| CLOSED | 結論 ACCEPTED 或 RELEASED_AFTER_REVIEW | — |

## 證據

每個案件保存最近一次收集的證據與完整處理紀錄：

- **觸發原因**：FDC 異常清單（代碼、訊息、片號、時間）、hold 與 release 原因。
- **MES**：批次狀態與 CREATE／HOLD／RELEASE 履歷。
- **缺陷檢查**：片數、缺陷數、面板良率、各片 NG 面板數。
- **統計分析**：以其他批次為基準的管制圖判讀。

單一來源無法連線只記在 `evidence.errors`，不影響其他證據，下次背景檢查再補。

## 設計考量

- **案件由 monitor 經 outbox 建立**：release 成功與「要建立案件」寫在同一個交易，追蹤服務暫時離線也不會漏掉；
  `caseId` 是冪等鍵，重送不會產生重複案件。
- **人工決定才寫 MES**：背景檢查只會把案件轉成「待再次複判」，不會自動 hold。再次 hold 與 release 都由登入者
  在畫面上決定，actor 取自登入身分，不採用前端送來的值。
- **只解除自己造成的 hold**：只有本服務 hold 的案件（HELD）可以由此 release；MES 已在 hold 時拒絕，避免和 FDC 的複判流程互相覆蓋。
- 已完工批次 MES 無法 hold，案件轉 ESCALATED 並保留建議，而不是假裝處理完成。

## 啟動

```bash
QUALITY_SERVICE_TOKEN=… MES_SERVICE_TOKEN=… python3 services/follow-up/followup_server.py \
  --database data/follow-up.sqlite --defects-url http://127.0.0.1:8086 \
  --analytics-url http://127.0.0.1:8087 --mes-url http://127.0.0.1:8081
```

monitor 設定 `FOLLOW_UP_URL=http://127.0.0.1:8088` 後畫面顯示「放行後追蹤」區塊。`compose.demo.yaml` 與公開展示容器已預設啟用。

API 見 [品質服務 API](../../contracts/quality-api.md)；測試見 `tests/follow_up.py`。

保留期限：`FOLLOW_UP_RETENTION_DAYS`（預設 180 天，0 為永久保留）到期的已結案案件每小時清除一次，見 [儲存](../../docs/storage.md)。
