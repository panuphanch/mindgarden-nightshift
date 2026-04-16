"""Thin async helper around ``claude-agent-sdk.query``.

Every LLM call in the pipeline goes through :func:`run_structured`, which:

* Forces ``allowed_tools=[]`` (no tool loops — we're doing one-shot structured gen)
* Extracts JSON from the model's final text (tolerates ```json fences)
* Returns a ``(parsed_json, usage)`` tuple for budget accounting

Keeping this in one place means adding prompt caching / stream hooks / retries
touches a single surface.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    query,
)

from .errors import SchemaValidationError, llm_retry

_LOG = logging.getLogger("mindgarden_nightshift.sdk")

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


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


@llm_retry
async def run_structured(
    *,
    prompt: str,
    system_prompt: str,
    model: str,
    max_turns: int = 1,
    effort: str | None = None,
) -> tuple[Any, LLMUsage]:
    """One-shot structured LLM call, returning parsed JSON + usage."""
    options = ClaudeAgentOptions(
        model=model,
        system_prompt=system_prompt,
        allowed_tools=[],
        max_turns=max_turns,
        permission_mode="bypassPermissions",
        setting_sources=None,
        effort=effort,  # type: ignore[arg-type]
    )

    collected: list[str] = []
    usage = LLMUsage(input_tokens=0, output_tokens=0, num_turns=0, cost_usd=None, model=model)

    async for msg in query(prompt=prompt, options=options):
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, TextBlock):
                    collected.append(block.text)
        elif isinstance(msg, ResultMessage):
            u = msg.usage or {}
            usage.input_tokens = int(u.get("input_tokens", 0) or 0) + int(
                u.get("cache_read_input_tokens", 0) or 0
            ) + int(u.get("cache_creation_input_tokens", 0) or 0)
            usage.output_tokens = int(u.get("output_tokens", 0) or 0)
            usage.num_turns = int(msg.num_turns or 0)
            usage.cost_usd = msg.total_cost_usd
            if msg.result:
                collected.append(msg.result)

    text = "\n".join(collected).strip()
    if not text:
        raise SchemaValidationError("LLM returned no text output.")
    _LOG.debug("LLM raw output: %s", text[:500])
    parsed = _extract_json(text)
    return parsed, usage
