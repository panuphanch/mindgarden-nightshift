"""Parse daily notes into structured items for extraction + carry-over.

The vault's daily notes use a consistent section skeleton:

    ## Today
    ### Top Priority
    ### Other Tasks
    ### Low Priority
    ---
    ## Side Projects

Each section may open with a ``> Carried over from [[YYYY-MM-DD]]`` blockquote,
followed by TODO bullets at mixed indentation.  Side Projects is **excluded**
from research per project scope.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .vault import item_hash, normalized_item_hash

# --- Section layout ---------------------------------------------------------

CARRYABLE_SECTIONS = (
    "Top Priority",
    "Other Tasks",
    "Low Priority",
)
"""H3 sections whose open items carry forward + are eligible for research."""

EXCLUDED_SECTIONS = ("Side Projects",)
"""H2 sections that must NEVER feed research (user requirement)."""

# --- Regexes ----------------------------------------------------------------

H2_RE = re.compile(r"^##\s+(?P<title>.+?)\s*$")
H3_RE = re.compile(r"^###\s+(?P<title>.+?)\s*$")
CARRIED_FROM_RE = re.compile(r"^>\s*Carried over from\s+\[\[(?P<date>\d{4}-\d{2}-\d{2})\]\]")
TODO_RE = re.compile(r"^(?P<indent>[ \t]*)-\s+\[(?P<mark>[ xX])\]\s+(?P<body>.*)$")
LINK_RE = re.compile(r"\[\[(?P<target>[^\]]+)\]\]")
HR_RE = re.compile(r"^---+\s*$")


@dataclass
class TodoBullet:
    """One TODO with nested sub-bullets, preserving original indentation."""

    indent: str  # literal whitespace prefix (tabs or spaces)
    checked: bool
    body: str  # text after the checkbox, unchanged (may contain [[links]])
    raw_lines: list[str] = field(default_factory=list)  # parent line + all nested lines

    @property
    def title(self) -> str:
        """Best-effort short title: bold phrase if present, else first 80 chars."""
        m = re.match(r"\*\*(?P<t>[^*]+)\*\*", self.body)
        if m:
            return m.group("t").strip()
        return self.body.split(" — ")[0][:80].strip()

    @property
    def linked_note(self) -> str | None:
        """If the TODO body contains `see [[X]]`, return X."""
        m = re.search(r"see\s+\[\[(?P<target>[^\]]+)\]\]", self.body)
        return m.group("target") if m else None

    def as_markdown(self) -> str:
        return "\n".join(self.raw_lines)


@dataclass
class Section:
    level: int  # 2 or 3
    title: str
    carried_from: date | None = None
    bullets: list[TodoBullet] = field(default_factory=list)


@dataclass
class ParsedDaily:
    path: Path
    date: date
    sections: dict[str, Section] = field(default_factory=dict)  # keyed by section title
    raw_text: str = ""

    def open_bullets_for_research(self) -> list[tuple[str, TodoBullet]]:
        """Top-level open bullets from carryable sections only.

        Side Projects and completed items are omitted.  Sub-bullets are kept as
        context on the parent via ``raw_lines`` but not surfaced individually —
        the parent is the unit of research.
        """
        out: list[tuple[str, TodoBullet]] = []
        for sec_name in CARRYABLE_SECTIONS:
            sec = self.sections.get(sec_name)
            if sec is None:
                continue
            for b in sec.bullets:
                if b.indent == "" and not b.checked:
                    out.append((sec_name, b))
        return out

    def open_bullets_for_carryover(self) -> dict[str, list[TodoBullet]]:
        """All open top-level bullets per carryable section (verbatim)."""
        out: dict[str, list[TodoBullet]] = {}
        for sec_name in CARRYABLE_SECTIONS:
            sec = self.sections.get(sec_name)
            if sec is None:
                out[sec_name] = []
                continue
            out[sec_name] = [b for b in sec.bullets if b.indent == "" and not b.checked]
        return out


# --- Parser -----------------------------------------------------------------


def parse_daily_note(path: Path) -> ParsedDaily:
    text = path.read_text(encoding="utf-8")
    d = date.fromisoformat(path.stem)
    parsed = ParsedDaily(path=path, date=d, raw_text=text)

    current_h2: str | None = None
    current_h3: str | None = None
    lines = text.splitlines()
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        if m := H2_RE.match(line):
            current_h2 = m.group("title").strip()
            current_h3 = None
            # Seed section only for carryable/excluded top-levels we care about.
            if current_h2 in EXCLUDED_SECTIONS:
                parsed.sections.setdefault(
                    current_h2, Section(level=2, title=current_h2)
                )
            i += 1
            continue
        if m := H3_RE.match(line):
            current_h3 = m.group("title").strip()
            if current_h3 in CARRYABLE_SECTIONS:
                parsed.sections.setdefault(
                    current_h3, Section(level=3, title=current_h3)
                )
            i += 1
            continue

        # Hard-block anything under an excluded H2.
        if current_h2 in EXCLUDED_SECTIONS:
            i += 1
            continue

        active_section = (
            parsed.sections.get(current_h3) if current_h3 in CARRYABLE_SECTIONS else None
        )
        if active_section is None:
            i += 1
            continue

        if m := CARRIED_FROM_RE.match(line):
            try:
                active_section.carried_from = date.fromisoformat(m.group("date"))
            except ValueError:
                pass
            i += 1
            continue

        if m := TODO_RE.match(line):
            indent = m.group("indent")
            if indent == "":
                # Collect this parent + all following deeper-indented lines.
                raw = [line]
                j = i + 1
                while j < n:
                    nxt = lines[j]
                    if HR_RE.match(nxt) or H2_RE.match(nxt) or H3_RE.match(nxt):
                        break
                    if nxt.strip() == "":
                        # Blank line terminates the bullet group.
                        break
                    sub = TODO_RE.match(nxt)
                    if sub and sub.group("indent") == "":
                        break
                    raw.append(nxt)
                    j += 1
                bullet = TodoBullet(
                    indent=indent,
                    checked=m.group("mark").lower() == "x",
                    body=m.group("body"),
                    raw_lines=raw,
                )
                active_section.bullets.append(bullet)
                i = j
                continue

        i += 1

    return parsed


# --- Extraction candidate type ---------------------------------------------


@dataclass
class RawDailyItem:
    """A research candidate surfaced from a daily note (pre-extractor)."""

    kind: str  # 'todo-research' | 'question' | 'unresolved-thread' (extractor refines)
    title: str
    excerpt: str  # parent bullet body plus sub-bullets (markdown)
    source_date: str  # ISO
    source_section: str  # one of CARRYABLE_SECTIONS
    linked_note: str | None
    hash: str
    normalized_hash: str

    @classmethod
    def from_bullet(cls, parsed: ParsedDaily, section: str, bullet: TodoBullet) -> "RawDailyItem":
        return cls(
            kind="todo-research",
            title=bullet.title,
            excerpt=bullet.as_markdown(),
            source_date=parsed.date.isoformat(),
            source_section=section,
            linked_note=bullet.linked_note,
            hash=item_hash("todo-research", bullet.title, parsed.date.isoformat()),
            normalized_hash=normalized_item_hash("todo-research", bullet.title),
        )


def candidates_from(parsed: ParsedDaily) -> list[RawDailyItem]:
    items: list[RawDailyItem] = []
    for section, bullet in parsed.open_bullets_for_research():
        items.append(RawDailyItem.from_bullet(parsed, section, bullet))
    return items
