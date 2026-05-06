"""
Evidence matching and extraction helpers for the review pipeline.

This module contains:
- Transcript excerpt extraction around quotes
- Evidence packet building
- Text normalization for fuzzy matching
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from schema import SourceInfo, TradeSetup


def extract_evidence_excerpt(
    transcript_text: str, raw_quote: str, window_chars: int = 1200
) -> str:
    """
    Extract a transcript excerpt around the best match for the quote.

    Uses direct matching first, then normalized matching, then fuzzy matching
    to find the best location in the transcript for the quote.
    """
    transcript = transcript_text.strip()
    quote = raw_quote.strip()
    if not transcript:
        return ""
    if not quote:
        return transcript[:window_chars]

    # Try direct case-insensitive match first
    direct_index = transcript.lower().find(quote.lower())
    if direct_index != -1:
        return _window_from_bounds(
            transcript, direct_index, direct_index + len(quote), window_chars
        )

    # Try normalized text matching
    normalized_transcript = _normalize_text(transcript)
    normalized_quote = _normalize_text(quote)
    normalized_index = normalized_transcript.find(normalized_quote)
    if normalized_index != -1:
        approx_ratio = normalized_index / max(len(normalized_transcript), 1)
        original_center = int(len(transcript) * approx_ratio)
        return _window_from_bounds(
            transcript, original_center, original_center, window_chars
        )

    # Fall back to fuzzy matching with sliding window
    window_size = max(len(quote) * 2, min(window_chars, 2000))
    step = max(len(quote) // 3, 250)
    best_ratio = 0.0
    best_bounds = (0, min(window_size, len(transcript)))
    normalized_quote_compact = _normalize_text(quote)

    for start in range(0, max(len(transcript) - window_size + 1, 1), step):
        end = min(start + window_size, len(transcript))
        window = transcript[start:end]
        ratio = SequenceMatcher(
            None, _normalize_text(window), normalized_quote_compact
        ).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_bounds = (start, end)

    return _window_from_bounds(transcript, best_bounds[0], best_bounds[1], window_chars)


def build_evidence_packet(setup: TradeSetup, source: SourceInfo) -> dict:
    """Build an evidence packet dict for LLM prompts."""
    return {
        "video_id": source.video_id,
        "video_title": source.video_title,
        "channel_title": source.channel_title,
        "published_at": source.published_at.isoformat()
        if source.published_at
        else None,
        "raw_quote": setup.raw_quote,
        "evidence_excerpt": setup.evidence_excerpt,
    }


def _normalize_text(value: str) -> str:
    """Normalize text for fuzzy matching by removing punctuation and collapsing whitespace."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", value.lower())).strip()


def _window_from_bounds(
    transcript: str, start: int, end: int, window_chars: int
) -> str:
    """Extract a window around the given bounds from the transcript."""
    center = (start + end) // 2
    half_window = max(window_chars // 2, 1)
    excerpt_start = max(0, center - half_window)
    excerpt_end = min(len(transcript), center + half_window)
    return transcript[excerpt_start:excerpt_end].strip()
