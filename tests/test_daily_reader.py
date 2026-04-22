"""Golden tests for the daily-note parser."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from mindgarden_nightshift.daily_reader import (
    CARRYABLE_SECTIONS,
    EXCLUDED_SECTIONS,
    candidates_from,
    parse_daily_note,
)


def test_parses_expected_sections(synthetic_vault: Path) -> None:
    note = synthetic_vault / "Calendar" / "Days" / "2026" / "2026-04-17.md"
    parsed = parse_daily_note(note)
    assert parsed.date == date(2026, 4, 17)
    # Must have discovered the three carryable sections.
    for name in CARRYABLE_SECTIONS:
        assert name in parsed.sections, f"missing section {name}"
    # Must NOT have surfaced any bullets under Side Projects.
    assert all(s not in CARRYABLE_SECTIONS for s in EXCLUDED_SECTIONS)


def test_top_priority_has_known_items(synthetic_vault: Path) -> None:
    note = synthetic_vault / "Calendar" / "Days" / "2026" / "2026-04-17.md"
    parsed = parse_daily_note(note)
    top = parsed.sections["Top Priority"]
    titles = [b.title for b in top.bullets if b.indent == ""]
    assert any("Widget Alpha v2 release" in t for t in titles)
    assert any("Deploy Beta service" in t for t in titles)
    assert any("OCR doc fix" in t for t in titles)


def test_side_projects_excluded_from_candidates(synthetic_vault: Path) -> None:
    note = synthetic_vault / "Calendar" / "Days" / "2026" / "2026-04-17.md"
    parsed = parse_daily_note(note)
    items = candidates_from(parsed)
    # No candidate should originate from Side Projects.
    assert all(it.source_section in CARRYABLE_SECTIONS for it in items)
    # The literal 'Side-hobby' Side Projects bullet must be absent.
    assert all("Side-hobby" not in it.title for it in items)


def test_linked_note_extraction(synthetic_vault: Path) -> None:
    note = synthetic_vault / "Calendar" / "Days" / "2026" / "2026-04-17.md"
    parsed = parse_daily_note(note)
    items = candidates_from(parsed)
    # The 'Self-Healing CI Pipeline' TODO references an existing note.
    hit = next(
        (i for i in items if "Self-Healing CI Pipeline" in i.title),
        None,
    )
    assert hit is not None
    assert hit.linked_note is not None
    assert "Self-Healing CI Pipeline" in hit.linked_note


def test_normalized_hash_is_source_date_independent(synthetic_vault: Path) -> None:
    """Same bullet title in different daily notes must yield the same
    normalized_hash — this is what keeps carry-over from re-researching."""
    note_a = synthetic_vault / "Calendar" / "Days" / "2026" / "2026-04-17.md"
    note_b = synthetic_vault / "Calendar" / "Days" / "2026" / "2026-04-16.md"
    items_a = {i.title: i for i in candidates_from(parse_daily_note(note_a))}
    items_b = {i.title: i for i in candidates_from(parse_daily_note(note_b))}
    shared_titles = set(items_a) & set(items_b)
    assert shared_titles, "fixtures must share at least one carried-over bullet"
    for t in shared_titles:
        a, b = items_a[t], items_b[t]
        assert a.normalized_hash == b.normalized_hash
        assert a.hash != b.hash  # raw hash still date-dependent by design


def test_sub_bullets_preserved_in_excerpt(synthetic_vault: Path) -> None:
    note = synthetic_vault / "Calendar" / "Days" / "2026" / "2026-04-17.md"
    parsed = parse_daily_note(note)
    top = parsed.sections["Top Priority"]
    deploy = next((b for b in top.bullets if "Deploy Beta service" in b.title), None)
    assert deploy is not None
    md = deploy.as_markdown()
    # Sub-bullet content must be carried through.
    assert "static-site-generator-foo" in md
    assert "Calendar reminder" in md
