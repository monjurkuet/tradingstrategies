# Tradeextract Cleanup and Refactor Execution Plan

> For Hermes: use the subagent-driven-development skill to execute this plan one task at a time. Do not batch tasks that touch the same files. For every code-changing task, follow strict TDD: write the failing test first, run it, implement the minimum fix, rerun the targeted test, then rerun the relevant broader suite.

Goal: stabilize the tradeextract repo, fix the highest-risk correctness bugs, clean up repo hygiene and operational risk, and refactor the pipeline into clearer boundaries without carrying unnecessary compatibility shims.

Architecture: keep the current fetch -> extract -> validate/gate -> review -> store -> serve flow, but make ownership explicit. Lifecycle transitions belong in `setup_state.py`; deterministic validation/gating/dedup belong in separate pure modules; review parsing/evidence/service/reconciliation belong in separate flat review modules; persistence queries belong in `storage_queries.py`; typed runtime configuration belongs in `settings.py`.

Tech stack: Python 3.11, uv, unittest, FastAPI, Pydantic, PyMongo, httpx, YAML config.

---

## Current repo facts to treat as constraints

Observed in `/root/codebase/vhd/tradeextract/files`:
- Branch state: `main...origin/main [ahead 1]`
- Working tree is dirty; structural work must start from a recorded checkpoint
- Current test suite passes: `uv run python -m unittest discover -s tests -v` => 41 tests passing
- `.env` is currently tracked by git
- `__pycache__/*.pyc` and `tests/__pycache__/*.pyc` are currently tracked by git
- Current test style is `unittest` + `unittest.mock`; keep that pattern
- `pyproject.toml` does not currently include `mongomock`; prefer `unittest.mock` and lightweight fake collections over adding a new dependency
- Oversized modules today:
  - `analyze_transcript.py`
  - `review_pipeline.py`
  - `quality.py`
  - `config.py`
  - `storage.py`
- Known correctness risks already confirmed in code review:
  1. review accept paths set `quality_gate_passed=True` but do not promote `status` from `pending_review` to `pending`
  2. `TradeSetup._compute_id()` only fingerprints `video_id + ticker + direction + one entry value`, so distinct same-video setups can collide
  3. `storage.upsert_setup()` uses `find_one()` followed by `insert_one()` / `update_one()` instead of a single atomic upsert
  4. storage mixes BSON datetimes and ISO strings
  5. router defaults are too broad for engine consumption
  6. config contains fields that are not fully wired (`api.timeout_seconds`, `output.export_json`, `output.log_level`, `review.fail_mode`)

Non-goals:
- no UI work
- no package-layout move during this plan
- no test framework switch
- no backwards-compatibility shims unless they reduce risk inside the same phase and are removed before the phase ends

Design choices fixed up front for this rewrite:
- use `setup_state.py` as the canonical lifecycle module
- use `tests/fakes.py` for shared fake Mongo helpers
- keep the repo flat for now; use `review_contracts.py`, `review_evidence.py`, `review_service.py`, and `review_reconcile.py` instead of a new `review/` package
- use `settings.py` for typed runtime configuration
- use `storage_queries.py` for shared persistence read/query logic

Execution rules:
- do not reorder phases unless a task explicitly says it is optional
- do not parallelize tasks that touch the same file set
- every task must end with the listed verification command(s)
- when a task changes persisted document shape or IDs, update migration notes in the same task
- do not start Phase 3+ until Phases 0-2 are green

---

## Phase 0: checkpoint the baseline and lock decisions before refactoring

### Task 0.1: checkpoint the dirty workspace

**Objective:** make the current state recoverable before any structural edits.

**Files:**
- Inspect: repo root
- No code edits required

**Steps:**
1. Record `git status --short --branch` output in task notes.
2. Create a temporary checkpoint branch or checkpoint commit before touching structure-heavy files.
3. Record the current passing test command output in task notes.

**Verification:**
- `git status --short --branch`
- `uv run python -m unittest discover -s tests -v`

