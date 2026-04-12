# Trade Setup Extraction Pipeline

Reads YouTube trading analysis videos via an authenticated API, analyzes transcripts with an LLM, and extracts actionable trade setups into MongoDB for your trading engine.

## Architecture

```text
Authenticated YouTube API
    ↓
fetch_videos.py        -> latest videos + transcripts
    ↓
analyze_transcript.py  -> OpenAI-compatible LLM extracts trade setups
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
   - `OPENAI_API_KEY` if your configured LLM endpoint requires auth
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
- `LLM_BASE_URL` - optional override for `llm.base_url`
- `LLM_MODEL` - optional override for `llm.model`
- `MONGODB_URL` - optional override for `storage.mongodb_url`
- `MONGODB_DATABASE` - optional override for `storage.database`
- `MONGODB_COLLECTION` - optional override for `storage.collection`

Precedence is: shell environment > `.env` > `pipeline.yaml`.

## Extraction Behavior

- `extraction.strategy: single_call_first` tries one full-transcript LLM request first.
- `extraction.single_call_max_chars: 500000` is the cap for that first-pass request.
- If a transcript exceeds the cap or the single request fails to parse or complete, the pipeline falls back to the chunked extraction path.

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
- `PATCH /api/v1/trade-setups/{id}/status`
- `GET /api/v1/trade-setups/export/json`
- `GET /api/v1/trade-setups/stats/summary`

## Notes

- YouTube API requests send `X-API-Key: <token>`.
- LLM requests send `Authorization: Bearer <token>` only when an LLM API key is configured.
- `run.py` expects `pipeline.yaml` and `.env` to live in this directory by default.
# tradingstrategies
