from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable

from .models import Signal, SignalStatus


class TrackerStore:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def init_db(self) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS signals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    entry REAL,
                    stop REAL,
                    targets TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'manual',
                    notes TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'watchlist',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_signals_symbol ON signals(symbol)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_signals_status ON signals(status)")
            conn.commit()

    def add_signal(self, signal: Signal) -> Signal:
        self.init_db()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO signals (
                    symbol, direction, timeframe, entry, stop, targets,
                    source, notes, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    signal.normalized_symbol(),
                    signal.direction.lower().strip(),
                    signal.timeframe.strip(),
                    signal.entry,
                    signal.stop,
                    signal.target_text(),
                    signal.source,
                    signal.notes,
                    signal.status.value,
                    signal.created_at,
                    signal.updated_at,
                ),
            )
            conn.commit()
            signal.id = cur.lastrowid
            signal.symbol = signal.normalized_symbol()
            return signal

    def list_signals(self, status: SignalStatus | None = None) -> list[Signal]:
        self.init_db()
        query = "SELECT * FROM signals"
        params: tuple = ()
        if status is not None:
            query += " WHERE status = ?"
            params = (status.value,)
        query += " ORDER BY id DESC"
        with self.connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [Signal.from_row(dict(row)) for row in rows]

    def update_status(self, signal_id: int, status: SignalStatus) -> None:
        self.init_db()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE signals
                SET status = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (status.value, signal_id),
            )
            conn.commit()

    def get(self, signal_id: int) -> Signal | None:
        self.init_db()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM signals WHERE id = ?", (signal_id,)).fetchone()
        return Signal.from_row(dict(row)) if row else None

    def import_signals(self, signals: Iterable[Signal]) -> int:
        count = 0
        for signal in signals:
            self.add_signal(signal)
            count += 1
        return count
