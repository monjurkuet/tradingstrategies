from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import patch

from schema import AssetInfo, Direction, PriceEntry, ReviewVerdict, SetupStatus, SourceInfo, StopLoss, TakeProfit, TradeSetup
from storage import get_pending_setups, upsert_setup
from tests.fakes import FakeCollection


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
            judge_verdict=ReviewVerdict.ACCEPT if quality_gate_passed else ReviewVerdict.REJECT,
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
        self.assertEqual(stored["extracted_at"], "2026-04-10T10:05:00")
        self.assertEqual(stored["updated_at"], "2026-04-10T10:06:00")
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
        self.assertEqual(stored["targets"], [{"price": 53000.0, "label": "TP1", "partial_exit_pct": None}])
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
        self.assertEqual(stored["status_history"][-1]["old_status"], SetupStatus.PENDING.value)
        self.assertEqual(stored["status_history"][-1]["new_status"], SetupStatus.PENDING.value)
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
        self.assertEqual(stored["status_history"][-1]["old_status"], SetupStatus.ACTIVE.value)
        self.assertEqual(stored["status_history"][-1]["new_status"], SetupStatus.ACTIVE.value)
        self.assertEqual(stored["status_history"][-1]["changed_by"], "pipeline_rerun")

    @patch("storage.get_collection")
    def test_get_pending_setups_returns_actionable_pending_docs_for_engine(self, get_collection) -> None:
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

        self.assertEqual([doc["setup_id"] for doc in docs], ["pending-newer", "pending-older"])
        self.assertTrue(all(doc["status"] == SetupStatus.PENDING.value for doc in docs))
        self.assertTrue(all("_id" not in doc for doc in docs))
        self.assertEqual(docs[0]["source"]["published_at"], "2026-04-11T10:00:00")
        self.assertEqual(docs[1]["source"]["published_at"], "2026-04-10T10:00:00")


if __name__ == "__main__":
    unittest.main()
