# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

`mindgarden-nightshift` is an autonomous overnight PKM agent. It reads the last 3–5 daily notes from a Mindgarden/Obsidian vault, researches open questions and TODOs with a two-turn LLM pipeline (Haiku retriever → Sonnet synthesizer), writes source + atomic notes into the vault, and prepares the next workday's daily note with a linked **Research Digest** section. Deployed as a Windows Task Scheduler job (Sun–Thu 02:00); developed on macOS.

## Common commands

```bash
uv sync --extra dev                                       # install deps (Python 3.12)
uv run pytest                                             # all 44 tests (no network, ~1s)
uv run pytest -k reader                                   # focused test run
uv run pytest tests/test_daily_writer.py::test_name       # single test
uv run python -m mindgarden_nightshift --dry-run --limit 1  # end-to-end dry run
uv run python -m mindgarden_nightshift --help             # full CLI flags
```

Dry-run output lands in `~/Library/Application Support/mindgarden-nightshift/dryrun/<timestamp>/` on macOS (or `%LOCALAPPDATA%\mindgarden-nightshift\dryrun\` on Windows) — it builds a synthetic vault skeleton and writes there instead of touching the real vault. Structured JSONL logs are written to `<state_dir>/logs/YYYY-MM-DD.jsonl`; each LLM call records input/output tokens, turns, and budget state.

Tests require no API keys — `run_structured` in `sdk.py` is the only LLM surface and is mocked in test modules (`test_synthesizer.py`, etc). Fixtures in `tests/fixtures/daily_2026-04-*.md` are sanitized synthetic daily notes modeled on the real template; update them only when the daily-note template itself changes.

## Architecture

The pipeline is a linear 5-phase orchestrator in `src/mindgarden_nightshift/__main__.py`:

1. **preflight** — vault exists, `claude` CLI reachable, `BRAVE_API_KEY` set, state loaded
2. **extract** — Sonnet reads the last N daily notes → JSON array of research items (`extractor.py`)
3. **per-item loop** — `retriever.py` runs Brave web search + vault grep in Python, then Haiku summarizes into structured evidence; `synthesizer.py` turns evidence into a `SynthesizedNote`; `note_writer.py` renders frontmatter + body and writes atomically
4. **tomorrow** — `daily_writer.py` builds tomorrow's daily note (carried-over TODOs + Research Digest grouped by collection)
5. **finalize** — persist `state.json`, log totals, BurntToast (Windows only)

Two key design choices flow through every module:

**Two LLM turns per item, not a tool loop.** `sdk.run_structured` shells out to `claude -p --output-format json --tools ""` via `asyncio.create_subprocess_exec`; with `--tools ""` there is no tool loop, so each call is effectively one-shot. Python does the expensive work (Brave HTTP, `Path.rglob` vault grep). This is what makes the 600k-token budget fit ~12 items.

**Budget-driven model selection, not configuration.** `BudgetTracker` in `budget.py` is the single source of truth for which model runs next. Call `budget.model_for("extractor" | "retriever" | "synthesizer")` — retriever is always Haiku, extractor always Sonnet, synthesizer starts on Sonnet and irreversibly downgrades to Haiku once either token or turn usage crosses `soft_pct` (0.80). `hard_exhausted()` (1.0) aborts further work and defers remaining items.

### Side Projects is excluded in three places

This is a load-bearing user requirement — if you touch any of these, preserve the exclusion:

1. `daily_reader.py` — parser drops anything under `## Side Projects` (H2 EXCLUDED_SECTIONS set)
2. `extractor.py` — system prompt forbids it as a `suggested_collection`
3. `note_writer.py` — `_ensure_collection_ok` raises `SideProjectsLeak` on write

`ACTIVE_COLLECTIONS` in `config.py` is the allowlist. Synthesizer output is validated against it before any file write.

### Idempotency and atomic writes

- Every item gets a stable `item_hash(kind, title, source_date)` (sha256). Completed hashes persist in `state.json`; `__main__._run` filters them out, so re-running the same night is a no-op for work already done.
- All file writes go through `vault.atomic_write_text` (tmp + `os.replace`). Obsidian Sync never sees partial files. `note_writer.write_note` compares sha256 before overwriting and skips identical content; existing atomic notes are never clobbered (the vault tends to accumulate richer versions over time).
- Tomorrow's note has special merge behavior: if it already exists with a `## Research Digest` block, the block is replaced in-place; otherwise the digest is appended.

### Daily-note layout contract

The vault uses `Calendar/Days/YYYY/YYYY-MM-DD.md` with H2 `## Today` → H3 `Top Priority | Other Tasks | Low Priority` → `---` → H3 `Low Priority` → `---` → H2 `## Side Projects`. Sections may open with `> Carried over from [[YYYY-MM-DD]]`. Bullets use `- [ ]` / `- [x]` at varying indentation; top-level open bullets (indent == "") are the unit of research — sub-bullets are preserved as context via `TodoBullet.raw_lines` but not surfaced individually.

Source notes land at `Atlas/Sources/Notes/<Collection>/<topic slug> — Research <date>.md`. Atomic notes land at `Atlas/Dots/{Things|Statements|Questions|Quotes|People}/<slug>.md`. Body must never start with `# H1` — the filename is the title in Obsidian.

### Carry-over modes

Default is **minimal**: today's note is never mutated; open bullets are copied into tomorrow with a carried-from blockquote. `--faithful-carryover` mirrors the `daily-note` skill and rewrites today's `- [ ]` to `- ➡️ … carried over to [[tomorrow]]`. Autonomous runs should always use minimal to stay safe during Obsidian Sync races.

## Platform notes

Code runs on both macOS (dev) and Windows (deploy). `config.py` branches on `sys.platform` for default paths; `_notify_toast` in `__main__.py` is a no-op off Windows. The PowerShell scripts (`scripts/run_nightly.ps1`, `install_task.ps1`, `dry_run.ps1`) are Windows-only — they read the Brave secret from Credential Manager (`mindgarden-nightshift:brave`) and feed it to `uv run` as an env var. We invoke `claude -p` directly via subprocess; on a Max subscription with `claude login` your subscription pays. No `ANTHROPIC_API_KEY` is read. The Task Scheduler principal must have completed `claude login` under its own Windows user profile — OAuth tokens are per-user. The CLI binary can be pinned via `MINDGARDEN_CLAUDE_BIN` if `PATH` is thin under the task principal.

## Models and budget

Defaults in `config.py`: `MODEL_SONNET="claude-sonnet-4-6"`, `MODEL_HAIKU="claude-haiku-4-5-20251001"`. Rough per-item budget: ~50k tokens (10–20k extract + 5–15k retrieve + 15–30k synth), so 12 items ≈ 600k. If you see Haiku downgrades in week-one logs, lower `NIGHTSHIFT_MAX_ITEMS` or raise `NIGHTSHIFT_MAX_TOKENS` — don't touch `soft_pct` lightly.

## Exit codes

`0` ok, `1` partial (some items deferred or tomorrow-write failed), `2` preflight-fail (missing env, vault, or API key), `3` unexpected. Task Scheduler history surfaces these; `run_nightly.ps1` tails stderr on non-zero exit.
