from __future__ import annotations

import unittest

from prompts import (
    build_extraction_prompt,
    build_judge_prompt,
    build_video_reconciler_prompt,
)


class PromptGuardrailTests(unittest.TestCase):
    def test_extraction_prompt_warns_against_tutorial_and_prior_plan_recaps(
        self,
    ) -> None:
        messages = build_extraction_prompt(
            "Bitcoin transcript",
            "Demo Video",
            config={"focus": {"trade_tickers": ["BTC"]}},
        )
        prompt_text = "\n".join(message["content"] for message in messages)

        self.assertIn("tutorial", prompt_text.lower())
        self.assertIn("already taken", prompt_text.lower())
        self.assertIn("weeks earlier", prompt_text.lower())

    def test_judge_prompt_rejects_historical_recaps_and_framework_examples(
        self,
    ) -> None:
        messages = build_judge_prompt(
            {
                "video_id": "v1",
                "video_title": "Demo",
                "channel_title": "Demo",
                "published_at": None,
                "raw_quote": "quote",
                "evidence_excerpt": "excerpt",
            },
            {"ticker": "BTC"},
        )
        prompt_text = "\n".join(message["content"] for message in messages)

        self.assertIn("already-open position", prompt_text.lower())
        self.assertIn("tutorial", prompt_text.lower())
        self.assertIn("framework", prompt_text.lower())

    def test_video_reconciler_prompt_keeps_distinct_trigger_families(self) -> None:
        messages = build_video_reconciler_prompt(
            {
                "video_id": "v1",
                "video_title": "Demo",
                "channel_title": "Demo",
                "published_at": None,
            },
            [{"setup_id": "s1"}],
        )
        prompt_text = "\n".join(message["content"] for message in messages)

        self.assertIn("different trigger families", prompt_text.lower())
        self.assertIn("support-retest", prompt_text.lower())
        self.assertIn("breakout-backtest", prompt_text.lower())


if __name__ == "__main__":
    unittest.main()
