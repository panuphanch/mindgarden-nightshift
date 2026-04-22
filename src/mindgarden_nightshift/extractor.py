"""Sonnet extraction pass — daily notes → structured research items."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .budget import BudgetTracker
from .config import ACTIVE_COLLECTIONS
from .daily_reader import ParsedDaily, RawDailyItem, candidates_from
from .errors import SchemaValidationError
from .sdk import run_structured

SYSTEM_PROMPT_TEMPLATE = """You are a research-scout agent for an Obsidian/Mindgarden vault.

You will receive a list of open TODOs and sub-bullets extracted verbatim from the
user's last few daily notes. Your job: choose the items that would genuinely benefit
from overnight web + vault research, and enrich them with structure.

STRICT RULES:
1. Never select items originating from a `## Side Projects` section. They are out of scope.
2. Only use collections from this exact list: __COLLECTIONS__.
3. Output a JSON array. No prose, no markdown fences. Exactly one array.
4. If an item is already a concrete action (e.g. "file a bug", "ping a person"),
   DO NOT select it — research only adds value for questions, comparisons, technology
   investigations, and unresolved threads.
5. Preserve the source_date and source_section fields exactly as given.

Each output object must have these fields:
- kind: one of "question" | "todo-research" | "unresolved-thread"
- title: short, <= 80 chars, descriptive
- research_query: a crisp one-sentence research brief
- suggested_collection: one of the allowed collections (never Side Projects)
- source_date: YYYY-MM-DD
- source_section: one of "Top Priority" | "Other Tasks" | "Low Priority"
- priority: 1 (highest) .. 6
- hash: copy through from input

JSON ESCAPING: every inner double quote inside any string value MUST be
escaped as \\". Unescaped inner quotes break the parser and the whole
run is wasted. Prefer typographic quotes (\u201c \u201d) when quoting
phrases, and never include raw newlines in string values.
"""


@dataclass
class ExtractedItem:
    kind: str
    title: str
    research_query: str
    suggested_collection: str
    source_date: str
    source_section: str
    priority: int
    hash: str
    original_excerpt: str
    normalized_hash: str = ""

    @classmethod
    def from_dict(
        cls,
        raw: dict[str, Any],
        excerpts: dict[str, str],
        norm_by_hash: dict[str, str] | None = None,
    ) -> "ExtractedItem":
        required = (
            "kind",
            "title",
            "research_query",
            "suggested_collection",
            "source_date",
            "source_section",
            "priority",
            "hash",
        )
        missing = [k for k in required if k not in raw]
        if missing:
            raise SchemaValidationError(f"Extractor item missing fields: {missing} in {raw!r}")
        collection = raw["suggested_collection"]
        if collection not in ACTIVE_COLLECTIONS:
            raise SchemaValidationError(
                f"Extractor suggested disallowed collection {collection!r}; must be one of {ACTIVE_COLLECTIONS}"
            )
        nb = norm_by_hash or {}
        # Fallback: if the LLM echoed a hash we don't recognize, derive a
        # normalized hash from (kind, title) directly so idempotency still works.
        from .vault import normalized_item_hash as _nh

        normalized = nb.get(raw["hash"]) or _nh(raw["kind"], raw["title"])
        return cls(
            kind=raw["kind"],
            title=raw["title"],
            research_query=raw["research_query"],
            suggested_collection=collection,
            source_date=raw["source_date"],
            source_section=raw["source_section"],
            priority=int(raw["priority"]),
            hash=raw["hash"],
            original_excerpt=excerpts.get(raw["hash"], ""),
            normalized_hash=normalized,
        )


def _format_candidates(candidates: list[RawDailyItem]) -> str:
    lines = []
    for c in candidates:
        lines.append(
            f"- hash: {c.hash}\n"
            f"  title: {c.title}\n"
            f"  source_date: {c.source_date}\n"
            f"  source_section: {c.source_section}\n"
            f"  linked_note: {c.linked_note or '(none)'}\n"
            f"  excerpt: |\n"
            + "\n".join(f"    {ln}" for ln in c.excerpt.splitlines())
        )
    return "\n".join(lines)


def build_candidate_pool(
    dailies: list[ParsedDaily],
) -> tuple[list[RawDailyItem], dict[str, str], dict[str, str]]:
    """Dedup candidates across multiple days, keeping the earliest source_date.

    Returns ``(items, excerpts_by_hash, norm_by_hash)``.
    """
    seen: dict[str, RawDailyItem] = {}
    # Iterate newest → oldest so we keep the latest excerpt context but also
    # fall back to older occurrences if the newest day dropped the item.
    for parsed in sorted(dailies, key=lambda p: p.date, reverse=True):
        for item in candidates_from(parsed):
            seen.setdefault(item.hash, item)
    # Also dedup by normalized hash so the same bullet carried across days
    # isn't sent to the extractor twice.
    dedup: dict[str, RawDailyItem] = {}
    for item in seen.values():
        dedup.setdefault(item.normalized_hash, item)
    ordered = sorted(
        dedup.values(), key=lambda i: (i.source_section, i.source_date), reverse=False
    )
    excerpts = {i.hash: i.excerpt for i in ordered}
    norm_by_hash = {i.hash: i.normalized_hash for i in ordered}
    return ordered, excerpts, norm_by_hash


async def extract_items(
    dailies: list[ParsedDaily],
    *,
    budget: BudgetTracker,
) -> tuple[list[ExtractedItem], list[RawDailyItem]]:
    """Call Sonnet to filter + enrich research candidates.

    Returns ``(selected, full_candidate_pool)``.
    """
    candidates, excerpts, norm_by_hash = build_candidate_pool(dailies)
    if not candidates:
        return [], []

    system = SYSTEM_PROMPT_TEMPLATE.replace(
        "__COLLECTIONS__", ", ".join(repr(c) for c in ACTIVE_COLLECTIONS)
    )
    user = (
        "Here are the open candidate items from the last few daily notes. "
        "Return a JSON array of the ones worth researching tonight.\n\n"
        + _format_candidates(candidates)
    )

    parsed, usage = await run_structured(
        prompt=user,
        system_prompt=system,
        model=budget.model_for("extractor"),
        max_turns=1,
    )
    budget.record_usage(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        turns=max(1, usage.num_turns),
    )
    if not isinstance(parsed, list):
        raise SchemaValidationError(
            f"Extractor must return a JSON array, got {type(parsed).__name__}"
        )
    out: list[ExtractedItem] = []
    for raw in parsed:
        if not isinstance(raw, dict):
            raise SchemaValidationError(f"Extractor array items must be objects, got {type(raw).__name__}")
        out.append(ExtractedItem.from_dict(raw, excerpts, norm_by_hash))
    return out, candidates
