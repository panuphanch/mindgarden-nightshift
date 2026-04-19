"""Tests for the ``claude -p`` subprocess wrapper in :mod:`sdk`.

We don't actually launch the CLI — we monkeypatch ``_spawn_claude`` so a fake
process object feeds canned stdout/stderr into ``_invoke_claude``. This keeps
the suite hermetic (no network, no binary on PATH) while still exercising the
JSON → ``LLMUsage`` mapping and the retry classification.
"""

from __future__ import annotations

import json

import pytest

from mindgarden_nightshift import sdk as sdk_mod
from mindgarden_nightshift.errors import ClaudeCliError, SchemaValidationError
from mindgarden_nightshift.sdk import LLMUsage, run_structured


class _FakeProcess:
    """Minimal stand-in for ``asyncio.subprocess.Process``."""

    def __init__(
        self,
        *,
        returncode: int,
        stdout: bytes,
        stderr: bytes,
    ) -> None:
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.stdin_received: bytes | None = None

    async def communicate(self, stdin: bytes | None = None) -> tuple[bytes, bytes]:
        self.stdin_received = stdin
        return self._stdout, self._stderr


_SUCCESS_PAYLOAD = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "api_error_status": None,
    "duration_ms": 2612,
    "duration_api_ms": 4126,
    "num_turns": 1,
    "result": '{"answer": "OK"}',
    "stop_reason": "end_turn",
    "session_id": "deadbeef",
    "total_cost_usd": 0.013346750000000001,
    "usage": {
        "input_tokens": 10,
        "cache_creation_input_tokens": 10159,
        "cache_read_input_tokens": 0,
        "output_tokens": 45,
    },
}


def test_run_structured_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_argv: list[list[str]] = []
    fake = _FakeProcess(
        returncode=0,
        stdout=json.dumps(_SUCCESS_PAYLOAD).encode("utf-8"),
        stderr=b"",
    )

    async def fake_spawn(argv: list[str]):
        captured_argv.append(argv)
        return fake

    monkeypatch.setattr(sdk_mod, "_spawn_claude", fake_spawn)

    import asyncio

    parsed, usage = asyncio.run(
        run_structured(
            prompt="please answer OK",
            system_prompt="you are terse",
            model="claude-haiku-4-5-20251001",
        )
    )

    assert parsed == {"answer": "OK"}
    assert isinstance(usage, LLMUsage)
    # 10 live + 10159 cache-create + 0 cache-read
    assert usage.input_tokens == 10 + 10159 + 0
    assert usage.output_tokens == 45
    assert usage.num_turns == 1
    assert usage.cost_usd == pytest.approx(0.01334675, rel=1e-6)
    assert usage.model == "claude-haiku-4-5-20251001"

    # Argv was the one-shot headless invocation, with prompt via stdin.
    argv = captured_argv[0]
    assert argv[1] == "-p"
    assert "--output-format" in argv and argv[argv.index("--output-format") + 1] == "json"
    assert "--tools" in argv and argv[argv.index("--tools") + 1] == ""
    assert "--dangerously-skip-permissions" in argv
    assert "--setting-sources" in argv and argv[argv.index("--setting-sources") + 1] == ""
    assert "--no-session-persistence" in argv
    assert "--model" in argv and argv[argv.index("--model") + 1] == "claude-haiku-4-5-20251001"
    assert fake.stdin_received == b"please answer OK"


def test_run_structured_transient_error_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = {"n": 0}

    async def flaky_spawn(argv: list[str]):  # noqa: ARG001
        attempts["n"] += 1
        return _FakeProcess(
            returncode=1,
            stdout=b"",
            stderr=b"Error: HTTP 503 Service Unavailable from upstream",
        )

    monkeypatch.setattr(sdk_mod, "_spawn_claude", flaky_spawn)

    import asyncio

    with pytest.raises(ClaudeCliError) as excinfo:
        asyncio.run(
            run_structured(
                prompt="hi",
                system_prompt="sys",
                model="claude-haiku-4-5-20251001",
            )
        )

    assert excinfo.value.is_transient is True
    assert excinfo.value.returncode == 1
    # tenacity: stop_after_attempt(3) → exactly 3 invocations on all-transient.
    assert attempts["n"] == 3


def test_run_structured_auth_error_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = {"n": 0}

    async def auth_fail_spawn(argv: list[str]):  # noqa: ARG001
        attempts["n"] += 1
        return _FakeProcess(
            returncode=1,
            stdout=b"",
            stderr=b"Error: Not authenticated. Please run `claude login`.",
        )

    monkeypatch.setattr(sdk_mod, "_spawn_claude", auth_fail_spawn)

    import asyncio

    with pytest.raises(ClaudeCliError) as excinfo:
        asyncio.run(
            run_structured(
                prompt="hi",
                system_prompt="sys",
                model="claude-haiku-4-5-20251001",
            )
        )

    assert excinfo.value.is_transient is False
    # Non-transient → tenacity bails after first attempt.
    assert attempts["n"] == 1


