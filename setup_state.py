"""Canonical trade setup lifecycle state helpers."""

from __future__ import annotations

from datetime import datetime
from enum import Enum


class SetupStatus(str, Enum):
    PENDING_REVIEW = "pending_review"
    PENDING = "pending"
    TRIGGERED = "triggered"
    ACTIVE = "active"
    HIT_TP = "hit_tp"
    HIT_SL = "hit_sl"
    INVALIDATED = "invalidated"
    EXPIRED = "expired"
    SKIPPED = "skipped"


ALLOWED_STATUS_TRANSITIONS: dict[SetupStatus, frozenset[SetupStatus]] = {
    SetupStatus.PENDING_REVIEW: frozenset(
        {
            SetupStatus.PENDING,
            SetupStatus.SKIPPED,
            SetupStatus.EXPIRED,
        }
    ),
    SetupStatus.PENDING: frozenset(
        {
            SetupStatus.TRIGGERED,
            SetupStatus.ACTIVE,
            SetupStatus.INVALIDATED,
            SetupStatus.EXPIRED,
            SetupStatus.SKIPPED,
        }
    ),
    SetupStatus.TRIGGERED: frozenset(
        {
            SetupStatus.ACTIVE,
            SetupStatus.INVALIDATED,
            SetupStatus.EXPIRED,
            SetupStatus.HIT_TP,
            SetupStatus.HIT_SL,
        }
    ),
    SetupStatus.ACTIVE: frozenset(
        {
            SetupStatus.HIT_TP,
            SetupStatus.HIT_SL,
            SetupStatus.INVALIDATED,
            SetupStatus.EXPIRED,
        }
    ),
    SetupStatus.HIT_TP: frozenset(),
    SetupStatus.HIT_SL: frozenset(),
    SetupStatus.INVALIDATED: frozenset(),
    SetupStatus.EXPIRED: frozenset(),
    SetupStatus.SKIPPED: frozenset(),
}

ENGINE_OWNED_STATUSES: frozenset[SetupStatus] = frozenset(
    {
        SetupStatus.TRIGGERED,
        SetupStatus.ACTIVE,
        SetupStatus.HIT_TP,
        SetupStatus.HIT_SL,
        SetupStatus.INVALIDATED,
        SetupStatus.EXPIRED,
    }
)

REVIEW_ACCEPT_SOURCE_STATUSES: frozenset[SetupStatus] = frozenset(
    {
        SetupStatus.PENDING_REVIEW,
        SetupStatus.PENDING,
    }
)

REVIEW_SKIP_SOURCE_STATUSES: frozenset[SetupStatus] = frozenset(
    {
        SetupStatus.PENDING_REVIEW,
        SetupStatus.PENDING,
        SetupStatus.SKIPPED,
    }
)


def _coerce_status(status: SetupStatus | str) -> SetupStatus:
    if isinstance(status, SetupStatus):
        return status
    return SetupStatus(status)


def is_engine_owned_status(status: SetupStatus | str) -> bool:
    try:
        return _coerce_status(status) in ENGINE_OWNED_STATUSES
    except ValueError:
        return False


def can_transition(old_status: SetupStatus | str, new_status: SetupStatus | str) -> bool:
    try:
        current = _coerce_status(old_status)
        target = _coerce_status(new_status)
    except ValueError:
        return False

    if current == target:
        return True
    return target in ALLOWED_STATUS_TRANSITIONS[current]


def transition_on_review_accept(status: SetupStatus | str) -> SetupStatus:
    """Normalize an accepted review outcome to the engine-visible pending state."""
    current = _coerce_status(status)
    if current not in REVIEW_ACCEPT_SOURCE_STATUSES:
        raise ValueError(f"Cannot accept review outcome from status {current.value!r}")
    return SetupStatus.PENDING


def transition_on_review_skip(status: SetupStatus | str) -> SetupStatus:
    """Normalize a non-actionable review outcome to the shared skipped state."""
    current = _coerce_status(status)
    if current not in REVIEW_SKIP_SOURCE_STATUSES:
        raise ValueError(f"Cannot mark review outcome as skipped from status {current.value!r}")
    return SetupStatus.SKIPPED


def transition_on_review_rejection(status: SetupStatus | str) -> SetupStatus:
    """Collapse a rejected review outcome into the shared skipped lifecycle state."""
    return transition_on_review_skip(status)


def transition_on_review_unavailable(status: SetupStatus | str) -> SetupStatus:
    """Collapse an unavailable/failed review outcome into the shared skipped state."""
    return transition_on_review_skip(status)


def build_status_history_entry(
    old_status: SetupStatus | str,
    new_status: SetupStatus | str,
    *,
    changed_by: str = "pipeline",
    notes: str | None = None,
    timestamp: datetime | None = None,
) -> dict[str, str | None]:
    current = _coerce_status(old_status)
    target = _coerce_status(new_status)
    when = (timestamp or datetime.utcnow()).isoformat()

    return {
        "timestamp": when,
        "old_status": current.value,
        "new_status": target.value,
        "changed_by": changed_by,
        "notes": notes,
    }


__all__ = [
    "ALLOWED_STATUS_TRANSITIONS",
    "ENGINE_OWNED_STATUSES",
    "REVIEW_ACCEPT_SOURCE_STATUSES",
    "REVIEW_SKIP_SOURCE_STATUSES",
    "SetupStatus",
    "build_status_history_entry",
    "can_transition",
    "is_engine_owned_status",
    "transition_on_review_accept",
    "transition_on_review_rejection",
    "transition_on_review_skip",
    "transition_on_review_unavailable",
]
