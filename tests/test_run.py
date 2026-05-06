from __future__ import annotations

import argparse
import io
import sys
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import run
from schema import (
    AssetInfo,
    Direction,
    PriceEntry,
    SetupStatus,
    SourceInfo,
    StopLoss,
    TakeProfit,
    Timeframe,
    TradeSetup,
)


class RunCliTests(unittest.TestCase):
    def make_args(
        self,
        *,
        channel: str | None = None,
        dry_run: bool = False,
        export: bool = False,
        sync_new_only: bool = True,
        max_new_videos_per_channel: int | None = None,
        include_transcript_retries: bool = False,
        include_failed_analysis_retries: bool = False,
    ) -> argparse.Namespace:
        return argparse.Namespace(
            channel=channel,
            dry_run=dry_run,
            export=export,
            sync_new_only=sync_new_only,
            max_new_videos_per_channel=max_new_videos_per_channel,
            include_transcript_retries=include_transcript_retries,
            include_failed_analysis_retries=include_failed_analysis_retries,
        )

    def make_config(self, *, channels: list[dict] | None = None) -> dict:
        return {
            "api": {
                "youtube_base_url": "https://youtube.example/api/v1",
                "api_key": "top-secret-youtube",
            },
            "llm": {
                "extractor": {
                    "base_url": "https://extractor.example/v1",
                    "model": "extractor-model",
                },
                "judge": {
                    "base_url": "https://judge.example/v1",
                    "model": "judge-model",
                },
            },
            "fetch": {"videos_per_channel": 10},
            "channels": channels
            or [
                {"channel_id": "channel-1", "handle": "Demo", "title": "Demo Channel"},
            ],
            "output": {"export_path": "exports/trade-setups.json"},
            "extraction": {
                "min_confidence": 2,
                "require_entry": True,
                "require_condition": True,
            },
            "review": {"enabled": True},
            "market_filter": {
                "enabled": True,
                "base_url": "https://blockchain.datasolved.org/api/v1",
                "request_timeout": 5,
                "fail_mode": "warn_and_keep",
                "default_history_timeframe": "1h",
                "max_history_points": 100,
                "stale_entry_distance_pct": 0.02,
            },
            "sync": {"mode": "recent"},
        }

    def make_result(
        self,
        *,
        video_id: str,
        setup_count: int,
        actionable: int,
        video_title: str = "Demo Video",
        channel_title: str = "Demo Channel",
    ) -> SimpleNamespace:
        return SimpleNamespace(
            video_id=video_id,
            video_title=video_title,
            channel_title=channel_title,
            setups=[object() for _ in range(setup_count)],
            metrics=SimpleNamespace(actionable_setup_count=actionable),
        )

    def test_main_check_config_prints_resolved_config_and_returns_zero(self) -> None:
        stdout = io.StringIO()

        with (
            patch.object(sys, "argv", ["run.py", "--check-config"]),
            patch("run.setup_logging"),
            patch("run.load_config", return_value=self.make_config()) as load_config,
            patch("run.format_redacted_config", return_value="redacted-config"),
            patch("run.run_pipeline") as run_pipeline,
            redirect_stdout(stdout),
        ):
            exit_code = run.main()

        self.assertEqual(exit_code, 0)
        load_config.assert_called_once_with(None)
        run_pipeline.assert_not_called()
        self.assertIn("Resolved configuration:", stdout.getvalue())
        self.assertIn("redacted-config", stdout.getvalue())

    def test_main_parses_dry_run_channel_and_export_flags_into_pipeline_args(
        self,
    ) -> None:
        config = self.make_config()

        with (
            patch.object(
                sys,
                "argv",
                [
                    "run.py",
                    "--config",
                    "custom.yaml",
                    "--channel",
                    "ECKrown",
                    "--dry-run",
                    "--export",
                    "--log-level",
                    "DEBUG",
                ],
            ),
            patch("run.setup_logging") as setup_logging,
            patch("run.load_config", return_value=config) as load_config,
            patch("run.run_pipeline") as run_pipeline,
        ):
            exit_code = run.main()

        self.assertEqual(exit_code, 0)
        setup_logging.assert_called_once_with("DEBUG")
        load_config.assert_called_once_with("custom.yaml")
        run_pipeline.assert_called_once()
        args, passed_config = run_pipeline.call_args.args
        self.assertTrue(args.dry_run)
        self.assertTrue(args.export)
        self.assertEqual(args.channel, "ECKrown")
        self.assertEqual(passed_config, config)

    def test_run_pipeline_dry_run_skips_storage_and_can_export(self) -> None:
        args = self.make_args(dry_run=True, export=True)
        config = self.make_config()
        videos = [
            SimpleNamespace(video_id="video-1"),
            SimpleNamespace(video_id="video-2"),
        ]
        results = [
            self.make_result(video_id="video-1", setup_count=2, actionable=1),
            self.make_result(video_id="video-2", setup_count=1, actionable=0),
        ]
        stdout = io.StringIO()

        with (
            patch("run.fetch_sync_videos", return_value=videos) as fetch_sync_videos,
            patch("run.analyze_all_videos", return_value=results) as analyze_all_videos,
            patch("run._print_summary") as print_summary,
            patch("run.export_to_json") as export_to_json,
            patch("run.store_results") as store_results,
            patch(
                "run.skip_out_of_scope_pending_setups"
            ) as skip_out_of_scope_pending_setups,
            patch("run.expire_old_setups") as expire_old_setups,
            patch("run.get_stats") as get_stats,
            redirect_stdout(stdout),
        ):
            run.run_pipeline(args, config)

        fetch_sync_videos.assert_called_once_with(
            config,
            sync_new_only=True,
            include_transcript_retries=False,
            include_failed_analysis_retries=False,
            max_new_videos_per_channel=None,
            run_id=unittest.mock.ANY,
        )
        analyze_all_videos.assert_called_once_with(videos, config)
        print_summary.assert_called_once_with(results, config)
        export_to_json.assert_called_once_with(results, config["output"]["export_path"])
        store_results.assert_not_called()
        skip_out_of_scope_pending_setups.assert_not_called()
        expire_old_setups.assert_not_called()
        get_stats.assert_not_called()
        self.assertIn("[ DRY RUN ] Skipping storage and expiry.", stdout.getvalue())

    def test_run_pipeline_applies_market_filter_before_storage(self) -> None:
        args = self.make_args(export=True)
        config = self.make_config()
        setup = TradeSetup(
            setup_id="setup-1",
            source=SourceInfo(
                video_id="video-1",
                video_title="Demo Video",
                channel_id="channel-1",
                channel_title="Demo Channel",
                published_at="2026-04-10T10:00:00",
                video_url="https://example.com/watch?v=video-1",
            ),
            asset=AssetInfo(ticker="BTC"),
            direction=Direction.LONG,
            timeframe=Timeframe.SWING,
            entry=PriceEntry(price=50000),
            targets=[TakeProfit(price=52000)],
            stop_loss=StopLoss(price=49000),
            confidence=4,
            quality_gate_passed=True,
            status=SetupStatus.PENDING,
        )
        results = [
            SimpleNamespace(
                video_id="video-1",
                video_title="Demo Video",
                channel_title="Demo Channel",
                setups=[setup],
                metrics=SimpleNamespace(actionable_setup_count=1),
            )
        ]
        videos = [SimpleNamespace(video_id="video-1")]

        with (
            patch("run.fetch_sync_videos", return_value=videos),
            patch("run.analyze_all_videos", return_value=results),
            patch(
                "run.apply_market_filter",
                return_value={
                    "market_filtered_total": 1,
                    "market_filtered_hit_tp": 1,
                    "market_filtered_invalidated": 0,
                    "market_filtered_expired": 0,
                    "market_filtered_entry_missed": 0,
                    "market_filter_failures": 0,
                },
            ) as apply_filter,
            patch(
                "run.store_results",
                return_value={"inserted": 1, "updated": 0, "errors": 0},
            ) as store_results,
            patch("run.skip_out_of_scope_pending_setups", return_value=0),
            patch("run.expire_old_setups", return_value=0),
            patch(
                "run.get_stats", return_value={"total": 1, "by_status": {"hit_tp": 1}}
            ),
            patch("run._print_summary"),
            patch("run.export_to_json"),
            redirect_stdout(io.StringIO()),
        ):
            run.run_pipeline(args, config)

        apply_filter.assert_called_once_with(results, config)
        store_results.assert_called_once_with(results, config)
        self.assertEqual(setup.status, SetupStatus.PENDING)

    def test_run_pipeline_fail_soft_when_post_storage_db_calls_fail_and_export_enabled(
        self,
    ) -> None:
        args = self.make_args(export=True)
        config = self.make_config()
        videos = [SimpleNamespace(video_id="video-1")]
        results = [self.make_result(video_id="video-1", setup_count=1, actionable=1)]
        stdout = io.StringIO()

        with (
            patch("run.fetch_sync_videos", return_value=videos) as fetch_sync_videos,
            patch("run.analyze_all_videos", return_value=results) as analyze_all_videos,
            patch(
                "run.store_results",
                return_value={"inserted": 1, "updated": 0, "errors": 0},
            ) as store_results,
            patch(
                "run.skip_out_of_scope_pending_setups",
                side_effect=RuntimeError("scope unavailable"),
            ) as skip_out_of_scope_pending_setups,
            patch(
                "run.expire_old_setups", side_effect=RuntimeError("expiry unavailable")
            ) as expire_old_setups,
            patch(
                "run.get_stats", side_effect=RuntimeError("stats unavailable")
            ) as get_stats,
            patch("run._print_summary") as print_summary,
            patch("run.export_to_json") as export_to_json,
            redirect_stdout(stdout),
        ):
            run.run_pipeline(args, config)

        fetch_sync_videos.assert_called_once_with(
            config,
            sync_new_only=True,
            include_transcript_retries=False,
            include_failed_analysis_retries=False,
            max_new_videos_per_channel=None,
            run_id=unittest.mock.ANY,
        )
        analyze_all_videos.assert_called_once_with(videos, config)
        store_results.assert_called_once_with(results, config)
        skip_out_of_scope_pending_setups.assert_called_once_with(config)
        expire_old_setups.assert_called_once_with(config)
        get_stats.assert_called_once_with(config)
        print_summary.assert_called_once_with(results, config)
        export_to_json.assert_called_once_with(results, config["output"]["export_path"])
        output = stdout.getvalue()
        self.assertIn(
            "WARNING: Phase 3.5 trade scope enforcement failed: scope unavailable",
            output,
        )
        self.assertIn(
            "WARNING: Phase 4 stale-setup expiry failed: expiry unavailable", output
        )
        self.assertIn(
            "WARNING: Database stats retrieval failed: stats unavailable", output
        )

    def test_run_pipeline_channel_filters_to_requested_channel_and_runs_storage(
        self,
    ) -> None:
        args = self.make_args(channel="eckrown", export=True)
        config = self.make_config(
            channels=[
                {
                    "channel_id": "channel-1",
                    "handle": "ECKrown",
                    "title": "Channel One",
                },
                {"channel_id": "channel-2", "handle": "Other", "title": "Channel Two"},
            ]
        )
        videos = [SimpleNamespace(video_id="video-1")]
        results = [self.make_result(video_id="video-1", setup_count=1, actionable=1)]

        with (
            patch(
                "run.fetch_sync_videos_for_channel", return_value=videos
            ) as fetch_sync_videos_for_channel,
            patch("run.fetch_sync_videos") as fetch_sync_videos,
            patch("run.analyze_all_videos", return_value=results) as analyze_all_videos,
            patch(
                "run.store_results",
                return_value={"inserted": 1, "updated": 2, "errors": 0},
            ) as store_results,
            patch(
                "run.skip_out_of_scope_pending_setups", return_value=3
            ) as skip_out_of_scope_pending_setups,
            patch("run.expire_old_setups", return_value=1) as expire_old_setups,
            patch(
                "run.get_stats",
                return_value={"total": 5, "by_status": {"pending": 3, "active": 2}},
            ) as get_stats,
            patch("run._print_summary") as print_summary,
            patch("run.export_to_json") as export_to_json,
            redirect_stdout(io.StringIO()),
        ):
            run.run_pipeline(args, config)

        fetch_sync_videos.assert_not_called()
        fetch_sync_videos_for_channel.assert_called_once_with(
            config,
            {
                "channel_id": "channel-1",
                "handle": "ECKrown",
                "title": "Channel One",
            },
            sync_new_only=True,
            include_transcript_retries=False,
            include_failed_analysis_retries=False,
            sync_mode="recent",
            sync_max_videos=None,
            max_new_videos_per_channel=None,
            run_id=unittest.mock.ANY,
        )
        analyze_all_videos.assert_called_once_with(videos, config)
        store_results.assert_called_once_with(results, config)
        skip_out_of_scope_pending_setups.assert_called_once_with(config)
        expire_old_setups.assert_called_once_with(config)
        get_stats.assert_called_once_with(config)
        print_summary.assert_called_once_with(results, config)
        export_to_json.assert_called_once_with(results, config["output"]["export_path"])

    def test_run_pipeline_exits_zero_when_no_videos_are_available(self) -> None:
        args = self.make_args()
        config = self.make_config()
        stdout = io.StringIO()

        with (
            patch("run.fetch_sync_videos", return_value=[]) as fetch_sync_videos,
            patch("run.analyze_all_videos") as analyze_all_videos,
            patch("run.store_results") as store_results,
            redirect_stdout(stdout),
        ):
            with self.assertRaises(SystemExit) as exc:
                run.run_pipeline(args, config)

        self.assertEqual(exc.exception.code, 0)
        fetch_sync_videos.assert_called_once_with(
            config,
            sync_new_only=True,
            include_transcript_retries=False,
            include_failed_analysis_retries=False,
            max_new_videos_per_channel=None,
            run_id=unittest.mock.ANY,
        )
        analyze_all_videos.assert_not_called()
        store_results.assert_not_called()
        self.assertIn("No videos with transcripts found. Exiting.", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
