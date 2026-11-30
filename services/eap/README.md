# EAP 與模擬機台（C# ／ HSMS ／ SECS-II）

本目錄是產線的機台通訊層：

- `Equipment.Simulator`：模擬曝光機 `ARRAY-DEMO-01`，HSMS **Passive**（預設 `0.0.0.0:5000`、DeviceId 0）。
- `Eap.Host`：EAP，HSMS **Active**，連線到機台、建立 GEM 通訊、要求 Online、讀取狀態變數並維持心跳。
- `Eap.Contracts`：兩端共用的 SVID／狀態常數與結構化 SML 日誌。

使用 .NET 10（LTS）與 [secs4net](https://github.com/mkjeff/secs4net) 3.1.0（MIT）。所有機台名稱與數值都是展示資料。

## 執行

需求：.NET 10 SDK。兩個終端機分別執行：

```sh
cd services/eap
dotnet run --project src/Equipment.Simulator -- --port 5000
```

```sh
cd services/eap
dotnet run --project src/Eap.Host -- --host 127.0.0.1 --port 5000
```

EAP 日誌（一行一筆 JSON）會依序出現 S1F13／S1F14、S1F17／S1F18、S1F3／S1F4，之後每 2 秒一組 S1F1／S1F2。
停掉模擬機台，EAP 會記錄斷線並以 1、2、4… 秒（上限 30 秒）重試；機台重新啟動後自動重新交握。

可調整參數：`--heartbeat-seconds`、`--reconnect-max-seconds`；機台端 `--bind`。

## 測試

```sh
cd services/eap
dotnet test
```

| 測試 | 內容 |
| --- | --- |
| `LineRunParityTests` | C# 片子移動規則與 `simulator/equipment.py` 逐 tick 對照（正常、卡片、卡片後解除） |
| `EquipmentHandlerTests` | S1F3 全部／指定 SVID、未知 SVID 回零長度、S1F17 重複要求、未建立通訊回 SxF0、S9F3／S9F5 的 MHEAD |
| `HsmsIntegrationTests` | 同一 process 內起真實 TCP 的 Passive／Active：完整交握與心跳、未知訊息收到 S9F5／S9F3、機台重啟後自動重連並重新交握、指數退避、T3 逾時 |

對照資料由 Python 產生；修改 `equipment.py` 後執行 `python3 scripts/export_equipment_trace.py` 更新，
CI 以 `--check` 確認兩邊一致。

## 狀態變數（SVID）

| SVID | 名稱 | 格式 | 值 |
| --- | --- | --- | --- |
| 1001 | ControlState | U1 | 1 = EQUIPMENT OFF-LINE、5 = ON-LINE REMOTE（GEM 編號） |
| 1002 | ProcessState | U1 | 0 IDLE、1 READY、2 EXECUTING、3 PAUSED、4 ALARM（本專案定義） |
| 1003 | CurrentPPID | A | 目前配方名稱 |
| 1004 | StageTemperature | F4 | 展示用載台溫度（°C） |
| 1005 | LotId | A | 目前批號 |

## 訊息

| 訊息 | 方向 | 用途 | 機台回應 |
| --- | --- | --- | --- |
| S1F13／S1F14 | EAP → 機台 | 建立 GEM 通訊 | COMMACK=0，附 MDLN、SOFTREV |
| S1F17／S1F18 | EAP → 機台 | 要求 Online（Remote） | ONLACK=0；已 Online 時為 2 |
| S1F3／S1F4 | EAP → 機台 | 讀取狀態變數 | 空清單回全部 SVID；未知 SVID 回零長度項目 |
| S1F1／S1F2 | EAP → 機台 | 應用層心跳 | MDLN、SOFTREV |
| SxF0 | 機台 → EAP | 尚未 S1F13 就送其他訊息 | 中止該交易 |
| S9F3／S9F5 | 機台 → EAP | 不支援的 stream／function | 帶回原訊息 10 bytes 標頭（MHEAD） |

SML 範例（取自 EAP 日誌）：

```text
EstablishCommunicationsRequest:'S1F13'W
    <L [0]
    >
.
'S1F14'
    <L [2]
        <B [1] 0x00>
        <L [2]
            <A [15] 'ARRAY-DEMO-EXPO'>
            <A [5] '1.0.0'>
        >
    >
.
SelectedEquipmentStatusRequest:'S1F3'W
    <L [0]
    >
.
'S1F4'
    <L [5]
        <U1 [1] 5>
        <U1 [1] 0>
        <A [0] ''>
        <F4 [1] 23.5>
        <A [0] ''>
    >
.
```

## 連線設計

```mermaid
stateDiagram-v2
  [*] --> Connecting
  Connecting --> Selected: TCP 連上＋HSMS Select
  Connecting --> Backoff: 連線失敗／逾時
  Selected --> Online: S1F13 → S1F17 → S1F3 成功
  Selected --> Backoff: 交握失敗（T3、SxF0、COMMACK≠0）
  Online --> Online: 每 2 秒 S1F1；HSMS Linktest
  Online --> Backoff: 斷線、連續 3 次心跳失敗
  Backoff --> Connecting: 等待 1、2、4… 秒（上限 30 秒）
```

- **整條連線重建**：任何失敗都丟棄整個 HSMS 連線物件，等待後重新建立，再從 S1F13 開始完整交握。
  secs4net 連線失敗時只透過 logger 回報並自行等待固定的 T5，因此重試時間由 `EquipmentLink` 自己控制，T5 設得很長不使用。
- **兩層心跳**：HSMS Linktest 確認 TCP／HSMS 連線；S1F1 確認機台應用程式仍在回應。
- **機台端**：斷線就回到「未建立通訊」，EAP 重連後必須重新送 S1F13；Control State 維持，因此第二次 S1F17 回 ONLACK=2。
- **日誌**：每則訊息記錄方向、SxFy、SystemBytes 與 SML；回覆以相同 SystemBytes 對應送出時間算出 `elapsedMs`。
  T3 逾時記為 `secs.t3_timeout`，SxF0／S9Fx 記為 `secs.transaction_failed`。

## 限制

- 只實作 HSMS-SS（單一 session），不支援 SECS-I（RS-232）。
- 目前只有 Stream 1；事件報告（S2F33／S2F35／S2F37、S6F11）、警報（S5F1）、遠端指令（S2F41）與配方（S7）在後續版本加入。
- 未實作 E40、E87、E90、E94 等 GEM300 標準。
