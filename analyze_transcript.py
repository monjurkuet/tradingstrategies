"""
Phase 2 — Send transcripts to the LLM and extract structured trade setups.
Handles chunking for long transcripts and merges results across chunks.
"""

import json
import logging
import re
import time
from datetime import datetime, timedelta
from typing import Optional

import httpx

from config import normalize_llm_base_url
from fetch_videos import VideoWithTranscript
from prompts import build_extraction_prompt, build_merge_prompt
from schema import (
    TradeSetup, ExtractionResult, AssetInfo, AssetType,
    Direction, Timeframe, PriceEntry, TakeProfit, StopLoss,
    EntryType, StopType, SetupStatus, SourceInfo
)

logger = logging.getLogger(__name__)
FALLBACK_REASON_LLM_CALL_FAILED = "LLM call failed"


class LLMClient:
    """OpenAI-compatible client for the custom LLM endpoint."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout: int = 120,
        temperature: float = 0.1,
        max_retries: int = 2,
        retry_backoff_seconds: float = 2.0,
    ):
        self.base_url = normalize_llm_base_url(base_url)
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.temperature = temperature
        self.max_retries = max(0, max_retries)
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def chat(self, messages: list[dict], max_tokens: int = 4096) -> Optional[str]:
        """
        Call the OpenAI-compatible /v1/chat/completions endpoint.
        Returns the assistant's message content or None on failure.
        """
        url = f"{self.base_url}/v1/chat/completions"
        payload = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": self.temperature,
            "response_format": {"type": "json_object"},
        }

        total_attempts = self.max_retries + 1

        for attempt in range(1, total_attempts + 1):
            try:
                with httpx.Client(timeout=self.timeout) as client:
                    resp = client.post(url, json=payload, headers=self._headers())
                    resp.raise_for_status()
                    data = resp.json()
                    content = data["choices"][0]["message"]["content"]
                    return content
            except httpx.HTTPStatusError as e:
                status_code = e.response.status_code
                is_retryable = status_code == 429 or status_code >= 500
                if is_retryable and attempt < total_attempts:
                    logger.warning(
                        "LLM HTTP error %s on attempt %s/%s; retrying.",
                        status_code,
                        attempt,
                        total_attempts,
                    )
                    time.sleep(self.retry_backoff_seconds * attempt)
                    continue
                logger.error(f"LLM HTTP error: {status_code} — {e.response.text[:300]}")
                return None
            except (httpx.TimeoutException, httpx.RequestError) as e:
                if attempt < total_attempts:
                    logger.warning(
                        "LLM call failed on attempt %s/%s: %s; retrying.",
                        attempt,
                        total_attempts,
                        e,
                    )
                    time.sleep(self.retry_backoff_seconds * attempt)
                    continue
                logger.error(f"LLM call failed: {e}")
                return None
            except Exception as e:
                logger.error(f"LLM call failed: {e}")
                return None


def _extract_json_text(raw: str) -> Optional[str]:
    """
    Normalize provider responses that wrap JSON in code fences or extra prose.
    """
    text = raw.strip()
    if not text:
        return None

    candidates = [text]

    fence_match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL | re.IGNORECASE)
    if fence_match:
        candidates.append(fence_match.group(1).strip())

    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        candidates.append(text[first_brace:last_brace + 1].strip())

    for candidate in candidates:
        try:
            json.loads(candidate)
            return candidate
        except json.JSONDecodeError:
            continue

    return None


class LLMResponseError(ValueError):
    """Raised when an LLM response cannot be parsed into the expected schema."""


def _parse_extraction_payload(raw_response: str) -> tuple[list[dict], str]:
    json_text = _extract_json_text(raw_response)
    if json_text is None:
        raise LLMResponseError("No valid JSON object found")

    try:
        data = json.loads(json_text)
    except json.JSONDecodeError as exc:
        raise LLMResponseError(str(exc)) from exc

    raw_setups = data.get("setups", [])
    if not isinstance(raw_setups, list):
        raise LLMResponseError("Response field 'setups' must be a list")

    extraction_notes = data.get("extraction_notes")
    notes = str(extraction_notes).strip() if extraction_notes else ""
    return raw_setups, notes


def chunk_transcript(text: str, chunk_size: int = 12000, overlap: int = 500) -> list[str]:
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


def parse_llm_response(raw: str, video_id: str, source: SourceInfo, config: dict) -> list[TradeSetup]:
    """
    Parse LLM JSON response into validated TradeSetup objects.
    Gracefully handles partial or malformed responses.
    """
    setups = []
    min_conf = config["extraction"].get("min_confidence", 2)
    require_entry = config["extraction"].get("require_entry", True)
    require_condition = config["extraction"].get("require_condition", True)
    max_setups = config["extraction"].get("max_setups_per_video", 20)

    try:
        raw_setups, _ = _parse_extraction_payload(raw)
    except LLMResponseError as e:
        logger.error(f"Failed to parse LLM JSON for {video_id}: {e}\nRaw: {raw[:500]}")
        return []

    if len(raw_setups) > max_setups:
        logger.warning(f"LLM returned {len(raw_setups)} setups for {video_id} — capping at {max_setups} (possible hallucination)")
        raw_setups = raw_setups[:max_setups]

    for raw_setup in raw_setups:
        try:
            setup = _build_trade_setup(raw_setup, source, config)

            # Quality filters
            if setup.confidence < min_conf:
                logger.debug(f"Skipping low-confidence setup: {setup.asset.ticker} conf={setup.confidence}")
                setup.status = SetupStatus.SKIPPED
                # Still save skipped setups for transparency
                setups.append(setup)
                continue

            if require_entry and not setup.is_actionable(min_conf):
                logger.debug(f"Skipping non-actionable setup: {setup.asset.ticker}")
                setup.status = SetupStatus.SKIPPED
                setups.append(setup)
                continue

            setups.append(setup)

        except Exception as e:
            logger.warning(f"Error building TradeSetup from {raw_setup}: {e}")
            continue

    return setups


def _build_trade_setup(raw: dict, source: SourceInfo, config: dict) -> TradeSetup:
    """Convert raw LLM dict into a validated TradeSetup."""
    expiry_days = config["storage"].get("setup_expiry_days", 30)

    # Asset
    asset = AssetInfo(
        ticker=str(raw.get("ticker", "UNKNOWN")).upper(),
        asset_type=AssetType(raw.get("asset_type", "unknown")),
        full_name=raw.get("full_name"),
    )

    # Direction
    direction_str = str(raw.get("direction", "watch")).lower()
    try:
        direction = Direction(direction_str)
    except ValueError:
        direction = Direction.WATCH

    # Timeframe
    tf_str = str(raw.get("timeframe", "unknown")).lower()
    try:
        timeframe = Timeframe(tf_str)
    except ValueError:
        timeframe = Timeframe.UNKNOWN

    # Entry
    entry_raw = raw.get("entry", {})
    if not isinstance(entry_raw, dict):
        entry_raw = {}
    
    try:
        entry_type = EntryType(entry_raw.get("entry_type", "unknown"))
    except ValueError:
        entry_type = EntryType.UNKNOWN

    entry = PriceEntry(
        price=_safe_float(entry_raw.get("price")),
        zone_low=_safe_float(entry_raw.get("zone_low")),
        zone_high=_safe_float(entry_raw.get("zone_high")),
        entry_type=entry_type,
        notes=entry_raw.get("notes", ""),
    )

    # Targets
    targets = []
    for t in raw.get("targets", []):
        price = _safe_float(t.get("price"))
        if price:
            targets.append(TakeProfit(
                price=price,
                label=str(t.get("label", f"TP{len(targets)+1}")),
                partial_exit_pct=_safe_float(t.get("partial_exit_pct")),
            ))

    # Stop loss
    sl_raw = raw.get("stop_loss", {})
    if not isinstance(sl_raw, dict):
        sl_raw = {}
    
    try:
        stop_type = StopType(sl_raw.get("stop_type", "unknown"))
    except ValueError:
        stop_type = StopType.UNKNOWN

    stop_loss = StopLoss(
        price=_safe_float(sl_raw.get("price")),
        stop_type=stop_type,
        notes=sl_raw.get("notes", ""),
    )

    # Conditions — ensure they are lists of strings
    def clean_conditions(raw_val) -> list[str]:
        if isinstance(raw_val, list):
            return [str(c) for c in raw_val if c]
        if isinstance(raw_val, str) and raw_val:
            return [raw_val]
        return []

    return TradeSetup(
        source=source,
        asset=asset,
        direction=direction,
        timeframe=timeframe,
        entry=entry,
        targets=targets,
        stop_loss=stop_loss,
        trigger_conditions=clean_conditions(raw.get("trigger_conditions")),
        validation_conditions=clean_conditions(raw.get("validation_conditions")),
        invalidation_conditions=clean_conditions(raw.get("invalidation_conditions")),
        confidence=int(raw.get("confidence", 3)),
        raw_quote=str(raw.get("raw_quote", "")),
        analyst_notes=str(raw.get("analyst_notes", "")),
        expires_at=datetime.utcnow() + timedelta(days=expiry_days),
    )


def _safe_float(val) -> Optional[float]:
    """Convert value to float, return None on failure."""
    if val is None:
        return None
    try:
        f = float(val)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _build_result(
    video: VideoWithTranscript,
    llm_client: LLMClient,
    setups: list[TradeSetup],
    extraction_notes: str,
    chunks_processed: int,
) -> ExtractionResult:
    actionable = sum(1 for setup in setups if setup.is_actionable())
    logger.info(f"  Done: {len(setups)} setups total, {actionable} actionable")

    return ExtractionResult(
        video_id=video.video_id,
        video_title=video.title,
        channel_title=video.channel_title,
        setups=setups,
        extraction_notes=extraction_notes,
        llm_model_used=llm_client.model,
        transcript_length_chars=video.transcript_length,
        chunks_processed=chunks_processed,
    )


def _single_call_capable(config: dict, video: VideoWithTranscript) -> bool:
    extraction_config = config.get("extraction", {})
    strategy = extraction_config.get("strategy", "chunked")
    single_call_max_chars = extraction_config.get("single_call_max_chars", 0)
    return (
        strategy == "single_call_first" and
        isinstance(single_call_max_chars, int) and
        video.transcript_length <= single_call_max_chars
    )


def _run_chunked_extraction(
    video: VideoWithTranscript,
    llm_client: LLMClient,
    config: dict,
    source: SourceInfo,
    max_tokens: int,
    path_label: str,
) -> ExtractionResult:
    logger.info(f"  Extraction path: {path_label}")
    chunk_size = config["extraction"].get("chunk_size_chars", 12000)
    chunk_overlap = config["extraction"].get("chunk_overlap_chars", 500)
    chunks = chunk_transcript(video.transcript_text, chunk_size, chunk_overlap)
    all_raw_setups = []
    extraction_notes_parts = []

    for i, chunk in enumerate(chunks, 1):
        logger.info(f"  LLM call {i}/{len(chunks)} ({len(chunk):,} chars)")
        messages = build_extraction_prompt(chunk, video.title, i, len(chunks))
        raw_response = llm_client.chat(messages, max_tokens=max_tokens)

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
        logger.info(f"  Running merge pass on {len(all_raw_setups)} total setups across {len(chunks)} chunks")
        chunk_results = [{"setups": all_raw_setups, "extraction_notes": " | ".join(extraction_notes_parts)}]
        merge_messages = build_merge_prompt(chunk_results)
        merged_raw = llm_client.chat(merge_messages, max_tokens=max_tokens)

        if merged_raw:
            try:
                all_raw_setups, extraction_notes = _parse_extraction_payload(merged_raw)
                if extraction_notes:
                    extraction_notes_parts = [extraction_notes]
            except LLMResponseError:
                logger.warning("  Merge pass JSON error — using unmerged results")

    combined_json = json.dumps({"setups": all_raw_setups})
    setups = parse_llm_response(combined_json, video.video_id, source, config)
    return _build_result(video, llm_client, setups, " | ".join(extraction_notes_parts), len(chunks))


def _run_single_call_extraction(
    video: VideoWithTranscript,
    llm_client: LLMClient,
    config: dict,
    source: SourceInfo,
    max_tokens: int,
) -> ExtractionResult | None:
    logger.info("  Extraction path: single_call")
    messages = build_extraction_prompt(video.transcript_text, video.title)
    raw_response = llm_client.chat(messages, max_tokens=max_tokens)

    if not raw_response:
        logger.warning(f"  Extraction path: single_call_fallback_to_chunked ({FALLBACK_REASON_LLM_CALL_FAILED})")
        return None

    try:
        raw_setups, extraction_notes = _parse_extraction_payload(raw_response)
    except LLMResponseError as exc:
        logger.warning(f"  Extraction path: single_call_fallback_to_chunked ({exc})")
        return None

    combined_json = json.dumps({"setups": raw_setups})
    setups = parse_llm_response(combined_json, video.video_id, source, config)
    return _build_result(video, llm_client, setups, extraction_notes, 1)


def analyze_transcript(
    video: VideoWithTranscript,
    llm_client: LLMClient,
    config: dict,
) -> ExtractionResult:
    """
    Full analysis pipeline for one video transcript.
    Chunks if needed, calls LLM, merges results.
    """
    max_tokens = config["llm"].get("max_tokens", 4096)

    source = SourceInfo(
        video_id=video.video_id,
        video_title=video.title,
        channel_id=video.channel_id,
        channel_title=video.channel_title,
        published_at=video.published_at,
        video_url=video.video_url,
    )

    logger.info(f"Analyzing: [{video.video_id}] {video.title[:60]} ({video.transcript_length:,} chars)")

    if _single_call_capable(config, video):
        result = _run_single_call_extraction(video, llm_client, config, source, max_tokens)
        if result is not None:
            return result
        return _run_chunked_extraction(
            video,
            llm_client,
            config,
            source,
            max_tokens,
            path_label="single_call_fallback_to_chunked",
        )

    return _run_chunked_extraction(
        video,
        llm_client,
        config,
        source,
        max_tokens,
        path_label="chunked",
    )


def analyze_all_videos(
    videos: list[VideoWithTranscript],
    config: dict,
) -> list[ExtractionResult]:
    """
    Analyze all videos and return extraction results.
    """
    llm_client = LLMClient(
        base_url=config["llm"]["base_url"],
        model=config["llm"]["model"],
        api_key=config["llm"].get("api_key"),
        timeout=config["llm"].get("request_timeout", 120),
        temperature=config["llm"].get("temperature", 0.1),
        max_retries=config["llm"].get("max_retries", 2),
        retry_backoff_seconds=config["llm"].get("retry_backoff_seconds", 2.0),
    )

    results = []
    for i, video in enumerate(videos, 1):
        logger.info(f"\n[{i}/{len(videos)}] Processing video...")
        try:
            result = analyze_transcript(video, llm_client, config)
            results.append(result)
        except Exception as e:
            logger.error(f"Error analyzing {video.video_id}: {e}")
            # Append empty result so we don't lose track of the video
            results.append(ExtractionResult(
                video_id=video.video_id,
                video_title=video.title,
                channel_title=video.channel_title,
                extraction_notes=f"Error: {e}",
            ))

    total_setups = sum(len(r.setups) for r in results)
    total_actionable = sum(sum(1 for s in r.setups if s.is_actionable()) for r in results)
    logger.info(f"\nAnalysis complete: {len(results)} videos, {total_setups} setups ({total_actionable} actionable)")
    return results
