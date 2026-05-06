from __future__ import annotations

import copy
import json
import unittest

from analyze_transcript import analyze_transcript, parse_llm_response
from fetch_videos import VideoWithTranscript
from schema import ReviewVerdict, SourceInfo, SetupStatus
from setup_parser import build_trade_setup


BASE_CONFIG = {
    "llm": {
        "max_tokens": 4096,
    },
    "extraction": {
        "strategy": "single_call_first",
        "single_call_max_chars": 500000,
        "chunk_size_chars": 12000,
        "chunk_overlap_chars": 500,
        "min_confidence": 2,
        "require_entry": True,
        "require_condition": True,
        "max_setups_per_video": 20,
    },
    "storage": {
        "setup_expiry_days": 30,
    },
    "quality": {
        "max_zone_width_pct": 0.35,
        "max_level_ratio": 8.0,
        "dedup_entry_tolerance_pct": 0.01,
        "dedup_condition_token_overlap": 0.6,
    },
    "review": {
        "enabled": False,
        "judge_required_for_actionable": True,
        "max_refine_rounds": 1,
        "evidence_window_chars": 1200,
        "setup_accept_threshold": 0.85,
        "setup_reject_threshold": 0.65,
        "fail_mode": "non_actionable_on_review_failure",
        "video_reconciler_enabled": True,
    },
}


def make_config() -> dict:
    return copy.deepcopy(BASE_CONFIG)


def make_video(transcript_text: str) -> VideoWithTranscript:
    return VideoWithTranscript(
        {
            "video_id": "video-123",
            "title": "Demo Video",
            "channel_id": "channel-123",
            "channel_title": "Demo Channel",
        },
        transcript_text,
    )


def make_source() -> SourceInfo:
    video = make_video("demo transcript")
    return SourceInfo(
        video_id=video.video_id,
        video_title=video.title,
        channel_id=video.channel_id,
        channel_title=video.channel_title,
        published_at=video.published_at,
        video_url=video.video_url,
    )


def make_setup(ticker: str = "BTC") -> dict:
    return {
        "ticker": ticker,
        "asset_type": "crypto",
        "direction": "long",
        "timeframe": "swing",
        "entry": {
            "price": 100000,
            "zone_low": None,
            "zone_high": None,
            "entry_type": "limit",
            "notes": "",
        },
        "targets": [{"price": 110000, "label": "TP1"}],
        "stop_loss": {
            "price": 95000,
            "stop_type": "hard",
            "notes": "",
        },
        "trigger_conditions": ["Daily close above 100k"],
        "validation_conditions": [],
        "invalidation_conditions": ["Daily close below 95k"],
        "confidence": 4,
        "raw_quote": "I want to long BTC above 100k.",
        "analyst_notes": "",
    }


def make_response(setups: list[dict], extraction_notes: str = "") -> str:
    return json.dumps({"setups": setups, "extraction_notes": extraction_notes})


def make_judge_response(
    verdict: str,
    *,
    overall_score: float = 0.9,
    issue_codes: list[str] | None = None,
    summary: str = "",
    assessments: list[dict] | None = None,
) -> str:
    if assessments is None:
        assessments = [
            {
                "criterion": "evidence_alignment",
                "score": 0.95,
                "rationale": "Directly supported.",
            },
            {
                "criterion": "commentary_vs_setup",
                "score": 0.95,
                "rationale": "Explicit setup.",
            },
            {
                "criterion": "trade_structure",
                "score": 0.95,
                "rationale": "Internally coherent.",
            },
            {
                "criterion": "price_plausibility",
                "score": 0.95,
                "rationale": "Plausible price scale.",
            },
            {
                "criterion": "actionability_completeness",
                "score": 0.95,
                "rationale": "Enough detail.",
            },
        ]
    return json.dumps(
        {
            "verdict": verdict,
            "overall_score": overall_score,
            "assessments": assessments,
            "issue_codes": issue_codes or [],
            "summary": summary,
        }
    )


def make_refiner_response(
    setup: dict | None, summary: str = "", issue_codes: list[str] | None = None
) -> str:
    return json.dumps(
        {
            "setup": setup,
            "summary": summary,
            "issue_codes": issue_codes or [],
        }
    )


def make_arbiter_response(
    verdict: str, overall_score: float = 0.9, summary: str = ""
) -> str:
    return json.dumps(
        {
            "verdict": verdict,
            "overall_score": overall_score,
            "issue_codes": [],
            "summary": summary,
        }
    )


