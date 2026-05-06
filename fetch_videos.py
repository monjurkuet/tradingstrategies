"""
Phase 1 — Fetch the latest N videos per channel and retrieve their transcripts.
Handles missing transcripts by triggering transcription jobs and polling.

Tracks per-run fetch outcomes:
  - transcript_ready: video already had a transcript
  - transcribed: on-demand transcription was triggered and succeeded
  - transcription_failed: transcription was triggered but failed
  - no_transcript: no transcript available and transcription not attempted
"""

import logging
import time
from typing import Optional

import httpx

from config import load_config, normalize_youtube_base_url
from storage import (
    ensure_video_ledger_indexes,
    get_video_ledger_collection,
    mark_extraction_in_progress,
    mark_extraction_failed,
    mark_transcript_failed,
    mark_transcript_ready,
    mark_transcript_requested,
    select_videos_for_sync,
    upsert_discovered_video,
)

logger = logging.getLogger(__name__)

_FETCH_OUTCOMES: dict[str, int] = {
    "transcript_ready": 0,
    "transcribed": 0,
    "transcription_failed": 0,
    "no_transcript": 0,
}

_SYNC_OUTCOMES: dict[str, int] = {
    "channels_sync_ok": 0,
    "channels_sync_failed": 0,
    "videos_discovered": 0,
    "videos_known": 0,
    "videos_selected": 0,
    "videos_selected_new": 0,
    "videos_retry_selected": 0,
    "videos_transcript_ready_for_analysis": 0,
    "videos_blocked_on_transcript": 0,
    "videos_marked_in_progress": 0,
}


def get_fetch_outcomes() -> dict[str, int]:
    """Return a copy of the current fetch outcome counters."""
    return dict(_FETCH_OUTCOMES)


def reset_fetch_outcomes() -> None:
    """Reset the global fetch outcome counters. Call at start of a run."""
    _FETCH_OUTCOMES.clear()
    _FETCH_OUTCOMES.update(
        {
            "transcript_ready": 0,
            "transcribed": 0,
            "transcription_failed": 0,
            "no_transcript": 0,
        }
    )


def get_sync_outcomes() -> dict[str, int]:
    """Return a copy of the current sync counters."""
    return dict(_SYNC_OUTCOMES)


def reset_sync_outcomes() -> None:
    """Reset the global sync counters. Call at start of a run."""
    _SYNC_OUTCOMES.clear()
    _SYNC_OUTCOMES.update(
        {
            "channels_sync_ok": 0,
            "channels_sync_failed": 0,
            "videos_discovered": 0,
            "videos_known": 0,
            "videos_selected": 0,
            "videos_selected_new": 0,
            "videos_retry_selected": 0,
            "videos_transcript_ready_for_analysis": 0,
            "videos_blocked_on_transcript": 0,
            "videos_marked_in_progress": 0,
        }
    )


def _record_outcome(outcome: str) -> None:
    _FETCH_OUTCOMES[outcome] = _FETCH_OUTCOMES.get(outcome, 0) + 1


def _record_sync_outcome(outcome: str, amount: int = 1) -> None:
    _SYNC_OUTCOMES[outcome] = _SYNC_OUTCOMES.get(outcome, 0) + amount


