# MES SQLite 儲存

批次、片號、路線與履歷存入 SQLite，不會在啟動時把全部資料讀進記憶體。
資料庫版本目前為 1（PRAGMA user_version），啟動時建立新庫，遇到不支援版本則拒絕啟動，
不自動清空或覆寫既有資料。舊記憶體版沒有可遷移檔案。

## 位置與容器保存

- 原生預設：repo 根目錄下 `data/mes.sqlite`；可用 `MES_DB_PATH` 指向其他檔案。
  父目錄會自動建立，服務帳號需要寫入權限。
- Compose：`/data/mes.sqlite` 位於 `mes-data` named volume。容器使用 UID 10001，
  新 volume 會繼承映像內 `/data` 的寫入權限；自訂 bind mount 時需自行提供可寫目錄。
- `docker compose down`、容器重啟或重建不會清除 volume。
  `docker compose down -v` **會刪除資料**，不要用來做日常停止。
- 原生與 Compose 預設為兩個不同資料庫，避免同時直接共用檔案。
- 資料、WAL、暫存檔與下載的 JDBC JAR 均不提交 Git，也不包入建置情境的資料庫。

## 一致性與記憶體

使用預備 SQL、主鍵／唯一鍵、外鍵與交易保存資料。
寫入以 BEGIN IMMEDIATE 開始，批次狀態與履歷一起提交／回滾，
不同程序的寫入也由 SQLite 檔案鎖序列化。busy timeout 為 5 秒，逾時回 503 storage_busy。
單個程序仍以同步鎖保護一條 JDBC 連線。

使用 WAL 與 synchronous=FULL；SQLite 預設自動 checkpoint。每條連線 page cache
約以 8 MiB 為目標（不代表整個 JVM 記憶體上限），暫存表優先使用磁碟。
不維護完整批次／履歷的 Java 常駐快取。

- 批次清單預設 50 筆、最多 100 筆，回傳摘要而不帶履歷。
- 單批快照只附最近 100 筆成功操作履歷，依 sequence 遞增排序。
- 舊履歷保留在資料庫，以 `/lots/{lotId}/history?limit=100&offset=0` 逐頁查詢。

SQLite 適合目前單機 demo，不提供跨主機資料庫服務；不要將 WAL 模式檔案放在
NFS 等網路檔案系統。多台機器部署時再考慮 PostgreSQL 等服務型資料庫。

## 備份與空間管理

SQLite 會降低常駐記憶體需求，但資料量仍會占磁碟。**MES 生產履歷不自動刪除**（批次的正式紀錄），
封存需求需另外決定。請監控資料庫與 `-wal` 檔大小及磁碟剩餘空間。

監控與品質服務的資料有保留期限，每小時清除一次、每次最多 5000 筆（避免長時間鎖住資料庫），設成 0 代表永久保留：

| 服務 | 環境變數（預設） | 清除對象 |
| --- | --- | --- |
| monitor | `MONITOR_RETENTION_DAYS`（30） | 事件履歷、設備狀態轉換（保留跨越切點的最後一筆，時間軸起點才正確）；清除時記 `RETENTION_PRUNED` 事件 |
| 缺陷檢查 | `DEFECT_RETENTION_DAYS`（90） | 收到時間早於切點的檢查紀錄 |
| 放行後追蹤 | `FOLLOW_UP_RETENTION_DAYS`（180） | 最後更新早於切點的**已結案**案件；進行中與建議隔離（ESCALATED）的案件不刪 |

monitor 的目前狀態、未送出的 outbox 不受保留期限影響。缺陷紀錄清除後，統計分析的基準只剩保留期間內的資料。

原生模式可用 Python 標準函式庫做線上一致性備份：

```sh
python3 - <<'PY'
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
backup = Path('backups') / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.sqlite')
backup.parent.mkdir(exist_ok=True)
with sqlite3.connect('data/mes.sqlite') as source, sqlite3.connect(backup) as target:
    source.backup(target)
print(backup)
PY
```

備份也會占空間，應放到需要的外部保存位置。若使用 Compose，可先停止 MES，
將 named volume 的資料檔及存在的 `-wal`、`-shm` 檔一起備份；勿只複製正在寫入的主檔。
資料恢復前先停止服務，保留原始檔並確認 UID 10001 可讀寫恢復後的 volume。
刪除資料不一定立即縮小檔案；經確認的封存／刪除工作完成後，才在維護時段使用 SQLite VACUUM
回收空間（需要額外可用磁碟）。保留期限只由環境變數設定，不提供清空 API。

## 依賴

使用 Xerial SQLite JDBC 3.51.1.0（Apache-2.0），JAR 內含 SQLite 原生函式庫。
`scripts/fetch_deps.py` 從 Maven Central 下載並驗證固定 SHA-256；重跑會驗證並重用快取。
Docker build 會再次驗證 JAR，建置步驟不需下載 Java 套件。
原生啟動時函式庫解壓到 Java 暫存目錄，該目錄需允許載入原生程式庫。
容器在建置時從已校驗的 JAR 擷取對應平台函式庫，執行時從唯讀映像載入，
不需要讓 `/tmp` tmpfs 允許執行。
