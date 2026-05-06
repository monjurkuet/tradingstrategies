"""
Helpers for trade-asset scope and ticker normalization.
"""

from __future__ import annotations

import re

from schema import TradeSetup


DEFAULT_TICKER_ALIASES = {
    "BTC": {
        "BTC",
        "XBT",
        "BTCUSD",
        "XBTUSD",
        "BTCUSDT",
        "BITCOIN",
        "WBTC",
    },
}


def get_allowed_trade_tickers(config: dict) -> set[str]:
    focus = config.get("focus", {})
    configured = focus.get("trade_tickers", ["BTC"])
    allowed: set[str] = set()
    for ticker in configured:
        normalized = _normalize_symbol(ticker)
        if normalized:
            allowed.add(normalized)
    return allowed or {"BTC"}


def get_ticker_aliases(config: dict) -> dict[str, set[str]]:
    aliases: dict[str, set[str]] = {
        canonical: {
            _normalize_symbol(alias) for alias in alias_set if _normalize_symbol(alias)
        }
        for canonical, alias_set in DEFAULT_TICKER_ALIASES.items()
    }

    configured_aliases = config.get("focus", {}).get("ticker_aliases", {})
    if isinstance(configured_aliases, dict):
        for canonical, raw_aliases in configured_aliases.items():
            canonical_symbol = _normalize_symbol(canonical)
            if not canonical_symbol:
                continue
            alias_set = aliases.setdefault(canonical_symbol, set())
            alias_set.add(canonical_symbol)
            if isinstance(raw_aliases, list):
                for alias in raw_aliases:
                    normalized = _normalize_symbol(alias)
                    if normalized:
                        alias_set.add(normalized)

    for canonical, alias_set in aliases.items():
        alias_set.add(canonical)

    return aliases


def normalize_ticker_symbol(
    raw_ticker: str | None, *, full_name: str | None = None, config: dict
) -> str:
    raw_symbol = _normalize_symbol(raw_ticker)
    full_name_symbol = _normalize_symbol(full_name)
    aliases = get_ticker_aliases(config)

    for canonical, alias_set in aliases.items():
        if raw_symbol in alias_set or full_name_symbol in alias_set:
            return canonical

    if "BITCOIN" in full_name_symbol:
        return "BTC"

    if raw_symbol:
        return raw_symbol

    return "UNKNOWN"


def build_extraction_scope_note(config: dict) -> str:
    allowed = sorted(get_allowed_trade_tickers(config))
    if allowed == ["BTC"]:
        return (
            "SCOPE RULES:\n"
            "- Extract only Bitcoin trade setups.\n"
            "- Mentions of ETH, gold, silver, SPX, DXY, altcoins, or other assets may matter as context for Bitcoin.\n"
            "- Do NOT emit those other assets as standalone trade setups.\n"
            "- If another asset is discussed only to explain Bitcoin direction or macro context, keep it out of the setups list.\n"
        )

    allowed_str = ", ".join(allowed)
    return (
        "SCOPE RULES:\n"
        f"- Extract only trade setups whose canonical ticker is one of: {allowed_str}.\n"
        "- Other assets may appear as context but must not be returned as standalone setups.\n"
    )


def text_mentions_ticker(text: str | None, ticker: str, config: dict) -> bool:
    normalized_text = _normalize_symbol(text)
    if not normalized_text:
        return False

    normalized_ticker = _normalize_symbol(ticker)
    if not normalized_ticker:
        return False

    aliases = get_ticker_aliases(config).get(normalized_ticker, {normalized_ticker})
    return any(alias and alias in normalized_text for alias in aliases)


def setup_has_explicit_asset_context(setup: TradeSetup, config: dict) -> bool:
    ticker = setup.asset.ticker
    if not ticker or ticker.upper() == "UNKNOWN":
        return False

    evidence_text = " ".join(
        part
        for part in (setup.raw_quote, setup.evidence_excerpt, setup.analyst_notes)
        if part
    )
    return text_mentions_ticker(evidence_text, ticker, config)


def _normalize_symbol(value: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper()).strip()
