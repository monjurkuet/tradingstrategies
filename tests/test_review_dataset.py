from __future__ import annotations

import unittest

from review_dataset import build_gold_review_set, classify_review_bucket


def make_setup(
    setup_id: str,
    *,
    ticker: str = "BTC",
    status: str = "pending_review",
    quality_gate_passed: bool = True,
    judge_verdict: str = "accept",
    confidence: int = 4,
    quality_issues: list[dict] | None = None,
    review_trace: list[dict] | None = None,
    entry_price: float = 100_000.0,
) -> dict:
    return {
        "setup_id": setup_id,
        "status": status,
        "quality_gate_passed": quality_gate_passed,
        "judge_verdict": judge_verdict,
        "judge_score": 0.9,
        "confidence": confidence,
        "asset": {"ticker": ticker},
        "direction": "long",
        "timeframe": "swing",
        "entry": {"price": entry_price},
        "targets": [{"price": entry_price * 1.1}],
        "stop_loss": {"price": entry_price * 0.95},
        "trigger_conditions": ["break above support"],
        "validation_conditions": [],
        "invalidation_conditions": [],
        "raw_quote": "This is the setup quote",
        "evidence_excerpt": "This is the setup quote with nearby context.",
        "quality_issues": quality_issues or [],
        "review_trace": review_trace or [],
        "source": {
            "video_id": "vid-1",
            "video_title": "Video",
            "channel_title": "Channel",
            "published_at": "2026-04-12T00:00:00",
        },
    }


class ReviewDatasetTests(unittest.TestCase):
    def test_classify_review_bucket_prefers_duplicate_bucket(self) -> None:
        setup = make_setup(
            "dup-1",
            quality_gate_passed=False,
            judge_verdict="reject",
            quality_issues=[{"code": "video_reconciler_dropped", "message": "drop"}],
        )
        self.assertEqual(classify_review_bucket(setup), "duplicate_merge")

    def test_classify_review_bucket_marks_revise_cases(self) -> None:
        setup = make_setup(
            "revise-1",
            review_trace=[{"stage": "refiner"}],
        )
        self.assertEqual(classify_review_bucket(setup), "revise_case")

    def test_classify_review_bucket_handles_legacy_export_without_review_fields(
        self,
    ) -> None:
        setup = make_setup("legacy-1")
        setup.pop("quality_gate_passed")
        setup.pop("judge_verdict")
        setup.pop("judge_score")
        self.assertEqual(classify_review_bucket(setup), "clear_accept")

    def test_build_gold_review_set_prioritizes_implausible_examples(self) -> None:
        suspicious = make_setup(
            "gld-weird",
            ticker="GLD",
            quality_gate_passed=False,
            judge_verdict="reject",
            confidence=5,
            entry_price=4_800.0,
        )
        normal_reject = make_setup(
            "btc-reject",
            quality_gate_passed=False,
            judge_verdict="reject",
            confidence=2,
        )
        accept = make_setup("accept-1")
        revise = make_setup("revise-2", review_trace=[{"stage": "arbiter"}])
        duplicate = make_setup(
            "dup-2",
            quality_gate_passed=False,
            judge_verdict="reject",
            quality_issues=[{"code": "video_reconciler_dropped", "message": "drop"}],
        )

        review_set = build_gold_review_set(
            [normal_reject, suspicious, accept, revise, duplicate],
            sample_size=4,
        )

        self.assertEqual(review_set["sample_size_actual"], 4)
        candidate_ids = [
            candidate["current_system"]["setup_id"]
            for candidate in review_set["candidates"]
        ]
        self.assertIn("gld-weird", candidate_ids)
        self.assertIn("accept-1", candidate_ids)
        self.assertIn("dup-2", candidate_ids)
        self.assertIn("revise-2", candidate_ids)


if __name__ == "__main__":
    unittest.main()