**Done when:** the current dirty state is recoverable and the baseline test result is captured.

### Task 0.2: lock the lifecycle decision for accepted reviewed setups

**Objective:** remove the biggest ambiguity before writing lifecycle code.

**Files:**
- Modify: this plan file only if needed during planning review notes
- No production code edits yet

**Decision to lock:**
- accepted reviewed setups become `SetupStatus.PENDING` immediately
- there is no separate approved-but-not-engine-visible lifecycle state in this refactor

**Verification:**
- explicit note recorded in implementation notes / issue / PR description before Task 2.1 starts

**Done when:** every later task can assume accept => pending.

### Task 0.3: lock the migration policy for `setup_id` and datetime normalization

**Objective:** choose the operator path before changing persisted document identity.

**Files:**
- No production code edits yet

**Choose one path and record it before Task 2.5:**
- Path A: in-place Mongo migration script
- Path B: drop/reseed collection from pipeline rerun

**Verification:**
- migration choice is written down before Task 2.5 starts

**Done when:** later tasks do not have to guess whether to migrate or rebuild data.

### Task 0.4: freeze target filenames for extracted modules

**Objective:** prevent mid-refactor naming drift.

**Files:**
- No production code edits yet

**Lock these filenames:**
- `setup_state.py`
- `validation.py`
- `gating.py`
- `dedup.py`
- `review_contracts.py`
- `review_evidence.py`
- `review_service.py`
- `review_reconcile.py`
- `settings.py`
- `storage_queries.py`
- `tests/fakes.py`

**Verification:**
- file list is accepted as canonical before implementation starts

---

## Phase 1: repo hygiene and test harness, before behavior changes

### Task 1.1: fix `.gitignore`

**Objective:** stop tracking secrets and generated bytecode.

**Files:**
- Modify: `.gitignore`

**Required entries:**
- `.env`
- `__pycache__/`
- `*.pyc`
- local output directories if generated by this repo (for example `output/` if appropriate)

**Verification:**
- `git diff -- .gitignore`

### Task 1.2: remove tracked `.env` and bytecode artifacts from the index

**Objective:** clean the git index without deleting the user's local files.

**Files:**
- Modify git index only
- Update docs later in Task 8.3

**Steps:**
1. Remove tracked `.env` from the index.
2. Remove tracked `__pycache__` and `*.pyc` files from the index.
3. Confirm they are no longer tracked.

**Verification:**
- `git ls-files .env '*.pyc' '__pycache__/*' 'tests/__pycache__/*'`
- Expected: no output

### Task 1.3: add shared fake Mongo helpers for tests

**Objective:** make storage/router tests deterministic without adding a new dependency.

**Files:**
- Create: `tests/fakes.py`

**Implement in `tests/fakes.py`:**
- minimal `FakeCollection` support for the behaviors used by `storage.py` and `trade_setups_router.py`
- helpers for `find_one`, `insert_one`, `update_one`, `update_many`, `find`, `count_documents`, and simple `aggregate` cases used in current router/stats code
- tiny result objects with `modified_count` / `upserted_id` where needed

**Verification:**
- `uv run python -m unittest tests.test_clients tests.test_config -v`

**Done when:** later storage/router tests can patch `get_collection()` with `FakeCollection` instead of inventing ad hoc mocks.

### Task 1.4: add storage tests for insert/rerun invariants

**Objective:** lock down the current storage contract before refactoring it.

**Files:**
- Create: `tests/test_storage.py`
- Reuse: `tests/fakes.py`

**Write failing tests for:**
- new setup insert initializes `_created_at`, `updated_at`, and lifecycle metadata
- rerun updates non-lifecycle fields
- rerun does not clobber engine-owned statuses
- accepted actionable setup is retrievable by the pending/actionable read path after later lifecycle fixes

**Verification:**
- `uv run python -m unittest tests.test_storage -v`

### Task 1.5: extend storage tests for expiry and scope cleanup

**Objective:** cover the storage cleanup paths before changing datetime handling.

