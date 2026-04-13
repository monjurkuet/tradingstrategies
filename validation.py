"""Structural validation rules for extracted trade setups.

These rules are deterministic and conservative. They catch structurally
broken or obviously implausible setups without depending on live market data.
"""

from __future__ import annotations

from typing import Iterable

from schema import Direction, EntryType, QualityIssue, SetupStatus, TradeSetup

DEFAULT_ASSET_PRICE_BOUNDS = {
    # Intentionally broad historical bounds to avoid rejecting older videos.
    "BTC": {"min": 1_000.0, "max": 1_500_000.0},
    "ETH": {"min": 10.0, "max": 100_000.0},
    "XRP": {"min": 0.01, "max": 100.0},
    "SPY": {"min": 10.0, "max": 2_000.0},
    "QQQ": {"min": 10.0, "max": 2_000.0},
    "GLD": {"min": 10.0, "max": 10_000.0},
    "GOLD": {"min": 100.0, "max": 20_000.0},
    "SILVER": {"min": 1.0, "max": 1_000.0},
}


def apply_structural_validation(setup: TradeSetup, config: dict) -> list[QualityIssue]:
    """Apply deterministic validation rules to a setup.

    The setup is mutated in place when harmless normalization is possible.
    """
    quality_config = config.get("quality", {})
    issues: list[QualityIssue] = []

    _normalize_collapsed_entry_zone(setup)

    entry = setup.entry
    ref_price = _entry_reference_price(setup)

    if entry.zone_low is not None and entry.zone_high is not None and entry.zone_low > entry.zone_high:
        issues.append(QualityIssue(
            code="entry_zone_out_of_order",
            message="Entry zone low is above the zone high.",
        ))

    max_zone_width_pct = float(quality_config.get("max_zone_width_pct", 0.35))
    if (
        ref_price is not None and
        entry.zone_low is not None and
        entry.zone_high is not None and
        ref_price > 0
    ):
        zone_width_pct = (entry.zone_high - entry.zone_low) / ref_price
        if zone_width_pct > max_zone_width_pct:
            issues.append(QualityIssue(
                code="entry_zone_too_wide",
                message=(
                    f"Entry zone width {zone_width_pct:.1%} exceeds "
                    f"the configured limit of {max_zone_width_pct:.1%}."
                ),
            ))

    if ref_price is not None and setup.stop_loss.price is not None:
        if setup.direction == Direction.LONG and setup.stop_loss.price >= ref_price:
            issues.append(QualityIssue(
                code="stop_loss_not_below_entry",
                message="Long setup stop loss must be below the entry reference price.",
            ))
        if setup.direction == Direction.SHORT and setup.stop_loss.price <= ref_price:
            issues.append(QualityIssue(
                code="stop_loss_not_above_entry",
                message="Short setup stop loss must be above the entry reference price.",
            ))

    if ref_price is not None and setup.targets:
        if setup.direction == Direction.LONG:
            if any(target.price <= ref_price for target in setup.targets):
                issues.append(QualityIssue(
                    code="target_not_above_entry",
                    message="Long setup targets should be above the entry reference price.",
                ))
        if setup.direction == Direction.SHORT:
            if any(target.price >= ref_price for target in setup.targets):
                issues.append(QualityIssue(
                    code="target_not_below_entry",
                    message="Short setup targets should be below the entry reference price.",
                ))

    level_values = list(_all_price_levels(setup))
    max_level_ratio = float(quality_config.get("max_level_ratio", 8.0))
    if len(level_values) >= 2:
        min_level = min(level_values)
        max_level = max(level_values)
        if min_level > 0 and (max_level / min_level) > max_level_ratio:
            issues.append(QualityIssue(
                code="mixed_price_scales",
                message=(
                    f"Setup price levels span a {max_level / min_level:.2f}x ratio, "
                    f"above the configured {max_level_ratio:.2f}x limit."
                ),
            ))

    asset_bounds = _asset_price_bounds(config, setup.asset.ticker)
    if asset_bounds:
        out_of_bounds_levels = [
            value for value in level_values
            if value < asset_bounds["min"] or value > asset_bounds["max"]
        ]
        if out_of_bounds_levels:
            issues.append(QualityIssue(
                code="price_out_of_asset_bounds",
                message=(
                    f"One or more price levels fall outside the configured historical bounds "
                    f"for {setup.asset.ticker} ({asset_bounds['min']:g} - {asset_bounds['max']:g})."
                ),
            ))

    if issues:
        setup.quality_issues.extend(issues)
        setup.status = SetupStatus.SKIPPED

    return issues


def _normalize_collapsed_entry_zone(setup: TradeSetup) -> None:
    if (
        setup.entry.price is None and
        setup.entry.zone_low is not None and
        setup.entry.zone_high is not None and
        setup.entry.zone_low == setup.entry.zone_high
    ):
        setup.entry.price = setup.entry.zone_low
        setup.entry.zone_low = None
        setup.entry.zone_high = None
        if setup.entry.entry_type == EntryType.UNKNOWN:
            setup.entry.entry_type = EntryType.LIMIT


def _entry_reference_price(setup: TradeSetup) -> float | None:
    if setup.entry.price is not None:
        return setup.entry.price
    if setup.entry.zone_low is not None and setup.entry.zone_high is not None:
        return (setup.entry.zone_low + setup.entry.zone_high) / 2
    return None


def _all_price_levels(setup: TradeSetup) -> Iterable[float]:
    if setup.entry.price is not None:
        yield setup.entry.price
    if setup.entry.zone_low is not None:
        yield setup.entry.zone_low
    if setup.entry.zone_high is not None:
        yield setup.entry.zone_high
    if setup.stop_loss.price is not None:
        yield setup.stop_loss.price
    for target in setup.targets:
        yield target.price


def _asset_price_bounds(config: dict, ticker: str) -> dict[str, float] | None:
    configured = config.get("quality", {}).get("asset_price_bounds", {})
    ticker_upper = ticker.upper()
    bounds = configured.get(ticker_upper) or DEFAULT_ASSET_PRICE_BOUNDS.get(ticker_upper)
    if not isinstance(bounds, dict):
        return None
    if "min" not in bounds or "max" not in bounds:
        return None
    return {"min": float(bounds["min"]), "max": float(bounds["max"])}
