# Tradeextract Corpus Expansion + Audit + Refinement Plan

> For Hermes: execute in this order: corpus expansion, disagreement audit, pipeline refinement, then final verification/review. For code changes, follow TDD: write/update the failing test first, run it to see it fail, implement the minimal fix, rerun the targeted test, then rerun the broader suite.

Goal: expand the BTC transcript evaluation corpus beyond the current latest20x2 set, audit concrete false positives and mixed-error cases, fix root-cause extraction/review issues, and finish with a regenerated evaluation report plus a proper verification pass.

Architecture: preserve the current fetch -> extract -> validate/gate -> review -> reconcile -> aggregate flow, but make the evaluation scripts configurable enough to build larger corpora cleanly. Fix disagreement causes at the true layer (prompting, parser/gating, or reconciliation) instead of just loosening thresholds.

Tech stack: Python 3.11, uv, pytest/unittest, YAML config, local artifact directories under output/.

---

## Phase A — Make the evaluation tooling reusable for larger corpora

### Task A.1: Add configuration coverage for corpus sizing/output selection
Objective: make evaluation scripts reusable for latest-N runs without hardcoded latest20x2 paths.

Files:
- Modify: `output/latest20x2_eval/build_corpus.py`
- Modify: `output/latest20x2_eval/analyze_one_video.py`
- Modify: `output/latest20x2_eval/aggregate_reviews.py`
- Create/Modify tests: `tests/test_eval_scripts.py`

Required behavior:
- Respect `fetch.videos_per_channel` instead of hardcoding 20.
- Allow selecting an output root directory explicitly.
- Keep current latest20x2 behavior as the default when no override is provided.

Verification:
- `uv run pytest tests/test_eval_scripts.py -q`

### Task A.2: Build an expanded corpus directory
Objective: create a new expanded artifact set without overwriting the existing latest20x2 run.

Default target:
- `output/latest30x2_eval/`

Required behavior:
- Preserve per-video `metadata.json`, `transcript.txt`, `pipeline_result.json`, and `pipeline_brief.json`.
- Keep missing-transcript videos in the manifest.
- Do not delete or mutate the existing `output/latest20x2_eval/` corpus.

Verification:
- Manifest/video counts match the requested channel count and `videos_per_channel`.

---

## Phase B — Expand manual review coverage for the new videos

### Task B.1: Generate manual reviews for newly added videos
Objective: fill in `manual_review.json` for the newly added corpus items using the existing schema and BTC-only review rules.

Files:
- Reuse: `output/latest20x2_eval/manual_review_schema.md`
- Write: `output/latest30x2_eval/videos/*/manual_review.json`

Required behavior:
- Review transcript first, then compare against pipeline output.
- Label educational content and recap-only content correctly.
- Mark missing transcripts as `not_comparable` / `insufficient_transcript`.

Verification:
- Every selected video has `manual_review.json`.

### Task B.2: Regenerate aggregate reports for the expanded corpus
Objective: produce fresh summary/report artifacts for the larger run.

Files:
- Write: `output/latest30x2_eval/review_summary.json`
- Write: `output/latest30x2_eval/review_report.md`

Verification:
- Aggregate counts match file counts.
- Comparison labels and manual verdict totals are internally consistent.

---

## Phase C — Root-cause audit of disagreement cases

### Task C.1: Analyze false positives and mixed errors first
Objective: identify concrete, recurring failure modes before editing prompts or logic.

Focus areas:
- Educational/tutorial content being extracted as BTC setups
- Existing-position recap being promoted into fresh setups
- Monitoring commentary being over-structured into executable trades
- Multi-setup videos where the pipeline keeps the wrong setup or wrong direction

Outputs:
- A concise root-cause note with representative video IDs and failure categories
- A ranked list of the fixes most likely to improve precision without destroying recall

### Task C.2: Add regression tests for the chosen fixes
Objective: encode the audited failure patterns before implementation.

Files (likely):
- `tests/test_analysis_flow.py`
- `tests/test_review_pipeline.py`
- `tests/test_validation.py`

Verification:
- New/updated targeted tests fail before implementation and pass after.

---

## Phase D — Refine the pipeline with minimal, high-leverage changes

### Task D.1: Tighten extraction/review behavior for the audited failure modes
Objective: reduce commentary-derived false positives while preserving explicit conditional BTC setups.

Possible change points (choose the smallest correct set):
- `prompts.py`
- `gating.py`
- `validation.py`
- `review_reconcile.py`
- `review_service.py`

Rules:
- Do not lower review thresholds just to improve counts.
- Prefer precision fixes that reject or downgrade commentary earlier.
- Preserve genuinely monitorable conditional setups.

Verification:
- Targeted regression tests pass.
- Existing suite remains green.

### Task D.2: Re-run targeted evaluation on disagreement-heavy videos
Objective: verify the fix on the concrete videos that motivated it.

Verification:
- Re-run `analyze_one_video.py` for selected videos.
- Confirm specific false positives/mixed-error cases improve materially.

---

## Phase E — Final pass and proper review

### Task E.1: Rebuild the aggregate report for the refined corpus
Objective: make the final report reflect the refined pipeline results.

### Task E.2: Run the verification suite
Verification commands:
- `uv run pytest tests/ -q`
- any targeted corpus regeneration/aggregation commands used for the final run

### Task E.3: Independent review
Objective: do a proper final review of the changed code and the refreshed evaluation artifacts, then summarize what changed, what improved, what still fails, and the next best follow-up.