**Files:**
- Modify: `tests/test_storage.py`

**Write failing tests for:**
- expiring old pending/pending_review setups
- leaving non-pending engine-owned statuses untouched
- skipping out-of-scope pending/pending_review setups
- preserving already-triggered/active/finalized setups during scope cleanup

**Verification:**
- `uv run python -m unittest tests.test_storage -v`

### Task 1.6: add router tests for list/export defaults

**Objective:** protect the engine-facing API before tightening defaults.

**Files:**
- Create: `tests/test_trade_setups_router.py`

**Testing approach:**
- use `fastapi.testclient.TestClient`
- patch `trade_setups_router.get_collection` to return `FakeCollection`

**Write failing tests for:**
- list endpoint safe defaults
- list endpoint ticker / direction / channel filters
- export endpoint shape and count

**Verification:**
- `uv run python -m unittest tests.test_trade_setups_router -v`

### Task 1.7: extend router tests for get/status/stats contracts

**Objective:** cover the rest of the public API surface.

**Files:**
- Modify: `tests/test_trade_setups_router.py`

**Write failing tests for:**
- 404 on missing setup ID
- status update validation
- stats summary contract
- status history append shape on valid updates

**Verification:**
- `uv run python -m unittest tests.test_trade_setups_router -v`

### Task 1.8: add CLI orchestration tests for `run.py`

**Objective:** protect the top-level script before internal refactors.

**Files:**
- Create: `tests/test_run.py`

**Patch at module boundaries:**
- `load_config`
- `fetch_all_channels` / `fetch_videos_with_transcripts`
- `analyze_all_videos`
- `store_results`
- `skip_out_of_scope_pending_setups`
- `expire_old_setups`
- `get_stats`

**Write failing tests for:**
- `--check-config`
- `--dry-run`
- `--channel`
- `--export`
- no-videos early exit path

**Verification:**
- `uv run python -m unittest tests.test_run -v`

### Phase 1 exit checks

Run:
- `uv run python -m unittest tests.test_storage tests.test_trade_setups_router tests.test_run -v`
- `uv run python -m unittest discover -s tests -v`

---

## Phase 2: fix lifecycle, identity, and persistence correctness

### Task 2.1: create `setup_state.py` with canonical lifecycle helpers

**Objective:** put all status values and transition rules in one place.

**Files:**
- Create: `setup_state.py`
- Modify: `schema.py`

**Put in `setup_state.py`:**
- allowed status transition map
- helper for accept => pending
- helper for review rejection / unavailable => skipped
- helper to identify engine-owned statuses
- helper to build consistent status-history entries

**Verification:**
- `uv run python -m unittest tests.test_storage tests.test_trade_setups_router -v`

### Task 2.2: wire review paths through `setup_state.py`

**Objective:** make review outcomes mutate lifecycle state consistently.

**Files:**
- Modify: `review_pipeline.py`

**Required behavior:**
- accepted reviewed setups become `pending`
- rejected / unavailable / reconciler-dropped setups become shared non-actionable states via helpers
- all review-driven lifecycle writes use one history-entry shape

**Verification:**
- `uv run python -m unittest tests.test_analysis_flow tests.test_review_pipeline -v`

### Task 2.3: wire storage and router transitions through `setup_state.py`

**Objective:** stop hand-rolling transition logic in multiple places.

**Files:**
- Modify: `storage.py`
- Modify: `trade_setups_router.py`

**Required behavior:**
- reruns respect `is_engine_owned_status()`
- router status updates validate transitions, not just free-form membership
- router status history entries use the same builder as storage/review

**Verification:**
- `uv run python -m unittest tests.test_storage tests.test_trade_setups_router -v`

### Task 2.4: strengthen `TradeSetup._compute_id()`

**Objective:** make setup IDs deterministic and collision-resistant for distinct same-video setups.

**Files:**
- Modify: `schema.py`
- Modify: `setup_parser.py`
- Modify: `tests/test_storage.py`
- Modify: `tests/test_analysis_flow.py`

