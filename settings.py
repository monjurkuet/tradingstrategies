"""
Typed runtime configuration for the trade extraction pipeline.

This module provides Pydantic models for configuration sections,
replacing raw dict access with typed attributes.
"""

from __future__ import annotations

from pydantic import BaseModel, Field
from typing import Any


class APISettings(BaseModel):
    """API connection settings."""
    youtube_base_url: str = ""
    timeout_seconds: int = 30
    api_key: str | None = None


class LLMRoleSettings(BaseModel):
    """Settings for a single LLM role (extractor, judge, refiner, arbiter)."""
    base_url: str = ""
    model: str = ""
    api_key: str | None = None
    temperature: float = 0.1
    max_tokens: int = 4096
    request_timeout: int = 120


class LLMSettings(BaseModel):
    """LLM configuration with role-specific overrides."""
    base_url: str = ""
    model: str = ""
    api_key: str | None = None
    temperature: float = 0.1
    max_tokens: int = 4096
    request_timeout: int = 120
    extractor: LLMRoleSettings = Field(default_factory=LLMRoleSettings)
    judge: LLMRoleSettings = Field(default_factory=LLMRoleSettings)
    refiner: LLMRoleSettings = Field(default_factory=LLMRoleSettings)
    arbiter: LLMRoleSettings = Field(default_factory=LLMRoleSettings)


class ExtractionSettings(BaseModel):
    """Extraction pipeline settings."""
    strategy: str = "single_call_first"
    single_call_max_chars: int = 500000
    chunk_size_chars: int = 500000
    chunk_overlap_chars: int = 500
    min_confidence: int = 2
    require_entry: bool = True
    require_condition: bool = True
    max_setups_per_video: int = 20
    pathological_max_setups_per_video: int = 100


class QualitySettings(BaseModel):
    """Quality gate and validation settings."""
    max_zone_width_pct: float = 0.35
    max_level_ratio: float = 8.0
    dedup_entry_tolerance_pct: float = 0.01
    dedup_condition_token_overlap: float = 0.6
    require_known_asset: bool = True
    asset_price_bounds: dict[str, dict[str, float]] = Field(default_factory=dict)


class ReviewSettings(BaseModel):
    """Review pipeline settings."""
    enabled: bool = True
    judge_required_for_actionable: bool = True
    max_refine_rounds: int = 1
    evidence_window_chars: int = 1200
    setup_accept_threshold: float = 0.85
    setup_reject_threshold: float = 0.65
    min_actionability_completeness: float = 0.75
    fail_mode: str = "non_actionable_on_review_failure"
    video_reconciler_enabled: bool = True


class FocusSettings(BaseModel):
    """Focus/scope settings for tradeable assets."""
    trade_tickers: list[str] = Field(default_factory=lambda: ["BTC"])
    ticker_aliases: dict[str, list[str]] = Field(default_factory=lambda: {
        "BTC": ["BTC", "XBT", "BTCUSD", "XBTUSD", "BTCUSDT", "BITCOIN", "WBTC"],
    })


class FetchSettings(BaseModel):
    """Video fetching settings."""
    videos_per_channel: int = 5


class StorageSettings(BaseModel):
    """MongoDB storage settings."""
    mongodb_url: str | None = None
    database: str = "trading-signals"
    collection: str = "trade_setups"
    setup_expiry_days: int = 30


class OutputSettings(BaseModel):
    """Output settings."""
    export_json: bool = True
    export_path: str = "./output/trade_setups.json"
    log_level: str = "INFO"


class ChannelSettings(BaseModel):
    """YouTube channel configuration."""
    channel_id: str = ""
    handle: str = ""
    title: str = ""


class Settings(BaseModel):
    """Top-level typed configuration."""
    api: APISettings = Field(default_factory=APISettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    extraction: ExtractionSettings = Field(default_factory=ExtractionSettings)
    quality: QualitySettings = Field(default_factory=QualitySettings)
    review: ReviewSettings = Field(default_factory=ReviewSettings)
    focus: FocusSettings = Field(default_factory=FocusSettings)
    fetch: FetchSettings = Field(default_factory=FetchSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    output: OutputSettings = Field(default_factory=OutputSettings)
    channels: list[ChannelSettings] = Field(default_factory=list)


def load_settings(config: dict[str, Any]) -> Settings:
    """
    Convert a raw config dict into typed Settings.
    
    This is the preferred API for new code - use load_config() for
    legacy code that still expects raw dicts.
    """
    return Settings.model_validate(config)
