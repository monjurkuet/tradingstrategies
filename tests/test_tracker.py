from trading_tracker.models import Signal, SignalStatus
from trading_tracker.report import render_markdown_report
from trading_tracker.store import TrackerStore


def test_store_roundtrip(tmp_path):
    store = TrackerStore(tmp_path / "tracker.db")
    store.init_db()
    signal = store.add_signal(
        Signal(
            symbol="NEARUSDT",
            direction="long",
            timeframe="4h",
            entry=1.46,
            stop=1.027,
            targets=[1.495, 1.606],
            source="Telegram topic 12",
            notes="breakout structure",
        )
    )
    assert signal.id == 1
    fetched = store.get(1)
    assert fetched is not None
    assert fetched.normalized_symbol() == "NEARUSDT"
    assert fetched.status == SignalStatus.WATCHLIST


def test_render_report_contains_summary(tmp_path):
    store = TrackerStore(tmp_path / "tracker.db")
    store.init_db()
    store.add_signal(
        Signal(symbol="NEARUSDT", direction="long", timeframe="4h", targets=[1.495], source="topic")
    )
    report = render_markdown_report(store.list_signals())
    assert "Trading Tracker Report" in report
    assert "NEARUSDT" in report
    assert "Total signals: 1" in report
