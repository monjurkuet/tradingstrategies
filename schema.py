"""
Trade setup schema — canonical models used throughout the pipeline.
Every extracted setup is validated against these before storage.
"""

from __future__ import annotations
from datetime import datetime
from enum import Enum
from typing import Any, Optional
import hashlib
from pydantic import BaseModel, Field, field_validator

from setup_state import SetupStatus


class AssetType(str, Enum):
    CRYPTO = "crypto"
    STOCK = "stock"
    FOREX = "forex"
    COMMODITY = "commodity"
    UNKNOWN = "unknown"


class Direction(str, Enum):
    LONG = "long"
    SHORT = "short"
    WATCH = "watch"  # Analyst is watching, no clear direction yet


class Timeframe(str, Enum):
    SCALP = "scalp"  # Minutes
    INTRADAY = "intraday"  # Hours, same day
    SWING = "swing"  # Days to weeks
    POSITION = "position"  # Weeks to months
    UNKNOWN = "unknown"


class EntryType(str, Enum):
    LIMIT = "limit"  # Buy/sell at exact price
    MARKET = "market"  # Buy/sell immediately at market
    BREAKOUT = "breakout"  # Enter when price breaks a level
    RETEST = "retest"  # Enter on a pullback to a broken level
    UNKNOWN = "unknown"


class StopType(str, Enum):
    HARD = "hard"  # Exact price level
    MENTAL = "mental"  # Analyst will watch manually
    TRAILING = "trailing"  # Moves with price
    UNKNOWN = "unknown"


class AssetInfo(BaseModel):
    ticker: str
    asset_type: AssetType = AssetType.UNKNOWN
    full_name: Optional[str] = None


class PriceEntry(BaseModel):
    price: Optional[float] = None  # Single exact price
    zone_low: Optional[float] = None  # Entry zone bottom
    zone_high: Optional[float] = None  # Entry zone top
    entry_type: EntryType = EntryType.UNKNOWN
    notes: Optional[str] = None


class TakeProfit(BaseModel):
    price: float
    label: str = "TP1"  # TP1, TP2, TP3, etc.
    partial_exit_pct: Optional[float] = None  # e.g. exit 50% at TP1


class StopLoss(BaseModel):
    price: Optional[float] = None
    stop_type: StopType = StopType.UNKNOWN
    notes: Optional[str] = None


class SourceInfo(BaseModel):
    video_id: str
    video_title: str
    channel_id: str
    channel_title: str
    published_at: Optional[datetime] = None
    video_url: str


class StatusHistoryEntry(BaseModel):
    timestamp: datetime
    old_status: SetupStatus
    new_status: SetupStatus
    changed_by: str = "pipeline"  # "pipeline", "engine", "human"
    notes: Optional[str] = None


class QualityIssue(BaseModel):
    code: str
    message: str


class ReviewVerdict(str, Enum):
    ACCEPT = "accept"
    REVISE = "revise"
    REJECT = "reject"
    UNAVAILABLE = "unavailable"
    CONDITIONAL_ACCEPT = "conditional_accept"  # Valid conditional setup for monitoring


class ReviewAssessment(BaseModel):
    criterion: str
    score: float = Field(default=0.0, ge=0.0, le=1.0)
    rationale: str = ""


class ReviewTraceEntry(BaseModel):
    stage: str
    model: str = ""
    verdict: ReviewVerdict = ReviewVerdict.UNAVAILABLE
    overall_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    summary: str = ""
    issue_codes: list[str] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)


class ExtractionContext(BaseModel):
    extraction_path: str = ""
    raw_setup_count: int = 0
    setup_count_after_cap: int = 0
    cap_triggered: bool = False
    merge_attempted: bool = False


class ExtractionMetrics(BaseModel):
    extraction_path: str = ""
    raw_setup_count: int = 0
    setup_count_after_cap: int = 0
    final_setup_count: int = 0
    actionable_setup_count: int = 0
    skipped_setup_count: int = 0
    deduplicated_setup_count: int = 0
    validation_issue_count: int = 0
    cap_triggered: bool = False
    merge_attempted: bool = False
    judge_called_count: int = 0
    judge_accept_count: int = 0  # Includes both accept and conditional_accept
    judge_reject_count: int = 0
    judge_revise_count: int = 0
    refine_called_count: int = 0
    arbiter_called_count: int = 0
    video_reconciler_drop_count: int = 0
    review_failure_count: int = 0


