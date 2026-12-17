# Demo script (3 minutes)

For showing the project live (interview, screen share) or recording the GIF.

## Before (5 minutes, off camera)

```bash
open -a Docker && make up        # wait until `make urls` shows everything up (~2 min)
caffeinate -i                    # in a spare terminal: keep the Mac awake
```

Open these tabs: Grafana gateway dashboard (http://localhost:3001), Prometheus alerts
(http://localhost:9090/alerts), Jaeger (http://localhost:16686). Optional: the Slack
channel, with `make slack` running in a terminal.

Check it's quiet: `curl -s localhost:9090/api/v1/alerts | jq '.data.alerts | length'` → 0.

## The talk track

**0:00 The setup (20 s).** "Three Spring Boot services, gateway → order → payment, under
constant load, with the usual observability: Prometheus, Loki, Jaeger, Grafana. I'm going
to break one and let the agent handle it." Show the Grafana dashboard: flat, green.

**0:20 Break it (20 s).**

```bash
make inject F=payment_down ARGS=--keep
```

"That stops payment-service. Note the alert fires on the *gateway*, two hops away: the
agent has to find the real cause." Show the dashboard: error rate jumps to ~100%.

**0:40 The agent investigates (60 s).**

```bash
make incident A=HighErrorRate S=gateway-service
```

Narrate the steps as they print: "It checks health of all three services and recent
deploys in parallel, then searches logs, then traces. Each step is a tool call the
model chooses; the loop is my own code, no framework." When the diagnosis prints, read
the evidence: "payment-service up=0; order's logs show connect timeouts and an open
circuit breaker."

**1:40 Approval (20 s).** "It can't act on its own. It proposes one of two actions,
restart or rollback, and asks." Type `y` (or click Approve in Slack). "Approvals are
single-use, expire in 15 minutes, and the remediation server checks them again."

**2:00 Fix and verify (40 s).** "It restarts payment-service, then waits for the alerts to
stay clear for 60 seconds; a successful command isn't proof the incident is over."
Show the dashboard recovering.

**2:40 The paper trail (20 s).**

```bash
make incidents ID=INC-...       # audit trail: who approved what, when
cat incidents/INC-.../rca.md    # the RCA draft
```

"And it's measured: 10 fault scenarios, 50 graded runs, 100% right service, 64% of runs
full root cause, 7 of 10 fixed end to end. It's weakest on DB locks, where it stops
at the symptom, and that's documented."

## After

```bash
make inject F=payment_down ARGS=--undo   # if you skipped the fix
make down
```

## Likely follow-up questions

- *What if the model proposes something dangerous?* It can't express it (two Literal
  enums), and the server re-checks allow-list + approval + rate limit (D-051, D-052).
- *How do you know the judge is right?* I audited it by hand, found 2 mis-grades, and
  fixed the rubric (rev 2); the judge is also a different provider from the agent (M4 doc).
- *Why not LangChain?* D-002: the loop is ~100 lines and I need to see every message.
- *What would you do next?* Prompt v2 to push past the symptom; calibrate confidence;
  compare providers on the same eval.
