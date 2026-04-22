"""Tests for followup item construction (no LLM)."""

from __future__ import annotations

from pathlib import Path

from mindgarden_nightshift.daily_reader import FollowupBullet
from mindgarden_nightshift.extractor import items_from_followups


def test_followup_builds_extracted_item(synthetic_vault: Path) -> None:
    fb = FollowupBullet(
        parent_link="CI Scan Tab for linter SARIF — Research 2026-04-16",
        parent_title="CI Scan Tab for linter SARIF",
        parent_body="**Research: CI Scan Tab for linter SARIF** — see [[CI Scan Tab for linter SARIF — Research 2026-04-16]]",
        user_deltas=["\t- my take: integrate with pipeline", "\t- open Q: incremental?"],
        source_date="2026-04-17",
        source_section="Research Digest",
    )
    items = items_from_followups([fb], vault=synthetic_vault)
    assert len(items) == 1
    item = items[0]
    assert item.kind == "followup"
    assert item.suggested_collection == "AI Engineer"  # read from prior note frontmatter
    assert item.parent_source_note == fb.parent_link
    assert item.prior_excerpt is not None
    assert "SARIF 2.1.0" in item.prior_excerpt
    assert item.user_deltas == fb.user_deltas
    assert item.topic  # non-empty
    assert item.hash and item.normalized_hash


def test_followup_missing_prior_note_falls_back(tmp_path: Path) -> None:
    vault = tmp_path / "empty-vault"
    (vault / "Atlas" / "Sources" / "Notes").mkdir(parents=True)
    fb = FollowupBullet(
        parent_link="Ghost Note — Research 2026-01-01",
        parent_title="Ghost Note",
        parent_body="see [[Ghost Note — Research 2026-01-01]]",
        user_deltas=["\t- delta one"],
        source_date="2026-04-17",
        source_section="Research Queue",
    )
    items = items_from_followups([fb], vault=vault)
    assert len(items) == 1
    item = items[0]
    assert item.kind == "followup"
    # Missing prior note → fallback collection (first in ACTIVE_COLLECTIONS).
    assert item.suggested_collection == "AI Engineer"
    assert item.prior_excerpt is None


def test_followup_hash_changes_with_new_deltas(synthetic_vault: Path) -> None:
    base = dict(
        parent_link="CI Scan Tab for linter SARIF — Research 2026-04-16",
        parent_title="CI Scan Tab",
        parent_body="body",
        source_date="2026-04-17",
        source_section="Research Digest",
    )
    a = items_from_followups(
        [FollowupBullet(user_deltas=["- one"], **base)], vault=synthetic_vault
    )[0]
    b = items_from_followups(
        [FollowupBullet(user_deltas=["- one", "- two"], **base)], vault=synthetic_vault
    )[0]
    assert a.hash != b.hash
    assert a.normalized_hash != b.normalized_hash
