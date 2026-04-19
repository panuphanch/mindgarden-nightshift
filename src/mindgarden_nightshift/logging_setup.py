"""JSONL structured logger.

Each line is a self-contained JSON object with a timestamp, event name, and
arbitrary payload. The console mirror is human-friendly; the file is for
post-mortem analysis of budget/latency.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class _JsonlHandler(logging.Handler):
    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = path.open("a", encoding="utf-8")

    def emit(self, record: logging.LogRecord) -> None:
        try:
            payload = getattr(record, "payload", None)
            line = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "level": record.levelname,
                "event": record.getMessage(),
            }
            if isinstance(payload, dict):
                line.update(payload)
            self._fh.write(json.dumps(line, ensure_ascii=False) + "\n")
            self._fh.flush()
        except Exception:  # noqa: BLE001 — logger must never crash the run
            self.handleError(record)

    def close(self) -> None:
        try:
            self._fh.close()
        finally:
            super().close()


def setup_logger(logs_dir: Path, *, run_date: str | None = None) -> logging.Logger:
    """Configure the root nightshift logger; idempotent per run."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    run_date = run_date or datetime.now().strftime("%Y-%m-%d")
    logger = logging.getLogger("mindgarden_nightshift")
    logger.setLevel(logging.INFO)
    # clear previous handlers so repeated setup (tests) doesn't double-write
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()

    logger.addHandler(_JsonlHandler(logs_dir / f"{run_date}.jsonl"))

    console = logging.StreamHandler(stream=sys.stderr)
    console.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s"))
    logger.addHandler(console)
    return logger


def log_event(logger: logging.Logger, event: str, **payload: Any) -> None:
    logger.info(event, extra={"payload": payload})


_RAW_RESULT_MAX = 8000


def write_failure(failures_dir: Path, **fields: Any) -> None:
    """Append one rich JSONL row to <failures_dir>/YYYY-MM-DD.jsonl.

    Fields are merged into ``{ts, ...fields}``. ``raw_result`` is truncated
    to ``_RAW_RESULT_MAX`` chars to keep the file reviewable. Never raises —
    a failed failure-log must not crash the pipeline.
    """
    try:
        failures_dir.mkdir(parents=True, exist_ok=True)
        raw = fields.get("raw_result")
        if isinstance(raw, str) and len(raw) > _RAW_RESULT_MAX:
            fields["raw_result"] = raw[:_RAW_RESULT_MAX]
            fields["raw_result_truncated"] = True
        row = {"ts": datetime.now(timezone.utc).isoformat(), **fields}
        path = failures_dir / f"{datetime.now().strftime('%Y-%m-%d')}.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass
