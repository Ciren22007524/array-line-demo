# 品質服務共用映像：缺陷檢查、統計分析、放行後追蹤各自是獨立程序與資料庫，由 compose 的 command 選擇啟動哪一個。
FROM python:3.13-slim
WORKDIR /app
COPY services/common/requirements.txt /app/requirements.txt
RUN --mount=type=secret,id=proxy_ca \
    if [ -f /run/secrets/proxy_ca ]; then \
      PIP_CERT=/run/secrets/proxy_ca pip install --no-cache-dir -r requirements.txt; \
    else pip install --no-cache-dir -r requirements.txt; fi
COPY services/common/*.py /app/services/common/
COPY services/defect-inspection/*.py /app/services/defect-inspection/
COPY services/analytics/*.py /app/services/analytics/
COPY services/follow-up/*.py /app/services/follow-up/
RUN mkdir /data && chown 10001:10001 /data && chmod -R a+rX /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
