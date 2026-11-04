FROM python:3.13-slim
WORKDIR /app
COPY services/fdc/*.py /app/services/fdc/
COPY simulator/*.py simulator/layout.json /app/simulator/
COPY apps/equipment-monitor/ /app/apps/equipment-monitor/
RUN mkdir /data && chown 10001:10001 /data \
    && chmod -R a+rX /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
EXPOSE 8082
ENTRYPOINT ["python3", "services/fdc/monitor.py", "--host", "0.0.0.0", "--database", "/data/equipment.sqlite", "--mes-url", "http://mes:8081"]
