"""
Phase 2 — Send transcripts to the LLM and extract structured trade setups.
Handles chunking for long transcripts and merges results across chunks.
"""

import json
import logging

from asset_scope import get_allowed_trade_tickers
from fetch_videos import VideoWithTranscript
from gating import apply_requirement_filters
from llm_utils import (
    LLMClient,
    LLMResponseError,
    build_llm_client,
    get_role_max_tokens,
    parse_json_object,
)
from llm_utils import (
    extract_json_text as _extract_json_text,  # noqa: F401 — re-exported for tests
)
from prompts import build_extraction_prompt, build_merge_prompt
from review_pipeline import run_review_pipeline
from schema import (
    ExtractionContext,
    ExtractionMetrics,
    ExtractionResult,
    QualityIssue,
    SetupStatus,
    SourceInfo,
    TradeSetup,
)
from setup_parser import build_trade_setup
from validation import apply_structural_validation

logger = logging.getLogger(__name__)
FALLBACK_REASON_LLM_CALL_FAILED = "LLM call failed"

COMMENTARY_PATTERNS = [
    (r"\bwould\s+I\s+buy\s+today\?\s*no\b", "commentary_buy_today_disclaimer"),
    (r"\bit['\s]?s\s+not\s+there\s+just\s+yet\b", "commentary_not_there_yet"),
    (
        r"\bI\s+am\s+not\s+in\s+a?\s*(short|long)\s+from\s+this\s+zone\b",
        "commentary_existing_position",
    ),
    (
        r"\balready\s+(long|short)\s+from\s+the\s+(lows?|highs?)\b",
        "commentary_existing_position",
    ),
    (r"\bI\s+follow(ed)?\s+my\s+plan\b", "commentary_past_tense_recap"),
    (r"\b(it\s+)?work(ed)?\s+perfectly\b", "commentary_victory_lap"),
    (r"\bwe\s+(took|closed|exited)\s+this\s+trade\b", "commentary_historical_trade"),
    (r"\bTA\s*101\b", "commentary_educational"),
    (r"\bhow\s+to\s+trade\s+.*\s+with\s+VWAP\b", "commentary_tutorial"),
    (r"\bhere\s+is\s+how\s+to\s+trade\b", "commentary_tutorial"),
    (r"\blong\s+from\s+the\s+(lows?|highs?)\b", "commentary_existing_position"),
    (r"\bI\s+wouldn?['\s]?t\s+buy\s+here\b", "commentary_buy_disclaimer"),
    (r"\bwatching\s+(but|and|so)\s+.+(no|not)\b", "commentary_watching_but"),
]


def _is_commentary_setup(setup: TradeSetup) -> bool:
    """
    Detect setups that are clearly commentary/recap/educational rather than fresh actionable trades.
    Returns True and appends a quality issue if the setup looks like commentary.
    """
    haystack = " ".join(
        part
        for part in [
            setup.raw_quote,
            setup.analyst_notes,
            " ".join(setup.trigger_conditions) if setup.trigger_conditions else None,
            " ".join(setup.invalidation_conditions)
            if setup.invalidation_conditions
            else None,
            " ".join(setup.validation_conditions)
            if setup.validation_conditions
            else None,
        ]
        if part
    ).lower()

    for pattern, code in COMMENTARY_PATTERNS:
        import re

        if re.search(pattern, haystack, re.IGNORECASE):
            setup.quality_issues.append(
                QualityIssue(code=code, message=f"Commentary pattern detected: {code}")
            )
            setup.status = SetupStatus.SKIPPED
            return True
    return False


def _parse_extraction_payload(raw_response: str) -> tuple[list[dict], str]:
    data = parse_json_object(raw_response)

    raw_setups = data.get("setups", [])
    if not isinstance(raw_setups, list):
        raise LLMResponseError("Response field 'setups' must be a list")

    extraction_notes = data.get("extraction_notes")
    notes = str(extraction_notes).strip() if extraction_notes else ""
    return raw_setups, notes


