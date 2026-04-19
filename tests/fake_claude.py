#!/usr/bin/env python3
"""Fake `claude -p` CLI for hermetic end-to-end testing.

Point ``MINDGARDEN_CLAUDE_BIN`` at ``python tests/fake_claude.py`` and pick
a scenario via ``FAKE_CLAUDE_SCENARIO``. This exercises the real subprocess
path (``sdk._spawn_claude``) without hitting the network.

Scenarios cover every failure class the production pipeline has seen or
might see; see ``SCENARIOS`` below for the full catalog.

The simulator detects whether a call is a JSON-repair retry by inspecting
``--system-prompt`` for ``"JSON repair assistant"``. Primary calls and
repair calls can therefore emit different payloads in the same scenario
(e.g. primary returns broken JSON, repair returns fixed JSON).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any


def _make_payload(
    *,
    result_text: str,
    stop_reason: str = "end_turn",
    is_error: bool = False,
    subtype: str = "success",
    api_error_status: int | None = None,
    input_tokens: int = 20,
    output_tokens: int = 100,
    num_turns: int = 1,
) -> dict[str, Any]:
    return {
        "type": "result",
        "subtype": subtype,
        "is_error": is_error,
        "api_error_status": api_error_status,
        "duration_ms": 100,
        "duration_api_ms": 80,
        "num_turns": num_turns,
        "result": result_text,
        "stop_reason": stop_reason,
        "session_id": "fake-claude-session",
        "total_cost_usd": 0.0,
        "usage": {
            "input_tokens": input_tokens,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "output_tokens": output_tokens,
        },
    }


_VALID_JSON_RESULT = json.dumps(
    {
        "topic": "Fake topic",
        "collection": "IronPdf",
        "up": ["Parent Note"],
        "related": [],
        "rank": 3,
        "garden_tag": "garden/cultivate",
        "body_md": (
            "## What It Is\n\nA fake synthesized note for tests.\n\n"
            "## Why It Matters\n\nSmoke test only.\n"
        ),
        "atomic_notes": [],
    }
)


_BROKEN_UNESCAPED_QUOTES = (
    '{\n'
    '  "topic": "Fake topic",\n'
    '  "collection": "IronPdf",\n'
    '  "up": [],\n'
    '  "related": [],\n'
    '  "rank": 3,\n'
    '  "garden_tag": "garden/plant",\n'
    '  "body_md": "## What It Is\\n\\n'
    'Described as "suitable for dynamic environments" in the docs.\\n"\n'
    '}'
)


# Mirrors the 2026-04-19 IronPDF failure: top-level note plus an
# atomic_notes[] entry whose body_md contains a literal "..." that should
# have been escaped as \"...\".
_BROKEN_UNESCAPED_QUOTES_NESTED = (
    '{\n'
    '  "topic": "IronPDF Java Engine Maven Dependency",\n'
    '  "collection": "IronPdf",\n'
    '  "up": ["IronPdf Java"],\n'
    '  "related": [],\n'
    '  "rank": 1,\n'
    '  "garden_tag": "garden/cultivate",\n'
    '  "body_md": "## What It Is\\n\\nIronPDF for Java separates engine binaries.\\n",\n'
    '  "atomic_notes": [\n'
    '    {\n'
    '      "kind": "thing",\n'
    '      "title": "IronPDF Maven engine dependency",\n'
    '      "collection": "IronPdf",\n'
    '      "related": [],\n'
    '      "rank": 3,\n'
    '      "garden_tag": "garden/plant",\n'
    '      "body_md": "## What It Is\\n\\nThe changelog recorded: "Supports ironpdf-engine as a Maven dependency." This marks the point of formal support.\\n"\n'
    '    }\n'
    '  ]\n'
    '}'
)


_VALID_JSON_RESULT_NESTED = json.dumps(
    {
        "topic": "IronPDF Java Engine Maven Dependency",
        "collection": "IronPdf",
        "up": ["IronPdf Java"],
        "related": [],
        "rank": 1,
        "garden_tag": "garden/cultivate",
        "body_md": "## What It Is\n\nIronPDF for Java separates engine binaries.\n",
        "atomic_notes": [
            {
                "kind": "thing",
                "title": "IronPDF Maven engine dependency",
                "collection": "IronPdf",
                "related": [],
                "rank": 3,
                "garden_tag": "garden/plant",
                "body_md": "## What It Is\n\nThe changelog recorded: \"Supports ironpdf-engine as a Maven dependency.\" This marks the point of formal support.\n",
            }
        ],
    }
)


_TRUNCATED_BODY = (
    '{\n'
    '  "topic": "Fake topic",\n'
    '  "collection": "IronPdf",\n'
    '  "up": [],\n'
    '  "related": [],\n'
    '  "rank": 3,\n'
    '  "garden_tag": "garden/cultivate",\n'
    '  "body_md": "## What It Is\\n\\nThis output was cut off by max_tokens mid-wor'
    # no closing quote, no closing brace -> unterminated string
)


_RAW_NEWLINE_IN_STRING = (
    '{\n'
    '  "topic": "Fake topic",\n'
    '  "collection": "IronPdf",\n'
    '  "up": [],\n'
    '  "related": [],\n'
    '  "rank": 3,\n'
    '  "garden_tag": "garden/plant",\n'
    '  "body_md": "## What It Is\n\nLiteral newline, not \\n."\n'
    '}'
)


_TRAILING_COMMA = (
    '{\n'
    '  "topic": "Fake topic",\n'
    '  "collection": "IronPdf",\n'
    '  "up": [],\n'
    '  "related": [],\n'
    '  "rank": 3,\n'
    '  "garden_tag": "garden/plant",\n'
    '  "body_md": "## What It Is\\n\\nTrailing comma below.",\n'
    '}'
)


_FENCE_WRAPPED = f"```json\n{_VALID_JSON_RESULT}\n```"


_STRAY_PROSE = (
    "Here is the note you requested:\n\n"
    f"{_VALID_JSON_RESULT}\n\n"
    "Let me know if you need revisions."
)


_REFUSAL = "I can't help with that request. Please try rephrasing."


_MISSING_FIELD = json.dumps(
    {
        "collection": "IronPdf",
        "up": [],
        "related": [],
        "rank": 3,
        "garden_tag": "garden/plant",
        "body_md": "## What It Is\n\nThis object has no 'topic' field.\n",
        "atomic_notes": [],
    }
)


# Short valid body emitted when the repair prompt requests a shorter rewrite.
_SHORT_VALID_RESULT = json.dumps(
    {
        "topic": "Fake topic (shortened)",
        "collection": "IronPdf",
        "up": [],
        "related": [],
        "rank": 3,
        "garden_tag": "garden/cultivate",
        "body_md": "## What It Is\n\nShort rewrite under 100 words.\n",
        "atomic_notes": [],
    }
)


def _is_repair_call(system_prompt: str) -> bool:
    return "JSON repair assistant" in system_prompt


def _is_truncation_aware_repair(prompt: str) -> bool:
    """The truncation-aware repair prompt (once implemented) will include
    a specific marker so the simulator can branch on it."""
    return "STAY UNDER" in prompt or "shorter rewrite" in prompt.lower()


def _is_strengthened_quote_repair(*, system_prompt: str, prompt: str) -> bool:
    """The hardened non-truncation repair prompt carries explicit
    BROKEN/FIXED examples in the system text and a "Preserve these
    top-level fields" line in the user text. Both must be present for
    this scenario to consider the strengthening 'in effect'."""
    has_examples = "BROKEN:" in system_prompt and "FIXED:" in system_prompt
    has_field_echo = "Preserve these top-level fields" in prompt
    return has_examples and has_field_echo


def _scenario_output(scenario: str, *, system_prompt: str, prompt: str) -> dict[str, Any] | None:
    """Return the payload dict to emit, or None if we should error-exit instead."""
    repair = _is_repair_call(system_prompt)

    if scenario == "valid":
        return _make_payload(result_text=_VALID_JSON_RESULT)

    if scenario == "unescaped_quote":
        if repair:
            return _make_payload(result_text=_VALID_JSON_RESULT)
        return _make_payload(result_text=_BROKEN_UNESCAPED_QUOTES)

    if scenario == "unescaped_quote_repair_also_broken":
        # Regression pin for 2026-04-19 IronPDF failure: primary returns
        # broken JSON with unescaped quotes nested in atomic_notes[].
        # The bare repair prompt also returns broken JSON (which is what
        # we observed in production). Only the *strengthened* repair
        # prompt — with BROKEN/FIXED examples AND field-echo — recovers.
        if repair:
            if _is_strengthened_quote_repair(system_prompt=system_prompt, prompt=prompt):
                return _make_payload(result_text=_VALID_JSON_RESULT_NESTED)
            return _make_payload(result_text=_BROKEN_UNESCAPED_QUOTES_NESTED)
        return _make_payload(result_text=_BROKEN_UNESCAPED_QUOTES_NESTED)

    if scenario == "truncated_unrecoverable":
        # Every call truncates. The production pipeline should bubble up
        # SchemaValidationError and the item should be deferred + logged.
        return _make_payload(
            result_text=_TRUNCATED_BODY,
            stop_reason="max_tokens",
            output_tokens=900,
        )

    if scenario == "truncated_recoverable":
        # Primary call truncates. Repair call — if it uses the
        # truncation-aware prompt — gets a short valid result.
        if repair:
            if _is_truncation_aware_repair(prompt):
                return _make_payload(result_text=_SHORT_VALID_RESULT)
            # Non-truncation-aware repair still tries to emit the same
            # long content and gets truncated again.
            return _make_payload(
                result_text=_TRUNCATED_BODY,
                stop_reason="max_tokens",
                output_tokens=900,
            )
        return _make_payload(
            result_text=_TRUNCATED_BODY,
            stop_reason="max_tokens",
            output_tokens=900,
        )

    if scenario == "unterminated_string_stop_reason_end_turn":
        # Regression pin for the 2026-04-19 bug: body cut off mid-prose
        # but the CLI reports stop_reason=end_turn instead of max_tokens.
        # sdk.run_structured must detect truncation from the parse-error
        # text ("Unterminated string ...") and route to the
        # truncation-aware repair prompt.
        if repair:
            if _is_truncation_aware_repair(prompt):
                return _make_payload(result_text=_SHORT_VALID_RESULT)
            # Wrong repair prompt picked → still truncated. Makes the
            # test fail if the routing heuristic regresses.
            return _make_payload(
                result_text=_TRUNCATED_BODY,
                stop_reason="end_turn",
                output_tokens=900,
            )
        return _make_payload(
            result_text=_TRUNCATED_BODY,
            stop_reason="end_turn",
            output_tokens=900,
        )

    if scenario == "fence_wrapped":
        return _make_payload(result_text=_FENCE_WRAPPED)

    if scenario == "stray_prose":
        return _make_payload(result_text=_STRAY_PROSE)

    if scenario == "raw_newline":
        if repair:
            return _make_payload(result_text=_VALID_JSON_RESULT)
        return _make_payload(result_text=_RAW_NEWLINE_IN_STRING)

    if scenario == "trailing_comma":
        if repair:
            return _make_payload(result_text=_VALID_JSON_RESULT)
        return _make_payload(result_text=_TRAILING_COMMA)

    if scenario == "refusal":
        # Repair prompt can't rescue a refusal — the model still won't
        # emit a synthesized note.
        return _make_payload(result_text=_REFUSAL)

    if scenario == "missing_field":
        # Schema validation happens AFTER JSON parse, inside synthesizer.py.
        # The parse succeeds; synthesizer raises SchemaValidationError on
        # missing body_md / topic. Repair wouldn't help unless we added a
        # schema-aware repair path.
        return _make_payload(result_text=_MISSING_FIELD)

    if scenario == "empty_result":
        return _make_payload(result_text="")

    if scenario == "is_error_transient":
        return _make_payload(
            result_text="",
            is_error=True,
            subtype="error_during_execution",
            api_error_status=500,
        )

    if scenario == "is_error_max_turns":
        return _make_payload(
            result_text="",
            is_error=True,
            subtype="error_max_turns",
        )

    if scenario == "rate_limited":
        # Signal by returning None — caller exits non-zero with 429 stderr.
        return None

    raise SystemExit(f"fake_claude: unknown scenario {scenario!r}")


def main(argv: list[str]) -> int:
    scenario = os.environ.get("FAKE_CLAUDE_SCENARIO", "valid")

    # Argument parser mirrors the real claude -p flags we actually pass.
    p = argparse.ArgumentParser(prog="fake-claude", add_help=False)
    p.add_argument("-p", action="store_true")
    p.add_argument("--model", default="")
    p.add_argument("--system-prompt", default="")
    p.add_argument("--tools", default="")
    p.add_argument("--output-format", default="json")
    p.add_argument("--dangerously-skip-permissions", action="store_true")
    p.add_argument("--setting-sources", default="")
    p.add_argument("--no-session-persistence", action="store_true")
    p.add_argument("--effort", default=None)
    p.add_argument("--version", action="store_true")
    args, _unknown = p.parse_known_args(argv[1:])

    if args.version:
        # Preflight calls claude --version.
        sys.stdout.write("fake-claude 0.1.0 (simulator)\n")
        return 0

    prompt = sys.stdin.read()

    payload = _scenario_output(scenario, system_prompt=args.system_prompt, prompt=prompt)
    if payload is None:
        # rate_limited: simulate non-zero exit with 429 in stderr.
        sys.stderr.write("Error: HTTP 429 Rate limit exceeded\n")
        return 1

    sys.stdout.write(json.dumps(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
