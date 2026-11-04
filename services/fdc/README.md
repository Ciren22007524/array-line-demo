# FDC

已實作展示用 FDC：展示溫度上下限、sensor 占用逾時與心跳逾時，異常要求 MES 整批 hold。
`rules.py` 為獨立判定規則；`monitor.py` 提供持久化模擬執行、MES 同步與同源操作畫面。
使用 Python 3.11+ 標準函式庫，不新增 Python 套件。

啟動：`python3 services/fdc/monitor.py`，預設只監聽 `127.0.0.1:8082`。
MES 預設為 `http://127.0.0.1:8081`，可用 `--mes-url` 指定明確的本機或容器服務位址。
`--database` 可設定獨立監控資料庫，預設 `data/equipment.sqlite`。

規則與邊界見 [監控契約](../../contracts/equipment-monitor.md)。這是展示 runtime，
尚未整合真實感測器協定、製程配方、認證與設備安全連鎖。