**Fingerprint must include normalized values for:**
- `source.video_id`
- `asset.ticker`
- `direction`
- `timeframe`
- entry price or normalized entry zone
- normalized stop
- normalized targets
- normalized trigger / validation / invalidation conditions

**Verification:**
- rerun same logical setup => same ID
- same video + same ticker + different targets/conditions => different IDs
- `uv run python -m unittest tests.test_analysis_flow tests.test_storage -v`

### Task 2.5: add migration reporting for live Mongo data

**Objective:** make the setup-id / datetime change auditable before applying it.

**Files:**
- Create: `scripts/migrate_trade_setups.py`

**First version of the script must support:**
- dry-run report only
- count of docs that would change `setup_id`
- count of docs with string timestamps vs datetime timestamps
- duplicate-risk reporting for prospective new IDs

**Verification:**
- `uv run python scripts/migrate_trade_setups.py --help`
- dry-run command documented in task notes

### Task 2.6A: implement in-place migration path

**Only do this task if Task 0.3 selected Path A.**

**Objective:** safely rewrite live docs to the new ID and datetime format.

**Files:**
- Modify: `scripts/migrate_trade_setups.py`

**Required behavior:**
- support `--apply`
- rewrite timestamps to the chosen canonical format
- rewrite `setup_id` based on the new fingerprint
- fail loudly on collisions instead of overwriting
- print before/after counts

**Verification:**
- dry-run first
- apply mode tested against fixture data or fake collection

### Task 2.6B: implement rebuild/reseed operator path

**Only do this task if Task 0.3 selected Path B.**

**Objective:** make the rebuild strategy explicit and reproducible.

**Files:**
- Modify: `README.md` later in Task 8.3
- Optionally create: `scripts/reset_trade_setups.py`

**Required output:**
- exact operator steps to clear the collection and rerun the pipeline
- explicit warning that old setup IDs are invalid after rebuild

**Verification:**
- operator steps written before merge

### Task 2.7: choose one canonical datetime representation and add helpers

**Objective:** stop mixing ISO strings and BSON datetimes.

**Files:**
- Modify: `storage.py`
- Modify if needed: `schema.py`

**Decision for this plan:**
- store Mongo timestamps as native `datetime` objects
- serialize for API/export at the boundary only

**Add helpers for:**
- current UTC timestamp creation
- converting model-dumped JSON back into Mongo-safe datetimes if needed
- normalizing history timestamps

**Verification:**
- `uv run python -m unittest tests.test_storage -v`

### Task 2.8: replace read-then-write storage with a single atomic upsert

**Objective:** remove the race window from `upsert_setup()`.

**Files:**
- Modify: `storage.py`
- Modify: `tests/test_storage.py`

**Required behavior:**
- use `update_one(..., upsert=True)`
- use `$setOnInsert` for `_created_at` and other insert-only fields
- keep engine-owned statuses intact on rerun
- stop advertising impossible return values like `skipped` unless they are actually emitted

**Verification:**
- `uv run python -m unittest tests.test_storage -v`

### Task 2.9: normalize expiry/scope cleanup queries to true datetimes and shared lifecycle helpers

**Objective:** finish the persistence correctness cleanup.

**Files:**
- Modify: `storage.py`
- Modify: `tests/test_storage.py`

**Required behavior:**
- expiry queries compare datetimes to datetimes
- scope cleanup uses canonical history entries and statuses
- cleanup paths do not fabricate incorrect `old_status` values like `pending_or_pending_review`

**Verification:**
- `uv run python -m unittest tests.test_storage -v`
- `uv run python -m unittest discover -s tests -v`

### Phase 2 exit checks

Run:
- `uv run python -m unittest tests.test_storage tests.test_trade_setups_router tests.test_analysis_flow tests.test_review_pipeline -v`
- `uv run python -m unittest discover -s tests -v`

---

## Phase 3: split deterministic quality logic by concern

### Task 3.1: extract structural validation into `validation.py`

**Objective:** move pure validation rules out of `quality.py`.

