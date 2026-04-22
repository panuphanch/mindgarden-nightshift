from __future__ import annotations

from pathlib import Path

from mindgarden_nightshift.state import State, load_state, save_state


def test_roundtrip(tmp_path: Path) -> None:
    s = State()
    s.completed_normalized_hashes.update(["aaa", "bbb"])
    rec = s.start_run("2026-04-18")
    s.finalize_run(rec, outcome="ok")

    path = tmp_path / "state.json"
    save_state(s, path)
    loaded = load_state(path)
    assert loaded.completed_normalized_hashes == {"aaa", "bbb"}
    assert loaded.last_outcome == "ok"
    assert len(loaded.history) == 1


def test_empty_load(tmp_path: Path) -> None:
    loaded = load_state(tmp_path / "missing.json")
    assert loaded.completed_normalized_hashes == set()
    assert loaded.history == []


def test_hours_since_last_run_none_when_fresh() -> None:
    assert State().hours_since_last_run() is None


def test_v1_schema_migrates_fresh(tmp_path: Path) -> None:
    """Legacy v1 state with source-date-dependent hashes is dropped on load;
    the file is backed up and a fresh state is returned so re-research is
    driven by normalized hashes going forward."""
    import json

    path = tmp_path / "state.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "completed_hashes": ["legacy-hash-1", "legacy-hash-2"],
                "last_run_iso": None,
                "last_outcome": None,
                "history": [],
            }
        ),
        encoding="utf-8",
    )
    loaded = load_state(path)
    assert loaded.completed_normalized_hashes == set()
    backups = list(tmp_path.glob("state.json.bak-*"))
    assert len(backups) == 1
