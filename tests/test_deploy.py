import json
from pathlib import Path

import pytest

from scripts.deploy import append_history, parse_assignments, plan_deploy, read_env, write_env


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    infra, runtime = tmp_path / "infra", tmp_path / "runtime"
    (infra / "env").mkdir(parents=True)
    (infra / "env" / "order-service.env").write_text(
        "# defaults\nVERSION=1.0.0\nDB_POOL_SIZE=10\nPAYMENT_TIMEOUT_MS=2000\n"
    )
    return infra, runtime


def test_parse_assignments() -> None:
    assert parse_assignments(["DB_POOL_SIZE=2", "URL=http://x:1/a=b"]) == {
        "DB_POOL_SIZE": "2",
        "URL": "http://x:1/a=b",
    }
    for bad in ["nope", "lower=1", "=1", "VERSION=2"]:
        with pytest.raises(ValueError):
            parse_assignments([bad])


def test_first_deploy_records_change(dirs: tuple[Path, Path]) -> None:
    infra, runtime = dirs
    env, record = plan_deploy(
        "order-service", "1.1.0", {"DB_POOL_SIZE": "2"}, False, infra, runtime
    )
    assert env == {"VERSION": "1.1.0", "DB_POOL_SIZE": "2"}
    assert record["previous_version"] == "1.0.0"
    assert record["changed_config"] == {"DB_POOL_SIZE": "2"}
    assert record["config"] == {"DB_POOL_SIZE": "2", "PAYMENT_TIMEOUT_MS": "2000"}


def test_overrides_accumulate_and_reset_rolls_back(dirs: tuple[Path, Path]) -> None:
    infra, runtime = dirs
    env, _ = plan_deploy("order-service", "1.1.0", {"DB_POOL_SIZE": "2"}, False, infra, runtime)
    write_env(runtime / "order-service.env", env)

    env2, rec2 = plan_deploy(
        "order-service", "1.2.0", {"PAYMENT_TIMEOUT_MS": "500"}, False, infra, runtime
    )
    assert env2 == {"VERSION": "1.2.0", "DB_POOL_SIZE": "2", "PAYMENT_TIMEOUT_MS": "500"}
    assert rec2["previous_version"] == "1.1.0"
    assert rec2["changed_config"] == {"PAYMENT_TIMEOUT_MS": "500"}
    write_env(runtime / "order-service.env", env2)

    env3, rec3 = plan_deploy("order-service", "1.0.0", {}, True, infra, runtime)
    assert env3 == {"VERSION": "1.0.0"}
    assert rec3["changed_config"] == {"DB_POOL_SIZE": "10", "PAYMENT_TIMEOUT_MS": "2000"}


def test_env_round_trip_and_history(tmp_path: Path) -> None:
    write_env(tmp_path / "x.env", {"VERSION": "2", "A": "b"})
    assert read_env(tmp_path / "x.env") == {"VERSION": "2", "A": "b"}
    append_history({"service": "s", "version": "2"}, tmp_path / "h.jsonl")
    append_history({"service": "s", "version": "3"}, tmp_path / "h.jsonl")
    lines = (tmp_path / "h.jsonl").read_text().splitlines()
    assert [json.loads(line)["version"] for line in lines] == ["2", "3"]
