from __future__ import annotations

import unittest

from analyze_transcript import _extract_json_text
from schema import SourceInfo
from setup_parser import build_trade_setup


class ParsingTests(unittest.TestCase):
    def test_extract_json_text_accepts_plain_json(self) -> None:
        raw = '{"setups": []}'
        self.assertEqual(_extract_json_text(raw), raw)

    def test_extract_json_text_accepts_fenced_json(self) -> None:
        raw = '```json\n{"setups": [], "extraction_notes": "ok"}\n```'
        self.assertEqual(
            _extract_json_text(raw), '{"setups": [], "extraction_notes": "ok"}'
        )

    def test_extract_json_text_finds_json_inside_noise(self) -> None:
        raw = 'Here is the result:\n{"setups": []}\nThanks.'
        self.assertEqual(_extract_json_text(raw), '{"setups": []}')

    def test_build_trade_setup_parses_decimal_k_notation_and_sorts_entry_zone(
        self,
    ) -> None:
        source = SourceInfo(
            video_id="video-123",
            video_title="Demo Video",
            channel_id="channel-123",
            channel_title="Demo Channel",
            published_at=None,
            video_url="https://example.com/watch?v=video-123",
        )
        config = {"storage": {"setup_expiry_days": 30}}
        raw_setup = {
            "ticker": "BTC",
            "asset_type": "crypto",
            "direction": "long",
            "timeframe": "swing",
            "setup_type": "conditional",
            "entry": {
                "price": None,
                "zone_low": "66k",
                "zone_high": "64.5k",
                "entry_type": "limit",
                "notes": "",
            },
            "targets": [],
            "stop_loss": {
                "price": None,
                "stop_type": "hard",
                "notes": "",
            },
            "trigger_conditions": ["Weekly close above 76k"],
            "validation_conditions": [],
            "invalidation_conditions": ["Lose 73k"],
            "confidence": 4,
            "raw_quote": "If BTC closes above 76k, I'll look long toward 85k.",
            "analyst_notes": "",
        }

        setup = build_trade_setup(raw_setup, source, config)

        self.assertEqual(setup.setup_type, "conditional")
        self.assertEqual(setup.entry.zone_low, 64500.0)
        self.assertEqual(setup.entry.zone_high, 66000.0)


if __name__ == "__main__":
    unittest.main()
