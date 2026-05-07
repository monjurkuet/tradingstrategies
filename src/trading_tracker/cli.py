from __future__ import annotations

import argparse
from pathlib import Path
from typing import Sequence

from .ingest import load_signals_from_json
from .models import Signal, SignalStatus
from .report import export_report
from .store import TrackerStore

DEFAULT_DB = Path("trading_tracker.sqlite3")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="trading-tracker", description="Trading signal tracker")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="SQLite database path")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="Create the database schema")

    add = sub.add_parser("add-signal", help="Add a new signal")
    add.add_argument("--symbol", required=True)
    add.add_argument("--direction", required=True, choices=["long", "short"])
    add.add_argument("--timeframe", required=True)
    add.add_argument("--entry", type=float)
    add.add_argument("--stop", type=float)
    add.add_argument("--targets", default="", help="Comma-separated targets")
    add.add_argument("--source", default="manual")
    add.add_argument("--notes", default="")
    add.add_argument("--status", default="watchlist", choices=[s.value for s in SignalStatus])

    list_cmd = sub.add_parser("list-signals", help="List tracked signals")
    list_cmd.add_argument("--status", choices=[s.value for s in SignalStatus])

    update = sub.add_parser("set-status", help="Update signal status")
    update.add_argument("signal_id", type=int)
    update.add_argument("status", choices=[s.value for s in SignalStatus])

    show = sub.add_parser("show-signal", help="Show a single signal")
    show.add_argument("signal_id", type=int)

    sub.add_parser("export-report", help="Render a markdown report")

    imp = sub.add_parser("import-json", help="Import signals from JSON")
    imp.add_argument("path")

    return parser


def print_signal(signal: Signal) -> None:
    print(f"#{signal.id} {signal.normalized_symbol()} {signal.direction} {signal.timeframe} [{signal.status.value}]")
    print(f"  entry={signal.entry if signal.entry is not None else 'n/a'} stop={signal.stop if signal.stop is not None else 'n/a'} targets={signal.target_text() or 'n/a'}")
    if signal.notes:
        print(f"  notes={signal.notes}")
    print(f"  source={signal.source}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    store = TrackerStore(args.db)

    if args.command == "init-db":
        store.init_db()
        print(f"Initialized {args.db}")
        return 0

    if args.command == "add-signal":
        targets = [float(x) for x in args.targets.split(",") if x.strip()]
        signal = Signal(
            symbol=args.symbol,
            direction=args.direction,
            timeframe=args.timeframe,
            entry=args.entry,
            stop=args.stop,
            targets=targets,
            source=args.source,
            notes=args.notes,
            status=SignalStatus(args.status),
        )
        signal = store.add_signal(signal)
        print_signal(signal)
        return 0

    if args.command == "list-signals":
        status = SignalStatus(args.status) if args.status else None
        signals = store.list_signals(status=status)
        for signal in signals:
            print_signal(signal)
        if not signals:
            print("No signals found.")
        return 0

    if args.command == "set-status":
        store.update_status(args.signal_id, SignalStatus(args.status))
        signal = store.get(args.signal_id)
        if signal:
            print_signal(signal)
        return 0

    if args.command == "show-signal":
        signal = store.get(args.signal_id)
        if not signal:
            raise SystemExit(f"Signal {args.signal_id} not found")
        print_signal(signal)
        return 0

    if args.command == "export-report":
        print(export_report(store))
        return 0

    if args.command == "import-json":
        signals = load_signals_from_json(args.path)
        count = store.import_signals(signals)
        print(f"Imported {count} signals")
        return 0

    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