def test_run_structured_is_error_payload_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    bad = dict(_SUCCESS_PAYLOAD)
    bad["is_error"] = True
    bad["subtype"] = "error_during_execution"
    bad["api_error_status"] = 500

    async def spawn(argv: list[str]):  # noqa: ARG001
        return _FakeProcess(
            returncode=0,
            stdout=json.dumps(bad).encode("utf-8"),
            stderr=b"",
        )

    monkeypatch.setattr(sdk_mod, "_spawn_claude", spawn)

    import asyncio

    with pytest.raises(ClaudeCliError) as excinfo:
        asyncio.run(
            run_structured(
                prompt="hi",
                system_prompt="sys",
                model="claude-haiku-4-5-20251001",
            )
        )
    # error_during_execution is treated as transient — retried 3x.
    assert excinfo.value.is_transient is True


def _payload_with_result(result_text: str, *, input_tokens: int = 10, output_tokens: int = 20) -> dict:
    payload = dict(_SUCCESS_PAYLOAD)
    payload["result"] = result_text
    payload["usage"] = {
        "input_tokens": input_tokens,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "output_tokens": output_tokens,
    }
    payload["num_turns"] = 1
    return payload


def test_run_structured_repairs_malformed_json(monkeypatch: pytest.MonkeyPatch) -> None:
    # First call: body_md has unescaped inner quotes (exact bug shape from prod).
    broken = (
        '{"topic": "T", "collection": "IronPdf", '
        '"body_md": "## What It Is\\n\\nDescribed as "suitable for dynamic env" — oops."}'
    )
    repaired = (
        '{"topic": "T", "collection": "IronPdf", '
        '"body_md": "## What It Is\\n\\nDescribed as \\"suitable for dynamic env\\" — oops."}'
    )

    queue = [
        _FakeProcess(returncode=0, stdout=json.dumps(_payload_with_result(broken, input_tokens=100, output_tokens=200)).encode(), stderr=b""),
        _FakeProcess(returncode=0, stdout=json.dumps(_payload_with_result(repaired, input_tokens=30, output_tokens=40)).encode(), stderr=b""),
    ]
    spawn_calls: list[list[str]] = []

    async def fake_spawn(argv: list[str]):
        spawn_calls.append(argv)
        return queue.pop(0)

    monkeypatch.setattr(sdk_mod, "_spawn_claude", fake_spawn)

    import asyncio

    parsed, usage = asyncio.run(
        run_structured(
            prompt="please answer OK",
            system_prompt="sys",
            model="claude-sonnet-4-6",
        )
    )

    assert parsed["topic"] == "T"
    assert parsed["collection"] == "IronPdf"
    assert "suitable for dynamic env" in parsed["body_md"]
    # Exactly two spawns: original + one repair attempt.
    assert len(spawn_calls) == 2
    # Usage is merged across both calls.
    assert usage.input_tokens == 100 + 30
    assert usage.output_tokens == 200 + 40
    assert usage.num_turns == 1 + 1
    assert usage.model == "claude-sonnet-4-6"


def test_run_structured_repair_failure_reraises_original(monkeypatch: pytest.MonkeyPatch) -> None:
    broken1 = '{"topic": "T", "body_md": "oops "quoted" bad"}'
    broken2 = '{"topic": "T", "body_md": "still "broken" again"}'

    queue = [
        _FakeProcess(returncode=0, stdout=json.dumps(_payload_with_result(broken1)).encode(), stderr=b""),
        _FakeProcess(returncode=0, stdout=json.dumps(_payload_with_result(broken2)).encode(), stderr=b""),
    ]
    spawn_calls: list[list[str]] = []

    async def fake_spawn(argv: list[str]):
        spawn_calls.append(argv)
        return queue.pop(0)

    monkeypatch.setattr(sdk_mod, "_spawn_claude", fake_spawn)

    import asyncio

    with pytest.raises(SchemaValidationError):
        asyncio.run(
            run_structured(
                prompt="p",
                system_prompt="sys",
                model="claude-sonnet-4-6",
            )
        )

    # Exactly two spawns — no third retry after repair failure.
    assert len(spawn_calls) == 2


def test_run_structured_no_repair_when_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn_calls: list[list[str]] = []

    async def fake_spawn(argv: list[str]):
        spawn_calls.append(argv)
        return _FakeProcess(
            returncode=0,
            stdout=json.dumps(_SUCCESS_PAYLOAD).encode(),
            stderr=b"",
        )

    monkeypatch.setattr(sdk_mod, "_spawn_claude", fake_spawn)

    import asyncio

    parsed, _usage = asyncio.run(
        run_structured(
            prompt="p",
            system_prompt="sys",
            model="claude-haiku-4-5-20251001",
        )
    )

    assert parsed == {"answer": "OK"}
    # No repair call.
    assert len(spawn_calls) == 1
