#!/usr/bin/env python3
"""Manual verification and DB update for monitoring setups."""

import sys

sys.path.insert(0, "/root/codebase/vhd/tradeextract/files")

from datetime import datetime

import httpx
from dotenv import load_dotenv

from config import load_config
from storage import get_collection

load_dotenv()

# Get BTC price
btc_price = None
try:
    with httpx.Client(timeout=10) as c:
        r = c.get(
            "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=usd"
        )
        btc_price = r.json()["bitcoin"]["usd"]
except Exception as e:
    print(f"[WARN] Could not get BTC price: {e}")

print(
    f"Current BTC price: ${btc_price:,.0f}"
    if btc_price
    else "Could not determine BTC price"
)

cfg = load_config()
coll = get_collection(cfg)

monitoring = list(coll.find({"status": "monitoring"}).sort("created_at", -1))

print()
print("=" * 65)
print("  MONITORING SETUPS — MANUAL VERIFICATION")
print("=" * 65)

for i, s in enumerate(monitoring):
    entry = s.get("entry", {})
    ep = entry.get("price")
    zl = entry.get("zone_low")
    zh = entry.get("zone_high")
    if ep:
        eprice = f"${ep:,.0f}"
    elif zl and zh:
        eprice = f"${zl:,.0f}-${zh:,.0f}"
    elif zl:
        eprice = f"${zl:,.0f}-?"
    else:
        eprice = "no price"
    tps = [f"${t['price']:,.0f}" for t in s.get("targets", [])]
    triggers = s.get("trigger_conditions", [])
    vid = s.get("source", {}).get("video_id", "")[:12]
    vdate = s.get("source", {}).get("published_at", "")[:10]
    channel = s.get("source", {}).get("channel_title", "?")[:22]
    full_id = s["setup_id"]
    sid = full_id[:12]
    conf = s.get("confidence")
    sl = s.get("stop_loss", {}).get("price")

    print(f"\nSETUP {i + 1} [{sid}...]")
    print(f"  {s['asset']['ticker']} {s['direction'].upper():5}  Entry: {eprice}")
    print(f"  TPs: {', '.join(tps) or 'none'}")
    print(f"  SL:  {'NOT DEFINED' if not sl else f'${sl:,.0f}'}")
    print(f"  Conf: {conf}/5  |  {channel} ({vdate})")
    print(f"  Triggers: {triggers[:2]}")

    if btc_price:
        ts = " ".join(triggers).lower()
        if "above" in ts and "71" in ts:
            status = "TRIGGERED" if btc_price > 71000 else "NOT_TRIGGERED"
            print(f"  → BTC=${btc_price:,.0f} | Close ABOVE $71K: {status}")
        elif "below" in ts and ("68" in ts or "68714" in ts or "68,714" in ts):
            status = "TRIGGERED" if btc_price < 68714 else "NOT_TRIGGERED"
            print(f"  → BTC=${btc_price:,.0f} | Close BELOW $68,714: {status}")
        elif "support" in ts:
            if btc_price > 71000:
                print(f"  → BTC=${btc_price:,.0f} | SUPPORT HELD (above $71K zone)")
            elif btc_price > 70000:
                print(f"  → BTC=${btc_price:,.0f} | In/support of $70.5K-$71K zone")
            else:
                print(f"  → BTC=${btc_price:,.0f} | Below support zone")
        else:
            print(f"  → BTC=${btc_price:,.0f}")

print()
print("=" * 65)
print("  MANUAL VERDICTS")
print("=" * 65)

verdicts = []

