from __future__ import annotations

import unittest
from copy import deepcopy
from datetime import datetime
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fakes import FakeCollection
from trade_setups_router import router


class TradeSetupsRouterTests(unittest.TestCase):
    def make_client(self, documents: list[dict]) -> TestClient:
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)
        self.addCleanup(client.close)

        collection = FakeCollection(documents)
        self.collection = collection
        collection_patcher = patch(
            "trade_setups_router.get_collection", return_value=collection
        )
        collection_patcher.start()
        self.addCleanup(collection_patcher.stop)
        return client

    def make_doc(
        self,
        *,
        _id: str,
        setup_id: str,
        ticker: str,
        direction: str,
        channel_id: str,
        channel_title: str,
        published_at: str,
        confidence: int,
        quality_gate_passed: bool,
        status: str,
        entry_price: float = 100.0,
        zone_low: float | None = 99.0,
        zone_high: float | None = 101.0,
        target_price: float = 110.0,
        stop_price: float = 95.0,
    ) -> dict:
        return {
            "_id": _id,
            "setup_id": setup_id,
            "source": {
                "video_id": f"video-{setup_id}",
                "video_title": f"Video for {setup_id}",
                "channel_id": channel_id,
                "channel_title": channel_title,
                "published_at": published_at,
                "video_url": f"https://example.com/watch?v={setup_id}",
            },
            "asset": {"ticker": ticker},
            "direction": direction,
            "entry": {
                "price": float(entry_price),
                "zone_low": None if zone_low is None else float(zone_low),
                "zone_high": None if zone_high is None else float(zone_high),
            },
            "targets": [
                {"price": float(target_price), "label": "TP1", "partial_exit_pct": None}
            ],
            "stop_loss": {"price": float(stop_price), "percent": None},
            "trigger_conditions": [f"trigger {setup_id}"],
            "validation_conditions": [f"validation {setup_id}"],
            "invalidation_conditions": [f"invalidation {setup_id}"],
            "raw_quote": f"quote {setup_id}",
            "analyst_notes": f"notes {setup_id}",
            "confidence": confidence,
            "quality_gate_passed": quality_gate_passed,
            "judge_verdict": "accept" if quality_gate_passed else "reject",
            "status": status,
            "extracted_at": f"{published_at}Z",
            "updated_at": f"{published_at}Z",
            "expires_at": None,
            "status_history": [],
            "quality_issues": [],
        }

    def make_list_contract_documents(self) -> list[dict]:
        return [
            self.make_doc(
                _id="mongo-btc-long",
                setup_id="btc-long-pending",
                ticker="BTC",
                direction="long",
                channel_id="alpha-id",
                channel_title="Alpha",
                published_at="2026-04-12T10:00:00",
                confidence=4,
                quality_gate_passed=True,
                status="pending",
            ),
            self.make_doc(
                _id="mongo-eth-short",
                setup_id="eth-short-pending",
                ticker="ETH",
                direction="short",
                channel_id="beta-id",
                channel_title="Beta",
                published_at="2026-04-11T09:00:00",
                confidence=3,
                quality_gate_passed=True,
                status="pending",
            ),
            self.make_doc(
                _id="mongo-sol-watch",
                setup_id="sol-watch-review",
                ticker="SOL",
                direction="watch",
                channel_id="alpha-id",
                channel_title="Alpha",
                published_at="2026-04-13T08:00:00",
                confidence=5,
                quality_gate_passed=True,
                status="pending_review",
            ),
            self.make_doc(
                _id="mongo-btc-short-failed-quality",
                setup_id="btc-short-failed-quality",
                ticker="BTC",
                direction="short",
                channel_id="gamma-id",
                channel_title="Gamma",
                published_at="2026-04-14T07:00:00",
                confidence=5,
                quality_gate_passed=False,
                status="pending",
            ),
            self.make_doc(
                _id="mongo-ada-low-confidence",
                setup_id="ada-long-low-confidence",
                ticker="ADA",
                direction="long",
                channel_id="delta-id",
                channel_title="Delta",
                published_at="2026-04-10T08:00:00",
                confidence=1,
                quality_gate_passed=True,
                status="pending",
            ),
        ]

    def test_list_setups_defaults_return_current_contract_shape(self) -> None:
        documents = [
            self.make_doc(
                _id="mongo-btc-long",
                setup_id="btc-long-pending",
                ticker="BTC",
                direction="long",
                channel_id="alpha-id",
                channel_title="Alpha",
                published_at="2026-04-12T10:00:00",
                confidence=4,
                quality_gate_passed=True,
                status="pending",
                entry_price=50000.0,
                zone_low=49500.0,
                zone_high=50500.0,
                target_price=52000.0,
                stop_price=49000.0,
            ),
            self.make_doc(
                _id="mongo-eth-short",
                setup_id="eth-short-pending",
                ticker="ETH",
                direction="short",
                channel_id="beta-id",
                channel_title="Beta",
                published_at="2026-04-11T09:00:00",
                confidence=3,
                quality_gate_passed=True,
                status="pending",
                entry_price=3200.0,
                zone_low=3150.0,
                zone_high=3250.0,
                target_price=3000.0,
                stop_price=3300.0,
            ),
            self.make_doc(
                _id="mongo-sol-watch",
                setup_id="sol-watch-review",
                ticker="SOL",
                direction="watch",
                channel_id="alpha-id",
                channel_title="Alpha",
                published_at="2026-04-13T08:00:00",
                confidence=5,
                quality_gate_passed=True,
                status="pending_review",
                entry_price=150.0,
                zone_low=148.0,
                zone_high=152.0,
                target_price=165.0,
                stop_price=144.0,
            ),
            self.make_doc(
                _id="mongo-btc-short-failed-quality",
                setup_id="btc-short-failed-quality",
                ticker="BTC",
                direction="short",
                channel_id="gamma-id",
                channel_title="Gamma",
                published_at="2026-04-14T07:00:00",
                confidence=5,
                quality_gate_passed=False,
                status="pending",
                entry_price=49000.0,
                zone_low=48500.0,
                zone_high=49500.0,
                target_price=47000.0,
                stop_price=50000.0,
            ),
            self.make_doc(
                _id="mongo-ada-low-confidence",
                setup_id="ada-long-low-confidence",
                ticker="ADA",
                direction="long",
                channel_id="delta-id",
                channel_title="Delta",
                published_at="2026-04-10T08:00:00",
                confidence=1,
                quality_gate_passed=True,
                status="pending",
                entry_price=0.75,
                zone_low=0.72,
                zone_high=0.78,
                target_price=0.9,
                stop_price=0.68,
            ),
        ]
        client = self.make_client(documents)

        response = client.get("/api/v1/trade-setups/")

        self.assertEqual(response.status_code, 200)
        expected_docs = [
            deepcopy(doc)
            for doc in [documents[3], documents[2], documents[0], documents[1]]
        ]
        for doc in expected_docs:
            doc.pop("_id", None)
        self.assertEqual(
            response.json(),
            {
                "total": 4,
                "returned": 4,
                "skip": 0,
                "limit": 50,
                "setups": expected_docs,
            },
        )

    def test_list_setups_supports_ticker_direction_and_channel_filters(self) -> None:
        documents = [
            self.make_doc(
                _id="mongo-btc-long",
                setup_id="btc-long-pending",
                ticker="BTC",
                direction="long",
                channel_id="alpha-id",
                channel_title="Alpha",
                published_at="2026-04-12T10:00:00",
                confidence=4,
                quality_gate_passed=True,
                status="pending",
            ),
            self.make_doc(
                _id="mongo-eth-short",
                setup_id="eth-short-pending",
                ticker="ETH",
                direction="short",
                channel_id="beta-id",
                channel_title="Beta",
                published_at="2026-04-11T09:00:00",
                confidence=3,
                quality_gate_passed=True,
                status="pending",
            ),
            self.make_doc(
                _id="mongo-sol-watch",
                setup_id="sol-watch-review",
                ticker="SOL",
                direction="watch",
                channel_id="alpha-id",
                channel_title="Alpha",
                published_at="2026-04-13T08:00:00",
                confidence=5,
                quality_gate_passed=True,
                status="pending_review",
            ),
            self.make_doc(
                _id="mongo-btc-short-failed-quality",
                setup_id="btc-short-failed-quality",
                ticker="BTC",
                direction="short",
                channel_id="gamma-id",
                channel_title="Gamma",
                published_at="2026-04-14T07:00:00",
                confidence=5,
                quality_gate_passed=False,
                status="pending",
            ),
            self.make_doc(
                _id="mongo-ada-low-confidence",
                setup_id="ada-long-low-confidence",
                ticker="ADA",
                direction="long",
                channel_id="delta-id",
                channel_title="Delta",
                published_at="2026-04-10T08:00:00",
                confidence=1,
                quality_gate_passed=True,
                status="pending",
            ),
        ]
        client = self.make_client(documents)

        cases = [
            (
                "ticker",
                "/api/v1/trade-setups/?ticker=btc",
                ["btc-short-failed-quality", "btc-long-pending"],
            ),
            (
                "direction",
                "/api/v1/trade-setups/?direction=SHORT",
                ["btc-short-failed-quality", "eth-short-pending"],
            ),
            (
                "channel",
                "/api/v1/trade-setups/?channel=alpha-id",
                ["sol-watch-review", "btc-long-pending"],
            ),
        ]

        for name, path, expected_ids in cases:
            with self.subTest(filter=name):
                response = client.get(path)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["total"], len(expected_ids))
                self.assertEqual(
                    [setup["setup_id"] for setup in response.json()["setups"]],
                    expected_ids,
                )

    def test_list_setups_supports_status_filter(self) -> None:
        client = self.make_client(self.make_list_contract_documents())

        cases = [
            (
                "pending",
                "/api/v1/trade-setups/?status=pending",
                ["btc-short-failed-quality", "btc-long-pending", "eth-short-pending"],
            ),
            (
                "pending_review",
                "/api/v1/trade-setups/?status=pending_review",
                ["sol-watch-review"],
            ),
        ]

        for status, path, expected_ids in cases:
            with self.subTest(status=status):
                response = client.get(path)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["total"], len(expected_ids))
                self.assertEqual(response.json()["returned"], len(expected_ids))
                self.assertEqual(response.json()["skip"], 0)
                self.assertEqual(response.json()["limit"], 50)
                self.assertEqual(
                    [setup["setup_id"] for setup in response.json()["setups"]],
                    expected_ids,
                )

    def test_list_setups_supports_quality_gate_passed_filter(self) -> None:
        client = self.make_client(self.make_list_contract_documents())

        cases = [
            (
                True,
                "/api/v1/trade-setups/?quality_gate_passed=true",
                ["sol-watch-review", "btc-long-pending", "eth-short-pending"],
            ),
            (
                False,
                "/api/v1/trade-setups/?quality_gate_passed=false",
                ["btc-short-failed-quality"],
            ),
        ]

        for quality_gate_passed, path, expected_ids in cases:
            with self.subTest(quality_gate_passed=quality_gate_passed):
                response = client.get(path)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["total"], len(expected_ids))
                self.assertEqual(response.json()["returned"], len(expected_ids))
                self.assertEqual(response.json()["skip"], 0)
                self.assertEqual(response.json()["limit"], 50)
                self.assertEqual(
                    [setup["setup_id"] for setup in response.json()["setups"]],
                    expected_ids,
                )

    def test_list_setups_supports_skip_and_limit_pagination(self) -> None:
        client = self.make_client(self.make_list_contract_documents())

        response = client.get("/api/v1/trade-setups/?skip=1&limit=2")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total"], 4)
        self.assertEqual(response.json()["returned"], 2)
        self.assertEqual(response.json()["skip"], 1)
        self.assertEqual(response.json()["limit"], 2)
        self.assertEqual(
            [setup["setup_id"] for setup in response.json()["setups"]],
            ["sol-watch-review", "btc-long-pending"],
        )

    def test_export_json_defaults_return_engine_payload_shape_and_count(self) -> None:
        documents = [
            self.make_doc(
                _id="mongo-btc-long",
                setup_id="btc-long-pending",
                ticker="BTC",
                direction="long",
                channel_id="alpha-id",
                channel_title="Alpha",
                published_at="2026-04-12T10:00:00",
                confidence=4,
                quality_gate_passed=True,
                status="pending",
                entry_price=50000.0,
                zone_low=49500.0,
                zone_high=50500.0,
                target_price=52000.0,
                stop_price=49000.0,
            ),
            self.make_doc(
                _id="mongo-eth-short",
                setup_id="eth-short-pending",
                ticker="ETH",
                direction="short",
                channel_id="beta-id",
                channel_title="Beta",
                published_at="2026-04-11T09:00:00",
                confidence=3,
                quality_gate_passed=True,
                status="pending",
                entry_price=3200.0,
                zone_low=3150.0,
                zone_high=3250.0,
                target_price=3000.0,
                stop_price=3300.0,
            ),
            self.make_doc(
                _id="mongo-sol-watch",
                setup_id="sol-watch-review",
                ticker="SOL",
                direction="watch",
                channel_id="alpha-id",
                channel_title="Alpha",
                published_at="2026-04-13T08:00:00",
                confidence=5,
                quality_gate_passed=True,
                status="pending_review",
                entry_price=150.0,
                zone_low=148.0,
                zone_high=152.0,
                target_price=165.0,
                stop_price=144.0,
            ),
            self.make_doc(
                _id="mongo-btc-short-failed-quality",
                setup_id="btc-short-failed-quality",
                ticker="BTC",
                direction="short",
                channel_id="gamma-id",
                channel_title="Gamma",
                published_at="2026-04-14T07:00:00",
                confidence=5,
                quality_gate_passed=False,
                status="pending",
                entry_price=49000.0,
                zone_low=48500.0,
                zone_high=49500.0,
                target_price=47000.0,
                stop_price=50000.0,
            ),
            self.make_doc(
                _id="mongo-ada-low-confidence",
                setup_id="ada-long-low-confidence",
                ticker="ADA",
                direction="long",
                channel_id="delta-id",
                channel_title="Delta",
                published_at="2026-04-10T08:00:00",
                confidence=2,
                quality_gate_passed=True,
                status="pending",
                entry_price=0.75,
                zone_low=0.72,
                zone_high=0.78,
                target_price=0.9,
                stop_price=0.68,
            ),
        ]
        client = self.make_client(documents)

        response = client.get("/api/v1/trade-setups/export/json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "count": 2,
                "setups": [
                    {
                        "setup_id": "btc-long-pending",
                        "ticker": "BTC",
                        "direction": "long",
                        "entry_price": 50000.0,
                        "entry_zone": [49500.0, 50500.0],
                        "targets": [
                            {"price": 52000.0, "label": "TP1", "partial_exit_pct": None}
                        ],
                        "stop_loss_price": 49000.0,
                        "trigger_conditions": ["trigger btc-long-pending"],
                        "validation_conditions": ["validation btc-long-pending"],
                        "invalidation_conditions": ["invalidation btc-long-pending"],
                        "confidence": 4,
                        "status": "pending",
                        "expires_at": None,
                        "source_video": "https://example.com/watch?v=btc-long-pending",
                        "raw_quote": "quote btc-long-pending",
                    },
                    {
                        "setup_id": "eth-short-pending",
                        "ticker": "ETH",
                        "direction": "short",
                        "entry_price": 3200.0,
                        "entry_zone": [3150.0, 3250.0],
                        "targets": [
                            {"price": 3000.0, "label": "TP1", "partial_exit_pct": None}
                        ],
                        "stop_loss_price": 3300.0,
                        "trigger_conditions": ["trigger eth-short-pending"],
                        "validation_conditions": ["validation eth-short-pending"],
                        "invalidation_conditions": ["invalidation eth-short-pending"],
                        "confidence": 3,
                        "status": "pending",
                        "expires_at": None,
                        "source_video": "https://example.com/watch?v=eth-short-pending",
                        "raw_quote": "quote eth-short-pending",
                    },
                ],
            },
        )

    def test_get_setup_returns_404_for_missing_setup_id(self) -> None:
        client = self.make_client(self.make_list_contract_documents())

        response = client.get("/api/v1/trade-setups/missing-setup")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "Setup missing-setup not found"})

    def test_get_stats_returns_current_summary_contract(self) -> None:
        client = self.make_client(self.make_list_contract_documents())

        response = client.get("/api/v1/trade-setups/stats/summary")

        self.assertEqual(response.status_code, 200)
        summary = response.json()
        self.assertEqual(
            set(summary),
            {
                "total_setups",
                "quality_gate_passed",
                "by_status",
                "by_judge_verdict",
                "top_tickers",
                "by_channel",
            },
        )
        self.assertEqual(summary["total_setups"], 5)
        self.assertEqual(summary["quality_gate_passed"], 4)
        self.assertEqual(summary["by_status"], {"pending": 4, "pending_review": 1})
        self.assertEqual(summary["by_judge_verdict"], {"accept": 4, "reject": 1})
        self.assertEqual(summary["top_tickers"][0], {"ticker": "BTC", "count": 2})
        self.assertCountEqual(
            summary["top_tickers"][1:],
            [
                {"ticker": "ETH", "count": 1},
                {"ticker": "SOL", "count": 1},
                {"ticker": "ADA", "count": 1},
            ],
        )
        self.assertEqual(summary["by_channel"][0], {"channel": "Alpha", "count": 2})
        self.assertCountEqual(
            summary["by_channel"][1:],
            [
                {"channel": "Beta", "count": 1},
                {"channel": "Gamma", "count": 1},
                {"channel": "Delta", "count": 1},
            ],
        )

    def test_update_status_rejects_invalid_status_without_mutating_setup(self) -> None:
        client = self.make_client(
            [
                self.make_doc(
                    _id="mongo-btc-long",
                    setup_id="btc-long-pending",
                    ticker="BTC",
                    direction="long",
                    channel_id="alpha-id",
                    channel_title="Alpha",
                    published_at="2026-04-12T10:00:00",
                    confidence=4,
                    quality_gate_passed=True,
                    status="pending",
                )
            ]
        )

        response = client.patch(
            "/api/v1/trade-setups/btc-long-pending/status",
            json={
                "status": "not-a-status",
                "changed_by": "engine",
                "notes": "should fail",
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertTrue(
            response.json()["detail"].startswith(
                "Invalid status: not-a-status. Valid: "
            )
        )
        stored_doc = self.collection.find_one({"setup_id": "btc-long-pending"})
        self.assertEqual(stored_doc["status"], "pending")
        self.assertEqual(stored_doc["status_history"], [])

    def test_update_status_appends_status_history_with_current_contract_shape(
        self,
    ) -> None:
        client = self.make_client(
            [
                self.make_doc(
                    _id="mongo-btc-long",
                    setup_id="btc-long-pending",
                    ticker="BTC",
                    direction="long",
                    channel_id="alpha-id",
                    channel_title="Alpha",
                    published_at="2026-04-12T10:00:00",
                    confidence=4,
                    quality_gate_passed=True,
                    status="pending",
                )
            ]
        )

        fixed_dt = datetime(2026, 4, 15, 16, 20, 0)
        fixed_now = "2026-04-15T16:20:00"
        with patch("trade_setups_router.utc_now", return_value=fixed_dt):
            with patch("trade_setups_router.build_status_history_entry") as mock_build:
                mock_build.return_value = {
                    "timestamp": fixed_dt,
                    "old_status": "pending",
                    "new_status": "triggered",
                    "changed_by": "engine-runner",
                    "notes": "trigger fired",
                }
                response = client.patch(
                    "/api/v1/trade-setups/btc-long-pending/status",
                    json={
                        "status": "triggered",
                        "changed_by": "engine-runner",
                        "notes": "trigger fired",
                    },
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "setup_id": "btc-long-pending",
                "old_status": "pending",
                "new_status": "triggered",
                "updated_at": fixed_now,
            },
        )

        stored_doc = self.collection.find_one({"setup_id": "btc-long-pending"})
        self.assertEqual(stored_doc["status"], "triggered")
        self.assertEqual(stored_doc["updated_at"], fixed_dt)
        self.assertEqual(
            stored_doc["status_history"],
            [
                {
                    "timestamp": fixed_dt,
                    "old_status": "pending",
                    "new_status": "triggered",
                    "changed_by": "engine-runner",
                    "notes": "trigger fired",
                }
            ],
        )

        get_response = client.get("/api/v1/trade-setups/btc-long-pending")
        self.assertEqual(get_response.status_code, 200)
        self.assertNotIn("_id", get_response.json())
        self.assertEqual(get_response.json()["status"], "triggered")
        self.assertEqual(get_response.json()["updated_at"], fixed_now)
        self.assertEqual(
            get_response.json()["status_history"],
            [
                {
                    "timestamp": fixed_now,
                    "old_status": "pending",
                    "new_status": "triggered",
                    "changed_by": "engine-runner",
                    "notes": "trigger fired",
                }
            ],
        )


class RouterValidatesLifecycleTransitionsTests(unittest.TestCase):
    """Test that router uses setup_state lifecycle helpers for validation."""

    def make_client(self, documents: list[dict]) -> TestClient:
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)
        self.addCleanup(client.close)

        collection = FakeCollection(documents)
        self.collection = collection
        collection_patcher = patch(
            "trade_setups_router.get_collection", return_value=collection
        )
        collection_patcher.start()
        self.addCleanup(collection_patcher.stop)
        return client

    def make_doc(
        self,
        *,
        _id: str,
        setup_id: str,
        ticker: str = "BTC",
        direction: str = "long",
        channel_id: str = "alpha-id",
        channel_title: str = "Alpha",
        published_at: str = "2026-04-12T10:00:00",
        confidence: int = 4,
        quality_gate_passed: bool = True,
        status: str,
        entry_price: float = 100.0,
    ) -> dict:
        return {
            "_id": _id,
            "setup_id": setup_id,
            "source": {
                "video_id": f"video-{setup_id}",
                "video_title": f"Video for {setup_id}",
                "channel_id": channel_id,
                "channel_title": channel_title,
                "published_at": published_at,
                "video_url": f"https://example.com/watch?v={setup_id}",
            },
            "asset": {"ticker": ticker},
            "direction": direction,
            "entry": {"price": float(entry_price), "zone_low": None, "zone_high": None},
            "targets": [{"price": 110.0, "label": "TP1", "partial_exit_pct": None}],
            "stop_loss": {"price": 95.0, "percent": None},
            "trigger_conditions": [f"trigger {setup_id}"],
            "validation_conditions": [f"validation {setup_id}"],
            "invalidation_conditions": [f"invalidation {setup_id}"],
            "raw_quote": f"quote {setup_id}",
            "analyst_notes": f"notes {setup_id}",
            "confidence": confidence,
            "quality_gate_passed": quality_gate_passed,
            "judge_verdict": "accept" if quality_gate_passed else "reject",
            "status": status,
            "extracted_at": f"{published_at}Z",
            "updated_at": f"{published_at}Z",
            "expires_at": None,
            "status_history": [],
            "quality_issues": [],
        }

    def test_update_status_rejects_invalid_transition_without_mutating_setup(
        self,
    ) -> None:
        """Test that router validates transitions using can_transition() helper."""
        # pending -> hit_tp is NOT a valid transition (must go through triggered/active)
        client = self.make_client(
            [
                self.make_doc(
                    _id="mongo-btc-pending",
                    setup_id="btc-pending",
                    status="pending",
                )
            ]
        )

        response = client.patch(
            "/api/v1/trade-setups/btc-pending/status",
            json={"status": "hit_tp", "changed_by": "engine", "notes": "invalid jump"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("transition", response.json()["detail"].lower())
        # Verify setup was NOT mutated
        stored_doc = self.collection.find_one({"setup_id": "btc-pending"})
        self.assertEqual(stored_doc["status"], "pending")
        self.assertEqual(stored_doc["status_history"], [])

    def test_update_status_allows_valid_transition(self) -> None:
        """Test that router allows valid transitions via can_transition() helper."""
        # pending -> triggered IS a valid transition
        client = self.make_client(
            [
                self.make_doc(
                    _id="mongo-btc-pending",
                    setup_id="btc-pending",
                    status="pending",
                )
            ]
        )

        fixed_now = "2026-04-15T16:20:00"
        with patch("trade_setups_router.datetime") as mock_datetime:
            mock_datetime.utcnow.return_value.isoformat.return_value = fixed_now
            response = client.patch(
                "/api/v1/trade-setups/btc-pending/status",
                json={
                    "status": "triggered",
                    "changed_by": "engine",
                    "notes": "trigger fired",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["new_status"], "triggered")

    def test_update_status_uses_can_transition_for_validation(self) -> None:
        """Test that router uses can_transition() helper for validation."""
        client = self.make_client(
            [
                self.make_doc(
                    _id="mongo-active",
                    setup_id="btc-active",
                    status="active",
                )
            ]
        )

        # Test that the validation is actually using can_transition
        with patch("trade_setups_router.can_transition") as mock_can:
            mock_can.return_value = True  # Allow the transition
            response = client.patch(
                "/api/v1/trade-setups/btc-active/status",
                json={"status": "hit_tp", "changed_by": "engine", "notes": "tp hit"},
            )

        # The can_transition should have been called
        mock_can.assert_called()
        self.assertEqual(response.status_code, 200)

    def test_update_status_uses_build_status_history_entry(self) -> None:
        """Test that router uses build_status_history_entry() helper."""
        client = self.make_client(
            [
                self.make_doc(
                    _id="mongo-btc-pending",
                    setup_id="btc-pending",
                    status="pending",
                )
            ]
        )

        fixed_now = "2026-04-15T16:20:00"
        with patch("trade_setups_router.build_status_history_entry") as mock_build:
            mock_build.return_value = {
                "timestamp": fixed_now,
                "old_status": "pending",
                "new_status": "triggered",
                "changed_by": "engine",
                "notes": "trigger fired",
            }
            with patch("trade_setups_router.datetime") as mock_datetime:
                mock_datetime.utcnow.return_value.isoformat.return_value = fixed_now
                response = client.patch(
                    "/api/v1/trade-setups/btc-pending/status",
                    json={
                        "status": "triggered",
                        "changed_by": "engine",
                        "notes": "trigger fired",
                    },
                )

        self.assertEqual(response.status_code, 200)
        mock_build.assert_called_once()
        # Verify the args
        call_args = mock_build.call_args
        self.assertEqual(call_args.args[0], "pending")
        self.assertEqual(call_args.args[1], "triggered")


if __name__ == "__main__":
    unittest.main()
