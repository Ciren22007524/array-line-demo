FROM eclipse-temurin:25-jdk AS build
WORKDIR /src
COPY build/deps/sqlite-jdbc.jar /deps/sqlite-jdbc.jar
RUN echo '29eda0d1e5ab235b0f1baad05c531106c59c4a72c92a51a4b9c1a4e4c84abffe  /deps/sqlite-jdbc.jar' | sha256sum -c -
COPY services/mes/MesServer.java .
RUN javac --release 25 --add-modules jdk.httpserver -d /out MesServer.java
# Load the verified native library from the image; /tmp may remain noexec.
RUN mkdir /native \
    && sqlite_platform="$(java -cp /deps/sqlite-jdbc.jar org.sqlite.util.OSInfo)" \
    && jar --extract --file /deps/sqlite-jdbc.jar --dir /native "org/sqlite/native/$sqlite_platform/libsqlitejdbc.so" \
    && cp "/native/org/sqlite/native/$sqlite_platform/libsqlitejdbc.so" /native/libsqlitejdbc.so

FROM eclipse-temurin:25-jre
WORKDIR /app
COPY --from=build /out/ ./
COPY --from=build /deps/sqlite-jdbc.jar /app/lib/sqlite-jdbc.jar
COPY --from=build /native/libsqlitejdbc.so /app/native/libsqlitejdbc.so
RUN chmod 0755 /app/native && chmod 0644 /app/native/libsqlitejdbc.so \
    && chmod 0755 /app/lib && chmod 0644 /app/lib/sqlite-jdbc.jar \
    && mkdir /data && chown 10001:10001 /data
ENV MES_DB_PATH=/data/mes.sqlite
USER 10001:10001
EXPOSE 8081
ENTRYPOINT ["java", "--enable-native-access=ALL-UNNAMED", "-Dorg.sqlite.lib.path=/app/native", "--add-modules", "jdk.httpserver", "-cp", "/app:/app/lib/*", "MesServer"]
