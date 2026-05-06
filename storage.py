"""Phase 4 — Store and manage trade setups in MongoDB.
Upsert strategy ensures safe re-runs. Version history is always preserved.
"""

import logging
from datetime import timedelta

from asset_scope import get_allowed_trade_tickers
from pymongo import MongoClient, ASCENDING, DESCENDING
from pymongo.collection import Collection
from pymongo import UpdateOne

from schema import Direction, ExtractionResult, SetupStatus, TradeSetup
from storage_queries import build_actionable_query, build_sort_order
from setup_state import (
    build_status_history_entry,
    is_engine_owned_status,
    to_bson_datetime,
    utc_now,
)

logger = logging.getLogger(__name__)


def get_collection(config: dict) -> Collection:
    client = MongoClient(config["storage"]["mongodb_url"])
    db = client[config["storage"]["database"]]
    return db[config["storage"]["collection"]]


def get_video_ledger_collection(config: dict) -> Collection:
    client = MongoClient(config["storage"]["mongodb_url"])
    db = client[config["storage"]["database"]]
    collection_name = config["storage"].get("videos_collection", "videos_ingestion")
    return db[collection_name]


def reconcile_video_ledger_from_setups(config: dict) -> dict[str, int]:
    """
    Backfill ledger extraction state from existing trade setups.

    This is a safety net for historical runs before ledger lifecycle markers
    existed or for interrupted runs that persisted setups but missed ledger
    completion updates.
    """
    setups = get_collection(config)
    ledger = get_video_ledger_collection(config)
    now = utc_now()

    pipeline = [
        {"$match": {"source.video_id": {"$exists": True, "$ne": ""}}},
        {
            "$group": {
                "_id": "$source.video_id",
                "setup_count": {"$sum": 1},
                "last_setup_update": {"$max": "$updated_at"},
            }
        },
    ]
    grouped = list(setups.aggregate(pipeline))
    if not grouped:
        return {
            "videos_with_setups": 0,
            "ledger_rows_updated": 0,
            "ledger_rows_inserted": 0,
        }

    ops: list[UpdateOne] = []
    for row in grouped:
        video_id = row.get("_id")
        if not video_id:
            continue
        setup_count = int(row.get("setup_count") or 0)
        last_setup_update = row.get("last_setup_update") or now
        ops.append(
            UpdateOne(
                {"video_id": video_id},
                {
                    "$set": {
                        "extraction_status": "completed",
                        "setup_count": setup_count,
                        "last_extracted_at": last_setup_update,
                        "transcript_status": "ready",
                        "last_analysis_error": None,
                        "updated_at": now,
                    },
                    "$setOnInsert": {
                        "video_id": video_id,
                        "discovered_at": now,
                        "created_at": now,
                        "channel_id": "",
                        "channel_title": "",
                        "title": "",
                        "video_url": f"https://youtube.com/watch?v={video_id}",
                        "transcript_retry_count": 0,
                        "next_transcript_retry_at": None,
                        "transcript_last_checked_at": None,
                        "transcript_failure_reason": None,
                    },
                },
                upsert=True,
            )
        )

    if not ops:
        return {
            "videos_with_setups": 0,
            "ledger_rows_updated": 0,
            "ledger_rows_inserted": 0,
        }

    result = ledger.bulk_write(ops, ordered=False)
    return {
        "videos_with_setups": len(ops),
        "ledger_rows_updated": int(result.modified_count or 0),
        "ledger_rows_inserted": int(result.upserted_count or 0),
    }


def ensure_indexes(collection: Collection):
    """Create indexes for fast engine queries."""
    try:
        collection.create_index([("setup_id", ASCENDING)], unique=True)
        collection.create_index([("status", ASCENDING)])
        collection.create_index([("asset.ticker", ASCENDING)])
        collection.create_index([("direction", ASCENDING)])
        collection.create_index([("source.channel_id", ASCENDING)])
        collection.create_index([("source.published_at", DESCENDING)])
        collection.create_index([("entry.price", ASCENDING)])
        collection.create_index([("expires_at", ASCENDING)])
        collection.create_index([("confidence", DESCENDING)])
        collection.create_index([("quality_gate_passed", ASCENDING)])
        collection.create_index([("judge_verdict", ASCENDING)])
        # Compound index for actionable query (status + quality_gate_passed + confidence)
        collection.create_index(
            [
                ("status", ASCENDING),
                ("quality_gate_passed", ASCENDING),
                ("confidence", DESCENDING),
            ]
        )
        logger.info("MongoDB indexes ensured")
    except Exception as e:
        logger.warning(f"Index creation warning: {e}")


