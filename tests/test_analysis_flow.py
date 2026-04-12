from __future__ import annotations

import copy
import json
import unittest

from analyze_transcript import analyze_transcript
from fetch_videos import VideoWithTranscript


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


class FakeLLMClient:
    def __init__(self, responses: list[str | None]):
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.model = "fake-gemini"

    def chat(self, messages: list[dict], max_tokens: int = 4096) -> str | None:
        self.calls.append({"messages": messages, "max_tokens": max_tokens})
        if not self.responses:
            raise AssertionError("Unexpected LLM call")
        return self.responses.pop(0)


class AnalysisFlowTests(unittest.TestCase):
    def test_single_call_first_uses_one_request_below_threshold(self) -> None:
        config = make_config()
        transcript = "x" * 20000
        llm_client = FakeLLMClient([make_response([make_setup()], "single call worked")])

        with self.assertLogs("analyze_transcript", level="INFO") as logs:
            result = analyze_transcript(make_video(transcript), llm_client, config)

        self.assertEqual(len(llm_client.calls), 1)
        self.assertEqual(result.chunks_processed, 1)
        self.assertEqual(len(result.setups), 1)
        self.assertNotIn("[Note: This is chunk", llm_client.calls[0]["messages"][1]["content"])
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
            ]
        )

        with self.assertLogs("analyze_transcript", level="INFO") as logs:
            result = analyze_transcript(make_video(transcript), llm_client, config)

        self.assertEqual(len(llm_client.calls), 4)
        self.assertEqual(result.chunks_processed, 3)
        self.assertIn("[Note: This is chunk 1 of 3", llm_client.calls[0]["messages"][1]["content"])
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
            ]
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
            ]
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
            ]
        )

        result = analyze_transcript(make_video(transcript), llm_client, config)

        self.assertEqual(len(llm_client.calls), 4)
        self.assertEqual(len(result.setups), 1)


if __name__ == "__main__":
    unittest.main()
