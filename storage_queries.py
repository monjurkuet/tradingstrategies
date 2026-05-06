"""
Canonical query builders for storage layer.

This module contains:
- Actionable/pending query builder
- Shared sort order for engine-facing reads
- Helpers for ticker/channel filters
"""

from __future__ import annotations

from typing import Any

from pymongo import DESCENDING

from schema import SetupStatus


def build_actionable_query(
    min_confidence: int = 2,
    ticker: str | None = None,
    channel_id: str | None = None,
) -> dict[str, Any]:
    """
    Build a query for actionable (pending) setups.

    This is the canonical query for the trading engine to consume.
    """
    query: dict[str, Any] = {
        "status": SetupStatus.PENDING.value,
        "confidence": {"$gte": min_confidence},
        "quality_gate_passed": True,
    }

    if ticker:
        query["asset.ticker"] = ticker.upper()

    if channel_id:
        query["source.channel_id"] = channel_id

    return query


def build_sort_order() -> list[tuple[str, int]]:
    """
    Canonical sort order for engine-facing reads.

    Most recent first by video publication date.
    """
    return [("source.published_at", DESCENDING)]
