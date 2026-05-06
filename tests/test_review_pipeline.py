from __future__ import annotations

import unittest

from review_contracts import effective_judge_verdict
from review_pipeline import extract_evidence_excerpt
from schema import ReviewVerdict
from setup_state import SetupStatus as CanonicalSetupStatus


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
        verdict = effective_judge_verdict(
            {
                "verdict": "accept",
                "overall_score": 0.98,
                "assessments": [
                    {
                        "criterion": "evidence_alignment",
                        "score": 0.4,
                        "rationale": "Weak evidence.",
                    },
                    {
                        "criterion": "commentary_vs_setup",
                        "score": 0.95,
                        "rationale": "",
                    },
                    {"criterion": "trade_structure", "score": 0.95, "rationale": ""},
                    {"criterion": "price_plausibility", "score": 0.95, "rationale": ""},
                    {
                        "criterion": "actionability_completeness",
                        "score": 0.95,
                        "rationale": "",
                    },
                ],
            },
            {"setup_accept_threshold": 0.85, "setup_reject_threshold": 0.65},
        )

        self.assertEqual(verdict, ReviewVerdict.REJECT)

    def test_effective_judge_verdict_hard_rejects_low_actionability_completeness(
        self,
    ) -> None:
        verdict = effective_judge_verdict(
            {
                "verdict": "accept",
                "overall_score": 0.98,
                "assessments": [
                    {"criterion": "evidence_alignment", "score": 0.95, "rationale": ""},
                    {
                        "criterion": "commentary_vs_setup",
                        "score": 0.95,
                        "rationale": "",
                    },
                    {"criterion": "trade_structure", "score": 0.95, "rationale": ""},
                    {"criterion": "price_plausibility", "score": 0.95, "rationale": ""},
                    {
                        "criterion": "actionability_completeness",
                        "score": 0.6,
                        "rationale": "",
                    },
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
        verdict = effective_judge_verdict(
            {
                "verdict": "accept",
                "overall_score": 0.8,
                "assessments": [
                    {"criterion": "evidence_alignment", "score": 0.9, "rationale": ""},
                    {"criterion": "commentary_vs_setup", "score": 0.8, "rationale": ""},
                    {"criterion": "trade_structure", "score": 0.8, "rationale": ""},
                    {"criterion": "price_plausibility", "score": 0.9, "rationale": ""},
                    {
                        "criterion": "actionability_completeness",
                        "score": 0.75,
                        "rationale": "",
                    },
                ],
            },
            {"setup_accept_threshold": 0.85, "setup_reject_threshold": 0.65},
        )

        self.assertEqual(verdict, ReviewVerdict.REVISE)

    def test_effective_judge_verdict_accepts_conditional_setup_without_entry(
        self,
    ) -> None:
        verdict = effective_judge_verdict(
            {
                "verdict": "accept",
                "setup_type": "conditional",
                "overall_score": 0.9,
                "assessments": [
                    {"criterion": "evidence_alignment", "score": 0.92, "rationale": ""},
                    {
                        "criterion": "commentary_vs_setup",
                        "score": 0.91,
                        "rationale": "",
                    },
                    {"criterion": "trade_structure", "score": 0.88, "rationale": ""},
                    {"criterion": "price_plausibility", "score": 0.95, "rationale": ""},
                    {
                        "criterion": "actionability_completeness",
                        "score": 0.1,
                        "rationale": "",
                    },
                ],
            },
            {
                "setup_accept_threshold": 0.85,
                "setup_reject_threshold": 0.65,
                "min_actionability_completeness": 0.75,
            },
        )

        self.assertEqual(verdict, ReviewVerdict.CONDITIONAL_ACCEPT)

    def test_review_accept_transitions_status_to_pending(self) -> None:
        """Test that accepted reviews transition status from PENDING_REVIEW to PENDING."""
        from analyze_transcript import parse_llm_response
        from tests.test_analysis_flow import (
            make_config,
            make_source,
            make_setup,
            make_response,
            make_judge_response,
            make_llm_bundle,
        )

        config = make_config()
        config["review"]["enabled"] = True
        llm_bundle = make_llm_bundle(
            judge_responses=[make_judge_response("accept", overall_score=0.93)],
        )

        setups, metrics = parse_llm_response(
            make_response([make_setup("BTC")]),
            "video-123",
            make_source(),
            "I want to long BTC above 100k.",
            config,
            llm_bundle,
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        setup = setups[0]
        # Accepted setups should transition to PENDING status
        self.assertEqual(setup.status, CanonicalSetupStatus.PENDING)
        # Status history should have an entry for the transition
        self.assertEqual(len(setup.status_history), 1)
        self.assertEqual(
            setup.status_history[0].old_status, CanonicalSetupStatus.PENDING_REVIEW
        )
        self.assertEqual(
            setup.status_history[0].new_status, CanonicalSetupStatus.PENDING
        )

    def test_review_accepts_conditional_setup_and_marks_pending(self) -> None:
        """Conditional setups accepted by review should transition to PENDING and keep conditional type."""
        from analyze_transcript import parse_llm_response
        from tests.test_analysis_flow import (
            make_config,
            make_source,
            make_setup,
            make_response,
            make_judge_response,
            make_llm_bundle,
        )

        config = make_config()
        config["review"]["enabled"] = True
        raw_setup = make_setup("BTC")
        raw_setup["setup_type"] = "conditional"
        raw_setup["entry"]["price"] = None
        raw_setup["entry"]["zone_low"] = None
        raw_setup["entry"]["zone_high"] = None
        raw_setup["trigger_conditions"] = ["Weekly close above 76k"]
        raw_setup["validation_conditions"] = ["Hold above the breakout"]
        raw_setup["invalidation_conditions"] = ["Lose 73k"]
        raw_setup["raw_quote"] = "If BTC closes above 76k, I'll look long toward 85k."
        llm_bundle = make_llm_bundle(
            judge_responses=[make_judge_response("accept", overall_score=0.93)],
        )

        setups, metrics = parse_llm_response(
            make_response([raw_setup]),
            "video-123",
            make_source(),
            "If BTC closes above 76k, I'll look long toward 85k.",
            config,
            llm_bundle,
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        setup = setups[0]
        self.assertEqual(setup.setup_type, "conditional")
        self.assertEqual(setup.status, CanonicalSetupStatus.PENDING)
        self.assertEqual(setup.judge_verdict, ReviewVerdict.CONDITIONAL_ACCEPT)
        self.assertTrue(setup.quality_gate_passed)
        self.assertEqual(metrics.judge_accept_count, 1)

    def test_review_rejected_transitions_status_to_skipped(self) -> None:
        """Test that rejected reviews transition status to SKIPPED with history entry."""
        from analyze_transcript import parse_llm_response
        from tests.test_analysis_flow import (
            make_config,
            make_source,
            make_setup,
            make_response,
            make_judge_response,
            make_llm_bundle,
        )

        config = make_config()
        config["review"]["enabled"] = True
        llm_bundle = make_llm_bundle(
            judge_responses=[make_judge_response("reject", overall_score=0.40)],
        )

        setups, metrics = parse_llm_response(
            make_response([make_setup("BTC")]),
            "video-123",
            make_source(),
            "I want to long BTC above 100k.",
            config,
            llm_bundle,
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        setup = setups[0]
        # Rejected setups should be SKIPPED
        self.assertEqual(setup.status, CanonicalSetupStatus.SKIPPED)
        # Status history should have an entry for the transition
        self.assertEqual(len(setup.status_history), 1)
        self.assertEqual(
            setup.status_history[0].old_status, CanonicalSetupStatus.PENDING_REVIEW
        )
        self.assertEqual(
            setup.status_history[0].new_status, CanonicalSetupStatus.SKIPPED
        )
        # Verify judge_verdict is REJECT
        self.assertEqual(setup.judge_verdict, ReviewVerdict.REJECT)

    def test_review_unavailable_transitions_status_to_skipped(self) -> None:
        """Test that unavailable reviews transition status to SKIPPED with history entry."""
        from analyze_transcript import parse_llm_response
        from tests.test_analysis_flow import (
            make_config,
            make_source,
            make_setup,
            make_response,
            make_llm_bundle,
        )

        config = make_config()
        config["review"]["enabled"] = True
        llm_bundle = make_llm_bundle(judge_responses=[None])

        setups, metrics = parse_llm_response(
            make_response([make_setup("BTC")]),
            "video-123",
            make_source(),
            "I want to long BTC above 100k.",
            config,
            llm_bundle,
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        setup = setups[0]
        # Unavailable reviews should be SKIPPED
        self.assertEqual(setup.status, CanonicalSetupStatus.SKIPPED)
        # Status history should have an entry for the transition
        self.assertEqual(len(setup.status_history), 1)
        self.assertEqual(
            setup.status_history[0].old_status, CanonicalSetupStatus.PENDING_REVIEW
        )
        self.assertEqual(
            setup.status_history[0].new_status, CanonicalSetupStatus.SKIPPED
        )
        # Verify judge_verdict is UNAVAILABLE
        self.assertEqual(setup.judge_verdict, ReviewVerdict.UNAVAILABLE)

    def test_video_reconciler_drop_transitions_status_to_skipped(self) -> None:
        """Test that video reconciler drops transition status to SKIPPED with history entry."""
        from analyze_transcript import parse_llm_response
        from tests.test_analysis_flow import (
            make_config,
            make_source,
            make_setup,
            make_response,
            make_judge_response,
            make_llm_bundle,
            make_reconciler_response,
        )
        from setup_parser import build_trade_setup

        config = make_config()
        config["review"]["enabled"] = True
        first = make_setup("BTC")
        second = make_setup("BTC")
        second["entry"]["price"] = 100200
        source = make_source()
        first_setup_id = build_trade_setup(first, source, config).setup_id
        second_setup_id = build_trade_setup(second, source, config).setup_id
        llm_bundle = make_llm_bundle(
            judge_responses=[
                make_judge_response("accept", overall_score=0.92),
                make_judge_response("accept", overall_score=0.88),
            ],
            arbiter_responses=[
                make_reconciler_response(
                    {
                        "setup_id": first_setup_id,
                        "action": "keep",
                        "reason": "Primary mention",
                    },
                    {
                        "setup_id": second_setup_id,
                        "action": "drop",
                        "reason": "Duplicate mention",
                    },
                )
            ],
        )

        setups, metrics = parse_llm_response(
            make_response([first, second]),
            "video-123",
            source,
            "I want to long BTC above 100k. I still want to long BTC above 100k.",
            config,
            llm_bundle,
            extraction_path="single_call",
        )

        # Find the dropped setup
        dropped = [s for s in setups if s.status == CanonicalSetupStatus.SKIPPED]
        self.assertGreaterEqual(len(dropped), 1)
        # Dropped setup should have status history entry
        for setup in dropped:
            self.assertGreaterEqual(len(setup.status_history), 1)
            # Last history entry should show PENDING_REVIEW -> SKIPPED or PENDING -> SKIPPED
            last_entry = setup.status_history[-1]
            self.assertEqual(last_entry.new_status, CanonicalSetupStatus.SKIPPED)


if __name__ == "__main__":
    unittest.main()
