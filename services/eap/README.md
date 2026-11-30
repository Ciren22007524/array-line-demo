# EAP 與模擬機台（C# ／ HSMS ／ SECS-II）

本目錄是產線的機台通訊層：

- `Equipment.Simulator`：模擬曝光機 `ARRAY-DEMO-01`，HSMS **Passive**（預設 `0.0.0.0:5000`、DeviceId 0）。
- `Eap.Host`：EAP，HSMS **Active**，連線到機台、建立 GEM 通訊、要求 Online、讀取狀態變數、下載事件報告並維持心跳；
  把機台的 S6F11 事件與 S5F1 警報轉成 JSON 發布到 MQTT（格式見 [EAP 事件契約](../../contracts/eap-events.md)）。
- `Eap.Contracts`：兩端共用的 SVID／狀態常數與結構化 SML 日誌。

使用 .NET 10（LTS）、[secs4net](https://github.com/mkjeff/secs4net) 3.1.0（MIT）與 MQTTnet 5.2。所有機台名稱與數值都是展示資料。

分工：機台只做機台會做的事（片子移動、sensor、量測、自己的警報）；EAP 負責通訊與翻譯，不做 FDC 判斷；
量測是否超限由 monitor 的 FDC 規則決定。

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

### 事件與 MQTT

```sh
mosquitto -p 1883                                                            # 任一 MQTT broker
dotnet run --project src/Equipment.Simulator -- --port 5000 --auto-run       # 自動一批接一批流片
dotnet run --project src/Eap.Host -- --port 5000 --mqtt 127.0.0.1:1883
```

`--auto-run` 讓機台在 EAP 完成事件設定後自動開始展示批次（遠端開工指令 S2F41 在下一版加入）。
不指定 `--mqtt` 時，事件只寫進 EAP 日誌（`eap.event`）。monitor 端以
`EQUIPMENT_SOURCE=eap MQTT_BROKER=127.0.0.1:1883` 啟動即訂閱同一個 broker。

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
| `EventReportTests` | S2F33／F35／F37 設定與 E5 錯誤碼、停用事件不送、S5F3／F5、一批完整事件序列、量測故障不觸發警報、卡片警報設定與解除、EAP 轉換與格式檢查 |
| `MqttIntegrationTests` | 機台 ⇄ HSMS ⇄ EAP → MQTT broker（in-process）→ 訂閱端：事件順序、epoch／seq、retained status、警報、正常結束的 OFFLINE |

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

## 事件與警報 ID

| CEID | 事件 | 報告（RPTID → VID） |
| --- | --- | --- |
| 100 | WaferArrived（sensor ON） | 10 → Clock、LotId、WaferId、SensorId |
| 101 | WaferDeparted（sensor OFF） | 10 |
| 200 | ProcessStarted | 20 → Clock、LotId、CurrentPPID |
| 201 | ProcessCompleted（三片出料） | 21 → Clock、LotId |
| 300 | MeasurementCollected（片子到 S04） | 30 → Clock、LotId、WaferId、Value、Unit |
| 400 | ProcessStateChanged | 40 → Clock、ProcessState |

事件資料變數：2001 WaferId（A）、2002 SensorId（A）、2003 MeasurementValue（F4）、2004 MeasurementUnit（A）；
狀態變數另有 1006 Clock（A，`YYYYMMDDhhmmsscc`）。報告與連結由 EAP 在 `Eap.Host/EventReports.cs` 定義並於連線後下載，
機台端只認得 VID 與 CEID。

| ALID | 名稱 | 觸發 |
| --- | --- | --- |
| 1 | WAFER_JAM | 片子卡在 S03 不動（展示故障 jam），解除後送 clear |
| 2 | STAGE_TEMP_SENSOR_FAIL | 已定義，目前不觸發 |

## 訊息

| 訊息 | 方向 | 用途 | 機台回應 |
| --- | --- | --- | --- |
| S1F13／S1F14 | EAP → 機台 | 建立 GEM 通訊 | COMMACK=0，附 MDLN、SOFTREV |
| S1F17／S1F18 | EAP → 機台 | 要求 Online（Remote） | ONLACK=0；已 Online 時為 2 |
| S1F3／S1F4 | EAP → 機台 | 讀取狀態變數 | 空清單回全部 SVID；未知 SVID 回零長度項目 |
| S1F1／S1F2 | EAP → 機台 | 應用層心跳 | MDLN、SOFTREV |
| S2F33／S2F34 | EAP → 機台 | 定義報告（空清單＝刪除全部） | DRACK：0 接受、2 格式錯誤、3 RPTID 已定義、4 VID 不存在 |
| S2F35／S2F36 | EAP → 機台 | 連結事件與報告 | LRACK：0 接受、3 已連結、4 CEID 不存在、5 RPTID 未定義 |
| S2F37／S2F38 | EAP → 機台 | 啟用／停用事件（空清單＝全部） | ERACK：0 接受、1 CEID 不存在 |
| S5F3／S5F4 | EAP → 機台 | 啟用／停用警報回報 | ACKC5=0 |
| S5F5／S5F6 | EAP → 機台 | 列出警報與目前狀態 | 每筆 ALCD、ALID、ALTX |
| S6F11／S6F12 | 機台 → EAP | 事件報告 | EAP 回 ACKC6=0；格式不符回 1 |
| S5F1／S5F2 | 機台 → EAP | 警報發生／解除（ALCD bit 8） | EAP 回 ACKC5=0 |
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

事件報告設定（每次連線交握後執行）：

```text
S2F37 W <L <Boolean False> <L>>                    停用全部事件
S2F33 W <L <U4 1> <L>>                             刪除全部報告
S2F33 W <L <U4 1> <L <L <U4 10> <L <U4 1006> <U4 1005> <U4 2001> <U4 2002>>> …>>   定義報告
S2F35 W <L <U4 1> <L <L <U4 100> <L <U4 10>>> …>>  連結事件
S2F37 W <L <Boolean True> <L>>                     啟用全部事件
S5F3  W <L <B 0x80> <U4>>                          啟用全部警報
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
- 遠端指令（S2F41）與配方管理（S7）在後續版本加入；目前以 `--auto-run` 或測試 API 開始批次。
- 機台未建立通訊時發生的事件直接丟棄，不做 GEM 事件暫存（spooling）。
- 未實作 E40、E87、E90、E94 等 GEM300 標準。
