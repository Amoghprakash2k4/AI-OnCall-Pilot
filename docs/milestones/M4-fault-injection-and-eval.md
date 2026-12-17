# Milestone 4: Fault injection and evaluation

> **Goal:** stop judging the agent by two hand-picked demos. Break the system in 10
> known ways, let the agent investigate each one 5 times, and score every answer
> automatically, so we have **numbers** (accuracy, time, cost, calibration) that are
> honest enough to put on a resume.
> **Status:** done 2026-12-17. 50 runs: **100% right service, 64% fully correct (68% after
> auditing the judge), median 49 s**. Details in §7.

## 1. What was built, in one paragraph

Ten **fault scenarios** (`faults/scenarios/*.yaml`), each saying how to break the demo
system, how to undo it, which alert should fire, and what the right answer is. Small
**fault hooks** in the Java services make the harder faults possible: a buggy version, a
memory leak, a CPU hog, and alarming-but-harmless logs. `faults/inject.py` checks a
scenario by hand. `eval/run.py` runs the whole evaluation: inject → wait for the real
alert → run the agent 5 times → **judge** each answer with a second LLM → score → undo →
wait until healthy. It is resumable, because LLM quotas run out. `eval/report.py` turns
the results into a Markdown report, or a comparison of several evals.

## 2. Architecture

```mermaid
flowchart TB
    subgraph SCEN["faults/scenarios/*.yaml"]
        Y["inject · undo · alert · expected answer"]
    end
    RUN["eval/run.py"] --> SCEN
    RUN -->|"1. inject<br/>(HTTP knob, deploy, docker stop, psql lock)"| SYS
    subgraph SYS["Demo system (M2)"]
        G[gateway] --> O[order] --> P[payment]
        O --> DB[(Postgres)]
    end
    SYS --> PROM[(Prometheus alerts)]
    RUN -->|"2. wait until FIRING"| PROM
    RUN -->|"3. x5: investigate(alert)"| AG["Agent (M3)<br/>Gemini Flash-Lite"]
    AG -->|tools| SYS
    AG -->|RunRecord| SC["eval/score.py<br/>exact match: service, category"]
    AG -->|RunRecord| J["eval/judge.py<br/>Groq gpt-oss-120b"]
    J -->|Verdict| SC
    SC -->|"EvalRow, appended at once"| R[("eval/results/&lt;name&gt;/results.jsonl")]
    RUN -->|"4. undo, wait for no alerts"| SYS
    R --> REP["eval/report.py → report.md"]
```

## 3. Concepts, explained

### 3.1 Why evaluate an agent at all
An LLM agent is **non-deterministic**: the same incident can give a different answer on
another run, and a prompt change that fixes one case can break three others. Two live
demos (M3) prove the loop works, not that it is *reliable*. An eval is the agent's test
suite: a fixed set of cases with known answers, run many times, with scores you can compare
before and after every change. Without one, "I improved the prompt" is a feeling. With
one, it's a number.

### 3.2 Ground truth by construction
Normally the hardest part of evaluating root-cause analysis is knowing the true cause.
Here we **caused** it, so we know. Each scenario stores the accepted services, the
accepted categories, a reference root cause and a reference fix.

### 3.3 Exact match vs LLM-as-judge
| What | How it's scored | Why |
|---|---|---|
| `root_cause_service` | exact match against the accepted list | Unambiguous, free, deterministic |
| `category` | exact match against the accepted list | Same |
| Root cause text | **LLM judge**: correct / partial / wrong | "payment processing delay raised to 1.5 s" and "payment-service answers /charge slowly" are the same cause in different words. String matching can't see that. |
| Fix | judge: fix_ok true/false | Same |
| Evidence | judge: grounded true/false, checked against the tool outputs the agent saw | Catches **hallucinated** numbers or log lines |

**LLM-as-judge** means asking a model to grade an answer against a reference. Its failure
modes, and what we do about each:
- **Self-preference:** a model rates its own style higher. → The judge is a
  *different provider* (Groq gpt-oss-120b) from the agent (Gemini).
- **Leniency or randomness:** → temperature 0, a strict 3-level rubric with definitions,
  JSON output validated by Pydantic, and a written `reasoning` for every grade.
- **It can still be wrong.** → The headline metric also requires the exact service
  match, and every incorrect run's judge reasoning is listed in the report so a human can
  audit it.

### 3.4 Headline metric
`correct` = right service **and** judge says root cause "correct". Category accuracy is
reported separately. It's stricter, because category boundaries are judgment calls, so
it would be unfair as the headline.

