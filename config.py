"""
Shared runtime configuration loading for the trade extraction pipeline.
"""

from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import dotenv_values

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = ROOT_DIR / "pipeline.yaml"


class ConfigError(ValueError):
    """Raised when runtime configuration is invalid."""


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    resolved_path = (
        Path(config_path).expanduser().resolve() if config_path else DEFAULT_CONFIG_PATH
    )
    if not resolved_path.exists():
        raise ConfigError(f"Config file not found: {resolved_path}")

    with resolved_path.open() as handle:
        raw_config = yaml.safe_load(handle) or {}

    if not isinstance(raw_config, dict):
        raise ConfigError(
            f"Config file must contain a top-level mapping: {resolved_path}"
        )

    config = copy.deepcopy(raw_config)
    env = _load_env(resolved_path.parent)
    _apply_env_overrides(config, env)
    _normalize_config(config)
    validate_config(config)
    return config


def validate_config(config: dict[str, Any]) -> None:
    missing: list[str] = []

    required_values = [
        ("api.youtube_base_url", _nested_get(config, "api", "youtube_base_url")),
        (
            "YT_PIPELINE_API_KEY or YT_PIPELINE_API",
            _nested_get(config, "api", "api_key"),
        ),
        ("llm.extractor.base_url", _nested_get(config, "llm", "extractor", "base_url")),
        ("llm.extractor.model", _nested_get(config, "llm", "extractor", "model")),
        ("storage.mongodb_url", _nested_get(config, "storage", "mongodb_url")),
        ("storage.database", _nested_get(config, "storage", "database")),
        ("storage.collection", _nested_get(config, "storage", "collection")),
    ]

    for label, value in required_values:
        if _is_missing(value):
            missing.append(label)

    channels = config.get("channels")
    if not isinstance(channels, list) or not channels:
        missing.append("channels")

    if missing:
        raise ConfigError(f"Missing required configuration: {', '.join(missing)}")


def get_redacted_config(config: dict[str, Any]) -> dict[str, Any]:
    channels = (
        config.get("channels") if isinstance(config.get("channels"), list) else []
    )
    llm = config.get("llm") if isinstance(config.get("llm"), dict) else {}

    def redacted_role(role_name: str) -> dict[str, Any]:
        role = llm.get(role_name) if isinstance(llm.get(role_name), dict) else {}
        return {
            "base_url": role.get("base_url"),
            "model": role.get("model"),
            "api_key": _secret_status(role.get("api_key")),
        }

    return {
        "api": {
            "youtube_base_url": _nested_get(config, "api", "youtube_base_url"),
            "timeout_seconds": _nested_get(config, "api", "timeout_seconds"),
            "api_key": _secret_status(_nested_get(config, "api", "api_key")),
        },
        "llm": {
            "extractor": redacted_role("extractor"),
            "judge": redacted_role("judge"),
            "refiner": redacted_role("refiner"),
            "arbiter": redacted_role("arbiter"),
        },
        "storage": {
            "mongodb_url": _secret_status(
                _nested_get(config, "storage", "mongodb_url")
            ),
            "database": _nested_get(config, "storage", "database"),
            "collection": _nested_get(config, "storage", "collection"),
            "setup_expiry_days": _nested_get(config, "storage", "setup_expiry_days"),
        },
        "fetch": {
            "videos_per_channel": _nested_get(config, "fetch", "videos_per_channel"),
        },
        "channels": {
            "count": len(channels),
            "handles": [
                channel.get("handle") or channel.get("title")
                for channel in channels
                if isinstance(channel, dict)
            ],
        },
        "extraction": {
            "strategy": _nested_get(config, "extraction", "strategy"),
            "min_confidence": _nested_get(config, "extraction", "min_confidence"),
            "require_entry": _nested_get(config, "extraction", "require_entry"),
            "require_condition": _nested_get(config, "extraction", "require_condition"),
            "max_setups_per_video": _nested_get(
                config, "extraction", "max_setups_per_video"
            ),
        },
        "review": {
            "enabled": _nested_get(config, "review", "enabled"),
            "evidence_window_chars": _nested_get(
                config, "review", "evidence_window_chars"
            ),
            "setup_accept_threshold": _nested_get(
                config, "review", "setup_accept_threshold"
            ),
            "setup_reject_threshold": _nested_get(
                config, "review", "setup_reject_threshold"
            ),
        },
        "quality": {
            "require_known_asset": _nested_get(
                config, "quality", "require_known_asset"
            ),
        },
        "market_filter": {
            "enabled": _nested_get(config, "market_filter", "enabled"),
            "base_url": _nested_get(config, "market_filter", "base_url"),
            "request_timeout": _nested_get(config, "market_filter", "request_timeout"),
            "fail_mode": _nested_get(config, "market_filter", "fail_mode"),
            "default_history_timeframe": _nested_get(
                config, "market_filter", "default_history_timeframe"
            ),
            "max_history_points": _nested_get(
                config, "market_filter", "max_history_points"
            ),
            "entry_slippage_tolerance_pct": _nested_get(
                config, "market_filter", "entry_slippage_tolerance_pct"
            ),
            "stale_entry_distance_pct": _nested_get(
                config, "market_filter", "stale_entry_distance_pct"
            ),
            "use_explicit_expiry": _nested_get(
                config, "market_filter", "use_explicit_expiry"
            ),
            "expire_if_target_hit": _nested_get(
                config, "market_filter", "expire_if_target_hit"
            ),
            "expire_if_stop_hit": _nested_get(
                config, "market_filter", "expire_if_stop_hit"
            ),
            "allow_conditional_setups_after_entry_miss": _nested_get(
                config, "market_filter", "allow_conditional_setups_after_entry_miss"
            ),
        },
        "focus": {
            "trade_tickers": _nested_get(config, "focus", "trade_tickers"),
        },
        "output": {
            "export_json": _nested_get(config, "output", "export_json"),
            "log_level": _nested_get(config, "output", "log_level"),
        },
        "binance": {
            "enabled": _nested_get(config, "binance", "enabled"),
            "api_key": _secret_status(_nested_get(config, "binance", "api_key")),
            "secret": _secret_status(_nested_get(config, "binance", "secret")),
            "spot_base_url": _nested_get(config, "binance", "spot_base_url"),
            "futures_base_url": _nested_get(config, "binance", "futures_base_url"),
        },
    }


