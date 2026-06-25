#!/usr/bin/env python
"""
Migration audit script for trade_setups collection.

Analyzes existing documents to report on potential impact of setup_id changes
before applying any modifications. This is a dry-run audit tool by default.

Usage:
    uv run python scripts/migrate_trade_setups.py --help
    uv run python scripts/migrate_trade_setups.py              # Dry-run report
    uv run python scripts/migrate_trade_setups.py --json       # JSON output
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pymongo import MongoClient

from config import load_config

logger = logging.getLogger(__name__)


def setup_logging(verbose: bool = False) -> None:
    """Configure logging for the script."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def get_collection(config: dict) -> Any:
    """Get MongoDB collection using same logic as storage.py."""
    client = MongoClient(config["storage"]["mongodb_url"])
    db = client[config["storage"]["database"]]
    return db[config["storage"]["collection"]]


def compute_new_setup_id(doc: dict) -> str:
    """
    Compute what the new setup_id would be based on current _compute_id() logic.

    The fingerprint includes:
    - video_id (source)
    - ticker (asset)
    - direction
    - timeframe
    - entry (price or zone midpoint)
    - stop_loss price
    - targets (sorted by price)
    - trigger_conditions (sorted)
    - validation_conditions (sorted)
    - invalidation_conditions (sorted)
    """
    # Normalize entry: use price if available, otherwise zone midpoint
    entry = doc.get("entry", {})
    if entry.get("price") is not None:
        entry_normalized = entry["price"]
    elif entry.get("zone_low") is not None and entry.get("zone_high") is not None:
        entry_normalized = (entry["zone_low"] + entry["zone_high"]) / 2
    elif entry.get("zone_low") is not None:
        entry_normalized = entry["zone_low"]
    else:
        entry_normalized = 0.0

    # Sort targets by price for deterministic ordering
    targets = doc.get("targets", [])
    sorted_targets = sorted(targets, key=lambda t: t.get("price", 0))
    targets_str = ",".join(f"{t.get('price', 0)}" for t in sorted_targets)

    # Sort conditions for deterministic ordering
    triggers = doc.get("trigger_conditions", [])
    validations = doc.get("validation_conditions", [])
    invalidations = doc.get("invalidation_conditions", [])

    sorted_triggers = sorted(triggers) if isinstance(triggers, list) else []
    sorted_validations = sorted(validations) if isinstance(validations, list) else []
    sorted_invalidations = (
        sorted(invalidations) if isinstance(invalidations, list) else []
    )

    # Get source video_id
    source = doc.get("source", {})
    video_id = source.get("video_id", "")

    # Get asset ticker
    asset = doc.get("asset", {})
    ticker = asset.get("ticker", "")

    # Get direction
    direction = doc.get("direction", "")
    direction_value = direction if isinstance(direction, str) else str(direction)

    # Get timeframe
    timeframe = doc.get("timeframe", "")
    timeframe_value = timeframe if isinstance(timeframe, str) else str(timeframe)

    # Get stop_loss
    stop_loss = doc.get("stop_loss", {})
    stop_loss_price = stop_loss.get("price") or 0

    key = (
        f"{video_id}:"
        f"{ticker}:"
        f"{direction_value}:"
        f"{timeframe_value}:"
        f"{entry_normalized}:"
        f"{stop_loss_price}:"
        f"[{targets_str}]:"
        f"[{','.join(sorted_triggers)}]:"
        f"[{','.join(sorted_validations)}]:"
        f"[{','.join(sorted_invalidations)}]"
    )
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def is_bson_datetime(value: Any) -> bool:
    """Check if a value is a BSON datetime object."""
    return isinstance(value, datetime)


def is_iso_string(value: Any) -> bool:
    """Check if a value appears to be an ISO format string."""
    if not isinstance(value, str):
        return False
    # Basic check for ISO-like format
    return "T" in value and ("-" in value or ":" in value)


def analyze_timestamp_fields(doc: dict) -> dict:
    """
    Analyze timestamp fields in a document.
    Returns counts of BSON datetime vs ISO string fields.
    """
    timestamp_fields = ["extracted_at", "updated_at", "expires_at"]
    bson_count = 0
    string_count = 0

    for field in timestamp_fields:
        value = doc.get(field)
        if value is None:
            continue
        if is_bson_datetime(value):
            bson_count += 1
        elif is_iso_string(value):
            string_count += 1

    # Also check status_history timestamps
    history = doc.get("status_history", [])
    for entry in history:
        if isinstance(entry, dict):
            ts = entry.get("timestamp")
            if ts is not None:
                if is_bson_datetime(ts):
                    bson_count += 1
                elif is_iso_string(ts):
                    string_count += 1

    return {"bson_datetime": bson_count, "iso_string": string_count}


