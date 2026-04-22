"""Orchestrator — ``python -m mindgarden_nightshift``.

Runs the full Phase 1–5 pipeline end-to-end. Supports ``--dry-run`` (writes
to a scratch dir), ``--limit N`` (cap items processed), and
``--faithful-carryover`` (mutate today's note; default is minimal).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv

from .budget import BudgetTracker
from .config import Config
from .daily_reader import detect_followups, parse_daily_note
from .daily_writer import DeferredEntry, DigestEntry, DigestSummary, write_tomorrow_note
from .errors import BudgetExhausted, NightshiftError, PreflightError, SchemaValidationError
from .extractor import extract_items, items_from_followups
from .logging_setup import log_event, setup_logger, write_failure
from .note_writer import write_note
from .retriever import retrieve
from .state import State, load_state, save_state
from .synthesizer import synthesize
from .vault import daily_note_path, previous_daily_dates, today_local

EXIT_OK = 0
EXIT_PARTIAL = 1
EXIT_PREFLIGHT_FAIL = 2
EXIT_UNEXPECTED = 3


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="mindgarden-nightshift",
        description="Autonomous weeknight PKM research agent.",
    )
    p.add_argument("--dry-run", action="store_true", help="Write to scratch dir, never touch the vault.")
    p.add_argument("--limit", type=int, default=None, help="Max items to process (overrides NIGHTSHIFT_MAX_ITEMS).")
    p.add_argument("--faithful-carryover", action="store_true", help="Mirror the daily-note skill's mutation of today's note.")
    p.add_argument("--lookback-days", type=int, default=3, help="How many prior daily notes to read (default 3).")
    p.add_argument(
        "--target",
        type=str,
        default=None,
        help="Override target-note date (ISO). Default: today (run fires at 02:00 = already 'today').",
    )
    p.add_argument(
        "--no-auto-carryover",
        action="store_true",
        help="Don't shell out to `claude -p \"carry-over note\"` if today's note is missing.",
    )
    p.add_argument("--verbose", "-v", action="store_true")
    return p.parse_args(argv)


async def _preflight_claude_cli() -> str:
    """Ensure the ``claude`` CLI is reachable. Returns its version string."""
    from .sdk import CLAUDE_BIN

    try:
        proc = await asyncio.create_subprocess_exec(
            CLAUDE_BIN,
            "--version",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as e:
        raise PreflightError(
            f"Claude CLI not found at {CLAUDE_BIN!r}. "
            "Install Claude Code and run `claude login`."
        ) from e
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise PreflightError(
            f"Claude CLI preflight failed (exit {proc.returncode}): "
            f"{stderr.decode('utf-8', 'replace')[:200]}"
        )
    return stdout.decode("utf-8", "replace").strip()


def _preflight(cfg: Config, logger: logging.Logger) -> None:
    if not cfg.vault.exists():
        raise PreflightError(f"Vault not found: {cfg.vault}")
    daily_root = cfg.vault / cfg.daily_subdir
    if not daily_root.exists():
        raise PreflightError(f"Vault missing daily-note dir: {daily_root}")
    if not cfg.brave_api_key:
        raise PreflightError("BRAVE_API_KEY is required.")
    claude_version = asyncio.run(_preflight_claude_cli())
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    cfg.logs_dir.mkdir(parents=True, exist_ok=True)
    cfg.failures_dir.mkdir(parents=True, exist_ok=True)
    log_event(
        logger,
        "preflight.ok",
        vault=str(cfg.vault),
        state_dir=str(cfg.state_dir),
        claude_cli=claude_version,
    )


def _resolve_targets(cfg: Config, args: argparse.Namespace, state: State, logger: logging.Logger):
    target = (
        datetime.fromisoformat(args.target).date()
        if args.target
        else today_local()
    )

    lookback = args.lookback_days
    hours_since = state.hours_since_last_run()
    if hours_since is not None and hours_since > 72:
        lookback = max(lookback, 5)
        log_event(
            logger,
            "lookback.widened",
            reason="more_than_72h_since_last_run",
            hours_since=round(hours_since, 1),
            lookback=lookback,
        )

    prev_dates = previous_daily_dates(
        cfg.vault,
        reference=target,
        count=lookback,
        subdir=cfg.daily_subdir,
        year_subdirs=cfg.daily_year_subdirs,
    )
    if not prev_dates:
        raise PreflightError(
            f"No daily notes found in the last 30 days before {target.isoformat()}."
        )
    prev_paths = [
        daily_note_path(
            cfg.vault, d, subdir=cfg.daily_subdir, year_subdirs=cfg.daily_year_subdirs
        )
        for d in prev_dates
    ]
    return target, prev_paths


async def _ensure_target_note(
    cfg: Config,
    target,
    logger: logging.Logger,
    *,
    timeout_seconds: int = 300,
) -> None:
    """If the target daily note is missing, invoke ``claude -p "carry-over note"``
    so the ``/daily-note`` skill creates it. Raises :class:`PreflightError` if the
    note is still missing after the subprocess returns."""
    from .sdk import CLAUDE_BIN

    target_path = daily_note_path(
        cfg.vault,
        target,
        subdir=cfg.daily_subdir,
        year_subdirs=cfg.daily_year_subdirs,
    )
    if target_path.exists():
        return
    log_event(
        logger,
        "carryover.invoking",
        target=target.isoformat(),
        target_path=str(target_path),
    )
    try:
        proc = await asyncio.create_subprocess_exec(
            CLAUDE_BIN,
            "-p",
            "carry-over note",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
    except asyncio.TimeoutError as e:
        raise PreflightError(
            f"Auto carry-over timed out after {timeout_seconds}s; target note still missing."
        ) from e
    except FileNotFoundError as e:
        raise PreflightError(
            f"Claude CLI not found at {CLAUDE_BIN!r} for carry-over invocation."
        ) from e
    log_event(
        logger,
        "carryover.done",
        exit_code=proc.returncode,
        stdout_tail=stdout.decode("utf-8", "replace")[-400:],
        stderr_tail=stderr.decode("utf-8", "replace")[-400:],
    )
    if not target_path.exists():
        raise PreflightError(
            f"Auto carry-over ran (exit {proc.returncode}) but target note still missing: {target_path}"
        )


async def _run(cfg: Config, args: argparse.Namespace, logger: logging.Logger) -> int:
    state = load_state(cfg.state_file)
    target, prev_paths = _resolve_targets(cfg, args, state, logger)
    log_event(
        logger,
        "run.start",
        target=target.isoformat(),
        prev_notes=[str(p) for p in prev_paths],
        dry_run=args.dry_run,
    )
    run_rec = state.start_run(run_date=datetime.now().strftime("%Y-%m-%d"))

    # Auto carry-over: in the real vault (not dry-run), make sure today's
    # daily note exists before we mine from it. Skip in dry-run (scratch vault)
    # and when the user opts out.
    if not args.dry_run and not args.no_auto_carryover:
        try:
            await _ensure_target_note(cfg, target, logger)
        except PreflightError as e:
            log_event(logger, "carryover.failed", error=str(e))
            raise

    # "today" here = most recent existing daily note (yesterday's, since we
    # append the digest to `target` which is today itself). Used as the
    # carry-over source for `write_tomorrow_note`'s template rendering when
    # the target note doesn't already exist.
    today_path = prev_paths[0]
    today_parsed = parse_daily_note(today_path)
    dailies = [parse_daily_note(p) for p in prev_paths]

    budget = BudgetTracker(
        max_tokens=cfg.max_tokens,
        max_turns=cfg.max_turns,
        soft_pct=cfg.soft_pct,
        model_sonnet=cfg.model_sonnet,
        model_haiku=cfg.model_haiku,
    )

    # Resolve output root (dry-run goes to a scratch dir)
    if args.dry_run:
        scratch = cfg.dryrun_dir / datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
        scratch.mkdir(parents=True, exist_ok=True)
        output_vault = scratch
        # Seed the scratch vault skeleton
        for sub in (
            cfg.daily_subdir,
            "Atlas/Sources/Notes",
            "Atlas/Dots/Things",
            "Atlas/Dots/Statements",
            "Atlas/Dots/Questions",
            "Atlas/Dots/Quotes",
            "Atlas/Dots/People",
        ):
            (scratch / sub).mkdir(parents=True, exist_ok=True)
        log_event(logger, "dryrun.scratch_dir", path=str(scratch))
    else:
        output_vault = cfg.vault

    # Phase 2 — Extract fresh items (Research Queue) + build followup items
    try:
        fresh_items, pool = await extract_items(dailies, budget=budget)
    except Exception as e:  # noqa: BLE001
        log_event(logger, "extract.failed", error=str(e), error_type=type(e).__name__)
        state.finalize_run(run_rec, outcome="failed")
        save_state(state, cfg.state_file)
        _notify_toast(cfg, "nightshift failed", f"Extract phase: {e}", level="error")
        return EXIT_UNEXPECTED

    # Followups: bypass LLM; construct from detected FollowupBullets + on-disk
    # prior source notes. Dedup by parent link across all scanned dailies.
    seen_links: set[str] = set()
    followup_bullets = []
    for parsed_d in dailies:
        for fb in detect_followups(parsed_d):
            if fb.parent_link in seen_links:
                continue
            seen_links.add(fb.parent_link)
            followup_bullets.append(fb)
    followup_items = items_from_followups(followup_bullets, vault=cfg.vault)

    items = fresh_items + followup_items

    log_event(
        logger,
        "extract.ok",
        fresh=len(fresh_items),
        followup=len(followup_items),
        candidate_pool=len(pool),
        **budget.snapshot(),
    )

    # Cap by limit/max_items, skip already-completed hashes.
    hard_limit = args.limit if args.limit is not None else cfg.max_items
    items_to_run = [
        i for i in items if i.normalized_hash not in state.completed_normalized_hashes
    ][:hard_limit]
    skipped_done = [
        i for i in items if i.normalized_hash in state.completed_normalized_hashes
    ]
    if skipped_done:
        log_event(logger, "items.skipped_completed", count=len(skipped_done))

    # Phase 3 — process each item
    digest: list[DigestEntry] = []
    deferred: list[DeferredEntry] = []
    written_counts = {"source": 0, "atomic": 0, "skipped": 0}

    async with httpx.AsyncClient() as http:
        for idx, item in enumerate(items_to_run, 1):
            if budget.hard_exhausted():
                deferred.append(DeferredEntry(title=item.title, source_date=item.source_date))
                log_event(logger, "item.deferred_budget", title=item.title, hash=item.hash)
                continue
            log_event(
                logger,
                "item.start",
                idx=idx,
                total=len(items_to_run),
                title=item.title,
                collection=item.suggested_collection,
                **budget.snapshot(),
            )
            phase = "retriever"
            try:
                evidence, inputs = await retrieve(
                    item,
                    vault=cfg.vault,
                    brave_api_key=cfg.brave_api_key,
                    budget=budget,
                    http_client=http,
                )
                log_event(
                    logger,
                    "item.retrieved",
                    title=item.title,
                    web_hits=len(inputs.web_hits),
                    vault_hits=len(inputs.vault_hits),
                    findings=len(evidence.key_findings),
                )
                phase = "synthesizer"
                note = await synthesize(item, evidence, budget=budget)
                phase = "writer"
                is_followup = item.kind == "followup"
                written = write_note(
                    output_vault, note, created=target, is_followup=is_followup
                )
                written_counts["source"] += 0 if written.source in written.skipped_existing else 1
                written_counts["atomic"] += len(written.atomics)
                written_counts["skipped"] += len(written.skipped_existing)
                digest.append(
                    DigestEntry(
                        title=note.topic,
                        note_link=written.source.stem,
                        collection=note.collection,
                        source_date=item.source_date,
                        source_section=item.source_section,
                        topic=item.topic or note.topic,
                        is_followup=is_followup,
                    )
                )
                if not args.dry_run:
                    state.mark_completed(item.normalized_hash)
                log_event(logger, "item.ok", title=item.title, note=str(written.source))
            except BudgetExhausted:
                deferred.append(DeferredEntry(title=item.title, source_date=item.source_date))
                log_event(logger, "item.deferred_budget", title=item.title, hash=item.hash)
            except Exception as e:  # noqa: BLE001
                log_event(
                    logger,
                    "item.failed",
                    title=item.title,
                    error=str(e),
                    error_type=type(e).__name__,
                    phase=phase,
                )
                deferred.append(DeferredEntry(title=item.title, source_date=item.source_date))
                _record_failure(cfg, item=item, phase=phase, exc=e)

    # Remaining un-run items beyond hard_limit: mark deferred for visibility
    for leftover in items[hard_limit:]:
        if leftover.normalized_hash not in state.completed_normalized_hashes:
            deferred.append(DeferredEntry(title=leftover.title, source_date=leftover.source_date))

    # Phase 4 — build tomorrow's note
    summary = DigestSummary(
        tokens_used=budget.total_tokens,
        tokens_budget=budget.max_tokens,
        turns_used=budget.turns,
        turns_budget=budget.max_turns,
        downgraded=budget.downgraded,
        generated_at=datetime.now(timezone.utc).isoformat(timespec="minutes"),
    )
    dest = None
    if args.dry_run:
        dest = daily_note_path(
            output_vault,
            target,
            subdir=cfg.daily_subdir,
            year_subdirs=cfg.daily_year_subdirs,
        )
        dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        target_path = write_tomorrow_note(
            vault=output_vault,
            today=today_parsed,
            tomorrow=target,
            digest=digest,
            deferred=deferred,
            summary=summary,
            destination_override=dest,
            daily_subdir=cfg.daily_subdir,
            daily_year_subdirs=cfg.daily_year_subdirs,
        )
        log_event(logger, "target.written", path=str(target_path))
    except Exception as e:  # noqa: BLE001
        log_event(logger, "target.failed", error=str(e))
        state.finalize_run(run_rec, outcome="partial")
        save_state(state, cfg.state_file)
        return EXIT_PARTIAL

    # Phase 5 — finalize
    run_rec.items_written = written_counts["source"]
    run_rec.items_deferred = len(deferred)
    run_rec.tokens_input = budget.input_tokens
    run_rec.tokens_output = budget.output_tokens
    run_rec.turns = budget.turns
    run_rec.downgraded = budget.downgraded
    outcome = "ok" if not deferred and items_to_run else "partial" if deferred else "ok"
    state.finalize_run(run_rec, outcome=outcome)
    if not args.dry_run:
        save_state(state, cfg.state_file)

    log_event(
        logger,
        "run.done",
        outcome=outcome,
        written=written_counts,
        digest=len(digest),
        deferred=len(deferred),
        **budget.snapshot(),
    )
    _notify_toast(
        cfg,
        title=f"nightshift {outcome}",
        body=f"{len(digest)} notes / {len(deferred)} deferred / {budget.total_tokens:,} tokens",
        level="info" if outcome == "ok" else "warn",
    )
    return EXIT_OK if outcome == "ok" else EXIT_PARTIAL


def _record_failure(cfg: Config, *, item, phase: str, exc: BaseException) -> None:
    """Append a rich failure row to ``<state_dir>/failures/YYYY-MM-DD.jsonl``.

    Pulls optional context (raw_result, stop_reason, prompt_len, model) off
    :class:`SchemaValidationError`. For other exception types we only have
    type + message. Best-effort; never raises.
    """
    fields = {
        "title": item.title,
        "hash": item.hash,
        "source_date": item.source_date,
        "source_section": item.source_section,
        "collection": item.suggested_collection,
        "phase": phase,
        "error_type": type(exc).__name__,
        "error_msg": str(exc)[:2000],
    }
    if isinstance(exc, SchemaValidationError):
        fields["raw_result"] = exc.raw_result
        fields["stop_reason"] = exc.stop_reason
        fields["prompt_len"] = exc.prompt_len
        fields["model"] = exc.model
    write_failure(cfg.failures_dir, **fields)


def _notify_toast(cfg: Config, title: str, body: str, *, level: str) -> None:
    """Best-effort Windows toast via BurntToast. No-op elsewhere."""
    if sys.platform != "win32":
        return
    import subprocess

    ps = (
        "Import-Module BurntToast -ErrorAction SilentlyContinue; "
        f"New-BurntToastNotification -Text @('{title}', '{body}')"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            check=False,
            timeout=10,
            capture_output=True,
        )
    except Exception:  # noqa: BLE001
        pass


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    load_dotenv()
    try:
        cfg = Config.load(require_secrets=True)
    except RuntimeError as e:
        print(f"[preflight-fail] {e}", file=sys.stderr)
        return EXIT_PREFLIGHT_FAIL
    logger = setup_logger(cfg.logs_dir)
    if args.verbose:
        logger.setLevel(logging.DEBUG)

    try:
        _preflight(cfg, logger)
    except PreflightError as e:
        log_event(logger, "preflight.fail", error=str(e))
        _notify_toast(cfg, "nightshift preflight fail", str(e), level="error")
        return EXIT_PREFLIGHT_FAIL

    try:
        return asyncio.run(_run(cfg, args, logger))
    except NightshiftError as e:
        log_event(logger, "run.error", error=str(e), error_type=type(e).__name__)
        return EXIT_UNEXPECTED
    except KeyboardInterrupt:
        log_event(logger, "run.interrupted")
        return EXIT_PARTIAL


if __name__ == "__main__":
    sys.exit(main())
