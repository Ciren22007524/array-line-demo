# 專案進度

更新日期：2026-11-03

## 已完成

- Java 25 monorepo 與 MES 批次、片號、過站、hold／release、成功操作履歷。
- SQLite 儲存層、資料庫版本檢查、唯一鍵／外鍵與原子交易。
- 批次清單分頁與履歷分頁，批次快照最多載入最近 100 筆履歷。
- 固定版本 SQLite JDBC、SHA-256 校驗下載腳本與 Docker 校驗。
- Compose named volume、可設定資料庫路徑、備份與空間管理說明。
- API 契約、展示腳本、原有流程測試與新增持久化／回滾／鎖競爭測試。

## 進行中

- 無，本次 SQLite 儲存里程碑已完成。

## 驗證結果

| 檢查 | 結果 |
| --- | --- |
| SHA-256 下載與快取驗證 | 通過，固定 SQLite JDBC 3.51.1.0。 |
| Java 25 原始碼直接啟動 | 3 項 smoke test、9 項流程／分頁測試通過，展示成功。 |
| Java 25 編譯後啟動 | 編譯成功，3 項 smoke test、9 項流程／分頁測試通過，展示成功。 |
| Docker Compose | 建置成功，3 項 smoke test、9 項流程／分頁測試通過，展示成功。 |
| `tests/persistence_mes.py` | 5 項通過：重啟保存、強制中止恢復、履歷插入失敗回滾、寫入鎖逾時 503、未知版本拒絕啟動且不重置。 |
| Compose volume 保留 | 容器移除後重建，狀態、片號、路線與履歷一致，release 後可繼續過站。 |
| SQLite 完整性檢查 | 隔離原生測試資料庫 integrity_check 與 foreign_key_check 通過。 |
| Compose 設定、差異空白檢查 | 通過。 |

共 12 個 HTTP 案例在三種模式各執行一次（36 次），另 5 項持久化測試，共 41 次通過。
測試均使用隔離資料庫／新建測試 volume，結束後已清理並停止服務。

容器驗證曾發現 JDBC 套件目錄權限及 `/tmp` noexec 問題；已設定必要讀取／目錄權限，
並在建置時擷取已驗證的原生函式庫，從唯讀映像載入。修正後容器驗證全數通過，
未放寬 `/tmp` 的執行限制。

## 限制與下一步

- SQLite 資料仍會占磁碟；不自動刪除履歷，需另定封存與保留期限。
- 單機本機檔案；不支援跨主機共用 WAL 資料庫。
- actor 為展示標記，無身分驗證或權限控管；整批共同過站，未支援拆批與重工。
- 機台模擬器與 FDC 尚未實作。
## GitHub 交付狀態

- 程式碼已推送至 `origin/feat/mes-sqlite`，功能提交為 `96455af`。
- 使用者已要求建立 PR 並合併 main；目前因代理拒絕 api.github.com 而尚未建立 PR。
- 網路設定草稿已加入 api.github.com，保留既有套件管理器預設網域；草稿儲存成功不代表執行環境已套用。
- PR 說明已存入 [PR-mes-sqlite.md](PR-mes-sqlite.md)，可供下一個 session 使用。

### 新 session 接續

1. 確認環境設定的 api.github.com 已套用，再讀取專案規則與此進度文件。
2. `git fetch origin`，檢查工作目錄；在乾淨狀態切換至 feat/mes-sqlite（不要覆寫既有修改）。
3. 使用 `gh pr list --state open --head feat/mes-sqlite` 確認是否已有 PR，避免重複建立。
4. 若無既有 PR：`gh pr create --base main --head feat/mes-sqlite --title 'feat: add Java 25 MES workflow with SQLite persistence' --body-file docs/PR-mes-sqlite.md`。
5. 檢查 PR 差異、合併衝突、必要檢查與審查規則，符合後以一般 merge 合併 main，不繞過保護規則。
6. 確認 PR 已合併並更新遠端 main；不發布任何應用程式或環境。

若 API 仍回 403，先檢查現行網路政策；Git 成功不代表 API 有權限。
不要因 token 環境變數未設定就要求新的 token，也不要嘗試繞過代理。