def chunk_transcript(
    text: str, chunk_size: int = 12000, overlap: int = 500
) -> list[str]:
    """
    Split a long transcript into overlapping chunks.
    Tries to split at sentence boundaries (period + space).
    """
    if len(text) <= chunk_size:
        return [text]

    chunks = []
    start = 0

    while start < len(text):
        end = start + chunk_size

        if end >= len(text):
            chunks.append(text[start:])
            break

        # Try to find a clean sentence boundary near end
        boundary = text.rfind(". ", start, end)
        if boundary > start + chunk_size // 2:
            end = boundary + 2  # Include the period and space

        chunks.append(text[start:end])
        start = end - overlap  # Overlap to avoid missing setups at chunk boundaries
        start = max(start, 0)

    logger.debug(f"Split {len(text):,} char transcript into {len(chunks)} chunks")
    return chunks


def parse_llm_response(
    raw: str,
    video_id: str,
    source: SourceInfo,
    transcript_text: str,
    config: dict,
    llm_clients: dict[str, LLMClient],
    *,
    extraction_path: str,
    merge_attempted: bool = False,
) -> tuple[list[TradeSetup], ExtractionMetrics]:
    """
    Parse LLM JSON response into validated TradeSetup objects.
    Gracefully handles partial or malformed responses.
    """
    setups = []
    min_conf = config["extraction"].get("min_confidence", 2)
    require_entry = config["extraction"].get("require_entry", True)
    require_condition = config["extraction"].get("require_condition", True)
    max_setups = config["extraction"].get("max_setups_per_video", 20)
    pathological_max_setups = int(
        config["extraction"].get(
            "pathological_max_setups_per_video", max(max_setups * 5, 100)
        )
    )
    allowed_trade_tickers = get_allowed_trade_tickers(config)
    metrics = ExtractionMetrics(
        extraction_path=extraction_path,
        merge_attempted=merge_attempted,
    )

    try:
        raw_setups, _ = _parse_extraction_payload(raw)
    except LLMResponseError as e:
        logger.error(f"Failed to parse LLM JSON for {video_id}: {e}\nRaw: {raw[:500]}")
        return [], metrics

    metrics.raw_setup_count = len(raw_setups)

    if len(raw_setups) > pathological_max_setups:
        logger.warning(
            "LLM returned %s setups for %s — capping at pathological limit %s before review",
            len(raw_setups),
            video_id,
            pathological_max_setups,
        )
        raw_setups = raw_setups[:pathological_max_setups]
        metrics.cap_triggered = True

    metrics.setup_count_after_cap = len(raw_setups)

    extraction_context = ExtractionContext(
        extraction_path=metrics.extraction_path,
        raw_setup_count=metrics.raw_setup_count,
        setup_count_after_cap=metrics.setup_count_after_cap,
        cap_triggered=metrics.cap_triggered,
        merge_attempted=metrics.merge_attempted,
    )

    for raw_setup in raw_setups:
        try:
            setup = build_trade_setup(raw_setup, source, config)
            setup.extraction_context = extraction_context.model_copy(deep=True)

            if _is_commentary_setup(setup):
                logger.debug(
                    "Skipping commentary setup for %s: %s",
                    setup.asset.ticker,
                    ", ".join(issue.code for issue in setup.quality_issues),
                )
                metrics.skipped_setup_count += 1
                setups.append(setup)
                continue

            structural_issues = apply_structural_validation(setup, config)
            metrics.validation_issue_count += len(structural_issues)
            was_skipped = bool(structural_issues)

            if apply_requirement_filters(
                setup,
                min_confidence=min_conf,
                require_entry=require_entry,
                require_condition=require_condition,
                require_known_asset=config.get("quality", {}).get(
                    "require_known_asset", True
                ),
                allowed_tickers=allowed_trade_tickers,
            ):
                was_skipped = True

            if was_skipped:
                logger.debug(
                    "Skipping setup %s due to quality filters: %s",
                    setup.asset.ticker,
                    ", ".join(issue.code for issue in setup.quality_issues),
                )
                metrics.skipped_setup_count += 1

            setups.append(setup)

        except Exception as e:
            logger.warning(f"Error building TradeSetup from {raw_setup}: {e}")
            continue

    setups = run_review_pipeline(
        setups,
        transcript_text,
        source,
        llm_clients,
        config,
        metrics,
        build_trade_setup,
    )
    _finalize_metrics(setups, metrics, config)
    return setups, metrics


