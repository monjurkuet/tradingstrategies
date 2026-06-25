"""
Single-setup review service for the review pipeline.

This module contains:
- Single-setup review flow (judge/refiner/arbiter)
- Review failure handling
- Setup metadata inheritance
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from asset_scope import get_allowed_trade_tickers
from gating import apply_requirement_filters
from llm_utils import (
    LLMClient,
    LLMResponseError,
    get_role_max_tokens,
    parse_json_object,
)
from prompts import (
    build_arbiter_prompt,
    build_judge_prompt,
    build_refiner_prompt,
)
from review_contracts import (
    clamp_score,
    effective_judge_verdict,
    make_trace_entry,
    normalize_verdict,
    parse_assessments,
)
from review_evidence import extract_evidence_excerpt
from schema import (
    ExtractionMetrics,
    QualityIssue,
    ReviewTraceEntry,
    ReviewVerdict,
    SourceInfo,
    StatusHistoryEntry,
    TradeSetup,
)
from setup_state import (
    SetupStatus,
    transition_on_review_accept,
    transition_on_review_rejection,
    transition_on_review_unavailable,
    utc_now,
)
from validation import apply_structural_validation

logger = logging.getLogger(__name__)


def review_single_setup(
    setup: TradeSetup,
    transcript_text: str,
    source: SourceInfo,
    llm_clients: dict[str, LLMClient],
    config: dict,
    metrics: ExtractionMetrics,
    build_trade_setup: Callable[[dict, SourceInfo, dict], TradeSetup],
) -> TradeSetup:
    """
    Run the LLM review for a single setup.

    This orchestrates the judge -> refiner -> arbiter flow:
    1. Judge evaluates the setup and provides verdict/score
    2. If judge says REVISE, refiner attempts to improve the setup
    3. Arbiter makes final decision on refined setup
    """
    review_config = config["review"]
    allowed_trade_tickers = get_allowed_trade_tickers(config)

    # Build evidence packet for prompts
    from review_evidence import build_evidence_packet

    evidence_packet = build_evidence_packet(setup, source)
    setup_payload = build_setup_payload(setup)

    # Call judge
    metrics.judge_called_count += 1
    judge_raw = llm_clients["judge"].chat(
        build_judge_prompt(evidence_packet, setup_payload),
        max_tokens=get_role_max_tokens(config, "judge"),
    )
    if not judge_raw:
        return mark_review_unavailable(setup, metrics, "judge unavailable")

    try:
        judge_payload = parse_json_object(judge_raw)
    except LLMResponseError as exc:
        return mark_review_unavailable(setup, metrics, f"judge parse failure: {exc}")

    setup.review_trace.append(
        make_trace_entry("judge", llm_clients["judge"].model, judge_payload)
    )
    setup.judge_assessments = parse_assessments(judge_payload.get("assessments"))
    setup.judge_score = clamp_score(judge_payload.get("overall_score"))
    setup.judge_verdict = effective_judge_verdict(
        judge_payload, review_config, setup.setup_type
    )
    extend_quality_issues_from_review(setup, judge_payload)

    if setup.judge_verdict == ReviewVerdict.REJECT:
        metrics.judge_reject_count += 1
        return mark_review_rejected(setup, "judge rejected setup")

    if setup.judge_verdict == ReviewVerdict.CONDITIONAL_ACCEPT:
        # Conditional setups go to PENDING for monitoring, not SKIPPED
        metrics.judge_accept_count += 1
        return mark_review_conditional_accepted(
            setup, "judge accepted as conditional setup"
        )

    if setup.judge_verdict == ReviewVerdict.ACCEPT:
        setup.quality_gate_passed = True
        transition_status_on_accept(setup)
        return setup

    # Judge says REVISE - run refiner loop
    metrics.judge_revise_count += 1
    max_refine_rounds = max(1, int(review_config.get("max_refine_rounds", 1)))
    current_setup = setup

    for _ in range(max_refine_rounds):
        metrics.refine_called_count += 1
        refiner_raw = llm_clients["refiner"].chat(
            build_refiner_prompt(
                evidence_packet, build_setup_payload(current_setup), judge_payload
            ),
            max_tokens=get_role_max_tokens(config, "refiner"),
        )
        if not refiner_raw:
            return mark_review_unavailable(
                current_setup, metrics, "refiner unavailable"
            )

        try:
            refiner_payload = parse_json_object(refiner_raw)
        except LLMResponseError as exc:
            return mark_review_unavailable(
                current_setup, metrics, f"refiner parse failure: {exc}"
            )

        current_setup.review_trace.append(
            make_trace_entry("refiner", llm_clients["refiner"].model, refiner_payload)
        )
        if refiner_payload.get("setup") is None:
            return mark_review_rejected(
                current_setup, refiner_payload.get("summary", "refiner rejected setup")
            )

        try:
            revised_setup = build_trade_setup(refiner_payload["setup"], source, config)
        except Exception as exc:
            return mark_review_unavailable(
                current_setup, metrics, f"refiner build failure: {exc}"
            )

        inherit_review_metadata(current_setup, revised_setup)
        revised_setup.evidence_excerpt = extract_evidence_excerpt(
            transcript_text,
            revised_setup.raw_quote or current_setup.raw_quote,
            int(review_config.get("evidence_window_chars", 1200)),
        )
        revised_setup.review_trace = list(current_setup.review_trace)
        revised_setup.review_trace.append(
            make_trace_entry(
                "refiner_output", llm_clients["refiner"].model, refiner_payload
            )
        )
        extend_quality_issues_from_review(revised_setup, refiner_payload)

        structural_issues = apply_structural_validation(revised_setup, config)
        if structural_issues:
            return mark_review_rejected(
                revised_setup, "refined setup failed deterministic validation"
            )

        if apply_requirement_filters(
            revised_setup,
            min_confidence=config["extraction"].get("min_confidence", 2),
            require_entry=config["extraction"].get("require_entry", True),
            require_condition=config["extraction"].get("require_condition", True),
            require_known_asset=config.get("quality", {}).get(
                "require_known_asset", True
            ),
            allowed_tickers=allowed_trade_tickers,
        ):
            return mark_review_rejected(
                revised_setup, "refined setup failed actionability requirements"
            )

        # Call arbiter
        metrics.arbiter_called_count += 1
        arbiter_raw = llm_clients["arbiter"].chat(
            build_arbiter_prompt(
                evidence_packet,
                setup_payload,
                build_setup_payload(revised_setup),
                judge_payload,
            ),
            max_tokens=get_role_max_tokens(config, "arbiter"),
        )
        if not arbiter_raw:
            return mark_review_unavailable(
                revised_setup, metrics, "arbiter unavailable"
            )

        try:
            arbiter_payload = parse_json_object(arbiter_raw)
        except LLMResponseError as exc:
            return mark_review_unavailable(
                revised_setup, metrics, f"arbiter parse failure: {exc}"
            )

        revised_setup.review_trace.append(
            make_trace_entry("arbiter", llm_clients["arbiter"].model, arbiter_payload)
        )
        if normalize_verdict(arbiter_payload.get("verdict")) == ReviewVerdict.ACCEPT:
            revised_setup.quality_gate_passed = True
            revised_setup.judge_verdict = ReviewVerdict.ACCEPT
            transition_status_on_accept(revised_setup)
            return revised_setup

        return mark_review_rejected(
            revised_setup, arbiter_payload.get("summary", "arbiter rejected setup")
        )

    return mark_review_rejected(
        current_setup, "review could not produce an acceptable setup"
    )


def mark_review_rejected(setup: TradeSetup, reason: str) -> TradeSetup:
    """Mark a setup as rejected by review, updating status and history."""
    old_status = setup.status
    new_status = transition_on_review_rejection(old_status)
    setup.quality_gate_passed = False
    setup.status = new_status
    setup.judge_verdict = ReviewVerdict.REJECT
    setup.quality_issues.append(QualityIssue(code="review_rejected", message=reason))
    setup.status_history.append(
            StatusHistoryEntry(
                timestamp=utc_now(),
                old_status=old_status,
                new_status=new_status,
                changed_by="review_service",
                notes=reason,
            )
        )
    return setup


def mark_review_conditional_accepted(setup: TradeSetup, reason: str) -> TradeSetup:
    """Mark a conditional setup as accepted.

    If the setup has a defined stop loss -> PENDING (actionable for the engine).
    If the setup lacks a stop loss -> MONITORING (for tracking only, not executable).

    The engine should query PENDING setups for execution. MONITORING setups
    can be displayed as informational but should not be auto-executed.
    """
    old_status = setup.status
    if setup.stop_loss.price is None:
        new_status = SetupStatus.MONITORING
        gate_passed = True
        verdict = ReviewVerdict.CONDITIONAL_ACCEPT
        notes = f"{reason} | No stop loss defined — stored as MONITORING (not actionable for engine)."
    else:
        new_status = transition_on_review_accept(old_status)
        gate_passed = True
        verdict = ReviewVerdict.CONDITIONAL_ACCEPT
        notes = reason

    setup.quality_gate_passed = gate_passed
    setup.status = new_status
    setup.setup_type = "conditional"
    setup.judge_verdict = verdict
    setup.quality_issues.append(
        QualityIssue(
            code="monitoring_no_stop_loss",
            message="Conditional setup without defined stop loss — stored as MONITORING for manual review.",
        )
    )
    setup.status_history.append(
        StatusHistoryEntry(
            timestamp=utc_now(),
            old_status=old_status,
            new_status=new_status,
            changed_by="review_service",
            notes=notes,
        )
    )
    return setup


def mark_review_unavailable(
    setup: TradeSetup, metrics: ExtractionMetrics, reason: str
) -> TradeSetup:
    """Mark a setup as review unavailable, updating status, metrics, and history."""
    metrics.review_failure_count += 1
    old_status = setup.status
    new_status = transition_on_review_unavailable(old_status)
    setup.quality_gate_passed = False
    setup.status = new_status
    setup.judge_verdict = ReviewVerdict.UNAVAILABLE
    setup.quality_issues.append(QualityIssue(code="review_unavailable", message=reason))
    setup.review_trace.append(ReviewTraceEntry(stage="review_failure", summary=reason))
    setup.status_history.append(
            StatusHistoryEntry(
                timestamp=utc_now(),
                old_status=old_status,
                new_status=new_status,
                changed_by="review_service",
                notes=reason,
            )
        )
    return setup


def transition_status_on_accept(setup: TradeSetup) -> None:
    """Transition setup status from PENDING_REVIEW to PENDING on review acceptance."""
    old_status = setup.status
    new_status = transition_on_review_accept(old_status)
    setup.status = new_status
    setup.status_history.append(
        StatusHistoryEntry(
            timestamp=utc_now(),
            old_status=old_status,
            new_status=new_status,
            changed_by="review_service",
            notes="review accepted",
        )
    )


def inherit_review_metadata(original: TradeSetup, revised: TradeSetup) -> None:
    """Copy review metadata from original setup to revised setup."""
    revised.extraction_context = original.extraction_context.model_copy(deep=True)
    revised.quality_issues = list(original.quality_issues)
    revised.judge_assessments = list(original.judge_assessments)
    revised.judge_score = original.judge_score
    revised.judge_verdict = original.judge_verdict
    revised.review_trace = list(original.review_trace)


def extend_quality_issues_from_review(setup: TradeSetup, payload: dict) -> None:
    """Add quality issues from a review payload to the setup."""
    issue_codes = payload.get("issue_codes", [])
    if not isinstance(issue_codes, list):
        return
    summary = str(payload.get("summary", "")).strip()
    for code in issue_codes:
        setup.quality_issues.append(
            QualityIssue(
                code=str(code),
                message=summary or f"Review flagged issue: {code}",
            )
        )


def build_setup_payload(setup: TradeSetup) -> dict:
    """Build a payload dict from a setup for LLM prompts."""
    payload = setup.model_dump(mode="json")
    for key in (
        "setup_id",
        "source",
        "status",
        "status_history",
        "extracted_at",
        "updated_at",
        "expires_at",
        "quality_issues",
        "quality_gate_passed",
        "judge_verdict",
        "judge_score",
        "judge_assessments",
        "evidence_excerpt",
        "review_trace",
        "extraction_context",
    ):
        payload.pop(key, None)
    return payload


def drop_after_reconciliation(setup: TradeSetup, reason: str, *, code: str) -> None:
    """Mark a setup as dropped after reconciliation, updating status and history."""
    old_status = setup.status
    new_status = transition_on_review_rejection(old_status)
    setup.quality_gate_passed = False
    setup.status = new_status
    setup.judge_verdict = ReviewVerdict.REJECT
    setup.quality_issues.append(QualityIssue(code=code, message=reason))
    setup.status_history.append(
            StatusHistoryEntry(
                timestamp=utc_now(),
                old_status=old_status,
                new_status=new_status,
                changed_by="review_service",
                notes=reason,
            )
        )
