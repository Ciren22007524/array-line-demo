# FDC

已實作展示用 FDC：展示溫度上下限、sensor 占用逾時與心跳逾時，異常要求 MES 整批 hold。
`rules.py` 為獨立判定規則；`monitor.py` 提供持久化模擬執行、MES 同步與同源操作畫面。
Python 3.11+；OIDC 使用固定版本 Authlib／joserfc／requests，見 [SSO](../../docs/sso.md)。

先設定 APP_ORIGIN 與內部 MES_SERVICE_TOKEN，再啟動：`.venv/bin/python services/fdc/monitor.py`，預設只監聽 `127.0.0.1:8082`。
MES 預設為 `http://127.0.0.1:8081`，可用 `--mes-url` 指定明確的本機或容器服務位址。
`--database` 可設定獨立監控資料庫，預設 `data/equipment.sqlite`。

規則與邊界見 [監控契約](../../contracts/equipment-monitor.md)。這是展示 runtime，
尚未整合真實感測器協定、製程配方、認證與設備安全連鎖。

頁面與 API 需 SSO session；token 由後端保存，瀏覽器僅持 HttpOnly cookie。
