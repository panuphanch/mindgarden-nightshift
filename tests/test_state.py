from __future__ import annotations

from pathlib import Path

from mindgarden_nightshift.state import State, load_state, save_state


def test_roundtrip(tmp_path: Path) -> None:
    s = State()
    s.completed_hashes.update(["aaa", "bbb"])
    rec = s.start_run("2026-04-18")
    s.finalize_run(rec, outcome="ok")

    path = tmp_path / "state.json"
    save_state(s, path)
    loaded = load_state(path)
    assert loaded.completed_hashes == {"aaa", "bbb"}
    assert loaded.last_outcome == "ok"
    assert len(loaded.history) == 1


def test_empty_load(tmp_path: Path) -> None:
    loaded = load_state(tmp_path / "missing.json")
    assert loaded.completed_hashes == set()
    assert loaded.history == []


def test_hours_since_last_run_none_when_fresh() -> None:
    assert State().hours_since_last_run() is None