for i, s in enumerate(monitoring):
    entry = s.get("entry", {})
    triggers = s.get("trigger_conditions", [])
    ts = " ".join(triggers).lower() if triggers else ""
    sl = s.get("stop_loss", {}).get("price")
    tps = [f"${t['price']:,.0f}" for t in s.get("targets", [])]
    full_id = s["setup_id"]
    sid = full_id[:12]

    ep = entry.get("price") or entry.get("zone_low")
    zh = entry.get("zone_high")

    verdict = ""
    action = ""
    new_status = None

    if "below" in ts and ("68" in ts or "68714" in ts or "68,714" in ts):
        # SHORT setups from ECKrown Apr 7 - trigger: close below $68,714
        verdict = "NOT TRIGGERED — BTC=$78,693 is well above $68,714. Bear thesis not materialized."
        action = "SKIP"
        new_status = "skipped"
    elif "support" in ts and "71" in ts:
        # LONG support zone $70.5K-$71K → $85K target (ChartChampions Apr 11)
        verdict = "SUPPORT HELD — BTC=$78,693 is well above $71K. Target $85K."
        action = "ACTIVATE AS PENDING (entry window passed, but valid if entering now with SL=$69,500)"
        new_status = None  # keep as monitoring
    elif "above" in ts and "71" in ts:
        # LONG @ $71K → $80K target (ECKrown Apr 9)
        verdict = (
            "TRIGGERED — BTC=$78,693 is above $71K. $4K+ move captured. Target $80K."
        )
        action = "MONITOR for continuation — entry window passed, valid for position management"
        new_status = None  # keep as monitoring

    verdicts.append((full_id, verdict, action, new_status))
    print(f"\nSETUP {i + 1} [{sid}...]: {verdict}")
    print(f"  → {action}")

print()
print("=" * 65)
print("  APPLYING VERDICTS TO DATABASE")
print("=" * 65)

for full_id, verdict, action, new_status in verdicts:
    sid_short = full_id[:12]
    if new_status:
        result = coll.update_one(
            {"setup_id": full_id},
            {
                "$set": {
                    "status": new_status,
                    "quality_gate_passed": False,
                    "updated_at": datetime.utcnow(),
                    "manual_verification": verdict,
                    "manual_action": action,
                }
            },
        )
        print(
            f"  {sid_short}: {new_status.upper()} (matched={result.matched_count}, modified={result.modified_count})"
        )
    else:
        result = coll.update_one(
            {"setup_id": full_id},
            {
                "$set": {
                    "updated_at": datetime.utcnow(),
                    "manual_verification": verdict,
                    "manual_action": action,
                }
            },
        )
        print(f"  {sid_short}: MONITORING (annotated: {action[:60]})")

print()
print("=" * 65)
print("  FINAL DATABASE STATE")
print("=" * 65)

stats = {
    "pending": coll.count_documents({"status": "pending"}),
    "monitoring": coll.count_documents({"status": "monitoring"}),
    "skipped": coll.count_documents({"status": "skipped"}),
    "hit_tp": coll.count_documents({"status": "hit_tp"}),
    "total": coll.count_documents({}),
}
print(f"""
  Total setups: {stats["total"]}
  PENDING:     {stats["pending"]} (actionable — engine executes)
  MONITORING:   {stats["monitoring"]} (conditional — manual review)
  SKIPPED:      {stats["skipped"]}
  HIT_TP:       {stats["hit_tp"]}
""")

# Show remaining monitoring setups
remaining_mon = list(coll.find({"status": "monitoring"}).sort("created_at", -1))
if remaining_mon:
    print("  Remaining MONITORING setups:")
    for s in remaining_mon:
        entry = s.get("entry", {})
        ep = entry.get("price") or entry.get("zone_low")
        zh = entry.get("zone_high")
        eprice = f"${ep:,.0f}" + (f"-${zh:,.0f}" if zh else "")
        tps = ", ".join(f"${t['price']:,.0f}" for t in s.get("targets", [])) or "none"
        action = s.get("manual_action", "")[:55]
        print(
            f"    [{s['setup_id'][:12]}] {s['asset']['ticker']} {s['direction']} @{eprice} | TPs: {tps}"
        )
        print(f"      → {action}")
