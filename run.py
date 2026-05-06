#!/usr/bin/env python3
"""
run.py — Main pipeline orchestrator.

Usage:
    # Run full pipeline (fetch → analyze → store)
    uv run python run.py

    # Dry run (no storage)
    uv run python run.py --dry-run

    # Only specific channel
    uv run python run.py --channel ECKrown

    # Export results to JSON after run
    uv run python run.py --export
"""

import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from analyze_transcript import analyze_all_videos
from config import ConfigError, format_redacted_config, load_config
from fetch_videos import (
    fetch_sync_videos,
    fetch_sync_videos_for_channel,
    get_fetch_outcomes,
    get_sync_outcomes,
    reset_fetch_outcomes,
    reset_sync_outcomes,
)
from market_filter import apply_market_filter
from schema import SetupStatus
from storage import (
    expire_old_setups,
    get_stats,
    get_video_ledger_collection,
    mark_extraction_completed,
    reconcile_video_ledger_from_setups,
    skip_out_of_scope_pending_setups,
    store_results,
)


def setup_logging(level: str | None = "INFO"):
    if level is None:
        level = "INFO"
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def export_to_json(results, output_path: str):
    """Write all extracted setups to a JSON file."""
    all_setups = []
    for result in results:
        for setup in result.setups:
            d = setup.model_dump(mode="json")
            d["_video_title"] = result.video_title
            d["_channel"] = result.channel_title
            all_setups.append(d)

    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w") as f:
        json.dump(
            {
                "exported_at": datetime.utcnow().isoformat(),
                "total_setups": len(all_setups),
                "setups": all_setups,
            },
            f,
            indent=2,
            default=str,
        )

    print(f"\nExported {len(all_setups)} setups to {output_path}")


