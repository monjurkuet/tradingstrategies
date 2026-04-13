"""Deterministic quality controls for extracted trade setups.

These rules are intentionally conservative. They should catch structurally
broken or obviously implausible setups without depending on live market data.

Note: Structural validation has been moved to validation.py.
"""

from __future__ import annotations

import re
from typing import Iterable

from schema import Direction, EntryType, QualityIssue, SetupStatus, Timeframe, TradeSetup


def apply_requirement_filters(
    setup: TradeSetup,
    *,
    min_confidence: int,
    require_entry: bool,
    require_condition: bool,
    require_known_asset: bool = True,
    allowed_tickers: set[str] | None = None,
) -> bool:
    """Apply non-structural gating rules.

    Returns True when the setup was newly marked skipped.
    """
    if setup.status == SetupStatus.SKIPPED:
        return False

    if setup.confidence < min_confidence:
        setup.quality_issues.append(QualityIssue(
            code="low_confidence",
            message=f"Model confidence {setup.confidence} is below the configured minimum {min_confidence}.",
        ))
        setup.status = SetupStatus.SKIPPED
        return True

    if require_known_asset and _is_unknown_asset(setup):
        setup.quality_issues.append(QualityIssue(
            code="unknown_asset",
            message="Setup does not identify a usable asset ticker.",
        ))
        setup.status = SetupStatus.SKIPPED
        return True

    if allowed_tickers and setup.asset.ticker.upper() not in allowed_tickers:
        setup.quality_issues.append(QualityIssue(
            code="out_of_scope_asset",
            message=(
                f"Setup asset {setup.asset.ticker} is outside the current trade scope "
                f"({', '.join(sorted(allowed_tickers))})."
            ),
        ))
        setup.status = SetupStatus.SKIPPED
        return True

    if require_entry and not _has_entry(setup):
        setup.quality_issues.append(QualityIssue(
            code="missing_entry",
            message="Setup is missing an entry price or entry zone.",
        ))
        setup.status = SetupStatus.SKIPPED
        return True

    if require_condition and not _has_conditions(setup):
        setup.quality_issues.append(QualityIssue(
            code="missing_condition",
            message="Setup is missing both trigger and invalidation conditions.",
        ))
        setup.status = SetupStatus.SKIPPED
        return True

    return False


def consolidate_setups(setups: list[TradeSetup], config: dict) -> tuple[list[TradeSetup], int]:
    """Collapse repeated mentions of the same setup within a single video.

    Skipped setups are preserved for transparency and are not candidates
    for deduplication.
    """
    dedup_tolerance_pct = float(config.get("quality", {}).get("dedup_entry_tolerance_pct", 0.01))
    dedup_token_overlap = float(config.get("quality", {}).get("dedup_condition_token_overlap", 0.6))

    survivors: list[TradeSetup] = []
    deduplicated_count = 0

    for candidate in setups:
        if candidate.status == SetupStatus.SKIPPED:
            survivors.append(candidate)
            continue

        duplicate_index = next(
            (
                index for index, existing in enumerate(survivors)
                if existing.status != SetupStatus.SKIPPED and
                _looks_duplicate(existing, candidate, dedup_tolerance_pct, dedup_token_overlap)
            ),
            None,
        )

        if duplicate_index is None:
            survivors.append(candidate)
            continue

        primary, secondary = _select_primary_setup(survivors[duplicate_index], candidate)
        _merge_duplicate(primary, secondary)
        survivors[duplicate_index] = primary
        deduplicated_count += 1

    return survivors, deduplicated_count


def _has_entry(setup: TradeSetup) -> bool:
    return setup.entry.price is not None or (
        setup.entry.zone_low is not None and setup.entry.zone_high is not None
    )


def _has_conditions(setup: TradeSetup) -> bool:
    return bool(setup.trigger_conditions or setup.invalidation_conditions)


def _is_unknown_asset(setup: TradeSetup) -> bool:
    ticker = setup.asset.ticker.strip().upper()
    return not ticker or ticker == "UNKNOWN"


def _looks_duplicate(
    first: TradeSetup,
    second: TradeSetup,
    dedup_tolerance_pct: float,
    dedup_token_overlap: float,
) -> bool:
    if first.asset.ticker != second.asset.ticker or first.direction != second.direction:
        return False

    if (
        first.timeframe not in {Timeframe.UNKNOWN} and
        second.timeframe not in {Timeframe.UNKNOWN} and
        first.timeframe != second.timeframe
    ):
        return False

    if not _entry_matches(first, second, dedup_tolerance_pct):
        return False

    if _conditions_match(first, second, dedup_token_overlap):
        return True

    return _targets_and_stop_match(first, second, dedup_tolerance_pct)


def _entry_matches(first: TradeSetup, second: TradeSetup, tolerance_pct: float) -> bool:
    if first.entry.price is not None and second.entry.price is not None:
        return _close_enough(first.entry.price, second.entry.price, tolerance_pct)

    if (
        first.entry.zone_low is not None and first.entry.zone_high is not None and
        second.entry.zone_low is not None and second.entry.zone_high is not None
    ):
        return _zones_overlap(first, second, tolerance_pct)

    if first.entry.price is not None:
        return _point_within_zone(first.entry.price, second, tolerance_pct)
    if second.entry.price is not None:
        return _point_within_zone(second.entry.price, first, tolerance_pct)

    return False


