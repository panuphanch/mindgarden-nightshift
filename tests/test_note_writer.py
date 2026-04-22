"""note_writer tests — format compliance + Side Projects guardrail."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from mindgarden_nightshift.errors import SideProjectsLeak
from mindgarden_nightshift.note_writer import (
    AtomicNote,
    SynthesizedNote,
    render_frontmatter,
    render_source_note,
    write_note,
)


def test_frontmatter_has_required_fields() -> None:
    fm = render_frontmatter(
        up=[],
        collection="AI Engineer",
        related=["Existing Note"],
        created=date(2026, 4, 18),
        rank=3,
    )
    assert fm.startswith("---\n")
    assert 'collection:\n  - "[[AI Engineer]]"' in fm
    assert 'related:\n  - "[[Existing Note]]"' in fm
    assert 'created: "2026-04-18"' in fm
    assert "rank: 3" in fm
    assert fm.rstrip().endswith("---")


def test_frontmatter_omits_empty_up() -> None:
    fm = render_frontmatter(
        up=[],
        collection="AI Engineer",
        related=["Existing Note"],
        created=date(2026, 4, 18),
        rank=3,
    )
    assert "up:" not in fm
    assert "[]" not in fm
    assert 'collection:\n  - "[[AI Engineer]]"' in fm


def test_frontmatter_omits_empty_related() -> None:
    fm = render_frontmatter(
        up=["Prompt Engineering"],
        collection="AI Engineer",
        related=[],
        created=date(2026, 4, 18),
        rank=3,
    )
    assert "related:" not in fm
    assert "[]" not in fm
    assert 'up:\n  - "[[Prompt Engineering]]"' in fm


def test_frontmatter_omits_both_when_empty() -> None:
    fm = render_frontmatter(
        up=[],
        collection="AI Engineer",
        related=[],
        created=date(2026, 4, 18),
        rank=3,
    )
    assert "up:" not in fm
    assert "related:" not in fm
    assert "[]" not in fm


def test_frontmatter_rejects_side_projects() -> None:
    with pytest.raises(SideProjectsLeak):
        render_frontmatter(
            up=[],
            collection="Side Projects",
            related=[],
            created=date(2026, 4, 18),
            rank=3,
        )


def test_frontmatter_rejects_unknown_collection() -> None:
    with pytest.raises(SideProjectsLeak):
        render_frontmatter(
            up=[],
            collection="Bogus",
            related=[],
            created=date(2026, 4, 18),
            rank=3,
        )


def test_source_note_forbids_h1_body() -> None:
    note = SynthesizedNote(
        topic="X",
        collection="AI Engineer",
        body_md="# Actual H1\nbody",
    )
    with pytest.raises(ValueError):
        render_source_note(note, created=date(2026, 4, 18))


def test_write_note_creates_source_and_atomics(synthetic_vault: Path) -> None:
    note = SynthesizedNote(
        topic="Azure DevOps clang-tidy SARIF",
        collection="IronPdf",
        body_md="## What It Is\nAzure DevOps Scans tab ingests SARIF.\n\n## Sources\n- [Docs](https://example)",
        atomic_notes=[
            AtomicNote(
                kind="thing",
                title="SARIF",
                body_md="## What It Is\nSARIF is a JSON schema for static analysis results.",
                collection="IronPdf",
            )
        ],
    )
    written = write_note(synthetic_vault, note, created=date(2026, 4, 18))
    assert written.source.exists()
    assert written.source.parent.name == "IronPdf"
    content = written.source.read_text(encoding="utf-8")
    assert "## What It Is" in content
    assert 'collection:\n  - "[[IronPdf]]"' in content
    # Atomic created under Things/
    assert len(written.atomics) == 1
    assert written.atomics[0].parts[-3:] == ("Dots", "Things", "SARIF.md")


def test_write_note_is_idempotent(synthetic_vault: Path) -> None:
    note = SynthesizedNote(
        topic="Idempotency Demo",
        collection="AI Engineer",
        body_md="## What It Is\ntest",
    )
    first = write_note(synthetic_vault, note, created=date(2026, 4, 18))
    assert first.skipped_existing == []
    second = write_note(synthetic_vault, note, created=date(2026, 4, 18))
    assert second.skipped_existing == [second.source]


def test_write_note_followup_filename(synthetic_vault: Path) -> None:
    note = SynthesizedNote(
        topic="CI Scan Tab",
        collection="AI Engineer",
        body_md="## What It Is\nContinuation.",
        up=["CI Scan Tab for linter SARIF — Research 2026-04-16"],
    )
    written = write_note(
        synthetic_vault, note, created=date(2026, 4, 18), is_followup=True
    )
    assert written.source.exists()
    assert written.source.name.endswith("— Followup 2026-04-18.md")
    assert "Research 2026-04-18" not in written.source.name
    content = written.source.read_text(encoding="utf-8")
    assert "[[CI Scan Tab for linter SARIF — Research 2026-04-16]]" in content
