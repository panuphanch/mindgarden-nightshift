"""Tests for TodoBullet.tags and its wiring through RawDailyItem."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from mindgarden_nightshift.daily_reader import ParsedDaily, RawDailyItem, TodoBullet


def test_extracts_multiple_tags() -> None:
    bullet = TodoBullet(
        indent="",
        checked=False,
        body="review the **auth** flow #security #urgent",
    )
    assert bullet.tags == ["security", "urgent"]


def test_no_tags_returns_empty_list() -> None:
    bullet = TodoBullet(indent="", checked=False, body="plain bullet, no tags")
    assert bullet.tags == []


def test_dedup_preserves_first_seen_order() -> None:
    bullet = TodoBullet(
        indent="",
        checked=False,
        body="#research foo #urgent bar #research",
    )
    assert bullet.tags == ["research", "urgent"]


def test_mid_token_hash_is_not_a_tag() -> None:
    bullet = TodoBullet(
        indent="",
        checked=False,
        body="use C# and F# — see #dotnet",
    )
    assert bullet.tags == ["dotnet"]


def test_hash_followed_by_digit_is_not_a_tag() -> None:
    bullet = TodoBullet(
        indent="",
        checked=False,
        body="issue #123 then #v2-release",
    )
    assert bullet.tags == ["v2-release"]


def test_raw_daily_item_carries_bullet_tags() -> None:
    parsed = ParsedDaily(path=Path("2026-04-17.md"), date=date(2026, 4, 17))
    bullet = TodoBullet(
        indent="",
        checked=False,
        body="ship the **widget** #release #urgent",
        raw_lines=["- [ ] ship the **widget** #release #urgent"],
    )
    item = RawDailyItem.from_bullet(parsed, "Top Priority", bullet)
    assert item.tags == bullet.tags