def _finalize_metrics(
    setups: list[TradeSetup], metrics: ExtractionMetrics, config: dict
) -> None:
    min_conf = config["extraction"].get("min_confidence", 2)
    require_entry = config["extraction"].get("require_entry", True)
    require_condition = config["extraction"].get("require_condition", True)
    metrics.final_setup_count = len(setups)
    metrics.skipped_setup_count = sum(
        1 for setup in setups if setup.status == SetupStatus.SKIPPED
    )
    metrics.actionable_setup_count = sum(
        1
        for setup in setups
        if setup.is_actionable(
            min_confidence=min_conf,
            require_entry=require_entry,
            require_condition=require_condition,
        )
    )


def _build_result(
    video: VideoWithTranscript,
    llm_client: LLMClient,
    setups: list[TradeSetup],
    extraction_notes: str,
    chunks_processed: int,
    metrics: ExtractionMetrics,
) -> ExtractionResult:
    logger.info(
        "  Done: %s setups total, %s actionable, %s skipped, %s deduplicated",
        metrics.final_setup_count,
        metrics.actionable_setup_count,
        metrics.skipped_setup_count,
        metrics.deduplicated_setup_count,
    )

    return ExtractionResult(
        video_id=video.video_id,
        video_title=video.title,
        channel_title=video.channel_title,
        setups=setups,
        extraction_notes=extraction_notes,
        llm_model_used=llm_client.model,
        transcript_length_chars=video.transcript_length,
        chunks_processed=chunks_processed,
        metrics=metrics,
    )


def _single_call_capable(config: dict, video: VideoWithTranscript) -> bool:
    extraction_config = config.get("extraction", {})
    strategy = extraction_config.get("strategy", "chunked")
    single_call_max_chars = extraction_config.get("single_call_max_chars", 0)
    return (
        strategy == "single_call_first"
        and isinstance(single_call_max_chars, int)
        and video.transcript_length <= single_call_max_chars
    )


def _run_chunked_extraction(
    video: VideoWithTranscript,
    config: dict,
    source: SourceInfo,
    extractor_client: LLMClient,
    max_tokens: int,
    path_label: str,
    llm_clients: dict[str, LLMClient],
) -> ExtractionResult:
    logger.info(f"  Extraction path: {path_label}")
    chunk_size = config["extraction"].get("chunk_size_chars", 12000)
    chunk_overlap = config["extraction"].get("chunk_overlap_chars", 500)
    chunks = chunk_transcript(video.transcript_text, chunk_size, chunk_overlap)
    all_raw_setups = []
    extraction_notes_parts = []

    for i, chunk in enumerate(chunks, 1):
        logger.info(f"  LLM call {i}/{len(chunks)} ({len(chunk):,} chars)")
        messages = build_extraction_prompt(
            chunk, video.title, i, len(chunks), config=config
        )
        raw_response = extractor_client.chat(messages, max_tokens=max_tokens)

        if not raw_response:
            logger.warning(f"  LLM returned nothing for chunk {i}")
            continue

        try:
            chunk_setups, extraction_notes = _parse_extraction_payload(raw_response)
            all_raw_setups.extend(chunk_setups)
            if extraction_notes:
                extraction_notes_parts.append(f"[Chunk {i}] {extraction_notes}")
            logger.info(f"  Chunk {i}: found {len(chunk_setups)} setups")
        except LLMResponseError:
            logger.warning(f"  Chunk {i}: JSON parse error")
            continue

    if len(chunks) > 1 and all_raw_setups:
        logger.info(
            f"  Running merge pass on {len(all_raw_setups)} total setups across {len(chunks)} chunks"
        )
        chunk_results = [
            {
                "setups": all_raw_setups,
                "extraction_notes": " | ".join(extraction_notes_parts),
            }
        ]
        merge_messages = build_merge_prompt(chunk_results)
        merged_raw = extractor_client.chat(merge_messages, max_tokens=max_tokens)

        if merged_raw:
            try:
                all_raw_setups, extraction_notes = _parse_extraction_payload(merged_raw)
                if extraction_notes:
                    extraction_notes_parts = [extraction_notes]
            except LLMResponseError:
                logger.warning("  Merge pass JSON error — using unmerged results")

    combined_json = json.dumps({"setups": all_raw_setups})
    setups, metrics = parse_llm_response(
        combined_json,
        video.video_id,
        source,
        video.transcript_text,
        config,
        llm_clients,
        extraction_path=path_label,
        merge_attempted=len(chunks) > 1 and bool(all_raw_setups),
    )
    return _build_result(
        video,
        extractor_client,
        setups,
        " | ".join(extraction_notes_parts),
        len(chunks),
        metrics,
    )