def _zones_overlap(first: TradeSetup, second: TradeSetup, tolerance_pct: float) -> bool:
    assert first.entry.zone_low is not None and first.entry.zone_high is not None
    assert second.entry.zone_low is not None and second.entry.zone_high is not None

    first_low = min(first.entry.zone_low, first.entry.zone_high)
    first_high = max(first.entry.zone_low, first.entry.zone_high)
    second_low = min(second.entry.zone_low, second.entry.zone_high)
    second_high = max(second.entry.zone_low, second.entry.zone_high)

    overlap_low = max(first_low, second_low)
    overlap_high = min(first_high, second_high)
    if overlap_high >= overlap_low:
        return True

    midpoint_first = (first_low + first_high) / 2
    midpoint_second = (second_low + second_high) / 2
    return _close_enough(midpoint_first, midpoint_second, tolerance_pct)


def _point_within_zone(point: float, setup: TradeSetup, tolerance_pct: float) -> bool:
    if setup.entry.zone_low is None or setup.entry.zone_high is None:
        return False
    zone_low = min(setup.entry.zone_low, setup.entry.zone_high)
    zone_high = max(setup.entry.zone_low, setup.entry.zone_high)
    tolerance = max(abs(point), abs(zone_low), abs(zone_high)) * tolerance_pct
    return (zone_low - tolerance) <= point <= (zone_high + tolerance)


def _conditions_match(first: TradeSetup, second: TradeSetup, overlap_threshold: float) -> bool:
    first_conditions = " ".join(first.trigger_conditions + first.invalidation_conditions)
    second_conditions = " ".join(second.trigger_conditions + second.invalidation_conditions)

    if not first_conditions or not second_conditions:
        return False

    first_normalized = _normalize_text(first_conditions)
    second_normalized = _normalize_text(second_conditions)
    if first_normalized == second_normalized:
        return True

    first_tokens = set(first_normalized.split())
    second_tokens = set(second_normalized.split())
    if not first_tokens or not second_tokens:
        return False

    overlap = len(first_tokens & second_tokens) / min(len(first_tokens), len(second_tokens))
    return overlap >= overlap_threshold


def _targets_and_stop_match(first: TradeSetup, second: TradeSetup, tolerance_pct: float) -> bool:
    if first.stop_loss.price is not None and second.stop_loss.price is not None:
        if not _close_enough(first.stop_loss.price, second.stop_loss.price, tolerance_pct):
            return False

    if first.targets and second.targets:
        if not any(
            _close_enough(first_target.price, second_target.price, tolerance_pct)
            for first_target in first.targets
            for second_target in second.targets
        ):
            return False

    return True


def _close_enough(first: float, second: float, tolerance_pct: float) -> bool:
    reference = max(abs(first), abs(second), 1.0)
    return abs(first - second) <= (reference * tolerance_pct)


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", value.lower())).strip()


def _select_primary_setup(first: TradeSetup, second: TradeSetup) -> tuple[TradeSetup, TradeSetup]:
    first_score = (first.confidence, len(first.trigger_conditions) + len(first.invalidation_conditions), len(first.targets))
    second_score = (second.confidence, len(second.trigger_conditions) + len(second.invalidation_conditions), len(second.targets))
    if second_score > first_score:
        return second, first
    return first, second


def _merge_duplicate(primary: TradeSetup, secondary: TradeSetup) -> None:
    primary.quality_issues.append(QualityIssue(
        code="duplicate_mentions_collapsed",
        message="Repeated mention of the same setup was consolidated before storage.",
    ))

    primary.trigger_conditions = _merge_unique_strings(primary.trigger_conditions, secondary.trigger_conditions)
    primary.validation_conditions = _merge_unique_strings(primary.validation_conditions, secondary.validation_conditions)
    primary.invalidation_conditions = _merge_unique_strings(primary.invalidation_conditions, secondary.invalidation_conditions)

    if primary.entry.price is None and secondary.entry.price is not None:
        primary.entry.price = secondary.entry.price
    if primary.entry.zone_low is None and secondary.entry.zone_low is not None:
        primary.entry.zone_low = secondary.entry.zone_low
    if primary.entry.zone_high is None and secondary.entry.zone_high is not None:
        primary.entry.zone_high = secondary.entry.zone_high
    if primary.stop_loss.price is None and secondary.stop_loss.price is not None:
        primary.stop_loss = secondary.stop_loss

    existing_target_prices = [target.price for target in primary.targets]
    for target in secondary.targets:
        if not any(_close_enough(target.price, existing_price, 0.0) for existing_price in existing_target_prices):
            primary.targets.append(target)
            existing_target_prices.append(target.price)

    if secondary.raw_quote:
        quote_note = f"Duplicate mention: {secondary.raw_quote}"
        primary.analyst_notes = _append_note(primary.analyst_notes, quote_note)


def _merge_unique_strings(first: list[str], second: list[str]) -> list[str]:
    seen = {_normalize_text(item) for item in first if item}
    merged = list(first)
    for item in second:
        if not item:
            continue
        normalized = _normalize_text(item)
        if normalized in seen:
            continue
        merged.append(item)
        seen.add(normalized)
    return merged


def _append_note(existing: str, addition: str) -> str:
    if not existing:
        return addition
    if addition in existing:
        return existing
    return f"{existing} | {addition}"
