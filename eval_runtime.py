from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

DEFAULT_EVAL_ROOT = Path("output/latest20x2_eval")
DEFAULT_VIDEOS_PER_CHANNEL = 20


def resolve_eval_root(
    explicit_root: str | Path | None = None,
    *,
    default_root: str | Path = DEFAULT_EVAL_ROOT,
    env: Mapping[str, str] | None = None,
) -> Path:
    runtime_env = env if env is not None else os.environ
    raw_root = (
        explicit_root or runtime_env.get("TRADEEXTRACT_EVAL_ROOT") or default_root
    )
    return Path(raw_root)


def resolve_videos_per_channel(
    config: dict,
    explicit_videos_per_channel: int | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    if explicit_videos_per_channel is not None:
        return int(explicit_videos_per_channel)

    runtime_env = env if env is not None else os.environ
    env_value = runtime_env.get("TRADEEXTRACT_EVAL_VIDEOS_PER_CHANNEL")
    if env_value:
        return int(env_value)

    fetch = config.get("fetch", {}) if isinstance(config.get("fetch"), dict) else {}
    configured = fetch.get("videos_per_channel", DEFAULT_VIDEOS_PER_CHANNEL)
    return int(configured or DEFAULT_VIDEOS_PER_CHANNEL)