class YouTubeAPIClient:
    def __init__(self, base_url: str, api_key: str | None = None, timeout: int = 30):
        self.base_url = normalize_youtube_base_url(base_url)
        self.api_key = api_key
        self.timeout = timeout
        self._client: httpx.Client | None = None

    def _get_client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=self.timeout)
        return self._client

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        return headers

    def get_channel_videos(self, channel_id: str, limit: int = 10) -> list[dict]:
        """
        Fetch the latest N videos for a channel.
        Returns list of video metadata dicts.
        """
        url = f"{self.base_url}/api/v1/channels/{channel_id}/videos"
        params = {"limit": limit, "sort_by": "published_at", "order": "desc"}

        try:
            client = self._get_client()
            resp = client.get(url, params=params, headers=self._headers())
            resp.raise_for_status()
            data = resp.json()
            videos = data.get("videos", data) if isinstance(data, dict) else data
            logger.info(f"Fetched {len(videos)} videos for channel {channel_id}")
            return videos
        except httpx.HTTPStatusError as e:
            logger.error(
                f"HTTP error fetching videos for {channel_id}: {e.response.status_code} {e.response.text}"
            )
            return []
        except Exception as e:
            logger.error(f"Error fetching videos for {channel_id}: {e}")
            return []

    def sync_channel(
        self, channel_id: str, mode: str = "recent", max_videos: int | None = None
    ) -> dict:
        """Trigger upstream tracked-channel sync before listing videos."""
        url = f"{self.base_url}/api/v1/channels/{channel_id}/sync"
        params: dict[str, object] = {"mode": mode}
        if max_videos is not None:
            params["max_videos"] = int(max_videos)
        client = self._get_client()
        resp = client.post(url, params=params, headers=self._headers())
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {"raw": data}

    def get_transcript(self, video_id: str) -> Optional[dict]:
        """
        Retrieve transcript for a video.
        Returns transcript dict or None if not available.
        """
        url = f"{self.base_url}/api/v1/transcripts/{video_id}"
        try:
            client = self._get_client()
            resp = client.get(url, headers=self._headers())
            if resp.status_code == 404:
                logger.debug(f"No transcript yet for {video_id}")
                return None
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            logger.error(f"HTTP error fetching transcript {video_id}: {e}")
            return None
        except Exception as e:
            logger.error(f"Error fetching transcript {video_id}: {e}")
            return None

    def trigger_transcription(self, video_url: str) -> Optional[str]:
        """
        Submit a video for transcription. Returns job_id.
        """
        url = f"{self.base_url}/api/v1/videos/transcribe"
        try:
            client = self._get_client()
            resp = client.post(url, json={"source": video_url}, headers=self._headers())
            resp.raise_for_status()
            data = resp.json()
            job_id = data.get("job_id") or data.get("id")
            logger.info(f"Triggered transcription for {video_url}, job_id={job_id}")
            return job_id
        except Exception as e:
            logger.error(f"Error triggering transcription for {video_url}: {e}")
            return None

    def poll_job_until_done(self, job_id: str, max_wait_seconds: int = 300) -> bool:
        """
        Poll job status until complete or timeout.
        Returns True if completed successfully.
        """
        url = f"{self.base_url}/api/v1/videos/jobs/{job_id}"
        deadline = time.time() + max_wait_seconds
        interval = 5

        while time.time() < deadline:
            try:
                client = self._get_client()
                resp = client.get(url, headers=self._headers())
                resp.raise_for_status()
                data = resp.json()
                status = data.get("status", "")

                if status == "completed":
                    logger.info(f"Job {job_id} completed")
                    return True
                elif status == "failed":
                    logger.warning(f"Job {job_id} failed: {data.get('error')}")
                    return False
                else:
                    logger.debug(f"Job {job_id} status: {status}, waiting...")
                    time.sleep(interval)
            except Exception as e:
                logger.error(f"Error polling job {job_id}: {e}")
                time.sleep(interval)

        logger.warning(f"Job {job_id} timed out after {max_wait_seconds}s")
        return False


def extract_transcript_text(transcript_data: dict) -> str:
    """
    Extract plain text from a transcript document.
    Handles both segmented and plain text formats.
    """
    if not transcript_data:
        return ""

    # Format 1: {"transcript": "full text..."}
    if "transcript" in transcript_data:
        t = transcript_data["transcript"]
        if isinstance(t, str):
            return t
        # Might be a list of segment dicts
        if isinstance(t, list):
            return " ".join(seg.get("text", "") for seg in t if isinstance(seg, dict))

    # Format 2: {"segments": [{"text": "...", "start": 0, "end": 5}, ...]}
    if "segments" in transcript_data:
        return " ".join(seg.get("text", "") for seg in transcript_data["segments"])

    # Format 3: {"content": "..."}
    if "content" in transcript_data:
        return str(transcript_data["content"])

    # Last resort: stringify everything
    return str(transcript_data)


class VideoWithTranscript:
    """Container for a video and its transcript text."""

    def __init__(self, video_meta: dict, transcript_text: str):
        self.video_id = video_meta.get("video_id", "")
        self.title = video_meta.get("title", "Untitled")
        self.channel_id = video_meta.get("channel_id", "")
        self.channel_title = video_meta.get("channel_title", "")
        self.published_at = video_meta.get("published_at")
        self.video_url = (
            video_meta.get("url")
            or video_meta.get("video_url")
            or f"https://youtube.com/watch?v={self.video_id}"
        )
        self.transcript_text = transcript_text
        self.transcript_length = len(transcript_text)


