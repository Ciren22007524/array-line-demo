# MES 展示情境

以下全部為明確標示的測試批次、片號與站號，不代表真實製程。

在 repo 根目錄啟動 MES 後執行：

```sh
python3 demo/mes_flow.py
```

依序建立兩片一批的測試資料 → 完成第一站 → hold → 確認第二站遭阻擋
→ release → 完成第二站；再建立三片一批，hold 後把異常片拆成子批，母批回第一站重工並完成。
每次產生不同 lotId，可重複展示。
腳本遇到非預期結果會失敗退出；服務重啟後 SQLite 會保留所有展示資料。

## 手動操作

在 repo 根目錄、另一個終端機執行；重複展示時請更換批號與片號，不要藉由重啟服務清空資料，因 SQLite 會保留資料。

```sh
curl -fsS http://127.0.0.1:8081/lots \
  --data-urlencode 'lotId=DEMO-001' \
  --data-urlencode 'waferIds=DEMO-001-01,DEMO-001-02' \
  --data-urlencode 'route=ARRAY-01,ARRAY-02' \
  --data-urlencode 'actor=demo-operator'

curl -fsS http://127.0.0.1:8081/lots/DEMO-001/pass \
  --data-urlencode 'stationId=ARRAY-01' --data-urlencode 'actor=demo-operator'

curl -fsS http://127.0.0.1:8081/lots/DEMO-001/hold \
  --data-urlencode 'reason=測試量測異常' --data-urlencode 'actor=demo-operator'

# 預期 HTTP 409，故此步使用 -i 觀察狀態與 lot_held 本文。
curl -i http://127.0.0.1:8081/lots/DEMO-001/pass \
  --data-urlencode 'stationId=ARRAY-02' --data-urlencode 'actor=demo-operator'

curl -fsS http://127.0.0.1:8081/lots/DEMO-001/release \
  --data-urlencode 'reason=測試複判通過' --data-urlencode 'actor=demo-operator'

curl -fsS http://127.0.0.1:8081/lots/DEMO-001/pass \
  --data-urlencode 'stationId=ARRAY-02' --data-urlencode 'actor=demo-operator'

curl -fsS http://127.0.0.1:8081/lots/DEMO-001
```

最後狀態應為 COMPLETED，history 包含 CREATE、PASS、HOLD、RELEASE、PASS。
