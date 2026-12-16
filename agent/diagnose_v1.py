"""Milestone 1: one LLM call, no tools. Alert + log lines in, validated Diagnosis out.

    alert + log lines ──► build prompt ──► LLM (JSON mode) ──► validate with Pydantic
                                              ▲                     │ invalid
                                              └── retry once, ◄─────┘
                                                  showing the error

CLI:
    python -m agent.diagnose_v1 examples/db_timeout.json
"""

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

from pydantic import BaseModel, ValidationError

from agent.llm import LLMClient, LLMError, Message, create_llm_client
from agent.llm.base import LLMResponse
from agent.models import Alert, Diagnosis

# Low temperature: diagnosis is analysis, not creative writing. We want the same input
# to give (nearly) the same answer, and the most-likely reading of the evidence.
DEFAULT_TEMPERATURE = 0.1

# Bound the prompt size: every log line costs tokens (money, latency, rate limit), and
# very long prompts make models skim. 200 lines x 500 chars ~ 25k tokens worst case.
MAX_LOG_LINES = 200
MAX_LINE_CHARS = 500

SYSTEM_PROMPT = """\
You are a senior Site Reliability Engineer doing first-response triage of a production \
alert in a system of three services: gateway-service -> order-service -> payment-service \
(order-service also uses a Postgres database).

Your job: name the most likely root cause of the alert, using ONLY the alert and the \
numbered log lines provided.

Rules:
1. Use only the evidence given. Do not invent log lines, metrics, deploys or facts that \
are not shown. If something would help but is not provided, say so in suggested_fix.
2. Every evidence item must cite a specific log line by its number, like "[7]", or a \
field of the alert.
3. The service that fires the alert is often not the cause. Follow errors and timeouts \
toward the service or dependency where they start.
4. If the evidence is weak, contradictory or only shows symptoms, set category to \
"unknown" and confidence to 0.3 or lower. A wrong confident answer is worse than \
an honest "unknown".
5. Confidence: 0.8 or higher only when several independent lines point to the same cause.
6. Categories:
   - bad_deploy: errors start right after a new version or deploy appears in the logs.
   - db_slow: slow queries, lock waits, statement timeouts, DB connection pool waits \
caused by the database.
   - downstream_failure: a called service is slow, down or erroring (timeouts, \
connection refused, circuit breaker open).
   - resource_exhaustion: memory, CPU, threads or connection pools used up without a \
slower dependency causing it.
   - config_error: wrong URL, credential, flag or setting.
   - unknown: none of the above is clearly supported.

Reply with a single JSON object matching the provided JSON Schema. No markdown, no text \
outside the JSON."""


def build_user_message(alert: Alert, log_lines: list[str]) -> str:
    """The incident data, formatted for the model. Lines are numbered so the model can
    cite them as evidence, and so we can check its citations."""
    lines = log_lines[-MAX_LOG_LINES:]  # keep the most recent if there are too many
    numbered = "\n".join(f"[{i}] {line[:MAX_LINE_CHARS]}" for i, line in enumerate(lines, start=1))
    schema = json.dumps(Diagnosis.model_json_schema(), indent=2)
    return (
        f"## Alert\n{alert.model_dump_json(indent=2)}\n\n"
        f"## Log lines ({len(lines)}, oldest first)\n{numbered}\n\n"
        f"## Response format\nReply with JSON matching this JSON Schema:\n{schema}"
    )


def parse_diagnosis(text: str) -> Diagnosis:
    """Model text -> Diagnosis. Raises ValidationError on bad JSON or bad fields.

    Strips ```json fences, which some models add even when told not to.
    """
    cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip())
    return Diagnosis.model_validate_json(cleaned)


class DiagnosisResult(BaseModel):
    """A Diagnosis plus how it was obtained, for the CLI and, later, the eval."""

    diagnosis: Diagnosis
    attempts: int  # 1 = first reply was valid; 2 = needed the repair retry
    input_tokens: int
    output_tokens: int
    latency_ms: float
    provider: str
    model: str


class DiagnosisError(Exception):
    """The model could not produce a valid Diagnosis, even after one repair attempt."""


