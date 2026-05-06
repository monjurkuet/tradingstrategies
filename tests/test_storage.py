from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import patch

from schema import (
    AssetInfo,
    Direction,
    PriceEntry,
    ReviewVerdict,
    SetupStatus,
    SourceInfo,
    StopLoss,
    TakeProfit,
    Timeframe,
    TradeSetup,
)
from storage import (
    ensure_video_ledger_indexes,
    expire_old_setups,
    get_pending_setups,
    mark_extraction_completed,
    mark_transcript_failed,
    mark_transcript_ready,
    mark_transcript_requested,
    skip_out_of_scope_pending_setups,
    select_videos_for_sync,
    upsert_setup,
    upsert_discovered_video,
)
from tests.fakes import FakeCollection, FakeUpdateResult


class StorageTests(unittest.TestCase):
    def make_setup(
        self,
        *,
        setup_id: str = "setup-btc-long",
        ticker: str = "BTC",
        direction: Direction = Direction.LONG,
        status: SetupStatus = SetupStatus.PENDING,
        published_at: str = "2026-04-10T10:00:00",
        entry_price: float = 50000,
        target_price: float = 52000,
        stop_price: float = 49000,
        trigger_conditions: list[str] | None = None,
        validation_conditions: list[str] | None = None,
        invalidation_conditions: list[str] | None = None,
        raw_quote: str = "quoted setup",
        analyst_notes: str = "analyst notes",
        confidence: int = 4,
        quality_gate_passed: bool = True,
        judge_verdict: ReviewVerdict = ReviewVerdict.ACCEPT,
        evidence_excerpt: str = "evidence excerpt",
    ) -> TradeSetup:
        return TradeSetup(
            setup_id=setup_id,
            source=SourceInfo(
                video_id=f"video-{setup_id}",
                video_title=f"Video for {setup_id}",
                channel_id="channel-1",
                channel_title="Channel One",
                published_at=published_at,
                video_url=f"https://example.com/watch?v={setup_id}",
            ),
            asset=AssetInfo(ticker=ticker),
            direction=direction,
            entry=PriceEntry(price=float(entry_price)),
            targets=[TakeProfit(price=float(target_price), label="TP1")],
            stop_loss=StopLoss(price=float(stop_price)),
            trigger_conditions=trigger_conditions or ["break level"],
            validation_conditions=validation_conditions or [],
            invalidation_conditions=invalidation_conditions or [],
            raw_quote=raw_quote,
            analyst_notes=analyst_notes,
            confidence=confidence,
            quality_gate_passed=quality_gate_passed,
            judge_verdict=judge_verdict,
            evidence_excerpt=evidence_excerpt,
            status=status,
            extracted_at="2026-04-10T10:05:00",
            updated_at="2026-04-10T10:06:00",
        )

    def make_pending_doc(
        self,
        *,
        _id: str,
        setup_id: str,
        published_at: str,
        status: str,
        confidence: int,
        quality_gate_passed: bool,
    ) -> dict:
        doc = self.make_setup(
            setup_id=setup_id,
            published_at=published_at,
            status=SetupStatus(status),
            confidence=confidence,
            quality_gate_passed=quality_gate_passed,
            judge_verdict=ReviewVerdict.ACCEPT
            if quality_gate_passed
            else ReviewVerdict.REJECT,
        ).model_dump(mode="json")
        doc["_id"] = _id
        return doc

    def test_new_setup_insert_initializes_lifecycle_metadata(self) -> None:
        collection = FakeCollection()
        setup = self.make_setup(status=SetupStatus.PENDING_REVIEW)

        action = upsert_setup(setup, collection)

        self.assertEqual(action, "inserted")
        stored = collection.find_one({"setup_id": setup.setup_id})
        self.assertIsNotNone(stored)
        self.assertEqual(stored["status"], SetupStatus.PENDING_REVIEW.value)
        self.assertEqual(stored["status_history"], [])
        # Datetime fields are now stored as native BSON datetime objects
        self.assertIsInstance(stored["extracted_at"], datetime)
        self.assertIsInstance(stored["updated_at"], datetime)
        self.assertIsNone(stored["expires_at"])
        self.assertIsInstance(stored["_created_at"], datetime)

    def test_rerun_updates_non_lifecycle_fields(self) -> None:
        existing = self.make_setup(
            setup_id="setup-rerun",
            status=SetupStatus.PENDING,
            entry_price=50000,
            target_price=52000,
            stop_price=49000,
            trigger_conditions=["wait for reclaim"],
            validation_conditions=["hold prior high"],
            invalidation_conditions=["lose support"],
            raw_quote="old quote",
            analyst_notes="old notes",
            confidence=2,
            quality_gate_passed=False,
            judge_verdict=ReviewVerdict.REJECT,
            evidence_excerpt="old evidence",
        )
        collection = FakeCollection([existing.model_dump(mode="json")])
        rerun = self.make_setup(
            setup_id="setup-rerun",
            status=SetupStatus.PENDING,
            entry_price=50500,
            target_price=53000,
            stop_price=49200,
            trigger_conditions=["break 50.5k"],
            validation_conditions=["close above resistance"],
            invalidation_conditions=["lose 49.2k"],
            raw_quote="fresh quote",
            analyst_notes="updated notes",
            confidence=4,
            quality_gate_passed=True,
            judge_verdict=ReviewVerdict.ACCEPT,
            evidence_excerpt="fresh evidence",
        )

        action = upsert_setup(rerun, collection)

        self.assertEqual(action, "updated")
        stored = collection.find_one({"setup_id": "setup-rerun"})
        self.assertEqual(stored["entry"]["price"], 50500.0)
        self.assertEqual(
            stored["targets"],
            [{"price": 53000.0, "label": "TP1", "partial_exit_pct": None}],
        )
        self.assertEqual(stored["stop_loss"]["price"], 49200.0)
        self.assertEqual(stored["trigger_conditions"], ["break 50.5k"])
        self.assertEqual(stored["validation_conditions"], ["close above resistance"])
        self.assertEqual(stored["invalidation_conditions"], ["lose 49.2k"])
        self.assertEqual(stored["raw_quote"], "fresh quote")
        self.assertEqual(stored["analyst_notes"], "updated notes")
        self.assertEqual(stored["confidence"], 4)
        self.assertTrue(stored["quality_gate_passed"])
        self.assertEqual(stored["judge_verdict"], ReviewVerdict.ACCEPT.value)
        self.assertEqual(stored["evidence_excerpt"], "fresh evidence")
        self.assertEqual(stored["status"], SetupStatus.PENDING.value)
        self.assertEqual(
            stored["status_history"][-1]["old_status"], SetupStatus.PENDING.value
        )
        self.assertEqual(
            stored["status_history"][-1]["new_status"], SetupStatus.PENDING.value
        )
        self.assertEqual(stored["status_history"][-1]["changed_by"], "pipeline_rerun")

    def test_rerun_does_not_clobber_engine_owned_statuses(self) -> None:
        existing = self.make_setup(
            setup_id="setup-engine-owned",
            status=SetupStatus.ACTIVE,
            entry_price=50000,
            confidence=3,
            quality_gate_passed=True,
            judge_verdict=ReviewVerdict.ACCEPT,
        )
        collection = FakeCollection([existing.model_dump(mode="json")])
        rerun = self.make_setup(
            setup_id="setup-engine-owned",
            status=SetupStatus.PENDING_REVIEW,
            entry_price=51000,
            target_price=53500,
            stop_price=49500,
            trigger_conditions=["retest 51k"],
            raw_quote="rerun quote",
            confidence=5,
            quality_gate_passed=False,
            judge_verdict=ReviewVerdict.REJECT,
            evidence_excerpt="rerun evidence",
        )

        action = upsert_setup(rerun, collection)

        self.assertEqual(action, "updated")
        stored = collection.find_one({"setup_id": "setup-engine-owned"})
        self.assertEqual(stored["status"], SetupStatus.ACTIVE.value)
        self.assertEqual(stored["entry"]["price"], 51000.0)
        self.assertEqual(stored["confidence"], 5)
        self.assertFalse(stored["quality_gate_passed"])
        self.assertEqual(stored["judge_verdict"], ReviewVerdict.REJECT.value)
        self.assertEqual(
            stored["status_history"][-1]["old_status"], SetupStatus.ACTIVE.value
        )
        self.assertEqual(
            stored["status_history"][-1]["new_status"], SetupStatus.ACTIVE.value
        )
        self.assertEqual(stored["status_history"][-1]["changed_by"], "pipeline_rerun")

    def make_stored_doc(
        self,
        *,
        _id: str,
        setup_id: str,
        status: SetupStatus,
        ticker: str = "BTC",
        published_at: str = "2026-04-10T10:00:00",
        extracted_at: datetime | str = "2026-04-10T10:05:00",
        updated_at: datetime | str = "2026-04-10T10:06:00",
        confidence: int = 4,
        quality_gate_passed: bool = True,
        judge_verdict: ReviewVerdict = ReviewVerdict.ACCEPT,
        status_history: list[dict] | None = None,
        quality_issues: list[dict] | None = None,
    ) -> dict:
        doc = self.make_setup(
            setup_id=setup_id,
            ticker=ticker,
            status=status,
            published_at=published_at,
            confidence=confidence,
            quality_gate_passed=quality_gate_passed,
            judge_verdict=judge_verdict,
        ).model_dump(mode="json")
        doc["_id"] = _id
        # Convert to datetime if string (for BSON datetime storage)
        if isinstance(extracted_at, str):
            extracted_at = datetime.fromisoformat(extracted_at)
        if isinstance(updated_at, str):
            updated_at = datetime.fromisoformat(updated_at)
        doc["extracted_at"] = extracted_at
        doc["updated_at"] = updated_at
        doc["status_history"] = status_history or []
        doc["quality_issues"] = quality_issues or []
        return doc

    @patch("storage.get_collection")
    def test_get_pending_setups_returns_actionable_pending_docs_for_engine(
        self, get_collection
    ) -> None:
        collection = FakeCollection(
            [
                self.make_pending_doc(
                    _id="mongo-older",
                    setup_id="pending-older",
                    published_at="2026-04-10T10:00:00",
                    status=SetupStatus.PENDING.value,
                    confidence=4,
                    quality_gate_passed=True,
                ),
                self.make_pending_doc(
                    _id="mongo-newer",
                    setup_id="pending-newer",
                    published_at="2026-04-11T10:00:00",
                    status=SetupStatus.PENDING.value,
                    confidence=5,
                    quality_gate_passed=True,
                ),
                self.make_pending_doc(
                    _id="mongo-review",
                    setup_id="pending-review",
                    published_at="2026-04-12T10:00:00",
                    status=SetupStatus.PENDING_REVIEW.value,
                    confidence=5,
                    quality_gate_passed=True,
                ),
                self.make_pending_doc(
                    _id="mongo-low-confidence",
                    setup_id="pending-low-confidence",
                    published_at="2026-04-13T10:00:00",
                    status=SetupStatus.PENDING.value,
                    confidence=2,
                    quality_gate_passed=True,
                ),
                self.make_pending_doc(
                    _id="mongo-failed-quality",
                    setup_id="pending-failed-quality",
                    published_at="2026-04-14T10:00:00",
                    status=SetupStatus.PENDING.value,
                    confidence=5,
                    quality_gate_passed=False,
                ),
            ]
        )
        get_collection.return_value = collection

        docs = get_pending_setups({"storage": {}}, min_confidence=3)

        self.assertEqual(
            [doc["setup_id"] for doc in docs], ["pending-newer", "pending-older"]
        )
        self.assertTrue(all(doc["status"] == SetupStatus.PENDING.value for doc in docs))
        self.assertTrue(all("_id" not in doc for doc in docs))
        self.assertEqual(docs[0]["source"]["published_at"], "2026-04-11T10:00:00")
        self.assertEqual(docs[1]["source"]["published_at"], "2026-04-10T10:00:00")

    def test_expire_old_setups_expires_only_stale_pending_states(self) -> None:
        collection = FakeCollection(
            [
                self.make_stored_doc(
                    _id="mongo-stale-pending",
                    setup_id="stale-pending",
                    status=SetupStatus.PENDING,
                    extracted_at="2020-01-01T00:00:00",
                ),
                self.make_stored_doc(
                    _id="mongo-stale-review",
                    setup_id="stale-review",
                    status=SetupStatus.PENDING_REVIEW,
                    extracted_at="2020-01-01T00:00:00",
                ),
                self.make_stored_doc(
                    _id="mongo-fresh-pending",
                    setup_id="fresh-pending",
                    status=SetupStatus.PENDING,
                    extracted_at="2099-01-01T00:00:00",
                ),
                self.make_stored_doc(
                    _id="mongo-active",
                    setup_id="active-old",
                    status=SetupStatus.ACTIVE,
                    extracted_at="2020-01-01T00:00:00",
                ),
                self.make_stored_doc(
                    _id="mongo-hit-tp",
                    setup_id="hit-tp-old",
                    status=SetupStatus.HIT_TP,
                    extracted_at="2020-01-01T00:00:00",
                ),
            ]
        )

        with patch("storage.get_collection", return_value=collection):
            expired_count = expire_old_setups({"storage": {"setup_expiry_days": 30}})

        self.assertEqual(expired_count, 2)

        stale_pending = collection.find_one({"setup_id": "stale-pending"})
        self.assertEqual(stale_pending["status"], SetupStatus.EXPIRED.value)
        self.assertEqual(
            stale_pending["status_history"][-1]["old_status"], SetupStatus.PENDING.value
        )
        self.assertEqual(
            stale_pending["status_history"][-1]["new_status"], SetupStatus.EXPIRED.value
        )
        self.assertEqual(
            stale_pending["status_history"][-1]["changed_by"], "pipeline_expiry"
        )
        self.assertEqual(
            stale_pending["status_history"][-1]["notes"], "Auto-expired after 30 days"
        )

        stale_review = collection.find_one({"setup_id": "stale-review"})
        self.assertEqual(stale_review["status"], SetupStatus.EXPIRED.value)
        # History now correctly records actual old_status
        self.assertEqual(
            stale_review["status_history"][-1]["old_status"],
            SetupStatus.PENDING_REVIEW.value,
        )
        self.assertEqual(
            stale_review["status_history"][-1]["new_status"], SetupStatus.EXPIRED.value
        )
        self.assertEqual(
            stale_review["status_history"][-1]["changed_by"], "pipeline_expiry"
        )

        fresh_pending = collection.find_one({"setup_id": "fresh-pending"})
        self.assertEqual(fresh_pending["status"], SetupStatus.PENDING.value)
        self.assertEqual(fresh_pending["status_history"], [])

        active_old = collection.find_one({"setup_id": "active-old"})
        self.assertEqual(active_old["status"], SetupStatus.ACTIVE.value)
        self.assertEqual(active_old["status_history"], [])

        hit_tp_old = collection.find_one({"setup_id": "hit-tp-old"})
        self.assertEqual(hit_tp_old["status"], SetupStatus.HIT_TP.value)
        self.assertEqual(hit_tp_old["status_history"], [])

    def test_skip_out_of_scope_pending_setups_skips_only_pending_states(self) -> None:
        collection = FakeCollection(
            [
                self.make_stored_doc(
                    _id="mongo-eth-pending",
                    setup_id="eth-pending",
                    ticker="ETH",
                    status=SetupStatus.PENDING,
                ),
                self.make_stored_doc(
                    _id="mongo-sol-review",
                    setup_id="sol-review",
                    ticker="SOL",
                    status=SetupStatus.PENDING_REVIEW,
                ),
                self.make_stored_doc(
                    _id="mongo-btc-pending",
                    setup_id="btc-pending",
                    ticker="BTC",
                    status=SetupStatus.PENDING,
                ),
                self.make_stored_doc(
                    _id="mongo-eth-triggered",
                    setup_id="eth-triggered",
                    ticker="ETH",
                    status=SetupStatus.TRIGGERED,
                ),
                self.make_stored_doc(
                    _id="mongo-eth-active",
                    setup_id="eth-active",
                    ticker="ETH",
                    status=SetupStatus.ACTIVE,
                ),
                self.make_stored_doc(
                    _id="mongo-eth-hit-tp",
                    setup_id="eth-hit-tp",
                    ticker="ETH",
                    status=SetupStatus.HIT_TP,
                ),
            ]
        )

        with (
            patch("storage.get_collection", return_value=collection),
            patch("storage.get_allowed_trade_tickers", return_value={"BTC"}),
        ):
            skipped_count = skip_out_of_scope_pending_setups({"storage": {}})

        self.assertEqual(skipped_count, 2)

        eth_pending = collection.find_one({"setup_id": "eth-pending"})
        self.assertEqual(eth_pending["status"], SetupStatus.SKIPPED.value)
        self.assertFalse(eth_pending["quality_gate_passed"])
        self.assertEqual(eth_pending["judge_verdict"], ReviewVerdict.REJECT.value)
        # History now correctly records actual old_status
        self.assertEqual(
            eth_pending["status_history"][-1]["old_status"], SetupStatus.PENDING.value
        )
        self.assertEqual(
            eth_pending["status_history"][-1]["new_status"], SetupStatus.SKIPPED.value
        )
        self.assertEqual(
            eth_pending["status_history"][-1]["changed_by"], "pipeline_scope_cleanup"
        )
        self.assertEqual(
            eth_pending["quality_issues"][-1]["code"], "out_of_scope_asset"
        )

        sol_review = collection.find_one({"setup_id": "sol-review"})
        self.assertEqual(sol_review["status"], SetupStatus.SKIPPED.value)
        # History now correctly records pending_review, not fabricated value
        self.assertEqual(
            sol_review["status_history"][-1]["old_status"],
            SetupStatus.PENDING_REVIEW.value,
        )
        self.assertEqual(
            sol_review["status_history"][-1]["new_status"], SetupStatus.SKIPPED.value
        )
        self.assertEqual(sol_review["quality_issues"][-1]["code"], "out_of_scope_asset")

        btc_pending = collection.find_one({"setup_id": "btc-pending"})
        self.assertEqual(btc_pending["status"], SetupStatus.PENDING.value)
        self.assertEqual(btc_pending["status_history"], [])
        self.assertEqual(btc_pending["quality_issues"], [])

        eth_triggered = collection.find_one({"setup_id": "eth-triggered"})
        self.assertEqual(eth_triggered["status"], SetupStatus.TRIGGERED.value)
        self.assertEqual(eth_triggered["status_history"], [])
        self.assertEqual(eth_triggered["quality_issues"], [])

        eth_active = collection.find_one({"setup_id": "eth-active"})
        self.assertEqual(eth_active["status"], SetupStatus.ACTIVE.value)
        self.assertEqual(eth_active["status_history"], [])
        self.assertEqual(eth_active["quality_issues"], [])

        eth_hit_tp = collection.find_one({"setup_id": "eth-hit-tp"})
        self.assertEqual(eth_hit_tp["status"], SetupStatus.HIT_TP.value)
        self.assertEqual(eth_hit_tp["status_history"], [])
        self.assertEqual(eth_hit_tp["quality_issues"], [])

    def test_video_ledger_upsert_and_selection_tracks_new_and_retryable_videos(
        self,
    ) -> None:
        collection = FakeCollection()
        ensure_video_ledger_indexes(collection)

        inserted = upsert_discovered_video(
            {
                "video_id": "video-new",
                "channel_id": "channel-1",
                "channel_title": "Channel One",
                "title": "Fresh upload",
                "published_at": "2026-04-15T10:00:00",
                "video_url": "https://youtube.com/watch?v=video-new",
            },
            collection,
            run_id="run-1",
        )
        self.assertEqual(inserted, "inserted")

        # Re-seeing the same video should refresh last_seen without duplicating the doc.
        updated = upsert_discovered_video(
            {
                "video_id": "video-new",
                "channel_id": "channel-1",
                "channel_title": "Channel One",
                "title": "Fresh upload",
                "published_at": "2026-04-15T10:00:00",
                "video_url": "https://youtube.com/watch?v=video-new",
            },
            collection,
            run_id="run-2",
        )
        self.assertEqual(updated, "updated")

        upsert_discovered_video(
            {
                "video_id": "video-fresh",
                "channel_id": "channel-1",
                "channel_title": "Channel One",
                "title": "Brand new upload",
                "published_at": "2026-04-15T11:00:00",
                "video_url": "https://youtube.com/watch?v=video-fresh",
            },
            collection,
            run_id="run-4",
        )

        upsert_discovered_video(
            {
                "video_id": "video-retry",
                "channel_id": "channel-1",
                "channel_title": "Channel One",
                "title": "Retry upload",
                "published_at": "2026-04-14T10:00:00",
                "video_url": "https://youtube.com/watch?v=video-retry",
            },
            collection,
            run_id="run-3",
        )
        mark_transcript_failed(
            collection, "video-retry", reason="preflight restriction", run_id="run-3"
        )

        new_docs = select_videos_for_sync(
            collection, channel_id="channel-1", sync_new_only=True
        )
        self.assertEqual([doc["video_id"] for doc in new_docs], ["video-fresh"])

        retry_docs = select_videos_for_sync(
            collection, channel_id="channel-1", sync_new_only=False
        )
        # sync_new_only=False returns ALL eligible docs (new + unstarted), not just retries.
        # video-new is not-new (re-seen) but extraction_status=not_started; video-fresh is
        # brand new; video-retry has extraction_status=not_started despite failed transcript.
        self.assertEqual(
            [doc["video_id"] for doc in retry_docs],
            ["video-fresh", "video-new", "video-retry"],
        )

        ledger_doc = collection.find_one({"video_id": "video-retry"})
        self.assertEqual(ledger_doc["transcript_status"], "failed")
        self.assertEqual(ledger_doc["transcript_retry_count"], 1)
        self.assertEqual(
            ledger_doc["transcript_failure_reason"], "preflight restriction"
        )

    def test_transcript_state_helpers_update_ledger_fields(self) -> None:
        collection = FakeCollection()
        upsert_discovered_video(
            {
                "video_id": "video-state",
                "channel_id": "channel-1",
                "channel_title": "Channel One",
                "title": "Stateful upload",
                "published_at": "2026-04-15T10:00:00",
                "video_url": "https://youtube.com/watch?v=video-state",
            },
            collection,
            run_id="run-1",
        )

        mark_transcript_requested(
            collection, "video-state", job_id="job-1", run_id="run-1"
        )
        mark_transcript_ready(
            collection, "video-state", transcript_length=240, run_id="run-1"
        )
        mark_extraction_completed(
            collection, "video-state", setup_count=2, run_id="run-1"
        )

        doc = collection.find_one({"video_id": "video-state"})
        self.assertEqual(doc["transcript_status"], "ready")
        self.assertEqual(doc["transcript_length"], 240)
        self.assertEqual(doc["extraction_status"], "completed")
        self.assertEqual(doc["setup_count"], 2)


