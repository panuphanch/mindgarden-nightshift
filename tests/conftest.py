"""Shared test fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def fixtures_dir() -> Path:
    return FIXTURES


@pytest.fixture
def synthetic_vault(tmp_path: Path) -> Path:
    """Minimal vault skeleton with the three synthetic daily-note fixtures copied in."""
    vault = tmp_path / "mindgarden"
    days = vault / "Calendar" / "Days" / "2026"
    days.mkdir(parents=True)
    for name in ("daily_2026-04-15.md", "daily_2026-04-16.md", "daily_2026-04-17.md"):
        src = FIXTURES / name
        dst = days / name.replace("daily_", "")
        dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    # Seed the Atlas subtree so note_writer doesn't complain.
    for sub in (
        "Atlas/Sources/Notes",
        "Atlas/Sources/Notes/AI Engineer",
        "Atlas/Dots/Things",
        "Atlas/Dots/Statements",
        "Atlas/Dots/Questions",
        "Atlas/Dots/Quotes",
        "Atlas/Dots/People",
    ):
        (vault / sub).mkdir(parents=True, exist_ok=True)
    # Seed prior source notes that followup tests resolve against.
    sources_fixture_dir = FIXTURES / "sources"
    if sources_fixture_dir.exists():
        for src in sources_fixture_dir.glob("*.md"):
            dst = vault / "Atlas" / "Sources" / "Notes" / "AI Engineer" / src.name
            dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    return vault
