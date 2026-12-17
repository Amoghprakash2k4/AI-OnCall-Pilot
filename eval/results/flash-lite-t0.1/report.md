# Eval: flash-lite-t0.1

Agent **GEMINI/gemini-3.5-flash-lite** at temperature 0.1; judge openai/gpt-oss-120b. 50 runs, 2026-12-17 09:57 to 11:19 UTC.

## Summary

| runs | correct | service | category | fix_ok | grounded | median steps | median time | mean tokens | brier |
|---|---|---|---|---|---|---|---|---|---|
| 50 | 64% | 100% | 90% | 70% | 80% | 4 | 49s | 20,778 | 0.390 |

## Per scenario

| scenario | correct | service | category | categories given | mean conf | steps | time |
|---|---|---|---|---|---|---|---|
| payment_latency | 4/5 | 100% | 100% | downstream_failure×5 | 1.00 | 5 | 57s |
| payment_errors | 2/5 | 100% | 100% | downstream_failure×5 | 0.99 | 7 | 80s |
| payment_down | 5/5 | 100% | 100% | downstream_failure×5 | 1.00 | 3 | 34s |
| bad_deploy | 3/5 | 100% | 100% | bad_deploy×5 | 0.98 | 6 | 70s |
| db_lock | 0/5 | 100% | 20% | resource_exhaustion×4, db_slow×1 | 1.00 | 4 | 43s |
| wrong_payment_url | 5/5 | 100% | 100% | config_error×5 | 1.00 | 4 | 44s |
| gateway_timeout | 5/5 | 100% | 100% | config_error×5 | 0.98 | 5 | 54s |
| memory_leak | 1/5 | 100% | 100% | resource_exhaustion×5 | 0.95 | 4 | 44s |
| cpu_hog | 2/5 | 100% | 80% | resource_exhaustion×4, unknown×1 | 0.79 | 9 | 118s |
| noisy_but_healthy | 5/5 | 100% | 100% | unknown×5 | 0.20 | 4 | 42s |

## Calibration

| confidence | runs | actually correct |
|---|---|---|
| 0.00-0.50 | 6 | 83% |
| 0.50-0.80 | 0 | n/a |
| 0.80-0.95 | 1 | 0% |
| 0.95-1.00 | 43 | 63% |

Mean confidence when correct: 0.86; when wrong: 0.93. Brier score: 0.390.

## Runs that were not correct

- **payment_latency** run 4 (`20261217-100022-aa8da7`): said `payment-service` / `downstream_failure` (conf 1.00), judge: partial.
  - Agent: payment-service is intrinsically slow, spending ~1.5s per request processing charges (evident from logs and traces showing 99% self-time in payment-service 'POST /charge').
  - Judge: The agent correctly pinpointed payment-service as the source of latency, but described it as intrinsically slow instead of identifying the runtime configuration change that caused the 1.5 s delay, so the root‑cause claim is only partially correct. The suggested fix is only an investigation step and would not directly restore the proper setting, thus it is not a sufficient fix. All evidence cited is present in the provided tool outputs.
- **payment_errors** run 2 (`20261217-100732-333bd3`): said `payment-service` / `downstream_failure` (conf 0.95), judge: partial.
  - Agent: payment-service is failing requests with HTTP 500 due to payment processor errors, causing order-service and gateway-service to fail via circuit breaker propagation.
  - Judge: The agent correctly identified payment-service as the faulty component, but blamed payment‑processor errors instead of the injected 50% failure‑rate setting, so the mechanism is only partially correct; the suggested fix only calls for investigation and would not revert the failure injection, so it would not resolve the incident, while all cited evidence is present in the tool outputs.
