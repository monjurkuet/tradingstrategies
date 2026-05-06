"""Tests for the validation module.

Most validation functionality is already covered by tests in test_analysis_flow.py.
This file focuses on unit testing the helper functions and edge cases.
"""

from __future__ import annotations

import unittest

from validation import (
    DEFAULT_ASSET_PRICE_BOUNDS,
    _asset_price_bounds,
)


class AssetPriceBoundsTests(unittest.TestCase):
    """Tests for _asset_price_bounds helper."""

    def test_returns_default_bounds_for_known_ticker(self) -> None:
        """Should return bounds for known assets."""
        config = {"quality": {}}
        bounds = _asset_price_bounds(config, "BTC")
        self.assertIsNotNone(bounds)
        self.assertEqual(bounds["min"], 1_000.0)
        self.assertEqual(bounds["max"], 1_500_000.0)

    def test_returns_none_for_unknown_ticker(self) -> None:
        """Should return None for unknown assets."""
        config = {"quality": {}}
        bounds = _asset_price_bounds(config, "UNKNOWN")
        self.assertIsNone(bounds)

    def test_config_bounds_override_defaults(self) -> None:
        """Config bounds should override defaults."""
        config = {
            "quality": {"asset_price_bounds": {"BTC": {"min": 50000, "max": 200000}}}
        }
        bounds = _asset_price_bounds(config, "BTC")
        self.assertEqual(bounds["min"], 50000)
        self.assertEqual(bounds["max"], 200000)

    def test_case_insensitive_ticker(self) -> None:
        """Ticker lookup should be case insensitive."""
        config = {"quality": {}}
        bounds_lower = _asset_price_bounds(config, "btc")
        bounds_upper = _asset_price_bounds(config, "BTC")
        self.assertEqual(bounds_lower, bounds_upper)

    def test_missing_bounds_keys_returns_none(self) -> None:
        """Bounds without min/max keys should return None."""
        config = {
            "quality": {
                "asset_price_bounds": {
                    "BTC": {"min": 1000}  # Missing 'max'
                }
            }
        }
        bounds = _asset_price_bounds(config, "BTC")
        self.assertIsNone(bounds)


class DefaultAssetPriceBoundsTests(unittest.TestCase):
    """Tests for DEFAULT_ASSET_PRICE_BOUNDS constant."""

    def test_contains_expected_assets(self) -> None:
        """Should contain expected asset tickers."""
        expected = ["BTC", "ETH", "XRP", "SPY", "QQQ", "GLD", "GOLD", "SILVER"]
        for ticker in expected:
            self.assertIn(ticker, DEFAULT_ASSET_PRICE_BOUNDS)

    def test_bounds_have_min_and_max(self) -> None:
        """All bounds should have min and max keys."""
        for ticker, bounds in DEFAULT_ASSET_PRICE_BOUNDS.items():
            self.assertIn("min", bounds)
            self.assertIn("max", bounds)
            self.assertLess(bounds["min"], bounds["max"])

    def test_btc_bounds_are_reasonable(self) -> None:
        """BTC bounds should cover historical price range."""
        btc_bounds = DEFAULT_ASSET_PRICE_BOUNDS["BTC"]
        self.assertLessEqual(btc_bounds["min"], 1000)
        self.assertGreaterEqual(btc_bounds["max"], 100000)

    def test_eth_bounds_are_reasonable(self) -> None:
        """ETH bounds should cover historical price range."""
        eth_bounds = DEFAULT_ASSET_PRICE_BOUNDS["ETH"]
        self.assertLessEqual(eth_bounds["min"], 100)
        self.assertGreaterEqual(eth_bounds["max"], 10000)


if __name__ == "__main__":
    unittest.main()