**Files:**
- Create: `validation.py`
- Modify: `analyze_transcript.py`
- Modify: `tests/test_analysis_flow.py`

**Move into `validation.py`:**
- structural checks
- price plausibility checks
- asset price bound helpers

**Verification:**
- `uv run python -m unittest tests.test_analysis_flow -v`

### Task 3.2: extract requirement gating into `gating.py`

**Objective:** separate actionability/scope gating from structural validation.

**Files:**
- Create: `gating.py`
- Modify: `analyze_transcript.py`
- Modify: `tests/test_analysis_flow.py`

**Move into `gating.py`:**
- confidence gate
- known-asset gate
- allowed-ticker scope gate
- required entry / condition checks

**Verification:**
- `uv run python -m unittest tests.test_analysis_flow tests.test_asset_scope -v`

### Task 3.3: extract deterministic dedup into `dedup.py`

**Objective:** isolate duplicate-collapse logic into one pure module.

**Files:**
- Create: `dedup.py`
- Modify: `review_pipeline.py`
- Modify: `tests/test_analysis_flow.py`

**Move into `dedup.py`:**
- duplicate detection
- duplicate merge selection
- merged issue annotations

**Verification:**
- `uv run python -m unittest tests.test_analysis_flow -v`

### Task 3.4: remove `quality.py`

**Objective:** complete the split instead of leaving stale logic behind.

**Files:**
- Delete: `quality.py`
- Modify imports in:
  - `analyze_transcript.py`
  - `review_pipeline.py` if needed
  - tests touching old imports

**Verification:**
- `uv run python -m unittest discover -s tests -v`
- `python -m py_compile analyze_transcript.py review_pipeline.py validation.py gating.py dedup.py`

---

## Phase 4: split review responsibilities into flat modules

### Task 4.1: extract response parsing/contracts into `review_contracts.py`

**Objective:** make prompt/parser expectations explicit.

**Files:**
- Create: `review_contracts.py`
- Modify: `review_pipeline.py`
- Modify: `tests/test_review_pipeline.py`

**Move into `review_contracts.py`:**
- role-specific JSON parsing helpers
- precise parse error types
- normalized verdict extraction helpers

**Verification:**
- `uv run python -m unittest tests.test_review_pipeline -v`

### Task 4.2: extract evidence matching into `review_evidence.py`

**Objective:** isolate transcript excerpt logic.

**Files:**
- Create: `review_evidence.py`
- Modify: `review_pipeline.py`
- Modify: `tests/test_review_pipeline.py`

**Verification:**
- `uv run python -m unittest tests.test_review_pipeline -v`

### Task 4.3: extract judge/refiner/arbiter service flow into `review_service.py`

**Objective:** separate LLM review orchestration from the top-level pipeline.

**Files:**
- Create: `review_service.py`
- Modify: `review_pipeline.py`
- Modify: `tests/test_analysis_flow.py`

**Move into `review_service.py`:**
- single-setup review flow
- judge/refiner/arbiter calling sequence
- review failure handling

**Verification:**
- `uv run python -m unittest tests.test_analysis_flow tests.test_review_pipeline -v`

### Task 4.4: extract reconciliation/cap logic into `review_reconcile.py`

**Objective:** make post-review survivor selection explicit.

**Files:**
- Create: `review_reconcile.py`
- Modify: `review_pipeline.py`
- Modify: `tests/test_analysis_flow.py`

**Move into `review_reconcile.py`:**
- deterministic reconcile path
- video reconciler handling
- post-review cap logic
- drop-after-reconciliation helpers

**Verification:**
- `uv run python -m unittest tests.test_analysis_flow tests.test_review_pipeline -v`

### Task 4.5: slim `review_pipeline.py` down to orchestration only

**Objective:** leave one small entry point instead of another monolith.

**Files:**
- Modify: `review_pipeline.py`

**Target state:**
- `review_pipeline.py` coordinates imports and top-level flow only
- parsing/evidence/service/reconciliation logic lives in the new flat modules