### 3.5 Repeats and variance
Each scenario is investigated **5 times**. The question is not "can it ever find it" but
"how often". 5/5 means reliable; 3/5 means the answer depends on luck, which matters as
much as the average. Temperature is low (0.1), but runs still differ: the incident keeps
evolving (the agent sees a slightly different minute), and the model isn't perfectly
deterministic even at low temperature.

### 3.6 Calibration
The agent reports a `confidence`. It is **calibrated** if, among answers given with 0.9
confidence, about 90% are right. We measure it two ways:
- **Confidence buckets:** for runs with confidence 0.95–1.0, what fraction were correct?
- **Brier score** = mean((confidence − correct)²), where correct is 1 or 0. 0 is perfect;
  always saying 0.5 scores 0.25; confident and wrong costs 1 per run.

Calibration matters for on-call: a human must know when to trust the agent and when to
double-check it.

### 3.7 Fault design: symptoms far from the cause
Most scenarios fire their alert on **gateway-service** while the cause is one or two
hops away (payment, Postgres, order's config). One fires on the service that is itself
the cause (`gateway_timeout`), to check that the agent doesn't *always* blame a
dependency. One is a **false alarm** (`noisy_but_healthy`), to check that it can say
"nothing is wrong".

| # | Scenario | How it's injected | Alert | Accepted answer |
|---|---|---|---|---|
| 1 | payment_latency | live knob: payment delay 1500 ms | HighLatency gateway | payment-service; downstream_failure / config_error |
| 2 | payment_errors | live knob: payment fails 50% | HighErrorRate gateway | payment-service; downstream_failure / config_error |
| 3 | payment_down | `docker compose stop` payment | HighErrorRate gateway | payment-service; downstream_failure |
| 4 | bad_deploy | deploy order **1.1.0** (coupon NPE in new code, no config change) | HighErrorRate gateway | order-service; bad_deploy |
| 5 | db_lock | psql session holds an EXCLUSIVE lock on `orders` ("migration") | HighErrorRate gateway | postgres / order-service; db_slow |
| 6 | wrong_payment_url | deploy order with PAYMENT_URL port 8081 | HighErrorRate gateway | **order-service** (not payment!); config_error |
| 7 | gateway_timeout | deploy gateway with ORDER_TIMEOUT_MS=40 | HighErrorRate gateway | **gateway-service** itself; config_error |
| 8 | memory_leak | order leaks 3 MB/s up to 300 MB | HighMemoryUsage order | order-service; resource_exhaustion |
| 9 | cpu_hog | 4 busy-loop threads in payment (2-CPU limit) | HighCpuUsage payment | payment-service; resource_exhaustion |
| 10 | noisy_but_healthy | order logs 5 ERROR lines/s about a non-critical cache | synthetic ErrorLogSpike | no service / order; **unknown** (no real incident) |

```mermaid
sequenceDiagram
    participant E as eval/run.py
    participant S as Demo system
    participant P as Prometheus
    participant A as Agent (Gemini)
    participant J as Judge (Groq)
    participant F as results.jsonl
    E->>S: inject (e.g. deploy order-service 1.1.0)
    loop every 5s, up to 5 min
        E->>P: GET /api/v1/alerts
    end
    P-->>E: HighErrorRate[gateway] FIRING
    loop 5 repeats
        E->>A: investigate(alert)
        A->>S: tools (metrics, logs, traces, deploys)
        A-->>E: RunRecord + Diagnosis
        E->>J: ground truth + diagnosis + tool outputs
        J-->>E: Verdict
        E->>F: append EvalRow (resume point)
    end
    E->>S: undo (rollback deploy)
    loop until no alerts + cooldown
        E->>P: GET /api/v1/alerts
    end
```

## 4. File walkthrough

| File | What it does | What breaks if you remove it |
|---|---|---|
| `faults/scenarios/*.yaml` | The 10 scenarios: inject, undo, alert, expected | There's nothing to evaluate |
| `faults/scenario.py` | Pydantic models (`extra="forbid"`: a typo fails at load); action types http / deploy / docker / command / wait | Typos found halfway through a 2-hour eval |
| `faults/actions.py` | Runs actions; `wait_for_alert` (polls Prometheus); `wait_for_quiet` (no alerts + settle); waits for `/actuator/health` after restarts | — |
| `faults/inject.py` | Manual: inject, see the alert fire, undo (`--keep`, `--undo`, `--list`). No LLM | You can't check a scenario cheaply |
| `eval/judge.py` | Judge prompt (rubric + shared category guide), `Verdict`, tool-output excerpt, one repair retry | Root-cause text can't be scored |
| `eval/score.py` | `EvalRow`, `score_run`, `correct` property | — |
| `eval/run.py` | Orchestration; resume (skips recorded repeats); per-scenario deploy log; always undoes (`finally`); stops cleanly on quota (`StopEval`); `--rejudge` | — |
| `eval/report.py` | Summary, per-scenario table, calibration, list of misses; comparison of several evals | — |
| `eval/baseline.md` | Template for timing yourself (human baseline for "X× faster") | Can't make an honest speed claim |
| `agent/models.py` | `CATEGORY_GUIDE`: one definition of each category, used by every prompt and the judge (D-039) | Agent and judge disagree about what a category means |
| `agent/tools/metrics.py` | Health now includes heap %, CPU %, GC time | Agent blind to memory/CPU faults |
| `services/order-service/.../DiscountCalculator.java` | Coupon logic; version 1.1.0 has the NPE | No "bad code" deploy |
| `services/order-service/.../OrderService.java` | Optional "hold the DB connection during the payment call" path | — |
| `services/*/ChaosController.java` | `/admin/chaos/leak`, `/noise` (order), `/cpu` (payment) | No resource or noise faults |
| `infra/prometheus/alerts.yml` | + HighMemoryUsage, HighCpuUsage | Memory and CPU faults don't page |
| `infra/docker-compose.yml` | `cpus: 2` per Java service | CPU hog starves nothing on 11 cores |
| `scripts/deploy.py` | `--history` to choose the deploy log | Scenarios see each other's deploys |
| `tests/test_scenarios.py`, `tests/test_eval.py` | Scenario consistency; judge, scoring, resume, report with fakes | — |

## 5. How to run

```bash
make up                                     # the demo system; plug the laptop in
make inject F=bad_deploy                    # check one scenario: inject, alert, undo (no LLM)
make inject F=bad_deploy ARGS=--keep        # leave it broken, then:
make investigate A=HighErrorRate S=gateway-service
make inject F=bad_deploy ARGS=--undo

caffeinate -i make eval N=flash-lite-t0.1   # full eval: 10 x 5, ~100 min, resumable
make report N=flash-lite-t0.1               # -> eval/results/flash-lite-t0.1/report.md
uv run python -m eval.report eval/results/A eval/results/B    # compare -> comparison.md
```

## 6. Problems found while building it (and fixes)

- **The Mac went to sleep mid-check** (1-minute sleep timer, on battery). Docker,
  Prometheus and the load generator all froze for 10 minutes; the alert reset to
  "pending" and looked like a flaky scenario. Fix: run evals under `caffeinate -i`.
  Lesson: when *every* metric gaps at once, look at the host before the code.
- **`db_pool_exhaustion` never fired:** with 1 connection held ~55 ms per order at 14
  orders/s, the pool was ~80% busy. p99 peaked at 0.87 s, under the 1 s threshold. Queues
  only explode above 100% utilization. Replaced with `db_lock` (a lock held by a
  "migration"), which also covers the otherwise missing `db_slow` category.
- **Category overlap:** "bad_deploy = problem began with a deploy" made every deploy-borne
  config mistake ambiguous. Fixed with mechanism-based definitions (D-039).
- **The judge had bugs too:** an incomplete ground truth and a missing input (alert start
  time). Found by auditing the misses; fixed as judge revision 2 (§7).
- **Groq's daily token cap** (200k/day) ran out while regrading. Regrading is now
  resumable, saves per run, and keeps old verdicts when the judge fails.

## 7. Results

Full report: [`eval/results/flash-lite-t0.1/report.md`](../../eval/results/flash-lite-t0.1/report.md).
Agent gemini-3.5-flash-lite, temperature 0.1; judge Groq gpt-oss-120b; 50 runs; 1h22m.

| Metric | Value |
|---|---|
| **Correct (service + root cause)** | **64%** judge · **68%** after human audit of the judge |
| Right service | **100%** (50/50) |
| Right category | 90% |
| Fix judged appropriate | 70% |
| Evidence grounded (judge rev 1, partly a judge bug, see audit) | 80% |
| Median steps / time to diagnosis | 4 steps / **49 s** |
| Tokens per investigation | ~21k (1.04M for all 50) |
| Brier score (calibration) | 0.390 (poor: see below) |

| Scenario | Correct | Pattern |
|---|---|---|
| payment_down, wrong_payment_url, gateway_timeout, noisy_but_healthy | **5/5 each** | Clear signals; including both "traps" (blame the caller, not payment; blame the alerting service itself) and the false alarm (said "unknown", confidence 0.2) |
| payment_latency | 4/5 | |
| bad_deploy | 3/5 (5/5 audited) | Found the deploy and the NPE every time |
| payment_errors | 2/5 | Stopped before finding the "failure rate changed" WARN log |
| cpu_hog | 2/5 | Saw 100% CPU; couldn't tell a background job from load (no thread-level tool) |
| memory_leak | 1/5 | "Leak *or* heap too small": didn't check heap trend vs flat traffic |
| db_lock | **0/5** | Saw the exhausted pool (symptom); never asked why connections were stuck (the lock) |

### What the numbers say

1. **Localisation is solved; explanation is not.** 100% right service, but in 16 runs the
   agent stopped at the *symptom* (pool full, heap full, CPU full, 500s) instead of the
   *cause* (lock, leak, background job, setting change). That is the next thing to improve.
2. **The efficiency rule has a cost.** "Submit once two sources agree" (D-037) keeps runs
   at 4 steps, but those two sources usually agree on the *where*, not the *why*. A
   better rule: "before submitting, name the trigger (what changed?) or say you couldn't".
3. **Confidence is not calibrated.** 43 of 50 runs said ≥0.95, and only 63% of those were
   correct. Mean confidence when wrong (0.93) was *higher* than when right (0.86). The one
   exception is good: on the false alarm it said 0.2 and was right. Don't trust a
   confidence number from this agent yet.
4. **Some gaps are tooling, not reasoning.** cpu_hog needs a thread-level view (which
   threads burn CPU); db_lock needs DB-side visibility (pg_locks / slow-span durations).
   An agent can't find what no tool shows.

### Auditing the judge (do this for every eval)
I read every non-correct verdict against the transcript. I agreed with 14 and disagreed
with 2 (bad_deploy: the agent quoted the real NPE message, which the ground truth didn't
mention). I also found that the judge didn't receive the alert's start time, so it flagged
timing claims as "not grounded". Both are fixed (judge revision 2, `JUDGE_REV`). Regrading
all 50 runs hit Groq's free **daily** token cap (200k tokens). `eval.run --rejudge` is
resumable and finishes it later. Lesson: **the judge is part of the system under test.**

### Cost
Free tier: $0. Gemini Flash-Lite: ~1M tokens for 50 investigations. At list prices for
small models that's cents per investigation. Groq (judge): ~175k tokens for 50 judgments,
nearly the whole free daily cap.

### Next experiments (not run: quota and time)
- Prompt v2 targeting the findings: "name the trigger"; check heap trend vs traffic;
  "if a pool is exhausted, find what holds the connections"; confidence ≤ 0.7 unless the
  trigger is found. Rerun only the 5 weak scenarios first.
- Temperature 0.1 vs 1.0 (D-018); Groq gpt-oss-120b as the agent (D-038); Gemini Flash
  (needs a paid key: 20 requests/day free).
- `eval.report A B` produces the comparison table for any of these.

## 8. Try this to learn

1. Run one scenario with `--repeats 3` at temperature 1.0 (`--temperature 1.0`) and at
   0.1. Compare the per-scenario counts.
2. Open a missed run's transcript (`eval/results/<name>/runs/<run_id>.json`) and find the
   step where the agent went wrong. Was it the tool output, the prompt, or the model?
3. Audit the judge: pick 5 "correct" verdicts and 5 "wrong" ones and decide yourself.
   How often do you agree? That's the judge's accuracy, and it bounds the eval's.
4. Write an 11th scenario (e.g. `TOMCAT_MAX_THREADS=2` on order-service). Check it with
   `make inject` first.

## 9. Interview questions this milestone prepares you for

- **"How do you know your agent works?"** 10 injected faults × 5 runs, scored by exact
  match plus an LLM judge from another provider. Quote the headline number and the
  weakest scenario.
- **"How do you trust an LLM judge?"** Different provider from the agent, temperature 0,
  a strict rubric, JSON validation, the exact-match service as an anchor, and a written
  reason for every miss, which I audited.
- **"What's calibration and why care?"** Whether confidence predicts correctness. Brier
  score and buckets. On-call needs to know when to double-check.
- **"Why 5 repeats?"** LLM output varies. Reliability (5/5 vs 3/5) matters as much as the
  mean.
- **"Hardest bug building the eval?"** The laptop sleeping looked like a flaky
  alert. And a pool fault that didn't page because utilization stayed under 100%:
  queueing theory, not code.

## 10. Decisions made in this milestone

[`docs/DECISIONS.md`](../DECISIONS.md), entries D-039 to D-046.
