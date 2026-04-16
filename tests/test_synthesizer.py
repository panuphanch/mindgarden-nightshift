"""Synthesizer validation without hitting the live API.

We stub ``run_structured`` so the parser/coercer is exercised end-to-end.
"""

from __future__ import annotations

import pytest

from mindgarden_nightshift.budget import BudgetTracker
from mindgarden_nightshift.errors import SchemaValidationError
from mindgarden_nightshift.extractor import ExtractedItem
from mindgarden_nightshift.retriever import RetrievalOutput
from mindgarden_nightshift import synthesizer as synth_mod
from mindgarden_nightshift.sdk import LLMUsage


def _item() -> ExtractedItem:
    return ExtractedItem(
        kind="todo-research",
        title="Azure DevOps SARIF",
        research_query="How to surface clang-tidy SARIF in Azure DevOps Scans tab?",
        suggested_collection="IronPdf",
        source_date="2026-04-17",
        source_section="Other Tasks",
        priority=3,
        hash="deadbeef",
        original_excerpt="- [ ] **Azure DevOps** — SARIF tab",
    )


def _evidence() -> RetrievalOutput:
    return RetrievalOutput(
        summary="Azure DevOps supports SARIF via the Advanced Security extension.",
        key_findings=["SARIF 2.1.0 supported", "Scans tab requires enabling Advanced Security"],
        citations=[{"url": "https://ex", "title": "Docs", "detail": "schema"}],
        vault_related=["Existing Azure Note"],
    )


def _budget() -> BudgetTracker:
    return BudgetTracker(
        max_tokens=1_000_000,
        max_turns=40,
        soft_pct=0.8,
        model_sonnet="sonnet",
        model_haiku="haiku",
    )


@pytest.mark.asyncio
async def test_synthesize_happy_path(monkeypatch) -> None:
    async def fake_run_structured(**kwargs):  # noqa: ANN001
        return (
            {
                "topic": "Azure DevOps SARIF Ingestion",
                "collection": "IronPdf",
                "up": [],
                "related": ["Existing Azure Note"],
                "rank": 3,
                "garden_tag": "garden/plant",
                "body_md": "## What It Is\nAzure DevOps ingests SARIF via Advanced Security.\n\n## Sources\n- [Docs](https://ex)",
                "atomic_notes": [
                    {
                        "kind": "thing",
                        "title": "SARIF",
                        "collection": "IronPdf",
                        "related": [],
                        "rank": 3,
                        "garden_tag": "garden/plant",
                        "body_md": "## What It Is\nSARIF is a JSON schema.",
                    }
                ],
            },
            LLMUsage(input_tokens=500, output_tokens=200, num_turns=1, cost_usd=None, model="sonnet"),
        )

    monkeypatch.setattr(synth_mod, "run_structured", fake_run_structured)
    b = _budget()
    note = await synth_mod.synthesize(_item(), _evidence(), budget=b)
    assert note.topic == "Azure DevOps SARIF Ingestion"
    assert note.collection == "IronPdf"
    assert len(note.atomic_notes) == 1
    assert note.atomic_notes[0].kind == "thing"
    assert b.total_tokens == 700


@pytest.mark.asyncio
async def test_synthesize_rejects_side_projects_collection(monkeypatch) -> None:
    async def fake_run_structured(**kwargs):  # noqa: ANN001
        return (
            {"topic": "x", "collection": "Side Projects", "body_md": "## W\nx"},
            LLMUsage(input_tokens=10, output_tokens=10, num_turns=1, cost_usd=None, model="sonnet"),
        )

    monkeypatch.setattr(synth_mod, "run_structured", fake_run_structured)
    with pytest.raises(SchemaValidationError):
        await synth_mod.synthesize(_item(), _evidence(), budget=_budget())


@pytest.mark.asyncio
async def test_synthesize_drops_invalid_atomic_notes(monkeypatch) -> None:
    async def fake_run_structured(**kwargs):  # noqa: ANN001
        return (
            {
                "topic": "T",
                "collection": "AI Engineer",
                "body_md": "## W\nx",
                "atomic_notes": [
                    {"kind": "unknown", "title": "bad", "body_md": "x", "collection": "AI Engineer"},
                    {"kind": "thing", "title": "", "body_md": "x", "collection": "AI Engineer"},
                    {"kind": "thing", "title": "OK", "body_md": "## W\nok", "collection": "AI Engineer"},
                ],
            },
            LLMUsage(input_tokens=10, output_tokens=10, num_turns=1, cost_usd=None, model="sonnet"),
        )

    monkeypatch.setattr(synth_mod, "run_structured", fake_run_structured)
    note = await synth_mod.synthesize(_item(), _evidence(), budget=_budget())
    assert [a.title for a in note.atomic_notes] == ["OK"]
