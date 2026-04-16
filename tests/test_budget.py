from __future__ import annotations

import pytest

from mindgarden_nightshift.budget import BudgetTracker


def _tracker(**overrides) -> BudgetTracker:
    defaults = dict(
        max_tokens=1000,
        max_turns=10,
        soft_pct=0.8,
        model_sonnet="sonnet",
        model_haiku="haiku",
    )
    defaults.update(overrides)
    return BudgetTracker(**defaults)


def test_synth_starts_on_sonnet() -> None:
    t = _tracker()
    assert t.model_for("synthesizer") == "sonnet"
    assert t.model_for("retriever") == "haiku"
    assert t.model_for("extractor") == "sonnet"


def test_soft_threshold_flips_synth_to_haiku() -> None:
    t = _tracker()
    t.record_usage(input_tokens=800, output_tokens=0)
    assert t.downgraded is True
    assert t.model_for("synthesizer") == "haiku"


def test_turn_based_soft_threshold() -> None:
    t = _tracker()
    # 8 turns of 10 = 80% → trips soft
    for _ in range(8):
        t.record_usage(input_tokens=0, output_tokens=0, turns=1)
    assert t.downgraded is True


def test_hard_exhausted_on_tokens() -> None:
    t = _tracker()
    t.record_usage(input_tokens=1100, output_tokens=0)
    assert t.hard_exhausted() is True


def test_hard_exhausted_on_turns() -> None:
    t = _tracker()
    for _ in range(11):
        t.record_usage(input_tokens=0, output_tokens=0, turns=1)
    assert t.hard_exhausted() is True


def test_downgrade_is_sticky() -> None:
    t = _tracker()
    t.record_usage(input_tokens=801, output_tokens=0)
    assert t.downgraded is True
    # Even if somehow usage reduced (test setter not exposed), downgrade latches.
    assert t.model_for("synthesizer") == "haiku"


def test_unknown_role_raises() -> None:
    with pytest.raises(ValueError):
        _tracker().model_for("bogus")
