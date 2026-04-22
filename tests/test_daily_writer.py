"""Tests for tomorrow's daily note + Research Digest rendering."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from mindgarden_nightshift.daily_writer import (
    DeferredEntry,
    DigestEntry,
    DigestSummary,
    build_tomorrow_from_path,
    render_research_digest,
    write_tomorrow_note,
)
from mindgarden_nightshift.daily_reader import parse_daily_note


def _summary(**overrides) -> DigestSummary:
    base = dict(
        tokens_used=412_000,
        tokens_budget=600_000,
        turns_used=24,
        turns_budget=40,
        downgraded=False,
        generated_at="2026-04-18T02:14Z",
    )
    base.update(overrides)
    return DigestSummary(**base)


def test_tomorrow_note_contains_carryover_blockquote(synthetic_vault: Path) -> None:
    today = synthetic_vault / "Calendar" / "Days" / "2026" / "2026-04-17.md"
    md = build_tomorrow_from_path(
        today,
        digest=[],
        deferred=[],
        summary=_summary(),
    )
    # Frontmatter
    assert md.startswith("---\ncreated: 2026/2026-04-18\n---")
    # Section scaffold
    assert "### Top Priority" in md
    assert "### Other Tasks" in md
    assert "### Low Priority" in md
    # Blockquote refers to today
    assert "> Carried over from [[2026-04-17]]" in md
    # A known open TODO from 2026-04-17 appears (sanitized synthetic fixture)
    assert "Widget Alpha v2 release" in md
    # No H1 body header snuck in
    lines = md.splitlines()
    assert not any(line.startswith("# Research") for line in lines)


def test_research_digest_groups_by_collection(synthetic_vault: Path) -> None:
    today = synthetic_vault / "Calendar" / "Days" / "2026" / "2026-04-17.md"
    entries = [
        DigestEntry(
            title="Self-Healing CI",
            note_link="Self-Healing CI — Research 2026-04-18",
            collection="AI Engineer",
            source_date="2026-04-17",
            source_section="Other Tasks",
        ),
        DigestEntry(
            title="Engine Download Bug",
            note_link="IronPdf Java #53 — Research 2026-04-18",
            collection="IronPdf",
            source_date="2026-04-17",
            source_section="Top Priority",
        ),
    ]
    deferred = [DeferredEntry(title="Later Thing", source_date="2026-04-17")]
    md = build_tomorrow_from_path(
        today, digest=entries, deferred=deferred, summary=_summary(downgraded=True)
    )
    assert "## Research Digest — 2026-04-18" in md
    assert "### AI Engineer" in md
    assert "### IronPdf" in md
    assert "downgraded to Haiku" in md
    assert "### Deferred (budget exhausted)" in md
    assert "Later Thing" in md


def test_empty_digest_still_valid(synthetic_vault: Path) -> None:
    today = synthetic_vault / "Calendar" / "Days" / "2026" / "2026-04-17.md"
    md = build_tomorrow_from_path(today, digest=[], deferred=[], summary=_summary())
    assert "_No open research items surfaced tonight._" in md


def test_render_digest_standalone() -> None:
    md = render_research_digest(
        tomorrow=date(2026, 4, 18),
        digest=[
            DigestEntry(
                title="A",
                note_link="A — Research 2026-04-18",
                collection="AI Engineer",
                source_date="2026-04-17",
                source_section="Top Priority",
            ),
        ],
        deferred=[],
        summary=_summary(),
    )
    assert md.startswith("## Research Digest — 2026-04-18")
    assert "- [ ] **Research: A** — see [[A — Research 2026-04-18]]" in md


def test_write_tomorrow_note_is_idempotent_replaces_existing_digest(
    synthetic_vault: Path, tmp_path: Path
) -> None:
    today_path = synthetic_vault / "Calendar" / "Days" / "2026" / "2026-04-17.md"
    parsed = parse_daily_note(today_path)
    tomorrow = date(2026, 4, 18)

    first = [
        DigestEntry(
            title="First",
            note_link="First — Research 2026-04-18",
            collection="AI Engineer",
            source_date="2026-04-17",
            source_section="Top Priority",
        )
    ]
    written = write_tomorrow_note(
        vault=synthetic_vault,
        today=parsed,
        tomorrow=tomorrow,
        digest=first,
        deferred=[],
        summary=_summary(),
    )
    assert written.exists()
    first_text = written.read_text(encoding="utf-8")
    assert "First" in first_text

    # Second pass with a different entry — old digest should be replaced, not stacked.
    second = [
        DigestEntry(
            title="Second",
            note_link="Second — Research 2026-04-18",
            collection="AI Engineer",
            source_date="2026-04-17",
            source_section="Top Priority",
        )
    ]
    write_tomorrow_note(
        vault=synthetic_vault,
        today=parsed,
        tomorrow=tomorrow,
        digest=second,
        deferred=[],
        summary=_summary(),
    )
    second_text = written.read_text(encoding="utf-8")
    assert "Second" in second_text
    # Exactly one Research Digest block remains.
    assert second_text.count("## Research Digest") == 1
    # The first entry is gone.
    assert "First — Research" not in second_text


def test_digest_groups_by_topic_when_provided() -> None:
    md = render_research_digest(
        tomorrow=date(2026, 4, 18),
        digest=[
            DigestEntry(
                title="Self-Healing CI",
                note_link="Self-Healing CI — Research 2026-04-18",
                collection="AI Engineer",
                source_date="2026-04-17",
                source_section="Research Queue",
                topic="CI & Pipelines",
            ),
            DigestEntry(
                title="GH Actions Runner",
                note_link="GH Actions Runner — Research 2026-04-18",
                collection="AI Engineer",
                source_date="2026-04-17",
                source_section="Research Queue",
                topic="CI & Pipelines",
            ),
            DigestEntry(
                title="Agent Skill Split",
                note_link="Agent Skill Split — Research 2026-04-18",
                collection="AI Engineer",
                source_date="2026-04-17",
                source_section="Research Queue",
                topic="Agent Skills",
            ),
        ],
        deferred=[],
        summary=_summary(),
    )
    # Grouping by topic, not collection.
    assert "### CI & Pipelines" in md
    assert "### Agent Skills" in md
    assert "### AI Engineer" not in md
    # Topics are sorted alphabetically — Agent Skills < CI & Pipelines.
    agent_idx = md.index("### Agent Skills")
    ci_idx = md.index("### CI & Pipelines")
    assert agent_idx < ci_idx


def test_digest_followup_label() -> None:
    md = render_research_digest(
        tomorrow=date(2026, 4, 18),
        digest=[
            DigestEntry(
                title="CI Scan Tab",
                note_link="CI Scan Tab — Followup 2026-04-18",
                collection="AI Engineer",
                source_date="2026-04-17",
                source_section="Research Digest",
                topic="CI & Pipelines",
                is_followup=True,
            ),
        ],
        deferred=[],
        summary=_summary(),
    )
    assert "**Followup: CI Scan Tab**" in md
    assert "[[CI Scan Tab — Followup 2026-04-18]]" in md