def ensure_video_ledger_indexes(collection: Collection):
    """Create indexes for the video ingestion ledger."""
    try:
        collection.create_index([("video_id", ASCENDING)], unique=True)
        collection.create_index(
            [("channel_id", ASCENDING), ("published_at", DESCENDING)]
        )
        collection.create_index([("transcript_status", ASCENDING)])
        collection.create_index([("extraction_status", ASCENDING)])
        collection.create_index([("last_seen_at", DESCENDING)])
        logger.info("Video ledger indexes ensured")
    except Exception as e:
        logger.warning(f"Video ledger index creation warning: {e}")


def upsert_discovered_video(
    video: dict,
    collection: Collection,
    *,
    run_id: str | None = None,
) -> str:
    """Insert or refresh a discovered video in the ingestion ledger."""
    now = utc_now()
    video_id = video.get("video_id")
    if not video_id:
        raise ValueError("video_id is required for ingestion ledger updates")

    published_at = video.get("published_at")
    if published_at is not None:
        published_at = to_bson_datetime(published_at)

    insert_only_fields = {
        "video_id": video_id,
        "discovered_at": now,
        "transcript_status": "missing",
        "transcript_retry_count": 0,
        "next_transcript_retry_at": None,
        "transcript_last_checked_at": None,
        "transcript_failure_reason": None,
        "extraction_status": "not_started",
        "last_extracted_at": None,
        "setup_count": 0,
        "manual_notes": None,
        "created_at": now,
    }

    update_fields = {
        "channel_id": video.get("channel_id", ""),
        "channel_title": video.get("channel_title", ""),
        "title": video.get("title", "Untitled"),
        "published_at": published_at,
        "video_url": video.get("url")
        or video.get("video_url")
        or f"https://youtube.com/watch?v={video_id}",
        "last_seen_at": now,
        "last_run_id": run_id,
    }

    result = collection.update_one(
        {"video_id": video_id},
        {
            "$setOnInsert": insert_only_fields,
            "$set": update_fields,
        },
        upsert=True,
    )

    return "inserted" if result.upserted_id is not None else "updated"


def _next_transcript_retry_at(retry_count: int) -> timedelta:
    schedule = (
        timedelta(minutes=15),
        timedelta(hours=1),
        timedelta(hours=6),
        timedelta(hours=24),
    )
    return schedule[min(max(retry_count, 0), len(schedule) - 1)]


def mark_transcript_requested(
    collection: Collection,
    video_id: str,
    *,
    job_id: str | None = None,
    run_id: str | None = None,
) -> None:
    now = utc_now()
    collection.update_one(
        {"video_id": video_id},
        {
            "$set": {
                "transcript_status": "requested",
                "transcription_job_id": job_id,
                "transcript_last_checked_at": now,
                "last_run_id": run_id,
                "updated_at": now,
            },
        },
    )


def mark_transcript_ready(
    collection: Collection,
    video_id: str,
    *,
    transcript_length: int | None = None,
    run_id: str | None = None,
) -> None:
    now = utc_now()
    update_fields = {
        "transcript_status": "ready",
        "transcript_last_checked_at": now,
        "transcript_failure_reason": None,
        "next_transcript_retry_at": None,
        "last_run_id": run_id,
        "updated_at": now,
    }
    if transcript_length is not None:
        update_fields["transcript_length"] = transcript_length

    collection.update_one({"video_id": video_id}, {"$set": update_fields})


def mark_transcript_failed(
    collection: Collection,
    video_id: str,
    *,
    reason: str | None = None,
    run_id: str | None = None,
) -> None:
    now = utc_now()
    existing = collection.find_one({"video_id": video_id}) or {}
    retry_count = int(existing.get("transcript_retry_count") or 0) + 1
    next_retry_at = now + _next_transcript_retry_at(retry_count)
    collection.update_one(
        {"video_id": video_id},
        {
            "$set": {
                "transcript_status": "failed",
                "transcript_retry_count": retry_count,
                "transcript_last_checked_at": now,
                "transcript_failure_reason": reason,
                "next_transcript_retry_at": next_retry_at,
                "last_run_id": run_id,
                "updated_at": now,
            },
        },
    )


