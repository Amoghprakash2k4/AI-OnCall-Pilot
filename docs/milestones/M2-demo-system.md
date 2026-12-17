# Milestone 2: Demo services and observability

> **Goal:** a small, realistic system that the agent can investigate.
> **Status:** done 2026-12-17. All "Done when" checks passed on the real machine (§7).

## 1. What was built, in one paragraph

Three Spring Boot 3.5 services (gateway → order → payment, plus Postgres), each
instrumented with the OpenTelemetry Java agent (traces + logs), Micrometer (Prometheus
metrics) and JSON logs carrying `traceId`/`spanId`. A Docker Compose stack runs them with
Prometheus (3 alert rules), Grafana (one dashboard per service), Loki (logs), Jaeger
(traces), an OpenTelemetry Collector that routes traces and logs, and k6 sending a steady
20 requests/second. A deploy script restarts a service with a new version/config and
records it in `deploys/history.jsonl`. This milestone has no AI code. It builds the
system the agent will investigate in M3.

## 2. Architecture

```mermaid
flowchart LR
    K6["k6 loadgen<br/>20 req/s"] --> GW

    subgraph App["Demo services (Spring Boot 3.5, Java 17)"]
        GW["gateway-service<br/>:8090"] -->|"HTTP, timeout 10s<br/>circuit breaker"| OS["order-service<br/>:8091"]
        OS -->|"HTTP, timeout 2s<br/>circuit breaker"| PS["payment-service<br/>:8092"]
        OS -->|"JDBC, Hikari pool 10"| PG[("Postgres<br/>:5433")]
    end

    subgraph Obs["Observability"]
        COL["OTel Collector"]
        J[("Jaeger<br/>:16686")]
        L[("Loki<br/>:3100")]
        P[("Prometheus<br/>:9090<br/>+ alerts.yml")]
        G["Grafana<br/>:3001"]
    end

    App -- "traces + logs (OTLP)<br/>from the OTel Java agent" --> COL
    COL -- traces --> J
    COL -- logs --> L
    P -- "scrapes /actuator/prometheus<br/>every 5s" --> App
    G --> P
    G --> L
    G -. "trace links" .-> J
```

Three signals, three paths:

| Signal | Produced by | Path | Stored in | Answers |
|---|---|---|---|---|
| **Metrics** | Micrometer | Prometheus **pulls** `/actuator/prometheus` | Prometheus | "Is something wrong? How bad? Since when?" |
| **Traces** | OTel Java agent | agent **pushes** OTLP → Collector | Jaeger | "Where in the call chain is the time/error?" |
| **Logs** | Logback (+ OTel agent) | agent pushes OTLP → Collector, **and** JSON on stdout | Loki | "What exactly happened in that request?" |

## 3. Concepts, explained

### 3.1 How a traceId links a log line to a trace
```mermaid
sequenceDiagram
    participant K as k6
    participant G as gateway-service
    participant O as order-service
    participant P as payment-service
    K->>G: POST /api/orders
    Note over G: OTel agent starts a trace:<br/>traceId=a409… spanId=G1<br/>puts both in the logging MDC
    G->>O: POST /orders<br/>header traceparent: 00-a409…-G2-01
    Note over O: agent reads traceparent → same traceId,<br/>new span (parent = G2)
    O->>P: POST /charge<br/>traceparent: 00-a409…-O3-01
    Note over P: same traceId again
    P-->>O: 200
    O-->>G: 201
    G-->>K: 201
```
1. The agent creates a **trace** for each incoming request. A trace is a tree of **spans**,
   one per unit of work (HTTP handler, outgoing call, SQL query). Every span in a trace shares one
   **traceId**.
2. On outgoing HTTP calls the agent adds a `traceparent` header (W3C Trace Context
   standard), so the next service continues **the same trace**.
3. The agent also writes the current `traceId`/`spanId` into the logging context (MDC).
   Spring's JSON log format includes the MDC in every line:
   ```json
   {"message":"POST /orders id=1163 customerId=3377 completed in 61ms","level":"INFO",
    "traceId":"a40972b012999a230fffe71cccaf1c6c","spanId":"7d57fb6898ce87b9"}
   ```
4. So: find an error log → take its `traceId` → open that trace in Jaeger → see which
   span was slow or failed. And the reverse: slow span → its traceId → all its logs in
   Loki (`{service_name="order-service"} | trace_id="a409…"`). The agent will do exactly
   this in M3.

