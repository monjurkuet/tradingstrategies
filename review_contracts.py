"""
Response parsing and contract helpers for the review pipeline.

This module contains:
- Role-specific JSON parsing helpers
- Precise parse error types
- Normalized verdict extraction helpers
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from schema import ReviewAssessment, ReviewTraceEntry, ReviewVerdict

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


# Thresholds for hard rejection on individual assessment criteria
HARD_REJECT_THRESHOLDS = {
    "evidence_alignment": 0.70,
    "commentary_vs_setup": 0.60,
    "trade_structure": 0.60,
    "price_plausibility": 0.50,
}


def normalize_verdict(raw_verdict) -> ReviewVerdict:
    """Normalize a raw verdict value to a ReviewVerdict enum."""
    try:
        return ReviewVerdict(str(raw_verdict).lower())
    except ValueError:
        return ReviewVerdict.UNAVAILABLE


def clamp_score(raw_score) -> float | None:
    """Clamp a raw score to the [0.0, 1.0] range."""
    try:
        value = float(raw_score)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(1.0, value))


def parse_assessments(raw_assessments) -> list[ReviewAssessment]:
    """Parse raw assessments list into ReviewAssessment objects."""
    assessments: list[ReviewAssessment] = []
    if not isinstance(raw_assessments, list):
        return assessments
    for item in raw_assessments:
        if not isinstance(item, dict):
            continue
        assessments.append(
            ReviewAssessment(
                criterion=str(item.get("criterion", "")),
                score=clamp_score(item.get("score")) or 0.0,
                rationale=str(item.get("rationale", "")),
            )
        )
    return assessments


def make_trace_entry(stage: str, model: str, payload: dict) -> ReviewTraceEntry:
    """Create a ReviewTraceEntry from a stage, model, and payload."""
    issue_codes = payload.get("issue_codes", [])
    if not isinstance(issue_codes, list):
        issue_codes = []
    return ReviewTraceEntry(
        stage=stage,
        model=model,
        verdict=normalize_verdict(payload.get("verdict")),
        overall_score=clamp_score(payload.get("overall_score")),
        summary=str(payload.get("summary", "")),
        issue_codes=[str(code) for code in issue_codes],
        details={
            key: value for key, value in payload.items() if key not in {"summary"}
        },
    )


def effective_judge_verdict(
    payload: dict, review_config: dict, setup_type: str | None = None
) -> ReviewVerdict:
    """Determine the effective judge verdict from payload and config.

    Applies hard reject thresholds and accept/reject thresholds from config.
    Recognizes conditional_accept as a valid verdict for conditional setups.

    Args:
        payload: The judge response payload with verdict, scores, assessments.
        review_config: Review configuration with thresholds.
        setup_type: Optional setup type from the TradeSetup ('conditional' or 'immediate').
                    If not provided, falls back to payload.get("setup_type", "immediate").
    """
    verdict = normalize_verdict(payload.get("verdict"))
    overall_score = clamp_score(payload.get("overall_score")) or 0.0
    assessments = parse_assessments(payload.get("assessments"))
    assessment_scores = {
        assessment.criterion: assessment.score for assessment in assessments
    }
    # Use passed setup_type if available, otherwise fall back to payload
    effective_setup_type = (
        setup_type if setup_type is not None else payload.get("setup_type", "immediate")
    )
    effective_setup_type = str(effective_setup_type).strip().lower()
    is_conditional_setup = (
        effective_setup_type == "conditional"
        or verdict == ReviewVerdict.CONDITIONAL_ACCEPT
    )

    hard_reject_thresholds = {
        **HARD_REJECT_THRESHOLDS,
        "actionability_completeness": float(
            review_config.get("min_actionability_completeness", 0.75)
        ),
    }
    for criterion, threshold in hard_reject_thresholds.items():
        if is_conditional_setup and criterion == "actionability_completeness":
            continue
        if assessment_scores.get(criterion, 1.0) < threshold:
            return ReviewVerdict.REJECT

    if verdict == ReviewVerdict.REJECT or overall_score < float(
        review_config.get("setup_reject_threshold", 0.65)
    ):
        return ReviewVerdict.REJECT

    # Handle conditional_accept - valid for monitoring
    if verdict == ReviewVerdict.CONDITIONAL_ACCEPT:
        return ReviewVerdict.CONDITIONAL_ACCEPT

    if verdict == ReviewVerdict.ACCEPT and overall_score >= float(
        review_config.get("setup_accept_threshold", 0.85)
    ):
        return (
            ReviewVerdict.CONDITIONAL_ACCEPT
            if is_conditional_setup
            else ReviewVerdict.ACCEPT
        )

    return ReviewVerdict.REVISE
