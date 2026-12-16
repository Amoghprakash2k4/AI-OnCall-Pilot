"""Provider-neutral errors. Adapters translate SDK/HTTP errors into these, so the
retry wrapper and the agent never need to know which provider is behind the call.

    LLMError
    ├── LLMTransientError      worth retrying (the same request may succeed later)
    │   ├── LLMRateLimitError  HTTP 429: too many requests/tokens for your quota
    │   ├── LLMServerError     HTTP 5xx: provider-side problem
    │   └── LLMTimeoutError    no answer within the timeout
    └── LLMRequestError        our fault (bad key, bad model name, bad request): don't retry
"""


class LLMError(Exception):
    """Base class for every LLM failure."""

    def __init__(self, message: str, *, provider: str = "", status_code: int | None = None):
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code


class LLMTransientError(LLMError):
    """A failure that may go away if we wait and try again."""

    def __init__(self, message: str, *, retry_after: float | None = None, **kwargs) -> None:
        super().__init__(message, **kwargs)
        self.retry_after = retry_after  # seconds the provider asked us to wait, if it said


class LLMRateLimitError(LLMTransientError):
    """HTTP 429. On free tiers this is the most common error."""


class LLMServerError(LLMTransientError):
    """HTTP 5xx from the provider."""


class LLMTimeoutError(LLMTransientError):
    """The provider did not answer in time."""


class LLMRequestError(LLMError):
    """A request the provider rejected for a reason retrying will not fix."""
