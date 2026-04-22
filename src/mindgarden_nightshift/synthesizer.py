"""Synthesizer — turn retrieved evidence into a vault-ready note.

Output schema is tightly constrained so ``note_writer`` can trust it.
Sonnet by default; falls back to Haiku when budget is downgraded.
"""

from __future__ import annotations

from typing import Any

from .budget import BudgetTracker
from .config import ACTIVE_COLLECTIONS
from .errors import SchemaValidationError
from .extractor import ExtractedItem
from .note_writer import AtomicNote, SynthesizedNote
from .retriever import RetrievalOutput
from .sdk import run_structured

_ALLOWED_KINDS = {"thing", "statement", "question", "quote", "person"}
_ALLOWED_GARDEN = {
    "garden/plant",
    "garden/cultivate",
    "garden/question",
    "garden/repot",
    "garden/revitalize",
    "garden/revisit",
}

SYSTEM_PROMPT_TEMPLATE = """You are a PKM writer producing a single research note for an Obsidian vault.

OUTPUT STRICT JSON with this schema (no prose, no code fences):
{
  "topic": "<= 80 char note title",
  "collection": "<one of: __COLLECTIONS__>",
  "up": ["Parent Note Name", "..."],
  "related": ["Existing Vault Note", "..."],
  "rank": 1,
  "garden_tag": "garden/plant|cultivate|question|repot|revitalize|revisit",
  "body_md": "## What It Is\\n... (see body template below)",
  "atomic_notes": [
    {
      "kind": "thing|statement|question|quote|person",
      "title": "short descriptive title",
      "collection": "<same allowed list>",
      "related": ["..."],
      "rank": 3,
      "garden_tag": "garden/...",
      "body_md": "## Section\\n..."
    }
  ]
}

BODY TEMPLATE (use these H2 sections, in order, skip any with no content):
## What It Is
## Why It Matters
## Key Findings
## How It Works
## Landscape & Alternatives
## Connected Notes
## Sources

HARD RULES:
- NEVER start body_md with "# " (H1). Obsidian renders the filename as the title.
- Collection MUST be one of __COLLECTIONS__. Never "Side Projects".
- Citations in ## Sources must come from the provided evidence.citations only.
- atomic_notes: zero to three items, only when the evidence contains a distinct
  concept/statement/question/quote/person worth its own file. Omit if weak.
- ## Connected Notes: list the provided vault_related as [[wikilinks]].
- Keep body_md between 400 and 700 words. Do NOT exceed 700 words — longer
  output has been observed to truncate mid-string and the entire note is
  then discarded. Quality over length; prefer crisp over exhaustive.

JSON ESCAPING (critical — previous runs have failed here):
- Every inner double quote inside any JSON string value MUST be escaped as \\".
  Unescaped inner quotes break the parser and the whole note is discarded.
- Prefer typographic quotes (\u201c \u201d) when quoting phrases inside body_md
  prose — they don't need escaping and read better in Obsidian.
- Use backticks for inline code, identifiers, and filenames inside body_md,
  never straight double quotes.
- Newlines inside string values must be \\n, not raw line breaks.
"""


def _allowed_collections_str() -> str:
    return ", ".join(repr(c) for c in ACTIVE_COLLECTIONS)


def _ensure_collection(value: Any) -> str:
    if not isinstance(value, str) or value not in ACTIVE_COLLECTIONS:
        raise SchemaValidationError(
            f"Synthesizer returned disallowed collection {value!r}; must be one of {ACTIVE_COLLECTIONS}"
        )
    return value


def _coerce_int(value: Any, *, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _coerce_str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(x).strip() for x in value if isinstance(x, (str, int, float)) and str(x).strip()]


def _coerce_garden(tag: Any) -> str:
    if isinstance(tag, str) and tag in _ALLOWED_GARDEN:
        return tag
    return "garden/plant"


def _parse_atomic(raw: Any) -> AtomicNote | None:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind", "")).lower().strip()
    if kind not in _ALLOWED_KINDS:
        return None
    title = str(raw.get("title", "")).strip()
    body = str(raw.get("body_md", "")).strip()
    if not title or not body:
        return None
    if body.startswith("# "):
        body = body.lstrip("# ").strip()
    try:
        collection = _ensure_collection(raw.get("collection"))
    except SchemaValidationError:
        return None
    return AtomicNote(
        kind=kind,
        title=title,
        body_md=body,
        collection=collection,
        related=_coerce_str_list(raw.get("related")),
        rank=_coerce_int(raw.get("rank"), default=3, lo=1, hi=6),
        garden_tag=_coerce_garden(raw.get("garden_tag")),
    )


