"""Exception hierarchy + shared retry decorator."""

from __future__ import annotations

from tenacity import retry, stop_after_attempt, wait_exponential
from tenacity.retry import retry_base


class NightshiftError(Exception):
    """Base class."""


class PreflightError(NightshiftError):
    """Raised when startup checks fail (exit 2)."""


class BudgetExhausted(NightshiftError):
    """Raised by BudgetTracker when the hard cap is hit."""


class SideProjectsLeak(NightshiftError):
    """Guardrail failure — synthesizer tried to emit a Side Projects note."""


class SchemaValidationError(NightshiftError):
    """LLM returned JSON that didn't match the expected schema."""


def _is_retryable(exc: BaseException) -> bool:
    """True for transient API errors worth retrying (Anthropic SDK + httpx)."""
    name = type(exc).__name__
    if name in {"APIConnectionError", "APITimeoutError", "ConnectError", "ReadTimeout"}:
        return True
    if name in {"APIStatusError", "RateLimitError", "InternalServerError", "HTTPStatusError"}:
        status = getattr(exc, "status_code", None)
        if status is None:
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None) if response else None
        return status in {408, 429, 500, 502, 503, 504}
    return False


class _RetryIfPredicate(retry_base):
    def __call__(self, retry_state):
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        return bool(exc and _is_retryable(exc))


llm_retry = retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=2, min=2, max=30),
    retry=_RetryIfPredicate(),
)