def run_pipeline(args, config: dict):
    run_id = getattr(args, "run_id", None) or uuid4().hex[:12]
    if getattr(args, "videos_per_channel", None):
        config = dict(config)
        config["fetch"] = dict(config.get("fetch", {}))
        config["fetch"]["videos_per_channel"] = int(args.videos_per_channel)

    extractor_config = config["llm"]["extractor"]
    judge_config = config["llm"]["judge"]
    print("\n" + "=" * 60)
    print("  TRADE SETUP EXTRACTION PIPELINE")
    print("=" * 60)
    print(f"  API:   {config['api']['youtube_base_url']}")
    print(f"  Extractor: {extractor_config['base_url']} ({extractor_config['model']})")
    print(f"  Judge:     {judge_config['base_url']} ({judge_config['model']})")
    print(f"  Limit: {config['fetch']['videos_per_channel']} videos per channel")
    print(f"  Run ID:    {run_id}")
    print("=" * 60 + "\n")

    reset_fetch_outcomes()
    reset_sync_outcomes()

    # ── Phase 0: Ledger reconciliation ───────────────────────────────────────
    try:
        rec = reconcile_video_ledger_from_setups(config)
        print(
            "[ Phase 0 ] Reconciled video ledger from setups: "
            f"{rec.get('videos_with_setups', 0)} videos with setups, "
            f"{rec.get('ledger_rows_updated', 0)} rows updated, "
            f"{rec.get('ledger_rows_inserted', 0)} rows inserted\n"
        )
    except Exception as exc:
        print(f"WARNING: Phase 0 ledger reconciliation failed: {exc}\n")

    # ── Phase 1: Fetch videos & transcripts ──────────────────────────────────
    print("[ Phase 1 ] Syncing videos and transcripts...")

    if args.channel:
        channels = [
            c
            for c in config["channels"]
            if c["handle"].lower() == args.channel.lower()
            or c["title"].lower() == args.channel.lower()
        ]
        if not channels:
            print(f"ERROR: Channel '{args.channel}' not found in config.")
            sys.exit(1)

        videos = []
        for ch in channels:
            videos.extend(
                fetch_sync_videos_for_channel(
                    config,
                    ch,
                    sync_new_only=getattr(args, "sync_new_only", True),
                    max_new_videos_per_channel=getattr(
                        args, "max_new_videos_per_channel", None
                    ),
                    include_transcript_retries=getattr(
                        args, "include_transcript_retries", False
                    ),
                    include_failed_analysis_retries=getattr(
                        args, "include_failed_analysis_retries", False
                    ),
                    sync_mode=getattr(args, "sync_mode", "recent"),
                    sync_max_videos=getattr(args, "sync_max_videos", None),
                    run_id=run_id,
                )
            )
    else:
        config_for_sync = dict(config)
        config_for_sync["sync"] = dict(config.get("sync", {}))
        config_for_sync["sync"]["mode"] = getattr(
            args, "sync_mode", config_for_sync["sync"].get("mode", "recent")
        )
        if getattr(args, "sync_max_videos", None) is not None:
            config_for_sync["sync"]["max_videos_per_channel"] = int(
                args.sync_max_videos
            )
        videos = fetch_sync_videos(
            config_for_sync,
            sync_new_only=getattr(args, "sync_new_only", True),
            include_transcript_retries=getattr(
                args, "include_transcript_retries", False
            ),
            include_failed_analysis_retries=getattr(
                args, "include_failed_analysis_retries", False
            ),
            max_new_videos_per_channel=getattr(
                args, "max_new_videos_per_channel", None
            ),
            run_id=run_id,
        )

    if not videos:
        print("No videos with transcripts found. Exiting.")
        sys.exit(0)

    fetch_outcomes = get_fetch_outcomes()
    sync_outcomes = get_sync_outcomes()
    print(f"  → {len(videos)} videos ready for analysis")
    print(
        f"  → fetch: {fetch_outcomes.get('transcript_ready', 0)} had transcript, "
        f"{fetch_outcomes.get('transcribed', 0)} transcribed on-demand, "
        f"{fetch_outcomes.get('transcription_failed', 0)} transcription failed, "
        f"{fetch_outcomes.get('no_transcript', 0)} no transcript\n"
    )
    print(
        f"  → sync: {sync_outcomes.get('channels_sync_ok', 0)} channels synced, "
        f"{sync_outcomes.get('channels_sync_failed', 0)} channels failed, "
        f"{sync_outcomes.get('videos_discovered', 0)} discovered, "
        f"{sync_outcomes.get('videos_known', 0)} known, "
        f"{sync_outcomes.get('videos_selected', 0)} selected "
        f"({sync_outcomes.get('videos_selected_new', 0)} new, {sync_outcomes.get('videos_retry_selected', 0)} retries), "
        f"{sync_outcomes.get('videos_transcript_ready_for_analysis', 0)} transcript-ready, "
        f"{sync_outcomes.get('videos_blocked_on_transcript', 0)} blocked on transcript\n"
    )

    # ── Phase 2: LLM analysis ─────────────────────────────────────────────────
    print("[ Phase 2 ] Analyzing transcripts with LLM...")
    results = analyze_all_videos(videos, config)

    total_setups = sum(len(r.setups) for r in results)
    actionable = sum(r.metrics.actionable_setup_count for r in results)
    print(f"  → {total_setups} setups extracted, {actionable} actionable\n")

    print("[ Phase 2.5 ] Filtering played-out/stale setups with market data...")
    try:
        market_counts = apply_market_filter(results, config)
        print(
            "  → "
            f"{market_counts['market_filtered_total']} setups filtered "
            f"({market_counts['market_filtered_hit_tp']} hit_tp, "
            f"{market_counts['market_filtered_invalidated']} invalidated, "
            f"{market_counts['market_filtered_expired']} expired, "
            f"{market_counts['market_filtered_entry_missed']} entry_missed), "
            f"{market_counts['market_filter_failures']} lookup failures\n"
        )
    except Exception as exc:
        print(f"WARNING: Phase 2.5 market filter failed: {exc}\n")

    if args.dry_run:
        print("[ DRY RUN ] Skipping storage and expiry.\n")
        _print_summary(results, config)
        if args.export:
            export_to_json(results, config["output"]["export_path"])
        return

    # ── Phase 3: Storage ──────────────────────────────────────────────────────
    print("[ Phase 3 ] Storing setups in MongoDB...")
    counts = store_results(results, config)
    print(
        f"  → inserted: {counts['inserted']}, updated: {counts['updated']}, errors: {counts['errors']}\n"
    )

    try:
        ledger = get_video_ledger_collection(config)
        for result in results:
            mark_extraction_completed(
                ledger, result.video_id, setup_count=len(result.setups), run_id=run_id
            )
    except Exception as exc:
        print(f"WARNING: Video ledger extraction update failed: {exc}\n")

    print("[ Phase 3.5 ] Enforcing trade scope...")
    try:
        scope_skipped = skip_out_of_scope_pending_setups(config)
        print(f"  → {scope_skipped} out-of-scope pending setups skipped\n")
    except Exception as exc:
        print(f"WARNING: Phase 3.5 trade scope enforcement failed: {exc}\n")

    # ── Phase 4: Expire old setups ────────────────────────────────────────────
    print("[ Phase 4 ] Expiring stale setups...")
    try:
        expired = expire_old_setups(config)
        print(f"  → {expired} setups expired\n")
    except Exception as exc:
        print(f"WARNING: Phase 4 stale-setup expiry failed: {exc}\n")

    # ── Summary ───────────────────────────────────────────────────────────────
    _print_summary(results, config)

    try:
        stats = get_stats(config)
        print("\nDatabase totals:")
        print(f"  Total setups: {stats['total']}")
        for status, count in stats["by_status"].items():
            print(f"  {status}: {count}")
    except Exception as exc:
        print(f"WARNING: Database stats retrieval failed: {exc}")

    if args.export:
        export_to_json(results, config["output"]["export_path"])

    print("\n Pipeline complete.\n")


