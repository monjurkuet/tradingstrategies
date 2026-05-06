from __future__ import annotations

from pathlib import Path


from eval_runtime import resolve_eval_root, resolve_videos_per_channel


DEFAULT_ROOT = Path("output/latest20x2_eval")


def test_resolve_eval_root_uses_default_when_no_override() -> None:
    root = resolve_eval_root(default_root=DEFAULT_ROOT, env={})

    assert root == DEFAULT_ROOT


def test_resolve_eval_root_prefers_explicit_root_over_env() -> None:
    root = resolve_eval_root(
        explicit_root="output/latest30x2_eval",
        default_root=DEFAULT_ROOT,
        env={"TRADEEXTRACT_EVAL_ROOT": "output/from-env"},
    )

    assert root == Path("output/latest30x2_eval")


def test_resolve_eval_root_uses_env_when_present() -> None:
    root = resolve_eval_root(
        default_root=DEFAULT_ROOT,
        env={"TRADEEXTRACT_EVAL_ROOT": "output/from-env"},
    )

    assert root == Path("output/from-env")


def test_resolve_videos_per_channel_uses_config_by_default() -> None:
    config = {"fetch": {"videos_per_channel": 30}}

    videos_per_channel = resolve_videos_per_channel(config, env={})

    assert videos_per_channel == 30


def test_resolve_videos_per_channel_prefers_explicit_override() -> None:
    config = {"fetch": {"videos_per_channel": 20}}

    videos_per_channel = resolve_videos_per_channel(
        config,
        explicit_videos_per_channel=40,
        env={"TRADEEXTRACT_EVAL_VIDEOS_PER_CHANNEL": "25"},
    )

    assert videos_per_channel == 40


def test_resolve_videos_per_channel_uses_env_override() -> None:
    config = {"fetch": {"videos_per_channel": 20}}

    videos_per_channel = resolve_videos_per_channel(
        config,
        env={"TRADEEXTRACT_EVAL_VIDEOS_PER_CHANNEL": "35"},
    )

    assert videos_per_channel == 35


def test_resolve_videos_per_channel_falls_back_to_20() -> None:
    videos_per_channel = resolve_videos_per_channel({}, env={})

    assert videos_per_channel == 20
