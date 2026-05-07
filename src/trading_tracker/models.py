from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum


class SignalStatus(StrEnum):
    WATCHLIST = "watchlist"
    ACTIVE = "active"
    INVALIDATED = "invalidated"
    CLOSED = "closed"


@dataclass(slots=True)
class Signal:
    symbol: str
    direction: str
    timeframe: str
    entry: float | None = None
    stop: float | None = None
    targets: list[float] = field(default_factory=list)
    source: str = "manual"
    notes: str = ""
    status: SignalStatus = SignalStatus.WATCHLIST
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    id: int | None = None

    def normalized_symbol(self) -> str:
        return self.symbol.upper().strip()

    def target_text(self) -> str:
        return ",".join(f"{target:.6g}" for target in self.targets)

    @classmethod
    def from_row(cls, row: dict) -> "Signal":
        targets = [float(x) for x in row["targets"].split(",") if x]
        return cls(
            id=row["id"],
            symbol=row["symbol"],
            direction=row["direction"],
            timeframe=row["timeframe"],
            entry=row["entry"],
            stop=row["stop"],
            targets=targets,
            source=row["source"],
            notes=row["notes"],
            status=SignalStatus(row["status"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
