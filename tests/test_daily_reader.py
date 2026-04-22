"""Golden tests for the daily-note parser."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from mindgarden_nightshift.daily_reader import (
    CARRYABLE_SECTIONS,
    EXCLUDED_SECTIONS,
    RESEARCH_QUEUE_SECTION,
    candidates_from,
    detect_followups,
    parse_daily_note,
)


def _note(synthetic_vault: Path, iso: str) -> Path:
    return synthetic_vault / "Calendar" / "Days" / "2026" / f"{iso}.md"


def test_parses_expected_sections(synthetic_vault: Path) -> None:
    parsed = parse_daily_note(_note(synthetic_vault, "2026-04-17"))
    assert parsed.date == date(2026, 4, 17)
    for name in CARRYABLE_SECTIONS:
        assert name in parsed.sections, f"missing section {name}"
    assert "Compost" in EXCLUDED_SECTIONS
    assert "Side Projects" in EXCLUDED_SECTIONS


def test_top_priority_has_known_items(synthetic_vault: Path) -> None:
    parsed = parse_daily_note(_note(synthetic_vault, "2026-04-17"))
    top = parsed.sections["Top Priority"]
    titles = [b.title for b in top.bullets if b.indent == ""]
    assert any("Widget Alpha v2 release" in t for t in titles)
    assert any("Deploy Beta service" in t for t in titles)
    assert any("OCR doc fix" in t for t in titles)


def test_candidates_come_only_from_research_queue(synthetic_vault: Path) -> None:
    parsed = parse_daily_note(_note(synthetic_vault, "2026-04-17"))
    items = candidates_from(parsed)
    assert items, "fixture must have at least one Research Queue item"
    assert all(it.source_section == "Research Queue" for it in items)
    # Side-hobby (Side Projects) + Top Priority items must not appear.
    assert all("Side-hobby" not in it.title for it in items)
    assert all("Widget Alpha" not in it.title for it in items)


def test_research_queue_fresh_excludes_followup_links(synthetic_vault: Path) -> None:
    """Queue bullets with [[...Research...]] in body are followups, not fresh."""
    parsed = parse_daily_note(_note(synthetic_vault, "2026-04-17"))
    items = candidates_from(parsed)
    # The 'CI Scan Tab ... Research 2026-04-16' bullet is a followup in Queue.
    assert all("CI Scan Tab" not in it.title for it in items)


def test_linked_note_extraction(synthetic_vault: Path) -> None:
    """A fresh Queue bullet that points at an existing non-Research note keeps linked_note."""
    parsed = parse_daily_note(_note(synthetic_vault, "2026-04-17"))
    items = candidates_from(parsed)
    hit = next((i for i in items if "Self-Healing CI Pipeline" in i.title), None)
    assert hit is not None
    assert hit.linked_note is not None
    assert "Self-Healing CI Pipeline" in hit.linked_note


def test_normalized_hash_is_source_date_independent(synthetic_vault: Path) -> None:
    """Same bullet title in different daily notes must yield the same normalized_hash."""
    items_a = {i.title: i for i in candidates_from(parse_daily_note(_note(synthetic_vault, "2026-04-17")))}
    items_b = {i.title: i for i in candidates_from(parse_daily_note(_note(synthetic_vault, "2026-04-16")))}
    shared_titles = set(items_a) & set(items_b)
    assert shared_titles, "fixtures must share at least one Research Queue bullet"
    for t in shared_titles:
        a, b = items_a[t], items_b[t]
        assert a.normalized_hash == b.normalized_hash
        assert a.hash != b.hash


def test_sub_bullets_preserved_in_excerpt(synthetic_vault: Path) -> None:
    parsed = parse_daily_note(_note(synthetic_vault, "2026-04-17"))
    top = parsed.sections["Top Priority"]
    deploy = next((b for b in top.bullets if "Deploy Beta service" in b.title), None)
    assert deploy is not None
    md = deploy.as_markdown()
    assert "static-site-generator-foo" in md
    assert "Calendar reminder" in md


def test_compost_section_excluded(synthetic_vault: Path) -> None:
    parsed = parse_daily_note(_note(synthetic_vault, "2026-04-17"))
    # Composted link must not leak into research_queue or research_digest.
    for b in parsed.research_queue + parsed.research_digest:
        assert "Dead Old Research" not in b.body
    # Section itself is seeded (for debugging) but has no bullets.
    compost_section = parsed.sections.get("Compost")
    if compost_section is not None:
        assert compost_section.bullets == []


def test_research_queue_parsed(synthetic_vault: Path) -> None:
    parsed = parse_daily_note(_note(synthetic_vault, "2026-04-17"))
    titles = [b.title for b in parsed.research_queue]
    assert "Self-Healing CI Pipeline" in titles
    assert "Tool Foo auto-prefix hook" in titles
    assert RESEARCH_QUEUE_SECTION == "Research Queue"


def test_research_digest_parsed(synthetic_vault: Path) -> None:
    parsed = parse_daily_note(_note(synthetic_vault, "2026-04-17"))
    # Digest block has the CI Scan Tab bullet with sub-bullets.
    assert len(parsed.research_digest) >= 1
    bullet = parsed.research_digest[0]
    assert "CI Scan Tab" in bullet.body
    # Raw lines include the sub-bullets the user added.
    joined = "\n".join(bullet.raw_lines)
    assert "My take" in joined or "incremental" in joined


def test_detect_followups_finds_digest_bullet(synthetic_vault: Path) -> None:
    parsed = parse_daily_note(_note(synthetic_vault, "2026-04-17"))
    followups = detect_followups(parsed)
    assert len(followups) == 1, "should dedup the Queue + Digest copies to one"
    f = followups[0]
    assert "CI Scan Tab for linter SARIF" in f.parent_link
    # Queue scanned first → Queue wins on dedup.
    assert f.source_section == "Research Queue"
    assert f.user_deltas, "must capture user sub-bullets as deltas"


def test_detect_followups_dormant_parent_has_no_children(synthetic_vault: Path) -> None:
    """A Queue/Digest parent with a Research link but zero children is dormant."""
    parsed = parse_daily_note(_note(synthetic_vault, "2026-04-15"))
    assert detect_followups(parsed) == []
