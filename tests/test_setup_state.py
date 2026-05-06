from __future__ import annotations

import unittest
from datetime import datetime

from schema import SetupStatus as SchemaSetupStatus
from schema import StatusHistoryEntry
from setup_state import (
    ALLOWED_STATUS_TRANSITIONS,
    ENGINE_OWNED_STATUSES,
    SetupStatus,
    build_status_history_entry,
    can_transition,
    is_engine_owned_status,
    transition_on_review_accept,
    transition_on_review_rejection,
    transition_on_review_skip,
    transition_on_review_unavailable,
)


class SetupStateTests(unittest.TestCase):
    def test_schema_re_exports_canonical_setup_status(self) -> None:
        self.assertIs(SchemaSetupStatus, SetupStatus)

    def test_status_history_entry_uses_canonical_setup_status_values(self) -> None:
        entry = StatusHistoryEntry(
            timestamp=datetime(2026, 4, 15, 16, 20, 0),
            old_status="pending_review",
            new_status="pending",
        )

        self.assertIsInstance(entry.old_status, SetupStatus)
        self.assertIsInstance(entry.new_status, SetupStatus)
        self.assertEqual(entry.old_status, SetupStatus.PENDING_REVIEW)
        self.assertEqual(entry.new_status, SetupStatus.PENDING)

    def test_allowed_status_transitions_cover_full_enum_and_terminal_states(
        self,
    ) -> None:
        self.assertEqual(set(ALLOWED_STATUS_TRANSITIONS), set(SetupStatus))
        self.assertIn(
            SetupStatus.PENDING, ALLOWED_STATUS_TRANSITIONS[SetupStatus.PENDING_REVIEW]
        )
        self.assertIn(
            SetupStatus.TRIGGERED, ALLOWED_STATUS_TRANSITIONS[SetupStatus.PENDING]
        )
        self.assertIn(
            SetupStatus.ACTIVE, ALLOWED_STATUS_TRANSITIONS[SetupStatus.TRIGGERED]
        )
        self.assertIn(
            SetupStatus.HIT_TP, ALLOWED_STATUS_TRANSITIONS[SetupStatus.ACTIVE]
        )
        self.assertEqual(ALLOWED_STATUS_TRANSITIONS[SetupStatus.HIT_TP], frozenset())
        self.assertEqual(ALLOWED_STATUS_TRANSITIONS[SetupStatus.SKIPPED], frozenset())

    def test_engine_owned_statuses_match_existing_contract(self) -> None:
        self.assertEqual(
            ENGINE_OWNED_STATUSES,
            {
                SetupStatus.TRIGGERED,
                SetupStatus.ACTIVE,
                SetupStatus.HIT_TP,
                SetupStatus.HIT_SL,
                SetupStatus.INVALIDATED,
                SetupStatus.EXPIRED,
            },
        )
        self.assertTrue(is_engine_owned_status(SetupStatus.ACTIVE))
        self.assertTrue(is_engine_owned_status("expired"))
        self.assertFalse(is_engine_owned_status(SetupStatus.PENDING_REVIEW))
        self.assertFalse(is_engine_owned_status("pending"))
        self.assertFalse(is_engine_owned_status("not-a-status"))

    def test_can_transition_accepts_valid_invalid_and_idempotent_status_changes(
        self,
    ) -> None:
        self.assertTrue(can_transition(SetupStatus.PENDING_REVIEW, SetupStatus.PENDING))
        self.assertTrue(can_transition("pending", "triggered"))
        self.assertTrue(can_transition(SetupStatus.ACTIVE, SetupStatus.ACTIVE))
        self.assertFalse(can_transition(SetupStatus.HIT_TP, SetupStatus.PENDING))
        self.assertFalse(can_transition("skipped", "active"))
        self.assertFalse(can_transition("not-a-status", "pending"))

    def test_review_transition_helpers_only_allow_review_owned_paths(self) -> None:
        self.assertEqual(
            transition_on_review_accept(SetupStatus.PENDING_REVIEW),
            SetupStatus.PENDING,
        )
        self.assertEqual(
            transition_on_review_accept("pending"),
            SetupStatus.PENDING,
        )
        self.assertEqual(
            transition_on_review_rejection(SetupStatus.PENDING_REVIEW),
            SetupStatus.SKIPPED,
        )
        self.assertEqual(
            transition_on_review_unavailable("pending"),
            SetupStatus.SKIPPED,
        )
        self.assertEqual(
            transition_on_review_skip(SetupStatus.SKIPPED),
            SetupStatus.SKIPPED,
        )

        with self.assertRaises(ValueError):
            transition_on_review_accept(SetupStatus.ACTIVE)

        with self.assertRaises(ValueError):
            transition_on_review_rejection(SetupStatus.HIT_TP)

        with self.assertRaises(ValueError):
            transition_on_review_unavailable(SetupStatus.ACTIVE)

    def test_build_status_history_entry_normalizes_enums_and_datetime(self) -> None:
        timestamp = datetime(2026, 4, 15, 16, 20, 0)

        entry = build_status_history_entry(
            SetupStatus.PENDING,
            "triggered",
            changed_by="engine-runner",
            notes="trigger fired",
            timestamp=timestamp,
        )

        # Entry now returns native datetime, not ISO string
        self.assertIsInstance(entry["timestamp"], datetime)
        self.assertEqual(entry["timestamp"], timestamp)
        self.assertEqual(entry["old_status"], "pending")
        self.assertEqual(entry["new_status"], "triggered")
        self.assertEqual(entry["changed_by"], "engine-runner")
        self.assertEqual(entry["notes"], "trigger fired")

    def test_build_status_history_entry_defaults_and_rejects_invalid_statuses(
        self,
    ) -> None:
        entry = build_status_history_entry("pending_review", SetupStatus.PENDING)

        self.assertEqual(entry["old_status"], "pending_review")
        self.assertEqual(entry["new_status"], "pending")
        self.assertEqual(entry["changed_by"], "pipeline")
        self.assertIsNone(entry["notes"])
        # Timestamp is now a native datetime object
        self.assertIsInstance(entry["timestamp"], datetime)

        with self.assertRaises(ValueError):
            build_status_history_entry("pending_review", "not-a-status")


if __name__ == "__main__":
    unittest.main()