def _print_summary(results, config: dict):
    from collections import Counter

    print("\n── Extraction Summary ──────────────────────────────────")
    min_confidence = config["extraction"].get("min_confidence", 2)
    require_entry = config["extraction"].get("require_entry", True)
    require_condition = config["extraction"].get("require_condition", True)

    all_issue_codes: Counter[str] = Counter()
    deterministic_drops = 0
    review_rejects = 0
    review_failures = 0
    paths: Counter[str] = Counter()

    for result in results:
        if result.metrics.extraction_path:
            paths[result.metrics.extraction_path] += 1

        for setup in result.setups:
            for issue in setup.quality_issues:
                code = getattr(issue, "code", None) or (
                    issue.get("code") if isinstance(issue, dict) else None
                )
                if code:
                    all_issue_codes[code] += 1
            verdict = getattr(setup, "judge_verdict", None)
            judge_verdict = (
                verdict.value if hasattr(verdict, "value") else str(verdict or "")
            )
            status = (
                setup.status.value
                if hasattr(setup.status, "value")
                else str(setup.status)
            )
            if status == SetupStatus.SKIPPED.value:
                if judge_verdict in ("reject",):
                    review_rejects += 1
                elif judge_verdict in ("unavailable", "review_unavailable"):
                    review_failures += 1
                else:
                    deterministic_drops += 1

    for result in results:
        if not result.setups:
            print(f"  [{result.channel_title}] {result.video_id}: no setups found")
            continue
        actionable = [
            s
            for s in result.setups
            if s.is_actionable(
                min_confidence=min_confidence,
                require_entry=require_entry,
                require_condition=require_condition,
            )
        ]
        print(f"  [{result.channel_title}] {result.video_title[:45]}")
        print(
            f"    → {len(result.setups)} setups, {len(actionable)} actionable, "
            f"{result.metrics.skipped_setup_count} skipped"
        )
        print(
            f"    path={result.metrics.extraction_path or 'unknown'} | "
            f"raw={result.metrics.raw_setup_count} | "
            f"deduped={result.metrics.deduplicated_setup_count} | "
            f"cap={'yes' if result.metrics.cap_triggered else 'no'}"
        )
        if config.get("review", {}).get("enabled", True):
            print(
                "    "
                f"review: judge={result.metrics.judge_called_count}, "
                f"reject={result.metrics.judge_reject_count}, "
                f"revise={result.metrics.judge_revise_count}, "
                f"refine={result.metrics.refine_called_count}, "
                f"arbiter={result.metrics.arbiter_called_count}, "
                f"reconciler_drop={result.metrics.video_reconciler_drop_count}, "
                f"failures={result.metrics.review_failure_count}"
            )
        for setup in actionable[:5]:
            if setup.entry.price:
                entry_str = f"@ ${setup.entry.price:,.0f}"
            elif setup.entry.zone_low and setup.entry.zone_high:
                entry_str = (
                    f"zone ${setup.entry.zone_low:,.0f}–${setup.entry.zone_high:,.0f}"
                )
            else:
                entry_str = "no price"
            tps = ", ".join(f"${t.price:,.0f}" for t in setup.targets[:2])
            sl = f"${setup.stop_loss.price:,.0f}" if setup.stop_loss.price else "no SL"
            print(
                f" • {setup.asset.ticker} {setup.direction.value.upper()} {entry_str} | TP: {tps or 'none'} | SL: {sl} | conf: {setup.confidence}/5"
            )
        if len(actionable) > 5:
            print(f" ... and {len(actionable) - 5} more")

    print(f"  Extraction paths used: {dict(paths)}")
    print(
        f"  Skip breakdown: {deterministic_drops} deterministic, "
        f"{review_rejects} review rejected, {review_failures} review unavailable"
    )
    if all_issue_codes:
        print("  Top skip/reject reasons:")
        for code, count in all_issue_codes.most_common(8):
            print(f"    {code}: {count}")
    print("────────────────────────────────────────────────────────\n")