class SetupIdCollisionResistanceTests(unittest.TestCase):
    """Test that TradeSetup._compute_id() is collision-resistant for distinct setups.

    The setup_id must be deterministic (same inputs = same ID) and collision-resistant
    (different targets/conditions/timeframe = different ID).

    Required fingerprint fields (per plan):
    - source.video_id
    - asset.ticker
    - direction
    - timeframe
    - entry (price or normalized zone midpoint)
    - stop_loss price
    - targets (sorted by price, concatenated)
    - trigger_conditions (sorted, concatenated)
    - validation_conditions (sorted, concatenated)
    - invalidation_conditions (sorted, concatenated)
    """

    def make_setup(
        self,
        *,
        video_id: str = "video-123",
        ticker: str = "BTC",
        direction: Direction = Direction.LONG,
        timeframe: Timeframe = Timeframe.SWING,
        entry_price: float | None = 100000,
        zone_low: float | None = None,
        zone_high: float | None = None,
        targets: list[TakeProfit] | None = None,
        stop_price: float | None = 95000,
        trigger_conditions: list[str] | None = None,
        validation_conditions: list[str] | None = None,
        invalidation_conditions: list[str] | None = None,
    ) -> TradeSetup:
        return TradeSetup(
            source=SourceInfo(
                video_id=video_id,
                video_title=f"Video {video_id}",
                channel_id="channel-1",
                channel_title="Test Channel",
                video_url=f"https://youtube.com/watch?v={video_id}",
            ),
            asset=AssetInfo(ticker=ticker),
            direction=direction,
            timeframe=timeframe,
            entry=PriceEntry(price=entry_price, zone_low=zone_low, zone_high=zone_high),
            targets=targets or [TakeProfit(price=110000, label="TP1")],
            stop_loss=StopLoss(price=stop_price),
            trigger_conditions=trigger_conditions or ["break resistance"],
            validation_conditions=validation_conditions or [],
            invalidation_conditions=invalidation_conditions or ["lose support"],
        )

    def test_same_inputs_produce_same_id(self) -> None:
        """Deterministic: re-creating the same setup yields the same ID."""
        setup1 = self.make_setup()
        setup2 = self.make_setup()

        self.assertEqual(setup1.setup_id, setup2.setup_id)

    def test_different_targets_produce_different_ids(self) -> None:
        """Same video + ticker + direction but different targets = different ID."""
        setup_fewer_targets = self.make_setup(
            targets=[TakeProfit(price=110000, label="TP1")],
        )
        setup_more_targets = self.make_setup(
            targets=[
                TakeProfit(price=110000, label="TP1"),
                TakeProfit(price=120000, label="TP2"),
            ],
        )

        self.assertNotEqual(setup_fewer_targets.setup_id, setup_more_targets.setup_id)

    def test_different_target_prices_produce_different_ids(self) -> None:
        """Same number of targets but different prices = different ID."""
        setup_tp1_110k = self.make_setup(
            targets=[TakeProfit(price=110000, label="TP1")],
        )
        setup_tp1_115k = self.make_setup(
            targets=[TakeProfit(price=115000, label="TP1")],
        )

        self.assertNotEqual(setup_tp1_110k.setup_id, setup_tp1_115k.setup_id)

    def test_different_stop_loss_produce_different_ids(self) -> None:
        """Different stop loss prices = different ID."""
        setup_stop_95k = self.make_setup(stop_price=95000)
        setup_stop_92k = self.make_setup(stop_price=92000)

        self.assertNotEqual(setup_stop_95k.setup_id, setup_stop_92k.setup_id)

    def test_different_timeframe_produce_different_ids(self) -> None:
        """Same video + ticker + direction but different timeframe = different ID."""
        setup_swing = self.make_setup(timeframe=Timeframe.SWING)
        setup_intraday = self.make_setup(timeframe=Timeframe.INTRADAY)

        self.assertNotEqual(setup_swing.setup_id, setup_intraday.setup_id)

    def test_different_trigger_conditions_produce_different_ids(self) -> None:
        """Different trigger conditions = different ID."""
        setup_trigger_a = self.make_setup(trigger_conditions=["break 100k"])
        setup_trigger_b = self.make_setup(trigger_conditions=["break 105k"])

        self.assertNotEqual(setup_trigger_a.setup_id, setup_trigger_b.setup_id)

    def test_different_validation_conditions_produce_different_ids(self) -> None:
        """Different validation conditions = different ID."""
        setup_validation_a = self.make_setup(validation_conditions=["volume spike"])
        setup_validation_b = self.make_setup(validation_conditions=["RSI confirmation"])

        self.assertNotEqual(setup_validation_a.setup_id, setup_validation_b.setup_id)

    def test_different_invalidation_conditions_produce_different_ids(self) -> None:
        """Different invalidation conditions = different ID."""
        setup_invalidation_a = self.make_setup(invalidation_conditions=["lose 95k"])
        setup_invalidation_b = self.make_setup(
            invalidation_conditions=["daily close below 94k"]
        )

        self.assertNotEqual(
            setup_invalidation_a.setup_id, setup_invalidation_b.setup_id
        )

    def test_entry_zone_uses_normalized_value_in_fingerprint(self) -> None:
        """Entry zone should be normalized (midpoint) in the fingerprint."""
        # Zone entry: 99000-101000, midpoint = 100000
        setup_zone = self.make_setup(
            entry_price=None,
            zone_low=99000,
            zone_high=101000,
        )
        # Point entry at the midpoint
        setup_point = self.make_setup(entry_price=100000)

        # These should have the same ID since zone midpoint = point price
        self.assertEqual(setup_zone.setup_id, setup_point.setup_id)

    def test_different_zone_midpoints_produce_different_ids(self) -> None:
        """Different entry zone midpoints = different IDs."""
        setup_zone_100k = self.make_setup(
            entry_price=None,
            zone_low=99000,
            zone_high=101000,  # midpoint = 100000
        )
        setup_zone_102k = self.make_setup(
            entry_price=None,
            zone_low=101000,
            zone_high=103000,  # midpoint = 102000
        )

        self.assertNotEqual(setup_zone_100k.setup_id, setup_zone_102k.setup_id)

    def test_targets_order_does_not_affect_id(self) -> None:
        """Targets should be sorted by price before hashing."""
        setup_ascending = self.make_setup(
            targets=[
                TakeProfit(price=110000, label="TP1"),
                TakeProfit(price=120000, label="TP2"),
            ],
        )
        setup_descending = self.make_setup(
            targets=[
                TakeProfit(price=120000, label="TP2"),
                TakeProfit(price=110000, label="TP1"),
            ],
        )

        self.assertEqual(setup_ascending.setup_id, setup_descending.setup_id)

    def test_conditions_order_does_not_affect_id(self) -> None:
        """Conditions should be sorted before hashing."""
        setup_ordered = self.make_setup(
            trigger_conditions=["a", "b", "c"],
            validation_conditions=["x", "y"],
            invalidation_conditions=["m", "n"],
        )
        setup_reversed = self.make_setup(
            trigger_conditions=["c", "b", "a"],
            validation_conditions=["y", "x"],
            invalidation_conditions=["n", "m"],
        )

        self.assertEqual(setup_ordered.setup_id, setup_reversed.setup_id)


