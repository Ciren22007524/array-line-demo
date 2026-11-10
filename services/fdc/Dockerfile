FROM python:3.13-slim
WORKDIR /app
COPY services/fdc/requirements.txt /app/requirements.txt
RUN --mount=type=secret,id=proxy_ca \
    if [ -f /run/secrets/proxy_ca ]; then \
      PIP_CERT=/run/secrets/proxy_ca pip install --no-cache-dir -r requirements.txt; \
    else pip install --no-cache-dir -r requirements.txt; fi
COPY services/fdc/*.py /app/services/fdc/
COPY simulator/*.py simulator/layout.json /app/simulator/
COPY apps/equipment-monitor/ /app/apps/equipment-monitor/
COPY apps/sso-test/ /app/apps/sso-test/
RUN mkdir /data && chown 10001:10001 /data \
    && chmod -R a+rX /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
EXPOSE 8082
ENTRYPOINT ["python3", "services/fdc/monitor.py", "--host", "0.0.0.0", "--database", "/data/equipment.sqlite", "--session-directory", "/data/sessions", "--mes-url", "http://mes:8081"]