def format_redacted_config(config: dict[str, Any]) -> str:
    return json.dumps(get_redacted_config(config), indent=2, sort_keys=True)


def normalize_youtube_base_url(base_url: str | None) -> str:
    return _normalize_base_url(base_url, "/api/v1")


def normalize_llm_base_url(base_url: str | None) -> str:
    return _normalize_base_url(base_url, "/v1")


def _load_env(base_dir: Path) -> dict[str, str]:
    dotenv_path = base_dir / ".env"
    file_env = {
        key: value
        for key, value in dotenv_values(dotenv_path).items()
        if value is not None
    }
    return {**file_env, **os.environ}


def _apply_env_overrides(config: dict[str, Any], env: dict[str, str]) -> None:
    api = _ensure_section(config, "api")
    llm = _ensure_section(config, "llm")
    storage = _ensure_section(config, "storage")
    binance = _ensure_section(config, "binance")

    youtube_api_key = _first_non_empty(env, "YT_PIPELINE_API_KEY", "YT_PIPELINE_API")
    if youtube_api_key:
        api["api_key"] = youtube_api_key

    llm_api_key = _first_non_empty(env, "OPENAI_API_KEY")
    if not llm_api_key:
        legacy_openai_key = _first_non_empty(env, "OPENAI_API_LEY")
        if legacy_openai_key:
            logger.warning("OPENAI_API_LEY is deprecated; rename it to OPENAI_API_KEY.")
            llm_api_key = legacy_openai_key
    if llm_api_key:
        llm["api_key"] = llm_api_key

    env_overrides = [
        ("YT_PIPELINE_BASE_URL", api, "youtube_base_url"),
        ("LLM_BASE_URL", llm, "base_url"),
        ("LLM_MODEL", llm, "model"),
        ("MONGODB_URL", storage, "mongodb_url"),
        ("MONGODB_DATABASE", storage, "database"),
        ("MONGODB_COLLECTION", storage, "collection"),
        ("BINANCE_DEMO_API_KEY", binance, "api_key"),
        ("BINANCE_DEMO_SECRET", binance, "secret"),
    ]

    for env_name, section, field_name in env_overrides:
        value = _first_non_empty(env, env_name)
        if value:
            section[field_name] = value

    role_prefixes = {
        "extractor": "LLM_EXTRACTOR",
        "judge": "LLM_JUDGE",
        "refiner": "LLM_REFINER",
        "arbiter": "LLM_ARBITER",
    }
    for role_name, env_prefix in role_prefixes.items():
        role_config = _ensure_section(llm, role_name)
        role_overrides = (
            (f"{env_prefix}_BASE_URL", "base_url"),
            (f"{env_prefix}_MODEL", "model"),
            (f"{env_prefix}_API_KEY", "api_key"),
        )
        for env_name, field_name in role_overrides:
            value = _first_non_empty(env, env_name)
            if value:
                role_config[field_name] = value


