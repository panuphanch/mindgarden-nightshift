"""Sonnet extraction pass — daily notes → structured research items.

Fresh items come from ``## Research Queue`` (opt-in mining only).
Followup items (continuation of prior research with user deltas) bypass the
LLM entirely — they are constructed directly from :class:`FollowupBullet`
records and the prior source note on disk.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .budget import BudgetTracker
from .config import ACTIVE_COLLECTIONS
from .daily_reader import FollowupBullet, ParsedDaily, RawDailyItem, candidates_from
from .errors import SchemaValidationError
from .sdk import run_structured
from .vault import find_source_note, item_hash, normalized_item_hash

SYSTEM_PROMPT_TEMPLATE = """You are a research-scout agent for an Obsidian/Mindgarden vault.

You will receive a list of open TODOs extracted verbatim from a ``## Research Queue``
section in the user's last few daily notes. Every candidate is already opt-in —
the user put it there to request overnight research. Your job: enrich each with
structure and pick a human-friendly topic label for grouping.

STRICT RULES:
1. Only use collections from this exact list: __COLLECTIONS__.
2. Output a JSON array. No prose, no markdown fences. Exactly one array.
3. Preserve the source_date and source_section fields exactly as given.
4. Include every candidate in the output unless it is obviously empty/malformed.

Each output object must have these fields:
- kind: one of "question" | "todo-research" | "unresolved-thread"
- title: short, <= 80 chars, descriptive
- topic: 2-4 words, Title Case, a stable grouping label (e.g. "CI & Pipelines",
  "Agent Skills", "Terminal Tooling"). Items that share a theme should share a
  topic — keep labels short and reusable rather than per-item unique phrases.
- research_query: a crisp one-sentence research brief
- suggested_collection: one of the allowed collections (never Side Projects)
- source_date: YYYY-MM-DD
- source_section: "Research Queue"
- priority: 1 (highest) .. 6
- hash: copy through from input

JSON ESCAPING: every inner double quote inside any string value MUST be
escaped as \\". Unescaped inner quotes break the parser and the whole
run is wasted. Prefer typographic quotes (“ ”) when quoting
phrases, and never include raw newlines in string values.
"""


@dataclass
class ExtractedItem:
    kind: str  # 'question' | 'todo-research' | 'unresolved-thread' | 'followup'
    title: str
    research_query: str
    suggested_collection: str
    source_date: str
    source_section: str
    priority: int
    hash: str
    original_excerpt: str
    topic: str = ""
    normalized_hash: str = ""
    # Followup-only fields (empty/None for fresh items):
    parent_source_note: str | None = None
    prior_excerpt: str | None = None
    user_deltas: list[str] = field(default_factory=list)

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
        normalized = nb.get(raw["hash"]) or normalized_item_hash(raw["kind"], raw["title"])
        topic = str(raw.get("topic", "")).strip() or raw["title"]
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
            topic=topic,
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
    """Call Sonnet to filter + enrich fresh research candidates.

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


# --- Followup construction (no LLM) ----------------------------------------


_FRONTMATTER_RE = re.compile(r"^---\n(?P<yaml>.*?)\n---\n", re.DOTALL)
_COLLECTION_LINE_RE = re.compile(r'^\s*-\s+"?\[\[(?P<name>[^\]]+)\]\]"?\s*$', re.MULTILINE)


def _parse_collection_from_frontmatter(text: str) -> str | None:
    """Best-effort pull of ``collection:`` from a source-note YAML frontmatter."""
    m = _FRONTMATTER_RE.match(text)
    if m is None:
        return None
    fm = m.group("yaml")
    # Find a `collection:` block and take the first wikilink under it.
    lines = fm.splitlines()
    in_block = False
    for ln in lines:
        if ln.rstrip().endswith("collection:") and ln.lstrip().startswith("collection"):
            in_block = True
            continue
        if in_block:
            if not ln.startswith(" ") and not ln.startswith("\t"):
                break
            lm = _COLLECTION_LINE_RE.match(ln)
            if lm:
                name = lm.group("name").strip()
                if name in ACTIVE_COLLECTIONS:
                    return name
    return None


def _body_excerpt(text: str, *, limit: int = 1200) -> str:
    """Strip frontmatter + trailing garden tag; return leading body snippet."""
    body = _FRONTMATTER_RE.sub("", text, count=1)
    body = re.sub(r"\n#garden/\w+\s*$", "", body.rstrip()) + "\n"
    return body.strip()[:limit]


def _deltas_fingerprint(deltas: list[str]) -> str:
    joined = "\n".join(ln.strip() for ln in deltas).strip()
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def items_from_followups(
    followups: list[FollowupBullet],
    *,
    vault: Path,
) -> list[ExtractedItem]:
    """Build :class:`ExtractedItem` records for followup research, no LLM call.

    Resolves the prior source note from its wikilink target, reads the
    collection from frontmatter, and snippets the body as ``prior_excerpt``.
    Missing notes / unresolvable collections fall back to the first active
    collection so the pipeline never hard-fails on a stale link.
    """
    out: list[ExtractedItem] = []
    fallback_collection = ACTIVE_COLLECTIONS[0]
    for f in followups:
        prior_path = find_source_note(vault, f.parent_link)
        collection = fallback_collection
        prior_excerpt: str | None = None
        if prior_path is not None:
            try:
                text = prior_path.read_text(encoding="utf-8")
            except OSError:
                text = ""
            parsed_collection = _parse_collection_from_frontmatter(text)
            if parsed_collection is not None:
                collection = parsed_collection
            prior_excerpt = _body_excerpt(text) if text else None

        delta_fp = _deltas_fingerprint(f.user_deltas)
        title = f.parent_title or f.parent_link
        key = f"followup:{f.parent_link}:{delta_fp}"
        hash_ = item_hash("followup", key, f.source_date)
        norm = normalized_item_hash("followup", key)
        deltas_block = "\n".join(f.user_deltas).strip()
        excerpt = (
            f"PARENT: {f.parent_body}\n\nUSER DELTAS:\n{deltas_block}"
            if deltas_block
            else f.parent_body
        )
        research_query = (
            f"Continue research on “{title}” using the user's new notes: "
            f"{deltas_block[:400] or '(no deltas)'}"
        )
        out.append(
            ExtractedItem(
                kind="followup",
                title=title,
                research_query=research_query,
                suggested_collection=collection,
                source_date=f.source_date,
                source_section=f.source_section,
                priority=3,
                hash=hash_,
                original_excerpt=excerpt,
                topic=title,  # inherit title as topic; synthesizer can refine
                normalized_hash=norm,
                parent_source_note=f.parent_link,
                prior_excerpt=prior_excerpt,
                user_deltas=list(f.user_deltas),
            )
        )
    return out
