# eval/

- `run.py`: the evaluation (inject → alert → agent ×N → judge → score → undo), resumable:
  `caffeinate -i make eval N=<name>`; `--rejudge` regrades outdated verdicts.
- `judge.py`: LLM-as-judge (Groq) with a versioned rubric (`JUDGE_REV`).
- `score.py`: exact-match scores + verdict → one `EvalRow` per run.
- `report.py`: `make report N=<name>`, or pass several result folders to compare.
- `baseline.md`: time yourself on the same faults (the human baseline).
- `results/<name>/`: `results.jsonl`, `report.md`, `audit.md` are committed; `runs/`
  (transcripts) and `deploys/` are git-ignored.