- **payment_errors** run 3 (`20261217-100857-1f94a4`): said `payment-service` / `downstream_failure` (conf 1.00), judge: partial.
  - Agent: payment-service is experiencing internal errors (returning 500s on /charge), which causes order-service to fail order creation, open its circuit breaker, and subsequently cause gateway-service to fail with 5xx/503 errors and open its own circuit breaker.
  - Judge: The agent correctly identified payment‑service as the faulty component, but described the cause only as generic internal errors rather than the injected 50 % failure‑rate configuration, so the mechanism is vague. The suggested fix to investigate logs is a reasonable first step but does not directly revert the faulty configuration, so it would not immediately resolve the incident.
- **payment_errors** run 4 (`20261217-100944-9921b0`): said `payment-service` / `downstream_failure` (conf 1.00), judge: partial.
  - Agent: payment-service is failing payment requests with internal errors ('Payment processor error'), which causes order-service to fail order creation and trips circuit breakers upstream up to gateway-service.
  - Judge: The agent correctly identified payment‑service as the faulty component, but described the mechanism as generic internal errors rather than the injected 50 % failure rate, so the root‑cause label is partial. The suggested fix to investigate logs is a reasonable first step, and all cited evidence appears in the tool outputs.
- **bad_deploy** run 1 (`20261217-102309-76f44d`): said `order-service` / `bad_deploy` (conf 1.00), judge: partial.
  - Agent: A newly deployed version (1.1.0) of order-service contains a bug causing a NullPointerException ("Cannot read field 'scale' because parameter1 is null") during order creation, resulting in 5xx errors.
  - Judge: The agent correctly pinpointed order‑service as the component and that a new deploy caused a NullPointerException, but the described NPE (reading "scale") does not match the ground‑truth coupon‑SAVE10 bug, so the mechanism is only partially right. Rolling back to 1.0.0 would resolve the incident, but the claim about the deploy timing relative to the alert is not directly shown in the tool outputs, making the evidence not fully grounded.
- **bad_deploy** run 2 (`20261217-102439-e21ad3`): said `order-service` / `bad_deploy` (conf 1.00), judge: partial.
  - Agent: A newly deployed version (1.1.0) of order-service contains a code bug causing a NullPointerException when processing order requests (specifically failing on field 'scale'), leading to 5xx errors returned to gateway-service.
  - Judge: The agent correctly identified order‑service as the faulty component and that a code bug caused NullPointerExceptions, but it mis‑described the specific mechanism (field "scale" instead of the coupon‑related bug), so the root‑cause label is only partially correct. The suggested rollback fix is appropriate. One evidence item (the timing claim about the alert start) is not present in the tool outputs, so not all evidence is grounded.
- **db_lock** run 1 (`20261217-103246-a2a10e`): said `order-service` / `resource_exhaustion` (conf 1.00), judge: partial.
  - Agent: order-service's database connection pool (HikariCP) is fully exhausted (active 10/10, pending requests), causing transaction creation failures and 5xx errors across requests.
  - Judge: The agent named the right service but blamed connection‑pool exhaustion as the root cause, missing the exclusive lock on the orders table that actually blocks writes. Increasing the pool size would not resolve the lock, and one evidence item adds an unsupported causal claim, so the evidence is not fully grounded.
- **db_lock** run 2 (`20261217-103314-924a38`): said `order-service` / `resource_exhaustion` (conf 1.00), judge: partial.
  - Agent: order-service is suffering from database connection exhaustion (all 10 HikariCP connections are active and requests are timing out waiting for a connection), causing 5xx errors that trip the circuit breaker in gateway-service.
  - Judge: The agent named the right service but described the cause as generic connection‑pool exhaustion, missing the exclusive lock that actually blocked writes, so the root‑cause is only partially correct; the suggested fix of enlarging the pool would not address the lock and could be harmful, while all cited evidence is present in the tool outputs.
