# 公開展示後端：同一個容器內執行 Java MES（127.0.0.1:8081）、缺陷檢查（127.0.0.1:8086）、統計分析（127.0.0.1:8087）、
# 放行後追蹤（127.0.0.1:8088）與 Python monitor（:8080）。
# 建置內容為 repo 根目錄（wrangler.jsonc 的 image_build_context）。
FROM python:3.13-slim AS deps
COPY scripts/fetch_deps.py /src/scripts/fetch_deps.py
RUN --mount=type=secret,id=proxy_ca \
    if [ -f /run/secrets/proxy_ca ]; then export SSL_CERT_FILE=/run/secrets/proxy_ca; fi; \
    python3 /src/scripts/fetch_deps.py

FROM eclipse-temurin:25-jdk AS mes
WORKDIR /src
COPY --from=deps /src/build/deps/sqlite-jdbc.jar /deps/sqlite-jdbc.jar
RUN echo '29eda0d1e5ab235b0f1baad05c531106c59c4a72c92a51a4b9c1a4e4c84abffe  /deps/sqlite-jdbc.jar' | sha256sum -c -
COPY services/mes/MesServer.java .
RUN javac --release 25 --add-modules jdk.httpserver -d /out MesServer.java
RUN mkdir /native \
    && sqlite_platform="$(java -cp /deps/sqlite-jdbc.jar org.sqlite.util.OSInfo)" \
    && jar --extract --file /deps/sqlite-jdbc.jar --dir /native "org/sqlite/native/$sqlite_platform/libsqlitejdbc.so" \
    && cp "/native/org/sqlite/native/$sqlite_platform/libsqlitejdbc.so" /native/libsqlitejdbc.so

FROM eclipse-temurin:25-jre AS jre

FROM python:3.13-slim
WORKDIR /app
COPY --from=jre /opt/java/openjdk /opt/java/openjdk
ENV JAVA_HOME=/opt/java/openjdk PATH=/opt/java/openjdk/bin:$PATH
COPY services/fdc/requirements.txt /app/requirements.txt
RUN --mount=type=secret,id=proxy_ca \
    if [ -f /run/secrets/proxy_ca ]; then \
      PIP_CERT=/run/secrets/proxy_ca pip install --no-cache-dir -r requirements.txt; \
    else pip install --no-cache-dir -r requirements.txt; fi
COPY --from=mes /out/ /app/mes/
COPY --from=mes /deps/sqlite-jdbc.jar /app/mes/lib/sqlite-jdbc.jar
COPY --from=mes /native/libsqlitejdbc.so /app/mes/native/libsqlitejdbc.so
COPY services/fdc/*.py /app/services/fdc/
COPY services/common/*.py /app/services/common/
COPY services/defect-inspection/*.py /app/services/defect-inspection/
COPY services/analytics/*.py /app/services/analytics/
COPY services/follow-up/*.py /app/services/follow-up/
COPY simulator/*.py simulator/layout.json /app/simulator/
COPY apps/equipment-monitor/ /app/apps/equipment-monitor/
COPY apps/sso-test/ /app/apps/sso-test/
COPY cloudflare/public-demo/start.sh /app/start.sh
RUN chmod 0755 /app/start.sh && mkdir /data && chown 10001:10001 /data && chmod -R a+rX /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHON_DOTENV_DISABLED=1 PUBLIC_DEMO=1
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["/app/start.sh"]