**Verification:**
- `uv run python -m unittest tests.test_analysis_flow tests.test_review_pipeline -v`
- `wc -l review_pipeline.py` should be materially smaller than the current baseline

---

## Phase 5: typed settings and client/runtime cleanup

### Task 5.1: create `settings.py` for non-LLM sections

**Objective:** move core config sections out of loose nested dicts.

**Files:**
- Create: `settings.py`
- Modify: `tests/test_config.py`

**Model first:**
- API settings
- fetch settings
- storage settings
- quality settings
- review settings
- focus settings
- output settings
- channel records

**Verification:**
- `uv run python -m unittest tests.test_config -v`

### Task 5.2: add typed LLM settings and `load_settings()`

**Objective:** give each subsystem typed access to the settings it uses.

**Files:**
- Modify: `settings.py`
- Modify: `config.py`
- Modify: `tests/test_config.py`

**Required behavior:**
- `load_config()` remains available only as a thin adapter if still needed during transition
- `load_settings()` becomes the preferred API for new/updated code
- unknown or invalid values fail early

**Verification:**
- `uv run python -m unittest tests.test_config -v`

### Task 5.3: migrate clients to typed settings and shared timeout config

**Objective:** stop threading raw config dicts into HTTP clients.

**Files:**
- Modify: `fetch_videos.py`
- Modify: `llm_utils.py`
- Modify: `tests/test_clients.py`

**Wire these knobs:**
- `api.timeout_seconds`
- LLM request timeout
- fetch poll interval / max wait if added to settings

**Verification:**
- `uv run python -m unittest tests.test_clients -v`

### Task 5.4: migrate pipeline modules to typed settings views

**Objective:** finish the runtime-side settings migration.

**Files:**
- Modify: `run.py`
- Modify: `analyze_transcript.py`
- Modify: `review_pipeline.py`
- Modify: `storage.py`

**Verification:**
- `uv run python -m unittest discover -s tests -v`

### Task 5.5: wire or delete dead knobs explicitly

**Objective:** make `pipeline.yaml` truthful.

**Files:**
- Modify: `pipeline.yaml`
- Modify: `config.py`
- Modify: `run.py`
- Modify: `fetch_videos.py`
- Modify tests as needed

**Resolve each field explicitly:**
- `api.timeout_seconds`: wire into `YouTubeAPIClient`
- `output.export_json`: either make `--export` default from config or delete the field
- `output.log_level`: use as CLI default when `--log-level` is not passed, or delete it
- `review.fail_mode`: either implement branching behavior or delete it

**Verification:**
- `uv run python -m unittest tests.test_config tests.test_clients tests.test_run -v`

### Task 5.6: expand redacted config output

**Objective:** make `--check-config` operationally useful.

**Files:**
- Modify: `config.py`
- Modify: `tests/test_config.py`

**Add redacted sections for:**
- extraction
- review
- quality
- focus
- output

**Verification:**
- `uv run python -m unittest tests.test_config -v`
- `uv run python run.py --check-config`

### Task 5.7: reuse long-lived HTTP clients and sanitize error logging

**Objective:** improve reliability and avoid noisy or secret-bearing logs.

**Files:**
- Modify: `fetch_videos.py`
- Modify: `llm_utils.py`
- Modify: `tests/test_clients.py`

**Required behavior:**
- do not create a fresh `httpx.Client` for every call when a reusable client can be safely retained
- avoid logging full upstream bodies on failure
- log status codes and short context instead

**Verification:**
- `uv run python -m unittest tests.test_clients -v`

---

## Phase 6: shared persistence/API boundaries and canonical export shape

### Task 6.1: create `storage_queries.py`

**Objective:** put actionable/pending query semantics in one place.

**Files:**
- Create: `storage_queries.py`
- Modify: `storage.py`
- Modify: `tests/test_storage.py`

**Put in `storage_queries.py`:**
- canonical pending/actionable query builder
- shared sort order for engine-facing reads
- optional helpers for ticker/channel filters