def fetch_videos_with_transcripts(
    channel_id: str,
    channel_title: str,
    limit: int = 10,
    api_base_url: str = "http://localhost:18080",
    api_key: str | None = None,
    timeout: int = 30,
    trigger_if_missing: bool = True,
    max_transcription_wait: int = 300,
) -> list[VideoWithTranscript]:
    """
    Main fetch function for one channel.
    Returns list of VideoWithTranscript objects (only those with transcripts).
    """
    client = YouTubeAPIClient(api_base_url, api_key=api_key, timeout=timeout)
    results = []
    candidate_limit = max(limit * 2, limit + 2)

    logger.info(
        f"Fetching up to {limit} transcript-backed videos from {candidate_limit} candidates "
        f"for channel: {channel_title} ({channel_id})"
    )
    videos = client.get_channel_videos(channel_id, limit=candidate_limit)

    if not videos:
        logger.warning(f"No videos returned for channel {channel_id}")
        return []

    for video in videos:
        video_id = video.get("video_id", "")
        title = video.get("title", "Untitled")

        if not video_id:
            logger.warning(f"Skipping video with no video_id: {video}")
            continue

        logger.info(f"  Processing: [{video_id}] {title[:60]}")

        transcript_data = client.get_transcript(video_id)

        if transcript_data is None and trigger_if_missing:
            video_url = (
                video.get("url")
                or video.get("video_url")
                or f"https://youtube.com/watch?v={video_id}"
            )
            logger.info(f"  Triggering transcription for {video_id}")
            job_id = client.trigger_transcription(video_url)

            if job_id:
                success = client.poll_job_until_done(
                    job_id, max_wait_seconds=max_transcription_wait
                )
                if success:
                    transcript_data = client.get_transcript(video_id)
                    _record_outcome("transcribed")
                else:
                    _record_outcome("transcription_failed")

        if transcript_data is None:
            logger.warning(f"  Skipping {video_id} — no transcript available")
            _record_outcome("no_transcript")
            continue

        transcript_text = extract_transcript_text(transcript_data)

        if len(transcript_text.strip()) < 100:
            logger.warning(
                f"  Skipping {video_id} — transcript too short ({len(transcript_text)} chars)"
            )
            _record_outcome("no_transcript")
            continue

        if "channel_title" not in video:
            video["channel_title"] = channel_title

        results.append(VideoWithTranscript(video, transcript_text))
        logger.info(f"  Ready: {len(transcript_text):,} chars")
        _record_outcome("transcript_ready")

        if len(results) >= limit:
            break

    logger.info(
        f"Channel {channel_title}: {len(results)}/{len(videos)} videos with transcripts"
    )
    return results


def fetch_all_channels(config: dict) -> list[VideoWithTranscript]:
    """
    Fetch videos from all configured channels.
    Returns flat list of VideoWithTranscript objects.
    """
    api_url = config["api"]["youtube_base_url"]
    api_key = config["api"].get("api_key")
    limit = config["fetch"]["videos_per_channel"]
    all_results = []

    for channel in config["channels"]:
        channel_results = fetch_videos_with_transcripts(
            channel_id=channel["channel_id"],
            channel_title=channel["title"],
            limit=limit,
            api_base_url=api_url,
            api_key=api_key,
            timeout=config["api"].get("timeout_seconds", 30),
        )
        all_results.extend(channel_results)

    logger.info(f"Total videos with transcripts: {len(all_results)}")
    return all_results