def mark_extraction_completed(
    collection: Collection,
    video_id: str,
    *,
    setup_count: int,
    run_id: str | None = None,
) -> None:
    now = utc_now()
    collection.update_one(
        {"video_id": video_id},
        {
            "$set": {
                "extraction_status": "completed",
                "last_extracted_at": now,
                "setup_count": setup_count,
                "last_run_id": run_id,
                "updated_at": now,
                "last_analysis_error": None,
            },
        },
    )


def mark_extraction_in_progress(
    collection: Collection,
    video_id: str,
    *,
    run_id: str | None = None,
) -> None:
    now = utc_now()
    existing = collection.find_one({"video_id": video_id}) or {}
    attempts = int(existing.get("analysis_attempt_count") or 0) + 1
    update_fields = {
        "extraction_status": "in_progress",
        "analysis_attempt_count": attempts,
        "last_selected_at": now,
        "selected_in_run_id": run_id,
        "last_run_id": run_id,
        "updated_at": now,
    }
    if existing.get("first_selected_at") is None:
        update_fields["first_selected_at"] = now

    collection.update_one({"video_id": video_id}, {"$set": update_fields})


def mark_extraction_failed(
    collection: Collection,
    video_id: str,
    *,
    reason: str | None = None,
    run_id: str | None = None,
) -> None:
    now = utc_now()
    collection.update_one(
        {"video_id": video_id},
        {
            "$set": {
                "extraction_status": "failed",
                "extraction_failure_reason": reason,
                "last_analysis_error": reason,
                "last_run_id": run_id,
                "updated_at": now,
            },
        },
    )


def select_videos_for_sync(
    collection: Collection,
    *,
    channel_id: str | None = None,
    sync_new_only: bool = False,
    retry_pending_transcripts: bool = False,
    retry_failed_extractions: bool = False,
    max_new_videos: int | None = None,
    eligible_video_ids: set[str] | None = None,
) -> list[dict]:
    """Return ingestion ledger docs eligible for transcript resolution."""
    now = utc_now()
    query = {"channel_id": channel_id} if channel_id else {}
    docs = list(collection.find(query))
    eligible: list[dict] = []
    new_count = 0

    for doc in docs:
        if (
            eligible_video_ids is not None
            and doc.get("video_id") not in eligible_video_ids
        ):
            continue

        extraction_status = doc.get("extraction_status", "not_started")
        if extraction_status == "completed":
            continue

        transcript_status = doc.get("transcript_status", "missing")
        discovered_at = doc.get("discovered_at")
        last_seen_at = doc.get("last_seen_at")
        is_new = bool(discovered_at and last_seen_at and discovered_at == last_seen_at)
        retry_at = doc.get("next_transcript_retry_at")
        retry_due = retry_at is None or retry_at <= now
        retry_eligible = (
            retry_pending_transcripts
            and transcript_status in {"missing", "requested", "failed"}
            and retry_due
        )
        extraction_retry_eligible = retry_failed_extractions and extraction_status in {
            "failed",
            "in_progress",
        }

        if sync_new_only:
            if extraction_status != "not_started" or not is_new:
                continue
            # A video with a non-default transcript status has already been
            # attempted and is not "new" even if extraction_status is still not_started.
            if transcript_status not in ("missing", None):
                continue
            if max_new_videos is not None and new_count >= max_new_videos:
                continue
            eligible.append(doc)
            new_count += 1
            continue

        if extraction_status == "not_started":
            if max_new_videos is None or new_count < max_new_videos:
                eligible.append(doc)
                new_count += 1
            continue

        if retry_eligible or extraction_retry_eligible:
            eligible.append(doc)

    eligible.sort(
        key=lambda doc: (
            doc.get("published_at") is None,
            doc.get("published_at")
            or doc.get("last_seen_at")
            or doc.get("discovered_at"),
        ),
        reverse=True,
    )
    return eligible


