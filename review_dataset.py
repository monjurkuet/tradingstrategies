"""
Build a stratified gold review set from an exported pipeline run.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from validation import DEFAULT_ASSET_PRICE_BOUNDS


BUCKET_ORDER = (
    "clear_accept",
    "clear_reject",
    "duplicate_merge",
    "revise_case",
)

BUCKET_DESCRIPTIONS = {
    "clear_accept": "High-confidence survivors that look actionably correct and need recall protection.",
    "clear_reject": "Likely bad setups, commentary leaks, or review failures that should stay non-actionable.",
    "duplicate_merge": "Near-duplicate or reconciler-dropped cases that test merge and keep/drop decisions.",
    "revise_case": "Fixable candidates that should be improved or downgraded rather than blindly accepted/rejected.",
}

# Use shared price bounds from validation module
PRICE_BOUNDS = {
    ticker: (bounds["min"], bounds["max"])
    for ticker, bounds in DEFAULT_ASSET_PRICE_BOUNDS.items()
}

DUPLICATE_CODES = {
    "video_reconciler_dropped",
    "post_review_cap_dropped",
    "duplicate_candidate",
    "duplicate_mention",
    "merged_duplicate",
}


def load_exported_setups(path: str | Path) -> list[dict[str, Any]]:
    with Path(path).open() as handle:
        payload = json.load(handle)

    if isinstance(payload, dict):
        setups = payload.get("setups", [])
    else:
        setups = payload

    if not isinstance(setups, list):
        raise ValueError(
            "Export payload must contain a top-level list or a 'setups' list"
        )

    return [setup for setup in setups if isinstance(setup, dict)]


def classify_review_bucket(setup: dict[str, Any]) -> str:
    issue_codes = set(_quality_issue_codes(setup))
    review_stages = {
        str(trace.get("stage", ""))
        for trace in setup.get("review_trace", [])
        if isinstance(trace, dict)
    }
    judge_verdict = str(setup.get("judge_verdict", "")).lower()
    status = str(setup.get("status", "")).lower()
    has_review_metadata = any(
        key in setup
        for key in (
            "quality_gate_passed",
            "judge_verdict",
            "judge_score",
            "judge_assessments",
        )
    ) or bool(review_stages)

    if issue_codes & DUPLICATE_CODES:
        return "duplicate_merge"
    if {
        "refiner",
        "refiner_output",
        "arbiter",
    } & review_stages or judge_verdict == "revise":
        return "revise_case"
    if has_review_metadata:
        if (
            not setup.get("quality_gate_passed")
            or judge_verdict in {"reject", "unavailable"}
            or status == "skipped"
        ):
            return "clear_reject"
        return "clear_accept"

    if status == "skipped" or issue_codes:
        return "clear_reject"
    if _looks_actionable_without_review(setup):
        return "clear_accept"
    return "clear_reject"


def build_gold_review_set(
    setups: list[dict[str, Any]],
    sample_size: int = 80,
) -> dict[str, Any]:
    if sample_size <= 0:
        raise ValueError("sample_size must be positive")

    bucketed: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for setup in setups:
        bucketed[classify_review_bucket(setup)].append(setup)

    for bucket in BUCKET_ORDER:
        bucketed[bucket].sort(
            key=lambda setup: (-review_priority(setup), str(setup.get("setup_id", ""))),
        )

    targets = _allocate_bucket_targets(bucketed, sample_size)
    candidates: list[dict[str, Any]] = []
    for bucket in BUCKET_ORDER:
        for setup in bucketed[bucket][: targets[bucket]]:
            candidates.append(_build_candidate_record(setup, bucket))

    return {
        "generated_at": datetime.utcnow().isoformat(),
        "sample_size_requested": sample_size,
        "sample_size_actual": len(candidates),
        "bucket_targets": targets,
        "bucket_descriptions": BUCKET_DESCRIPTIONS,
        "rubric": {
            "primary_label": ["accept", "reject", "revise", "merge"],
            "secondary_review_required": True,
            "required_checks": [
                "evidence_alignment",
                "commentary_vs_setup",
                "trade_structure",
                "price_plausibility",
                "actionability_completeness",
            ],
        },
        "candidates": candidates,
    }


def review_priority(setup: dict[str, Any]) -> int:
    score = 0
    issue_codes = set(_quality_issue_codes(setup))
    if _looks_price_implausible(setup):
        score += 50
    if str(setup.get("judge_verdict", "")).lower() == "unavailable":
        score += 20
    if {"refiner", "refiner_output", "arbiter"} & {
        str(trace.get("stage", ""))
        for trace in setup.get("review_trace", [])
        if isinstance(trace, dict)
    }:
        score += 15
    if issue_codes & DUPLICATE_CODES:
        score += 10
    score += len(issue_codes)
    score += int(setup.get("confidence", 0))
    return score


def _allocate_bucket_targets(
    bucketed: dict[str, list[dict[str, Any]]],
    sample_size: int,
) -> dict[str, int]:
    targets = {
        bucket: min(len(bucketed.get(bucket, [])), sample_size // len(BUCKET_ORDER))
        for bucket in BUCKET_ORDER
    }
    assigned = sum(targets.values())
    remaining = (
        min(sample_size, sum(len(bucketed.get(bucket, [])) for bucket in BUCKET_ORDER))
        - assigned
    )

    while remaining > 0:
        progressed = False
        for bucket in BUCKET_ORDER:
            available = len(bucketed.get(bucket, []))
            if targets[bucket] >= available:
                continue
            targets[bucket] += 1
            remaining -= 1
            progressed = True
            if remaining == 0:
                break
        if not progressed:
            break

    return targets


def _build_candidate_record(setup: dict[str, Any], bucket: str) -> dict[str, Any]:
    issue_codes = _quality_issue_codes(setup)
    return {
        "candidate_id": f"{bucket}:{setup.get('setup_id', 'unknown')}",
        "bucket": bucket,
        "priority_score": review_priority(setup),
        "source": {
            "video_id": setup.get("source", {}).get("video_id"),
            "video_title": setup.get("_video_title")
            or setup.get("source", {}).get("video_title"),
            "channel_title": setup.get("_channel")
            or setup.get("source", {}).get("channel_title"),
            "published_at": setup.get("source", {}).get("published_at"),
        },
        "current_system": {
            "setup_id": setup.get("setup_id"),
            "status": setup.get("status"),
            "quality_gate_passed": setup.get("quality_gate_passed"),
            "judge_verdict": setup.get("judge_verdict"),
            "judge_score": setup.get("judge_score"),
            "confidence": setup.get("confidence"),
        },
        "setup": {
            "asset": setup.get("asset"),
            "direction": setup.get("direction"),
            "timeframe": setup.get("timeframe"),
            "entry": setup.get("entry"),
            "targets": setup.get("targets", []),
            "stop_loss": setup.get("stop_loss"),
            "trigger_conditions": setup.get("trigger_conditions", []),
            "validation_conditions": setup.get("validation_conditions", []),
            "invalidation_conditions": setup.get("invalidation_conditions", []),
        },
        "evidence": {
            "raw_quote": setup.get("raw_quote", ""),
            "evidence_excerpt": setup.get("evidence_excerpt", ""),
        },
        "quality_issues": setup.get("quality_issues", []),
        "issue_codes": issue_codes,
        "review_trace": setup.get("review_trace", []),
        "human_review": {
            "primary_label": "",
            "secondary_label": "",
            "keep_as_actionable": None,
            "needs_merge_with_setup_id": "",
            "reviewer_notes": "",
        },
    }


def _quality_issue_codes(setup: dict[str, Any]) -> list[str]:
    codes: list[str] = []
    for issue in setup.get("quality_issues", []):
        if not isinstance(issue, dict):
            continue
        code = issue.get("code")
        if code:
            codes.append(str(code))
    return codes


def _looks_actionable_without_review(setup: dict[str, Any]) -> bool:
    entry = setup.get("entry") or {}
    has_entry = any(
        isinstance(entry.get(field_name), (int, float))
        for field_name in ("price", "zone_low", "zone_high")
    )
    has_conditions = bool(
        setup.get("trigger_conditions") or setup.get("invalidation_conditions")
    )
    confidence = int(setup.get("confidence", 0) or 0)
    direction = str(setup.get("direction", "")).lower()
    return has_entry and has_conditions and confidence >= 4 and direction != "watch"


def _looks_price_implausible(setup: dict[str, Any]) -> bool:
    ticker = str(setup.get("asset", {}).get("ticker", "")).upper()
    bounds = PRICE_BOUNDS.get(ticker)
    if not bounds:
        return False

    lower, upper = bounds
    for value in _iter_prices(setup):
        if value < lower or value > upper:
            return True
    return False


def _iter_prices(setup: dict[str, Any]):
    entry = setup.get("entry") or {}
    for field_name in ("price", "zone_low", "zone_high"):
        value = entry.get(field_name)
        if isinstance(value, (int, float)):
            yield float(value)

    for target in setup.get("targets", []):
        if isinstance(target, dict) and isinstance(target.get("price"), (int, float)):
            yield float(target["price"])

    stop_loss = setup.get("stop_loss") or {}
    if isinstance(stop_loss.get("price"), (int, float)):
        yield float(stop_loss["price"])


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a stratified gold review set from an export JSON file."
    )
    parser.add_argument(
        "--input",
        required=True,
        help="Path to output/trade_setups.json or a compatible JSON export",
    )
    parser.add_argument(
        "--output",
        default="output/gold_review_set.json",
        help="Where to write the gold review set scaffold",
    )
    parser.add_argument(
        "--sample-size",
        type=int,
        default=80,
        help="Target number of candidates to include",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    setups = load_exported_setups(args.input)
    review_set = build_gold_review_set(setups, sample_size=args.sample_size)

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w") as handle:
        json.dump(review_set, handle, indent=2)

    print(
        f"Wrote {review_set['sample_size_actual']} candidates to {output_path} "
        f"from {len(setups)} exported setups."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
