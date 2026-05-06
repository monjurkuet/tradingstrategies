from __future__ import annotations

import unittest

from pymongo import DESCENDING

from tests.fakes import FakeCollection


class FakeCollectionTests(unittest.TestCase):
    def make_collection(self) -> FakeCollection:
        return FakeCollection(
            [
                {
                    "setup_id": "btc-pending",
                    "status": "pending",
                    "confidence": 4,
                    "quality_gate_passed": True,
                    "judge_verdict": "accept",
                    "asset": {"ticker": "BTC"},
                    "source": {
                        "channel_id": "alpha-id",
                        "channel_title": "Alpha",
                        "published_at": "2026-04-10T10:00:00",
                    },
                    "extracted_at": "2026-04-10T10:05:00",
                    "status_history": [],
                    "quality_issues": [],
                },
                {
                    "setup_id": "eth-review",
                    "status": "pending_review",
                    "confidence": 3,
                    "quality_gate_passed": True,
                    "judge_verdict": "reject",
                    "asset": {"ticker": "ETH"},
                    "source": {
                        "channel_id": "beta-id",
                        "channel_title": "Beta",
                        "published_at": "2026-04-08T08:00:00",
                    },
                    "extracted_at": "2026-04-08T08:10:00",
                    "status_history": [],
                    "quality_issues": [],
                },
                {
                    "setup_id": "btc-active",
                    "status": "active",
                    "confidence": 5,
                    "quality_gate_passed": True,
                    "judge_verdict": "accept",
                    "asset": {"ticker": "BTC"},
                    "source": {
                        "channel_id": "alpha-id",
                        "channel_title": "Alpha",
                        "published_at": "2026-04-11T09:00:00",
                    },
                    "extracted_at": "2026-04-11T09:05:00",
                    "status_history": [],
                    "quality_issues": [],
                },
            ]
        )

    def test_find_count_and_cursor_helpers_cover_router_queries(self) -> None:
        collection = self.make_collection()

        self.assertEqual(
            collection.find_one({"setup_id": "btc-pending"})["status"], "pending"
        )
        self.assertIsNone(collection.find_one({"setup_id": "missing"}))

        docs = list(
            collection.find({"confidence": {"$gte": 4}, "quality_gate_passed": True})
            .sort("source.published_at", DESCENDING)
            .skip(1)
            .limit(1)
        )

        self.assertEqual([doc["setup_id"] for doc in docs], ["btc-pending"])
        self.assertEqual(
            collection.count_documents(
                {"status": {"$in": ["pending", "pending_review"]}}
            ),
            2,
        )

    def test_insert_update_and_index_helpers_cover_storage_writes(self) -> None:
        collection = self.make_collection()

        insert_result = collection.insert_one(
            {
                "setup_id": "sol-new",
                "status": "pending",
                "confidence": 2,
                "asset": {"ticker": "SOL"},
                "source": {"published_at": "2026-04-12T12:00:00"},
                "status_history": [],
                "quality_issues": [],
            }
        )
        self.assertEqual(insert_result.inserted_id, "sol-new")

        update_one_result = collection.update_one(
            {"setup_id": "btc-pending"},
            {
                "$set": {"status": "triggered", "updated_at": "2026-04-12T12:30:00"},
                "$push": {
                    "status_history": {
                        "old_status": "pending",
                        "new_status": "triggered",
                    }
                },
            },
        )
        self.assertEqual(update_one_result.modified_count, 1)
        self.assertIsNone(update_one_result.upserted_id)

        btc_doc = collection.find_one({"setup_id": "btc-pending"})
        self.assertEqual(btc_doc["status"], "triggered")
        self.assertEqual(btc_doc["status_history"][-1]["new_status"], "triggered")

        update_many_result = collection.update_many(
            {
                "status": {"$in": ["pending", "pending_review"]},
                "asset.ticker": {"$nin": ["BTC"]},
                "extracted_at": {"$lt": "2026-04-09T00:00:00"},
            },
            {
                "$set": {"status": "skipped", "quality_gate_passed": False},
                "$push": {
                    "status_history": {
                        "old_status": "pending_review",
                        "new_status": "skipped",
                    }
                },
                "$addToSet": {
                    "quality_issues": {
                        "code": "out_of_scope_asset",
                        "message": "outside scope",
                    }
                },
            },
        )
        self.assertEqual(update_many_result.modified_count, 1)
        self.assertIsNone(update_many_result.upserted_id)

        eth_doc = collection.find_one({"setup_id": "eth-review"})
        self.assertEqual(eth_doc["status"], "skipped")
        self.assertFalse(eth_doc["quality_gate_passed"])
        self.assertEqual(eth_doc["status_history"][-1]["new_status"], "skipped")
        self.assertEqual(len(eth_doc["quality_issues"]), 1)

        collection.create_index([("setup_id", 1)], unique=True)
        self.assertEqual(
            collection.created_indexes, [{"keys": [("setup_id", 1)], "unique": True}]
        )

    def test_aggregate_supports_current_stats_pipelines(self) -> None:
        collection = self.make_collection()

        by_status = {
            row["_id"]: row["count"]
            for row in collection.aggregate(
                [{"$group": {"_id": "$status", "count": {"$sum": 1}}}]
            )
        }
        self.assertEqual(by_status, {"pending": 1, "pending_review": 1, "active": 1})

        top_tickers = list(
            collection.aggregate(
                [
                    {"$group": {"_id": "$asset.ticker", "count": {"$sum": 1}}},
                    {"$sort": {"count": -1}},
                    {"$limit": 1},
                ]
            )
        )
        self.assertEqual(top_tickers, [{"_id": "BTC", "count": 2}])

        by_channel = list(
            collection.aggregate(
                [
                    {"$group": {"_id": "$source.channel_title", "count": {"$sum": 1}}},
                    {"$sort": {"count": -1}},
                ]
            )
        )
        self.assertEqual(by_channel[0], {"_id": "Alpha", "count": 2})
        self.assertEqual(by_channel[1], {"_id": "Beta", "count": 1})


if __name__ == "__main__":
    unittest.main()
