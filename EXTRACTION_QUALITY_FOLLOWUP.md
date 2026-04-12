# Extraction Quality Follow-Up

## Summary

This note captures the next quality-focused workstream for the trade extraction pipeline after the runtime and configuration work was completed.

As of the full pipeline run on April 12, 2026, the system is technically working end to end:

- authenticated YouTube fetch works
- Gemini extraction works through the OpenAI-compatible gateway
- MongoDB storage works
- the new `single_call_first` flow reduces request fan-out substantially

The remaining issue is not pipeline stability. It is extraction quality.

Some setups returned by the model are noisy, internally inconsistent, obviously unrealistic, or overly numerous for a single video. The current pipeline protects itself with caps and skips, but it does not yet enforce strong enough quality checks before saving the model output.

This document is for a future session focused on tightening extraction quality rather than runtime plumbing.

## Current State

Observed during the successful full run:

- `19` videos processed with transcripts
- `115` setups extracted
- `36` marked actionable
- several long videos returned oversized setup counts and triggered the existing `max_setups_per_video` cap
- some saved setups appear implausible or structurally invalid even after filtering

The current quality controls are limited to:

- prompt instructions in [prompts.py](/root/codebase/vhd/tradeextract/files/prompts.py)
- schema validation in [schema.py](/root/codebase/vhd/tradeextract/files/schema.py)
- confidence and actionability filtering in [analyze_transcript.py](/root/codebase/vhd/tradeextract/files/analyze_transcript.py)
- a hard cap via `extraction.max_setups_per_video`

Those protections are not enough to prevent bad-but-well-formed outputs.

## Observed Quality Problems

Examples seen in the successful run:

- `BTC LONG zone $66,000–$645,000`
  This looks like a scale/parsing error and should not survive as a valid setup.

- `XRP LONG zone $13,670–$14,000`
  This is almost certainly a unit or comma-placement error.

- `ZEC SHORT @ $315 | SL: $290`
  For a short trade, the stop is usually above the entry. This should be flagged as structurally inconsistent.

- `BTC SHORT zone $75,000–$75,000 | TP: $19,375 | SL: $72,000`
  This may combine unrelated numeric references or mis-assign levels across different contexts.

- multiple videos returned `25+` or `30+` raw setups in a single response
  That is usually a sign the model is over-extracting commentary, hypothetical scenarios, or repeated references to the same trade.

- educational videos with little or no explicit setup content still produced non-zero setups in some cases
  This suggests the model sometimes converts general analysis into trade setups even when the transcript does not justify it.

## Likely Root Causes

### 1. Prompt ambiguity around extraction strictness

The prompt says to extract only explicit setups, but it still allows too much model latitude:

- it encourages inference from surrounding context for ambiguous numbers
- it does not include enough negative examples
- it does not force a stricter threshold for what counts as one distinct setup

### 2. Insufficient post-LLM validation

The current post-processing mostly checks:

- JSON shape
- confidence minimum
- entry presence
- trigger or invalidation presence

It does not yet validate trade logic, numeric sanity, or asset-specific plausibility.

### 3. Weak deduplication / consolidation rules

Large transcripts can produce many overlapping setups that are really the same idea phrased several ways.

The current merge pass helps, but:

- it is still model-driven
- it can fail or over-merge/under-merge
- there is little deterministic cleanup after the merge

### 4. No price sanity model

The pipeline currently accepts numbers that are technically parseable but economically implausible for the asset.

There is no validation layer for:

- impossible or very unlikely price scales
- entry/stop/target ordering mistakes
- absurdly wide zones
- duplicated low/high values
- mismatched direction vs stop/target structure

## Recommended Follow-Up Work

### A. Tighten prompt behavior first

Revise [prompts.py](/root/codebase/vhd/tradeextract/files/prompts.py) so the model is less permissive.

Changes to make:

- add explicit negative instructions:
  - do not extract educational explanation as a trade
  - do not extract broad macro commentary without a clear setup
  - do not turn analyst speculation into an executable setup
  - do not create separate setups for repeated mentions of the same trade idea
- add negative examples and borderline examples
- require the model to reject setups when numeric references are ambiguous
- require the model to output fewer setups when the analyst is mostly discussing context, sentiment, or indicators
- strengthen the definition of a “distinct setup”

### B. Add deterministic validation after parsing