def fetch_sync_videos_for_channel(
    config: dict,
    channel: dict,
    *,
    sync_new_only: bool = False,
    retry_pending_transcripts: bool = True,
    max_new_videos_per_channel: int | None = None,
    include_transcript_retries: bool = False,
    include_failed_analysis_retries: bool = False,
    sync_mode: str = "recent",
    sync_max_videos: int | None = None,
    run_id: str | None = None,
) -> list[VideoWithTranscript]:
    """Discover, persist, and resolve transcript-backed videos for one channel."""
    ledger = get_video_ledger_collection(config)
    ensure_video_ledger_indexes(ledger)

    api_url = config["api"]["youtube_base_url"]
    api_key = config["api"].get("api_key")
    limit = config["fetch"]["videos_per_channel"]
    channel_id = channel["channel_id"]
    channel_title = channel["title"]

    client = YouTubeAPIClient(
        api_url, api_key=api_key, timeout=config["api"].get("timeout_seconds", 30)
    )
    try:
        client.sync_channel(channel_id, mode=sync_mode, max_videos=sync_max_videos)
    except Exception as exc:
        logger.warning(f"Channel sync failed for {channel_id}: {exc}")
        _record_sync_outcome("channels_sync_failed")
        return []

    try:
        videos = client.get_channel_videos(channel_id, limit=max(limit * 2, limit + 2))
    except Exception:
        videos = []

    if not videos:
        logger.warning(f"Channel sync failed or empty for {channel_id}")
        _record_sync_outcome("channels_sync_failed")
        return []
    _record_sync_outcome("channels_sync_ok")

    discovered_video_ids: set[str] = set()

    for video in videos:
        if not video.get("video_id"):
            continue
        if "channel_title" not in video:
            video["channel_title"] = channel_title
        action = upsert_discovered_video(video, ledger, run_id=run_id)
        discovered_video_ids.add(video["video_id"])
        _record_sync_outcome("videos_discovered")
        if action == "updated":
            _record_sync_outcome("videos_known")

    selected = select_videos_for_sync(
        ledger,
        channel_id=channel_id,
        sync_new_only=True
        if not include_transcript_retries and not include_failed_analysis_retries
        else sync_new_only,
        retry_pending_transcripts=include_transcript_retries,
        retry_failed_extractions=include_failed_analysis_retries,
        max_new_videos=max_new_videos_per_channel,
        eligible_video_ids=discovered_video_ids
        if not include_transcript_retries and not include_failed_analysis_retries
        else None,
    )
    _record_sync_outcome("videos_selected", len(selected))
    _record_sync_outcome(
        "videos_selected_new",
        sum(
            1
            for doc in selected
            if doc.get("extraction_status", "not_started") == "not_started"
        ),
    )
    _record_sync_outcome(
        "videos_retry_selected",
        sum(
            1
            for doc in selected
            if doc.get("extraction_status") in {"failed", "in_progress"}
            or doc.get("transcript_status") in {"missing", "requested", "failed"}
        ),
    )

    results: list[VideoWithTranscript] = []
    for video in selected:
        video_id = video.get("video_id", "")
        title = video.get("title", "Untitled")
        if not video_id:
            continue

        mark_extraction_in_progress(ledger, video_id, run_id=run_id)
        _record_sync_outcome("videos_marked_in_progress")

        logger.info(f"  Syncing: [{video_id}] {title[:60]}")
        transcript_data = client.get_transcript(video_id)

        if transcript_data is None:
            video_url = (
                video.get("video_url")
                or video.get("url")
                or f"https://youtube.com/watch?v={video_id}"
            )
            job_id = client.trigger_transcription(video_url)
            if job_id:
                mark_transcript_requested(
                    ledger, video_id, job_id=job_id, run_id=run_id
                )
                success = client.poll_job_until_done(
                    job_id,
                    max_wait_seconds=config.get("sync", {}).get(
                        "max_transcription_wait", 300
                    ),
                )
                if success:
                    transcript_data = client.get_transcript(video_id)
                if transcript_data is None:
                    mark_transcript_failed(
                        ledger,
                        video_id,
                        reason="transcription_job_failed_or_transcript_missing",
                        run_id=run_id,
                    )
                    mark_extraction_failed(
                        ledger, video_id, reason="transcript_unavailable", run_id=run_id
                    )
                    _record_outcome("transcription_failed")
                    _record_sync_outcome("videos_blocked_on_transcript")
                    continue
                mark_transcript_ready(
                    ledger,
                    video_id,
                    transcript_length=len(extract_transcript_text(transcript_data)),
                    run_id=run_id,
                )

        if transcript_data is None:
            logger.warning(f"  Skipping {video_id} — no transcript available")
            _record_outcome("no_transcript")
            mark_extraction_failed(
                ledger, video_id, reason="transcript_missing", run_id=run_id
            )
            _record_sync_outcome("videos_blocked_on_transcript")
            continue

        transcript_text = extract_transcript_text(transcript_data)
        if len(transcript_text.strip()) < 100:
            logger.warning(
                f"  Skipping {video_id} — transcript too short ({len(transcript_text)} chars)"
            )
            _record_outcome("no_transcript")
            mark_extraction_failed(
                ledger, video_id, reason="transcript_too_short", run_id=run_id
            )
            _record_sync_outcome("videos_blocked_on_transcript")
            continue

        results.append(VideoWithTranscript(video, transcript_text))
        _record_outcome("transcript_ready")
        mark_transcript_ready(
            ledger, video_id, transcript_length=len(transcript_text), run_id=run_id
        )
        _record_sync_outcome("videos_transcript_ready_for_analysis")

    logger.info(
        f"Channel {channel_title}: {len(results)}/{len(selected)} selected videos with transcripts"
    )
    return results


def fetch_sync_videos(
    config: dict,
    *,
    sync_new_only: bool = True,
    include_transcript_retries: bool = False,
    include_failed_analysis_retries: bool = False,
    max_new_videos_per_channel: int | None = None,
    run_id: str | None = None,
) -> list[VideoWithTranscript]:
    """Fetch and resolve a sync-oriented worklist from all configured channels."""
    all_results: list[VideoWithTranscript] = []
    for channel in config["channels"]:
        all_results.extend(
            fetch_sync_videos_for_channel(
                config,
                channel,
                sync_new_only=sync_new_only,
                retry_pending_transcripts=include_transcript_retries,
                max_new_videos_per_channel=max_new_videos_per_channel,
                include_transcript_retries=include_transcript_retries,
                include_failed_analysis_retries=include_failed_analysis_retries,
                sync_mode=config.get("sync", {}).get("mode", "recent"),
                sync_max_videos=config.get("sync", {}).get("max_videos_per_channel"),
                run_id=run_id,
            )
        )
    return all_results


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = load_config()
    videos = fetch_all_channels(cfg)
    for v in videos:
        print(
            f"[{v.channel_title}] {v.video_id}: {v.title[:50]} ({v.transcript_length:,} chars)"
        )