**Verification:**
- `uv run python -m unittest tests.test_storage -v`

### Task 6.2: align indexes with real query shapes

**Objective:** make storage indexes match actual reads.

**Files:**
- Modify: `storage.py`

**Review at minimum:**
- unique `setup_id`
- `status + quality_gate_passed + confidence + source.published_at`
- ticker / channel filters actually used in router and engine reads
- `expires_at`

**Verification:**
- index creation path still passes storage tests
- `uv run python -m unittest tests.test_storage -v`

### Task 6.3: make router list/export use shared query semantics and safe defaults

**Objective:** ensure the safe engine path is the default path.

**Files:**
- Modify: `trade_setups_router.py`
- Modify: `tests/test_trade_setups_router.py`

**Required behavior:**
- default list query returns actionable pending setups, not broad low-confidence records
- export path uses the same canonical query semantics
- debug/operator filtering remains opt-in

**Verification:**
- `uv run python -m unittest tests.test_trade_setups_router -v`

### Task 6.4: type router status models with `SetupStatus`

**Objective:** stop accepting arbitrary strings at the API boundary.

**Files:**
- Modify: `trade_setups_router.py`
- Optionally create: `api_models.py`
- Modify: `tests/test_trade_setups_router.py`

**Required behavior:**
- status update body uses `SetupStatus`
- transition validity uses `setup_state.py`
- invalid transitions return clear 400 responses

**Verification:**
- `uv run python -m unittest tests.test_trade_setups_router -v`

### Task 6.5: create canonical document-to-engine serialization helpers in `schema.py`

**Objective:** stop hand-maintaining multiple export shapes.

**Files:**
- Modify: `schema.py`
- Modify: `trade_setups_router.py`
- Modify: `run.py`
- Modify: `review_dataset.py`

**Required behavior:**
- one canonical path converts stored documents into `TradeSetup` and then into engine/export dicts
- no ad hoc `_video_title` / `_channel` fields in the canonical export unless formally versioned and documented
- if external export remains a contract, include a schema/version marker in the top-level payload

**Verification:**
- `uv run python -m unittest tests.test_trade_setups_router tests.test_review_dataset tests.test_run -v`

---

## Phase 7: remove duplicated business rules and reduce test maintenance pain

### Task 7.1: expose shared asset price-bound helpers from `validation.py`

**Objective:** make price plausibility come from one source of truth.

**Files:**
- Modify: `validation.py`
- Modify: `tests/test_analysis_flow.py`

**Verification:**
- `uv run python -m unittest tests.test_analysis_flow -v`

### Task 7.2: replace `review_dataset.py` local price tables with shared helpers

**Objective:** stop silent drift between review-dataset scoring and live validation.

**Files:**
- Modify: `review_dataset.py`
- Modify: `tests/test_review_dataset.py`

**Verification:**
- `uv run python -m unittest tests.test_review_dataset -v`

### Task 7.3: extract reusable analysis/review test builders

**Objective:** make later refactors cheaper by removing giant inline fixtures.

**Files:**
- Create: `tests/analysis_helpers.py`
- Modify: `tests/test_analysis_flow.py`
- Modify: `tests/test_review_pipeline.py`

**Move helpers such as:**
- `make_config`
- `make_video`
- `make_source`
- setup/response builder helpers

**Verification:**
- `uv run python -m unittest tests.test_analysis_flow tests.test_review_pipeline -v`

### Task 7.4: split `tests/test_analysis_flow.py` by concern

**Objective:** keep the test suite maintainable after the refactor.

**Files:**
- Modify: `tests/test_analysis_flow.py`
- Create: `tests/test_extraction_flow.py`
- Create: `tests/test_review_flow.py`

**Split rule:**
- extraction/parsing/chunking tests go to `tests/test_extraction_flow.py`
- review/reconciliation/actionability tests go to `tests/test_review_flow.py`

**Verification:**
- `uv run python -m unittest tests.test_extraction_flow tests.test_review_flow tests.test_review_pipeline -v`
- `uv run python -m unittest discover -s tests -v`

