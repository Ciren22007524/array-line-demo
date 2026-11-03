# 專案進度

更新日期：2026-11-03

## 已完成

- 依交接文件重新建立 Java 25 monorepo 骨架；原始 ZIP 未提供，非原始碼還原。
- MES 提供 `GET /health`，其他服務與介面目錄保留待實作。
- 提供 Dockerfile、Compose 與 HTTP smoke test。
- 已在目前雲端工作區安裝 Temurin JDK 25.0.5：`/workspace/tools/java25`。

## 驗證結果

| 檢查 | 結果 |
| --- | --- |
| `docker compose up --build -d` | 通過，Java 25 編譯並啟動 MES。 |
| 容器模式 `python3 tests/smoke_mes.py` | 3 項測試通過。 |
| Java 25 `java services/mes/MesServer.java` | 啟動成功，3 項 HTTP 測試通過。 |
| `javac --release 25` 後執行 | 編譯、啟動成功，3 項 HTTP 測試通過。 |
| `docker compose config --quiet` | 通過。 |

測試涵蓋健康檢查內容、未知路徑 404 與 POST 回傳 405／Allow。
本次啟動的容器與原生服務均已停止。尚未推送、建立 PR 或發布環境。
Compose 基底映像使用 Temurin 25 主版本標籤；安全更新可能改變映像內容。

## 進行中

- 無。

## 下一步

- MES：建立批次與片號 → 過站 → hold 阻擋下一站 → release 恢復過站。
- MES 流程驗證後再接機台模擬器與 FDC。
- 展示資料使用公開資料或明確標示的測試資料。
