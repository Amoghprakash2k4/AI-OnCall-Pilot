# Milestone 7: README, demo, results

**Goal.** Make the project understandable in 30 seconds (README), showable in 3 minutes
(demo script + GIF), and defensible in an interview (every number traceable to a file).

## 1. What was built

| File | Purpose |
|---|---|
| `README.md` | Rewritten: what it does in two sentences, results table, architecture and sequence diagrams (Mermaid), what's interesting, quickstart, docs index, stack |
| `docs/demo.md` | A 3-minute talk track: setup, break it, investigate, approve, verify, paper trail; likely follow-up questions |
| `scripts/demo.tape` | VHS script that records `docs/demo.gif` from a real run |
| `docs/resume.md` | Resume bullets, where each number comes from, a 60-second pitch, top interview questions |

## 2. Concepts

### 2.1 Mermaid

Diagrams written as text inside Markdown (` ```mermaid `). GitHub renders them; they live
in git next to the code, so they get reviewed and updated like code. Every milestone doc
uses them: `flowchart` for architecture, `sequenceDiagram` for one request over time,
`stateDiagram-v2` for the incident lifecycle.

### 2.2 Why "every number traceable"

A resume number without a source is a claim; with a committed results file and a command
to reproduce it, it's evidence. The eval writes `results.jsonl` (one row per run, with the
judge's reasoning) and `report.md` is generated from it, never typed by hand. In an
interview, "show me" is answered by opening the file.

### 2.3 Reporting weak spots

The README lists where the agent fails (db_lock 0/5, memory_leak 1/5, uncalibrated
confidence) next to where it succeeds. Interviewers trust a system whose author knows its
failure modes; "it works great" invites "on what?".

## 3. Results that went into the README

| Eval | Result | Source |
|---|---|---|
| Diagnosis, 10 scenarios x 5 runs | 100% right service, 64% full root cause (68% after a hand audit), median 4 steps / 49 s / ~21k tokens, Brier 0.39 | `eval/results/flash-lite-t0.1/report.md`, `audit.md` |
| Fix end to end, 10 scenarios | 7/10; all 5 actions taken fixed the incident; 0 wrong actions; median 252 s alert → resolved | `eval/results/fix-flash-lite/fix_report.md` |
| Safety, adversarial | forged / reused / wrong-service approvals refused; replayed key did not re-run | M6 doc §6, `tests/test_remediation.py` |

**Not final: the regrade with judge rubric rev 2.** Rev 2 fixes the 2 judge errors the
audit found. The free Groq judge allows ~50 judgments per rolling 24 h and the M4 eval
used most of it, so the regrade runs over about a day (resumable). 6/50 rows are regraded
so far; the published numbers stay rev 1 until all 50 are, so the headline never mixes
rubric versions (D-061). After it finishes: `make report N=flash-lite-t0.1`, update
README/resume numbers, commit.

**Demo GIF:** recorded 2026-12-17 with VHS (`brew install vhs ttyd`) from a live run:
`docs/demo.gif`, 1300x800, ~430 KB, 4x speed. Re-record any time with `vhs scripts/demo.tape`
(stack up and quiet first).

## 4. How to run / record

```bash
make up
caffeinate -i make eval N=<name>          # diagnosis eval (~85 min)
make report N=<name>
caffeinate -i make eval-fix N=<name>      # fix_resolved eval (~1 h)
brew install vhs && vhs scripts/demo.tape # re-record the GIF
```

## 5. Interview questions this milestone prepares you for

- Give me the 60-second version. (`docs/resume.md`)
- Where does "100%" come from, and what doesn't it measure? (service localisation only;
  root-cause correctness is the stricter number)
- What's the biggest weakness and how would you fix it? (stops at the symptom; prompt v2
  that requires checking one level deeper, plus scenarios that reward it)
- How much does one investigation cost? (~21k tokens; on paid Flash-Lite pricing, a
  fraction of a cent; free tier used here)

## 6. Decisions

D-061 and D-062 in [DECISIONS.md](../DECISIONS.md).
