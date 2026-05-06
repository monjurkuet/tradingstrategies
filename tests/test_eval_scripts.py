from __future__ import annotations

import subprocess
import sys


def test_aggregate_reviews_runs_as_a_direct_script() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "output/latest20x2_eval/aggregate_reviews.py",
            "--root",
            "output/latest20x2_eval",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert '"report": "output/latest20x2_eval/review_report.md"' in result.stdout


def test_build_corpus_help_runs_as_a_direct_script() -> None:
    result = subprocess.run(
        [sys.executable, "output/latest20x2_eval/build_corpus.py", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "--videos-per-channel" in result.stdout


def test_analyze_one_video_runs_as_a_direct_script() -> None:
    result = subprocess.run(
        [sys.executable, "output/latest20x2_eval/analyze_one_video.py"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2, result.stderr
    assert "Usage: analyze_one_video.py <video_dir>" in result.stderr
