# faults/

Fault scenarios for the evaluation (Milestone 4).

- `scenarios/*.yaml`: one per fault: how to inject it, how to undo it, which alert it
  should fire, and the accepted answer (services, categories, reference root cause and fix).
- `scenario.py`: Pydantic models; `actions.py`: runs actions and waits for alerts/recovery.
- `inject.py`: check one scenario by hand, no LLM: `make inject F=bad_deploy [ARGS=--keep|--undo]`.

See docs/milestones/M4-fault-injection-and-eval.md.