class StorageUsesLifecycleHelpersTests(unittest.TestCase):
    """Test that storage.py uses setup_state lifecycle helpers."""

    def make_setup(
        self,
        *,
        setup_id: str = "setup-btc-long",
        ticker: str = "BTC",
        direction: Direction = Direction.LONG,
        status: SetupStatus = SetupStatus.PENDING,
        published_at: str = "2026-04-10T10:00:00",
        entry_price: float = 50000,
        target_price: float = 52000,
        stop_price: float = 49000,
        confidence: int = 4,
        quality_gate_passed: bool = True,
        judge_verdict: ReviewVerdict = ReviewVerdict.ACCEPT,
    ) -> TradeSetup:
        return TradeSetup(
            setup_id=setup_id,
            source=SourceInfo(
                video_id=f"video-{setup_id}",
                video_title=f"Video for {setup_id}",
                channel_id="channel-1",
                channel_title="Channel One",
                published_at=published_at,
                video_url=f"https://example.com/watch?v={setup_id}",
            ),
            asset=AssetInfo(ticker=ticker),
            direction=direction,
            entry=PriceEntry(price=float(entry_price)),
            targets=[TakeProfit(price=float(target_price), label="TP1")],
            stop_loss=StopLoss(price=float(stop_price)),
            trigger_conditions=["break level"],
            validation_conditions=[],
            invalidation_conditions=[],
            raw_quote="quote",
            analyst_notes="notes",
            confidence=confidence,
            quality_gate_passed=quality_gate_passed,
            judge_verdict=judge_verdict,
            evidence_excerpt="evidence",
            status=status,
            extracted_at="2026-04-10T10:05:00",
            updated_at="2026-04-10T10:06:00",
        )

    def test_upsert_uses_is_engine_owned_status_for_rerun_protection(self) -> None:
        """Test that upsert_setup uses is_engine_owned_status() helper."""
        from setup_state import ENGINE_OWNED_STATUSES

        # Test that all engine-owned statuses are protected
        for engine_status in ENGINE_OWNED_STATUSES:
            existing = self.make_setup(
                setup_id=f"setup-{engine_status.value}",
                status=engine_status,
            )
            existing_doc = existing.model_dump(mode="json")
            collection_for_status = FakeCollection([existing_doc])

            rerun = self.make_setup(
                setup_id=f"setup-{engine_status.value}",
                status=SetupStatus.PENDING_REVIEW,  # Different status
                confidence=5,
            )

            action = upsert_setup(rerun, collection_for_status)

            self.assertEqual(action, "updated")
            stored = collection_for_status.find_one(
                {"setup_id": f"setup-{engine_status.value}"}
            )
            # Status should remain unchanged because engine owns it
            self.assertEqual(stored["status"], engine_status.value)

    def test_upsert_uses_build_status_history_entry_for_history(self) -> None:
        """Test that upsert_setup uses build_status_history_entry() helper."""
        existing = self.make_setup(
            setup_id="setup-history-test",
            status=SetupStatus.PENDING,
        )
        collection = FakeCollection([existing.model_dump(mode="json")])

        rerun = self.make_setup(
            setup_id="setup-history-test",
            status=SetupStatus.PENDING,
            confidence=5,
        )

        with patch("storage.build_status_history_entry") as mock_build:
            mock_build.return_value = {
                "timestamp": "2026-04-10T10:10:00",
                "old_status": "pending",
                "new_status": "pending",
                "changed_by": "pipeline_rerun",
                "notes": "Re-extracted from video",
            }

            action = upsert_setup(rerun, collection)

            self.assertEqual(action, "updated")
            # Verify the helper was called
            mock_build.assert_called_once()
            call_kwargs = mock_build.call_args
        self.assertEqual(call_kwargs.args[0], SetupStatus.PENDING)
        self.assertEqual(call_kwargs.args[1], SetupStatus.PENDING)

        stored = collection.find_one({"setup_id": "setup-history-test"})
        # Verify the returned entry was used
        self.assertEqual(stored["status_history"][-1]["changed_by"], "pipeline_rerun")