_FOLLOWUP_SUFFIX = """

FOLLOWUP MODE (item.kind == "followup"):
- A prior research note on this topic already exists. Do NOT restate it from
  scratch — write a continuation that builds on the user's new notes ("user
  deltas") while citing fresh evidence.
- You MUST include the prior note as an up: entry. The prompt will supply the
  exact link target to use — copy it into up verbatim.
- Body should emphasize what is NEW or RECONSIDERED since the prior note;
  reference prior findings briefly in ## What It Is, then spend most of the
  body on ## Key Findings / ## Why It Matters for the user's deltas.
- Keep atomic_notes empty unless a delta surfaces a genuinely new concept.
"""


def _build_prompt(item: ExtractedItem, evidence: RetrievalOutput) -> str:
    lines = [
        f"KIND: {item.kind}",
        f"RESEARCH BRIEF: {item.research_query}",
        f"TITLE HINT: {item.title}",
        f"SUGGESTED COLLECTION: {item.suggested_collection}",
        f"ORIGIN: {item.source_date} / {item.source_section}",
        "",
        f"EVIDENCE SUMMARY:\n{evidence.summary}",
        "",
        "KEY FINDINGS:",
    ]
    lines.extend(f"- {k}" for k in evidence.key_findings)
    lines.append("")
    lines.append("CITATIONS:")
    for c in evidence.citations:
        lines.append(f"- title: {c.get('title','')}\n  url: {c.get('url','')}\n  detail: {c.get('detail','')}")
    lines.append("")
    lines.append("VAULT_RELATED:")
    for v in evidence.vault_related:
        lines.append(f"- {v}")
    lines.append("")
    if item.kind == "followup" and item.parent_source_note:
        lines.append(f"PARENT SOURCE NOTE (MUST include as up): {item.parent_source_note}")
        lines.append("")
        if item.prior_excerpt:
            lines.append("PRIOR NOTE EXCERPT:")
            lines.append(item.prior_excerpt)
            lines.append("")
        if item.user_deltas:
            lines.append("USER DELTAS (new thoughts since last research):")
            lines.extend(item.user_deltas)
            lines.append("")
    lines.append("ORIGINAL DAILY-NOTE EXCERPT:")
    lines.append(item.original_excerpt)
    return "\n".join(lines)


async def synthesize(
    item: ExtractedItem,
    evidence: RetrievalOutput,
    *,
    budget: BudgetTracker,
) -> SynthesizedNote:
    system = SYSTEM_PROMPT_TEMPLATE.replace("__COLLECTIONS__", _allowed_collections_str())
    if item.kind == "followup":
        system = system + _FOLLOWUP_SUFFIX
    parsed, usage = await run_structured(
        prompt=_build_prompt(item, evidence),
        system_prompt=system,
        model=budget.model_for("synthesizer"),
        max_turns=1,
    )
    budget.record_usage(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        turns=max(1, usage.num_turns),
    )
    if not isinstance(parsed, dict):
        raise SchemaValidationError("Synthesizer must return a JSON object.")
    topic = str(parsed.get("topic", item.title)).strip() or item.title
    collection = _ensure_collection(parsed.get("collection", item.suggested_collection))
    body = str(parsed.get("body_md", "")).strip()
    if not body:
        raise SchemaValidationError("Synthesizer returned empty body_md.")
    if body.startswith("# "):
        body = body.lstrip("# ").strip()
    atomics: list[AtomicNote] = []
    for raw in parsed.get("atomic_notes", []) or []:
        a = _parse_atomic(raw)
        if a is not None:
            atomics.append(a)
    up_list = _coerce_str_list(parsed.get("up"))
    # Guarantee the parent note is in `up` for followups, even if the LLM dropped it.
    if item.kind == "followup" and item.parent_source_note:
        if item.parent_source_note not in up_list:
            up_list.insert(0, item.parent_source_note)
    return SynthesizedNote(
        topic=topic,
        collection=collection,
        body_md=body,
        related=_coerce_str_list(parsed.get("related")),
        up=up_list,
        rank=_coerce_int(parsed.get("rank"), default=3, lo=1, hi=6),
        garden_tag=_coerce_garden(parsed.get("garden_tag")),
        atomic_notes=atomics,
    )