Add a post-LLM validation layer in [analyze_transcript.py](/root/codebase/vhd/tradeextract/files/analyze_transcript.py) or a dedicated quality module.

It should reject or downgrade setups that violate basic trade structure.

Checks to add:

- for `long`:
  - stop loss must be below entry when both exist
  - take profits should generally be above entry
- for `short`:
  - stop loss must be above entry when both exist
  - take profits should generally be below entry
- entry zone must have `zone_low <= zone_high`
- zone width should not exceed a configurable percentage unless confidence is very low
- prevent clearly absurd magnitudes when ticker price scale is obviously wrong
- reject setups with identical zone bounds when they should be a point entry unless explicitly intended

Initial handling:

- mark failing setups as `skipped`
- add a reason to `analyst_notes` or a new validation note field
- do not store them as actionable

### C. Add asset-aware price sanity rules

Introduce a lightweight heuristic layer, not a live pricing dependency at first.

Examples:

- detect comma/decimal placement errors
- detect order-of-magnitude mismatches for common assets seen repeatedly in the dataset
- reject levels that differ wildly from other levels in the same setup without explanation

This can begin as heuristic rules for common tickers:

- BTC
- ETH
- XRP
- major index ETFs
- common metals or futures tickers seen in the channel set

This should remain configurable and conservative. The goal is to block obviously bad outputs, not build a full market-pricing service.

### D. Reduce over-counting and duplicate setups

Add deterministic consolidation before storage:

- group setups by ticker + direction + near-identical entry zone
- collapse repeated mentions of the same trade thesis
- keep the highest-confidence version or merge notes/quotes where safe

The current hash-based setup id is useful for reruns, but it does not solve within-video overproduction.

### E. Revisit confidence semantics

The current `confidence` field is model-supplied and not calibrated enough to trust directly.

Future change:

- compute a pipeline-side quality score or downgrade score
- use that score in addition to model confidence
- require stricter standards before a setup is treated as actionable

### F. Add better observability for bad outputs

Store or export enough metadata to support review:

- validation failure reasons
- whether the setup came from `single_call` or fallback chunking
- raw setup count before filtering
- raw setup count after filtering
- whether capping was triggered

This will make later tuning much faster.

## Proposed Acceptance Criteria

A future quality-improvement pass should be considered successful only if all of the following are true:

- clearly implausible price scales like `$66,000–$645,000` for BTC-style setups are rejected or skipped
- direction/stop/target structural contradictions are rejected or downgraded
- educational or commentary-only videos do not produce spurious actionable setups
- oversized per-video setup counts are materially reduced before the cap is needed
- the number of actionable setups remains credible when manually spot-checked
- no regression in runtime stability, storage behavior, or config handling

## Proposed Test Plan

### Unit tests

Add deterministic tests for:

- `long` setup with stop above entry -> rejected or skipped
- `short` setup with stop below entry -> rejected or skipped
- absurd zone width -> rejected or downgraded
- duplicate raw setups within one video -> consolidated
- ambiguous-number extraction examples -> rejected after prompt/parser flow

### Fixture-based regression tests

Create a small local set of transcript fixtures and expected outputs for:

- explicit clean trade setup
- educational/no-setup transcript
- repeated mentions of the same setup
- ambiguous price references
- unrealistic mixed-scale numeric references

### Manual review loop

For one or two full runs:

- export saved setups
- manually inspect a sample of actionable setups
- measure:
  - false positives
  - structurally invalid setups
  - obviously unrealistic prices
  - duplicate setups per video

## Recommended Implementation Order

1. Prompt tightening and negative examples
2. Deterministic trade-structure validation
3. Deterministic duplicate consolidation
4. Asset-aware price sanity heuristics
5. Confidence / scoring refinement

This order keeps the first pass simple and high leverage.

## Out of Scope for This Follow-Up

The following is separate work and should not be mixed into the extraction-quality session:

- the upstream YouTube transcription job failure for the missing Krown transcript
- broader runtime/config refactors
- MongoDB schema redesign unrelated to quality metadata
- live market price integration unless heuristics prove insufficient

## Suggested Next Session Prompt

Use something close to this in a later session:

> Improve extraction quality for the trade pipeline. Focus on reducing unrealistic setups, structurally invalid trades, duplicate setups, and over-extraction from commentary. Do not change runtime plumbing unless required for the quality work. Start from `EXTRACTION_QUALITY_FOLLOWUP.md`.