def run_audit(config: dict, verbose: bool = False) -> dict:
    """
    Run the audit and return a report dictionary.

    Returns:
        dict with keys:
        - total_docs: total documents analyzed
        - would_change_id: count of docs where new_id != old_id
        - timestamp_analysis: dict with bson_datetime and iso_string counts
        - duplicate_risks: list of potential duplicate new_ids
        - changes: list of {old_id, new_id, ticker, direction} (empty unless verbose)
    """
    collection = get_collection(config)

    report = {
        "total_docs": 0,
        "would_change_id": 0,
        "timestamp_analysis": {"bson_datetime": 0, "iso_string": 0},
        "duplicate_risks": [],
        "changes": [],
    }

    # Track new_ids to detect duplicates
    new_id_to_old_ids: dict[str, list[str]] = defaultdict(list)

    # Query all documents
    cursor = collection.find(
        {},
        {
            "setup_id": 1,
            "source": 1,
            "asset": 1,
            "direction": 1,
            "timeframe": 1,
            "entry": 1,
            "targets": 1,
            "stop_loss": 1,
            "trigger_conditions": 1,
            "validation_conditions": 1,
            "invalidation_conditions": 1,
            "extracted_at": 1,
            "updated_at": 1,
            "expires_at": 1,
            "status_history": 1,
        },
    )

    for doc in cursor:
        report["total_docs"] += 1
        old_id = doc.get("setup_id", "")
        new_id = compute_new_setup_id(doc)

        # Track for duplicate detection
        new_id_to_old_ids[new_id].append(old_id)

        if new_id != old_id:
            report["would_change_id"] += 1
            if verbose:
                report["changes"].append(
                    {
                        "old_id": old_id,
                        "new_id": new_id,
                        "ticker": doc.get("asset", {}).get("ticker", ""),
                        "direction": doc.get("direction", ""),
                    }
                )

        # Analyze timestamps
        ts_analysis = analyze_timestamp_fields(doc)
        report["timestamp_analysis"]["bson_datetime"] += ts_analysis["bson_datetime"]
        report["timestamp_analysis"]["iso_string"] += ts_analysis["iso_string"]

    # Find duplicates (new_id mapped to multiple old_ids)
    for new_id, old_ids in new_id_to_old_ids.items():
        if len(old_ids) > 1:
            # Filter out empty old_ids and dedupe
            unique_old_ids = list(set(oid for oid in old_ids if oid))
            if len(unique_old_ids) > 1:
                report["duplicate_risks"].append(
                    {
                        "new_id": new_id,
                        "old_ids": unique_old_ids,
                        "count": len(unique_old_ids),
                    }
                )

    # Sort duplicate risks by count descending
    report["duplicate_risks"].sort(key=lambda x: x["count"], reverse=True)

    return report


def format_human_report(report: dict) -> str:
    """Format the report for human-readable terminal output."""
    lines = [
        "=" * 60,
        "TRADE SETUPS MIGRATION AUDIT REPORT",
        "=" * 60,
        "",
        f"Total documents analyzed:     {report['total_docs']}",
        "",
        "--- Setup ID Changes ---",
        f"Documents that would change:  {report['would_change_id']}",
        f"Documents unchanged:          {report['total_docs'] - report['would_change_id']}",
        "",
        "--- Timestamp Analysis ---",
        f"BSON datetime fields:         {report['timestamp_analysis']['bson_datetime']}",
        f"ISO string fields:            {report['timestamp_analysis']['iso_string']}",
        "",
        "--- Duplicate Risk Report ---",
    ]

    if report["duplicate_risks"]:
        lines.append(f"Potential duplicate new_ids:  {len(report['duplicate_risks'])}")
        for risk in report["duplicate_risks"][:10]:  # Show first 10
            lines.append(f"  - {risk['new_id']}: {risk['count']} old_ids")
            lines.append(f"    old_ids: {', '.join(risk['old_ids'][:5])}")
            if len(risk["old_ids"]) > 5:
                lines.append(f"    ... and {len(risk['old_ids']) - 5} more")
        if len(report["duplicate_risks"]) > 10:
            lines.append(
                f"  ... and {len(report['duplicate_risks']) - 10} more duplicate risks"
            )
    else:
        lines.append("No duplicate risks detected.")

    if report.get("changes"):
        lines.append("")
        lines.append("--- Sample Changes (verbose mode) ---")
        for change in report["changes"][:20]:
            lines.append(f"  {change['ticker']} {change['direction']}:")
            lines.append(f"    {change['old_id']} -> {change['new_id']}")
        if len(report["changes"]) > 20:
            lines.append(f"  ... and {len(report['changes']) - 20} more changes")

    lines.append("")
    lines.append("=" * 60)
    lines.append("NOTE: This is a dry-run audit. No changes were made.")
    lines.append("=" * 60)

    return "\n".join(lines)


def main() -> int:
    """Main entry point. Returns exit code."""
    parser = argparse.ArgumentParser(
        description="Audit trade_setups collection for migration impact",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
    # Dry-run audit with human-readable output
    uv run python scripts/migrate_trade_setups.py

    # JSON output for machine processing
    uv run python scripts/migrate_trade_setups.py --json

    # Verbose output showing individual changes
    uv run python scripts/migrate_trade_setups.py --verbose
        """,
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output report as JSON instead of human-readable text",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Show individual document changes",
    )
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Path to config file (default: pipeline.yaml in script parent dir)",
    )

    args = parser.parse_args()
    setup_logging(args.verbose)

    try:
        config_path = Path(args.config) if args.config else None
        config = load_config(config_path)
        logger.info(f"Loaded config for database: {config['storage']['database']}")

        report = run_audit(config, verbose=args.verbose)

        if args.json:
            # Remove verbose changes list from JSON output unless verbose
            if not args.verbose and "changes" in report:
                report["changes"] = (
                    f"{len(report.get('changes', []))} changes (use --verbose to see details)"
                )
            print(json.dumps(report, indent=2, default=str))
        else:
            print(format_human_report(report))

        return 0

    except Exception as e:
        logger.error(f"Audit failed: {e}")
        if args.verbose:
            import traceback

            traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
