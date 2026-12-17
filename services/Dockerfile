# syntax=docker/dockerfile:1
# One Dockerfile for all three services: docker build --build-arg SERVICE=order-service services/
# Stage 1 compiles with Maven; stage 2 is a small JRE image + the OpenTelemetry Java agent.

FROM maven:3.9-eclipse-temurin-17 AS build
ARG SERVICE
WORKDIR /build
COPY ${SERVICE}/pom.xml pom.xml
# Download dependencies first so code changes don't re-download them. The cache mount
# shares ~/.m2 between the three service builds.
RUN --mount=type=cache,target=/root/.m2 mvn -B -q dependency:go-offline
COPY ${SERVICE}/src src
RUN --mount=type=cache,target=/root/.m2 mvn -B -q package -DskipTests

FROM eclipse-temurin:17-jre
ARG OTEL_AGENT_VERSION=2.34.0
# The OTel agent instruments Spring MVC, HTTP clients, JDBC and logging at startup,
# with no code changes, and sends traces + logs to the OTel Collector.
ADD https://github.com/open-telemetry/opentelemetry-java-instrumentation/releases/download/v${OTEL_AGENT_VERSION}/opentelemetry-javaagent.jar /otel/opentelemetry-javaagent.jar
COPY --from=build /build/target/app.jar /app/app.jar
EXPOSE 8080
ENTRYPOINT ["java", "-jar", "/app/app.jar"]
