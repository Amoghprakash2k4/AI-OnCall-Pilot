# Milestone 8: public live demo

**Goal:** a link a recruiter can open and *use*: break the real system, watch the agent
investigate, approve the fix, see the service recover. It has to work when you're not
around, not burn the LLM quota, and not expose anything it shouldn't.

## 1. What was built

| Piece | File | Role |
|---|---|---|
| Web server | `demo/server.py` | aiohttp; JSON API + Server-Sent Events; binds 127.0.0.1 |
| Live run | `demo/live.py` | inject → alert → `IncidentRunner` → visitor approval → reset |
| Event fan-out | `demo/hub.py` | one run, many browser tabs; late tabs get the backlog |
| Limits | `demo/limits.py` | access code, daily cap, per-visitor cap, cooldown |
| Replays | `demo/recordings.py`, `demo/recordings/*.json` | the 6 real fix-eval incidents as event lists |
| Page | `demo/static/` | plain HTML/CSS/JS, no build step |
| Demo policy | `demo/policy.yaml` | same allow-list; 6 actions/service/hour, 3-minute approvals |
| Deploy | `deploy/` | VM setup script, systemd units, Caddy (HTTPS), walkthrough |
| Tests | `tests/test_demo.py` | limits, hub, recordings, API, one whole run with fakes |

Also changed: every docker port in `infra/docker-compose.yml` now binds to `127.0.0.1`,
and the load generator restarts itself (its k6 script ends after 72 h).

```mermaid
flowchart LR
  V[Visitor's browser] -- HTTPS --> C[Caddy :443]
  C --> S[demo server<br/>127.0.0.1:8000]
  S -- inject / undo --> SVC[3 Spring Boot services]
  S -- IncidentRunner --> A[agent loop + read-only tools]
  A --> P[(Prometheus / Loki / Jaeger)]
  S -- approved action --> R[remediation MCP server<br/>allow-list · rate limit · single-use approval]
  R --> SVC
  S -- SSE events --> V
```

```mermaid
sequenceDiagram
  participant B as Browser
  participant S as demo server
  participant R as IncidentRunner
  B->>S: POST /api/runs {scenario, code}
  S-->>B: {token}
  S->>S: inject fault, wait for the alert
  S->>R: handle(incident)
  R-->>B: SSE: steps, diagnosis + proposed action
  B->>S: POST /api/decision {token, approve}
  S->>R: store.decide(approval)  (same as the Slack button)
  R-->>B: SSE: remediation, verify, closed + RCA
  S->>S: undo fault, wait for quiet
```

## 2. Concepts

### 2.1 Server-Sent Events (SSE)
One long HTTP response where the server writes `data: {...}\n\n` for each event. The
browser's `EventSource` reads it and reconnects by itself. It suits this page because
traffic only goes one way (server → browser); the two things a visitor does (start,
approve) are ordinary POSTs. WebSockets would add a second protocol for no gain.

### 2.2 Why replays exist
A live run takes ~4-5 minutes, needs the access code, and costs ~8 LLM calls from a free
quota. Recruiters often give a link 60 seconds. Replays are the 6 real incidents saved by
the fix_resolved eval (incident row, full RunRecord, approval, execution, audit trail,
RCA), turned into the *same events* a live run publishes, so one renderer shows both.
Nothing is hand-written. The one honest difference is labelled on the page: in the eval
the approval was automatic.

### 2.3 Spending a shared quota safely
Every live run needs: the access code (constant-time compare), a free stack (one run at a
time), today's cap not reached, the visitor's cap not reached (IP hashed, never stored),
the cooldown passed, and no alert active. When any of these fails, the page explains why
and offers replays, so the link never looks broken.

### 2.4 Who may approve
`POST /api/runs` returns a random token; only that token can decide that run's approval.
The click then goes through the same path as Slack: `store.decide()` records a human
decision, and the remediation server checks it again (allow-list, rate limit, unexpired,
single use, matches action+service). A visitor can't approve someone else's run, and
can't run anything except the proposed action of the scenario they started.

### 2.5 Recovering from crashes
If the server dies mid-run, the fault stays injected. At startup the server checks for
*firing* alerts and, if any, undoes every scenario before accepting runs. (Pending alerts
are ignored: services that just started produce a few seconds of noise.)