def upsert_setup(setup: TradeSetup, collection: Collection) -> str:
    """
    Upsert a single TradeSetup using atomic update_one with upsert=True.
    - If new: insert with full document using $setOnInsert for insert-only fields.
    - If existing: update non-lifecycle fields, append to history.
    - Never overwrites status if the engine has already acted on it.

    Returns: "inserted" | "updated"
    """
    now = utc_now()
    doc = setup.model_dump(mode="json")

    # First, try atomic upsert for new documents
    # If the document doesn't exist, this will create it atomically
    # If it exists, we'll need to re-fetch to handle engine-owned status preservation

    # Build insert-only fields (only applied on new document creation)
    insert_only_fields = {
        "_created_at": now,
        "status_history": [],
        "status": doc.get("status", SetupStatus.PENDING.value),
        "source": doc.get("source", {}),
        "asset": doc.get("asset", {}),
        "direction": doc.get("direction", Direction.LONG.value),
        "timeframe": doc.get("timeframe"),
        "expires_at": doc.get("expires_at"),
        "setup_id": setup.setup_id,
    }

    # Fields that should always be updated
    update_fields = {
        "updated_at": now,
        "extracted_at": now,
        "trigger_conditions": doc.get("trigger_conditions", []),
        "validation_conditions": doc.get("validation_conditions", []),
        "invalidation_conditions": doc.get("invalidation_conditions", []),
        "entry": doc.get("entry", {}),
        "targets": doc.get("targets", []),
        "stop_loss": doc.get("stop_loss", {}),
        "raw_quote": doc.get("raw_quote", ""),
        "confidence": doc.get("confidence", 3),
        "analyst_notes": doc.get("analyst_notes", ""),
        "quality_issues": doc.get("quality_issues", []),
        "extraction_context": doc.get("extraction_context", {}),
        "quality_gate_passed": doc.get("quality_gate_passed", False),
        "judge_verdict": doc.get("judge_verdict"),
        "judge_score": doc.get("judge_score"),
        "judge_assessments": doc.get("judge_assessments", []),
        "evidence_excerpt": doc.get("evidence_excerpt", ""),
        "review_trace": doc.get("review_trace", []),
    }

    # Attempt atomic upsert - this handles the insert case atomically
    result = collection.update_one(
        {"setup_id": setup.setup_id},
        {
            "$setOnInsert": insert_only_fields,
            "$set": update_fields,
        },
        upsert=True,
    )

    # Check if this was an insert or update.
    # PyMongo UpdateResult exposes upserted_id (not upserted_count).
    # upserted_id is set when a new document was created, None otherwise.
    if result.upserted_id is not None:
        logger.debug(
            f"Inserted setup {setup.setup_id} ({setup.asset.ticker} {setup.direction})"
        )
        return "inserted"

    # Document existed - we need to handle engine-owned status preservation
    # The atomic upsert above already updated the non-status fields,
    # but we need to check and potentially update status + add history

    # Fetch current state to check status
    existing = collection.find_one({"setup_id": setup.setup_id})
    if existing is None:
        # Shouldn't happen, but handle gracefully
        return "updated"

    current_status = existing.get("status", "")

    # Build history entry for this re-extraction
    if is_engine_owned_status(current_status):
        # Status unchanged - record that we re-extracted but didn't change status
        history_entry = {
            "timestamp": now,
            "old_status": current_status,
            "new_status": current_status,
            "changed_by": "pipeline_rerun",
            "notes": "Re-extracted from video",
        }
        # Don't update status - engine owns it
    else:
        # Can update status - use the helper
        new_status = doc.get("status", current_status)
        history_entry = build_status_history_entry(
            current_status,
            new_status,
            changed_by="pipeline_rerun",
            notes="Re-extracted from video",
            timestamp=now,
        )
        # Update status if it changed
        if new_status != current_status:
            collection.update_one(
                {"setup_id": setup.setup_id},
                {"$set": {"status": new_status}},
            )

    # Push history entry
    collection.update_one(
        {"setup_id": setup.setup_id},
        {"$push": {"status_history": history_entry}},
    )

    logger.debug(f"Updated setup {setup.setup_id} ({setup.asset.ticker})")
    return "updated"


def store_results(
    results: list[ExtractionResult],
    config: dict,
) -> dict:
    """
    Store all extraction results.
    Returns summary counts: inserted, updated, errors.
    """
    collection = get_collection(config)
    ensure_indexes(collection)

    counts = {"inserted": 0, "updated": 0, "errors": 0}

    for result in results:
        for setup in result.setups:
            try:
                action = upsert_setup(setup, collection)
                counts[action] = counts.get(action, 0) + 1
            except Exception as e:
                logger.error(f"Storage error for setup {setup.setup_id}: {e}")
                counts["errors"] += 1

    logger.info(
        f"Storage complete — "
        f"inserted: {counts['inserted']}, "
        f"updated: {counts['updated']}, "
        f"errors: {counts['errors']}"
    )
    return counts


