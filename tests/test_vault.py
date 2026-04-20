from __future__ import annotations

from datetime import date
from pathlib import Path

from mindgarden_nightshift.vault import (
    atomic_note_path,
    atomic_write_text,
    daily_note_path,
    item_hash,
    previous_daily_dates,
    slugify,
    source_note_path,
)


def test_slugify_preserves_emdash_and_strips_illegal() -> None:
    assert slugify('Azure DevOps — clang/tidy SARIF') == 'Azure DevOps — clangtidy SARIF'
    # Tabs & newlines collapse
    assert slugify('a\n\tb') == 'a b'
    # Empty becomes "untitled"
    assert slugify('   ') == 'untitled'


def test_daily_note_path_layout(tmp_path: Path) -> None:
    p = daily_note_path(tmp_path, date(2026, 4, 18))
    assert p == tmp_path / 'Calendar' / 'Days' / '2026' / '2026-04-18.md'


def test_daily_note_path_flat_layout(tmp_path: Path) -> None:
    p = daily_note_path(
        tmp_path,
        date(2026, 4, 18),
        subdir='Calendar/Notes',
        year_subdirs=False,
    )
    assert p == tmp_path / 'Calendar' / 'Notes' / '2026-04-18.md'


def test_previous_daily_dates_flat_layout(tmp_path: Path) -> None:
    flat = tmp_path / 'Calendar' / 'Notes'
    flat.mkdir(parents=True)
    for day in ('2026-04-15', '2026-04-17'):
        (flat / f'{day}.md').write_text('# x', encoding='utf-8')
    dates = previous_daily_dates(
        tmp_path,
        reference=date(2026, 4, 18),
        count=3,
        subdir='Calendar/Notes',
        year_subdirs=False,
    )
    assert dates == [date(2026, 4, 17), date(2026, 4, 15)]


def test_source_note_path(tmp_path: Path) -> None:
    p = source_note_path(tmp_path, 'AI Engineer', 'Some Topic', date(2026, 4, 18))
    assert p.name == 'Some Topic — Research 2026-04-18.md'
    assert p.parent == tmp_path / 'Atlas' / 'Sources' / 'Notes' / 'AI Engineer'


def test_atomic_note_path_kinds(tmp_path: Path) -> None:
    p = atomic_note_path(tmp_path, 'thing', 'Vector DB')
    assert p == tmp_path / 'Atlas' / 'Dots' / 'Things' / 'Vector DB.md'
    p = atomic_note_path(tmp_path, 'Statement', 'Composition beats inheritance')
    assert p.parent.name == 'Statements'


def test_previous_daily_dates(synthetic_vault: Path) -> None:
    from datetime import date

    dates = previous_daily_dates(synthetic_vault, reference=date(2026, 4, 18), count=3)
    # synthetic vault has 2026-04-15, 16, 17
    assert dates == [date(2026, 4, 17), date(2026, 4, 16), date(2026, 4, 15)]


def test_atomic_write_text(tmp_path: Path) -> None:
    target = tmp_path / 'a' / 'b' / 'c.md'
    atomic_write_text(target, 'hello')
    assert target.read_text(encoding='utf-8') == 'hello'
    # No leftover .tmp
    assert not (target.parent / 'c.md.tmp').exists()


def test_item_hash_stable() -> None:
    h1 = item_hash('todo-research', 'X', '2026-04-17')
    h2 = item_hash('todo-research', ' X ', '2026-04-17')
    assert h1 == h2