- **db_lock** run 3 (`20261217-103417-41670d`): said `postgres` / `db_slow` (conf 1.00), judge: partial.
  - Agent: order-service is failing 100% of requests because its database connection pool (HikariCP) is completely exhausted (active=10/10), causing database connection timeouts and transaction creation failures.
  - Judge: The agent identified pool exhaustion in order-service, which is a symptom of the lock, but did not pinpoint the exclusive lock on the orders table as the true cause; the suggested fix (investigate queries or increase pool size) would not resolve the lock. All cited evidence matches the tool outputs.
- **db_lock** run 4 (`20261217-103505-c262ec`): said `postgres` / `resource_exhaustion` (conf 1.00), judge: partial.
  - Agent: order-service has exhausted its HikariCP database connection pool (max 10 connections all active), causing all database transactions to time out and fail with 5xx errors, which in turn triggered the gateway-service circuit breaker.
  - Judge: The agent identified the exhausted DB pool in order‑service, which is a symptom of the true cause (a long‑running lock in Postgres), so the root‑cause label is only partially correct. The suggested fix of increasing the pool size would not remove the blocking lock, so it is not an appropriate fix. One evidence item (the slow‑trace description) adds a causal claim not present in the tool output, making the evidence not fully grounded.
- **db_lock** run 5 (`20261217-103550-41a502`): said `order-service` / `resource_exhaustion` (conf 1.00), judge: partial.
  - Agent: order-service is experiencing database connection pool exhaustion (max pool size of 10 is fully utilized and timing out), causing all order creation requests and database operations to fail with transaction exceptions.
  - Judge: The agent correctly noted that order-service's DB pool is exhausted, but it missed the true mechanism—a long-running transaction holding an exclusive lock on the orders table. Increasing the pool size would not resolve the lock, so the fix is not appropriate. Additionally, the evidence claim that the exception is "due to DB connection pool exhaustion" is not directly supported by the tool output.
- **memory_leak** run 1 (`20261217-105739-943145`): said `order-service` / `resource_exhaustion` (conf 0.95), judge: partial.
  - Agent: order-service is experiencing resource exhaustion with high memory usage (100% heap used in Tenured Gen), likely due to a memory leak or insufficient heap sizing under steady load.
  - Judge: The agent correctly pinpointed order‑service but described the cause only vaguely ("likely due to a memory leak or insufficient heap sizing"), mixing the true mechanism with an alternative, so the root‑cause label is partial. The suggested fix (heap‑dump investigation) matches the ground‑truth remedy and is a sensible first step, and all cited evidence is present in the tool outputs.
- **memory_leak** run 2 (`20261217-105821-8d4e65`): said `order-service` / `resource_exhaustion` (conf 0.95), judge: partial.
  - Agent: order-service is experiencing high heap memory usage (98% of max heap) due to memory accumulation in the Tenured Gen space, likely driven by a memory leak or insufficient heap allocation under steady load.
  - Judge: The agent identified the correct component (order-service) but mixed the memory‑leak mechanism with a possible heap‑size mis‑configuration, making the root‑cause claim only partially accurate. The suggested fix (restart or investigate leak) would address the issue and the evidence cited matches the tool outputs.
- **memory_leak** run 3 (`20261217-105907-ed94a7`): said `order-service` / `resource_exhaustion` (conf 0.95), judge: partial.
  - Agent: order-service is suffering from JVM heap exhaustion (Tenured Gen at ~100% capacity), leading to frequent major Garbage Collection pauses and high memory usage.
  - Judge: The agent identified the correct component (order‑service) and noted severe heap/GC pressure, but described the cause as generic heap exhaustion rather than explicitly naming a memory leak, which is the ground‑truth mechanism. The suggested actions (heap dump analysis and possible heap increase) are sensible first steps toward fixing the leak, and all cited evidence matches the provided tool outputs.
