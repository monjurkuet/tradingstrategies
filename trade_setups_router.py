"""Trade Setups API Router — exposes extracted setups to the trading engine.

Usage in main.py:
    from trade_setups_router import router as trade_setups_router
    app.include_router(trade_setups_router)
"""

from datetime import datetime  # noqa: F401 — required by test patches, not used in router logic
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from pymongo import MongoClient, DESCENDING

from config import load_config
from setup_state import (
    SetupStatus,
    build_status_history_entry,
    can_transition,
    utc_now,
)

router = APIRouter(prefix="/api/v1/trade-setups", tags=["Trade Setups"])


def get_collection():
    config = load_config()
    client = MongoClient(config["storage"]["mongodb_url"])
    db = client[config["storage"]["database"]]
    return db[config["storage"]["collection"]]


def clean_doc(doc: dict) -> dict:
    """Remove MongoDB _id and make JSON-serializable."""
    doc.pop("_id", None)
    return doc


# ── Request / Response models ──────────────────────────────────────────────────


class StatusUpdate(BaseModel):
    status: str
    changed_by: str = "engine"
    notes: Optional[str] = None


# ── Endpoints ──────────────────────────────────────────────────────────────────


@router.get("/")
def list_setups(
    status: Optional[str] = Query(
        None, description="Filter by status (e.g. pending, active)"
    ),
    ticker: Optional[str] = Query(
        None, description="Filter by asset ticker (e.g. BTC)"
    ),
    direction: Optional[str] = Query(None, description="long | short | watch"),
    channel: Optional[str] = Query(None, description="Filter by channel_id"),
    quality_gate_passed: Optional[bool] = Query(
        None, description="Filter by review quality gate result"
    ),
    min_confidence: int = Query(2, ge=1, le=5),
    limit: int = Query(50, le=200),
    skip: int = Query(0, ge=0),
):
    """
    List trade setups. Primary endpoint for the trading engine to fetch pending setups.

    Example: GET /api/v1/trade-setups/?status=pending&min_confidence=3
    """
    collection = get_collection()
    query: dict = {"confidence": {"$gte": min_confidence}}

    if status:
        query["status"] = status
    if ticker:
        query["asset.ticker"] = ticker.upper()
    if direction:
        query["direction"] = direction.lower()
    if channel:
        query["source.channel_id"] = channel
    if quality_gate_passed is not None:
        query["quality_gate_passed"] = quality_gate_passed

    cursor = (
        collection.find(query)
        .sort("source.published_at", DESCENDING)
        .skip(skip)
        .limit(limit)
    )

    docs = [clean_doc(doc) for doc in cursor]
    total = collection.count_documents(query)

    return {
        "total": total,
        "returned": len(docs),
        "skip": skip,
        "limit": limit,
        "setups": docs,
    }


@router.get("/stats/summary")
def get_stats():
    """Summary of all trade setups — useful for dashboards."""
    collection = get_collection()

    by_status = list(
        collection.aggregate([{"$group": {"_id": "$status", "count": {"$sum": 1}}}])
    )
    by_judge_verdict = list(
        collection.aggregate(
            [{"$group": {"_id": "$judge_verdict", "count": {"$sum": 1}}}]
        )
    )
    by_ticker = list(
        collection.aggregate(
            [
                {"$group": {"_id": "$asset.ticker", "count": {"$sum": 1}}},
                {"$sort": {"count": -1}},
                {"$limit": 15},
            ]
        )
    )
    by_channel = list(
        collection.aggregate(
            [
                {"$group": {"_id": "$source.channel_title", "count": {"$sum": 1}}},
                {"$sort": {"count": -1}},
            ]
        )
    )

    return {
        "total_setups": collection.count_documents({}),
        "quality_gate_passed": collection.count_documents(
            {"quality_gate_passed": True}
        ),
        "by_status": {d["_id"]: d["count"] for d in by_status},
        "by_judge_verdict": {d["_id"]: d["count"] for d in by_judge_verdict},
        "top_tickers": [{"ticker": d["_id"], "count": d["count"]} for d in by_ticker],
        "by_channel": [{"channel": d["_id"], "count": d["count"]} for d in by_channel],
    }


@router.get("/export/json")
def export_json(
    status: Optional[str] = Query("pending"),
    min_confidence: int = Query(3),
    quality_gate_passed: bool = Query(True),
):
    """
    Export setups as a clean JSON array — for the trading engine to bulk-load.
    Returns the minimal engine dict (entry, targets, stop, conditions, status).
    """
    collection = get_collection()
    query: dict = {"confidence": {"$gte": min_confidence}}
    if status:
        query["status"] = status
    query["quality_gate_passed"] = quality_gate_passed

    cursor = collection.find(query).sort("source.published_at", DESCENDING)

    engine_setups = []
    for doc in cursor:
        engine_setups.append(
            {
                "setup_id": doc.get("setup_id"),
                "ticker": doc.get("asset", {}).get("ticker"),
                "direction": doc.get("direction"),
                "entry_price": doc.get("entry", {}).get("price"),
                "entry_zone": [
                    doc.get("entry", {}).get("zone_low"),
                    doc.get("entry", {}).get("zone_high"),
                ],
                "targets": doc.get("targets", []),
                "stop_loss_price": doc.get("stop_loss", {}).get("price"),
                "trigger_conditions": doc.get("trigger_conditions", []),
                "validation_conditions": doc.get("validation_conditions", []),
                "invalidation_conditions": doc.get("invalidation_conditions", []),
                "confidence": doc.get("confidence"),
                "status": doc.get("status"),
                "expires_at": doc.get("expires_at"),
                "source_video": doc.get("source", {}).get("video_url"),
                "raw_quote": doc.get("raw_quote", ""),
            }
        )

    return {"count": len(engine_setups), "setups": engine_setups}


@router.get("/{setup_id}")
def get_setup(setup_id: str):
    """Get a single setup by its ID."""
    collection = get_collection()
    doc = collection.find_one({"setup_id": setup_id})
    if not doc:
        raise HTTPException(status_code=404, detail=f"Setup {setup_id} not found")
    return clean_doc(doc)


@router.patch("/{setup_id}/status")
def update_status(setup_id: str, body: StatusUpdate):
    """
    Update the lifecycle status of a setup.
    Called by the trading engine when a trigger fires, TP is hit, etc.

    Valid statuses: pending_review | pending | triggered | active | hit_tp | hit_sl | invalidated | expired | skipped
    """
    # Validate status is a valid SetupStatus enum value
    try:
        new_status = SetupStatus(body.status)
    except ValueError:
        valid_statuses = [s.value for s in SetupStatus]
        raise HTTPException(
            status_code=400,
            detail=f"Invalid status: {body.status}. Valid: {valid_statuses}",
        )

    collection = get_collection()
    doc = collection.find_one({"setup_id": setup_id})
    if not doc:
        raise HTTPException(status_code=404, detail=f"Setup {setup_id} not found")

    old_status = doc.get("status", "unknown")

    # Validate transition is allowed
    if not can_transition(old_status, new_status):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid transition from {old_status} to {new_status.value}",
        )

    now = utc_now()

    history_entry = build_status_history_entry(
        old_status,
        new_status,
        changed_by=body.changed_by,
        notes=body.notes,
    )

    collection.update_one(
        {"setup_id": setup_id},
        {
            "$set": {"status": new_status.value, "updated_at": now},
            "$push": {"status_history": history_entry},
        },
    )

    # API response serializes datetime to ISO string for JSON
    return {
        "setup_id": setup_id,
        "old_status": old_status,
        "new_status": new_status.value,
        "updated_at": now.isoformat(),
    }
