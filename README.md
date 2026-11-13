> 共用 `.env`：main 讀 OIDC_CLIENT_ID／OIDC_CLIENT_SECRET；oauth2 讀 OAUTH2_CLIENT_ID／OAUTH2_CLIENT_SECRET。
> APP_ORIGIN 與本機開關共用；SSO_ISSUER 僅供 OIDC 使用，oauth2 另外明確設定授權／換碼／資料 API／callback／scopes；舊 SSO_CLIENT_ID／SECRET 仍相容。填入新組任一欄位後，必須成對填齊，不會混用舊 secret。

# array-line-demo

**同一份 Flask／Authlib OIDC 支援主機與 Cloudflare Python Workers。**

- [純 Cloudflare 的 Python SSO 測試](docs/python-workers.md)：不需本機常駐或 Tunnel，D1 保存 session。
- [IntelliJ／Poetry 本機啟動](docs/local-development.md)：設定一次 `.env`，以 `poetry run sso` 啟動。
- [完整流片 Demo＋Tunnel](docs/cloudflare-tunnel.md)：現有 Java MES 與 Python 主程式；完整 Demo 的全 Cloudflare 部署仍待定案。

[舊 JavaScript Worker](docs/cloudflare-sso-test.md) 暫留回退，不再作新登入整合入口。
`npm run deploy` 仍只部署舊 Worker；Python Workers 請用新文件的 pywrangler 指令。

以機台模擬器建立可操作的 Array 產線軟體 demo，模擬生產環境上會遇到的問題。
採單一 monorepo，各服務逐步獨立部署。目前實作 MES 批次與片號、依路線過站、hold／release 與操作履歷。
已加入以 sensor 事件顯示片號位置的流片監控畫面，以及模擬機台與 FDC 異常處理閉環。
本骨架依交接文件重新建立，並非原始 ZIP 的還原。

## 開發與驗證

需求：完整 Java 25 JDK（含 `javac`）；HTTP smoke test 使用 Python 3 標準函式庫。
使用 SQLite JDBC，不需 Maven、Gradle 或獨立資料庫服務。
執行前先依 [SSO 設定](docs/sso.md) 安裝依賴，設定 APP_ORIGIN、註冊的 SSO_CLIENT_ID／SSO_CLIENT_SECRET，
並由秘密管理注入至少 32 字元的 MES_SERVICE_TOKEN。
MES、監控與 API 測試須使用同一個內部 token；Compose 參考 `.env.example`。
首次啟動或 Docker build 前先執行 `python3 scripts/fetch_deps.py`，下載並校驗固定版本驅動。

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

## Docker Compose

需求：Docker Engine 與 Compose v2。於 repo 根目錄執行：

```sh
python3 scripts/fetch_deps.py
docker compose up --build -d
docker compose down
```

Dockerfile 使用 Temurin 25，編譯目標為 `--release 25`，以非 root 使用者執行。
Compose 不發布 MES 8081；監控 8082 僅供 TLS 代理上游。原生模式需內部服務 token，僅供可信任的開發環境。
Temurin 主版本標籤會隨安全更新變動，尚未鎖定映像 digest。

## 服務邊界

| 路徑 | 責任與現況 |
| --- | --- |
| `services/mes` | 已實作健康檢查、批次、片號、過站、hold／release 與履歷。 |
| `services/fdc` | 展示 FDC、sensor 逾時與量測超限、MES hold／人工 release、監控 HTTP 服務（Python 3.11+、Flask／Authlib／requests）。 |
| `services/defect-inspection` | 預留：接機台結果，提供片級缺陷紀錄與分布。 |
| `services/analytics` | 預留：結合缺陷與 MES 履歷做統計。 |
| `services/follow-up` | 預留：放行後追蹤、證據關聯與複判。 |
| `simulator` | 三片六站流片、sensor ON/OFF、卡片／超限／斷線模擬與站位標籤設定。 |
| `apps` | 同源流片監控畫面，追蹤片號、sensor、FDC 與事件。 |
| `contracts` | MES API 契約；跨服務事件待實作。 |
| `demo` | 可執行 MES 展示情境；全部使用明確標示的測試資料。 |

## MES 展示

MES 啟動後執行 `python3 demo/mes_flow.py`，可依序操作建立批次與片號、
過站、hold 阻擋、release 恢復並完成整批。
詳細手動操作見 [展示情境](demo/README.md)，欄位與狀態規則見 [MES API](contracts/mes-api.md)。

資料保存於 SQLite，**重啟後保留**；原生預設 `data/mes.sqlite`，可用 `MES_DB_PATH` 指定。
Compose 使用 `mes-data` named volume，`docker compose down` 不刪資料，`down -v` 會刪除。
清單與履歷採分頁，詳見 [儲存、備份與空間管理](docs/storage.md)。監控使用 SSO，MES 僅接受內部服務 token；角色分級尚未實作，
僅供可信任環境展示；不直接用於真實產線。各片隨整批共同過站。

下一個里程碑與目前驗證狀態見 [專案進度](docs/STATUS.md)。

## 流片監控畫面

```sh
python3 scripts/fetch_deps.py
docker compose --profile monitor up --build -d
```

完成 [SSO／TLS 設定](docs/sso.md) 後，開啟 `https://array.cirenjhong.com` 登入，按「建立展示批次」→「開始流片」。
本機 8082 是代理上游，不再提供匿名操作。
六個 sensor 依序顯示片號；站間只顯示搬送，斷線時保留最後已知位置並標示過期。
可注入 S03 卡片、S04 展示溫度超限或 sensor 斷線，驗證 FDC 要求 MES hold、人工複判 release。
此畫面不連真實設備，所有片號與量測均為展示資料。

日常停止：`docker compose --profile monitor down`，不加 `-v` 以保留 MES 與監控資料。
原生啟動、畫面操作與配置見 [操作介面](apps/README.md)，規格見 [監控契約](contracts/equipment-monitor.md)。

監控規則、位置狀態、保存與 HTTP 測試可獨立執行：

```sh
.venv/bin/python tests/equipment_monitor.py
.venv/bin/python tests/sso.py
```
