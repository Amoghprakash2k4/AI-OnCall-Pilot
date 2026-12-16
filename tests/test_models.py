import pytest
from pydantic import ValidationError

from agent.models import Category, Diagnosis

VALID = {
    "root_cause": "order-service DB lock",
    "category": "db_slow",
    "confidence": 0.9,
    "evidence": ["[6] waiting for lock"],
    "suggested_fix": "kill the long UPDATE",
    "fix_risk": "low",
}


def test_valid_diagnosis() -> None:
    assert Diagnosis.model_validate(VALID).category is Category.DB_SLOW


@pytest.mark.parametrize(
    "change",
    [
        {"confidence": 1.5},  # above 1
        {"confidence": -0.1},  # below 0
        {"category": "network"},  # not in the enum
        {"fix_risk": "tiny"},  # not in the enum
        {"root_cause": ""},  # empty
        {"made_up_field": 1},  # extra keys forbidden
    ],
)
def test_invalid_diagnosis_rejected(change: dict) -> None:
    with pytest.raises(ValidationError):
        Diagnosis.model_validate(VALID | change)


def test_schema_contains_field_descriptions() -> None:
    """The model reads the schema, so the instructions in descriptions must be in it."""
    schema = Diagnosis.model_json_schema()
    assert "unknown" in schema["properties"]["category"]["description"]
