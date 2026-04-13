"""
Multi-LLM review pipeline for extracted trade setups.

This module provides the top-level orchestration for the review pipeline,
delegating single-setup review to review_service and reconciliation to
review_reconcile (to be extracted in Task 4.4).
"""

from __future__ import annotations

import logging
from typing import Callable

from llm_utils import LLMClient, LLMResponseError, parse_json_object, get_role_max_tokens
from prompts import build_video_reconciler_prompt
from dedup import consolidate_setups
from review_contracts import make_trace_entry
from review_evidence import extract_evidence_excerpt
from review_service import (
    review_single_setup,
    mark_review_unavailable,
    drop_after_reconciliation,
    build_setup_payload,
)
from schema import (
    ExtractionMetrics,
    SetupStatus,
    SourceInfo,
    TradeSetup,
)


logger = logging.getLogger(__name__)


def run_review_pipeline(
    setups: list[TradeSetup],
    transcript_text: str,
    source: SourceInfo,
    llm_clients: dict[str, LLMClient],
    config: dict,
    metrics: ExtractionMetrics,
    build_trade_setup: Callable[[dict, SourceInfo, dict], TradeSetup],
) -> list[TradeSetup]:
    """
    Run the full setup review pipeline after deterministic hard validation.
    """
    review_config = config.get("review", {})
    review_enabled = bool(review_config.get("enabled", True))
    evidence_window_chars = int(review_config.get("evidence_window_chars", 1200))

    reviewed: list[TradeSetup] = []
    for setup in setups:
        if setup.status == SetupStatus.SKIPPED:
            reviewed.append(setup)
            continue

        setup.evidence_excerpt = extract_evidence_excerpt(
            transcript_text,
            setup.raw_quote,
            evidence_window_chars,
        )

        if not review_enabled:
            from schema import ReviewVerdict
            setup.quality_gate_passed = True
            setup.judge_verdict = ReviewVerdict.ACCEPT
            reviewed.append(setup)
            continue

        reviewed.append(
            review_single_setup(
                setup,
                transcript_text,
                source,
                llm_clients,
                config,
                metrics,
                build_trade_setup,
            )
        )

    if review_enabled and review_config.get("video_reconciler_enabled", True):
        reviewed = _run_video_reconciler(
            reviewed,
            source,
            llm_clients,
            config,
            metrics,
        )
    else:
        reviewed = _deterministic_reconcile(reviewed, config, metrics)

    _apply_post_review_cap(reviewed, config, metrics)
    metrics.final_setup_count = len(reviewed)
    return reviewed


def _run_video_reconciler(
    setups: list[TradeSetup],
    source: SourceInfo,
    llm_clients: dict[str, LLMClient],
    config: dict,
    metrics: ExtractionMetrics,
) -> list[TradeSetup]:
    """Run video-level reconciler to resolve multiple accepted setups."""
    accepted = [s for s in setups if s.quality_gate_passed and s.status != SetupStatus.SKIPPED]
    if len(accepted) <= 1:
        return _deterministic_reconcile(setups, config, metrics)

    video_context = {
        "video_id": source.video_id,
        "video_title": source.video_title,
        "channel_title": source.channel_title,
        "published_at": source.published_at.isoformat() if source.published_at else None,
    }
    review_payloads = [
        {
            "setup_id": s.setup_id,
            "ticker": s.asset.ticker,
            "direction": s.direction.value,
            "judge_score": s.judge_score,
            "raw_quote": s.raw_quote,
            "evidence_excerpt": s.evidence_excerpt,
            "setup": build_setup_payload(s),
        }
        for s in accepted
    ]
    reconciler_raw = llm_clients["arbiter"].chat(
        build_video_reconciler_prompt(video_context, review_payloads),
        max_tokens=get_role_max_tokens(config, "arbiter"),
    )
    if not reconciler_raw:
        return _fail_closed_reconciler(setups, metrics, "video reconciler unavailable")

    try:
        reconciler_payload = parse_json_object(reconciler_raw)
    except LLMResponseError as exc:
        return _fail_closed_reconciler(setups, metrics, f"video reconciler parse failure: {exc}")

    decisions = reconciler_payload.get("decisions", [])
    if not isinstance(decisions, list):
        return _fail_closed_reconciler(setups, metrics, "video reconciler returned invalid decisions")

    by_id = {s.setup_id: s for s in accepted}
    decided_ids: set[str] = set()
    for decision in decisions:
        if not isinstance(decision, dict):
            continue
        setup_id = str(decision.get("setup_id", ""))
        if setup_id not in by_id:
            continue
        decided_ids.add(setup_id)
        action = str(decision.get("action", "")).lower()
        setup = by_id[setup_id]
        setup.review_trace.append(make_trace_entry("video_reconciler", llm_clients["arbiter"].model, decision))
        if action == "drop":
            metrics.video_reconciler_drop_count += 1
            drop_after_reconciliation(
                setup,
                decision.get("reason", "video reconciler dropped setup"),
                code="video_reconciler_dropped",
            )

    for setup_id, setup in by_id.items():
        if setup_id not in decided_ids:
            drop_after_reconciliation(
                setup,
                "video reconciler omitted a decision for this setup",
                code="video_reconciler_dropped",
            )
            metrics.video_reconciler_drop_count += 1

    return _deterministic_reconcile(setups, config, metrics)


def _deterministic_reconcile(
    setups: list[TradeSetup],
    config: dict,
    metrics: ExtractionMetrics,
) -> list[TradeSetup]:
    """Run deterministic reconciliation (dedup) on accepted setups."""
    accepted = [s for s in setups if s.quality_gate_passed and s.status != SetupStatus.SKIPPED]
    other = [s for s in setups if not (s.quality_gate_passed and s.status != SetupStatus.SKIPPED)]
    reconciled, deduplicated_count = consolidate_setups(accepted, config)
    metrics.deduplicated_setup_count += deduplicated_count
    return reconciled + other


def _apply_post_review_cap(setups: list[TradeSetup], config: dict, metrics: ExtractionMetrics) -> None:
    """Apply max setups per video cap, dropping excess by score."""
    max_setups = int(config["extraction"].get("max_setups_per_video", 20))
    accepted = [s for s in setups if s.quality_gate_passed and s.status != SetupStatus.SKIPPED]
    if len(accepted) <= max_setups:
        return

    metrics.cap_triggered = True
    accepted.sort(
        key=lambda s: (s.judge_score if s.judge_score is not None else -1.0, s.confidence),
        reverse=True,
    )
    for setup in accepted[max_setups:]:
        drop_after_reconciliation(
            setup,
            "post-review cap exceeded",
            code="post_review_cap_dropped",
        )


def _fail_closed_reconciler(setups: list[TradeSetup], metrics: ExtractionMetrics, reason: str) -> list[TradeSetup]:
    """Fail closed when video reconciler is unavailable."""
    for setup in setups:
        if setup.quality_gate_passed and setup.status != SetupStatus.SKIPPED:
            mark_review_unavailable(setup, metrics, reason)
    return setups
