# array-line-demo

[![Main app](https://github.com/Ciren22007524/array-line-demo/actions/workflows/main-app.yml/badge.svg)](https://github.com/Ciren22007524/array-line-demo/actions/workflows/main-app.yml)
[![EAP (.NET)](https://github.com/Ciren22007524/array-line-demo/actions/workflows/eap.yml/badge.svg)](https://github.com/Ciren22007524/array-line-demo/actions/workflows/eap.yml)

以軟體模擬 TFT Array 產線：**機台 sensor 事件 → FDC 異常判斷 → MES 自動 hold → 人工複判 release** 的異常處理閉環。

所有機台、片號、配方與量測都是展示資料，不連接真實設備。

## 架構

```mermaid
flowchart LR
  subgraph MON["services/fdc monitor（Python／Flask）"]
    SIM["機台模擬器<br/>simulator/equipment.py<br/>6 sensor · 3 片"]
    FDC["FDC 規則<br/>rules.py"]
    SYNC["MES 同步<br/>目標狀態先持久化"]
    DB[("monitor SQLite<br/>狀態 · 事件 · 待同步")]
  end
  UI["監控畫面<br/>apps/equipment-monitor"]
  MES["MES（Java 25）<br/>services/mes"]
  MDB[("MES SQLite<br/>批次 · 片號 · 履歷")]

  SIM -- "sensor ON/OFF · 量測" --> FDC
  FDC -- "alarm → 要求 hold" --> SYNC
  SYNC -- "HTTP：建批 / hold / release / 過站" --> MES
  MES --- MDB
  SYNC --- DB
  UI <-- "同源 API（CSRF／Origin）" --> MON
```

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

改用 C# 模擬機台＋EAP（`EQUIPMENT_SOURCE=eap`）時，同一個畫面另有兩個情境：機台斷線 → stale hold → EAP 自動重連 → release；
配方遭竄改 → 開工被 RMS 擋下 → hold → release。`python3 tests/demo_scenario.py --scenario measurement|disconnect|recipe` 可自動跑完。

## 快速開始

需要 Docker Engine 與 Compose v2，不需要 `.env`、SSO、Java 或 Python：

```sh
git clone https://github.com/Ciren22007524/array-line-demo.git && cd array-line-demo
docker compose -f compose.demo.yaml up --build
```

開啟 **http://127.0.0.1:8082**，畫面上方會標示 DEMO MODE。停止用 `Ctrl+C`；清除展示資料用
`docker compose -f compose.demo.yaml down -v`。

另開一個終端機執行 `python3 tests/demo_scenario.py`，可自動跑完上面的 demo 情境。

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

## 服務邊界

| 路徑 | 責任與現況 |
| --- | --- |
| `services/mes` | MES：健康檢查、批次、片號、過站、hold／release 與履歷（Java 25＋SQLite）。 |
| `services/eap` | EAP 與模擬機台（C#／.NET 10）：HSMS 連線與重連、GEM 動態事件報告、S6F11／S5F1 轉成 JSON 經 MQTT 送給 monitor（`EQUIPMENT_SOURCE=eap`）、S2F41 遠端指令與 RMS 配方檢查，見 [EAP README](services/eap/README.md)。 |
| `services/fdc` | monitor：機台模擬、FDC 規則、MES 同步與監控 HTTP 服務（Python 3.11+、Flask）。 |
| `simulator` | 三片六站流片、sensor ON/OFF、卡片／超限／斷線模擬與站位標籤設定。 |
| `apps` | 同源監控畫面，追蹤片號、sensor、FDC 與事件。 |
| `contracts` | MES API 與監控事件契約。 |
| `demo` | MES 展示腳本，全部使用明確標示的測試資料。 |
| `services/defect-inspection` | 預留：接機台結果，提供片級缺陷紀錄與分布。 |
| `services/analytics` | 預留：結合缺陷與 MES 履歷做統計。 |
| `services/follow-up` | 預留：放行後追蹤、證據關聯與複判。 |

## 詳細文件

- [MES 服務](docs/mes.md)：原生啟動、編譯、測試與展示腳本
- [EAP 與模擬機台](services/eap/README.md)：SECS 訊息、SVID、連線狀態機與測試
- [監控畫面操作](apps/README.md)、[監控契約](contracts/equipment-monitor.md)、[MES API](contracts/mes-api.md)
- [儲存、備份與空間管理](docs/storage.md)
- [本機開發（Poetry／IDE）](docs/local-development.md)
- [變更紀錄](docs/CHANGELOG.md)

## 其他

正式部署使用集中式 SSO（OIDC；另有純 OAuth 2.0 對照分支）、Cloudflare Tunnel 與 Python Workers，
說明見 [SSO 設定](docs/sso.md)。