class DatetimeHelpersTests(unittest.TestCase):
    """Test canonical datetime helpers for BSON storage."""

    def test_utc_now_returns_naive_datetime(self) -> None:
        """utc_now() should return naive datetime (no timezone)."""
        from setup_state import utc_now

        result = utc_now()
        self.assertIsInstance(result, datetime)
        self.assertIsNone(result.tzinfo)

    def test_to_bson_datetime_converts_iso_string(self) -> None:
        """to_bson_datetime should parse ISO strings to naive datetime."""
        from setup_state import to_bson_datetime

        result = to_bson_datetime("2026-04-10T10:05:00")
        self.assertIsInstance(result, datetime)
        self.assertEqual(result.year, 2026)
        self.assertEqual(result.month, 4)
        self.assertEqual(result.day, 10)
        self.assertEqual(result.hour, 10)
        self.assertEqual(result.minute, 5)
        self.assertIsNone(result.tzinfo)

    def test_to_bson_datetime_passes_through_naive_datetime(self) -> None:
        """to_bson_datetime should pass through naive datetimes unchanged."""
        from setup_state import to_bson_datetime

        dt = datetime(2026, 4, 10, 10, 5, 0)
        result = to_bson_datetime(dt)
        self.assertEqual(result, dt)
        self.assertIsNone(result.tzinfo)

    def test_to_bson_datetime_strips_timezone(self) -> None:
        """to_bson_datetime should convert timezone-aware to naive UTC."""
        from setup_state import to_bson_datetime
        from datetime import timezone

        # Create a timezone-aware datetime
        dt = datetime(2026, 4, 10, 10, 5, 0, tzinfo=timezone.utc)
        result = to_bson_datetime(dt)
        self.assertIsNone(result.tzinfo)
        self.assertEqual(result.year, 2026)

    def test_build_status_history_entry_returns_bson_datetime(self) -> None:
        """build_status_history_entry should return native datetime, not ISO string."""
        from setup_state import build_status_history_entry

        entry = build_status_history_entry("pending", "pending", changed_by="test")
        self.assertIn("timestamp", entry)
        self.assertIsInstance(entry["timestamp"], datetime)

    def test_build_status_history_entry_accepts_datetime_timestamp(self) -> None:
        """build_status_history_entry should accept datetime timestamp param."""
        from setup_state import build_status_history_entry

        ts = datetime(2025, 1, 15, 12, 30, 0)
        entry = build_status_history_entry(
            "pending", "pending", timestamp=ts, changed_by="test"
        )
        self.assertIsInstance(entry["timestamp"], datetime)
        self.assertEqual(entry["timestamp"], ts)

    def test_build_status_history_entry_accepts_iso_string_timestamp(self) -> None:
        """build_status_history_entry should accept ISO string timestamp param."""
        from setup_state import build_status_history_entry

        entry = build_status_history_entry(
            "pending", "pending", timestamp="2025-01-15T12:30:00", changed_by="test"
        )
        self.assertIsInstance(entry["timestamp"], datetime)
        self.assertEqual(entry["timestamp"].year, 2025)
        self.assertEqual(entry["timestamp"].month, 1)
        self.assertEqual(entry["timestamp"].day, 15)


