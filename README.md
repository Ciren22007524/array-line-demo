# array-line-demo

[![Main app](https://github.com/Ciren22007524/array-line-demo/actions/workflows/main-app.yml/badge.svg)](https://github.com/Ciren22007524/array-line-demo/actions/workflows/main-app.yml)
[![EAP (.NET)](https://github.com/Ciren22007524/array-line-demo/actions/workflows/eap.yml/badge.svg)](https://github.com/Ciren22007524/array-line-demo/actions/workflows/eap.yml)

以軟體模擬 TFT Array 產線：**模擬機台 ⇄ SECS/GEM ⇄ EAP → FDC → MES** 的異常處理閉環。
機台事件經 EAP 轉成標準事件，FDC 判定異常後自動要求 MES hold，人工複判後 release。

所有機台、片號、配方與量測都是展示資料，不連接真實設備。

## 架構

```mermaid
flowchart LR
  subgraph EQ["services/eap · Equipment.Simulator（C#）"]
    SIM["模擬曝光機 ARRAY-DEMO-01<br/>HSMS Passive :5000"]
    CTRL["展示用故障注入<br/>HTTP :8084"]
  end
  subgraph EAPH["services/eap · Eap.Host（C#）"]
    HOST["HSMS Active<br/>交握 · 心跳 · 重連"]
    RMS["RMS 配方檢查"]
    API["指令 HTTP :8085"]
  end
  BROKER[("MQTT broker")]
  subgraph MON["services/fdc · monitor（Python）"]
    SRC["EAP 事件來源<br/>去重 · 序號檢查"]
    FDC["FDC 規則<br/>rules.py"]
    SYNC["MES 同步<br/>目標狀態先持久化"]
  end
  UI["監控畫面"]
  MES["MES（Java 25）<br/>services/mes"]
  DEF["缺陷檢查（Python）<br/>services/defect-inspection"]
  ANA["統計分析（Python）<br/>services/analytics"]
  FUP["放行後追蹤（Python）<br/>services/follow-up"]

  SIM <-- "SECS-II / HSMS" --> HOST
  HOST -- "JSON 事件" --> BROKER --> SRC --> FDC --> SYNC
  SYNC -- "建批 / hold / release / 過站" --> MES
  UI <--> MON
  MON -- "開始 / 暫停" --> API --> RMS --> HOST
  MON -. "展示故障" .-> CTRL
  MON -- "檢查結果（outbox）" --> DEF
  DEF --> ANA
  MES --> ANA
  ANA -- "良率 · 管制圖 · hold 統計" --> MON
  MON -- "release 後建立案件（outbox）" --> FUP
  ANA --> FUP
  FUP -- "人工決定再次 hold" --> MES
```

monitor 有兩種資料來源：預設 `EQUIPMENT_SOURCE=simulator` 使用內建的 Python 模擬器（只需 monitor 與 MES）；
`EQUIPMENT_SOURCE=eap` 改由 C# 模擬機台經 SECS/GEM 與 EAP 送來的事件推進。FDC 規則與 MES 同步在兩種模式下相同。

![Demo：量測超限 → FDC hold → 人工 release → 完成](docs/demo.gif)

![流片監控畫面](docs/equipment-monitor.png)

## Demo 情境

1. **建立批次**：產生三片展示片號，MES 建立批次（ACTIVE）。
2. **注入故障**：選「量測超限」，讓 S04 回報 38.0°C（門檻 20–30°C）。
3. **開始流片**：sensor 依序 ON/OFF，畫面顯示每一片的位置。
4. **FDC 判斷**：片子到 S04 時產生 `MEASUREMENT_LIMIT` alarm，monitor 要求 MES hold。
5. **MES hold**：MES 狀態變成 HELD，流片停止，「開始」被鎖住。
6. **人工複判**：解除故障、填寫原因並 release，MES 回到 ACTIVE。
7. **完成**：繼續流片，三片出料後 MES 批次 COMPLETED；履歷記錄每個操作者。

也可以注入「模擬卡片」（S03 占用逾時 `DWELL_TIMEOUT`）或「Sensor 斷線」（心跳逾時 `SENSOR_STALE`）。

每片通過 S05 檢查站時，機台回報缺陷座標與種類，缺陷檢查服務依面板判定 OK／NG，畫面顯示基板缺陷分布圖與面板良率。
注入「微粒污染」會讓檢查站看到一群集中的微粒，面板良率明顯下降；這不是 FDC 異常、不會 hold。
統計分析區塊把每片缺陷數畫成 c 管制圖（以其他批次為基準計算界限），先跑兩批正常的，再跑一批微粒污染，
就能看到該批超出 UCL；另有缺陷 Pareto、面板位置分布，以及由 MES 履歷算出的 hold 比例與平均 hold 時間。
每次 release 後，放行後追蹤區塊會建立案件、收集 MES 履歷、檢查結果與管制圖判讀；缺陷超出管制界限但從未 hold 的批次
也會自動開案，由工程師決定確認放行、再次 hold，或在批次已完工時標示建議隔離。

改用 C# 模擬機台＋EAP（`EQUIPMENT_SOURCE=eap`）時，同一個畫面另有兩個情境：機台斷線 → stale hold → EAP 自動重連 → release；
配方遭竄改 → 開工被 RMS 擋下 → hold → 上傳被改的配方存證、S7F3 下載 golden → release。`python3 tests/demo_scenario.py --scenario measurement|disconnect|recipe|particle` 可自動跑完。

## 快速開始

需要 Docker Engine 與 Compose v2，不需要 `.env`、SSO、Java、.NET 或 Python：

```sh
git clone https://github.com/Ciren22007524/array-line-demo.git && cd array-line-demo
docker compose -f compose.demo.yaml up --build
```

開啟 **http://127.0.0.1:8082**，畫面上方會標示 DEMO MODE。這會啟動整套系統：MES、MQTT broker、C# 模擬機台、C# EAP 與 monitor（`EQUIPMENT_SOURCE=eap`）。
停止用 `Ctrl+C`；清除展示資料用 `docker compose -f compose.demo.yaml down -v`。
改用內建的 Python 模擬器：`EQUIPMENT_SOURCE=simulator docker compose -f compose.demo.yaml up --build`。

另開一個終端機執行下列指令，可自動跑完三個 demo 情境（需要 Python 3）：

```sh
python3 tests/demo_scenario.py --scenario measurement   # 量測超限 → hold → release
python3 tests/demo_scenario.py --scenario disconnect    # 機台斷線 → stale hold → 自動重連 → release
python3 tests/demo_scenario.py --scenario recipe        # 配方遭竄改 → RMS 擋下 → release
```

DEMO MODE 不經 SSO，人工操作記錄為 `demo-operator`，只綁本機 loopback；CSRF 與 Origin 檢查維持不變。

### 線上展示

前端放在 Cloudflare Pages、後端是 Cloudflare Containers 上的真實 MES＋monitor，免登入、所有訪客共用一條模擬產線並會自動重置。
設計與部署步驟見 [線上公開展示](docs/public-demo.md)。

## 技術重點

- **hold 意圖先持久化**：FDC 判定異常後，先把「MES 應為 HELD」寫進 monitor 的 SQLite，再呼叫 MES；服務中斷後會繼續同步。
- **冪等同步**：每次操作前先 GET MES 的實際狀態；回應遺失時不盲目重送，避免重複 hold 或過站。
- **重啟一律暫停**：monitor 重啟後流片保持暫停，由操作人員確認後再開始。
- **心跳逾時**：sensor 超過時間沒有回報就標示過期並要求 hold，保留最後已知位置而不是猜測。
- **人工 release 要求原因**：只能在 MES 確認 HELD、故障已解除時 release，原因與操作者寫入 MES 履歷。
- **不自動放行外部 hold**：MES 上由其他來源造成的 hold，monitor 不會自動 release。
- **MES 交易一致性**：過站、hold、履歷在同一個 SQLite 交易中完成；寫入鎖逾時回 503，不會留下半套資料。
- **身分不可偽造**：操作者取自伺服器端 session，瀏覽器送來的 `actor` 欄位會被忽略。
- **拆批與重工**：hold 的批次可把異常片拆成子批（子批在 MES 維持 hold），或整批退回本站重工；
  兩者由 MES 在同一交易記錄母子批關係、重工次數與履歷，monitor 在 MES 成功後才改本地狀態。
- **職責分離**：登入者為操作員；複判放行、拆批、重工、改門檻、配方核准與下載、追蹤決定需要工程師角色（`ENGINEER_SUBS`），伺服器端檢查。
- **設備狀態與稼動指標**：依 SEMI E10 精神把設備時間分成生產、待機、工程（待複判）、非計畫停機，記錄每次轉換，
  計算最近 60 分鐘的可用率、MTBF 與 MTTR；「待複判」與「停機」分開，看得出是設備問題還是等人處置。

## SECS/GEM 訊息流程

```mermaid
sequenceDiagram
  participant M as 模擬機台
  participant E as EAP
  participant F as monitor／FDC
  participant S as MES
  E->>M: S1F13 建立通訊
  M-->>E: S1F14 COMMACK=0
  E->>M: S1F17 要求 Online
  M-->>E: S1F18 ONLACK=0
  E->>M: S1F3 讀取狀態變數
  M-->>E: S1F4
  E->>M: S2F33 定義報告 / S2F35 連結事件 / S2F37 啟用事件
  M-->>E: S2F34 / S2F36 / S2F38 ACK=0
  F->>S: 建立批次
  F->>E: POST /commands/start
  E->>M: S7F19 配方清單 / S7F5 取得配方內容
  M-->>E: S7F20 / S7F6
  Note over E: SHA-256 與 golden 比對（RMS）
  E->>M: S2F41 START
  M-->>E: S2F42 HCACK=0
  loop 每片經過 S01–S06
    M->>E: S6F11 CEID 100/101（sensor ON/OFF）
    E-->>M: S6F12
    E->>F: MQTT SENSOR 事件
  end
  M->>E: S6F11 CEID 300（S04 量測 38.0）
  E->>F: MQTT MEASUREMENT 事件
  Note over F: FDC 判定 MEASUREMENT_LIMIT
  F->>S: hold
  F->>E: POST /commands/pause
  E->>M: S2F41 PAUSE
```

## EAP 設計重點

- **斷線重連**：連線失敗、心跳連續失敗或交握失敗時，丟棄整條 HSMS 連線，以 1、2、4… 秒（上限 30 秒）退避後重建，並從 S1F13 重新完整交握。
- **兩層心跳**：HSMS Linktest 確認連線層；每 2 秒 S1F1 確認機台應用程式仍在回應。
- **動態事件報告**：報告內容由 EAP 定義、連線後以 S2F33／S2F35／S2F37 下載，機台端不寫死；新增欄位只改 EAP。
- **去重與序號**：事件帶 `eventId` 與 `epoch`＋`seq`；monitor 丟棄重複事件、忽略倒退序號，epoch 改變即知 EAP 重新啟動。
- **事件與指令分流**：事件走 MQTT（一對多、QoS 1、retained 狀態與 Last Will）；指令走 HTTP（需要同步取得 HCACK 才能回覆操作人員）。
- **FDC 不放在 EAP**：EAP 只負責通訊與翻譯；量測是否超限、要不要 hold 由 monitor 決定，換機台協定不影響 FDC，調整 FDC 規則也不必動 EAP。
- **開工前 RMS**：S7F19 確認配方存在、S7F5 取得內容比對 golden SHA-256，不通過就不送 START；
  配方有版本（草稿、golden、已取代），可把機台配方上傳為草稿、核准為新 golden，或以 S7F3 把 golden 下載回機台。
- **斷線期間的事件**：機台依 GEM spooling 暫存事件，EAP 重連後以 S1F3 查暫存筆數、S6F23 要求補送，批次狀態不因斷線而錯亂。

細節見 [EAP 與模擬機台](services/eap/README.md) 與 [EAP 事件契約](contracts/eap-events.md)。

## 服務邊界

| 路徑 | 責任與現況 |
| --- | --- |
| `services/mes` | MES：健康檢查、批次、片號、過站、hold／release 與履歷（Java 25＋SQLite）。 |
| `services/eap` | EAP 與模擬機台（C#／.NET 10）：HSMS 連線與重連、GEM 動態事件報告、S6F11／S5F1 轉成 JSON 經 MQTT 送給 monitor（`EQUIPMENT_SOURCE=eap`）、S2F41 遠端指令與 RMS 配方檢查，見 [EAP README](services/eap/README.md)。 |
| `services/fdc` | monitor：機台模擬、FDC 規則、MES 同步與監控 HTTP 服務（Python 3.11+、Flask）。 |
| `services/defect-inspection` | 缺陷檢查：接收 S05 檢查結果、依面板判定 OK／NG、缺陷分布與批次良率，見 [README](services/defect-inspection/README.md)。 |
| `services/analytics` | 統計分析：結合缺陷與 MES 履歷，計算良率、Pareto、c 管制圖與 hold 統計，見 [README](services/analytics/README.md)。 |
| `services/follow-up` | 放行後追蹤：release 後建立案件、關聯證據、超出管制界限時要求再次複判，見 [README](services/follow-up/README.md)。 |
| `services/common` | 品質服務共用的 HTTP 骨架（內部 token、錯誤格式、服務間呼叫）與 Docker 映像。 |
| `simulator` | 三片六站流片、sensor ON/OFF、卡片／超限／斷線模擬與站位標籤設定。 |
| `apps` | 同源監控畫面，追蹤片號、sensor、FDC 與事件。 |
| `contracts` | MES API 與監控事件契約。 |
| `demo` | MES 展示腳本，全部使用明確標示的測試資料。 |

## 品質閉環

設備異常與放行後的品質問題都有對應的處理路徑：

| 階段 | 服務 | 做什麼 |
| --- | --- | --- |
| 異常判斷 | FDC（`services/fdc`） | 量測超限、停留過久、資料過期、設備警報 → MES hold |
| 人工複判 | monitor、MES | 工程師填寫原因後 release，MES 留下履歷 |
| 片級檢查 | 缺陷檢查（`services/defect-inspection`） | 每片缺陷座標、面板判定與良率 |
| 統計分析 | 統計分析（`services/analytics`） | Pareto、c 管制圖與判讀、hold 統計 |
| 放行後追蹤 | 放行後追蹤（`services/follow-up`） | release 後持續追蹤、關聯證據、超出管制界限時再次複判 |

## 詳細文件

- [MES 服務](docs/mes.md)：原生啟動、編譯、測試與展示腳本
- [EAP 與模擬機台](services/eap/README.md)：SECS 訊息、SVID、連線狀態機與測試
- [缺陷檢查](services/defect-inspection/README.md)、[統計分析](services/analytics/README.md)、[放行後追蹤](services/follow-up/README.md)、[品質服務 API](contracts/quality-api.md)
- [監控畫面操作](apps/README.md)、[監控契約](contracts/equipment-monitor.md)、[MES API](contracts/mes-api.md)
- [儲存、備份與空間管理](docs/storage.md)
- [本機開發（Poetry／IDE）](docs/local-development.md)
- [變更紀錄](docs/CHANGELOG.md)

## 其他

正式部署使用集中式 SSO（OIDC；另有純 OAuth 2.0 對照分支）、Cloudflare Tunnel 與 Python Workers，
說明見 [SSO 設定](docs/sso.md)。
