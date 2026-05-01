# Tradeextract End-to-End Improvement Plan

> For Hermes: use the subagent-driven-development skill to execute this plan task-by-task. For code changes, follow TDD: write/update the failing test first, run it, implement the minimal fix, rerun the targeted test, then rerun the relevant broader suite.

Goal: turn the current pipeline from "real services run but 0 actionable and noisy storage failures" into a stable end-to-end system that can reliably process recent videos, classify non-trade commentary correctly, and store results without false errors.

Architecture: keep the current fetch -> extract -> validate/gate -> review -> reconcile -> store flow. Do not relax review standards to force actionables. Fix the observed defects at their true layer: transport/retrieval issues in fetch, price parsing issues in parser, commentary-vs-trade mistakes in extraction/gating, and false insert-error reporting in storage.

Tech stack: Python 3.11, uv, unittest, FastAPI, PyMongo, httpx, YAML config.

Observed evidence from real runs on 2026-04-13/14:
- ChartChampions latest video (`b5ADVZQpaqo`) completed end-to-end with real APIs/LLMs/storage, but produced 3 setups / 0 actionable / 3 skipped.
- Krown latest 2 videos run completed end-to-end with real APIs/LLMs/storage, but only 1/2 videos had transcripts available; output was 2 setups / 0 actionable / 2 skipped.
- Latest Krown video (`uO8Rp3zTPvo`) transcript fetch failed and on-demand transcription failed with YouTube preflight/sign-in confirmation.
- Storage logged errors for every setup: `'UpdateResult' object has no attribute 'upserted_count'`, but documents were still inserted into the isolated Mongo test collection.
- Extractor emitted at least one clearly bad parsed level: transcript phrase `64.5k` became `645000.0`, causing `entry_zone_too_wide` and `mixed_price_scales`.
- Review correctly rejected several extracted candidates as commentary/conditional outlook rather than active trade setups (examples: `Would I buy today? No.` and `it's not there just yet.`).

Non-goals:
- do not lower review thresholds just to increase actionable counts
- do not remove fail-closed behavior for review/storage
- do not broaden scope beyond BTC in this plan

---

## Phase A: lock the real E2E regression harness first

### Task A.1: codify the observed live regression cases

Objective: preserve the exact behaviors seen in the real runs so fixes can be verified against them.

Files:
- Create: `tests/fixtures/e2e_observations/chart_champions_latest.json`
- Create: `tests/fixtures/e2e_observations/krown_recent.json`
- Create: `tests/test_e2e_observations.py`

Steps:
1. Save reduced fixture docs from the two real exports with only the fields needed to reproduce parser/review/storage issues.
2. Add tests asserting the currently observed defects explicitly:
   - `64.5k`-style magnitude parsing bug is reproducible
   - commentary/disclaimer examples are non-actionable
   - storage upsert result handling must not assume `upserted_count`
3. Keep these fixtures small and deterministic.

Verification:
- `uv run python -m unittest tests.test_e2e_observations -v`

### Task A.2: create an isolated real-services smoke runner

Objective: make future end-to-end checks repeatable without polluting the main collection.

Files:
- Create: `scripts/run_e2e_smoke.py`
- Optionally create: `tests/fixtures/e2e.pipeline.yaml`

Required behavior:
- clone the base config into a temp config in the repo root so `.env` still loads
- override collection name to a timestamped scratch collection
- allow `--channel` and `--videos-per-channel`
- print final collection name, export path, and actionable count
- optionally probe for existing transcripts before picking a video so smoke tests do not fail just because the latest upload is unavailable

Verification:
- `uv run python scripts/run_e2e_smoke.py --channel ChartChampions --videos-per-channel 1`

---

## Phase B: fix the concrete correctness bugs seen in the live run

### Task B.1: fix storage false-error reporting for atomic upserts

Objective: stop reporting inserts as errors when using the real PyMongo `UpdateResult`.

Files:
- Modify: `storage.py`
- Modify: `tests/test_storage.py`
- Reuse: `tests/fakes.py`

Root cause to fix:
- `UpdateResult` exposes `upserted_id`, not `upserted_count`
- current code throws on the attribute access even though the insert already succeeded

Required behavior:
- insert detection uses `result.upserted_id is not None`
- no exception is raised on a normal insert path
- counts return `inserted` vs `updated` correctly on real-like result objects

Verification:
- `uv run python -m unittest tests.test_storage -v`
- rerun isolated E2E smoke and confirm storage errors drop to zero

### Task B.2: fix shorthand price parsing for decimal-k notation

Objective: parse values like `64.5k` as `64500`, not `645000`.

Files:
- Modify: `setup_parser.py`
- Modify: `tests/test_parsing.py`
- Modify if needed: `tests/test_analysis_flow.py`

Required regression tests:
- `64.5k` -> `64500.0`
- `70.5k` -> `70500.0`
- `70.5,000` or malformed comma/decimal variants are normalized safely or rejected explicitly
- mixed shorthand examples do not silently explode by 10x

Verification:
- `uv run python -m unittest tests.test_parsing tests.test_analysis_flow -v`

