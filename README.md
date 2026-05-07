# Trading Strategies Tracker

A lightweight trading signal tracking codebase for Telegram-based trade tracking, notes, and signal lifecycle management.

## What it does
- stores trade ideas and signals in SQLite
- tracks status: watchlist, active, invalidated, closed
- records price levels, timeframes, and notes
- exports markdown reports for Telegram or Hermes delivery
- imports signals from JSON for automation workflows

## Design goals
- stdlib-first
- easy to run inside Hermes
- simple CLI
- clear data model

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m trading_tracker init-db
python -m trading_tracker add-signal   --symbol NEARUSDT   --direction long   --timeframe 4h   --entry 1.460   --stop 1.027   --targets 1.495,1.606   --source "Telegram topic 12"
python -m trading_tracker list-signals
python -m trading_tracker export-report
```

## Repo layout

- `src/trading_tracker/` — package code
- `tests/` — unit tests
- `examples/` — sample imports and payloads

## Hermes compatibility

This repo is intentionally simple for Hermes to work with:
- deterministic CLI commands
- JSON/Markdown input and output
- no hard dependency on browser or GUI tooling
- easy to script from Telegram or cron jobs

If you want, I can also wire this into a GitHub Actions workflow or a Telegram ingestion service next.
