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
    """LLM returned JSON that didn't match the expected schema.

    Optional attributes carry enough context for the failure log to
    reproduce the issue offline without a full rerun.
    """

    def __init__(
        self,
        message: str,
        *,
        raw_result: str = "",
        stop_reason: str = "",
        prompt_len: int = 0,
        model: str = "",
    ) -> None:
        super().__init__(message)
        self.raw_result = raw_result
        self.stop_reason = stop_reason
        self.prompt_len = prompt_len
        self.model = model


class ClaudeCliError(NightshiftError):
    """The ``claude -p`` subprocess failed, timed out, or reported an error."""

    def __init__(self, returncode: int, stderr: str, *, is_transient: bool) -> None:
        super().__init__(f"claude CLI exit={returncode}: {stderr[:400]}")
        self.returncode = returncode
        self.stderr = stderr
        self.is_transient = is_transient


def _is_retryable(exc: BaseException) -> bool:
    """True for transient errors worth retrying (claude CLI + httpx)."""
    if isinstance(exc, ClaudeCliError):
        return exc.is_transient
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
