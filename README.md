# array-line-demo

以機台模擬器建立可操作的 Array 產線軟體 demo，模擬生產環境上會遇到的問題。
採單一 monorepo，各服務逐步獨立部署。目前實作 MES 批次與片號、依路線過站、hold／release 與操作履歷。
本骨架依交接文件重新建立，並非原始 ZIP 的還原。

## 開發與驗證

需求：完整 Java 25 JDK（含 `javac`）；HTTP smoke test 使用 Python 3 標準函式庫。
無第三方 Java 依賴，不需 Maven、Gradle、資料庫或密鑰。

本次雲端工作區已在 `/workspace/tools/java25` 安裝 Temurin 25.0.5。
在此工作區使用原生模式前，先於目前 shell 設定：

```sh
export JAVA_HOME=/workspace/tools/java25
export PATH="$JAVA_HOME/bin:$PATH"
java -version
javac -version
```

其他環境可使用自行安裝的 Java 25 JDK，或下方 Docker Compose 流程。

在 repo 根目錄啟動 MES：

```sh
java services/mes/MesServer.java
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
java --add-modules jdk.httpserver -cp build/mes MesServer
```

## Docker Compose

需求：Docker Engine 與 Compose v2。於 repo 根目錄執行：

```sh
docker compose up --build -d
curl --retry 20 --retry-connrefused --retry-delay 1 -fsS http://127.0.0.1:8081/health
python3 tests/smoke_mes.py
python3 tests/mes_workflow.py
docker compose down
```

Dockerfile 使用 Temurin 25，編譯目標為 `--release 25`，以非 root 使用者執行。
Compose 僅將 8081 發布至本機；原生模式監聽所有介面，僅用於可信任的開發環境。
Temurin 主版本標籤會隨安全更新變動，尚未鎖定映像 digest。

## 服務邊界

| 路徑 | 責任與現況 |
| --- | --- |
| `services/mes` | 已實作健康檢查、批次、片號、過站、hold／release 與履歷。 |
| `services/fdc` | 預留：接製程量測、產生超限事件。 |
| `services/defect-inspection` | 預留：接機台結果，提供片級缺陷紀錄與分布。 |
| `services/analytics` | 預留：結合缺陷與 MES 履歷做統計。 |
| `services/follow-up` | 預留：放行後追蹤、證據關聯與複判。 |
| `simulator` | 預留機台替身。 |
| `apps` | 預留操作介面。 |
| `contracts` | MES API 契約；跨服務事件待實作。 |
| `demo` | 可執行 MES 展示情境；全部使用明確標示的測試資料。 |

## MES 展示

MES 啟動後執行 `python3 demo/mes_flow.py`，可依序操作建立批次與片號、
過站、hold 阻擋、release 恢復並完成整批。
詳細手動操作見 [展示情境](demo/README.md)，欄位與狀態規則見 [MES API](contracts/mes-api.md)。

目前採單一程序記憶體儲存，**重啟即清空資料**。無身分驗證或權限控管，
僅供可信任環境展示；不直接用於真實產線。各片隨整批共同過站。

下一個里程碑與目前驗證狀態見 [專案進度](docs/STATUS.md)。
