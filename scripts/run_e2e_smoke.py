#!/usr/bin/env python3
"""
E2E smoke test runner for the trade extraction pipeline.

Runs the pipeline against a scratch MongoDB collection so it never touches
the main collection. Automatically probes for transcripts before picking
videos to avoid false failures from stale uploads.

Usage:
    # Default: 1 video per channel
    uv run python scripts/run_e2e_smoke.py

    # Single channel, 2 videos
    uv run python scripts/run_e2e_smoke.py --channel ChartChampions --videos-per-channel 2

    # With min-actionable-rate threshold (informational by default)
    uv run python scripts/run_e2e_smoke.py --min-actionable-rate 0.1 --min-reviewed-count 3

    # Strict mode: exit non-zero if thresholds not met
    uv run python scripts/run_e2e_smoke.py --strict --min-actionable-rate 0.3
"""

import argparse
import datetime
import json
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SCRATCH_PREFIX = "tradeextract_smoke_"


def _timestamp() -> str:
    return datetime.datetime.utcnow().strftime("%Y%m%d_%H%M%S")


def _build_scratch_config(base_config_path: str, collection_suffix: str) -> Path:
    base_config_path = Path(base_config_path)
    import yaml

    with base_config_path.open() as f:
        config = yaml.safe_load(f)

    ts_suffix = f"{collection_suffix}_{_timestamp()}"
    scratch_collection = f"{SCRATCH_PREFIX}{ts_suffix}"
    config["storage"]["collection"] = scratch_collection

    scratch_config_path = ROOT_DIR / f"pipeline.e2e_smoke_{ts_suffix}.yaml"
    with scratch_config_path.open("w") as f:
        yaml.dump(config, f)
    return scratch_config_path


def _probe_channel(
    channel_id: str, api_base_url: str, api_key: str | None, limit: int = 5
) -> list[dict]:
    from fetch_videos import YouTubeAPIClient, extract_transcript_text

    client = YouTubeAPIClient(api_base_url, api_key=api_key)
    videos = client.get_channel_videos(channel_id, limit=limit * 2)
    available = []
    for video in videos:
        video_id = video.get("video_id", "")
        transcript_data = client.get_transcript(video_id)
        if transcript_data is not None:
            text = extract_transcript_text(transcript_data)
            if len(text.strip()) >= 100:
                available.append(video)
        if len(available) >= limit:
            break
    return available


