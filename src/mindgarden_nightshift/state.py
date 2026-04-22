"""Persistent run state.

``state.json`` tracks completed items (idempotency), prior-run outcomes
(for the weekend safety net that widens the read window after long gaps),
and cumulative telemetry. Atomic writes via tmp + replace.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

_STATE_SCHEMA_VERSION = 2


@dataclass
class RunRecord:
    run_date: str
    started_at: str
    finished_at: str | None = None
    outcome: str = "pending"  # ok | partial | failed | preflight-fail
    items_written: int = 0
    items_deferred: int = 0
    tokens_input: int = 0
    tokens_output: int = 0
    turns: int = 0
    downgraded: bool = False


@dataclass
class State:
    schema_version: int = _STATE_SCHEMA_VERSION
    completed_normalized_hashes: set[str] = field(default_factory=set)
    last_run_iso: str | None = None
    last_outcome: str | None = None
    history: list[RunRecord] = field(default_factory=list)

    def hours_since_last_run(self) -> float | None:
        if not self.last_run_iso:
            return None
        prev = datetime.fromisoformat(self.last_run_iso)
        if prev.tzinfo is None:
            prev = prev.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - prev).total_seconds() / 3600.0

    def start_run(self, run_date: str) -> RunRecord:
        rec = RunRecord(
            run_date=run_date,
            started_at=datetime.now(timezone.utc).isoformat(),
        )
        self.history.append(rec)
        return rec

    def finalize_run(self, rec: RunRecord, outcome: str) -> None:
        rec.finished_at = datetime.now(timezone.utc).isoformat()
        rec.outcome = outcome
        self.last_run_iso = rec.finished_at
        self.last_outcome = outcome
        # Keep history bounded.
        self.history = self.history[-30:]

    def mark_completed(self, normalized_hash: str) -> None:
        """Record a completed research item by its normalized (date-free) hash
        so carry-overs across days don't trigger re-research."""
        self.completed_normalized_hashes.add(normalized_hash)


def load_state(path: Path) -> State:
    if not path.exists():
        return State()
    raw = json.loads(path.read_text(encoding="utf-8"))
    if raw.get("schema_version") != _STATE_SCHEMA_VERSION:
        # Forward-compatible: if an older schema appears, start fresh but preserve file.
        backup = path.with_suffix(path.suffix + f".bak-{int(datetime.now().timestamp())}")
        path.replace(backup)
        return State()
    return State(
        schema_version=raw["schema_version"],
        completed_normalized_hashes=set(raw.get("completed_normalized_hashes", [])),
        last_run_iso=raw.get("last_run_iso"),
        last_outcome=raw.get("last_outcome"),
        history=[RunRecord(**r) for r in raw.get("history", [])],
    )


def save_state(state: State, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": state.schema_version,
        "completed_normalized_hashes": sorted(state.completed_normalized_hashes),
        "last_run_iso": state.last_run_iso,
        "last_outcome": state.last_outcome,
        "history": [asdict(r) for r in state.history],
    }
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