### Task B.3: skip commentary/disclaimer setups earlier, before expensive review calls

Objective: prevent obvious non-trades from reaching the judge model.

Files:
- Modify: `analyze_transcript.py`
- Modify: `validation.py` or `gating.py` (pick one canonical home and keep it there)
- Modify: `tests/test_analysis_flow.py`

Observed patterns to catch:
- `Would I buy today? No.`
- `it's not there just yet`
- `I am not in a short from this zone`
- analyst discussing an old position they already hold rather than a new actionable setup

Required behavior:
- these are downgraded to skipped/non-actionable deterministically where confidence is high enough to justify it
- review calls are not spent on obviously disclaimed/non-actionable commentary
- issue codes are explicit (for example `analyst_disclaimer_conflict` or `commentary_not_trade_setup`)

Verification:
- `uv run python -m unittest tests.test_analysis_flow tests.test_review_pipeline -v`
- isolated E2E run shows lower judge-called count for clearly non-actionable videos

### Task B.4: require coherent entry/trigger structure before review

Objective: reject impossible or self-contradictory trade structures deterministically.

Files:
- Modify: `validation.py`
- Modify: `tests/test_analysis_flow.py`

Observed bad pattern:
- extractor produced an entry zone at `74k-76k` while also saying the trigger is a close above `76k`, which the judge correctly flagged as incoherent

Required behavior:
- if a breakout-above-X trigger conflicts with an entry zone that ends at or below X in a way that implies the setup is not yet active, mark it non-actionable before review
- keep the rule narrow and evidence-based; do not overfit to one video title

Verification:
- `uv run python -m unittest tests.test_analysis_flow -v`

---

## Phase C: improve fetch-stage resilience from the live transcript failures

### Task C.1: keep scanning when the newest video is unavailable

Objective: avoid false "no videos with transcripts" exits when only the latest upload is blocked.

Files:
- Modify: `fetch_videos.py`
- Modify: `tests/test_clients.py`
- Modify: `tests/test_run.py`

Observed failure:
- latest Krown upload had no transcript and transcription job failed with a YouTube sign-in/preflight error
- pipeline only succeeded once the limit included an older video that already had a transcript

Required behavior:
- when a video lacks transcript and on-demand transcription fails, continue to the next candidate video until the requested number of transcript-backed videos is collected or the channel is exhausted
- log the exact skip reason per video
- final summary should distinguish `no transcript`, `transcription failed`, and `transcript ready`

Verification:
- `uv run python -m unittest tests.test_clients tests.test_run -v`
- isolated E2E smoke on Krown with `--videos-per-channel 2` should still process one transcript-backed video

### Task C.2: surface transcription failure reasons in final metrics

Objective: make transport/content-availability failures obvious in the run summary.

Files:
- Modify: `fetch_videos.py`
- Modify: `run.py`
- Modify tests as needed

Required behavior:
- count per-run fetch outcomes: fetched transcript directly, transcribed successfully, transcription failed, no transcript available
- include those counters in the printed run summary

Verification:
- `uv run python -m unittest tests.test_clients tests.test_run -v`

---

## Phase D: improve observability for quality tuning

### Task D.1: print top rejection/skip reasons in the summary

Objective: make 0-actionable runs diagnosable without opening the export JSON manually.

Files:
- Modify: `run.py`
- Modify: `tests/test_run.py`

Required behavior:
- summary prints top issue codes across the run
- distinguish deterministic skip reasons from review rejects and review failures
- print counts for review stages and for pre-review deterministic drops

Verification:
- `uv run python -m unittest tests.test_run -v`

### Task D.2: add a simple actionable-rate quality gate for smoke runs

Objective: turn future end-to-end quality regressions into explicit failures.

Files:
- Modify: `scripts/run_e2e_smoke.py`
- Optionally create: `tests/test_e2e_smoke_script.py`

Required behavior:
- accept `--min-actionable-rate` and `--min-reviewed-count`
- exit non-zero when the smoke run falls below the configured threshold
- for now, default thresholds should be informational only until the pipeline quality improves

Verification:
- run the script with strict and permissive thresholds and confirm exit behavior

---

## Recommended execution order

1. A.1
2. A.2
3. B.1
4. B.2
5. B.3
6. B.4
7. C.1
8. C.2
9. D.1
10. D.2

---

## Validation checklist after each phase

After each task:
- run the targeted tests named in the task

After Phases B and C:
- `uv run python -m unittest discover -s tests -v`
- `uv run python scripts/run_e2e_smoke.py --channel ChartChampions --videos-per-channel 1`
- `uv run python scripts/run_e2e_smoke.py --channel ECKrown --videos-per-channel 2`

Success criteria for this improvement plan:
- storage no longer reports false insert/update errors during real runs
- decimal-k price parsing no longer produces 10x magnitude mistakes
- commentary/disclaimer videos are filtered earlier and consume fewer review calls
- fetch keeps making progress when the newest upload is transcript-blocked
- run summaries explain why actionables were lost without manual JSON inspection
- isolated real-service smoke runs are repeatable and leave the main collection untouched
