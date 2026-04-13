"""Phase 4 — Store and manage trade setups in MongoDB.
Upsert strategy ensures safe re-runs. Version history is always preserved.
"""

import logging
from datetime import datetime
from typing import Optional

from asset_scope import get_allowed_trade_tickers
from pymongo import MongoClient, ASCENDING, DESCENDING
from pymongo.collection import Collection

from schema import Direction, ExtractionResult, SetupStatus, TradeSetup
from storage_queries import build_actionable_query, build_sort_order, build_expired_query
from setup_state import (
    build_status_history_entry,
    is_engine_owned_status,
    utc_now,
)

logger = logging.getLogger(__name__)


def get_collection(config: dict) -> Collection:
    client = MongoClient(config["storage"]["mongodb_url"])
    db = client[config["storage"]["database"]]
    return db[config["storage"]["collection"]]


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
        collection.create_index([
            ("status", ASCENDING),
            ("quality_gate_passed", ASCENDING),
            ("confidence", DESCENDING),
        ])
        logger.info("MongoDB indexes ensured")
    except Exception as e:
        logger.warning(f"Index creation warning: {e}")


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

    # Check if this was an insert (upserted_count > 0) or update (matched_count > 0)
    if result.upserted_count > 0 or result.upserted_id is not None:
        # New document was inserted atomically
        logger.debug(f"Inserted setup {setup.setup_id} ({setup.asset.ticker} {setup.direction})")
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
    stale_setups = collection.find({
        "status": {"$in": [SetupStatus.PENDING.value, SetupStatus.PENDING_REVIEW.value]},
        "extracted_at": {"$lt": cutoff},
    })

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
            }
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
    out_of_scope = collection.find({
        "status": {"$in": [SetupStatus.PENDING.value, SetupStatus.PENDING_REVIEW.value]},
        "asset.ticker": {"$nin": allowed_tickers},
    })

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
            }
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

    return [
        {k: v for k, v in doc.items() if k != "_id"}
        for doc in docs
    ]


def get_stats(config: dict) -> dict:
    """Quick summary of what's in the trade_setups collection."""
    collection = get_collection(config)
    pipeline = [
        {"$group": {"_id": "$status", "count": {"$sum": 1}}}
    ]
    by_status = {doc["_id"]: doc["count"] for doc in collection.aggregate(pipeline)}
    
    top_tickers = list(collection.aggregate([
        {"$group": {"_id": "$asset.ticker", "count": {"$sum": 1}}},
        {"$sort": {"count": -1}},
        {"$limit": 10},
    ]))

    return {
        "total": collection.count_documents({}),
        "by_status": by_status,
        "top_tickers": [{"ticker": d["_id"], "count": d["count"]} for d in top_tickers],
    }
