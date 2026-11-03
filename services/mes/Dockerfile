FROM eclipse-temurin:25-jdk AS build
WORKDIR /src
COPY services/mes/MesServer.java .
RUN javac --release 25 --add-modules jdk.httpserver -d /out MesServer.java

FROM eclipse-temurin:25-jre
WORKDIR /app
COPY --from=build /out/ ./
USER 10001:10001
EXPOSE 8081
ENTRYPOINT ["java", "--add-modules", "jdk.httpserver", "MesServer"]
