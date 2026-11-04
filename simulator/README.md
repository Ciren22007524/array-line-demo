# 機台模擬器

`equipment.py` 提供確定性的三片流片模擬，由 FDC 監控服務每兩秒推進。
Sensor ON 表示站位有片，OFF 後到下一站 ON 前只顯示站間搬送。

站位名稱可在 `layout.json` 設定；預設 S01 入料 → S02 搬送 → S03 製程入口
→ S04 製程出口 → S05 檢查 → S06 出料。支援正常流片、S03 卡片、S04 展示溫度超限及心跳斷線。

不連真實機台，不以 presence sensor 自動辨識真實片號。執行與事件契約見
[流片監控](../contracts/equipment-monitor.md) 與 [操作畫面](../apps/README.md)。
