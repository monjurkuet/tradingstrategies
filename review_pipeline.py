"""
Multi-LLM review pipeline for extracted trade setups.
"""

from __future__ import annotations

from datetime import datetime
from difflib import SequenceMatcher
import logging
import re
from typing import Callable

from asset_scope import get_allowed_trade_tickers
from llm_utils import LLMClient, LLMResponseError, parse_json_object, get_role_max_tokens
from prompts import (
    build_arbiter_prompt,
    build_judge_prompt,
    build_refiner_prompt,
    build_video_reconciler_prompt,
)
from quality import consolidate_setups
from gating import apply_requirement_filters
from schema import (
    ExtractionMetrics,
    QualityIssue,
    ReviewAssessment,
    ReviewTraceEntry,
    ReviewVerdict,
    SetupStatus,
    SourceInfo,
    StatusHistoryEntry,
    TradeSetup,
)
from setup_state import (
    transition_on_review_accept,
    transition_on_review_rejection,
    transition_on_review_unavailable,
)
from validation import apply_structural_validation


logger = logging.getLogger(__name__)

HARD_REJECT_THRESHOLDS = {
    "evidence_alignment": 0.70,
    "commentary_vs_setup": 0.60,
    "trade_structure": 0.60,
    "price_plausibility": 0.50,
}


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
    judge_required = bool(review_config.get("judge_required_for_actionable", True))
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
            setup.quality_gate_passed = True
            setup.judge_verdict = ReviewVerdict.ACCEPT
            reviewed.append(setup)
            continue

        reviewed.append(
            _review_single_setup(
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


def extract_evidence_excerpt(transcript_text: str, raw_quote: str, window_chars: int = 1200) -> str:
    """
    Extract a transcript excerpt around the best match for the quote.
    """
    transcript = transcript_text.strip()
    quote = raw_quote.strip()
    if not transcript:
        return ""
    if not quote:
        return transcript[:window_chars]

    direct_index = transcript.lower().find(quote.lower())
    if direct_index != -1:
        return _window_from_bounds(transcript, direct_index, direct_index + len(quote), window_chars)

    normalized_transcript = _normalize_text(transcript)
    normalized_quote = _normalize_text(quote)
    normalized_index = normalized_transcript.find(normalized_quote)
    if normalized_index != -1:
        approx_ratio = normalized_index / max(len(normalized_transcript), 1)
        original_center = int(len(transcript) * approx_ratio)
        return _window_from_bounds(transcript, original_center, original_center, window_chars)

    window_size = max(len(quote) * 2, min(window_chars, 2000))
    step = max(len(quote) // 3, 250)
    best_ratio = 0.0
    best_bounds = (0, min(window_size, len(transcript)))
    normalized_quote_compact = _normalize_text(quote)

    for start in range(0, max(len(transcript) - window_size + 1, 1), step):
        end = min(start + window_size, len(transcript))
        window = transcript[start:end]
        ratio = SequenceMatcher(None, _normalize_text(window), normalized_quote_compact).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_bounds = (start, end)

    return _window_from_bounds(transcript, best_bounds[0], best_bounds[1], window_chars)


def _review_single_setup(
    setup: TradeSetup,
    transcript_text: str,
    source: SourceInfo,
    llm_clients: dict[str, LLMClient],
    config: dict,
    metrics: ExtractionMetrics,
    build_trade_setup: Callable[[dict, SourceInfo, dict], TradeSetup],
) -> TradeSetup:
    review_config = config["review"]
    allowed_trade_tickers = get_allowed_trade_tickers(config)
    evidence_packet = _build_evidence_packet(setup, source)
    setup_payload = _setup_payload(setup)

    metrics.judge_called_count += 1
    judge_raw = llm_clients["judge"].chat(
        build_judge_prompt(evidence_packet, setup_payload),
        max_tokens=get_role_max_tokens(config, "judge"),
    )
    if not judge_raw:
        return _mark_review_unavailable(setup, metrics, "judge unavailable")

    try:
        judge_payload = parse_json_object(judge_raw)
    except LLMResponseError as exc:
        return _mark_review_unavailable(setup, metrics, f"judge parse failure: {exc}")

    setup.review_trace.append(_make_trace_entry("judge", llm_clients["judge"].model, judge_payload))
    setup.judge_assessments = _parse_assessments(judge_payload.get("assessments"))
    setup.judge_score = _clamp_score(judge_payload.get("overall_score"))
    setup.judge_verdict = _effective_judge_verdict(judge_payload, review_config)
    _extend_quality_issues_from_review(setup, judge_payload)

    if setup.judge_verdict == ReviewVerdict.REJECT:
        metrics.judge_reject_count += 1
        return _mark_review_rejected(setup, "judge rejected setup")

    if setup.judge_verdict == ReviewVerdict.ACCEPT:
        setup.quality_gate_passed = True
        _transition_status_on_accept(setup)
        return setup

    metrics.judge_revise_count += 1
    max_refine_rounds = max(1, int(review_config.get("max_refine_rounds", 1)))
    current_setup = setup

    for _ in range(max_refine_rounds):
        metrics.refine_called_count += 1
        refiner_raw = llm_clients["refiner"].chat(
            build_refiner_prompt(evidence_packet, _setup_payload(current_setup), judge_payload),
            max_tokens=get_role_max_tokens(config, "refiner"),
        )
        if not refiner_raw:
            return _mark_review_unavailable(current_setup, metrics, "refiner unavailable")

        try:
            refiner_payload = parse_json_object(refiner_raw)
        except LLMResponseError as exc:
            return _mark_review_unavailable(current_setup, metrics, f"refiner parse failure: {exc}")

        current_setup.review_trace.append(_make_trace_entry("refiner", llm_clients["refiner"].model, refiner_payload))
        if refiner_payload.get("setup") is None:
            return _mark_review_rejected(current_setup, refiner_payload.get("summary", "refiner rejected setup"))

        try:
            revised_setup = build_trade_setup(refiner_payload["setup"], source, config)
        except Exception as exc:
            return _mark_review_unavailable(current_setup, metrics, f"refiner build failure: {exc}")

        _inherit_review_metadata(current_setup, revised_setup)
        revised_setup.evidence_excerpt = extract_evidence_excerpt(
            transcript_text,
            revised_setup.raw_quote or current_setup.raw_quote,
            int(review_config.get("evidence_window_chars", 1200)),
        )
        revised_setup.review_trace = list(current_setup.review_trace)
        revised_setup.review_trace.append(_make_trace_entry("refiner_output", llm_clients["refiner"].model, refiner_payload))
        _extend_quality_issues_from_review(revised_setup, refiner_payload)

        structural_issues = apply_structural_validation(revised_setup, config)
        if structural_issues:
            return _mark_review_rejected(revised_setup, "refined setup failed deterministic validation")

        if apply_requirement_filters(
            revised_setup,
            min_confidence=config["extraction"].get("min_confidence", 2),
            require_entry=config["extraction"].get("require_entry", True),
            require_condition=config["extraction"].get("require_condition", True),
            require_known_asset=config.get("quality", {}).get("require_known_asset", True),
            allowed_tickers=allowed_trade_tickers,
        ):
            return _mark_review_rejected(revised_setup, "refined setup failed actionability requirements")

        metrics.arbiter_called_count += 1
        arbiter_raw = llm_clients["arbiter"].chat(
            build_arbiter_prompt(evidence_packet, setup_payload, _setup_payload(revised_setup), judge_payload),
            max_tokens=get_role_max_tokens(config, "arbiter"),
        )
        if not arbiter_raw:
            return _mark_review_unavailable(revised_setup, metrics, "arbiter unavailable")

        try:
            arbiter_payload = parse_json_object(arbiter_raw)
        except LLMResponseError as exc:
            return _mark_review_unavailable(revised_setup, metrics, f"arbiter parse failure: {exc}")

    revised_setup.review_trace.append(_make_trace_entry("arbiter", llm_clients["arbiter"].model, arbiter_payload))
    if _normalize_verdict(arbiter_payload.get("verdict")) == ReviewVerdict.ACCEPT:
        revised_setup.quality_gate_passed = True
        revised_setup.judge_verdict = ReviewVerdict.ACCEPT
        _transition_status_on_accept(revised_setup)
        return revised_setup

    return _mark_review_rejected(revised_setup, arbiter_payload.get("summary", "arbiter rejected setup"))

    return _mark_review_rejected(current_setup, "review could not produce an acceptable setup")


def _run_video_reconciler(
    setups: list[TradeSetup],
    source: SourceInfo,
    llm_clients: dict[str, LLMClient],
    config: dict,
    metrics: ExtractionMetrics,
) -> list[TradeSetup]:
    accepted = [setup for setup in setups if setup.quality_gate_passed and setup.status != SetupStatus.SKIPPED]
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
            "setup_id": setup.setup_id,
            "ticker": setup.asset.ticker,
            "direction": setup.direction.value,
            "judge_score": setup.judge_score,
            "raw_quote": setup.raw_quote,
            "evidence_excerpt": setup.evidence_excerpt,
            "setup": _setup_payload(setup),
        }
        for setup in accepted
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

    by_id = {setup.setup_id: setup for setup in accepted}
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
        setup.review_trace.append(_make_trace_entry("video_reconciler", llm_clients["arbiter"].model, decision))
        if action == "drop":
            metrics.video_reconciler_drop_count += 1
            _drop_after_reconciliation(
                setup,
                decision.get("reason", "video reconciler dropped setup"),
                code="video_reconciler_dropped",
            )

    for setup_id, setup in by_id.items():
        if setup_id not in decided_ids:
            _drop_after_reconciliation(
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
    accepted = [setup for setup in setups if setup.quality_gate_passed and setup.status != SetupStatus.SKIPPED]
    other = [setup for setup in setups if not (setup.quality_gate_passed and setup.status != SetupStatus.SKIPPED)]
    reconciled, deduplicated_count = consolidate_setups(accepted, config)
    metrics.deduplicated_setup_count += deduplicated_count
    return reconciled + other


def _apply_post_review_cap(setups: list[TradeSetup], config: dict, metrics: ExtractionMetrics) -> None:
    max_setups = int(config["extraction"].get("max_setups_per_video", 20))
    accepted = [setup for setup in setups if setup.quality_gate_passed and setup.status != SetupStatus.SKIPPED]
    if len(accepted) <= max_setups:
        return

    metrics.cap_triggered = True
    accepted.sort(key=lambda setup: (
        setup.judge_score if setup.judge_score is not None else -1.0,
        setup.confidence,
    ), reverse=True)
    for setup in accepted[max_setups:]:
        _drop_after_reconciliation(
            setup,
            "post-review cap exceeded",
            code="post_review_cap_dropped",
        )


def _fail_closed_reconciler(setups: list[TradeSetup], metrics: ExtractionMetrics, reason: str) -> list[TradeSetup]:
    for setup in setups:
        if setup.quality_gate_passed and setup.status != SetupStatus.SKIPPED:
            _mark_review_unavailable(setup, metrics, reason)
    return setups


def _transition_status_on_accept(setup: TradeSetup) -> None:
    """Transition setup status from PENDING_REVIEW to PENDING on review acceptance."""
    old_status = setup.status
    new_status = transition_on_review_accept(old_status)
    setup.status = new_status
    setup.status_history.append(
        StatusHistoryEntry(
            timestamp=datetime.utcnow(),
            old_status=old_status,
            new_status=new_status,
            changed_by="review_pipeline",
            notes="review accepted",
        )
    )


def _drop_after_reconciliation(setup: TradeSetup, reason: str, *, code: str) -> None:
    old_status = setup.status
    new_status = transition_on_review_rejection(old_status)
    setup.quality_gate_passed = False
    setup.status = new_status
    setup.judge_verdict = ReviewVerdict.REJECT
    setup.quality_issues.append(QualityIssue(code=code, message=reason))
    setup.status_history.append(
        StatusHistoryEntry(
            timestamp=datetime.utcnow(),
            old_status=old_status,
            new_status=new_status,
            changed_by="review_pipeline",
            notes=reason,
        )
    )


def _mark_review_rejected(setup: TradeSetup, reason: str) -> TradeSetup:
    old_status = setup.status
    new_status = transition_on_review_rejection(old_status)
    setup.quality_gate_passed = False
    setup.status = new_status
    setup.judge_verdict = ReviewVerdict.REJECT
    setup.quality_issues.append(QualityIssue(code="review_rejected", message=reason))
    setup.status_history.append(
        StatusHistoryEntry(
            timestamp=datetime.utcnow(),
            old_status=old_status,
            new_status=new_status,
            changed_by="review_pipeline",
            notes=reason,
        )
    )
    return setup


def _mark_review_unavailable(setup: TradeSetup, metrics: ExtractionMetrics, reason: str) -> TradeSetup:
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
            timestamp=datetime.utcnow(),
            old_status=old_status,
            new_status=new_status,
            changed_by="review_pipeline",
            notes=reason,
        )
    )
    return setup


def _inherit_review_metadata(original: TradeSetup, revised: TradeSetup) -> None:
    revised.extraction_context = original.extraction_context.model_copy(deep=True)
    revised.quality_issues = list(original.quality_issues)
    revised.judge_assessments = list(original.judge_assessments)
    revised.judge_score = original.judge_score
    revised.judge_verdict = original.judge_verdict
    revised.review_trace = list(original.review_trace)


def _build_evidence_packet(setup: TradeSetup, source: SourceInfo) -> dict:
    return {
        "video_id": source.video_id,
        "video_title": source.video_title,
        "channel_title": source.channel_title,
        "published_at": source.published_at.isoformat() if source.published_at else None,
        "raw_quote": setup.raw_quote,
        "evidence_excerpt": setup.evidence_excerpt,
    }


def _setup_payload(setup: TradeSetup) -> dict:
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


def _parse_assessments(raw_assessments) -> list[ReviewAssessment]:
    assessments: list[ReviewAssessment] = []
    if not isinstance(raw_assessments, list):
        return assessments
    for item in raw_assessments:
        if not isinstance(item, dict):
            continue
        assessments.append(ReviewAssessment(
            criterion=str(item.get("criterion", "")),
            score=_clamp_score(item.get("score")) or 0.0,
            rationale=str(item.get("rationale", "")),
        ))
    return assessments


def _make_trace_entry(stage: str, model: str, payload: dict) -> ReviewTraceEntry:
    issue_codes = payload.get("issue_codes", [])
    if not isinstance(issue_codes, list):
        issue_codes = []
    return ReviewTraceEntry(
        stage=stage,
        model=model,
        verdict=_normalize_verdict(payload.get("verdict")),
        overall_score=_clamp_score(payload.get("overall_score")),
        summary=str(payload.get("summary", "")),
        issue_codes=[str(code) for code in issue_codes],
        details={key: value for key, value in payload.items() if key not in {"summary"}},
    )


def _extend_quality_issues_from_review(setup: TradeSetup, payload: dict) -> None:
    issue_codes = payload.get("issue_codes", [])
    if not isinstance(issue_codes, list):
        return
    summary = str(payload.get("summary", "")).strip()
    for code in issue_codes:
        setup.quality_issues.append(QualityIssue(
            code=str(code),
            message=summary or f"Review flagged issue: {code}",
        ))


def _effective_judge_verdict(payload: dict, review_config: dict) -> ReviewVerdict:
    verdict = _normalize_verdict(payload.get("verdict"))
    overall_score = _clamp_score(payload.get("overall_score")) or 0.0
    assessments = _parse_assessments(payload.get("assessments"))
    assessment_scores = {assessment.criterion: assessment.score for assessment in assessments}

    hard_reject_thresholds = {
        **HARD_REJECT_THRESHOLDS,
        "actionability_completeness": float(review_config.get("min_actionability_completeness", 0.75)),
    }
    for criterion, threshold in hard_reject_thresholds.items():
        if assessment_scores.get(criterion, 1.0) < threshold:
            return ReviewVerdict.REJECT

    if verdict == ReviewVerdict.REJECT or overall_score < float(review_config.get("setup_reject_threshold", 0.65)):
        return ReviewVerdict.REJECT

    if verdict == ReviewVerdict.ACCEPT and overall_score >= float(review_config.get("setup_accept_threshold", 0.85)):
        return ReviewVerdict.ACCEPT

    return ReviewVerdict.REVISE


def _normalize_verdict(raw_verdict) -> ReviewVerdict:
    try:
        return ReviewVerdict(str(raw_verdict).lower())
    except ValueError:
        return ReviewVerdict.UNAVAILABLE


def _clamp_score(raw_score) -> float | None:
    try:
        value = float(raw_score)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(1.0, value))


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", value.lower())).strip()


def _window_from_bounds(transcript: str, start: int, end: int, window_chars: int) -> str:
    center = (start + end) // 2
    half_window = max(window_chars // 2, 1)
    excerpt_start = max(0, center - half_window)
    excerpt_end = min(len(transcript), center + half_window)
    return transcript[excerpt_start:excerpt_end].strip()
