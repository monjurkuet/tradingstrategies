"""
Multi-LLM review pipeline for extracted trade setups.

This module provides top-level orchestration, delegating:
- Single-setup review to review_service
- Reconciliation/cap to review_reconcile
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from asset_scope import setup_has_explicit_asset_context
from llm_utils import LLMClient
from review_evidence import extract_evidence_excerpt
from review_reconcile import (
    apply_post_review_cap,
    deterministic_reconcile,
    run_video_reconciler,
)
from review_service import review_single_setup
from schema import (
    ExtractionMetrics,
    QualityIssue,
    ReviewVerdict,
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
    fail_mode = review_config.get("fail_mode", "non_actionable_on_review_failure")
    logger.info(
        "Review pipeline: enabled=%s, fail_mode=%s, setups=%d",
        review_enabled,
        fail_mode,
        len(setups),
    )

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

        if not setup_has_explicit_asset_context(setup, config):
            setup.quality_issues.append(
                QualityIssue(
                    code="missing_asset_context",
                    message="Setup quote and local evidence do not explicitly anchor the setup to its asset.",
                )
            )
            setup.status = SetupStatus.SKIPPED
            reviewed.append(setup)
            continue

        if not review_enabled:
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
        reviewed = run_video_reconciler(
            reviewed,
            source,
            llm_clients,
            config,
            metrics,
        )
    else:
        reviewed = deterministic_reconcile(reviewed, config, metrics)

    apply_post_review_cap(reviewed, config, metrics)
    metrics.final_setup_count = len(reviewed)
    return reviewed
