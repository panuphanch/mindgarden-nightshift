"""Thin async wrapper around the headless ``claude -p`` CLI.

Every LLM call in the pipeline goes through :func:`run_structured`, which:

* Shells out to ``claude -p --output-format json`` via
  ``asyncio.create_subprocess_exec`` (argv-based, no shell interpolation).
* Forces ``--tools ""`` so there is no tool loop — we're doing one-shot
  structured generation and Python does the expensive work (Brave HTTP,
  vault grep) outside this surface.
* Extracts JSON from the model's ``result`` text (tolerates ```json fences).
* Returns a ``(parsed_json, usage)`` tuple for budget accounting.

Keeping this in one place means adding prompt caching / stream hooks / retries
touches a single surface.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
from dataclasses import dataclass
from typing import Any

from .errors import ClaudeCliError, SchemaValidationError, llm_retry

_LOG = logging.getLogger("mindgarden_nightshift.sdk")

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)

_TOP_LEVEL_KEY_RE = re.compile(r'"([A-Za-z_][A-Za-z0-9_]*)"\s*:')

CLAUDE_BIN = os.environ.get("MINDGARDEN_CLAUDE_BIN") or shutil.which("claude") or "claude"

_SUBPROCESS_TIMEOUT_S = 300.0

_TRANSIENT_MARKERS = (
    "rate limit",
    "overloaded",
    "timeout",
    "timed out",
    "connection",
    " 408",
    " 429",
    " 500",
    " 502",
    " 503",
    " 504",
)


@dataclass
class LLMUsage:
    input_tokens: int
    output_tokens: int
    num_turns: int
    cost_usd: float | None
    model: str | None


def _extract_json(text: str) -> Any:
    text = text.strip()
    m = _FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()
    # Sometimes the model prefixes commentary; grab the outermost {...} or [...] block.
    if not text.startswith(("{", "[")):
        obj_start = text.find("{")
        arr_start = text.find("[")
        candidates = [(p, o, c) for p, o, c in ((obj_start, "{", "}"), (arr_start, "[", "]")) if p != -1]
        if candidates:
            start, _opener, closer = min(candidates, key=lambda x: x[0])
            end = text.rfind(closer)
            if end > start:
                text = text[start : end + 1]
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise SchemaValidationError(f"LLM returned non-JSON output: {e}\n---\n{text[:800]}") from e


def _infer_transient(stderr: str) -> bool:
    s = stderr.lower()
    return any(m in s for m in _TRANSIENT_MARKERS)


def _build_argv(*, model: str, system_prompt: str, effort: str | None) -> list[str]:
    argv = [
        CLAUDE_BIN,
        "-p",
        "--model",
        model,
        "--system-prompt",
        system_prompt,
        "--tools",
        "",
        "--output-format",
        "json",
        "--dangerously-skip-permissions",
        "--setting-sources",
        "",
        "--no-session-persistence",
    ]
    if effort:
        argv.extend(["--effort", effort])
    return argv


async def _spawn_claude(argv: list[str]) -> asyncio.subprocess.Process:
    """Spawn the claude CLI as an argv-based subprocess (no shell)."""
    try:
        return await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as e:
        raise ClaudeCliError(
            127,
            f"Claude CLI not found at {CLAUDE_BIN!r}: {e}",
            is_transient=False,
        ) from e


async def _invoke_claude(
    *,
    prompt: str,
    system_prompt: str,
    model: str,
    effort: str | None,
) -> dict[str, Any]:
    argv = _build_argv(model=model, system_prompt=system_prompt, effort=effort)
    proc = await _spawn_claude(argv)

    try:
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(prompt.encode("utf-8")),
            timeout=_SUBPROCESS_TIMEOUT_S,
        )
    except asyncio.TimeoutError as e:
        proc.kill()
        try:
            await proc.wait()
        except Exception:  # noqa: BLE001
            pass
        raise ClaudeCliError(
            -1,
            f"Claude CLI timed out after {_SUBPROCESS_TIMEOUT_S:.0f}s",
            is_transient=True,
        ) from e

    stderr_text = stderr.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        raise ClaudeCliError(
            proc.returncode or 1,
            stderr_text,
            is_transient=_infer_transient(stderr_text),
        )

    try:
        payload = json.loads(stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as e:
        snippet = stdout[:500].decode("utf-8", errors="replace")
        raise ClaudeCliError(
            0,
            f"invalid JSON from claude -p: {e}; stdout[:500]={snippet!r}",
            is_transient=True,
        ) from e

    if payload.get("is_error"):
        subtype = payload.get("subtype", "")
        api_status = payload.get("api_error_status")
        raise ClaudeCliError(
            0,
            f"claude -p reported error: subtype={subtype} api_status={api_status} stderr={stderr_text[:200]}",
            is_transient=subtype != "error_max_turns",
        )

    return payload


_REPAIR_SYSTEM_PROMPT = (
    "You are a strict JSON repair assistant. You will receive a broken JSON "
    "string plus the Python parser error it produced. Return ONLY the "
    "corrected JSON — no prose, no code fences, no explanations.\n\n"
    "RULES:\n"
    "1. Every inner double quote inside a string value MUST be escaped as \\\".\n"
    "2. Every raw newline inside a string value MUST be escaped as \\n.\n"
    "3. Preserve every original field, ordering, and content. Fix syntax only.\n\n"
    "EXAMPLE — unescaped inner quote inside a nested string:\n"
    'BROKEN: {"body_md": "The changelog recorded: "Supports X as a dependency." This marks the start."}\n'
    'FIXED:  {"body_md": "The changelog recorded: \\"Supports X as a dependency.\\" This marks the start."}\n\n'
    "EXAMPLE — raw newline inside a string:\n"
    'BROKEN: {"body_md": "line one\nline two"}\n'
    'FIXED:  {"body_md": "line one\\nline two"}\n\n'
    "Before returning, walk every string value once more. If any value still "
    "contains a literal \" or a literal newline, escape it. Output ONLY the "
    "JSON object."
)

_TRUNCATION_REPAIR_SYSTEM_PROMPT = (
    "You are a JSON repair assistant. The previous output was truncated by "
    "max_tokens mid-string — you cannot 'fix' the broken output, you must "
    "rewrite the same content as shorter valid JSON. STAY UNDER 500 words "
    "total across all string values. Preserve the same top-level fields and "
    "structure, but shorten the prose — trim examples, drop the least "
    "important section, and cut redundant restatements. Return ONLY the "
    "corrected JSON — no prose, no code fences. All inner double quotes "
    "must be escaped as \\\"."
)


def _usage_from_payload(payload: dict[str, Any], *, model: str) -> LLMUsage:
    u = payload.get("usage") or {}
    return LLMUsage(
        input_tokens=int(u.get("input_tokens", 0) or 0)
        + int(u.get("cache_read_input_tokens", 0) or 0)
        + int(u.get("cache_creation_input_tokens", 0) or 0),
        output_tokens=int(u.get("output_tokens", 0) or 0),
        num_turns=int(payload.get("num_turns", 0) or 0),
        cost_usd=payload.get("total_cost_usd"),
        model=model,
    )


def _merge_usage(a: LLMUsage, b: LLMUsage) -> LLMUsage:
    def _sum_cost(x: float | None, y: float | None) -> float | None:
        if x is None and y is None:
            return None
        return (x or 0.0) + (y or 0.0)

    return LLMUsage(
        input_tokens=a.input_tokens + b.input_tokens,
        output_tokens=a.output_tokens + b.output_tokens,
        num_turns=a.num_turns + b.num_turns,
        cost_usd=_sum_cost(a.cost_usd, b.cost_usd),
        model=a.model,
    )


async def _repair_json_once(
    *,
    broken_text: str,
    parse_error: str,
    model: str,
    effort: str | None,
    truncated: bool,
) -> tuple[Any, LLMUsage]:
    """Ask the model to re-emit valid JSON. Single attempt; propagates errors.

    When ``truncated`` is True the primary output was cut off by max_tokens,
    so we switch to a system prompt that asks for a shorter *rewrite* rather
    than a 1:1 re-emit — an un-truncated repair of the same content would
    just hit the same ceiling.
    """
    _LOG.info(
        "sdk.repair_json_attempt: truncated=%s parse_error=%s",
        truncated,
        parse_error[:120],
    )
    if truncated:
        system_prompt = _TRUNCATION_REPAIR_SYSTEM_PROMPT
        repair_prompt = (
            "The previous output was truncated by max_tokens. "
            "STAY UNDER 500 words and re-emit a shorter rewrite.\n"
            f"Parser error: {parse_error}\n\n"
            f"Truncated output:\n{broken_text}\n\n"
            "Return a shorter rewrite as valid JSON only."
        )
    else:
        system_prompt = _REPAIR_SYSTEM_PROMPT
        # Echo the field names we observed in the broken text so the
        # repair pass can't accidentally drop any of them while fixing
        # syntax. Dedupe in first-seen order.
        seen: list[str] = []
        for match in _TOP_LEVEL_KEY_RE.findall(broken_text):
            if match not in seen:
                seen.append(match)
        field_hint = (
            f"Preserve these top-level fields exactly: {', '.join(seen)}.\n\n"
            if seen
            else ""
        )
        repair_prompt = (
            f"The previous output was not valid JSON.\n"
            f"Parser error: {parse_error}\n\n"
            f"{field_hint}"
            f"Broken output:\n{broken_text}\n\n"
            f"Return the corrected JSON only."
        )
    payload = await _invoke_claude(
        prompt=repair_prompt,
        system_prompt=system_prompt,
        model=model,
        effort=effort,
    )
    text = (payload.get("result") or "").strip()
    if not text:
        raise SchemaValidationError("claude -p repair returned no result text.")
    _LOG.debug("Claude CLI repair raw result: %s", text[:500])
    parsed = _extract_json(text)
    usage = _usage_from_payload(payload, model=model)
    return parsed, usage


@llm_retry
async def run_structured(
    *,
    prompt: str,
    system_prompt: str,
    model: str,
    max_turns: int = 1,  # noqa: ARG001 — kept for API compatibility; CLI always runs one-shot with --tools ""
    effort: str | None = None,
) -> tuple[Any, LLMUsage]:
    """One-shot structured LLM call, returning parsed JSON + usage.

    If the model returns malformed JSON, we attempt ONE repair pass (same
    model, a dedicated repair system prompt). The returned ``LLMUsage`` sums
    tokens and turns across both calls so budget accounting stays honest.
    """
    payload = await _invoke_claude(
        prompt=prompt,
        system_prompt=system_prompt,
        model=model,
        effort=effort,
    )

    usage = _usage_from_payload(payload, model=model)
    stop_reason = payload.get("stop_reason") or ""

    text = (payload.get("result") or "").strip()
    if not text:
        raise SchemaValidationError(
            "claude -p returned no result text.",
            raw_result="",
            stop_reason=stop_reason,
            prompt_len=len(prompt),
            model=model,
        )
    _LOG.debug("Claude CLI raw result: %s", text[:500])
    try:
        parsed = _extract_json(text)
    except SchemaValidationError as original:
        # The CLI sometimes reports stop_reason=end_turn even when the
        # body_md string is obviously cut off mid-prose. The Python JSON
        # parser message ("Unterminated string starting at ...") is a
        # more reliable signal, so combine both.
        truncated = (
            stop_reason == "max_tokens"
            or "Unterminated string" in str(original)
        )
        try:
            parsed, repair_usage = await _repair_json_once(
                broken_text=text,
                parse_error=str(original),
                model=model,
                effort=effort,
                truncated=truncated,
            )
        except SchemaValidationError:
            raise SchemaValidationError(
                str(original),
                raw_result=text,
                stop_reason=stop_reason,
                prompt_len=len(prompt),
                model=model,
            ) from None
        usage = _merge_usage(usage, repair_usage)
    return parsed, usage