def expire_old_setups(config: dict) -> int:
    """Mark setups as expired if they are older than expiry_days
    and still in pending/pending_review state.
    Returns count of expired setups.

    Uses per-document updates to record accurate old_status in history.
    """
    from datetime import timedelta

    collection = get_collection(config)
    expiry_days = config["storage"].get("setup_expiry_days", 30)
    now = utc_now()
    cutoff = now - timedelta(days=expiry_days)

    # Find stale pending/pending_review setups
    stale_setups = collection.find(
        {
            "status": {
                "$in": [SetupStatus.PENDING.value, SetupStatus.PENDING_REVIEW.value]
            },
            "extracted_at": {"$lt": cutoff},
        }
    )

    count = 0
    for doc in stale_setups:
        old_status = doc.get("status")
        history_entry = build_status_history_entry(
            old_status,
            SetupStatus.EXPIRED.value,
            changed_by="pipeline_expiry",
            notes=f"Auto-expired after {expiry_days} days",
            timestamp=now,
        )
        collection.update_one(
            {"setup_id": doc["setup_id"]},
            {
                "$set": {
                    "status": SetupStatus.EXPIRED.value,
                    "updated_at": now,
                },
                "$push": {"status_history": history_entry},
            },
        )
        count += 1

    if count:
        logger.info(f"Expired {count} old setups")
    return count


def skip_out_of_scope_pending_setups(config: dict) -> int:
    """Mark pending/pending_review setups outside the configured trade scope as skipped.
    This keeps older runs aligned with the current asset focus without touching
    already-triggered lifecycle states.

    Uses per-document updates to record accurate old_status in history.
    """
    allowed_tickers = sorted(get_allowed_trade_tickers(config))
    if not allowed_tickers:
        return 0

    collection = get_collection(config)
    now = utc_now()

    # Find out-of-scope pending/pending_review setups
    out_of_scope = collection.find(
        {
            "status": {
                "$in": [SetupStatus.PENDING.value, SetupStatus.PENDING_REVIEW.value]
            },
            "asset.ticker": {"$nin": allowed_tickers},
        }
    )

    count = 0
    for doc in out_of_scope:
        old_status = doc.get("status")
        history_entry = build_status_history_entry(
            old_status,
            SetupStatus.SKIPPED.value,
            changed_by="pipeline_scope_cleanup",
            notes=(
                "Skipped because current pipeline scope keeps only "
                f"{', '.join(allowed_tickers)} trade setups."
            ),
            timestamp=now,
        )
        collection.update_one(
            {"setup_id": doc["setup_id"]},
            {
                "$set": {
                    "status": SetupStatus.SKIPPED.value,
                    "quality_gate_passed": False,
                    "judge_verdict": "reject",
                    "updated_at": now,
                },
                "$push": {"status_history": history_entry},
                "$addToSet": {
                    "quality_issues": {
                        "code": "out_of_scope_asset",
                        "message": (
                            "Setup is outside the current trade scope and was skipped "
                            f"because only {', '.join(allowed_tickers)} trades are retained."
                        ),
                    }
                },
            },
        )
        count += 1

    if count:
        logger.info("Skipped %s out-of-scope pending setups", count)
    return count


def get_pending_setups(config: dict, min_confidence: int = 2) -> list[dict]:
    """
    Query for all pending setups ready for the trading engine.
    Returns plain dicts (engine format).
    """
    collection = get_collection(config)
    query = build_actionable_query(min_confidence=min_confidence)
    sort_spec = build_sort_order()
    docs = collection.find(query).sort(sort_spec[0][0], sort_spec[0][1])

    return [{k: v for k, v in doc.items() if k != "_id"} for doc in docs]


def get_stats(config: dict) -> dict:
    """Quick summary of what's in the trade_setups collection."""
    collection = get_collection(config)
    pipeline = [{"$group": {"_id": "$status", "count": {"$sum": 1}}}]
    by_status = {doc["_id"]: doc["count"] for doc in collection.aggregate(pipeline)}

    top_tickers = list(
        collection.aggregate(
            [
                {"$group": {"_id": "$asset.ticker", "count": {"$sum": 1}}},
                {"$sort": {"count": -1}},
                {"$limit": 10},
            ]
        )
    )

    return {
        "total": collection.count_documents({}),
        "by_status": by_status,
        "top_tickers": [{"ticker": d["_id"], "count": d["count"]} for d in top_tickers],
    }