---

## Phase 8: CI and documentation

### Task 8.1: add a CI-safe config fixture

**Objective:** let CI validate config behavior without production secrets.

**Files:**
- Create: `tests/fixtures/ci.pipeline.yaml`
- Modify tests if needed

**Fixture requirements:**
- no real secrets
- valid channel list
- valid-looking storage/API/LLM placeholders sufficient for `--check-config`

**Verification:**
- `uv run python run.py --check-config --config tests/fixtures/ci.pipeline.yaml`

### Task 8.2: add minimal CI workflow

**Objective:** make the canonical validation path reproducible.

**Files:**
- Create: `.github/workflows/ci.yml`

**Minimum CI steps:**
- install uv / sync deps
- `uv lock --check`
- `uv run python -m unittest discover -s tests -v`
- `uv run python run.py --check-config --config tests/fixtures/ci.pipeline.yaml`
- guard that `.env` / `*.pyc` are not tracked

**Verification:**
- workflow YAML committed and lint-free

### Task 8.3: update `README.md` to match reality

**Objective:** make the repo runnable and understandable after the refactor.

**Files:**
- Modify: `README.md`

**Document:**
- setup with `uv`
- `.env` expectations
- canonical test command
- `--check-config`
- export workflow and payload shape
- what “actionable” means after review
- migration/rebuild operator path chosen in Task 0.3

**Verification:**
- `git diff -- README.md`
- README commands match actual code paths

---

## Exact execution order

Run tasks in this order:
1. 0.1
2. 0.2
3. 0.3
4. 0.4
5. 1.1
6. 1.2
7. 1.3
8. 1.4
9. 1.5
10. 1.6
11. 1.7
12. 1.8
13. 2.1
14. 2.2
15. 2.3
16. 2.4
17. 2.5
18. 2.6A or 2.6B
19. 2.7
20. 2.8
21. 2.9
22. 3.1
23. 3.2
24. 3.3
25. 3.4
26. 4.1
27. 4.2
28. 4.3
29. 4.4
30. 4.5
31. 5.1
32. 5.2
33. 5.3
34. 5.4
35. 5.5
36. 5.6
37. 5.7
38. 6.1
39. 6.2
40. 6.3
41. 6.4
42. 6.5
43. 7.1
44. 7.2
45. 7.3
46. 7.4
47. 8.1
48. 8.2
49. 8.3

Do not start Tasks 3.1+ until the entire Phase 2 suite is green.
Do not start Tasks 6.1+ until typed settings and client cleanup are green.

---

## Validation checklist after every task

At minimum, rerun the targeted test named in the task.

After each phase, rerun:
- `uv run python -m unittest discover -s tests -v`

After Phases 5 and 8, rerun:
- `uv run python run.py --check-config`
- `uv run python run.py --check-config --config tests/fixtures/ci.pipeline.yaml`

Before merge, confirm all of the following:
- `.env` is not tracked
- bytecode files are not tracked
- accepted reviewed setups become `pending`
- engine-owned statuses survive reruns
- distinct same-video setups no longer collide on `setup_id`
- storage upserts are atomic
- Mongo timestamps are stored consistently as native datetimes
- default router list/export paths only expose actionable pending setups
- export shape comes from one canonical serializer path
- CI reproduces the local validation path without production secrets

---

## Definition of done

This refactor is done when:
- repo hygiene issues are removed from git tracking
- storage/router/run tests exist and pass
- lifecycle transitions are centralized in `setup_state.py`
- accepted reviewed setups become engine-visible `pending`
- setup IDs are deterministic and collision-resistant for distinct same-video setups
- storage uses atomic upserts and consistent datetime semantics
- validation, gating, and dedup are split into separate pure modules
- review parsing/evidence/service/reconciliation are split into separate flat modules
- config is typed through `settings.py` and dead knobs are removed or wired
- router defaults are safe for engine use
- export shape is canonical and shared
- duplicated domain price-bound logic is removed
- CI and README match the final repo state
