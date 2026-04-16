"""Retrieval: Python does the searches; Haiku summarizes into structured evidence.

Splitting the work this way keeps turn count low (1 LLM turn per item) and
means the expensive model never sees raw search noise — it sees the top-k
excerpts we've already trimmed.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .budget import BudgetTracker
from .errors import SchemaValidationError, llm_retry
from .extractor import ExtractedItem
from .sdk import run_structured

_LOG = logging.getLogger("mindgarden_nightshift.retriever")

BRAVE_ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
MAX_WEB_RESULTS = 5
MAX_VAULT_HITS = 8
VAULT_EXCERPT_LINES = 6

_WORD_RE = re.compile(r"[A-Za-z0-9_\-]{3,}")
_STOPWORDS = frozenset(
    """
    the a an and or but of for to with from by at in on is are be was were been
    being this that these those it its as into onto about over under via how why
    what which who whom whose if then than so not no yes may might must can could
    would should will shall have has had do does did done get gets got up down out
    research todo question note vault
    """.split()
)


@dataclass
class WebHit:
    title: str
    url: str
    description: str


@dataclass
class VaultHit:
    path: str
    excerpt: str


@dataclass
class RetrievalInputs:
    web_hits: list[WebHit] = field(default_factory=list)
    vault_hits: list[VaultHit] = field(default_factory=list)


@dataclass
class RetrievalOutput:
    summary: str
    key_findings: list[str]
    citations: list[dict[str, str]]  # [{url, title, detail}]
    vault_related: list[str]  # [[wikilinks]]


# --- Keyword extraction -----------------------------------------------------


def keywords_for(item: ExtractedItem, *, top_k: int = 5) -> list[str]:
    """Pull salient keywords from the title + research query."""
    text = f"{item.title} {item.research_query}"
    tokens = [t for t in _WORD_RE.findall(text) if t.lower() not in _STOPWORDS]
    # Preserve order, dedup case-insensitively.
    seen: set[str] = set()
    out: list[str] = []
    for t in tokens:
        key = t.lower()
        if key not in seen:
            seen.add(key)
            out.append(t)
        if len(out) >= top_k:
            break
    return out or [item.title[:40]]


# --- Brave web search -------------------------------------------------------


@llm_retry
async def brave_search(
    query: str, *, api_key: str, client: httpx.AsyncClient
) -> list[WebHit]:
    resp = await client.get(
        BRAVE_ENDPOINT,
        params={"q": query, "count": MAX_WEB_RESULTS, "safesearch": "moderate"},
        headers={
            "Accept": "application/json",
            "X-Subscription-Token": api_key,
        },
        timeout=20.0,
    )
    resp.raise_for_status()
    data = resp.json()
    results = data.get("web", {}).get("results", []) or []
    return [
        WebHit(
            title=r.get("title", "")[:200],
            url=r.get("url", ""),
            description=(r.get("description") or "")[:400],
        )
        for r in results[:MAX_WEB_RESULTS]
        if r.get("url")
    ]


# --- Vault grep -------------------------------------------------------------


def vault_grep(vault: Path, keywords: list[str], *, max_hits: int = MAX_VAULT_HITS) -> list[VaultHit]:
    """Simple substring grep across markdown files. Skips Templates and Packs."""
    hits: list[VaultHit] = []
    excluded_parts = {"x", "Templates", "Packs", ".obsidian", ".trash"}
    lowered = [k.lower() for k in keywords]
    for md in vault.rglob("*.md"):
        if any(part in excluded_parts for part in md.parts):
            continue
        try:
            text = md.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        low = text.lower()
        if not any(k in low for k in lowered):
            continue
        # Build an excerpt around the first match.
        first_idx = min((low.find(k) for k in lowered if k in low), default=-1)
        if first_idx < 0:
            continue
        lines = text.splitlines()
        # Find the line index containing first_idx.
        cum = 0
        line_idx = 0
        for i, line in enumerate(lines):
            cum += len(line) + 1
            if cum > first_idx:
                line_idx = i
                break
        start = max(0, line_idx - 1)
        end = min(len(lines), line_idx + VAULT_EXCERPT_LINES)
        excerpt = "\n".join(lines[start:end]).strip()
        hits.append(VaultHit(path=str(md.relative_to(vault)), excerpt=excerpt[:800]))
        if len(hits) >= max_hits:
            break
    return hits


# --- Haiku synthesis of retrieved evidence ----------------------------------

SYSTEM_PROMPT = """You are a retrieval analyst. Given web search results and vault excerpts,
produce a tight JSON object summarising the evidence relevant to the research query.

