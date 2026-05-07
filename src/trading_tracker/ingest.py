from __future__ import annotations

import json
from pathlib import Path

from .models import Signal, SignalStatus


def load_signals_from_json(path: str | Path) -> list[Signal]:
    data = json.loads(Path(path).read_text())
    if isinstance(data, dict):
        items = data.get("signals", [])
    else:
        items = data
    signals: list[Signal] = []
    for item in items:
        signals.append(
            Signal(
                symbol=item["symbol"],
                direction=item["direction"],
                timeframe=item.get("timeframe", "4h"),
                entry=item.get("entry"),
                stop=item.get("stop"),
                targets=[float(x) for x in item.get("targets", [])],
                source=item.get("source", "import"),
                notes=item.get("notes", ""),
                status=SignalStatus(item.get("status", "watchlist")),
            )
        )
    return signals
