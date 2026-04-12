from __future__ import annotations

import unittest

from analyze_transcript import _extract_json_text


class ParsingTests(unittest.TestCase):
    def test_extract_json_text_accepts_plain_json(self) -> None:
        raw = '{"setups": []}'
        self.assertEqual(_extract_json_text(raw), raw)

    def test_extract_json_text_accepts_fenced_json(self) -> None:
        raw = '```json\n{"setups": [], "extraction_notes": "ok"}\n```'
        self.assertEqual(_extract_json_text(raw), '{"setups": [], "extraction_notes": "ok"}')

    def test_extract_json_text_finds_json_inside_noise(self) -> None:
        raw = 'Here is the result:\n{"setups": []}\nThanks.'
        self.assertEqual(_extract_json_text(raw), '{"setups": []}')


if __name__ == "__main__":
    unittest.main()
