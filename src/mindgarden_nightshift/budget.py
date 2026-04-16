"""Token + turn budget with soft-downgrade and hard-abort semantics.

Single source of truth for "what model should the next synthesizer use?" and
"can we keep processing items?". Callers record each LLM usage, then ask the
tracker for the next model and whether the hard cap is tripped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Model = Literal["sonnet", "haiku"]


@dataclass
class BudgetTracker:
    max_tokens: int
    max_turns: int
    soft_pct: float
    model_sonnet: str
    model_haiku: str
    input_tokens: int = 0
    output_tokens: int = 0
    turns: int = 0
    # Set when any dimension crosses ``soft_pct``; never clears within a run.
    _downgraded: bool = field(default=False, init=False)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def token_pct(self) -> float:
        return self.total_tokens / self.max_tokens if self.max_tokens else 0.0

    @property
    def turn_pct(self) -> float:
        return self.turns / self.max_turns if self.max_turns else 0.0

    @property
    def downgraded(self) -> bool:
        return self._downgraded

    def record_usage(self, *, input_tokens: int, output_tokens: int, turns: int = 1) -> None:
        self.input_tokens += max(0, input_tokens)
        self.output_tokens += max(0, output_tokens)
        self.turns += max(0, turns)
        if not self._downgraded and (
            self.token_pct >= self.soft_pct or self.turn_pct >= self.soft_pct
        ):
            self._downgraded = True

    def hard_exhausted(self) -> bool:
        return self.token_pct >= 1.0 or self.turn_pct >= 1.0

    def model_for(self, role: str) -> str:
        """Pick a model id for the given role.

        ``retriever`` is always Haiku (cheap summarization).
        ``extractor`` is always Sonnet (one-shot, always fits).
        ``synthesizer`` starts on Sonnet and falls back to Haiku after downgrade.
        """
        if role == "retriever":
            return self.model_haiku
        if role == "extractor":
            return self.model_sonnet
        if role == "synthesizer":
            return self.model_haiku if self._downgraded else self.model_sonnet
        raise ValueError(f"Unknown role: {role!r}")

    def snapshot(self) -> dict[str, int | float | bool]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "turns": self.turns,
            "token_pct": round(self.token_pct, 4),
            "turn_pct": round(self.turn_pct, 4),
            "downgraded": self._downgraded,
        }