class TradeSetup(BaseModel):
    """
    Canonical trade setup model.
    setup_id is deterministic — same video + same setup = same ID.
    This guarantees safe re-runs and upserts.
    """

    setup_id: str = Field(default="")

    source: SourceInfo

    asset: AssetInfo
    direction: Direction
    timeframe: Timeframe = Timeframe.UNKNOWN

    # Setup type distinguishes immediate-actionable from conditional-monitoring
    setup_type: str = Field(default="immediate")  # "immediate" or "conditional"

    entry: PriceEntry
    targets: list[TakeProfit] = Field(default_factory=list)
    stop_loss: StopLoss = Field(default_factory=StopLoss)

    trigger_conditions: list[str] = Field(default_factory=list)
    validation_conditions: list[str] = Field(default_factory=list)
    invalidation_conditions: list[str] = Field(default_factory=list)

    # Context
    raw_quote: str = ""  # Exact transcript sentence that sourced this
    analyst_notes: str = ""  # Any extra commentary from the analyst

    # Quality signals
    confidence: int = Field(default=3, ge=1, le=5)
    # 1 = very vague, 2 = incomplete, 3 = reasonable, 4 = clear, 5 = explicit with all fields
    quality_issues: list[QualityIssue] = Field(default_factory=list)
    extraction_context: ExtractionContext = Field(default_factory=ExtractionContext)
    quality_gate_passed: bool = False
    judge_verdict: ReviewVerdict = ReviewVerdict.UNAVAILABLE
    judge_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    judge_assessments: list[ReviewAssessment] = Field(default_factory=list)
    evidence_excerpt: str = ""
    review_trace: list[ReviewTraceEntry] = Field(default_factory=list)

    # Lifecycle
    status: SetupStatus = SetupStatus.PENDING_REVIEW
    status_history: list[StatusHistoryEntry] = Field(default_factory=list)

    # Timestamps
    extracted_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    expires_at: Optional[datetime] = None

    def model_post_init(self, __context):
        if not self.setup_id:
            self.setup_id = self._compute_id()

    def _compute_id(self) -> str:
        """Deterministic ID so re-running on same video never duplicates setups.

        Fingerprint includes:
        - video_id (source)
        - ticker (asset)
        - direction
        - timeframe
        - entry (price or zone midpoint)
        - stop_loss price
        - targets (sorted by price)
        - trigger_conditions (sorted)
        - validation_conditions (sorted)
        - invalidation_conditions (sorted)

        This ensures distinct setups from the same video get different IDs.
        """
        # Normalize entry: use price if available, otherwise zone midpoint
        if self.entry.price is not None:
            entry_normalized = self.entry.price
        elif self.entry.zone_low is not None and self.entry.zone_high is not None:
            entry_normalized = (self.entry.zone_low + self.entry.zone_high) / 2
        elif self.entry.zone_low is not None:
            entry_normalized = self.entry.zone_low
        else:
            entry_normalized = 0.0

        # Sort targets by price for deterministic ordering
        sorted_targets = sorted(self.targets, key=lambda t: t.price)
        targets_str = ",".join(f"{t.price}" for t in sorted_targets)

        # Sort conditions for deterministic ordering
        sorted_triggers = sorted(self.trigger_conditions)
        sorted_validations = sorted(self.validation_conditions)
        sorted_invalidations = sorted(self.invalidation_conditions)

        key = (
            f"{self.source.video_id}:"
            f"{self.asset.ticker}:"
            f"{self.direction.value}:"
            f"{self.timeframe.value}:"
            f"{entry_normalized}:"
            f"{self.stop_loss.price or 0}:"
            f"[{targets_str}]:"
            f"[{','.join(sorted_triggers)}]:"
            f"[{','.join(sorted_validations)}]:"
            f"[{','.join(sorted_invalidations)}]"
        )
        return hashlib.sha256(key.encode()).hexdigest()[:16]

    @field_validator("confidence")
    @classmethod
    def clamp_confidence(cls, v):
        return max(1, min(5, v))

    def is_actionable(
        self,
        min_confidence: int = 2,
        require_entry: bool = True,
        require_condition: bool = True,
    ) -> bool:
        """Returns True if this setup has enough info to be useful."""
        has_entry = self.entry.price is not None or (
            self.entry.zone_low is not None and self.entry.zone_high is not None
        )
        has_condition = (
            len(self.trigger_conditions) > 0 or len(self.invalidation_conditions) > 0
        )
        blocked_statuses = {
            SetupStatus.SKIPPED,
            SetupStatus.INVALIDATED,
            SetupStatus.EXPIRED,
            SetupStatus.HIT_TP,
            SetupStatus.HIT_SL,
        }
        conditional_setup = str(self.setup_type).lower() == "conditional"
        effective_require_entry = require_entry and not conditional_setup
        return (
            self.status not in blocked_statuses
            and self.direction != Direction.WATCH
            and (has_entry or not effective_require_entry)
            and (has_condition or not require_condition)
            and self.quality_gate_passed
            and self.confidence >= min_confidence
        )

    def to_engine_dict(self) -> dict:
        """Minimal dict the trading engine needs to monitor this setup."""
        return {
            "setup_id": self.setup_id,
            "ticker": self.asset.ticker,
            "direction": self.direction.value,
            "entry_price": self.entry.price,
            "entry_zone": [self.entry.zone_low, self.entry.zone_high],
            "targets": [{"price": t.price, "label": t.label} for t in self.targets],
            "stop_loss": self.stop_loss.price,
            "trigger_conditions": self.trigger_conditions,
            "validation_conditions": self.validation_conditions,
            "invalidation_conditions": self.invalidation_conditions,
            "quality_gate_passed": self.quality_gate_passed,
            "status": self.status.value,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "source_video": self.source.video_url,
        }


class ExtractionResult(BaseModel):
    """Wraps all setups from a single video analysis."""

    video_id: str
    video_title: str
    channel_title: str
    setups: list[TradeSetup] = Field(default_factory=list)
    extraction_notes: str = ""
    llm_model_used: str = ""
    processed_at: datetime = Field(default_factory=datetime.utcnow)
    transcript_length_chars: int = 0
    chunks_processed: int = 1
    metrics: ExtractionMetrics = Field(default_factory=ExtractionMetrics)
