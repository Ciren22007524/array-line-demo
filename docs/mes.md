# MES 服務

`services/mes/MesServer.java`：Java 25＋SQLite 的 MES，提供批次、片號、依路線過站、hold／release 與操作履歷。
API 欄位與狀態規則見 [MES API 契約](../contracts/mes-api.md)。只想看完整展示，請用 README 的
`compose.demo.yaml`；本文件說明單獨執行與測試 MES 的方式。

## 原生啟動與驗證

需求：完整 Java 25 JDK（含 `javac`）；HTTP smoke test 使用 Python 3 標準函式庫。
使用 SQLite JDBC，不需 Maven、Gradle 或獨立資料庫服務。
執行前先由秘密管理注入至少 32 字元的 MES_SERVICE_TOKEN（監控另需 [SSO 設定](sso.md) 或 DEMO_MODE）。
MES、監控與 API 測試須使用同一個內部 token；Compose 參考 `.env.example`。
原生首次啟動前先執行 `python3 scripts/fetch_deps.py`，下載並校驗固定版本驅動；Docker 映像在建置時自行下載與校驗。

使用原生模式前，先於目前 shell 設定 JDK 路徑：

```sh
export JAVA_HOME=/path/to/jdk25
export PATH="$JAVA_HOME/bin:$PATH"
java -version
javac -version
```

其他環境可使用自行安裝的 Java 25 JDK，或下方 Docker Compose 流程。

在 repo 根目錄啟動 MES：

```sh
java --enable-native-access=ALL-UNNAMED -cp 'build/deps/*' services/mes/MesServer.java
```

在另一個終端機驗證：

```sh
curl -fsS http://127.0.0.1:8081/health
# {"service":"mes","status":"up"}
python3 tests/smoke_mes.py
python3 tests/mes_workflow.py
```

使用 Ctrl+C 停止服務。8081 需未被其他程式使用。

若需先編譯再啟動：

```sh
mkdir -p build/mes
javac --release 25 --add-modules jdk.httpserver -d build/mes services/mes/MesServer.java
java --enable-native-access=ALL-UNNAMED --add-modules jdk.httpserver -cp 'build/mes:build/deps/*' MesServer
```

服務未啟動時可執行 `python3 tests/persistence_mes.py`，使用臨時 SQLite
測試重啟、強制中止恢復與交易回滾；此測試需要 Java 25 及已下載的 JDBC。
測試資料與正式資料庫隔離。

## Docker Compose（正式設定）

需求：Docker Engine 與 Compose v2。於 repo 根目錄執行：

```sh
docker compose up --build -d
docker compose down
```

Dockerfile 使用 Temurin 25，編譯目標為 `--release 25`，以非 root 使用者執行。
Compose 不發布 MES 8081；監控 8082 僅供 TLS 代理上游。原生模式需內部服務 token，僅供可信任的開發環境。
Temurin 主版本標籤會隨安全更新變動，尚未鎖定映像 digest。

## MES 展示腳本

MES 啟動後執行 `python3 demo/mes_flow.py`，可依序操作建立批次與片號、
過站、hold 阻擋、release 恢復並完成整批，再示範拆批與重工。
詳細手動操作見 [展示情境](../demo/README.md)，欄位與狀態規則見 [MES API](../contracts/mes-api.md)。

資料保存於 SQLite，**重啟後保留**；原生預設 `data/mes.sqlite`，可用 `MES_DB_PATH` 指定。
Compose 使用 `mes-data` named volume，`docker compose down` 不刪資料，`down -v` 會刪除。
清單與履歷採分頁，詳見 [儲存、備份與空間管理](storage.md)。監控使用 SSO，MES 僅接受內部服務 token；角色由監控端檢查，
僅供可信任環境展示；不直接用於真實產線。各片隨整批共同過站，要分開處理時先拆批（見 [MES API](../contracts/mes-api.md)）。