async def run_diagnosis(
    alert: Alert,
    log_lines: list[str],
    llm: LLMClient,
    temperature: float = DEFAULT_TEMPERATURE,
) -> DiagnosisResult:
    """Ask the model for a Diagnosis; on invalid output, retry once with the error."""
    messages = [Message.user(build_user_message(alert, log_lines))]
    responses: list[LLMResponse] = []

    for attempt in (1, 2):
        response = await llm.generate(
            SYSTEM_PROMPT, messages, response_schema=Diagnosis, temperature=temperature
        )
        responses.append(response)
        try:
            diagnosis = parse_diagnosis(response.text)
        except ValidationError as error:
            if attempt == 2:
                raise DiagnosisError(
                    f"Model returned an invalid Diagnosis twice. Last error:\n{error}\n"
                    f"Last reply:\n{response.text[:1000]}"
                ) from error
            # Repair turn: show the model its own reply and exactly what was wrong.
            # Models fix specific, quoted errors far better than a vague "try again".
            messages += [
                Message.assistant(response.text),
                Message.user(
                    "Your reply did not match the required JSON Schema. Validation errors:\n"
                    f"{_short_errors(error)}\n"
                    "Reply again with only the corrected JSON object."
                ),
            ]
            continue
        return DiagnosisResult(
            diagnosis=diagnosis,
            attempts=attempt,
            input_tokens=sum(r.input_tokens for r in responses),
            output_tokens=sum(r.output_tokens for r in responses),
            latency_ms=sum(r.latency_ms for r in responses),
            provider=response.provider,
            model=response.model,
        )
    raise AssertionError("unreachable")


async def diagnose(alert: Alert, log_lines: list[str], llm: LLMClient | None = None) -> Diagnosis:
    """The milestone's public function: alert + logs -> Diagnosis."""
    result = await run_diagnosis(alert, log_lines, llm or create_llm_client())
    return result.diagnosis


def _short_errors(error: ValidationError) -> str:
    """Pydantic errors as short bullet lines (the full repr wastes tokens)."""
    return "\n".join(
        f"- {'.'.join(str(p) for p in e['loc']) or '(root)'}: {e['msg']}" for e in error.errors()
    )


# ---------------------------------------------------------------- CLI


def load_example(path: Path) -> tuple[Alert, list[str], dict]:
    """Read an example incident file: {"alert": {...}, "log_lines": [...], "expected": {...}}."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return Alert.model_validate(data["alert"]), list(data["log_lines"]), data.get("expected", {})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diagnose an incident from an alert + logs.")
    parser.add_argument(
        "incident", type=Path, help="incident JSON file, e.g. examples/db_timeout.json"
    )
    parser.add_argument("--temperature", type=float, default=DEFAULT_TEMPERATURE)
    args = parser.parse_args(argv)

    try:
        alert, log_lines, expected = load_example(args.incident)
        llm = create_llm_client()
        result = asyncio.run(run_diagnosis(alert, log_lines, llm, args.temperature))
    except (OSError, ValueError, KeyError) as error:  # file / config problems
        print(f"error: {error}", file=sys.stderr)
        return 2
    except (LLMError, DiagnosisError) as error:
        print(f"LLM error: {error}", file=sys.stderr)
        return 1

    d = result.diagnosis
    print(f"Alert:       {alert.name} on {alert.service}")
    print(f"Category:    {d.category.value}   (confidence {d.confidence:.2f})")
    print(f"Root cause:  {d.root_cause}")
    print("Evidence:")
    for item in d.evidence:
        print(f"  - {item}")
    print(f"Fix:         {d.suggested_fix}   [risk: {d.fix_risk.value}]")
    print(
        f"\n{result.provider}/{result.model} · {result.attempts} attempt(s) · "
        f"{result.input_tokens} in / {result.output_tokens} out tokens · "
        f"{result.latency_ms / 1000:.1f}s"
    )
    if expected.get("category"):
        ok = expected["category"] == d.category.value
        print(f"Expected category: {expected['category']} -> {'MATCH' if ok else 'MISMATCH'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
