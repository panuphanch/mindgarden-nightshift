# mindgarden-nightshift

Autonomous weeknight agent that mines a Mindgarden/Obsidian vault for open
questions and unresolved TODOs, researches each with a Haiku retriever + Sonnet
synthesizer, and prepares the next workday's daily note with a linked **Research
Digest** section — all while asleep.

- Runs **Sun–Thu at 02:00 local** on Windows via Task Scheduler. Friday /
  Saturday nights are skipped (nothing to prepare for).
- **Hard-capped** at 600k tokens OR 40 LLM turns; downgrades Sonnet →
  Haiku at 80% of either. Defers overflow to the next night.
- **Side Projects** items are excluded in three places (parser, extractor
  prompt, writer assertion).
- Fully **idempotent** — re-running the same night skips items already written.
- **Dry-run** mode writes to a scratch dir instead of the vault.

---

## Architecture

```
Task Scheduler (Sun–Thu 02:00)
  └─ scripts\run_nightly.ps1                    (loads BRAVE_API_KEY from Credential Manager)
      └─ uv run python -m mindgarden_nightshift
          1. preflight   — vault present, `claude` CLI reachable, BRAVE_API_KEY set
          2. extract     — Sonnet reads last 3–5 daily notes → JSON of items worth research
          3. per item    — Python (Brave + vault grep) → Haiku (evidence) → Sonnet (note)
                           └─ write source note + atomic notes, mark hash completed
          4. tomorrow    — render Calendar/Days/YYYY/YYYY-MM-DD.md with carried TODOs + digest
          5. finalize    — persist state, log totals, BurntToast
```

**Two LLM turns per item** (Haiku retriever + Sonnet synthesizer) — Python does
the expensive search/grep work so turns stay low and the budget actually fits.

---

## Install (Windows laptop)

### 1. Clone

```powershell
git clone <your-repo-url> $env:USERPROFILE\Projects\mindgarden-nightshift
cd $env:USERPROFILE\Projects\mindgarden-nightshift
```

### 2. Python + deps

Install `uv` once (if not already):

```powershell
winget install --id=astral-sh.uv -e
```

Then sync:

```powershell
uv sync --extra dev
```

This installs Python 3.12 and all dependencies into `.venv`.

### 3. Claude CLI auth

