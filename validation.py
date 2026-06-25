"""Structural validation rules for extracted trade setups.

These rules are deterministic and conservative. They catch structurally
broken or obviously implausible setups without depending on live market data.
"""

from __future__ import annotations

from collections.abc import Iterable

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

# Maximum sane entry zone width as a fraction of the lower bound.
# A 10% zone means entry high is at most 1.10x entry low — tight for intraday/swing.
# Wider zones are only plausible for position/weekly timeframe.
MAX_ZONE_WIDTH_PCT_BY_TIMEFRAME = {
    "intraday": 0.03,
    "scalp": 0.05,
    "swing": 0.10,
    "position": 0.15,
}

# Hard-reject issue codes: these indicate fundamentally broken or
# untradeable setups and should skip the review pipeline entirely.
HARD_REJECT_CODES = frozenset(
    [
        "watch_direction_not_actionable",
        "entry_zone_scale_error",
        "entry_zone_out_of_order",
        "stop_loss_not_below_entry",
        "stop_loss_not_above_entry",
        "target_not_above_entry",
        "target_not_below_entry",
        "mixed_price_scales",
        "price_out_of_asset_bounds",
    ]
)


def apply_structural_validation(setup: TradeSetup, config: dict) -> list[QualityIssue]:
    """Apply deterministic validation rules to a setup.

    The setup is mutated in place when harmless normalization is possible.
    """
    quality_config = config.get("quality", {})
    issues: list[QualityIssue] = []

    _normalize_collapsed_entry_zone(setup)

    entry = setup.entry
    ref_price = _entry_reference_price(setup)

    if (
        entry.zone_low is not None
        and entry.zone_high is not None
        and entry.zone_low > entry.zone_high
    ):
        issues.append(
            QualityIssue(
                code="entry_zone_out_of_order",
                message="Entry zone low is above the zone high.",
            )
        )

    # Tighter per-timeframe zone width check
    timeframe_str = (
        str(setup.timeframe.value)
        if hasattr(setup.timeframe, "value")
        else str(setup.timeframe)
    )
    max_zone_pct_timeframe = MAX_ZONE_WIDTH_PCT_BY_TIMEFRAME.get(timeframe_str, 0.15)
    global_max_zone_pct = float(quality_config.get("max_zone_width_pct", 0.35))
    max_zone_width_pct = min(max_zone_pct_timeframe, global_max_zone_pct)

    if (
        ref_price is not None
        and entry.zone_low is not None
        and entry.zone_high is not None
        and ref_price > 0
    ):
        zone_width_pct = (entry.zone_high - entry.zone_low) / ref_price
        if zone_width_pct > max_zone_width_pct:
            issues.append(
                QualityIssue(
                    code="entry_zone_too_wide",
                    message=(
                        f"Entry zone width {zone_width_pct:.1%} exceeds "
                        f"the {max_zone_width_pct:.1%} limit for {timeframe_str} timeframe.",
                    ),
                )
            )

        # Detect magnitude/scale errors: if zone high is >10x zone low, likely a k-suffix parsing error.
        # e.g. "64.5k-66k" parsed as 645000-66000 instead of 64500-66000.
        if entry.zone_high > entry.zone_low * 10:
            issues.append(
                QualityIssue(
                    code="entry_zone_scale_error",
                    message=(
                        f"Entry zone spans a {entry.zone_high / entry.zone_low:.0f}x ratio, "
                        f"strongly suggesting a decimal/k-suffix parsing error. "
                        f"Zone {entry.zone_low:g}–{entry.zone_high:g} looks implausible.",
                    ),
                )
            )

    # Stop loss required for all LONG/SHORT setups (actionable direction).
    # WATCH direction does not require a stop loss since it is not an executable trade.
    if setup.direction in (Direction.LONG, Direction.SHORT):
        if setup.stop_loss.price is None:
            issues.append(
                QualityIssue(
                    code="missing_stop_loss",
                    message=(
                        "Stop loss is required for all LONG and SHORT setups. "
                        "A setup without a defined stop loss price cannot be risk-managed by the trading engine."
                    ),
                )
            )
        elif setup.stop_loss.price <= 0:
            issues.append(
                QualityIssue(
                    code="stop_loss_not_below_entry",
                    message="Stop loss price must be a positive number.",
                )
            )

    if (
        ref_price is not None
        and setup.stop_loss.price is not None
        and not _looks_like_options_position(setup)
    ):
        if setup.direction == Direction.LONG and setup.stop_loss.price >= ref_price:
            issues.append(
                QualityIssue(
                    code="stop_loss_not_below_entry",
                    message="Long setup stop loss must be below the entry reference price.",
                )
            )
        if setup.direction == Direction.SHORT and setup.stop_loss.price <= ref_price:
            issues.append(
                QualityIssue(
                    code="stop_loss_not_above_entry",
                    message="Short setup stop loss must be above the entry reference price.",
                )
            )

    if ref_price is not None and setup.targets:
        if setup.direction == Direction.LONG:
            if any(target.price <= ref_price for target in setup.targets):
                issues.append(
                    QualityIssue(
                        code="target_not_above_entry",
                        message="Long setup targets should be above the entry reference price.",
                    )
                )
        if setup.direction == Direction.SHORT:
            if any(target.price >= ref_price for target in setup.targets):
                issues.append(
                    QualityIssue(
                        code="target_not_below_entry",
                        message="Short setup targets should be below the entry reference price.",
                    )
                )

    level_values = list(_all_price_levels(setup))
    max_level_ratio = float(quality_config.get("max_level_ratio", 8.0))
    if len(level_values) >= 2:
        min_level = min(level_values)
        max_level = max(level_values)
        if min_level > 0 and (max_level / min_level) > max_level_ratio:
            issues.append(
                QualityIssue(
                    code="mixed_price_scales",
                    message=(
                        f"Setup price levels span a {max_level / min_level:.2f}x ratio, "
                        f"above the configured {max_level_ratio:.2f}x limit.",
                    ),
                )
            )

    asset_bounds = _asset_price_bounds(config, setup.asset.ticker)
    if asset_bounds:
        out_of_bounds_levels = [
            value
            for value in level_values
            if value < asset_bounds["min"] or value > asset_bounds["max"]
        ]
        if out_of_bounds_levels:
            issues.append(
                QualityIssue(
                    code="price_out_of_asset_bounds",
                    message=(
                        f"One or more price levels fall outside the configured historical bounds "
                        f"for {setup.asset.ticker} ({asset_bounds['min']:g} - {asset_bounds['max']:g}).",
                    ),
                )
            )

    # WATCH direction setups are monitoring calls, not executable trades.
    # They should not be stored as pending/actionable.
    if setup.direction == Direction.WATCH:
        issues.append(
            QualityIssue(
                code="watch_direction_not_actionable",
                message="Watch direction setups are monitoring calls and should not be treated as actionable pending trades.",
            )
        )

    # Hard-reject issue codes: these indicate fundamentally broken or
    # untradeable setups and should skip the review pipeline entirely.
    soft_issues = []
    hard_reject_issues = []
    for issue in issues:
        if issue.code in HARD_REJECT_CODES:
            hard_reject_issues.append(issue)
        else:
            soft_issues.append(issue)

    setup.quality_issues.extend(issues)

    if hard_reject_issues:
        setup.status = SetupStatus.SKIPPED
    elif soft_issues and setup.status != SetupStatus.PENDING_REVIEW:
        setup.status = SetupStatus.PENDING_REVIEW

    return issues


