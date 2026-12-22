#!/bin/bash
# 啟動 MES 與品質服務（缺陷檢查、統計分析、放行後追蹤），等 MES 健康檢查通過後啟動 monitor；任一程序結束就讓整個容器結束，由平台重新啟動。
set -euo pipefail
# 每次啟動產生只在容器內使用的隨機 service token，不需要也不存在公開的 MES token。
MES_SERVICE_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(36))')"
QUALITY_SERVICE_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(36))')"
export MES_SERVICE_TOKEN QUALITY_SERVICE_TOKEN
MES_DB_PATH=/data/mes.sqlite java --enable-native-access=ALL-UNNAMED -Dorg.sqlite.lib.path=/app/mes/native \
  --add-modules jdk.httpserver -cp '/app/mes:/app/mes/lib/*' MesServer &
python3 services/defect-inspection/defects_server.py --host 127.0.0.1 --port 8086 --database /data/defects.sqlite &
python3 services/analytics/analytics_server.py --host 127.0.0.1 --port 8087 \
  --defects-url http://127.0.0.1:8086 --mes-url http://127.0.0.1:8081 &
python3 services/follow-up/followup_server.py --host 127.0.0.1 --port 8088 --database /data/follow-up.sqlite \
  --defects-url http://127.0.0.1:8086 --analytics-url http://127.0.0.1:8087 --mes-url http://127.0.0.1:8081 &
python3 - <<'PY'
import time, urllib.request
for _ in range(120):
    try:
        urllib.request.urlopen('http://127.0.0.1:8081/health', timeout=1)
        break
    except OSError:
        time.sleep(0.5)
else:
    raise SystemExit('MES did not become healthy')
PY
DEFECT_INSPECTION_URL=http://127.0.0.1:8086 ANALYTICS_URL=http://127.0.0.1:8087 \
  FOLLOW_UP_URL=http://127.0.0.1:8088 python3 services/fdc/monitor.py --host 0.0.0.0 --port 8080 --database /data/equipment.sqlite \
  --session-directory /data/sessions --mes-url http://127.0.0.1:8081 &
wait -n
exit 1