`mindgarden-nightshift` shells out to `claude -p` directly — no Anthropic API
key involved. Install Claude Code (https://claude.ai/download) and run:

```powershell
claude login
```

…under the **same Windows user** the scheduled task will run as. OAuth tokens
are stored per-profile; Task Scheduler won't pick up a login from a different
account. On a Max subscription your subscription foots the bill.

### 4. Brave secret (Credential Manager)

```powershell
Install-Module CredentialManager -Scope CurrentUser
New-StoredCredential -Target 'mindgarden-nightshift:brave' -UserName 'nightshift' `
    -Password '<your-brave-api-key>' -Persist LocalMachine | Out-Null
```

`BRAVE_API_KEY` is always direct-HTTP; free tier works fine.

### 5. Dry-run once

```powershell
.\scripts\dry_run.ps1 -Limit 2
```

Look at the opened Explorer window — you should see a synthetic vault with
`Calendar/Days/YYYY/<tomorrow>.md`, one or two research notes under
`Atlas/Sources/Notes/<Collection>/`, and maybe a couple of atomic notes
under `Atlas/Dots/`.

### 6. Register the Task Scheduler job

```powershell
.\scripts\install_task.ps1
```

Confirms with something like: `[install_task] registered 'mindgarden-nightshift'`.

Verify:

```powershell
schtasks /query /tn mindgarden-nightshift /fo list /v
schtasks /run /tn mindgarden-nightshift   # trigger once manually
```

---

## Install (macOS dev loop)

```bash
cd ~/Projects/mindgarden-nightshift
uv sync --extra dev
cp .env.example .env && $EDITOR .env     # fill BRAVE_API_KEY
uv run pytest                             # 40 tests should pass
uv run python -m mindgarden_nightshift --dry-run --limit 1
```

Dry-run output: `~/Library/Application Support/mindgarden-nightshift/dryrun/<timestamp>/`.

---

## Configuration

All via environment variables. Defaults in parentheses.

| Var                    | Default (Windows)                                 | Purpose                       |
|------------------------|---------------------------------------------------|-------------------------------|
| `MINDGARDEN_VAULT`     | `%USERPROFILE%\Documents\mindgarden`              | Vault root                    |
| `ANTHROPIC_API_KEY`    | *(required)*                                      | Claude auth                   |
| `BRAVE_API_KEY`        | *(required)*                                      | Brave Search HTTP             |
| `NIGHTSHIFT_STATE_DIR` | `%LOCALAPPDATA%\mindgarden-nightshift`            | state.json + logs + dryrun    |
| `NIGHTSHIFT_MAX_TOKENS`| `600000`                                          | Hard budget                   |
| `NIGHTSHIFT_MAX_TURNS` | `40`                                              | Hard budget                   |
| `NIGHTSHIFT_SOFT_PCT`  | `0.80`                                            | Haiku downgrade threshold     |
| `NIGHTSHIFT_MAX_ITEMS` | `12`                                              | Max items/night (budget wins) |
| `MODEL_SONNET`         | `claude-sonnet-4-6`                               | Extractor + default synth     |
| `MODEL_HAIKU`          | `claude-haiku-4-5-20251001`                       | Retriever + downgrade target  |

---

## CLI flags

```
uv run python -m mindgarden_nightshift [flags]

  --dry-run               Write to scratch dir, never touch the vault
  --limit N               Cap items processed this run
  --faithful-carryover    Also rewrite today's `- [ ]` to `- ➡️ carried over to [[tomorrow]]`
                          (default = minimal, today's note stays untouched)
  --lookback-days N       How many prior daily notes to read (default 3; auto-widens to 5 if >72h gap)
  --tomorrow YYYY-MM-DD   Override target date (default = today+1)
  -v, --verbose           DEBUG-level logging
```

---

## Tuning the budget

Watch `%LOCALAPPDATA%\mindgarden-nightshift\logs\YYYY-MM-DD.jsonl` — each LLM
call logs a record. The `run.done` line at the end shows totals. Rough
guidance from the plan:

- 1 extract turn  ≈ 10–20k input, 1–3k output
- 1 retrieve turn ≈ 5–15k input, 1–2k output (Haiku)
- 1 synth turn    ≈ 15–30k input, 1–3k output (Sonnet)
- **~50k tokens per item**, so 12 items ≈ 600k — exactly on budget

If you routinely see Haiku downgrades in week-one logs, either shrink
`NIGHTSHIFT_MAX_ITEMS` or raise `NIGHTSHIFT_MAX_TOKENS`.

---

## Troubleshooting

| Symptom                                  | Check                                                                       |
|------------------------------------------|-----------------------------------------------------------------------------|
| Exit code 2 (preflight-fail)             | Missing env var or vault path; the Credential Manager call failed          |
| "No daily notes found" in logs           | Your sync hasn't caught up yet — re-run after Obsidian Sync completes      |
| Tomorrow's note exists but no digest     | Extractor returned empty; widen `--lookback-days`                          |
| Every synth call downgrades immediately  | Turn budget probably too tight for item count — lower `NIGHTSHIFT_MAX_ITEMS` |
| "Credential 'mindgarden-nightshift:...' not found" | Rerun the `New-StoredCredential` step from install                |
| Task runs but no notes appear            | Check the run-log path printed in Task Scheduler's history; exit code + stderr |
| Items repeatedly failing                 | Inspect `<state_dir>/failures/YYYY-MM-DD.jsonl` — one rich row per failure with `raw_result`, `stop_reason`, `phase`, `model` |

### Failure log

Every `item.failed` writes a row to `<state_dir>/failures/YYYY-MM-DD.jsonl`
alongside the operational log. Fields: `ts`, `title`, `hash`, `phase`
(`retriever` | `synthesizer` | `writer`), `error_type`, `error_msg`, plus
— when the failure came from Claude's JSON output — `raw_result` (first
8000 chars), `stop_reason`, `prompt_len`, `model`. Review this file
periodically; new recurring patterns should be added as scenarios in
`tests/fake_claude.py` and the pipeline hardened accordingly.

### Future work: split-body synthesis

The current fix for `max_tokens` truncation is a tighter prompt (400–700
words) plus a truncation-aware repair pass that asks for a shorter
rewrite. If truncation keeps showing up in the failure log after a few
real runs, the next step is to split synthesis into two calls — one for
What / Why / Key Findings / How, one for Landscape / Connected / Sources
— and concatenate. This doubles the turn budget per item but removes the
single-call output ceiling entirely. Do not implement pre-emptively.

---

## Safety rails

1. **Side Projects is excluded** three ways: parser drops the H2 block,
   extractor system prompt forbids it, writer asserts on the frontmatter.
2. **No mutation of today's note** in default carry-over mode.
3. **Atomic writes only** — `*.tmp` + `os.replace`. Obsidian Sync never
   sees a partially-written file.
4. **Idempotent** — completed-item hashes in `state.json`. A crash or
   manual re-run won't duplicate notes.
5. **Never clobbers** an existing research note or atomic note with the
   same filename.
6. **Budget hard cap** — the pipeline refuses to exceed 600k tokens / 40 turns.

---

## Development

```bash
uv run pytest                                 # full suite, no network, ~15s
uv run pytest tests/test_failure_matrix.py -v # LLM failure scenarios
uv run pytest -k reader                       # focused run
```

Golden-file fixtures for the parser live in `tests/fixtures/daily_2026-04-*.md`
— real daily notes copied from the vault. Update them only when the daily-note
template itself changes.

`tests/fake_claude.py` is a headless simulator of the `claude -p` CLI used
by `tests/test_failure_matrix.py` to exercise every known LLM failure
class (unescaped quotes, max_tokens truncation, refusals, raw newlines,
trailing commas, empty results, is_error payloads, rate limits). Add new
scenarios here whenever the production failure log surfaces a new class.

---

## Layout

```
src/mindgarden_nightshift/
  __main__.py       # argparse CLI + Phase 1–5 orchestrator
  config.py         # env vars, paths, collection allowlist
  state.py          # state.json load/save + RunRecord history
  vault.py          # path helpers + atomic write + slugify
  daily_reader.py   # parse daily note → sections → TodoBullet tree
  daily_writer.py   # render tomorrow's note + Research Digest
  note_writer.py    # frontmatter + body → disk (with Side Projects guardrail)
  extractor.py      # Sonnet: daily notes → structured research items
  retriever.py      # Python: Brave + vault grep → Haiku summary
  synthesizer.py    # Sonnet/Haiku: item + evidence → note JSON
  sdk.py            # thin `claude -p` subprocess wrapper + JSON extraction
  budget.py         # token/turn tracker + downgrade logic
  logging_setup.py  # JSONL structured logger
  errors.py         # exception hierarchy + retry decorator

scripts/   run_nightly.ps1, install_task.ps1, uninstall_task.ps1, dry_run.ps1
deploy/    mindgarden-nightshift.task.xml
tests/     44 passing tests + real daily-note fixtures
```
