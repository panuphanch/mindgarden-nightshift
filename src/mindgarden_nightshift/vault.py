"""Vault path helpers + atomic file writes.

Mirrors the layout used by the ``daily-note`` and ``create-note`` skills:

* ``Calendar/Days/YYYY/YYYY-MM-DD.md`` — daily notes
* ``Atlas/Sources/Notes/<Map>/<Topic> — Research <date>.md`` — source notes
* ``Atlas/Dots/{Things|Statements|Questions|Quotes|People}/<slug>.md`` — atomic notes
"""

from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

# Characters Obsidian/Windows cannot tolerate in filenames (control chars handled separately).
_ILLEGAL = re.compile(r'[<>:"/\\|?*]')
_CONTROL = re.compile(r"[\x00-\x1f]")
_WHITESPACE = re.compile(r"\s+")


def slugify(title: str, *, max_len: int = 120) -> str:
    """Return a filesystem-safe slug that still reads like the original title.

    Preserves the em-dash (—) which the vault uses heavily in filenames.
    Collapses whitespace, strips illegal filename chars, keeps unicode letters.
    """
    nfc = unicodedata.normalize("NFC", title)
    # Control chars (incl. tabs/newlines) become spaces so word boundaries survive.
    cleaned = _CONTROL.sub(" ", nfc)
    cleaned = _ILLEGAL.sub("", cleaned)
    cleaned = _WHITESPACE.sub(" ", cleaned).strip(" .-")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .-")
    return cleaned or "untitled"


def daily_note_path(
    vault: Path,
    d: date,
    *,
    subdir: str = "Calendar/Days",
    year_subdirs: bool = True,
) -> Path:
    base = vault / Path(subdir)
    if year_subdirs:
        base = base / f"{d.year:04d}"
    return base / f"{d.isoformat()}.md"


def source_note_path(
    vault: Path, collection: str, topic: str, d: date, *, kind: str = "Research"
) -> Path:
    """Path for a source note.

    ``kind`` is ``"Research"`` for fresh items, ``"Followup"`` for continuation
    notes. Affects the filename suffix only; the directory still groups by
    collection.
    """
    filename = f"{slugify(topic)} — {kind} {d.isoformat()}.md"
    return vault / "Atlas" / "Sources" / "Notes" / collection / filename


def find_source_note(vault: Path, link_target: str) -> Path | None:
    """Resolve a ``[[Note Name]]`` wikilink target to a source-note path.

    Searches ``Atlas/Sources/Notes/**/*.md`` for a file whose stem matches the
    link target (case-insensitive). Returns None if not found.
    """
    root = vault / "Atlas" / "Sources" / "Notes"
    if not root.exists():
        return None
    target_norm = link_target.strip().lower()
    for p in root.rglob("*.md"):
        if p.stem.lower() == target_norm:
            return p
    return None


_DOT_DIRS = {
    "thing": "Things",
    "statement": "Statements",
    "question": "Questions",
    "quote": "Quotes",
    "person": "People",
}


def atomic_note_path(vault: Path, kind: str, title: str) -> Path:
    bucket = _DOT_DIRS.get(kind.lower())
    if bucket is None:
        raise ValueError(f"Unknown atomic-note kind: {kind!r}")
    return vault / "Atlas" / "Dots" / bucket / f"{slugify(title)}.md"


def previous_daily_dates(
    vault: Path,
    *,
    reference: date,
    count: int,
    subdir: str = "Calendar/Days",
    year_subdirs: bool = True,
) -> list[date]:
    """Walk back from the day before ``reference`` and return up to ``count`` existing daily notes."""
    out: list[date] = []
    d = reference - timedelta(days=1)
    # Look back at most 30 days to avoid an unbounded search on empty vaults.
    for _ in range(30):
        if len(out) >= count:
            break
        if daily_note_path(vault, d, subdir=subdir, year_subdirs=year_subdirs).exists():
            out.append(d)
        d -= timedelta(days=1)
    return out


def atomic_write_text(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` atomically via tmp + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def item_hash(kind: str, title: str, source_date: str) -> str:
    return hashlib.sha256(
        f"{kind}|{title.strip().lower()}|{source_date}".encode("utf-8")
    ).hexdigest()


def normalized_item_hash(kind: str, title: str) -> str:
    """Date-independent identity for a bullet. Stable across carry-overs so
    ``state.completed_normalized_hashes`` dedupes research work once-forever."""
    return hashlib.sha256(
        f"{kind}|{title.strip().lower()}".encode("utf-8")
    ).hexdigest()


def today_local() -> date:
    return datetime.now().date()
