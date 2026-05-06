# Trade Setup Extraction Pipeline

Reads YouTube trading analysis videos via an authenticated API, analyzes transcripts with an LLM, and extracts actionable trade setups into MongoDB for your trading engine.

## Architecture

```text
Authenticated YouTube API
    ↓
fetch_videos.py  →  latest videos + transcripts
    ↓
analyze_transcript.py  →  extractor LLM → validation → judge/refiner/arbiter review → reconciler
    ↓
storage.py  →  MongoDB upsert with dedup + version history
    ↓
trade_setups_router.py  →  FastAPI router for the trading engine
```

## Module Map

| Module | Purpose |
|---|---|
| `run.py` | Main pipeline orchestrator (CLI entry point) |
| `config.py` | YAML + env configuration loading with role-specific LLM overrides |
| `fetch_videos.py` | Phase 1 — fetch latest N videos per channel, retrieve transcripts |
| `analyze_transcript.py` | Phase 2 — send transcripts to LLM, extract structured setups |
| `validation.py` | Structural validation rules for extracted setups |
| `gating.py` | Requirement gating (quality gate pass/fail) |
| `prompts.py` | All LLM prompt templates |
| `llm_utils.py` | Shared LLM client and response parsing |
| `review_pipeline.py` | Multi-LLM review pipeline (judge → refiner → arbiter) |
| `review_service.py` | Single-setup review service |
| `review_contracts.py` | Response parsing for the review pipeline |
| `review_evidence.py` | Evidence matching and extraction for reviews |
| `review_reconcile.py` | Reconciliation and cap logic for reviews |
| `review_dataset.py` | Build stratified gold review sets from exports |
| `setup_parser.py` | Raw LLM JSON → TradeSetup model conversion |
| `setup_state.py` | Canonical lifecycle state helpers |
| `schema.py` | Pydantic models used throughout the pipeline |
| `asset_scope.py` | Ticker normalization and scope filtering |
| `market_filter.py` | Market-state filtering for stale/played-out setups |
| `dedup.py` | Deduplication logic for extracted setups |
| `storage.py` | Phase 4 — MongoDB storage, upsert, sync, queries |
| `storage_queries.py` | Canonical query builders for the storage layer |
| `trade_setups_router.py` | FastAPI router exposing setups to the trading engine |
| `eval_runtime.py` | Eval run root and video-count resolution helpers |

## Setup

1. Create `.env` from the example:
   ```bash
   cp .env.example .env
   ```
2. Fill in the required secrets:
   - `YT_PIPELINE_API_KEY` (or legacy `YT_PIPELINE_API`)
   - `OPENAI_API_KEY` for the shared LLM bearer token, or role-specific `LLM_*_API_KEY` values
3. Install dependencies with `uv`:
   ```bash
   uv sync
   ```
4. Review `pipeline.yaml` for non-secret defaults (channels, model, MongoDB, extraction strategy).

## Environment Variables

| Variable | Purpose |
|---|---|
| `YT_PIPELINE_API_KEY` | YouTube API bearer token (preferred) |
| `YT_PIPELINE_API` | Legacy YouTube API token (still supported) |
| `YT_PIPELINE_BASE_URL` | Optional override for `api.youtube_base_url` |
| `OPENAI_API_KEY` | Optional shared LLM bearer token |
| `LLM_BASE_URL` | Optional shared override for all LLM role base URLs |
| `LLM_MODEL` | Optional shared override for all LLM role models |
| `LLM_EXTRACTOR_BASE_URL` / `_MODEL` / `_API_KEY` | Extractor-specific overrides |
| `LLM_JUDGE_BASE_URL` / `_MODEL` / `_API_KEY` | Judge-specific overrides |
| `LLM_REFINER_BASE_URL` / `_MODEL` / `_API_KEY` | Refiner-specific overrides |
| `LLM_ARBITER_BASE_URL` / `_MODEL` / `_API_KEY` | Arbiter-specific overrides |
| `MONGODB_URL` | Optional override for `storage.mongodb_url` |
| `MONGODB_DATABASE` | Optional override for `storage.database` |
| `MONGODB_COLLECTION` | Optional override for `storage.collection` |

Precedence: shell environment → `.env` → `pipeline.yaml`.

## Running the Pipeline

Validate resolved config without making external calls:

```bash
uv run python run.py --check-config
```

Full run:

```bash
uv run python run.py
```

Dry run:

```bash
uv run python run.py --dry-run
```

One channel only:

```bash
uv run python run.py --channel ECKrown
```

Export results after the run:

```bash
uv run python run.py --export
```

Build a stratified gold review set from an export:

```bash
uv run python review_dataset.py --input output/trade_setups.json --output output/gold_review_set.json --sample-size 80
```

Verbose logging:

```bash
uv run python run.py --log-level DEBUG
```

## Testing

```bash
uv run pytest tests/ -q          # fast run
uv run pytest tests/ -v          # verbose
uv run pytest tests/ --cov=.     # with coverage
```

## Linting & Formatting

```bash
uv run ruff check .              # lint
uv run ruff format --check .     # check formatting
uv run ruff format .             # auto-format
```

## API Router Integration

Add the router to your FastAPI app:

```python
from trade_setups_router import router as trade_setups_router

app.include_router(trade_setups_router)
```

Useful endpoints:

- `GET /api/v1/trade-setups/?status=pending`
- `GET /api/v1/trade-setups/?quality_gate_passed=true`
- `PATCH /api/v1/trade-setups/{id}/status`
- `GET /api/v1/trade-setups/export/json`
- `GET /api/v1/trade-setups/stats/summary`

## Pipeline Configs

- `pipeline.yaml` — default production config
- `pipeline.e2e.yaml` — end-to-end smoke test config
- `pipeline.e2e.chart.yaml` — E2E chart-focused config
- `pipeline.e2e.krown.yaml` — E2E Krown-channel config
- `pipeline.audit.yaml` — audit/extraction quality review config
- `pipeline_test.yaml` — unit test config fixture

## Notes

- YouTube API requests send `X-API-Key: <token>`.
- LLM requests send `Authorization: Bearer ***` only when an LLM API key is configured.
- `run.py --check-config` shows each LLM role with secrets redacted.
- `run.py` expects `pipeline.yaml` and `.env` to live in this directory by default.