def make_reconciler_response(*decisions: dict, summary: str = "") -> str:
    return json.dumps(
        {
            "decisions": list(decisions),
            "summary": summary,
        }
    )


class FakeLLMClient:
    def __init__(self, responses: list[str | None], model: str = "fake-model"):
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.model = model

    def chat(self, messages: list[dict], max_tokens: int = 4096) -> str | None:
        self.calls.append({"messages": messages, "max_tokens": max_tokens})
        if not self.responses:
            raise AssertionError("Unexpected LLM call")
        return self.responses.pop(0)


def make_llm_bundle(
    *,
    extractor_responses: list[str | None] | None = None,
    judge_responses: list[str | None] | None = None,
    refiner_responses: list[str | None] | None = None,
    arbiter_responses: list[str | None] | None = None,
) -> dict[str, FakeLLMClient]:
    return {
        "extractor": FakeLLMClient(extractor_responses or [], model="extractor-model"),
        "judge": FakeLLMClient(judge_responses or [], model="judge-model"),
        "refiner": FakeLLMClient(refiner_responses or [], model="refiner-model"),
        "arbiter": FakeLLMClient(arbiter_responses or [], model="arbiter-model"),
    }


class AnalysisFlowTests(unittest.TestCase):
    def test_single_call_first_uses_one_request_below_threshold(self) -> None:
        config = make_config()
        transcript = "x" * 20000
        llm_client = FakeLLMClient(
            [make_response([make_setup()], "single call worked")],
            model="extractor-model",
        )

        with self.assertLogs("analyze_transcript", level="INFO") as logs:
            result = analyze_transcript(make_video(transcript), llm_client, config)

        self.assertEqual(len(llm_client.calls), 1)
        self.assertEqual(result.chunks_processed, 1)
        self.assertEqual(len(result.setups), 1)
        self.assertNotIn(
            "[Note: This is chunk", llm_client.calls[0]["messages"][1]["content"]
        )
        self.assertIn("Extraction path: single_call", "\n".join(logs.output))

    def test_transcript_over_threshold_uses_chunked_flow(self) -> None:
        config = make_config()
        config["extraction"]["single_call_max_chars"] = 30
        config["extraction"]["chunk_size_chars"] = 15
        config["extraction"]["chunk_overlap_chars"] = 0
        transcript = "x" * 35
        llm_client = FakeLLMClient(
            [
                make_response([make_setup("BTC")]),
                make_response([make_setup("ETH")]),
                make_response([make_setup("SOL")]),
                make_response([make_setup("BTC")], "merged"),
            ],
            model="extractor-model",
        )

        with self.assertLogs("analyze_transcript", level="INFO") as logs:
            result = analyze_transcript(make_video(transcript), llm_client, config)

        self.assertEqual(len(llm_client.calls), 4)
        self.assertEqual(result.chunks_processed, 3)
        self.assertIn(
            "[Note: This is chunk 1 of 3", llm_client.calls[0]["messages"][1]["content"]
        )
        self.assertIn("Extraction path: chunked", "\n".join(logs.output))

    def test_single_call_timeout_falls_back_to_chunked(self) -> None:
        config = make_config()
        transcript = "x" * 13000
        llm_client = FakeLLMClient(
            [
                None,
                make_response([make_setup("BTC")]),
                make_response([make_setup("ETH")]),
                make_response([make_setup("BTC")], "merged"),
            ],
            model="extractor-model",
        )

        with self.assertLogs("analyze_transcript", level="INFO") as logs:
            result = analyze_transcript(make_video(transcript), llm_client, config)

        combined_logs = "\n".join(logs.output)
        self.assertEqual(len(llm_client.calls), 4)
        self.assertEqual(result.chunks_processed, 2)
        self.assertIn("Extraction path: single_call_fallback_to_chunked", combined_logs)

    def test_single_call_malformed_json_falls_back_to_chunked(self) -> None:
        config = make_config()
        transcript = "x" * 13000
        llm_client = FakeLLMClient(
            [
                "not-json",
                make_response([make_setup("BTC")]),
                make_response([make_setup("ETH")]),
                make_response([make_setup("BTC")], "merged"),
            ],
            model="extractor-model",
        )

        with self.assertLogs("analyze_transcript", level="WARNING") as logs:
            result = analyze_transcript(make_video(transcript), llm_client, config)

        self.assertEqual(len(llm_client.calls), 4)
        self.assertEqual(result.chunks_processed, 2)
        self.assertIn("single_call_fallback_to_chunked", "\n".join(logs.output))

    def test_provider_rejection_falls_back_to_chunked(self) -> None:
        config = make_config()
        transcript = "x" * 13000
        llm_client = FakeLLMClient(
            [
                None,
                make_response([make_setup("BTC")]),
                make_response([make_setup("ETH")]),
                make_response([make_setup("BTC")], "merged"),
            ],
            model="extractor-model",
        )

        result = analyze_transcript(make_video(transcript), llm_client, config)

        self.assertEqual(len(llm_client.calls), 4)
        self.assertEqual(len(result.setups), 1)

    def test_structurally_invalid_short_is_skipped_and_not_actionable(self) -> None:
        config = make_config()
        raw_setup = make_setup("ZEC")
        raw_setup["direction"] = "short"
        raw_setup["entry"]["price"] = 315
        raw_setup["stop_loss"]["price"] = 290
        raw_setup["targets"] = [{"price": 250, "label": "TP1"}]
        raw_setup["trigger_conditions"] = ["Break below 315"]
        raw_setup["invalidation_conditions"] = []

        setups, metrics = parse_llm_response(
            make_response([raw_setup]),
            "video-123",
            make_source(),
            "demo transcript",
            config,
            make_llm_bundle(),
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        self.assertEqual(setups[0].status, SetupStatus.SKIPPED)
        self.assertFalse(setups[0].is_actionable())
        self.assertIn(
            "stop_loss_not_above_entry",
            [issue.code for issue in setups[0].quality_issues],
        )
        self.assertEqual(metrics.skipped_setup_count, 1)
        self.assertEqual(metrics.validation_issue_count, 1)

    def test_unknown_asset_is_skipped_by_requirement_filters(self) -> None:
        config = make_config()
        raw_setup = make_setup("UNKNOWN")

        setups, metrics = parse_llm_response(
            make_response([raw_setup]),
            "video-123",
            make_source(),
            "demo transcript",
            config,
            make_llm_bundle(),
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        self.assertEqual(setups[0].status, SetupStatus.SKIPPED)
        self.assertIn(
            "unknown_asset", [issue.code for issue in setups[0].quality_issues]
        )
        self.assertEqual(metrics.actionable_setup_count, 0)

    def test_out_of_scope_asset_is_skipped(self) -> None:
        config = make_config()
        raw_setup = make_setup("ETH")
        raw_setup["entry"]["price"] = 3500
        raw_setup["targets"] = [{"price": 4200, "label": "TP1"}]
        raw_setup["stop_loss"]["price"] = 3000
        raw_setup["trigger_conditions"] = ["Daily close above 3500"]
        raw_setup["invalidation_conditions"] = ["Daily close below 3000"]

        setups, metrics = parse_llm_response(
            make_response([raw_setup]),
            "video-123",
            make_source(),
            "demo transcript",
            config,
            make_llm_bundle(),
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        self.assertEqual(setups[0].status, SetupStatus.SKIPPED)
        self.assertIn(
            "out_of_scope_asset", [issue.code for issue in setups[0].quality_issues]
        )
        self.assertEqual(metrics.actionable_setup_count, 0)

    def test_bitcoin_alias_normalizes_to_btc(self) -> None:
        config = make_config()
        raw_setup = make_setup("BTCUSD")

        setups, metrics = parse_llm_response(
            make_response([raw_setup]),
            "video-123",
            make_source(),
            "demo transcript",
            config,
            make_llm_bundle(),
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        self.assertEqual(setups[0].asset.ticker, "BTC")
        self.assertNotEqual(setups[0].status, SetupStatus.SKIPPED)
        self.assertEqual(metrics.actionable_setup_count, 1)

    def test_duplicate_setups_are_consolidated_when_review_is_disabled(self) -> None:
        config = make_config()
        first = make_setup("BTC")
        second = make_setup("BTC")
        second["confidence"] = 5
        second["raw_quote"] = "Same BTC trade mentioned again with more detail."

        setups, metrics = parse_llm_response(
            make_response([first, second]),
            "video-123",
            make_source(),
            "demo transcript",
            config,
            make_llm_bundle(),
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        self.assertEqual(metrics.deduplicated_setup_count, 1)
        self.assertIn(
            "duplicate_mentions_collapsed",
            [issue.code for issue in setups[0].quality_issues],
        )
        self.assertTrue(setups[0].quality_gate_passed)

    def test_collapsed_zone_is_normalized_to_point_entry(self) -> None:
        config = make_config()
        raw_setup = make_setup("BTC")
        raw_setup["entry"]["price"] = None
        raw_setup["entry"]["zone_low"] = 100000
        raw_setup["entry"]["zone_high"] = 100000

        setups, metrics = parse_llm_response(
            make_response([raw_setup]),
            "video-123",
            make_source(),
            "demo transcript",
            config,
            make_llm_bundle(),
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        self.assertEqual(setups[0].entry.price, 100000)
        self.assertIsNone(setups[0].entry.zone_low)
        self.assertIsNone(setups[0].entry.zone_high)
        self.assertEqual(metrics.actionable_setup_count, 1)

    def test_k_shorthand_prices_are_normalized_and_entry_zone_sorted(self) -> None:
        """Test that 'k' shorthand prices are normalized and entry zone is sorted."""
        config = make_config()
        raw_setup = make_setup("BTC")
        raw_setup["entry"]["price"] = None
        raw_setup["entry"]["zone_low"] = "66k"
        raw_setup["entry"]["zone_high"] = "64.5k"
        raw_setup["stop_loss"]["price"] = 60000  # Stop loss below entry zone
        raw_setup["raw_quote"] = "Previous Bitcoin long trade zone from 66k to 64.5k."

        setups, metrics = parse_llm_response(
            make_response([raw_setup]),
            "video-123",
            make_source(),
            "Bitcoin support held in the 66k to 64.5k zone.",
            config,
            make_llm_bundle(),
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        # Zone low/high should be sorted (lower first)
        self.assertEqual(setups[0].entry.zone_low, 64500.0)
        self.assertEqual(setups[0].entry.zone_high, 66000.0)
        self.assertEqual(metrics.actionable_setup_count, 1)

    def test_require_condition_false_is_honored(self) -> None:
        config = make_config()
        config["extraction"]["require_condition"] = False
        raw_setup = make_setup("BTC")
        raw_setup["trigger_conditions"] = []
        raw_setup["invalidation_conditions"] = []

        setups, metrics = parse_llm_response(
            make_response([raw_setup]),
            "video-123",
            make_source(),
            "demo transcript",
            config,
            make_llm_bundle(),
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        self.assertNotEqual(setups[0].status, SetupStatus.SKIPPED)
        self.assertTrue(setups[0].is_actionable(require_condition=False))
        self.assertEqual(metrics.actionable_setup_count, 1)

    def test_conditional_setup_requires_explicit_trigger_conditions(self) -> None:
        config = make_config()
        raw_setup = make_setup("BTC")
        raw_setup["setup_type"] = "conditional"
        raw_setup["entry"]["price"] = None
        raw_setup["entry"]["zone_low"] = 70000
        raw_setup["entry"]["zone_high"] = 71000
        raw_setup["trigger_conditions"] = []
        raw_setup["invalidation_conditions"] = ["Lose the current support zone"]
        raw_setup["stop_loss"]["price"] = 68000
        raw_setup["raw_quote"] = (
            "If support is lost, I would target a deeper support zone."
        )

        setups, metrics = parse_llm_response(
            make_response([raw_setup]),
            "video-123",
            make_source(),
            "Bitcoin support is holding for now, but if support is lost I would target a deeper support zone.",
            config,
            make_llm_bundle(),
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        self.assertEqual(setups[0].status, SetupStatus.SKIPPED)
        self.assertIn(
            "missing_trigger_condition",
            [issue.code for issue in setups[0].quality_issues],
        )
        self.assertEqual(metrics.actionable_setup_count, 0)

    def test_review_skips_btc_setup_without_explicit_asset_context(self) -> None:
        config = make_config()
        config["review"]["enabled"] = True
        raw_setup = make_setup("BTC")
        raw_setup["setup_type"] = "conditional"
        raw_setup["entry"]["price"] = None
        raw_setup["entry"]["zone_low"] = None
        raw_setup["entry"]["zone_high"] = None
        raw_setup["trigger_conditions"] = [
            "Break above the opening range high",
            "Stay above VWAP",
        ]
        raw_setup["invalidation_conditions"] = ["Lose the opening range low"]
        raw_setup["raw_quote"] = "Go long above the opening range high if VWAP aligns."
        raw_setup["analyst_notes"] = "Tutorial example setup."
        llm_bundle = make_llm_bundle(
            judge_responses=[make_judge_response("accept", overall_score=0.95)],
        )

        setups, metrics = parse_llm_response(
            make_response([raw_setup]),
            "video-123",
            make_source(),
            "In this lesson I will show you how to trade opening-range breakouts with VWAP alignment.",
            config,
            llm_bundle,
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        self.assertEqual(setups[0].status, SetupStatus.SKIPPED)
        self.assertIn(
            "missing_asset_context", [issue.code for issue in setups[0].quality_issues]
        )
        self.assertEqual(metrics.judge_called_count, 0)
        self.assertEqual(metrics.actionable_setup_count, 0)

    def test_options_short_setup_can_survive_underlying_stop_order_check(self) -> None:
        config = make_config()
        raw_setup = make_setup("BTC")
        raw_setup["direction"] = "short"
        raw_setup["setup_type"] = "conditional"
        raw_setup["entry"]["price"] = 75000
        raw_setup["targets"] = [{"price": 68000, "label": "TP1"}]
        raw_setup["stop_loss"]["price"] = 73400
        raw_setup["trigger_conditions"] = ["Added another 75,000 call strike short"]
        raw_setup["invalidation_conditions"] = ["Cover above 75,000"]
        raw_setup["raw_quote"] = (
            "I added another short at the 75,000 call strike, and if Bitcoin pops above 75,000 "
            "I will cover with stock or coins."
        )
        raw_setup["analyst_notes"] = (
            "Options position management around the call strike."
        )

        setups, metrics = parse_llm_response(
            make_response([raw_setup]),
            "video-123",
            make_source(),
            raw_setup["raw_quote"],
            config,
            make_llm_bundle(),
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        self.assertNotEqual(setups[0].status, SetupStatus.SKIPPED)
        self.assertNotIn(
            "stop_loss_not_above_entry",
            [issue.code for issue in setups[0].quality_issues],
        )
        self.assertEqual(metrics.actionable_setup_count, 1)

    def test_review_accept_marks_quality_gate_passed(self) -> None:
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
        self.assertTrue(setups[0].quality_gate_passed)
        self.assertEqual(setups[0].judge_verdict, ReviewVerdict.ACCEPT)
        self.assertTrue(setups[0].is_actionable())
        self.assertEqual(metrics.judge_called_count, 1)

    def test_review_revise_then_accept(self) -> None:
        config = make_config()
        config["review"]["enabled"] = True
        raw_setup = make_setup("BTC")
        revised_setup = make_setup("BTC")
        revised_setup["targets"] = [{"price": 108000, "label": "TP1"}]
        llm_bundle = make_llm_bundle(
            judge_responses=[
                make_judge_response(
                    "revise", overall_score=0.8, issue_codes=["needs_trim"]
                )
            ],
            refiner_responses=[
                make_refiner_response(
                    revised_setup, summary="Trimmed unsupported target."
                )
            ],
            arbiter_responses=[make_arbiter_response("accept", overall_score=0.91)],
        )

        setups, metrics = parse_llm_response(
            make_response([raw_setup]),
            "video-123",
            make_source(),
            "I want to long BTC above 100k.",
            config,
            llm_bundle,
            extraction_path="single_call",
        )

        self.assertEqual(len(setups), 1)
        self.assertTrue(setups[0].quality_gate_passed)
        self.assertEqual(setups[0].judge_verdict, ReviewVerdict.ACCEPT)
        self.assertGreaterEqual(metrics.refine_called_count, 1)
        self.assertEqual(metrics.arbiter_called_count, 1)
        self.assertIn("arbiter", [entry.stage for entry in setups[0].review_trace])

    def test_review_failure_marks_setup_unavailable_and_non_actionable(self) -> None:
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
        self.assertEqual(setups[0].judge_verdict, ReviewVerdict.UNAVAILABLE)
        self.assertFalse(setups[0].quality_gate_passed)
        self.assertFalse(setups[0].is_actionable())
        self.assertEqual(metrics.review_failure_count, 1)

    def test_video_reconciler_can_drop_duplicate_survivor(self) -> None:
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
                        "duplicate_group": "dup-1",
                    },
                    {
                        "setup_id": second_setup_id,
                        "action": "drop",
                        "reason": "Duplicate mention",
                        "duplicate_group": "dup-1",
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

        kept = [setup for setup in setups if setup.quality_gate_passed]
        dropped = [setup for setup in setups if setup.status == SetupStatus.SKIPPED]
        self.assertEqual(len(kept), 1)
        self.assertGreaterEqual(len(dropped), 1)
        self.assertGreaterEqual(metrics.video_reconciler_drop_count, 1)


if __name__ == "__main__":
    unittest.main()
