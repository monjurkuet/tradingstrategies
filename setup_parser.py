"""
Shared conversion helpers from raw LLM JSON into TradeSetup models.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Optional

from asset_scope import normalize_ticker_symbol
from schema import (
    AssetInfo,
    AssetType,
    Direction,
    EntryType,
    PriceEntry,
    SourceInfo,
    StopLoss,
    StopType,
    TakeProfit,
    Timeframe,
    TradeSetup,
)


def build_trade_setup(raw: dict, source: SourceInfo, config: dict) -> TradeSetup:
    """Convert a raw LLM dict into a validated TradeSetup."""
    expiry_days = config["storage"].get("setup_expiry_days", 30)

    asset_type_raw = str(raw.get("asset_type", "unknown")).lower()
    try:
        asset_type = AssetType(asset_type_raw)
    except ValueError:
        asset_type = AssetType.UNKNOWN

    asset = AssetInfo(
        ticker=normalize_ticker_symbol(
            raw.get("ticker"),
            full_name=raw.get("full_name"),
            config=config,
        ),
        asset_type=asset_type,
        full_name=raw.get("full_name"),
    )

    direction_raw = str(raw.get("direction", "watch")).lower()
    try:
        direction = Direction(direction_raw)
    except ValueError:
        direction = Direction.WATCH

    timeframe_raw = str(raw.get("timeframe", "unknown")).lower()
    try:
        timeframe = Timeframe(timeframe_raw)
    except ValueError:
        timeframe = Timeframe.UNKNOWN

    setup_type_raw = str(raw.get("setup_type", "immediate")).strip().lower()
    setup_type = "conditional" if setup_type_raw == "conditional" else "immediate"

    entry_raw = raw.get("entry", {})
    if not isinstance(entry_raw, dict):
        entry_raw = {}

    entry_type_raw = str(entry_raw.get("entry_type", "unknown")).lower()
    try:
        entry_type = EntryType(entry_type_raw)
    except ValueError:
        entry_type = EntryType.UNKNOWN

    zone_low = safe_float(entry_raw.get("zone_low"))
    zone_high = safe_float(entry_raw.get("zone_high"))
    if zone_low is not None and zone_high is not None and zone_low > zone_high:
        zone_low, zone_high = zone_high, zone_low

    entry = PriceEntry(
        price=safe_float(entry_raw.get("price")),
        zone_low=zone_low,
        zone_high=zone_high,
        entry_type=entry_type,
        notes=entry_raw.get("notes", ""),
    )

    targets = []
    for target_raw in raw.get("targets", []):
        if not isinstance(target_raw, dict):
            continue
        price = safe_float(target_raw.get("price"))
        if price is None:
            continue
        targets.append(
            TakeProfit(
                price=price,
                label=str(target_raw.get("label", f"TP{len(targets) + 1}")),
                partial_exit_pct=safe_float(target_raw.get("partial_exit_pct")),
            )
        )

    stop_loss_raw = raw.get("stop_loss", {})
    if not isinstance(stop_loss_raw, dict):
        stop_loss_raw = {}

    stop_type_raw = str(stop_loss_raw.get("stop_type", "unknown")).lower()
    try:
        stop_type = StopType(stop_type_raw)
    except ValueError:
        stop_type = StopType.UNKNOWN

    stop_loss = StopLoss(
        price=safe_float(stop_loss_raw.get("price")),
        stop_type=stop_type,
        notes=stop_loss_raw.get("notes", ""),
    )

    def clean_conditions(raw_val) -> list[str]:
        if isinstance(raw_val, list):
            return [str(item) for item in raw_val if item]
        if isinstance(raw_val, str) and raw_val:
            return [raw_val]
        return []

    setup = TradeSetup(
        source=source,
        asset=asset,
        direction=direction,
        timeframe=timeframe,
        setup_type=setup_type,
        entry=entry,
        targets=targets,
        stop_loss=stop_loss,
        trigger_conditions=clean_conditions(raw.get("trigger_conditions")),
        validation_conditions=clean_conditions(raw.get("validation_conditions")),
        invalidation_conditions=clean_conditions(raw.get("invalidation_conditions")),
        confidence=safe_int(raw.get("confidence"), default=3),
        raw_quote=str(raw.get("raw_quote", "")),
        analyst_notes=str(raw.get("analyst_notes", "")),
        expires_at=datetime.utcnow() + timedelta(days=expiry_days),
    )
    setup.setup_id = setup._compute_id()
    return setup


def safe_float(val) -> Optional[float]:
    """Convert value to float, supporting shorthand k/m suffixes."""
    if val is None:
        return None
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        number = float(val)
        return number if number > 0 else None
    if isinstance(val, str):
        text = val.strip().replace("$", "").replace(" ", "")
        if not text:
            return None

        multiplier = 1.0
        if text[-1] in {"k", "K", "m", "M"}:
            suffix = text[-1].lower()
            text = text[:-1]
            multiplier = 1_000.0 if suffix == "k" else 1_000_000.0

        if "," in text:
            if not re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", text):
                return None
            text = text.replace(",", "")

        try:
            number = float(text) * multiplier
        except ValueError:
            return None
        return number if number > 0 else None

    try:
        number = float(val)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def safe_int(val, default: int = 0) -> int:
    """Convert value to int, returning the fallback on failure."""
    try:
        return int(val)
    except (TypeError, ValueError):
        return default
