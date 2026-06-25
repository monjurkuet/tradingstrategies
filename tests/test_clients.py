from __future__ import annotations

import unittest
from unittest.mock import MagicMock, Mock, patch

import httpx

from fetch_videos import YouTubeAPIClient
from llm_utils import LLMClient


class ClientTests(unittest.TestCase):
    def test_youtube_client_sends_api_key_header(self) -> None:
        with patch.object(YouTubeAPIClient, "_get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_response = Mock()
            mock_response.raise_for_status.return_value = None
            mock_response.json.return_value = {"videos": []}
            mock_client.get.return_value = mock_response
            mock_get_client.return_value = mock_client

            api = YouTubeAPIClient(
                "https://youtube.example/api/v1", api_key="yt-secret"
            )
            api.get_channel_videos("channel-123", limit=5)

            self.assertEqual(api.base_url, "https://youtube.example")
            _, kwargs = mock_client.get.call_args
            self.assertEqual(kwargs["headers"]["X-API-Key"], "yt-secret")
            self.assertEqual(kwargs["params"]["limit"], 5)

    def test_trigger_transcription_uses_source_field(self) -> None:
        with patch.object(YouTubeAPIClient, "_get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_response = Mock()
            mock_response.raise_for_status.return_value = None
            mock_response.json.return_value = {"job_id": "job-123"}
            mock_client.post.return_value = mock_response
            mock_get_client.return_value = mock_client

            api = YouTubeAPIClient(
                "https://youtube.example/api/v1", api_key="yt-secret"
            )
            api.trigger_transcription("https://youtube.com/watch?v=abc123")

            _, kwargs = mock_client.post.call_args
            self.assertEqual(kwargs["headers"]["X-API-Key"], "yt-secret")
            self.assertEqual(
                kwargs["json"], {"source": "https://youtube.com/watch?v=abc123"}
            )

    def test_sync_channel_uses_recent_mode_and_api_key(self) -> None:
        with patch.object(YouTubeAPIClient, "_get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_response = Mock()
            mock_response.raise_for_status.return_value = None
            mock_response.json.return_value = {"ok": True}
            mock_client.post.return_value = mock_response
            mock_get_client.return_value = mock_client

            api = YouTubeAPIClient(
                "https://youtube.example/api/v1", api_key="yt-secret"
            )
            api.sync_channel("channel-123", mode="recent")

            args, kwargs = mock_client.post.call_args
            self.assertIn("/api/v1/channels/channel-123/sync", args[0])
            self.assertEqual(kwargs["params"]["mode"], "recent")
            self.assertEqual(kwargs["headers"]["X-API-Key"], "yt-secret")

    @patch("fetch_videos.YouTubeAPIClient.poll_job_until_done", return_value=False)
    @patch("fetch_videos.YouTubeAPIClient.trigger_transcription", return_value="job-1")
    @patch("fetch_videos.YouTubeAPIClient.get_transcript")
    @patch("fetch_videos.YouTubeAPIClient.get_channel_videos")
    def test_fetch_videos_with_transcripts_keeps_scanning_after_latest_failure(
        self,
        get_channel_videos: Mock,
        get_transcript: Mock,
        trigger_transcription: Mock,
        poll_job_until_done: Mock,
    ) -> None:
        get_channel_videos.return_value = [
            {
                "video_id": "latest",
                "title": "Latest",
                "video_url": "https://youtube.com/watch?v=latest",
            },
            {
                "video_id": "older",
                "title": "Older",
                "video_url": "https://youtube.com/watch?v=older",
            },
        ]
        get_transcript.side_effect = [None, {"transcript": "x" * 120}]

        from fetch_videos import fetch_videos_with_transcripts

        results = fetch_videos_with_transcripts(
            channel_id="channel-1",
            channel_title="Demo Channel",
            limit=1,
            api_base_url="https://youtube.example/api/v1",
            api_key="yt-secret",
            trigger_if_missing=True,
            max_transcription_wait=1,
        )

        self.assertEqual([video.video_id for video in results], ["older"])
        get_channel_videos.assert_called_once_with("channel-1", limit=3)
        self.assertEqual(get_transcript.call_count, 2)
        trigger_transcription.assert_called_once()
        poll_job_until_done.assert_called_once_with("job-1", max_wait_seconds=1)

    def test_llm_client_sends_optional_bearer_auth(self) -> None:
        with patch.object(LLMClient, "_get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_response = Mock()
            mock_response.raise_for_status.return_value = None
            mock_response.json.return_value = {
                "choices": [{"message": {"content": '{"setups": []}'}}]
            }
            mock_client.post.return_value = mock_response
            mock_get_client.return_value = mock_client

            llm = LLMClient(
                "https://api.openai.com/v1", "gpt-test", api_key="llm-secret"
            )
            llm.chat([{"role": "user", "content": "hello"}])

            self.assertEqual(llm.base_url, "https://api.openai.com")
            _, kwargs = mock_client.post.call_args
            self.assertEqual(kwargs["headers"]["Authorization"], "Bearer llm-secret")

    def test_llm_client_omits_auth_when_no_key(self) -> None:
        with patch.object(LLMClient, "_get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_response = Mock()
            mock_response.raise_for_status.return_value = None
            mock_response.json.return_value = {
                "choices": [{"message": {"content": '{"setups": []}'}}]
            }
            mock_client.post.return_value = mock_response
            mock_get_client.return_value = mock_client

            llm = LLMClient("https://llm.example/v1", "gpt-test")
            llm.chat([{"role": "user", "content": "hello"}])

            _, kwargs = mock_client.post.call_args
            self.assertNotIn("Authorization", kwargs["headers"])

    @patch("llm_utils.time.sleep", return_value=None)
    def test_llm_client_retries_timeout(self, _sleep: Mock) -> None:
        with patch.object(LLMClient, "_get_client") as mock_get_client:
            mock_client = MagicMock()
            mock_response = Mock()
            mock_response.raise_for_status.return_value = None
            mock_response.json.return_value = {
                "choices": [{"message": {"content": '{"setups": []}'}}]
            }
            mock_client.post.side_effect = [
                httpx.ReadTimeout("timed out"),
                mock_response,
            ]
            mock_get_client.return_value = mock_client

            llm = LLMClient(
                "https://llm.example/v1",
                "gpt-test",
                max_retries=1,
                retry_backoff_seconds=0,
            )
            result = llm.chat([{"role": "user", "content": "hello"}])

            self.assertEqual(result, '{"setups": []}')
            self.assertEqual(mock_client.post.call_count, 2)


if __name__ == "__main__":
    unittest.main()
