FROM maven:3.9.12-eclipse-temurin-21 AS build
WORKDIR /build
COPY pom.xml .
COPY src src
RUN mvn -B -q -DskipTests package
FROM 373514675861.dkr.ecr.ap-northeast-2.amazonaws.com/barofit-otel-agent:2.34.0-da44154@sha256:af8b722f05864c8744a75b37c1e82435fba46df0ed1a968e42cfbd79db455ec3 AS agent
FROM eclipse-temurin:21-jre-alpine
WORKDIR /app
COPY --from=build /build/target/classes /app/classes
COPY --from=build /build/target/dependency /app/lib
COPY --from=agent /opt/otel/opentelemetry-javaagent.jar /app/agent.jar
USER 10001:10001
ENTRYPOINT ["java", "-XX:MaxRAMPercentage=35", "-XX:+UseSerialGC", "-javaagent:/app/agent.jar", "-cp", "/app/classes:/app/lib/*", "com.barofit.tracing.Verification"]