def _run_single_call_extraction(
    video: VideoWithTranscript,
    llm_client: LLMClient,
    config: dict,
    source: SourceInfo,
    max_tokens: int,
    llm_clients: dict[str, LLMClient],
) -> ExtractionResult | None:
    logger.info("  Extraction path: single_call")
    messages = build_extraction_prompt(
        video.transcript_text, video.title, config=config
    )
    raw_response = llm_client.chat(messages, max_tokens=max_tokens)

    if not raw_response:
        logger.warning(
            f"  Extraction path: single_call_fallback_to_chunked ({FALLBACK_REASON_LLM_CALL_FAILED})"
        )
        return None

    try:
        raw_setups, extraction_notes = _parse_extraction_payload(raw_response)
    except LLMResponseError as exc:
        logger.warning(f"  Extraction path: single_call_fallback_to_chunked ({exc})")
        return None

    combined_json = json.dumps({"setups": raw_setups})
    setups, metrics = parse_llm_response(
        combined_json,
        video.video_id,
        source,
        video.transcript_text,
        config,
        llm_clients,
        extraction_path="single_call",
        merge_attempted=False,
    )
    return _build_result(video, llm_client, setups, extraction_notes, 1, metrics)


def analyze_transcript(
    video: VideoWithTranscript,
    llm_clients: dict[str, LLMClient] | LLMClient,
    config: dict,
) -> ExtractionResult:
    """
    Full analysis pipeline for one video transcript.
    Chunks if needed, calls LLM, merges results.
    """
    llm_clients = _coerce_llm_clients(llm_clients)
    extractor_client = llm_clients["extractor"]
    max_tokens = get_role_max_tokens(config, "extractor")

    source = SourceInfo(
        video_id=video.video_id,
        video_title=video.title,
        channel_id=video.channel_id,
        channel_title=video.channel_title,
        published_at=video.published_at,
        video_url=video.video_url,
    )

    logger.info(
        f"Analyzing: [{video.video_id}] {video.title[:60]} ({video.transcript_length:,} chars)"
    )

    if _single_call_capable(config, video):
        result = _run_single_call_extraction(
            video, extractor_client, config, source, max_tokens, llm_clients
        )
        if result is not None:
            return result
        return _run_chunked_extraction(
            video,
            config,
            source,
            extractor_client,
            max_tokens,
            path_label="single_call_fallback_to_chunked",
            llm_clients=llm_clients,
        )

    return _run_chunked_extraction(
        video,
        config,
        source,
        extractor_client,
        max_tokens,
        path_label="chunked",
        llm_clients=llm_clients,
    )


def analyze_all_videos(
    videos: list[VideoWithTranscript],
    config: dict,
) -> list[ExtractionResult]:
    """
    Analyze all videos and return extraction results.
    """
    llm_clients = {
        role: build_llm_client(config, role)
        for role in ("extractor", "judge", "refiner", "arbiter")
    }

    results = []
    for i, video in enumerate(videos, 1):
        logger.info(f"\n[{i}/{len(videos)}] Processing video...")
        try:
            result = analyze_transcript(video, llm_clients, config)
            results.append(result)
        except Exception as e:
            logger.error(f"Error analyzing {video.video_id}: {e}")
            # Append empty result so we don't lose track of the video
            results.append(
                ExtractionResult(
                    video_id=video.video_id,
                    video_title=video.title,
                    channel_title=video.channel_title,
                    extraction_notes=f"Error: {e}",
                )
            )

    total_setups = sum(len(r.setups) for r in results)
    total_actionable = sum(r.metrics.actionable_setup_count for r in results)
    logger.info(
        f"\nAnalysis complete: {len(results)} videos, {total_setups} setups ({total_actionable} actionable)"
    )
    return results


def _coerce_llm_clients(
    llm_clients: dict[str, LLMClient] | LLMClient,
) -> dict[str, LLMClient]:
    if isinstance(llm_clients, dict):
        return llm_clients
    return {role: llm_clients for role in ("extractor", "judge", "refiner", "arbiter")}