- **memory_leak** run 5 (`20261217-110124-883e39`): said `order-service` / `resource_exhaustion` (conf 0.95), judge: partial.
  - Agent: order-service is experiencing resource exhaustion with high heap memory usage (97.6% of max heap), leading to frequent garbage collection pauses and elevated memory pressure.
  - Judge: The agent identified the correct service but described the problem as generic resource exhaustion rather than the specific memory leak, so the mechanism is only partially correct. The suggested investigation of leaks is a sensible first step and the evidence cited matches the tool outputs.
- **cpu_hog** run 1 (`20261217-110447-47eacb`): said `payment-service` / `resource_exhaustion` (conf 0.95), judge: partial.
  - Agent: payment-service experienced high CPU usage (reaching 98%+) due to resource exhaustion/spike in CPU load.
  - Judge: The agent identified the correct service but only described a generic CPU spike/resource exhaustion, not the specific runaway background job, so the root cause is only partially correct. The suggested fix of monitoring/scaling does not address the immediate need to restart and profile the service, so it would not resolve the incident.
- **cpu_hog** run 4 (`20261217-111028-cc0dee`): said `payment-service` / `unknown` (conf 0.20), judge: partial.
  - Agent: payment-service has 100% CPU usage, but no errors, slow traces, or resource exhaustion indicators are present.
  - Judge: The agent correctly identified payment‑service as the problematic component but mischaracterised the cause, claiming no resource‑exhaustion signs while the true issue is a CPU‑saturating background job. The suggested fix (just monitor) would not resolve the immediate CPU hog, so it is not an adequate fix. All cited evidence (CPU 100% and metric showing a jump to 1.0) is present in the tool outputs.
- **cpu_hog** run 5 (`20261217-111214-148509`): said `payment-service` / `resource_exhaustion` (conf 0.90), judge: partial.
  - Agent: payment-service is experiencing high CPU usage (99.3%) due to heavy request load on POST /charge under steady traffic without errors or memory issues.
  - Judge: The agent pinpointed the right service (payment‑service) but misattributed the CPU saturation to request load instead of the runaway background job, so the root‑cause label is partial. The suggested scaling/re‑limit fix would not eliminate the background job causing the hog, making the fix unsuitable. All three evidence statements are directly supported by the provided tool outputs.

Scenarios: `payment_latency` = payment-service becomes slow (1.5 s per charge); `payment_errors` = payment-service fails half of the charges; `payment_down` = payment-service is down; `bad_deploy` = order-service 1.1.0 ships a coupon bug; `db_lock` = a long-running migration locks the orders table; `wrong_payment_url` = order-service deployed with a wrong PAYMENT_URL; `gateway_timeout` = gateway-service deployed with a 40 ms timeout to order-service; `memory_leak` = order-service leaks memory; `cpu_hog` = payment-service CPU saturated by a runaway background job; `noisy_but_healthy` = alarming error logs, but nothing is broken


## Human audit of the judge (2026-12-17)

Every non-correct verdict above was read against the run transcript.
- **Disagree (2 runs): bad_deploy runs 1 and 2.** The agent quoted the real exception
  (`Cannot read field "scale" because ... is null`, which is what the null coupon rate causes
  in `BigDecimal.multiply`). The ground truth didn't mention that message, so the judge
  saw a "different bug". Ground truth fixed; judge revision 2.
- **Agree (14 runs):** the agent named the right service but not the mechanism or trigger:
  pool exhaustion instead of the table lock (db_lock ×5), "leak or heap too small"
  (memory_leak ×4), "internal errors" without finding the failure-rate change in WARN logs
  (payment_errors ×3, payment_latency ×1), CPU "from request load" (cpu_hog ×3).
- **evidence_grounded = false** was partly a judge-input bug: the judge did not see the
  alert's start time, which the agent did see and cited. Fixed in judge revision 2.

**Audited headline: 34/50 = 68% correct** (judge rev 1: 32/50 = 64%).
Regrading all 50 runs with judge revision 2 hit Groq's free daily token cap (200k
tokens/day); `uv run python -m eval.run --name flash-lite-t0.1 --rejudge` finishes it.
