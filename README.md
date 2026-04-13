# Trade Setup Extraction Pipeline

Reads YouTube trading analysis videos via an authenticated API, analyzes transcripts with an LLM, and extracts actionable trade setups into MongoDB for your trading engine.

## Architecture

```text
Authenticated YouTube API
    ↓
fetch_videos.py        -> latest videos + transcripts
    ↓
analyze_transcript.py  -> extractor LLM -> deterministic validation -> judge/refiner/arbiter review -> reconciler
    ↓
storage.py             -> MongoDB upsert with dedup + version history
    ↓
trade_setups_router.py -> FastAPI router for the trading engine
```

## Setup

1. Create `.env` from the example:
   ```bash
   cp .env.example .env
   ```
2. Fill in the required secrets:
   - `YT_PIPELINE_API_KEY` or legacy `YT_PIPELINE_API`
   - `OPENAI_API_KEY` for the shared LLM bearer token, or role-specific `LLM_*_API_KEY` values
3. Install dependencies with `uv`:
   ```bash
   uv sync
   ```
4. Review `pipeline.yaml` for non-secret defaults such as channels, model, MongoDB settings, and extraction strategy.

## Supported Environment Variables

- `YT_PIPELINE_API_KEY` - preferred YouTube API bearer token
- `YT_PIPELINE_API` - legacy YouTube API bearer token name, still supported
- `YT_PIPELINE_BASE_URL` - optional override for `api.youtube_base_url`
- `OPENAI_API_KEY` - optional LLM bearer token
- `LLM_BASE_URL` - optional shared override for all LLM roles
- `LLM_MODEL` - optional shared override for all LLM roles
- `LLM_EXTRACTOR_BASE_URL`, `LLM_EXTRACTOR_MODEL`, `LLM_EXTRACTOR_API_KEY`
- `LLM_JUDGE_BASE_URL`, `LLM_JUDGE_MODEL`, `LLM_JUDGE_API_KEY`
- `LLM_REFINER_BASE_URL`, `LLM_REFINER_MODEL`, `LLM_REFINER_API_KEY`
- `LLM_ARBITER_BASE_URL`, `LLM_ARBITER_MODEL`, `LLM_ARBITER_API_KEY`
- `MONGODB_URL` - optional override for `storage.mongodb_url`
- `MONGODB_DATABASE` - optional override for `storage.database`
- `MONGODB_COLLECTION` - optional override for `storage.collection`

Precedence is: shell environment > `.env` > `pipeline.yaml`.

## Extraction Behavior

- `extraction.strategy: single_call_first` tries one full-transcript LLM request first.
- `extraction.single_call_max_chars: 500000` is the cap for that first-pass request.
- If a transcript exceeds the cap or the single request fails to parse or complete, the pipeline falls back to the chunked extraction path.
- The extraction path is now multi-stage:
  - extractor LLM proposes raw setups
  - deterministic validation rejects structurally broken candidates
  - judge LLM scores every surviving setup against transcript evidence
  - refiner can repair fixable setups once
  - arbiter accepts or rejects revised setups
  - video reconciler drops duplicates and conflicting leftovers at the video level
- The current repo scope is Bitcoin-first:
  - only Bitcoin setups survive as standalone trade setups
  - other assets may appear in transcripts as macro or correlation context for Bitcoin
  - those other assets are not emitted as their own trade setups
- A setup is only actionable if `quality_gate_passed=true`.
- Review failures are fail-closed: the setup can still be stored for auditability, but it will not be actionable.
- Saved setups now include `quality_issues`, `extraction_context`, `judge_verdict`, `judge_score`, `judge_assessments`, `evidence_excerpt`, and `review_trace`.
- `quality.*` in `pipeline.yaml` controls zone-width checks, mixed-scale rejection, duplicate sensitivity, and optional historical price bounds for common tickers.
- `focus.*` in `pipeline.yaml` controls which trade tickers are in scope and how aliases such as `BTCUSD` are canonicalized.
- `review.*` in `pipeline.yaml` controls review enablement, evidence window size, accept/reject thresholds, refinement rounds, and video-level reconciliation.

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

## Notes

- YouTube API requests send `X-API-Key: <token>`.
- LLM requests send `Authorization: Bearer <token>` only when an LLM API key is configured.
- `run.py --check-config` shows each LLM role with secrets redacted.
- `run.py` expects `pipeline.yaml` and `.env` to live in this directory by default.
# tradingstrategies
