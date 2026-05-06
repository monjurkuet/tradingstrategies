"""Market-state filtering for played-out and stale setups.

This module keeps the pipeline fail-open by default: if the blockchain API
cannot be reached or the response is ambiguous, setups are left unchanged.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from schema import QualityIssue, SetupStatus, TradeSetup
from setup_state import build_status_history_entry, to_bson_datetime, utc_now

logger = logging.getLogger(__name__)


def normalize_blockchain_base_url(base_url: str | None) -> str:
    if not base_url:
        return ""
    normalized = str(base_url).rstrip("/")
    if normalized.endswith("/api/v1"):
        normalized = normalized[:-7]
    return normalized


@dataclass(frozen=True)
class MarketFilterConfig:
    enabled: bool = True
    base_url: str = "https://blockchain.datasolved.org"
    request_timeout: int = 15
    fail_mode: str = "warn_and_keep"
    default_history_timeframe: str = "1h"
    max_history_points: int = 500
    entry_slippage_tolerance_pct: float = 0.01
    stale_entry_distance_pct: float = 0.02
    use_explicit_expiry: bool = True
    expire_if_target_hit: bool = True
    expire_if_stop_hit: bool = True
    allow_conditional_setups_after_entry_miss: bool = True
    symbol_map: dict[str, str] | None = None


class BlockchainMarketClient:
    def __init__(self, base_url: str, timeout: int = 15):
        self.base_url = normalize_blockchain_base_url(base_url)
        self.timeout = timeout

    def get_market(self, symbol: str) -> dict[str, Any]:
        url = f"{self.base_url}/api/v1/markets/{symbol}"
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(url)
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, dict) else {}

    def get_market_history(
        self,
        symbol: str,
        *,
        timeframe: str,
        start_time: datetime,
        end_time: datetime,
        limit: int,
    ) -> list[dict[str, Any]]:
        url = f"{self.base_url}/api/v1/markets/{symbol}/history"
        params = {
            "timeframe": timeframe,
            "start_time": _isoformat(start_time),
            "end_time": _isoformat(end_time),
            "limit": limit,
        }
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, dict):
                candles = data.get("candles", [])
                return candles if isinstance(candles, list) else []
            return data if isinstance(data, list) else []


def apply_market_filter(
    results: list[Any],
    config: dict[str, Any],
    client: BlockchainMarketClient | None = None,
) -> dict[str, int]:
    market_config = _load_market_filter_config(config)
    counts = {
        "market_filtered_total": 0,
        "market_filtered_hit_tp": 0,
        "market_filtered_invalidated": 0,
        "market_filtered_expired": 0,
        "market_filtered_entry_missed": 0,
        "market_filter_failures": 0,
    }

    if not market_config.enabled:
        return counts

    client = client or BlockchainMarketClient(
        market_config.base_url, timeout=market_config.request_timeout
    )

    setups_by_symbol: dict[str, list[TradeSetup]] = {}
    for result in results:
        for setup in getattr(result, "setups", []):
            if not isinstance(setup, TradeSetup):
                continue
            if setup.status not in {SetupStatus.PENDING, SetupStatus.PENDING_REVIEW}:
                continue
            symbol = _resolve_symbol(setup, market_config)
            if not symbol or setup.source.published_at is None:
                continue
            setups_by_symbol.setdefault(symbol, []).append(setup)

    now = utc_now()
    for symbol, setups in setups_by_symbol.items():
        try:
            snapshot = client.get_market(symbol)
            start_time = min(
                to_bson_datetime(setup.source.published_at)
                for setup in setups
                if setup.source.published_at
            )
            history = client.get_market_history(
                symbol,
                timeframe=market_config.default_history_timeframe,
                start_time=start_time,
                end_time=now,
                limit=market_config.max_history_points,
            )
            current_price = _extract_current_price(snapshot, history)
        except Exception as exc:
            counts["market_filter_failures"] += len(setups)
            if market_config.fail_mode == "warn_and_keep":
                logger.warning("Market filter unavailable for %s: %s", symbol, exc)
                continue
            raise

        for setup in setups:
            outcome = _evaluate_setup(setup, history, current_price, market_config, now)
            if outcome is None:
                continue
            counts["market_filtered_total"] += 1
            counts[outcome] += 1

    return counts


def _load_market_filter_config(config: dict[str, Any]) -> MarketFilterConfig:
    raw = (
        config.get("market_filter")
        if isinstance(config.get("market_filter"), dict)
        else {}
    )
    return MarketFilterConfig(
        enabled=bool(raw.get("enabled", True)),
        base_url=str(raw.get("base_url", "https://blockchain.datasolved.org")),
        request_timeout=int(raw.get("request_timeout", 15)),
        fail_mode=str(raw.get("fail_mode", "warn_and_keep")),
        default_history_timeframe=str(raw.get("default_history_timeframe", "1h")),
        max_history_points=int(raw.get("max_history_points", 500)),
        entry_slippage_tolerance_pct=float(
            raw.get("entry_slippage_tolerance_pct", 0.01)
        ),
        stale_entry_distance_pct=float(raw.get("stale_entry_distance_pct", 0.02)),
        use_explicit_expiry=bool(raw.get("use_explicit_expiry", True)),
        expire_if_target_hit=bool(raw.get("expire_if_target_hit", True)),
        expire_if_stop_hit=bool(raw.get("expire_if_stop_hit", True)),
        allow_conditional_setups_after_entry_miss=bool(
            raw.get("allow_conditional_setups_after_entry_miss", True)
        ),
        symbol_map=_string_map(raw.get("symbol_map")),
    )


def _string_map(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(key): str(item) for key, item in value.items() if item is not None}


def _resolve_symbol(setup: TradeSetup, config: MarketFilterConfig) -> str:
    ticker = (setup.asset.ticker or "").strip().upper()
    if not ticker:
        return ""
    if config.symbol_map and ticker in config.symbol_map:
        return config.symbol_map[ticker]
    return ticker


def _extract_current_price(
    snapshot: dict[str, Any], history: list[dict[str, Any]]
) -> float | None:
    for key in ("current_price", "price", "last_price", "latest_price"):
        value = snapshot.get(key)
        price = _as_float(value)
        if price is not None:
            return price

    latest_candle = snapshot.get("latest_candle")
    if isinstance(latest_candle, dict):
        price = _as_float(latest_candle.get("c") or latest_candle.get("close"))
        if price is not None:
            return price

    if history:
        price = _as_float(history[-1].get("c") or history[-1].get("close"))
        if price is not None:
            return price

    return None


def _evaluate_setup(
    setup: TradeSetup,
    history: list[dict[str, Any]],
    current_price: float | None,
    config: MarketFilterConfig,
    now: datetime,
) -> str | None:
    published_at = (
        to_bson_datetime(setup.source.published_at)
        if setup.source.published_at
        else None
    )
    if published_at is None:
        return None

    if (
        config.use_explicit_expiry
        and setup.expires_at is not None
        and to_bson_datetime(setup.expires_at) < now
    ):
        return _mark_setup(
            setup,
            old_status=setup.status,
            new_status=SetupStatus.EXPIRED,
            issue_code="market_setup_stale",
            issue_message="Setup expired before it could be acted on",
            changed_by="market_filter",
            notes="Explicit expiry passed before evaluation",
            updated_at=now,
            metric_key="market_filtered_expired",
        )

    candles = [
        candle
        for candle in history
        if _candle_timestamp(candle) is not None
        and _candle_timestamp(candle) >= published_at
    ]
    if config.expire_if_target_hit or config.expire_if_stop_hit:
        hit_status = _detect_playout(setup, candles)
        if hit_status == SetupStatus.HIT_TP:
            return _mark_setup(
                setup,
                old_status=setup.status,
                new_status=SetupStatus.HIT_TP,
                issue_code="market_target_already_hit",
                issue_message="Target was already reached after publication",
                changed_by="market_filter",
                notes="Historical candles touched target after publication",
                updated_at=now,
                metric_key="market_filtered_hit_tp",
            )
        if hit_status == SetupStatus.INVALIDATED:
            return _mark_setup(
                setup,
                old_status=setup.status,
                new_status=SetupStatus.INVALIDATED,
                issue_code="market_setup_invalidated",
                issue_message="Setup was already invalidated after publication",
                changed_by="market_filter",
                notes="Historical candles breached stop after publication",
                updated_at=now,
                metric_key="market_filtered_invalidated",
            )

    if setup.setup_type.lower() == "conditional":
        return None

    if current_price is None:
        return None

    if _is_entry_missed(setup, current_price, config):
        return _mark_setup(
            setup,
            old_status=setup.status,
            new_status=SetupStatus.EXPIRED,
            issue_code="market_entry_missed",
            issue_message="Current price moved too far beyond the intended entry",
            changed_by="market_filter",
            notes="Current market price is beyond entry tolerance",
            updated_at=now,
            metric_key="market_filtered_entry_missed",
        )

    return None


def _detect_playout(
    setup: TradeSetup, candles: list[dict[str, Any]]
) -> SetupStatus | None:
    target_prices = [
        target.price for target in setup.targets if target.price is not None
    ]
    stop_price = setup.stop_loss.price
    if not target_prices and stop_price is None:
        return None

    for candle in candles:
        high = _as_float(candle.get("h") or candle.get("high"))
        low = _as_float(candle.get("l") or candle.get("low"))
        if high is None and low is None:
            continue

        target_hit = False
        if target_prices:
            if setup.direction.value == "long" and high is not None:
                target_hit = any(high >= price for price in target_prices)
            elif setup.direction.value == "short" and low is not None:
                target_hit = any(low <= price for price in target_prices)

        stop_hit = False
        if stop_price is not None:
            if setup.direction.value == "long" and low is not None:
                stop_hit = low <= stop_price
            elif setup.direction.value == "short" and high is not None:
                stop_hit = high >= stop_price

        if target_hit and stop_hit:
            return SetupStatus.INVALIDATED
        if target_hit:
            return SetupStatus.HIT_TP
        if stop_hit:
            return SetupStatus.INVALIDATED

    return None


def _is_entry_missed(
    setup: TradeSetup, current_price: float, config: MarketFilterConfig
) -> bool:
    entry_reference = _entry_reference(setup)
    if entry_reference is None:
        return False

    threshold = max(0.0, config.stale_entry_distance_pct)
    if setup.direction.value == "long":
        return current_price > entry_reference * (1 + threshold)
    if setup.direction.value == "short":
        return current_price < entry_reference * (1 - threshold)
    return False


def _entry_reference(setup: TradeSetup) -> float | None:
    if setup.direction.value == "long":
        for value in (setup.entry.price, setup.entry.zone_high, setup.entry.zone_low):
            if value is not None:
                return float(value)
    if setup.direction.value == "short":
        for value in (setup.entry.price, setup.entry.zone_low, setup.entry.zone_high):
            if value is not None:
                return float(value)
    return None


def _mark_setup(
    setup: TradeSetup,
    *,
    old_status: SetupStatus,
    new_status: SetupStatus,
    issue_code: str,
    issue_message: str,
    changed_by: str,
    notes: str,
    updated_at: datetime,
    metric_key: str,
) -> str:
    setup.status = new_status
    setup.quality_gate_passed = False
    setup.updated_at = updated_at
    setup.status_history.append(
        build_status_history_entry(
            old_status,
            new_status,
            changed_by=changed_by,
            notes=notes,
            timestamp=updated_at,
        )
    )
    _append_quality_issue(setup, issue_code, issue_message)
    return metric_key


def _append_quality_issue(setup: TradeSetup, code: str, message: str) -> None:
    if any(issue.code == code for issue in setup.quality_issues):
        return
    setup.quality_issues.append(QualityIssue(code=code, message=message))


def _candle_timestamp(candle: dict[str, Any]) -> datetime | None:
    raw = candle.get("t") or candle.get("timestamp")
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return to_bson_datetime(raw)
    if isinstance(raw, str):
        try:
            return to_bson_datetime(datetime.fromisoformat(raw.replace("Z", "+00:00")))
        except ValueError:
            return None
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _isoformat(value: datetime) -> str:
    return to_bson_datetime(value).isoformat()
