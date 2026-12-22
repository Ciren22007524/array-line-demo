# EAP 事件契約（MQTT）

EAP 把機台的 SECS 事件（S6F11）與警報（S5F1）轉成 JSON，發布到 MQTT；monitor 以 `EQUIPMENT_SOURCE=eap`
訂閱後推進產線狀態。所有機台、批號與數值都是展示資料。

## Topic

| Topic | QoS | retained | 內容 |
| --- | --- | --- | --- |
| `array/{equipmentId}/events` | 1 | 否 | 事件，一則訊息一筆 JSON |
| `array/{equipmentId}/status` | 1 | 是 | `{"state":"ONLINE"｜"OFFLINE","equipmentId":"…","epoch":"…"}` |

- EAP 連上 broker 時發布 `ONLINE`；正常結束時發布 `OFFLINE`；異常斷線時由 broker 依 Last Will 代發 `OFFLINE`。
- `status` 表示 EAP 程式是否在線；機台的 HSMS 連線狀態另以 `CONNECTION` 事件表示。
- broker 斷線期間，EAP 把事件暫存在記憶體佇列（上限 10000 筆，滿了丟最舊的），重連後依序補送。

## 事件格式

```json
{
  "eventId": "7f3c…",
  "epoch": "20261130T051747650Z-cbe24e9",
  "seq": 24,
  "equipmentId": "ARRAY-DEMO-01",
  "kind": "MEASUREMENT",
  "equipmentTime": "2026-11-30T05:12:08.36Z",
  "receivedAt": "2026-11-30T05:12:08.371Z",
  "lotId": "SIM-AUTO-0001",
  "waferId": "SIM-AUTO-0001-01",
  "value": 24.8,
  "unit": "°C",
  "secs": { "stream": 6, "function": 11, "ceid": 300 }
}
```

沒有值的欄位不輸出。

| 欄位 | 說明 |
| --- | --- |
| `eventId` | 每筆事件唯一，monitor 以此去重 |
| `epoch`、`seq` | 見下方「序號」 |
| `kind` | 見下表 |
| `equipmentTime` | 機台時間，取自報告中的 GEM Clock（SVID 1006）；HEARTBEAT、CONNECTION 沒有 |
| `receivedAt` | EAP 收到訊息的時間 |
| `lotId`、`waferId`、`sensorId`、`edge` | 批號、片號、sensor（S01–S06）、`ON`／`OFF` |
| `value`、`unit` | 量測值與單位 |
| `alid`、`alarmText` | 警報 ID 與名稱 |
| `processState`、`ppid` | 製程狀態（IDLE／READY／EXECUTING／PAUSED／ALARM）、配方 |
| `connected` | CONNECTION 事件：機台 HSMS 是否在線 |
| `defects` | INSPECTION 事件：`[{"x":412,"y":1288,"type":"PARTICLE","sizeUm":63}, …]`，座標 mm（原點左下）、尺寸 µm |
| `secs` | 來源 SECS 訊息；S6F11 另帶 CEID |

| kind | 來源 | 主要欄位 |
| --- | --- | --- |
| `SENSOR` | S6F11 CEID 100（ON）／101（OFF） | lotId、waferId、sensorId、edge |
| `MEASUREMENT` | S6F11 CEID 300（片子到 S04） | lotId、waferId、value、unit |
| `PROCESS_STARTED` | S6F11 CEID 200 | lotId、ppid |
| `PROCESS_COMPLETED` | S6F11 CEID 201（三片出料） | lotId |
| `PROCESS_STATE` | S6F11 CEID 400 | processState |
| `ALARM_SET`／`ALARM_CLEAR` | S5F1（ALCD bit 8） | alid、alarmText |
| `HEARTBEAT` | 每次 S1F1／S1F2 成功 | — |
| `CONNECTION` | EAP 完成交握／連線中斷 | connected，上線時另帶 lotId、ppid、processState |
| `INSPECTION` | S6F11 CEID 500（片子到 S05 檢查站） | lotId、waferId、defects |
| `RMS_CHECK` | START 前的配方檢查（S7F19＋S7F5） | lotId、ppid、ok、reason |
| `RECIPE` | RMS 配方管理動作 | ppid、action（UPLOADED、APPROVED、DOWNLOADED）、recipeVersion、sha256、actor、reason |

量測**超限**不是機台警報：機台只回報量測值，由 monitor 的 FDC 規則判定 `MEASUREMENT_LIMIT`。

## 序號（epoch＋seq）

- EAP 每次啟動產生新的 `epoch`，`seq` 從 1 開始、在同一個 epoch 內單調遞增。
- monitor 處理規則：
  - 已處理過的 `eventId`：記錄 `EAP_REJECTED`（duplicate）並忽略。
  - 同一個 epoch 內 `seq` 小於等於上一筆：記錄 `EAP_REJECTED`（seq_regressed）並忽略。
  - `seq` 跳號：記錄 `EAP_SEQ_GAP`，事件照常套用。
  - `epoch` 改變：記錄 `EAP_RESTARTED`，從新的 epoch 重新計算。
- 選擇 epoch 而非持久化 seq：EAP 不需要保存磁碟狀態，monitor 也能明確知道 EAP 重新啟動過。

## monitor 的套用方式

| 事件 | monitor 行為 |
| --- | --- |
| SENSOR | ON → 該 sensor 位置；OFF → 站間搬送；S06 OFF → 出料 |
| MEASUREMENT | 記錄量測並用既有 FDC 門檻判斷，超限產生 `MEASUREMENT_LIMIT` 並要求 MES hold |
| ALARM_SET | 產生 `EQUIPMENT_ALARM` 並要求 MES hold |
| RMS_CHECK ok=false | 產生 `RECIPE_MISMATCH` 並要求 MES hold |
| INSPECTION | 記錄 `INSPECTION`（缺陷數與種類），完整清單經 outbox 轉送缺陷檢查服務，以 `eventId` 作冪等鍵；不會 hold |
| HEARTBEAT | 更新 lastSeen；停止超過門檻即 `SENSOR_STALE` |
| CONNECTION false、status OFFLINE | 標示斷線，不推測位置；心跳逾時後依既有規則 hold |
| 其他批號的事件 | 不套用到畫面上的批次 |

FDC 要求 hold 時，monitor 同時呼叫 EAP 的 PAUSE 暫停機台；人工 release 後按開始送 RESUME（第一次開工則為 START）。
HCACK 5（已在目標狀態）視為完成，其他非 0 的 HCACK 讓 monitor 的指令回 409 並把原因顯示在畫面上。

全部出料後，若沒有待複判異常且 MES 不在 hold，monitor 才要求 MES 完成批次；機台在 hold 期間跑完時，
等人工 release 完成後再完成。