We named the keys `traceId`/`spanId` via `OTEL_INSTRUMENTATION_COMMON_LOGGING_TRACE_ID`
(the agent's default is `trace_id`). Logs that reach Loki via OTLP carry it as
`trace_id` metadata, the OTel convention.

### 3.2 The OTel Java agent (zero-code instrumentation)
`java -javaagent:opentelemetry-javaagent.jar -jar app.jar`. At startup the agent rewrites
library classes (Spring MVC, `HttpURLConnection`, JDBC, Hibernate, Logback) so they
create spans and propagate context automatically. Our Java code has **no tracing
code at all**, yet one POST produces 15 spans including each SQL statement.
It is attached through `JAVA_TOOL_OPTIONS` in docker-compose, so the jar itself is unchanged.

### 3.3 Timeouts and the circuit breaker
Every outbound call has a **connect timeout (1 s)** and a **read timeout** (gateway →
order 10 s, order → payment 2 s). Without a timeout, a hung dependency holds a
Tomcat thread forever, and when all 200 threads are waiting, the service is down too.

A **circuit breaker** stops calling a dependency that keeps failing:

```mermaid
stateDiagram-v2
    [*] --> CLOSED
    CLOSED --> OPEN: ≥50% of last 20 calls failed<br/>(after at least 10 calls)
    OPEN --> HALF_OPEN: after 10s
    HALF_OPEN --> CLOSED: 5 trial calls succeed
    HALF_OPEN --> OPEN: trial calls fail
    note right of OPEN: calls fail instantly with<br/>CallNotPermittedException → 503<br/>(no waiting, no load on the broken service)
```
4xx responses are **ignored** by the breaker (a bad request doesn't mean the dependency is
broken). We saw the breaker work live: when payment-service stopped, order-service logged
`CircuitBreaker 'payment-service' is OPEN and does not permit further calls`.

### 3.4 PromQL for each alert rule
```promql
# HighErrorRate: share of requests answered with 5xx over the last minute, per service
sum by (service) (rate(http_server_requests_seconds_count{job="services", uri!~"/actuator.*", status=~"5.."}[1m]))
  /
sum by (service) (rate(http_server_requests_seconds_count{job="services", uri!~"/actuator.*"}[1m]))
  > 0.05                                                    # for: 1m

# HighLatency: 99th percentile latency from histogram buckets, per service
histogram_quantile(0.99,
  sum by (service, le) (rate(http_server_requests_seconds_bucket{job="services", uri!~"/actuator.*"}[1m]))
) > 1                                                       # for: 1m

# ServiceDown: Prometheus could not scrape the target
up{job="services"} == 0                                     # for: 30s
```
- `http_server_requests_seconds_count` is a **counter** (it only goes up). `rate(...[1m])`
  turns it into per-second requests averaged over the last minute.
- `_bucket` series count requests faster than each bucket bound `le` ("less or equal").
  `histogram_quantile` estimates the p99 from them. They only exist because we enabled
  `percentiles-histogram` in `application.yml`.
- `uri!~"/actuator.*"` drops health checks and scrapes, which are fast and always succeed and would
  hide real problems.
- `for: 1m` means the condition must hold for a full minute. Alert states:
  `inactive → pending` (condition true) `→ firing` (true for the whole `for`).
- The `service` label comes from Prometheus's scrape config. A `version` label is on
  every metric too (`management.metrics.tags.version`), so a bad deploy shows as errors
  on the new version only.

### 3.5 Why the alert fires on the wrong service (on purpose)
When payment-service stopped:

```mermaid
gantt
    dateFormat  X
    axisFormat  %M:%S
    title Alerts after "docker compose stop payment-service" at 00:00 (measured)
    section payment-service
    ServiceDown pending      :06, 30s
    ServiceDown FIRING       :crit, 36, 84s
    section gateway-service
    HighErrorRate pending    :16, 61s
    HighErrorRate FIRING     :crit, 77, 43s
    section order-service
    HighErrorRate pending    :57, 60s
    HighErrorRate FIRING     :crit, 117, 10s
```
The gateway alert says **98.6%** errors and order-service **70%**. The gateway's own
circuit breaker on order-service opened too, so even reads failed fast. An on-call engineer
paged for "gateway HighErrorRate" has to trace the problem two hops down to payment-service.
That is the job of the agent's system-prompt rule "the alerting service is often not the
cause".

### 3.6 Logs: why not Promtail
The plan named Promtail, which reads container log files and ships them to Loki. Promtail
reached **end-of-life in 2026**. Instead, the OTel agent already captures every Logback
event, so it sends logs over the same OTLP connection as traces, the Collector forwards
them to Loki's native OTLP endpoint, and each log record arrives already linked to its
`trace_id`. This means one pipeline instead of two, no Docker-socket access, and no regex parsing.
Logs also still go to stdout as JSON (`docker logs`).

## 4. File walkthrough

| File | What it does | What breaks if you remove it |
|---|---|---|
| `services/pom.xml` | Maven aggregator: `mvn -f services/pom.xml verify` builds all 3 | One command per service |
| `services/*/pom.xml` | Spring Boot 3.5.16 parent; web, actuator, Prometheus registry, validation; Resilience4j + AOP (gateway, order); JPA + Postgres (order) | — |
| `services/Dockerfile` | One multi-stage build for all 3 (`--build-arg SERVICE=…`): Maven build → JRE image + OTel agent | No images |
| `…/VersionController.java` | `GET /version` from `VERSION` env | Agent can't compare running vs deployed version |
| `gateway/OrderClient.java`, `order/PaymentClient.java` | Outbound HTTP with timeouts + `@CircuitBreaker`; logs every call with duration; maps failures to 502/503/504 | No timeouts → thread exhaustion on a slow dependency |
| `*/ApiErrorHandler.java`, `DownstreamException.java` | Downstream failures → RFC 7807 JSON errors naming the dependency | Generic 500s with no hint of the cause |
| `order/OrderService.java` | PENDING → charge → PAID/FAILED; **no transaction across the payment call** | Holding a DB connection during the payment call (a classic pool-exhaustion bug) |
| `order/OrderEntity.java`, `OrderRepository.java` | `orders` table via JPA | — |
| `payment/FaultSettings.java`, `AdminController.java` | Delay + failure rate from env, changeable at runtime via `PUT /admin/fault` | No way to inject payment faults (M4) |
| `*/application.yml` | Metrics tags + histograms, JSON logs, Tomcat metrics, breaker config, fault knobs from env | — |
| `infra/docker-compose.yml` | The whole system; `restart: "no"` so a stopped service stays down | — |
| `infra/env/*.env` | Default config per service (committed) | — |
| `infra/runtime/*.env` | Overrides written by deploys (git-ignored) | Deploys can't change config |
| `infra/prometheus/prometheus.yml`, `alerts.yml` | Scrape every 5 s; 3 alert rules | No alerts → nothing to investigate |
| `infra/otel-collector/config.yaml` | OTLP in → traces to Jaeger, logs to Loki | No traces or logs stored |
| `infra/grafana/provisioning/*` | Prometheus + Loki data sources; trace-id links to the Jaeger UI | Manual Grafana setup |
| `infra/grafana/dashboards/*.json` | Generated dashboards (rate, errors, p50/95/99, heap, threads, CPU, outbound latency, breaker, DB pool, logs) | — |
| `scripts/generate_dashboards.py` | Builds the 3 dashboard JSONs from one panel list | Editing 3 × 500 lines of JSON by hand |
| `infra/load/k6.js` | 20 req/s, fixed arrival rate, 70% create / 30% read | No traffic → no metrics → no alerts |
| `scripts/deploy.sh`, `scripts/deploy.py` | Write overrides → recreate container → append `deploys/history.jsonl` | No deploy history for the agent |
| `tests/test_deploy.py` | Override merging, rollback with `--reset`, history format | — |
| Java tests (9) | Fault validation, order state machine with mocks, gateway web layer + error mapping | — |
| `.github/workflows/ci.yml` | New `java` job: `mvn verify` on JDK 17 | — |

## 5. How to run

```bash
make up            # build + start (first build ~3-5 min)
make urls          # where everything is
make ps            # container states
make logs S=order-service
make java-test     # Java unit tests (needs local Maven)

# Inject the Done-when fault by hand and watch http://localhost:9090/alerts
docker compose -f infra/docker-compose.yml stop payment-service
docker compose -f infra/docker-compose.yml start payment-service

# Deploy with a config change, then roll back
scripts/deploy.sh payment-service 1.0.1 PAYMENT_DELAY_MS=1500
scripts/deploy.sh payment-service 1.0.0 --reset
cat deploys/history.jsonl

# Change payment behaviour live, without a deploy
curl -X PUT localhost:8092/admin/fault -H 'Content-Type: application/json' \
     -d '{"delayMs": 3000, "failureRate": 0.0}'
```

## 6. Results (2026-12-17)

| Check | Result |
|---|---|
| `make up` starts everything | ✅ 10 containers; services answer `/version` |
| Live traffic | ✅ 19.98 req/s at the gateway (via Grafana's query API), all 2xx, p99 60-90 ms |
| Every dashboard metric exists | ✅ Tomcat, Hikari, Resilience4j, JVM, CPU, client histograms |
| JSON logs with traceId/spanId | ✅ stdout and Loki (`trace_id` metadata, `severity_text`) |
| One trace spans 3 services | ✅ gateway `POST /api/orders` → order `POST /orders` (+ JPA/SQL spans) → payment `POST /charge` |
| Stop payment-service → alert < 2 min | ✅ ServiceDown firing at **t+36 s**; gateway HighErrorRate at t+77 s; order at t+117 s |
| Recovery | ✅ all alerts cleared ~45 s after restart; breaker back to CLOSED |
| Deploy + rollback recorded | ✅ two lines in `deploys/history.jsonl` with version, previous version, changed config |

## 7. Problems hit during bring-up (and fixes)

| Symptom | Cause | Fix |
|---|---|---|
| k6 exited 255: `unknown flag: --no-summary` | k6 v2 removed the flag | Dropped it |
| Collector: `"otlp" alias is deprecated` and `batch processor is deprecated` | Collector 0.167 renamed exporters to `otlp_grpc`/`otlp_http`; batching moved into exporters | Renamed; `sending_queue.batch` |
| Grafana Jaeger data source: 404 | Jaeger 2.23 removed the legacy `/api/*` JSON API (`/jaeger/api/...` returns the UI's HTML, not JSON) | Removed the data source; Loki trace IDs link to the Jaeger UI; agent will use `/api/v3` (D-024) |
| YAML: service-specific `app:` keys nested under `logging:` | Copy-paste structure bug | One `app:` block per file; verified by parsing |

## 8. Known gaps

- **Actuator scrapes create traces** (one span every 5 s per service). They are harmless, but they add noise
  in Jaeger searches. The M3 trace tool filters by operation.
- **Grafana can't show traces inline** (see D-024). Use the Jaeger UI.
- Faults beyond payment delay/failure (DB slow, pool size, memory leak, CPU hog, bad
  deploy bug) need more knobs. Pool size, timeouts and URLs already come from env. The rest
  comes in M4.

## 9. Try this to learn

1. `curl -X PUT localhost:8092/admin/fault -d '{"delayMs":1500,"failureRate":0}' -H 'Content-Type: application/json'`.
   p99 crosses 1 s but stays under the 2 s timeout: **HighLatency** without errors. Then try
   2500 ms: timeouts → errors → breaker opens → latency *drops* (fail fast) while errors
   rise. Watch both in Grafana.
2. Open a trace in Jaeger and find the SQL spans. Compare their duration with the
   whole request.
3. In Grafana Explore → Loki: `{service_name="order-service"} | detected_level="error"`,
   then click a log line's "Open trace in Jaeger".

## 10. Interview questions this milestone prepares you for

- **"How do logs and traces connect?"** W3C `traceparent` propagation across services; the
  OTel agent puts the traceId into the MDC, so every log line carries it; Loki stores it as
  metadata; you pivot from a log to the trace and back.
- **"Why a circuit breaker if you already have timeouts?"** Timeouts bound each call. The
  breaker stops making calls that will almost certainly fail, freeing threads and
  giving the dependency room to recover. Show the measured cascade.
- **"Why didn't you hold the transaction across the payment call?"** It would pin a pool
  connection for up to 2 s per order. A slow payment-service would then exhaust the DB
  pool, and a downstream problem would look like a database problem.
- **"Why OTel Collector instead of sending straight to Jaeger/Loki?"** One place to
  batch, limit memory and route; swap backends without touching services.

## 11. Decisions made in this milestone

[`docs/DECISIONS.md`](../DECISIONS.md), entries D-020 to D-029.
