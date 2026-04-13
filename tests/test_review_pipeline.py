from __future__ import annotations

import unittest

from review_pipeline import _effective_judge_verdict, extract_evidence_excerpt
from schema import ReviewVerdict


class ReviewPipelineTests(unittest.TestCase):
    def test_extract_evidence_excerpt_prefers_direct_quote_match(self) -> None:
        transcript = (
            "Intro commentary. "
            "I want to long Bitcoin above 95k with a stop below 90k and target 105k. "
            "More commentary afterwards."
        )

        excerpt = extract_evidence_excerpt(
            transcript,
            "I want to long Bitcoin above 95k with a stop below 90k and target 105k.",
            window_chars=80,
        )

        self.assertIn("long Bitcoin above 95k", excerpt)

    def test_extract_evidence_excerpt_handles_fuzzy_quote(self) -> None:
        transcript = "Analyst says daily close above 95k on Bitcoin would be the trigger for a long."
        quote = "daily close above 95k on bitcoin is the trigger for long"

        excerpt = extract_evidence_excerpt(transcript, quote, window_chars=90)

        self.assertIn("daily close above 95k", excerpt.lower())

    def test_effective_judge_verdict_hard_rejects_low_evidence_alignment(self) -> None:
        verdict = _effective_judge_verdict(
            {
                "verdict": "accept",
                "overall_score": 0.98,
                "assessments": [
                    {"criterion": "evidence_alignment", "score": 0.4, "rationale": "Weak evidence."},
                    {"criterion": "commentary_vs_setup", "score": 0.95, "rationale": ""},
                    {"criterion": "trade_structure", "score": 0.95, "rationale": ""},
                    {"criterion": "price_plausibility", "score": 0.95, "rationale": ""},
                    {"criterion": "actionability_completeness", "score": 0.95, "rationale": ""},
                ],
            },
            {"setup_accept_threshold": 0.85, "setup_reject_threshold": 0.65},
        )

        self.assertEqual(verdict, ReviewVerdict.REJECT)

    def test_effective_judge_verdict_hard_rejects_low_actionability_completeness(self) -> None:
        verdict = _effective_judge_verdict(
            {
                "verdict": "accept",
                "overall_score": 0.98,
                "assessments": [
                    {"criterion": "evidence_alignment", "score": 0.95, "rationale": ""},
                    {"criterion": "commentary_vs_setup", "score": 0.95, "rationale": ""},
                    {"criterion": "trade_structure", "score": 0.95, "rationale": ""},
                    {"criterion": "price_plausibility", "score": 0.95, "rationale": ""},
                    {"criterion": "actionability_completeness", "score": 0.6, "rationale": ""},
                ],
            },
            {
                "setup_accept_threshold": 0.85,
                "setup_reject_threshold": 0.65,
                "min_actionability_completeness": 0.75,
            },
        )

        self.assertEqual(verdict, ReviewVerdict.REJECT)

    def test_effective_judge_verdict_revises_mid_score_case(self) -> None:
        verdict = _effective_judge_verdict(
            {
                "verdict": "accept",
                "overall_score": 0.8,
                "assessments": [
                    {"criterion": "evidence_alignment", "score": 0.9, "rationale": ""},
                    {"criterion": "commentary_vs_setup", "score": 0.8, "rationale": ""},
                    {"criterion": "trade_structure", "score": 0.8, "rationale": ""},
                    {"criterion": "price_plausibility", "score": 0.9, "rationale": ""},
                    {"criterion": "actionability_completeness", "score": 0.75, "rationale": ""},
                ],
            },
            {"setup_accept_threshold": 0.85, "setup_reject_threshold": 0.65},
        )

        self.assertEqual(verdict, ReviewVerdict.REVISE)


if __name__ == "__main__":
    unittest.main()
