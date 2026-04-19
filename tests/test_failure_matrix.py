"""End-to-end failure-matrix tests via the fake-claude simulator.

These tests launch ``tests/fake_claude.py`` as a real subprocess (setting
``MINDGARDEN_CLAUDE_BIN`` and ``FAKE_CLAUDE_SCENARIO``) so the actual
``sdk._spawn_claude`` path is exercised — not a monkeypatch. Each case
pins an expected outcome for a known failure class so regressions surface
immediately when someone edits ``sdk.run_structured`` or the prompts.

When you discover a new failure class in production, add a scenario in
``tests/fake_claude.py`` and a corresponding case here.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from mindgarden_nightshift.errors import ClaudeCliError, SchemaValidationError
from mindgarden_nightshift.sdk import run_structured

_FAKE_CLAUDE = Path(__file__).parent / "fake_claude.py"


@pytest.fixture
def fake_claude(monkeypatch: pytest.MonkeyPatch):
    """Point sdk.CLAUDE_BIN at the simulator for this test."""
    from mindgarden_nightshift import sdk as sdk_mod

    monkeypatch.setattr(sdk_mod, "CLAUDE_BIN", sys.executable)
    # We prepend `tests/fake_claude.py` to argv via a shim: set CLAUDE_BIN
    # to python, then patch _build_argv to inject the script path.
    orig_build_argv = sdk_mod._build_argv

    def patched_build_argv(**kwargs):
        argv = orig_build_argv(**kwargs)
        # argv[0] is CLAUDE_BIN (python). Inject the script right after.
        return [argv[0], str(_FAKE_CLAUDE), *argv[1:]]

    monkeypatch.setattr(sdk_mod, "_build_argv", patched_build_argv)
    yield


def _set_scenario(monkeypatch: pytest.MonkeyPatch, scenario: str) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_SCENARIO", scenario)


def _call(scenario: str, monkeypatch: pytest.MonkeyPatch):
    _set_scenario(monkeypatch, scenario)
    return asyncio.run(
        run_structured(
            prompt="test prompt",
            system_prompt="test system",
            model="claude-haiku-4-5-20251001",
        )
    )


# --- Happy paths ------------------------------------------------------------


def test_valid_json(fake_claude, monkeypatch):
    parsed, usage = _call("valid", monkeypatch)
    assert parsed["topic"] == "Fake topic"
    assert parsed["collection"] == "IronPdf"
    assert usage.num_turns == 1  # no repair


def test_fence_wrapped_json(fake_claude, monkeypatch):
    parsed, usage = _call("fence_wrapped", monkeypatch)
    assert parsed["topic"] == "Fake topic"
    assert usage.num_turns == 1  # sdk strips fences without a repair call


def test_stray_prose_around_json(fake_claude, monkeypatch):
    parsed, usage = _call("stray_prose", monkeypatch)
    assert parsed["topic"] == "Fake topic"
    assert usage.num_turns == 1  # substring extraction handles this


# --- Recoverable via repair -------------------------------------------------


def test_unescaped_quote_recovers_via_repair(fake_claude, monkeypatch):
    parsed, usage = _call("unescaped_quote", monkeypatch)
    assert parsed["topic"] == "Fake topic"
    # Primary + repair = 2 turns summed.
    assert usage.num_turns == 2


def test_unescaped_quote_nested_in_atomic_recovers_with_strengthened_prompt(
    fake_claude, monkeypatch
):
    """Regression pin for 2026-04-19 IronPDF failure: an unescaped " in
    atomic_notes[].body_md broke the parser, AND the bare repair prompt
    also returned broken JSON. The simulator only emits valid JSON when
    the repair prompt carries BROKEN/FIXED examples plus a top-level
    field echo — so this test fails if those strengthenings regress."""
    parsed, usage = _call("unescaped_quote_repair_also_broken", monkeypatch)
    assert parsed["topic"] == "IronPDF Java Engine Maven Dependency"
    assert parsed["atomic_notes"][0]["title"] == "IronPDF Maven engine dependency"
    assert usage.num_turns == 2


def test_raw_newline_recovers_via_repair(fake_claude, monkeypatch):
    parsed, usage = _call("raw_newline", monkeypatch)
    assert parsed["topic"] == "Fake topic"
    assert usage.num_turns == 2


def test_trailing_comma_recovers_via_repair(fake_claude, monkeypatch):
    parsed, usage = _call("trailing_comma", monkeypatch)
    assert parsed["topic"] == "Fake topic"
    assert usage.num_turns == 2


def test_truncation_recovers_via_shorter_rewrite(fake_claude, monkeypatch):
    parsed, usage = _call("truncated_recoverable", monkeypatch)
    # Simulator returns the shortened body when repair prompt contains
    # "STAY UNDER" — proving truncation-aware repair path ran.
    assert parsed["topic"] == "Fake topic (shortened)"
    assert "Short rewrite" in parsed["body_md"]
    assert usage.num_turns == 2


def test_unterminated_string_routes_to_truncation_repair(fake_claude, monkeypatch):
    """Regression pin for 2026-04-19: body truncated mid-prose but
    stop_reason is end_turn, not max_tokens. The parse error
    ('Unterminated string ...') must trigger the truncation-aware repair
    path — not the quote-escape one."""
    parsed, usage = _call("unterminated_string_stop_reason_end_turn", monkeypatch)
    assert parsed["topic"] == "Fake topic (shortened)"
    assert usage.num_turns == 2


# --- Unrecoverable — should bubble up cleanly --------------------------------


def test_truncation_unrecoverable_raises(fake_claude, monkeypatch):
    with pytest.raises(SchemaValidationError):
        _call("truncated_unrecoverable", monkeypatch)


def test_refusal_raises(fake_claude, monkeypatch):
    # The simulator returns plain prose; _extract_json can't find a JSON
    # object and raises. Repair also gets prose back, so it re-raises.
    with pytest.raises(SchemaValidationError):
        _call("refusal", monkeypatch)


def test_empty_result_raises(fake_claude, monkeypatch):
    with pytest.raises(SchemaValidationError):
        _call("empty_result", monkeypatch)


# --- CLI-level errors -------------------------------------------------------


def test_is_error_transient_retries_then_raises(fake_claude, monkeypatch):
    # is_error=True with subtype!="error_max_turns" → transient → llm_retry
    # fires 3x then gives up. Each call returns same error payload.
    with pytest.raises(ClaudeCliError) as excinfo:
        _call("is_error_transient", monkeypatch)
    assert excinfo.value.is_transient is True


def test_is_error_max_turns_is_not_retried(fake_claude, monkeypatch):
    with pytest.raises(ClaudeCliError) as excinfo:
        _call("is_error_max_turns", monkeypatch)
    assert excinfo.value.is_transient is False


def test_rate_limited_retries_then_raises(fake_claude, monkeypatch):
    # Non-zero exit with "429" in stderr → transient via _infer_transient.
    with pytest.raises(ClaudeCliError) as excinfo:
        _call("rate_limited", monkeypatch)
    assert excinfo.value.is_transient is True


# --- Schema-valid-JSON-but-missing-fields -----------------------------------


def test_missing_field_parses_but_fails_downstream(fake_claude, monkeypatch):
    """The JSON parses cleanly; schema validation lives in synthesizer.py,
    so run_structured returns the partial dict and downstream code decides
    what to do. This pins the contract: run_structured does not enforce
    caller schema.
    """
    parsed, _usage = _call("missing_field", monkeypatch)
    assert "topic" not in parsed
    assert parsed["collection"] == "IronPdf"
