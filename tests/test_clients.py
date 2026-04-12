from __future__ import annotations

import unittest
import httpx
from unittest.mock import Mock, patch

from analyze_transcript import LLMClient
from fetch_videos import YouTubeAPIClient


class ClientTests(unittest.TestCase):
    @patch("fetch_videos.httpx.Client")
    def test_youtube_client_sends_api_key_header(self, client_cls: Mock) -> None:
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"videos": []}
        client = client_cls.return_value.__enter__.return_value
        client.get.return_value = response

        api = YouTubeAPIClient("https://youtube.example/api/v1", api_key="yt-secret")
        api.get_channel_videos("channel-123", limit=5)

        self.assertEqual(api.base_url, "https://youtube.example")
        _, kwargs = client.get.call_args
        self.assertEqual(kwargs["headers"]["X-API-Key"], "yt-secret")
        self.assertEqual(kwargs["params"]["limit"], 5)

    @patch("fetch_videos.httpx.Client")
    def test_trigger_transcription_uses_source_field(self, client_cls: Mock) -> None:
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"job_id": "job-123"}
        client = client_cls.return_value.__enter__.return_value
        client.post.return_value = response

        api = YouTubeAPIClient("https://youtube.example/api/v1", api_key="yt-secret")
        api.trigger_transcription("https://youtube.com/watch?v=abc123")

        _, kwargs = client.post.call_args
        self.assertEqual(kwargs["headers"]["X-API-Key"], "yt-secret")
        self.assertEqual(kwargs["json"], {"source": "https://youtube.com/watch?v=abc123"})

    @patch("analyze_transcript.httpx.Client")
    def test_llm_client_sends_optional_bearer_auth(self, client_cls: Mock) -> None:
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"choices": [{"message": {"content": "{\"setups\": []}"}}]}
        client = client_cls.return_value.__enter__.return_value
        client.post.return_value = response

        llm = LLMClient("https://api.openai.com/v1", "gpt-test", api_key="llm-secret")
        llm.chat([{"role": "user", "content": "hello"}])

        self.assertEqual(llm.base_url, "https://api.openai.com")
        _, kwargs = client.post.call_args
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer llm-secret")

    @patch("analyze_transcript.httpx.Client")
    def test_llm_client_omits_auth_when_no_key(self, client_cls: Mock) -> None:
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"choices": [{"message": {"content": "{\"setups\": []}"}}]}
        client = client_cls.return_value.__enter__.return_value
        client.post.return_value = response

        llm = LLMClient("https://llm.example/v1", "gpt-test")
        llm.chat([{"role": "user", "content": "hello"}])

        _, kwargs = client.post.call_args
        self.assertNotIn("Authorization", kwargs["headers"])

    @patch("analyze_transcript.time.sleep", return_value=None)
    @patch("analyze_transcript.httpx.Client")
    def test_llm_client_retries_timeout(self, client_cls: Mock, _sleep: Mock) -> None:
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"choices": [{"message": {"content": "{\"setups\": []}"}}]}
        client = client_cls.return_value.__enter__.return_value
        client.post.side_effect = [httpx.ReadTimeout("timed out"), response]

        llm = LLMClient("https://llm.example/v1", "gpt-test", max_retries=1, retry_backoff_seconds=0)
        result = llm.chat([{"role": "user", "content": "hello"}])

        self.assertEqual(result, "{\"setups\": []}")
        self.assertEqual(client.post.call_count, 2)


if __name__ == "__main__":
    unittest.main()