def run_smoke(args):
    from config import load_config

    base_config_path = args.config or str(ROOT_DIR / "pipeline.yaml")

    try:
        config = load_config(base_config_path)
    except Exception as exc:
        print(f"ERROR: Could not load config: {exc}", file=sys.stderr)
        return 1

    if args.channel:
        channels = [
            c
            for c in config.get("channels", [])
            if c.get("handle", "").lower() == args.channel.lower()
            or c.get("title", "").lower() == args.channel.lower()
        ]
        if not channels:
            print(
                f"ERROR: Channel '{args.channel}' not found in config.", file=sys.stderr
            )
            return 1
        channel = channels[0]
    else:
        channel = config.get("channels", [{}])[0] if config.get("channels") else {}
        if not channel:
            print("ERROR: No channels configured.", file=sys.stderr)
            return 1

    print(
        f"Probing {channel.get('title', channel.get('handle', 'unknown'))} for available transcripts..."
    )
    api_url = config["api"]["youtube_base_url"]
    api_key = config["api"].get("api_key")
    candidates = _probe_channel(
        channel["channel_id"],
        api_url,
        api_key,
        limit=args.videos_per_channel,
    )
    if not candidates:
        print(
            f"WARNING: No transcript-backed videos found for {channel.get('title')}. Exiting."
        )
        return 0

    videos_to_process = candidates[: args.videos_per_channel]
    print(f"  → {len(videos_to_process)} videos with transcripts available")

    collection_suffix = (
        f"{channel.get('handle', channel.get('channel_id', 'unknown'))}_{_timestamp()}"
    )
    scratch_config_path = _build_scratch_config(base_config_path, collection_suffix)
    scratch_collection = (
        config["storage"]["collection"]
        if "storage" in config
        else f"{SCRATCH_PREFIX}{collection_suffix}"
    )

    export_path = ROOT_DIR / f"output/smoke_{collection_suffix}.json"

    cmd = [
        sys.executable,
        str(ROOT_DIR / "run.py"),
        "--config",
        str(scratch_config_path),
        "--channel",
        channel.get("handle", channel.get("title", "")),
        "--export",
    ]
    print(f"\nRunning pipeline against scratch collection: {scratch_collection}")
    print(f"Command: {' '.join(cmd)}")

    result = subprocess.run(cmd, capture_output=False)
    print(f"\nPipeline exit code: {result.returncode}")

    print(f"\nScratch collection: {scratch_collection}")
    print(f"Export path: {export_path}")

    if export_path.exists():
        try:
            with export_path.open() as f:
                payload = json.load(f)
            setups = payload.get("setups", []) if isinstance(payload, dict) else payload
            actionable = [
                s
                for s in setups
                if s.get("quality_gate_passed") and s.get("status") == "pending"
            ]
            print(f"Total setups: {len(setups)}, Actionable: {len(actionable)}")

            if (
                args.min_actionable_rate is not None
                or args.min_reviewed_count is not None
            ):
                _check_thresholds(
                    actionable,
                    setups,
                    args.min_actionable_rate,
                    args.min_reviewed_count,
                    args.strict,
                )
        except Exception as exc:
            print(f"WARNING: Could not read export file: {exc}")
    else:
        print("WARNING: Export file not found (pipeline may have failed)")

    print(f"\nScratch config: {scratch_config_path}")
    print("NOTE: Manually drop the scratch collection when done:")
    print(f"  mongosh --eval 'db[\"{scratch_collection}\"].drop()'")

    return 0


def _check_thresholds(actionable, all_setups, min_rate, min_reviewed, strict):
    reviewed = [
        s
        for s in all_setups
        if s.get("judge_verdict") in ("accept", "reject", "conditional_accept")
    ]
    total = len(all_setups)
    rate = len(actionable) / total if total > 0 else 0.0

    print("\n  Threshold check:")
    print(f"    actionable rate: {rate:.1%} ({len(actionable)}/{total})")
    print(f"    reviewed count: {len(reviewed)}")

    failed = False
    if min_rate is not None and rate < min_rate:
        print(f"    FAIL: rate {rate:.1%} < min_rate {min_rate:.1%}")
        failed = True
    if min_reviewed is not None and len(reviewed) < min_reviewed:
        print(f"    FAIL: reviewed {len(reviewed)} < min_reviewed {min_reviewed}")
        failed = True

    if failed:
        if strict:
            print("  EXITY NON-ZERO due to strict threshold failure")
            sys.exit(1)
        else:
            print("  Thresholds not met (informational only — not strict)")


def main():
    parser = argparse.ArgumentParser(
        description="E2E smoke test for trade extraction pipeline"
    )
    parser.add_argument(
        "--config", default=None, help="Path to pipeline.yaml (default: pipeline.yaml)"
    )
    parser.add_argument(
        "--channel",
        default=None,
        help="Channel to test (handle or title, default: first channel)",
    )
    parser.add_argument(
        "--videos-per-channel",
        type=int,
        default=1,
        help="Number of videos per channel to process",
    )
    parser.add_argument(
        "--min-actionable-rate",
        type=float,
        default=None,
        help="Minimum actionable rate (0.0-1.0). Default: informational only.",
    )
    parser.add_argument(
        "--min-reviewed-count",
        type=int,
        default=None,
        help="Minimum number of judge-reviewed setups. Default: informational only.",
    )
    parser.add_argument(
        "--strict", action="store_true", help="Exit non-zero if thresholds are not met"
    )
    args = parser.parse_args()

    return run_smoke(args)


if __name__ == "__main__":
    raise SystemExit(main())
