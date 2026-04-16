"""Runtime configuration — env vars, paths, constants.

All env reads funnel through :class:`Config.load` so tests can construct
instances directly. Windows and POSIX defaults coexist so the same code runs
on the Mac dev box and the Windows deployment target.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

MODEL_SONNET_DEFAULT = "claude-sonnet-4-6"
MODEL_HAIKU_DEFAULT = "claude-haiku-4-5-20251001"

ACTIVE_COLLECTIONS = (
    "AI Engineer",
    "IronPdf",
    "IronCommon",
    "Code Review",
)
EXCLUDED_COLLECTIONS = ("Side Projects",)


def _default_vault() -> Path:
    if sys.platform == "win32":
        return Path(os.environ["USERPROFILE"]) / "Documents" / "mindgarden"
    return Path.home() / "Documents" / "mindgarden"


def _default_state_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "mindgarden-nightshift"
    return Path.home() / "Library" / "Application Support" / "mindgarden-nightshift"


@dataclass(frozen=True)
class Config:
    vault: Path
    state_dir: Path
    anthropic_api_key: str
    brave_api_key: str
    max_tokens: int
    max_turns: int
    soft_pct: float
    max_items: int
    model_sonnet: str
    model_haiku: str
    active_collections: tuple[str, ...] = field(default=ACTIVE_COLLECTIONS)
    excluded_collections: tuple[str, ...] = field(default=EXCLUDED_COLLECTIONS)

    @property
    def logs_dir(self) -> Path:
        return self.state_dir / "logs"

    @property
    def dryrun_dir(self) -> Path:
        return self.state_dir / "dryrun"

    @property
    def state_file(self) -> Path:
        return self.state_dir / "state.json"

    @classmethod
    def load(cls, *, require_secrets: bool = True) -> "Config":
        vault = Path(os.environ.get("MINDGARDEN_VAULT", _default_vault())).expanduser()
        state_dir = Path(
            os.environ.get("NIGHTSHIFT_STATE_DIR", _default_state_dir())
        ).expanduser()
        anthropic = os.environ.get("ANTHROPIC_API_KEY", "")
        brave = os.environ.get("BRAVE_API_KEY", "")
        if require_secrets:
            missing = [
                k
                for k, v in (("ANTHROPIC_API_KEY", anthropic), ("BRAVE_API_KEY", brave))
                if not v
            ]
            if missing:
                raise RuntimeError(
                    f"Missing required env vars: {', '.join(missing)}"
                )
        return cls(
            vault=vault,
            state_dir=state_dir,
            anthropic_api_key=anthropic,
            brave_api_key=brave,
            max_tokens=int(os.environ.get("NIGHTSHIFT_MAX_TOKENS", "600000")),
            max_turns=int(os.environ.get("NIGHTSHIFT_MAX_TURNS", "40")),
            soft_pct=float(os.environ.get("NIGHTSHIFT_SOFT_PCT", "0.80")),
            max_items=int(os.environ.get("NIGHTSHIFT_MAX_ITEMS", "12")),
            model_sonnet=os.environ.get("MODEL_SONNET", MODEL_SONNET_DEFAULT),
            model_haiku=os.environ.get("MODEL_HAIKU", MODEL_HAIKU_DEFAULT),
        )