def _normalize_collapsed_entry_zone(setup: TradeSetup) -> None:
    if (
        setup.entry.price is None
        and setup.entry.zone_low is not None
        and setup.entry.zone_high is not None
        and setup.entry.zone_low == setup.entry.zone_high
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
    bounds = configured.get(ticker_upper) or DEFAULT_ASSET_PRICE_BOUNDS.get(
        ticker_upper
    )
    if not isinstance(bounds, dict):
        return None
    if "min" not in bounds or "max" not in bounds:
        return None
    return {"min": float(bounds["min"]), "max": float(bounds["max"])}


def _looks_like_options_position(setup: TradeSetup) -> bool:
    haystack = " ".join(
        [
            setup.raw_quote or "",
            setup.analyst_notes or "",
            setup.entry.notes or "",
            setup.stop_loss.notes or "",
            " ".join(setup.trigger_conditions or []),
            " ".join(setup.validation_conditions or []),
            " ".join(setup.invalidation_conditions or []),
        ]
    ).lower()
    option_keywords = (
        " call ",
        " put ",
        " strike",
        " expiry",
        " expiration",
        " premium",
        " contract",
        " option",
        " lot ",
        " cover with stock",
        " cover with coins",
    )
    padded = f" {haystack} "
    return any(keyword in padded for keyword in option_keywords)
