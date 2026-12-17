# Manual baseline: how long does a human take?

The eval measures the agent's time to a diagnosis. To say "X× faster than manual
triage" honestly, time yourself on the same faults with the same tools
(Grafana :3001, Prometheus :9090, Jaeger :16686, Loki via Grafana Explore).

How: ask someone else to pick a scenario (`make inject F=<id> ARGS=--keep`) without telling
you which. Start a timer when the alert fires; stop when you can write the root cause
and the service. Then `make inject F=<id> ARGS=--undo`. Do at least 3 scenarios.

| Date | Scenario (revealed after) | Your root cause | Correct? | Time to diagnosis |
|---|---|---|---|---|
| | | | | |
| | | | | |
| | | | | |

Agent on the same scenarios: see eval/results/<name>/report.md ("median time").
