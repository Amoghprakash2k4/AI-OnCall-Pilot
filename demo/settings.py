"""Settings for the public demo, read from DEMO_* environment variables or `.env`.

DEMO_ACCESS_CODE=some-long-random-string   # required for live runs; unset = replays only
DEMO_DAILY_RUNS=15                         # live runs per UTC day, for everyone together
DEMO_RUNS_PER_VISITOR=3                    # live runs per visitor (IP) per UTC day
"""

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Scenarios offered on the page. Chosen from the fix_resolved eval: five the agent fixed
# end to end, plus db_lock, where the right move is to NOT act and hand over to a human.
DEFAULT_SCENARIOS = [
    "payment_down",
    "bad_deploy",
    "wrong_payment_url",
    "gateway_timeout",
    "memory_leak",
    "db_lock",
]


class DemoSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", env_prefix="DEMO_", extra="ignore"
    )

    access_code: SecretStr | None = None
    daily_runs: int = Field(default=15, ge=0)
    runs_per_visitor: int = Field(default=3, ge=0)
    cooldown_seconds: float = Field(default=30, ge=0)  # quiet time between two runs
    scenarios: list[str] = Field(default_factory=lambda: list(DEFAULT_SCENARIOS))
    host: str = "127.0.0.1"  # behind Caddy; never bind the demo itself to 0.0.0.0
    port: int = 8000
    # Alerts must stay clear this long to count as resolved (the CLI uses 60 s; a
    # visitor is waiting, and 20 s still shows the alert really went away).
    settle_seconds: float = Field(default=20, gt=0)
    state_dir: Path = Path("demo/state")  # git-ignored: incident DB, deploy log, usage
    policy_path: Path = Path("demo/policy.yaml")
    recordings_dir: Path = Path("demo/recordings")
    trust_proxy: bool = True  # take the visitor IP from X-Forwarded-For set by Caddy

    @property
    def live_enabled(self) -> bool:
        return bool(self.access_code and self.access_code.get_secret_value())
