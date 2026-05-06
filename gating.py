"""Requirement gating rules for extracted trade setups.

These rules apply actionability/scope gating separate from structural validation.
Gates include: confidence, known-asset, allowed-ticker scope, entry, and conditions.
"""

from __future__ import annotations

from schema import QualityIssue, SetupStatus, TradeSetup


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
        setup.quality_issues.append(
            QualityIssue(
                code="low_confidence",
                message=f"Model confidence {setup.confidence} is below the configured minimum {min_confidence}.",
            )
        )
        setup.status = SetupStatus.SKIPPED
        return True

    if require_known_asset and _is_unknown_asset(setup):
        setup.quality_issues.append(
            QualityIssue(
                code="unknown_asset",
                message="Setup does not identify a usable asset ticker.",
            )
        )
        setup.status = SetupStatus.SKIPPED
        return True

    if allowed_tickers and setup.asset.ticker.upper() not in allowed_tickers:
        setup.quality_issues.append(
            QualityIssue(
                code="out_of_scope_asset",
                message=(
                    f"Setup asset {setup.asset.ticker} is outside the current trade scope "
                    f"({', '.join(sorted(allowed_tickers))})."
                ),
            )
        )
        setup.status = SetupStatus.SKIPPED
        return True

    if require_entry and not _is_conditional_setup(setup) and not _has_entry(setup):
        setup.quality_issues.append(
            QualityIssue(
                code="missing_entry",
                message="Setup is missing an entry price or entry zone.",
            )
        )
        setup.status = SetupStatus.SKIPPED
        return True

    if _is_conditional_setup(setup) and not _has_trigger_conditions(setup):
        setup.quality_issues.append(
            QualityIssue(
                code="missing_trigger_condition",
                message="Conditional setups must include at least one explicit trigger condition.",
            )
        )
        setup.status = SetupStatus.SKIPPED
        return True

    if require_condition and not _has_conditions(setup):
        setup.quality_issues.append(
            QualityIssue(
                code="missing_condition",
                message="Setup is missing both trigger and invalidation conditions.",
            )
        )
        setup.status = SetupStatus.SKIPPED
        return True

    return False


def _has_entry(setup: TradeSetup) -> bool:
    return setup.entry.price is not None or (
        setup.entry.zone_low is not None and setup.entry.zone_high is not None
    )


def _has_conditions(setup: TradeSetup) -> bool:
    return bool(setup.trigger_conditions or setup.invalidation_conditions)


def _has_trigger_conditions(setup: TradeSetup) -> bool:
    return bool(setup.trigger_conditions)


def _is_conditional_setup(setup: TradeSetup) -> bool:
    return str(setup.setup_type).lower() == "conditional"


def _is_unknown_asset(setup: TradeSetup) -> bool:
    ticker = setup.asset.ticker.strip().upper()
    return not ticker or ticker == "UNKNOWN"
