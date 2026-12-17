# Resume and interview notes

Every number below is reproducible from files in this repo: links next to each.

## Resume bullets (pick 2-3)

**oncall-copilot: AI incident-response agent** · Python, Gemini/Groq, MCP, Spring Boot,
Prometheus, Loki, Jaeger, OpenTelemetry · github.com/Amoghprakash2k4/AI-OnCall-Pilot

- Built an LLM agent that investigates production alerts by calling tools over
  Prometheus, Loki, Jaeger and deploy history (hand-written tool-calling loop, no
  framework); it identified the faulty service in **100%** of 50 graded runs across 10
  injected failure scenarios, in a median of **49 s** and 4 steps.
- Designed an evaluation harness: 10 reproducible fault scenarios (bad deploy, DB lock,
  memory leak, CPU hog, misconfiguration, noisy-but-healthy) injected into 3 Spring Boot
  microservices, scored by exact match plus an LLM judge with a versioned rubric, a
  hand-audited judge and a Brier calibration score; full root cause correct in **64%** of runs (68% after auditing the judge).
- Added human-approved remediation with defence in depth: the LLM can only propose
  typed actions; a separate MCP server enforces an allow-list, single-use expiring
  approvals, rate limits and idempotency keys, with a SQLite audit log; **7 of 10**
  injected incidents fixed and verified end to end, with **0** wrong or unsafe actions.
- Made agent runs durable (per-step checkpoints, crash-resume without repeating LLM
  calls) and exposed the tools as Model Context Protocol servers usable from Claude
  Desktop/Code; Slack approvals via Bolt Socket Mode.

Shorter one-liner for a skills-heavy resume:

- Built an AI on-call agent (Python, LLM tool calling, MCP) that diagnoses alerts from
  Prometheus/Loki/Jaeger and applies human-approved fixes; 100% service localisation on
  50 graded fault-injection runs; 7 of 10 incidents fixed end to end after approval.

## Where each number comes from

| Number | Source |
|---|---|
| 100% service, 49 s, 4 steps | `eval/results/flash-lite-t0.1/report.md` (Summary) |
| 64% root cause (68% audited) | same file + `eval/results/flash-lite-t0.1/audit.md` |
| 7 of 10 fixed end to end | `eval/results/fix-flash-lite/fix_report.md` |
| 0 unsafe actions | M6 doc §6 (forged, reused, wrong-service approvals refused) + `tests/test_remediation.py` |

## The 60-second pitch

"I built an agent that does the first 10 minutes of on-call. An alert fires; it pulls
metrics, logs and traces through tool calls, and tells you the root cause with evidence.
If there's a safe fix, a restart or a rollback, it asks you in Slack, runs it through a
guarded server, and checks the alert actually cleared. The part I'm proudest of is the
evaluation: I break the system 10 different ways on purpose and grade it. It always finds
the right service, but it sometimes stops at the symptom, for example blaming the app
for a database lock, and I can show you that in the data."

## Questions to be ready for

Each milestone doc ends with its own list. The ones that come up most:

1. Walk me through one investigation, message by message. (M3 §2, a run JSON in `agent/runs/`)
2. How do you stop the agent doing something dangerous? (D-051, D-052)
3. How do you evaluate an LLM system whose output varies? (M4: repeats, judge, audit)
4. Your judge is an LLM: how do you trust it? (hand audit, rubric rev 2, different
   provider from the agent)
5. What's MCP and what did it buy you? (M5)
6. What happens if it crashes mid-restart? (D-053 idempotency, D-055 resume)
7. Cost and latency per incident? (~21k tokens, ~50 s; free tier)
8. What would you do next? (prompt v2 for root causes past the symptom; calibration;
   compare providers; more scenarios)
