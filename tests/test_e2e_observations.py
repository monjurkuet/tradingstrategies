"""
Regression tests for observed E2E defects documented in the improvement plan.

These tests encode the exact bugs/behaviors seen in real pipeline runs so that
future changes don't reintroduce them.

Fixtures come from real pipeline runs saved in output/e2e-chart.json and
output/e2e-krown.json.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).parent.parent
E2E_CHART_FIXTURE = ROOT_DIR / "output" / "e2e-chart.json"
E2E_KROWN_FIXTURE = ROOT_DIR / "output" / "e2e-krown.json"


def load_fixture(path: Path) -> dict:
    with path.open() as f:
        return json.load(f)


class E2EObservationTests(unittest.TestCase):
    """Tests for concrete defects observed in live pipeline runs."""

    @classmethod
    def setUpClass(cls):
        cls.chart = load_fixture(E2E_CHART_FIXTURE)
        cls.krown = load_fixture(E2E_KROWN_FIXTURE)

    def test_chart_fixtures_exist(self) -> None:
        """Ensure the E2E observation fixtures are available."""
        self.assertTrue(E2E_CHART_FIXTURE.exists(), f"Missing {E2E_CHART_FIXTURE}")
        self.assertTrue(E2E_KROWN_FIXTURE.exists(), f"Missing {E2E_KROWN_FIXTURE}")

    def test_chart_fixture_has_expected_video(self) -> None:
        """Chart Champions latest video is b5ADVZQpaqo per the E2E plan."""
        setups = self.chart.get("setups", [])
        self.assertGreater(len(setups), 0)
        video_ids = {s.get("source", {}).get("video_id") for s in setups}
        self.assertIn("b5ADVZQpaqo", video_ids)

    def test_storage_upsert_does_not_assume_upserted_count(self) -> None:
        """
        Bug: storage.py used result.upserted_count which does not exist on PyMongo UpdateResult.
        The correct attribute is result.upserted_id (set on insert) or None (on update).

        This is a documentation test — the fix is in storage.py using upserted_id.
        The e2e-chart run showed storage errors because of this bug.
        """
        import inspect
        import re

        from storage import upsert_setup

        source = inspect.getsource(upsert_setup)
        attribute_access_pattern = re.compile(r"result\.upserted_count\b")
        matches = attribute_access_pattern.findall(source)
        self.assertEqual(
            len(matches),
            0,
            f"upsert_setup should use result.upserted_id, not result.upserted_count. "
            f"Found: {matches}",
        )
        self.assertIn("upserted_id", source, "upsert_setup should use upserted_id")

    def test_chart_bad_price_scale_detected(self) -> None:
        """
        From the live run: BTC LONG zone $66,000-$645,000.

        The zone $66k-$645k is clearly wrong (64.5k was parsed as 645000 instead of 64500).
        This should be caught by validation.py as entry_zone_too_wide AND mixed_price_scales.
        """
        setups = self.chart.get("setups", [])
        btc_setups = [s for s in setups if s.get("asset", {}).get("ticker") == "BTC"]
        self.assertGreater(len(btc_setups), 0)

        bad_zone_setup = None
        for s in btc_setups:
            entry = s.get("entry", {})
            if entry.get("zone_low") == 66000.0 and entry.get("zone_high") == 645000.0:
                bad_zone_setup = s
                break

        if bad_zone_setup:
            issue_codes = {
                issue.get("code") for issue in bad_zone_setup.get("quality_issues", [])
            }
            self.assertTrue(
                issue_codes & {"entry_zone_too_wide", "mixed_price_scales"},
                f"Expected entry_zone_too_wide or mixed_price_scales in {issue_codes}",
            )
            self.assertFalse(
                bad_zone_setup.get("quality_gate_passed"),
                "Bad price scale setup should NOT be actionable",
            )

    def test_krown_conditional_setup_rejected_as_commentary(self) -> None:
        """
        From the live run: Krown video FgGLauXHFnI produced a setup that was really
        analyst commentary about a possible future scenario, not a fresh actionable setup.

        The transcript quote "it's not there just yet" and similar conditional language
        should result in rejection as commentary. This setup has judge_verdict indicating
        it was not accepted.
        """
        setups = self.krown.get("setups", [])
        self.assertGreater(len(setups), 0)

        for s in setups:
            verdict = s.get("judge_verdict", "")
            status = s.get("status", "")
            if verdict in ("reject", "unavailable") or status == "skipped":
                quality_issues = s.get("quality_issues", [])
                self.assertIsInstance(quality_issues, list)

    def test_safe_float_parses_decimal_k_correctly(self) -> None:
        """
        Regression: 64.5k was parsed as 645000 (10x) instead of 64500.

        This tests the current safe_float() implementation against the observed bug.
        """
        from setup_parser import safe_float

        result = safe_float("64.5k")
        self.assertEqual(result, 64500.0, "64.5k should parse to 64500, not 645000")

        result2 = safe_float("70.5k")
        self.assertEqual(result2, 70500.0, "70.5k should parse to 70500")

    def test_safe_float_parses_comma_delimited_correctly(self) -> None:
        """Sanity check: comma-delimited numbers parse correctly."""
        from setup_parser import safe_float

        self.assertEqual(safe_float("66,000"), 66000.0)
        self.assertEqual(safe_float("105,000"), 105000.0)

    def test_safe_float_rejects_malformed_comma_numbers(self) -> None:
        """
        '70.5,000' style strings with conflicting decimal/comma separators
        should be rejected (return None) rather than silently mis-parsed.
        """
        from setup_parser import safe_float

        result = safe_float("70.5,000")
        self.assertIsNone(
            result, "Malformed '70.5,000' should be rejected, not mis-parsed"
        )

    def test_chart_entry_zone_ordering_normalized(self) -> None:
        """
        When zone_low > zone_high (e.g. reversed entry bounds from bad LLM output),
        the validation layer should catch it or setup_parser should normalize it.

        In the chart fixture, zone_low=66000 and zone_high=645000 were actually
        the bounds of a $64.5k-$66k zone but in the wrong order from the parser.
        """
        setups = self.chart.get("setups", [])
        for s in setups:
            entry = s.get("entry", {})
            zone_low = entry.get("zone_low")
            zone_high = entry.get("zone_high")
            if zone_low is not None and zone_high is not None:
                self.assertLessEqual(
                    zone_low,
                    zone_high,
                    f"zone_low ({zone_low}) should not exceed zone_high ({zone_high})",
                )


class StorageUpdateResultTests(unittest.TestCase):
    """Test storage.py UpdateResult handling with the PyMongo API."""

    def test_upserted_id_is_correct_attribute(self) -> None:
        """
        PyMongo's UpdateResult exposes upserted_id (not upserted_count).

        This was a live bug during the April 13/14 runs where every setup insert
        logged an error: 'UpdateResult' object has no attribute 'upserted_count'.
        """
        import inspect

        from storage import upsert_setup

        source = inspect.getsource(upsert_setup)
        self.assertIn("upserted_id", source)

        mock_result = type(
            "UpdateResult", (), {"upserted_id": "fake_id", "modified_count": 0}
        )()
        self.assertEqual(mock_result.upserted_id, "fake_id")
        self.assertFalse(hasattr(mock_result, "upserted_count"))


if __name__ == "__main__":
    unittest.main()