class BSONDatetimeStorageTests(unittest.TestCase):
    """Test that storage layer stores native BSON datetimes."""

    def setUp(self) -> None:
        from tests.fakes import FakeCollection

        self.FakeCollection = FakeCollection

    def make_setup(self, setup_id: str = "test-setup") -> TradeSetup:
        return TradeSetup(
            setup_id=setup_id,
            source=SourceInfo(
                video_id="video-1",
                video_title="Test Video",
                channel_id="channel-1",
                channel_title="Test Channel",
                published_at="2026-04-10T10:00:00",
                video_url="https://example.com/watch?v=video-1",
            ),
            asset=AssetInfo(ticker="BTC"),
            direction=Direction.LONG,
            entry=PriceEntry(price=50000.0),
            targets=[TakeProfit(price=52000.0, label="TP1")],
            stop_loss=StopLoss(price=49000.0),
            status=SetupStatus.PENDING,
        )

    def test_inserted_document_has_datetime_fields(self) -> None:
        """New inserts should store datetime fields as native BSON datetime."""
        collection = self.FakeCollection()
        setup = self.make_setup()

        upsert_setup(setup, collection)

        stored = collection.find_one({"setup_id": setup.setup_id})
        self.assertIsInstance(stored["extracted_at"], datetime)
        self.assertIsInstance(stored["updated_at"], datetime)
        self.assertIsInstance(stored["_created_at"], datetime)

    def test_update_pushes_datetime_in_status_history(self) -> None:
        """Status history entries should use native datetime, not ISO strings."""
        collection = self.FakeCollection()

        # Insert initial
        setup = self.make_setup()
        upsert_setup(setup, collection)

        # Update with rerun
        rerun = self.make_setup()
        upsert_setup(rerun, collection)

        stored = collection.find_one({"setup_id": setup.setup_id})
        self.assertTrue(len(stored["status_history"]) > 0)
        # The history entry timestamp should be a datetime object
        self.assertIsInstance(stored["status_history"][-1]["timestamp"], datetime)

    def test_updated_at_is_datetime_not_string(self) -> None:
        """updated_at field should be datetime, not ISO string."""
        collection = self.FakeCollection()

        setup = self.make_setup()
        upsert_setup(setup, collection)

        rerun = self.make_setup()
        upsert_setup(rerun, collection)

        stored = collection.find_one({"setup_id": setup.setup_id})
        self.assertIsInstance(stored["updated_at"], datetime)


