"""Parse daily notes into structured items for extraction + carry-over.

The vault's daily notes use a consistent section skeleton:

    ## Today
    ### Top Priority
    ### Other Tasks
    ### Low Priority
    ---
    ## Research Queue   ← fresh research topics mined here (opt-in)
    ## Research Digest  ← written by nightshift; followups detected here
    ## Compost          ← excluded from mining
    ## Side Projects    ← excluded from mining

Research mining is opt-in: only bullets under ``## Research Queue`` and
followup bullets (parent line with ``[[...Research...]]`` link + child
sub-bullets) under ``## Research Digest`` are eligible. Top Priority /
Other Tasks / Low Priority still carry over but no longer feed research.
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
"""H3 sections whose open items carry forward (no longer mined for research)."""

EXCLUDED_SECTIONS = ("Side Projects", "Compost")
"""H2 sections that must NEVER feed research."""

RESEARCH_QUEUE_SECTION = "Research Queue"
"""H2 section — the opt-in inbox for fresh research topics."""

RESEARCH_DIGEST_PREFIX = "Research Digest"
"""H2 prefix — nightshift-generated digest block (may have ' — YYYY-MM-DD' suffix)."""

# --- Regexes ----------------------------------------------------------------

H2_RE = re.compile(r"^##\s+(?P<title>.+?)\s*$")
H3_RE = re.compile(r"^###\s+(?P<title>.+?)\s*$")
CARRIED_FROM_RE = re.compile(r"^>\s*Carried over from\s+\[\[(?P<date>\d{4}-\d{2}-\d{2})\]\]")
TODO_RE = re.compile(r"^(?P<indent>[ \t]*)-\s+\[(?P<mark>[ xX])\]\s+(?P<body>.*)$")
LINK_RE = re.compile(r"\[\[(?P<target>[^\]]+)\]\]")
TAG_RE = re.compile(r"(?:^|\s)#(?P<tag>[A-Za-z][\w-]*)")
RESEARCH_LINK_RE = re.compile(r"\[\[(?P<target>[^\]]*Research[^\]]*)\]\]")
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

    @property
    def tags(self) -> list[str]:
        """Inline #hashtags in the bullet body, de-duplicated, order-preserving.

        A tag is a ``#`` at the start of the body or preceded by whitespace,
        followed by a letter and then word-chars or hyphens; the leading ``#`` is
        stripped. A ``#`` in mid-token (e.g. ``C#``) or one followed by a digit
        (e.g. ``#123``) is NOT a tag.
        """
        seen: set[str] = set()
        out: list[str] = []
        for m in TAG_RE.finditer(self.body):
            t = m.group("tag")
            if t not in seen:
                seen.add(t)
                out.append(t)
        return out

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
    research_queue: list[TodoBullet] = field(default_factory=list)
    research_digest: list[TodoBullet] = field(default_factory=list)
    raw_text: str = ""

    def open_bullets_for_research_queue(self) -> list[TodoBullet]:
        """Fresh research items: open top-level Queue bullets WITHOUT a research link.

        A Queue bullet whose body already contains ``[[...Research...]]`` is a
        followup candidate, not a fresh item — it goes through
        :func:`detect_followups` instead.
        """
        return [
            b
            for b in self.research_queue
            if b.indent == "" and not b.checked and not RESEARCH_LINK_RE.search(b.body)
        ]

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


@dataclass
class FollowupBullet:
    """A prior-digest bullet that has gained user sub-bullets → continue research."""

    parent_link: str  # target inside the [[...Research...]] wikilink
    parent_title: str  # best-effort short title from parent line
    parent_body: str  # the raw body text after the checkbox
    user_deltas: list[str]  # open child sub-bullet lines (verbatim, no stripping)
    source_date: str  # ISO date of the daily note this bullet was found in
    source_section: str  # 'Research Queue' | 'Research Digest'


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

        # Decide which bullet bucket this line belongs to.
        bullet_bucket: list[TodoBullet] | None = None
        active_section: Section | None = None
        # Queue + Digest bullets are scanned regardless of any H3 subsections
        # (digest uses ### topic headers internally, and queue may grow them).
        in_research_queue = current_h2 == RESEARCH_QUEUE_SECTION
        in_research_digest = (
            current_h2 is not None
            and current_h2.startswith(RESEARCH_DIGEST_PREFIX)
        )
        if in_research_queue:
            bullet_bucket = parsed.research_queue
        elif in_research_digest:
            bullet_bucket = parsed.research_digest
        elif current_h3 in CARRYABLE_SECTIONS:
            active_section = parsed.sections.get(current_h3)

        if active_section is None and bullet_bucket is None:
            i += 1
            continue

        if active_section is not None and (m := CARRIED_FROM_RE.match(line)):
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
                if active_section is not None:
                    active_section.bullets.append(bullet)
                elif bullet_bucket is not None:
                    bullet_bucket.append(bullet)
                i = j
                continue

        i += 1

    return parsed


def _open_child_lines(bullet: TodoBullet) -> list[str]:
    """Return open child sub-bullet lines (parent excluded)."""
    out: list[str] = []
    for ln in bullet.raw_lines[1:]:
        m = TODO_RE.match(ln)
        if m and m.group("indent") != "" and m.group("mark").lower() != "x":
            out.append(ln)
            continue
        # Keep context lines too (indented non-TODO like "- some note" or prose).
        if ln.strip() and ln.startswith((" ", "\t")):
            out.append(ln)
    return out


def detect_followups(parsed: ParsedDaily) -> list[FollowupBullet]:
    """Scan Research Queue + Research Digest for bullets that should continue research.

    A followup is a parent bullet whose body contains a ``[[...Research...]]``
    wikilink AND has at least one open child sub-bullet (or indented context
    line). Dormant bullets (link but no children) are silently skipped — no
    token cost.
    """
    seen_links: set[str] = set()
    out: list[FollowupBullet] = []

    def _scan(bullets: list[TodoBullet], section: str) -> None:
        for b in bullets:
            if b.indent != "" or b.checked:
                continue
            m = RESEARCH_LINK_RE.search(b.body)
            if m is None:
                continue
            children = _open_child_lines(b)
            if not children:
                continue  # dormant
            link_target = m.group("target").strip()
            if link_target in seen_links:
                continue
            seen_links.add(link_target)
            out.append(
                FollowupBullet(
                    parent_link=link_target,
                    parent_title=b.title,
                    parent_body=b.body,
                    user_deltas=children,
                    source_date=parsed.date.isoformat(),
                    source_section=section,
                )
            )

    # Queue first, then Digest — queue-placed followups win on dedup (explicit intent).
    _scan(parsed.research_queue, "Research Queue")
    _scan(parsed.research_digest, "Research Digest")
    return out


# --- Extraction candidate type ---------------------------------------------


@dataclass
class RawDailyItem:
    """A research candidate surfaced from a daily note (pre-extractor)."""

    kind: str  # 'todo-research' | 'question' | 'unresolved-thread' (extractor refines)
    title: str
    excerpt: str  # parent bullet body plus sub-bullets (markdown)
    source_date: str  # ISO
    source_section: str  # 'Research Queue' for fresh items
    linked_note: str | None
    hash: str
    normalized_hash: str
    tags: list[str] = field(default_factory=list)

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
            tags=bullet.tags,
        )


def candidates_from(parsed: ParsedDaily) -> list[RawDailyItem]:
    """Fresh research candidates from ``## Research Queue`` only."""
    items: list[RawDailyItem] = []
    for bullet in parsed.open_bullets_for_research_queue():
        items.append(RawDailyItem.from_bullet(parsed, "Research Queue", bullet))
    return items
