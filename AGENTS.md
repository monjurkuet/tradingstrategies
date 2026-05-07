# Hermes-friendly repo instructions

This repository is a small, stdlib-first trading signal tracker.

## Conventions
- Keep changes deterministic and easy to review.
- Prefer standard library code unless a dependency is clearly justified.
- Maintain type hints and simple, testable functions.
- Use `python -m trading_tracker` for the CLI entrypoint.

## Common tasks
- Run tests: `python -m pytest`
- Format not enforced; keep code readable.
- Use SQLite for local state and JSON for import/export.

## Hermes compatibility goals
- CLI-first workflow
- Clear config file support
- Human-readable outputs for Telegram/Hermes delivery
- Small, composable modules
