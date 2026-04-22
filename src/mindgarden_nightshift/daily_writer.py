"""Build tomorrow's daily note: template + carry-over + Research Digest.

Two carry-over modes:

* **minimal** (default, for autonomous runs) — today's note is NEVER mutated.
  Open bullets are copied into tomorrow with a ``> Carried over from [[today]]``
  blockquote, sub-bullets preserved.
* **faithful** — mirrors the ``daily-note`` skill exactly: rewrites today's
  ``- [ ]`` lines to ``- ➡️ ... carried over to [[tomorrow]]`` before copying.

The Research Digest is appended at the end of ``## Today`` (before the
``## Side Projects`` H2 if present), grouped by collection.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from .daily_reader import CARRYABLE_SECTIONS, ParsedDaily, TodoBullet, parse_daily_note
from .vault import atomic_write_text, daily_note_path

CarryoverMode = Literal["minimal", "faithful"]


@dataclass
class DigestEntry:
    """A single research note to list in the Research Digest."""

    title: str
    note_link: str  # the filename stem to appear inside [[...]]
    collection: str
    source_date: str  # YYYY-MM-DD of the daily note it came from
    source_section: str  # 'Research Queue' | 'Research Digest' (followup origin)
    topic: str = ""  # free-form grouping label; falls back to collection if empty
    is_followup: bool = False


@dataclass
class DeferredEntry:
    title: str
    source_date: str


@dataclass
class DigestSummary:
    tokens_used: int
    tokens_budget: int
    turns_used: int
    turns_budget: int
    downgraded: bool
    generated_at: str  # ISO-ish human-readable timestamp


# --- Template ---------------------------------------------------------------

_TEMPLATE = """\
---
created: {year}/{iso}
---

- **First Light**: What is on your mind? What is your focus today?
- **Last Light**: What were wins today? What's on tap for tomorrow?

# Freewrite

## Today

### Top Priority

{top_priority_body}

### Other Tasks

{other_tasks_body}

---

### Low Priority

{low_priority_body}

---
"""


def _render_section_body(bullets: list[TodoBullet], prev_date: date | None) -> str:
    """Build one section's body: optional blockquote + bullet markdown."""
    lines: list[str] = []
    if prev_date is not None and bullets:
        lines.append(f"> Carried over from [[{prev_date.isoformat()}]]")
        lines.append("")
    for b in bullets:
        lines.extend(b.raw_lines)
    return "\n".join(lines).rstrip() + ("\n" if lines else "")


def build_tomorrow_note(
    today: ParsedDaily,
    tomorrow: date,
    *,
    digest: list[DigestEntry],
    deferred: list[DeferredEntry],
    summary: DigestSummary,
) -> str:
    """Render the full markdown for tomorrow's daily note."""
    open_by_section = today.open_bullets_for_carryover()
    carry_date = today.date

    body = _TEMPLATE.format(
        year=tomorrow.year,
        iso=tomorrow.isoformat(),
        top_priority_body=_render_section_body(
            open_by_section.get("Top Priority", []), carry_date
        ).rstrip(),
        other_tasks_body=_render_section_body(
            open_by_section.get("Other Tasks", []), carry_date
        ).rstrip(),
        low_priority_body=_render_section_body(
            open_by_section.get("Low Priority", []), carry_date
        ).rstrip(),
    )

    body = body.rstrip() + "\n\n" + render_research_digest(
        tomorrow=tomorrow,
        digest=digest,
        deferred=deferred,
        summary=summary,
    )
    return body.rstrip() + "\n"


def render_research_digest(
    *,
    tomorrow: date,
    digest: list[DigestEntry],
    deferred: list[DeferredEntry],
    summary: DigestSummary,
) -> str:
    """Stand-alone Research Digest H2 block (used by the main writer + tests)."""
    lines: list[str] = [f"## Research Digest — {tomorrow.isoformat()}", ""]
    lines.append(
        "_Generated overnight by mindgarden-nightshift. "
        f"Budget used: {summary.tokens_used:,} / {summary.tokens_budget:,} tokens, "
        f"{summary.turns_used} / {summary.turns_budget} turns"
        + (" — downgraded to Haiku mid-run._" if summary.downgraded else "._")
    )
    lines.append("")

    if not digest and not deferred:
        lines.append("_No open research items surfaced tonight._")
        lines.append("")
        return "\n".join(lines)

    by_topic: dict[str, list[DigestEntry]] = {}
    for e in digest:
        key = (e.topic or e.collection).strip() or e.collection
        by_topic.setdefault(key, []).append(e)
    for topic in sorted(by_topic):
        lines.append(f"### {topic}")
        for e in by_topic[topic]:
            origin = f'[[{e.source_date}]] "{e.source_section}"'
            label = "Followup" if e.is_followup else "Research"
            suffix = f" — carried from {origin}"
            lines.append(
                f"- [ ] **{label}: {e.title}** — see [[{e.note_link}]]{suffix}"
            )
        lines.append("")

    if deferred:
        lines.append("### Deferred (budget exhausted)")
        for d in deferred:
            lines.append(f"- **{d.title}** — from [[{d.source_date}]], will retry next run")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# --- I/O --------------------------------------------------------------------


def write_tomorrow_note(
    vault: Path,
    today: ParsedDaily,
    tomorrow: date,
    *,
    digest: list[DigestEntry],
    deferred: list[DeferredEntry],
    summary: DigestSummary,
    destination_override: Path | None = None,
    daily_subdir: str = "Calendar/Days",
    daily_year_subdirs: bool = True,
) -> Path:
    """Render + write tomorrow's note atomically. Won't clobber an existing note."""
    content = build_tomorrow_note(
        today=today,
        tomorrow=tomorrow,
        digest=digest,
        deferred=deferred,
        summary=summary,
    )
    dst = destination_override or daily_note_path(
        vault, tomorrow, subdir=daily_subdir, year_subdirs=daily_year_subdirs
    )
    if dst.exists():
        # Never clobber a real day. Append the digest below the existing content.
        existing = dst.read_text(encoding="utf-8")
        if "## Research Digest" in existing:
            # Replace the old digest block in-place.
            head, _, _ = existing.partition("## Research Digest")
            merged = head.rstrip() + "\n\n" + render_research_digest(
                tomorrow=tomorrow,
                digest=digest,
                deferred=deferred,
                summary=summary,
            )
        else:
            merged = existing.rstrip() + "\n\n" + render_research_digest(
                tomorrow=tomorrow,
                digest=digest,
                deferred=deferred,
                summary=summary,
            )
        atomic_write_text(dst, merged.rstrip() + "\n")
    else:
        atomic_write_text(dst, content)
    return dst


def build_tomorrow_from_path(
    today_path: Path,
    *,
    digest: list[DigestEntry],
    deferred: list[DeferredEntry],
    summary: DigestSummary,
    tomorrow: date | None = None,
) -> str:
    """Convenience for tests: parse a file, render tomorrow's note as a string."""
    parsed = parse_daily_note(today_path)
    tomorrow = tomorrow or (parsed.date + timedelta(days=1))
    return build_tomorrow_note(
        today=parsed,
        tomorrow=tomorrow,
        digest=digest,
        deferred=deferred,
        summary=summary,
    )


__all__ = [
    "CARRYABLE_SECTIONS",
    "CarryoverMode",
    "DeferredEntry",
    "DigestEntry",
    "DigestSummary",
    "build_tomorrow_from_path",
    "build_tomorrow_note",
    "render_research_digest",
    "write_tomorrow_note",
]