def _normalize_config(config: dict[str, Any]) -> None:
    api = _ensure_section(config, "api")
    llm = _ensure_section(config, "llm")

    api["youtube_base_url"] = normalize_youtube_base_url(api.get("youtube_base_url"))
    _normalize_llm_roles(llm)
    _normalize_review_config(config)
    _normalize_market_filter_config(config)
    _normalize_focus_config(config)
    _normalize_binance_config(config)


def _normalize_llm_roles(llm: dict[str, Any]) -> None:
    role_names = ("extractor", "judge", "refiner", "arbiter")
    shared_fields = {
        key: value
        for key, value in llm.items()
        if key not in role_names and not isinstance(value, dict)
    }

    extractor = llm.get("extractor")
    if not isinstance(extractor, dict):
        extractor = copy.deepcopy(shared_fields)
    else:
        extractor = {**shared_fields, **extractor}

    extractor["base_url"] = normalize_llm_base_url(extractor.get("base_url"))
    llm["extractor"] = extractor

    for role_name in ("judge", "refiner", "arbiter"):
        role = llm.get(role_name)
        if not isinstance(role, dict):
            role = copy.deepcopy(extractor)
        else:
            role = {**extractor, **role}
        role["base_url"] = normalize_llm_base_url(role.get("base_url"))
        llm[role_name] = role

    # Preserve legacy top-level values for older code paths and debugging output.
    llm["base_url"] = extractor.get("base_url", "")
    llm["model"] = extractor.get("model", "")
    llm["api_key"] = extractor.get("api_key")


def _normalize_review_config(config: dict[str, Any]) -> None:
    review = _ensure_section(config, "review")
    defaults = {
        "enabled": True,
        "judge_required_for_actionable": True,
        "max_refine_rounds": 1,
        "evidence_window_chars": 1200,
        "setup_accept_threshold": 0.85,
        "setup_reject_threshold": 0.65,
        "min_actionability_completeness": 0.75,
        "fail_mode": "non_actionable_on_review_failure",
        "video_reconciler_enabled": True,
    }
    for key, value in defaults.items():
        review.setdefault(key, value)


def _normalize_focus_config(config: dict[str, Any]) -> None:
    focus = _ensure_section(config, "focus")
    focus.setdefault("trade_tickers", ["BTC"])
    focus.setdefault(
        "ticker_aliases",
        {
            "BTC": ["BTC", "XBT", "BTCUSD", "XBTUSD", "BTCUSDT", "BITCOIN", "WBTC"],
        },
    )


def _normalize_market_filter_config(config: dict[str, Any]) -> None:
    market_filter = _ensure_section(config, "market_filter")
    defaults = {
        "enabled": True,
        "base_url": "https://blockchain.datasolved.org",
        "request_timeout": 15,
        "fail_mode": "warn_and_keep",
        "default_history_timeframe": "1h",
        "max_history_points": 500,
        "entry_slippage_tolerance_pct": 0.01,
        "stale_entry_distance_pct": 0.02,
        "use_explicit_expiry": True,
        "expire_if_target_hit": True,
        "expire_if_stop_hit": True,
        "allow_conditional_setups_after_entry_miss": True,
        "symbol_map": {
            "BTC": "BTC",
        },
    }
    for key, value in defaults.items():
        market_filter.setdefault(key, value)


def _normalize_binance_config(config: dict[str, Any]) -> None:
    binance = _ensure_section(config, "binance")
    defaults = {
        "enabled": True,
        "spot_base_url": "https://testnet.binance.vision",
        "futures_base_url": "https://testnet.binancefuture.com",
    }
    for key, value in defaults.items():
        binance.setdefault(key, value)


def _ensure_section(config: dict[str, Any], section_name: str) -> dict[str, Any]:
    section = config.get(section_name)
    if not isinstance(section, dict):
        section = {}
        config[section_name] = section
    return section


def _normalize_base_url(base_url: str | None, suffix: str) -> str:
    if not base_url:
        return ""

    normalized = str(base_url).rstrip("/")
    if normalized.endswith(suffix):
        normalized = normalized[: -len(suffix)]
    return normalized


def _nested_get(mapping: dict[str, Any], *path: str) -> Any:
    current: Any = mapping
    for part in path:
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _is_missing(value: Any) -> bool:
    return value is None or value == "" or value == []


def _first_non_empty(env: dict[str, str], *names: str) -> str | None:
    for name in names:
        value = env.get(name)
        if value is None:
            continue
        cleaned = value.strip()
        if cleaned:
            return cleaned
    return None


def _secret_status(value: Any) -> str:
    return "<set>" if value else "<missing>"
