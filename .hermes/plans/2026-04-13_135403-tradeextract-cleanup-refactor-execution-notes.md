# Tradeextract Cleanup and Refactor Execution Notes

Timestamp: 2026-04-13_135403

## Task 0.1 baseline checkpoint

- Execution branch: `tradeextract-cleanup-refactor-exec-20260413-135403`
- Baseline checkpoint commit: `4ea8cc3` (`chore: checkpoint cleanup refactor baseline`)
- Baseline status before checkpoint:

```text
## main...origin/main [ahead 1]
 M README.md
 M __pycache__/analyze_transcript.cpython-311.pyc
 M __pycache__/config.cpython-311.pyc
 M __pycache__/prompts.cpython-311.pyc
 M __pycache__/schema.cpython-311.pyc
 M __pycache__/storage.cpython-311.pyc
 M analyze_transcript.py
 M config.py
 M pipeline.yaml
 M prompts.py
 M run.py
 M schema.py
 M storage.py
 M tests/__pycache__/test_analysis_flow.cpython-311.pyc
 M tests/__pycache__/test_clients.cpython-311.pyc
 M tests/__pycache__/test_config.cpython-311.pyc
 M tests/test_analysis_flow.py
 M tests/test_clients.py
 M tests/test_config.py
 M trade_setups_router.py
?? .gitignore
?? .hermes/
?? asset_scope.py
?? llm_utils.py
?? quality.py
?? review_dataset.py
?? review_pipeline.py
?? setup_parser.py
?? tests/test_asset_scope.py
?? tests/test_review_dataset.py
?? tests/test_review_pipeline.py
```

- Baseline validation:
  - `uv run python -m unittest discover -s tests -v`
  - Result: 41 tests passed, 0 failures

## Task 0.2 lifecycle decision

Locked decision:
- accepted reviewed setups become `SetupStatus.PENDING` immediately
- there is no separate approved-but-not-engine-visible lifecycle state in this refactor

## Task 0.3 migration policy

Locked decision:
- choose Path A: in-place Mongo migration script
- reason: preserves live data and gives a dry-run reporting path before any apply step

## Task 0.4 canonical filenames

Locked filenames:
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