## 3. File walkthrough

- `demo/live.py`: `LiveDemo.start()` creates the run task and token; `_run()` mirrors
  `eval/fix.py run_one` with a `WebNotifier` (publishes each Notifier callback) and a
  1-second audit-log follower (so guard decisions appear live). `_reset()` undoes the
  scenario; if the system doesn't go quiet, `_undo_everything()`.
- `demo/server.py`: routes, the SSE handler (keep-alive comment every 15 s), a health
  endpoint that runs the alert rules' PromQL and caches it for 4 s (many tabs, one query).
- `demo/hub.py`: keeps the current run's events; each subscriber gets the backlog first.
- `demo/limits.py`: a JSON file of counts per UTC day.
- `demo/recordings.py`: rebuilds events from the eval's SQLite files. Audit timestamps are
  whole seconds, so all times are whole seconds; steps (durations only) are spread over
  the investigation in proportion to their durations.
- `demo/static/app.js`: `apply(event)` draws one event; live mode feeds it from
  EventSource, replay mode from a timer (gaps capped at 4 s). All server text goes through
  `textContent`, or through the tiny Markdown renderer, which escapes first.

## 4. How to run / verify

```bash
make up                                  # the stack
DEMO_ACCESS_CODE=test make demo          # http://127.0.0.1:8000/?code=test
make demo-recordings                     # after a new fix eval
make test
```

Verified on 2026-12-23 against the real stack (Mac, Docker Desktop): replays for all 6
scenarios render; a live `payment_down` run: alert after 75 s, 3 agent steps, diagnosis
"payment-service is down" with `restart_service(payment-service)`, a forged token was
refused (403), approval accepted, restarted (healthy after 6 s), alerts clear, resolved,
RCA drafted, system reset. ~4 minutes. A second concurrent run (409) and a wrong code
(403) were refused. **Not yet verified:** the Oracle VM install (`deploy/setup-vm.sh`) on
real ARM hardware.

## 5. What breaks if you remove...

- **the hub backlog**: a tab opened mid-run sees nothing until the next event.
- **127.0.0.1 port bindings**: Prometheus, Grafana and the payment fault endpoint become
  reachable from the internet if the cloud firewall is ever opened wider.
- **the token check**: any viewer could approve a stranger's run.
- **the reset**: the next visitor's agent finds the previous fault, and the eval-style
  "one fault at a time" assumption breaks.
- **`await asyncio.sleep(0)` in `WebNotifier.diagnosed`**: the last step card arrives
  after the diagnosis card (the runner publishes steps from background tasks).

## 6. Interview questions this prepares you for

1. *How do you let strangers trigger an LLM workflow without losing your quota?*
2. *Why SSE and not WebSockets or polling?*
3. *A visitor approves a fix. Walk me through every check before anything restarts.*
4. *What happens if the server crashes between injecting a fault and undoing it?*
5. *Your replays: how do you know they're honest?*
6. *Why does the demo have its own policy file, and what's different in it?*

## 7. The GitHub Pages version (added 2026-12-24)

Free ARM capacity on Oracle was unavailable, so the demo also ships as a static site, the
way the Raft project's playground does: `make site` writes `docs/play/`, which GitHub
Pages serves at `https://amoghprakash2k4.github.io/AI-OnCall-Pilot/play/`.

- Same page, `data-mode="static"`: scenarios come from `recordings/index.json`, replays
  from `recordings/<id>.json`; no live runs and no live-system panel.
- All 10 scenarios, including the 5 escalations (3 of them misses): visitors see the
  ground truth next to each outcome.
- Replays **pause at the proposed action** for the visitor's Approve/Reject. Approve
  continues the recording (labelled: "in the recorded run, the eval approved it
  automatically"); Reject ends it, explaining that nothing runs without an approval.
- Recordings order same-second audit rows around the decision (`_rank`), so nothing
  before the pause reveals the recorded decision (tested).

Why not fully in-browser like Raft (TeaVM): the agent needs an LLM API key, which can't
be shipped in a public page, and a running system (3 JVMs, Prometheus, Loki, Jaeger) to
investigate. A replay of real runs is the honest static equivalent.

## 8. Decisions

D-063 to D-068 in `docs/DECISIONS.md`.
