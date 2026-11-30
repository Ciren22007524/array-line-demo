# 操作介面

已實作 `equipment-monitor/` 流片監控畫面：sensor 站位、逐片位置、FDC 量測與門檻、
異常人工 release 及最近 80 筆事件。無前端套件依賴，由監控服務同源提供。

![流片監控展示畫面](../docs/equipment-monitor.png)

## 啟動

本機展示（不需 SSO）：在 repo 根目錄執行 `docker compose -f compose.demo.yaml up --build`，開啟 `http://127.0.0.1:8082`。
原生展示：依 [MES 服務](../docs/mes.md) 啟動 Java 25 MES，再以 `DEMO_MODE=1` 啟動 monitor（只綁 127.0.0.1）：

```sh
DEMO_MODE=1 MES_SERVICE_TOKEN=與MES相同的token .venv/bin/python services/fdc/monitor.py
```

正式（SSO）：先依 [MES 服務](../docs/mes.md) 啟動 Java 25 MES，再開另一個終端機執行：

```sh
.venv/bin/python services/fdc/monitor.py
```

先依 [SSO 設定](../docs/sso.md) 安裝依賴與注入設定；正式開啟 `https://array.cirenjhong.com` 登入。需要 Python 3.11+。

Compose（repo 根目錄）：

```sh
docker compose --profile monitor up --build -d
```

監控 8082 僅供本機 TLS 代理上游；MES 8081 不對外發布。先設定 `.env.example` 的值。日常停止使用
`docker compose --profile monitor down`，不加 `-v`，以保留兩個資料 volume。

## 操作

1. 登入（或 DEMO MODE）後，按「建立展示批次」產生三片展示片號並同步 MES。
2. 按「開始流片」，觀察 sensor ON/OFF、逐片位置及站間移動。
3. 正常情境會在全部片號出料後完成 MES 的 `DEMO-SENSOR` 站。
4. 新批次開始前選「量測超限」，S04 量測超出門檻後會要求 MES hold。
   也可選「模擬卡片」或「Sensor 斷線」驗證逾時與過期狀態。
5. 按「解除故障」，等待 MES 顯示 HELD，填寫原因並「確認 release」，再按「開始流片」。
6. 門檻只能在暫停且無待處理異常時儲存。匯出按鈕下載目前畫面事件 JSON。

只展示模擬位置，不對真實機台下指令。Sensor 位置名稱設定、資料保存及真實接機限制見
[監控契約](../contracts/equipment-monitor.md)。