def main():
    parser = argparse.ArgumentParser(
        description="YouTube → Trade Setup Extraction Pipeline"
    )
    parser.add_argument("--config", default=None, help="Path to pipeline.yaml")
    parser.add_argument(
        "--channel", default=None, help="Only process one channel (by handle or title)"
    )
    parser.add_argument(
        "--videos-per-channel",
        type=int,
        default=None,
        help="Override videos per channel for this run",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Skip storage, just print results"
    )
    parser.set_defaults(sync_new_only=True)
    parser.add_argument(
        "--sync-new-only",
        action="store_true",
        help="Only process latest unseen uploads (default)",
    )
    parser.add_argument(
        "--include-transcript-retries",
        action="store_true",
        help="Include transcript retry backlog in selection",
    )
    parser.add_argument(
        "--include-failed-analysis-retries",
        action="store_true",
        help="Include failed/in-progress analysis retry backlog in selection",
    )
    parser.add_argument(
        "--sync-mode",
        choices=["recent", "all"],
        default="recent",
        help="Upstream tracked-channel sync mode",
    )
    parser.add_argument(
        "--sync-max-videos",
        type=int,
        default=None,
        help="Max videos per channel when sync mode is all",
    )
    parser.add_argument(
        "--max-new-videos-per-channel",
        type=int,
        default=None,
        help="Cap brand-new uploads selected per channel",
    )
    parser.add_argument(
        "--export",
        default=None,
        action="store_true",
        help="Export results to JSON file (default: from output.export_json in config)",
    )
    parser.add_argument(
        "--check-config", action="store_true", help="Validate resolved config and exit"
    )
    parser.add_argument(
        "--log-level", default=None, help="Logging level (DEBUG, INFO, WARNING)"
    )
    args = parser.parse_args()

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    config_log_level = (
        config.get("output", {}).get("log_level", "INFO")
        if isinstance(config.get("output"), dict)
        else "INFO"
    )
    effective_log_level = args.log_level or config_log_level
    setup_logging(effective_log_level)

    if args.check_config:
        print("Resolved configuration:")
        print(format_redacted_config(config))
        return 0

    export_config = config.get("output", {})
    should_export = (
        args.export
        if args.export is not None
        else bool(
            export_config.get("export_json", True)
            if isinstance(export_config, dict)
            else True
        )
    )
    args.export = should_export

    run_pipeline(args, config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
