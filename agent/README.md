# agent/

The Python agent. `config.py` loads settings from `.env`. Coming next:
`llm/` (one `LLMClient` interface, one implementation per provider), `models.py`
(Alert, Diagnosis), `tools/` (Prometheus/Loki/Jaeger/deploy queries) and `agent.py`
(the agent loop). No agent frameworks: the loop is written by hand on purpose.
