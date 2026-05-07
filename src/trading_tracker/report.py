from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone

from .models import Signal, SignalStatus
from .store import TrackerStore


def render_markdown_report(signals: list[Signal]) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    counts = Counter(signal.status.value for signal in signals)
    lines = [
        f"# Trading Tracker Report",
        f"Generated: {now}",
        "",
        "## Summary",
        f"- Total signals: {len(signals)}",
        f"- Watchlist: {counts.get(SignalStatus.WATCHLIST.value, 0)}",
        f"- Active: {counts.get(SignalStatus.ACTIVE.value, 0)}",
        f"- Invalidated: {counts.get(SignalStatus.INVALIDATED.value, 0)}",
        f"- Closed: {counts.get(SignalStatus.CLOSED.value, 0)}",
        "",
        "## Signals",
    ]
    if not signals:
        lines.append("- No signals stored yet.")
        return "\n".join(lines)

    for signal in signals:
        lines.extend([
            f"### {signal.normalized_symbol()} ({signal.timeframe}, {signal.direction})",
            f"- Status: {signal.status.value}",
            f"- Entry: {signal.entry if signal.entry is not None else 'n/a'}",
            f"- Stop: {signal.stop if signal.stop is not None else 'n/a'}",
            f"- Targets: {signal.target_text() or 'n/a'}",
            f"- Source: {signal.source}",
        ])
        if signal.notes:
            lines.append(f"- Notes: {signal.notes}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def export_report(store: TrackerStore, status: SignalStatus | None = None) -> str:
    return render_markdown_report(store.list_signals(status=status))
