# services/

Three Spring Boot 3 demo services (Java 17, Maven), built in Milestone 2:
`gateway-service` -> `order-service` (Postgres) -> `payment-service`.
Instrumented with OpenTelemetry (traces), Micrometer (Prometheus metrics) and JSON logs
carrying `traceId`/`spanId`.