OUTPUT SCHEMA (strict):
{
  "summary": "2-3 sentence neutral overview",
  "key_findings": ["<= 8 bullet-sized statements, each concrete and citable"],
  "citations": [{"url": "...", "title": "...", "detail": "what this source contributes"}],
  "vault_related": ["Existing Vault Note Name", ...]   // titles WITHOUT [[...]] wrappers
}

RULES:
- Only cite sources present in the provided inputs.
- Omit low-signal web hits (link farms, unrelated pages).
- If vault_related is empty, return an empty array.
- No prose outside the JSON. No markdown fences.
"""


def _format_inputs(item: ExtractedItem, inputs: RetrievalInputs) -> str:
    lines = [
        f"RESEARCH QUERY: {item.research_query}",
        f"TITLE: {item.title}",
        f"SOURCE CONTEXT: from daily note {item.source_date} / {item.source_section}",
        "",
        f"ORIGINAL EXCERPT:\n{item.original_excerpt}",
        "",
        "WEB RESULTS:",
    ]
    if not inputs.web_hits:
        lines.append("  (none)")
    for h in inputs.web_hits:
        lines.append(f"- title: {h.title}\n  url: {h.url}\n  description: {h.description}")
    lines.append("")
    lines.append("VAULT HITS:")
    if not inputs.vault_hits:
        lines.append("  (none)")
    for h in inputs.vault_hits:
        lines.append(f"- path: {h.path}\n  excerpt: |\n" + "\n".join(f"    {ln}" for ln in h.excerpt.splitlines()))
    return "\n".join(lines)


def _parse_output(raw: Any) -> RetrievalOutput:
    if not isinstance(raw, dict):
        raise SchemaValidationError("Retriever output must be a JSON object.")
    return RetrievalOutput(
        summary=str(raw.get("summary", "")).strip(),
        key_findings=[str(x) for x in raw.get("key_findings", []) if isinstance(x, str)],
        citations=[
            {"url": str(c.get("url", "")), "title": str(c.get("title", "")), "detail": str(c.get("detail", ""))}
            for c in raw.get("citations", [])
            if isinstance(c, dict) and c.get("url")
        ],
        vault_related=[str(x) for x in raw.get("vault_related", []) if isinstance(x, str) and x.strip()],
    )


async def retrieve(
    item: ExtractedItem,
    *,
    vault: Path,
    brave_api_key: str,
    budget: BudgetTracker,
    http_client: httpx.AsyncClient | None = None,
) -> tuple[RetrievalOutput, RetrievalInputs]:
    """Run Python retrieval + Haiku summarization for one item."""
    kw = keywords_for(item)
    query_str = " ".join(kw[:5])

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient()
    try:
        web_task = asyncio.create_task(brave_search(query_str, api_key=brave_api_key, client=client))
        # Vault grep is blocking I/O; hop to a thread so it doesn't block the loop.
        vault_task = asyncio.to_thread(vault_grep, vault, kw)
        web, vault_hits = await asyncio.gather(web_task, vault_task, return_exceptions=True)
    finally:
        if owns_client:
            await client.aclose()

    if isinstance(web, Exception):
        _LOG.warning("Brave search failed for %r: %s", query_str, web)
        web_hits: list[WebHit] = []
    else:
        web_hits = web
    if isinstance(vault_hits, Exception):
        _LOG.warning("Vault grep failed for %r: %s", query_str, vault_hits)
        vault_hits_list: list[VaultHit] = []
    else:
        vault_hits_list = vault_hits

    inputs = RetrievalInputs(web_hits=web_hits, vault_hits=vault_hits_list)

    parsed, usage = await run_structured(
        prompt=_format_inputs(item, inputs),
        system_prompt=SYSTEM_PROMPT,
        model=budget.model_for("retriever"),
        max_turns=1,
    )
    budget.record_usage(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        turns=max(1, usage.num_turns),
    )
    return _parse_output(parsed), inputs
