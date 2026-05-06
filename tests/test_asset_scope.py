from __future__ import annotations

import unittest

from asset_scope import (
    build_extraction_scope_note,
    get_allowed_trade_tickers,
    normalize_ticker_symbol,
)


class AssetScopeTests(unittest.TestCase):
    def test_default_allowed_trade_tickers_are_btc_only(self) -> None:
        self.assertEqual(get_allowed_trade_tickers({}), {"BTC"})

    def test_normalize_ticker_symbol_maps_bitcoin_aliases(self) -> None:
        config = {}
        self.assertEqual(normalize_ticker_symbol("BTCUSD", config=config), "BTC")
        self.assertEqual(normalize_ticker_symbol("xbt/usd", config=config), "BTC")
        self.assertEqual(
            normalize_ticker_symbol("", full_name="Bitcoin", config=config), "BTC"
        )

    def test_scope_note_is_bitcoin_specific(self) -> None:
        note = build_extraction_scope_note({})
        self.assertIn("Extract only Bitcoin trade setups", note)
        self.assertIn("Do NOT emit those other assets as standalone trade setups", note)


if __name__ == "__main__":
    unittest.main()
