"""Render + write source notes and atomic notes to the vault.

The synthesizer emits structured :class:`SynthesizedNote` objects; this module
translates them to the exact on-disk format used by the ``create-note`` skill:

* YAML frontmatter (``up``, ``collection``, ``related``, ``created``, ``rank``)
* Body starts with ``## Section`` — **never** ``# H1`` (Obsidian would double-print)
* Side Projects is hard-forbidden as a collection (Python-side guardrail)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .config import ACTIVE_COLLECTIONS, EXCLUDED_COLLECTIONS
from .errors import SideProjectsLeak
from .vault import (
    atomic_note_path,
    atomic_write_text,
    sha256_text,
    slugify,
    source_note_path,
)


@dataclass
class AtomicNote:
    """A small satellite note surfaced by synthesis.

    ``kind`` ∈ {'thing', 'statement', 'question', 'quote', 'person'}.
    """

    kind: str
    title: str
    body_md: str
    collection: str
    related: list[str] = field(default_factory=list)
    rank: int = 3
    garden_tag: str = "garden/plant"


@dataclass
class SynthesizedNote:
    """Output of the synthesizer, pre-write."""

    topic: str
    collection: str
    body_md: str
    related: list[str] = field(default_factory=list)
    up: list[str] = field(default_factory=list)
    rank: int = 3
    garden_tag: str = "garden/plant"
    atomic_notes: list[AtomicNote] = field(default_factory=list)


def _ensure_collection_ok(collection: str) -> None:
    if collection in EXCLUDED_COLLECTIONS:
        raise SideProjectsLeak(
            f"Collection {collection!r} is excluded from nightshift research."
        )
    if collection not in ACTIVE_COLLECTIONS:
        raise SideProjectsLeak(
            f"Collection {collection!r} is not one of the active collections: "
            f"{ACTIVE_COLLECTIONS}"
        )


def _fmt_wikilink_block(key: str, items: list[str]) -> str:
    """Render a block-style wikilink list, or empty string if list empty.

    Obsidian Properties breaks on inline empty arrays (``related:[]``) — the
    property is treated as malformed. Omit the key entirely when empty.
    """
    if not items:
        return ""
    lines = [f"{key}:"]
    for it in items:
        if it.startswith("[[") and it.endswith("]]"):
            value = it
        else:
            value = f'"[[{it}]]"'
        lines.append(f"  - {value}")
    lines.append("")
    return "\n".join(lines)


def render_frontmatter(
    *,
    up: list[str],
    collection: str,
    related: list[str],
    created: date,
    rank: int,
) -> str:
    _ensure_collection_ok(collection)
    rank = max(1, min(6, int(rank)))
    parts = ["---\n"]
    parts.append(_fmt_wikilink_block("up", up))
    parts.append(f'collection:\n  - "[[{collection}]]"\n')
    parts.append(_fmt_wikilink_block("related", related))
    parts.append(f'created: "{created.isoformat()}"\n')
    parts.append(f"rank: {rank}\n")
    parts.append("---\n")
    return "".join(parts)


def render_source_note(note: SynthesizedNote, *, created: date) -> str:
    _ensure_collection_ok(note.collection)
    body = note.body_md.lstrip()
    if body.startswith("# "):
        raise ValueError("Body must not start with an H1 — the filename is the title.")
    fm = render_frontmatter(
        up=note.up,
        collection=note.collection,
        related=note.related,
        created=created,
        rank=note.rank,
    )
    # Trailing garden tag on its own line, per vault convention.
    trailing = f"\n\n#{note.garden_tag}\n" if note.garden_tag else "\n"
    return fm + "\n" + body.rstrip() + trailing


def render_atomic_note(note: AtomicNote, *, created: date) -> str:
    _ensure_collection_ok(note.collection)
    body = note.body_md.lstrip()
    if body.startswith("# "):
        raise ValueError("Body must not start with an H1 — the filename is the title.")
    fm = render_frontmatter(
        up=[],
        collection=note.collection,
        related=note.related,
        created=created,
        rank=note.rank,
    )
    trailing = f"\n\n#{note.garden_tag}\n" if note.garden_tag else "\n"
    return fm + "\n" + body.rstrip() + trailing


# --- I/O --------------------------------------------------------------------


@dataclass
class WrittenFiles:
    source: Path
    atomics: list[Path] = field(default_factory=list)
    skipped_existing: list[Path] = field(default_factory=list)


def write_note(
    vault: Path,
    note: SynthesizedNote,
    *,
    created: date,
    destination_override: Path | None = None,
    is_followup: bool = False,
) -> WrittenFiles:
    """Write the source note + its atomic notes. Idempotent on identical content.

    ``is_followup=True`` writes to a ``... — Followup <date>.md`` filename
    instead of the default ``... — Research <date>.md``.
    """
    _ensure_collection_ok(note.collection)

    source_content = render_source_note(note, created=created)
    source_path = destination_override or source_note_path(
        vault,
        note.collection,
        note.topic,
        created,
        kind="Followup" if is_followup else "Research",
    )
    out = WrittenFiles(source=source_path)

    if source_path.exists() and sha256_text(source_path.read_text(encoding="utf-8")) == sha256_text(source_content):
        out.skipped_existing.append(source_path)
    else:
        atomic_write_text(source_path, source_content)

    for atomic in note.atomic_notes:
        a_path = atomic_note_path(vault, atomic.kind, atomic.title)
        a_content = render_atomic_note(atomic, created=created)
        if a_path.exists():
            # Don't clobber — the vault tends to accumulate richer atomic notes
            # over time. Leave the existing file alone.
            out.skipped_existing.append(a_path)
            continue
        atomic_write_text(a_path, a_content)
        out.atomics.append(a_path)

    return out


def slug_for_source_note(topic: str, created: date, *, kind: str = "Research") -> str:
    """Helper for digest rendering — returns the note-link stem.

    ``kind`` is ``"Research"`` or ``"Followup"``; matches :func:`source_note_path`.
    """
    return f"{slugify(topic)} — {kind} {created.isoformat()}"