class AtomicUpsertTests(unittest.TestCase):
    """Test that upsert_setup uses atomic upsert with $setOnInsert for _created_at."""

    def make_setup(
        self,
        *,
        setup_id: str = "setup-btc-long",
        ticker: str = "BTC",
        direction: Direction = Direction.LONG,
        status: SetupStatus = SetupStatus.PENDING,
        entry_price: float = 50000,
        target_price: float = 52000,
        stop_price: float = 49000,
        confidence: int = 4,
        quality_gate_passed: bool = True,
    ) -> TradeSetup:
        return TradeSetup(
            setup_id=setup_id,
            source=SourceInfo(
                video_id=f"video-{setup_id}",
                video_title=f"Video for {setup_id}",
                channel_id="channel-1",
                channel_title="Channel One",
                published_at="2026-04-10T10:00:00",
                video_url=f"https://example.com/watch?v={setup_id}",
            ),
            asset=AssetInfo(ticker=ticker),
            direction=direction,
            entry=PriceEntry(price=float(entry_price)),
            targets=[TakeProfit(price=float(target_price), label="TP1")],
            stop_loss=StopLoss(price=float(stop_price)),
            status=status,
            extracted_at="2026-04-10T10:05:00",
            updated_at="2026-04-10T10:06:00",
        )

    def test_created_at_only_set_on_insert_not_on_update(self) -> None:
        """_created_at should only be set on initial insert, not on rerun."""
        collection = FakeCollection()
        setup = self.make_setup()

        # First insert
        upsert_setup(setup, collection)
        first_stored = collection.find_one({"setup_id": setup.setup_id})
        first_created_at = first_stored["_created_at"]
        self.assertIsInstance(first_created_at, datetime)

        # Rerun (update)
        rerun = self.make_setup()
        upsert_setup(rerun, collection)
        second_stored = collection.find_one({"setup_id": setup.setup_id})

        # _created_at should NOT change on update
        self.assertEqual(second_stored["_created_at"], first_created_at)

    def test_uses_single_atomic_upsert_not_find_then_insert(self) -> None:
        """upsert_setup should use a single atomic update_one with upsert=True."""
        from unittest.mock import MagicMock

        collection = MagicMock()
        collection.find_one.return_value = None  # No existing document
        collection.update_one.return_value = FakeUpdateResult(
            modified_count=0, matched_count=0, upserted_count=1, upserted_id="new-id"
        )
        collection.find_one_after_upsert = lambda q: None  # For later lookup

        setup = self.make_setup()
        upsert_setup(setup, collection)

        # Should NOT call find_one first (old pattern)
        # Should call update_one with upsert=True
        collection.update_one.assert_called_once()
        call_args = collection.update_one.call_args
        self.assertTrue(call_args.kwargs.get("upsert", False))

    def test_engine_owned_status_preserved_on_rerun_with_atomic_upsert(self) -> None:
        """Engine-owned status should be preserved when rerunning with atomic upsert."""
        collection = FakeCollection()

        # First insert with pending status
        setup = self.make_setup(status=SetupStatus.PENDING)
        upsert_setup(setup, collection)

        # Simulate engine transitioning to ACTIVE
        collection.update_one(
            {"setup_id": setup.setup_id}, {"$set": {"status": SetupStatus.ACTIVE.value}}
        )

        # Now rerun with different status
        rerun = self.make_setup(status=SetupStatus.PENDING_REVIEW)
        upsert_setup(rerun, collection)

        stored = collection.find_one({"setup_id": setup.setup_id})
        # Status should remain ACTIVE (engine-owned)
        self.assertEqual(stored["status"], SetupStatus.ACTIVE.value)

    def test_updated_at_changes_on_rerun(self) -> None:
        """updated_at should be refreshed on each rerun."""
        collection = FakeCollection()
        setup = self.make_setup()

        upsert_setup(setup, collection)
        first_stored = collection.find_one({"setup_id": setup.setup_id})
        first_updated_at = first_stored["updated_at"]

        # Small delay to ensure different timestamp
        import time

        time.sleep(0.01)

        rerun = self.make_setup()
        upsert_setup(rerun, collection)
        second_stored = collection.find_one({"setup_id": setup.setup_id})

        # updated_at should change on rerun
        self.assertNotEqual(second_stored["updated_at"], first_updated_at)


if __name__ == "__main__":
    unittest.main()
