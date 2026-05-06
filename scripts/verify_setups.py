#!/usr/bin/env python3
"""Manual verification of monitoring setups."""

import httpx
from dotenv import load_dotenv

from config import load_config
from storage import get_collection

load_dotenv()

try:
    r = httpx.get("https://blockchain.datasolved.org/api/v1/markets/BTC", timeout=10)
    price = r.json().get("current_price", 0)
except Exception:
    try:
        r2 = httpx.get(
            "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=usd",
            timeout=10,
        )
        price = r2.json()["bitcoin"]["usd"]
    except Exception as e:
        print(f"Could not get BTC price: {e}")
        price = None

if price:
    print(f"Current BTC price: ${price:,.0f}\n")
else:
    print("Could not determine BTC price\n")

cfg = load_config()
coll = get_collection(cfg)

monitoring = list(coll.find({"status": "monitoring"}).sort("created_at", -1))
pending = list(coll.find({"status": "pending"}).sort("created_at", -1))

print("=" * 60)
print("  MONITORING SETUPS (conditional - need manual activation)")
print("=" * 60)

if not monitoring:
    print("  No monitoring setups.")
else:
    for i, s in enumerate(monitoring):
        entry = s.get("entry", {})
        ep = entry.get("price")
        zone_low = entry.get("zone_low")
        zone_high = entry.get("zone_high")
        if ep:
            eprice_str = f"${ep:,.0f}"
        elif zone_low and zone_high:
            eprice_str = f"${zone_low:,.0f}-${zone_high:,.0f}"
        elif zone_low:
            eprice_str = f"${zone_low:,.0f}-?"
        else:
            eprice_str = "no entry price"
        tps = [f"${t['price']:,.0f}" for t in s.get("targets", [])]
        triggers = s.get("trigger_conditions", [])
        vid = s.get("source", {}).get("video_id", "")
        vdate = s.get("source", {}).get("published_at", "")[:10]
        channel = s.get("source", {}).get("channel_title", "?")
        setup_id = s.get("setup_id", "")[:12]
        raw_quote = s.get("raw_quote", "")[:200]
        sl = s.get("stop_loss", {}).get("price")
        conf = s.get("confidence")

        print(f"\nSETUP {i + 1}: [{setup_id}]")
        print(f"  Channel: {channel} ({vdate})")
        print(f"  Video:   {vid}")
        print(
            f"  {s['asset']['ticker']} {s['direction'].upper():5}  Entry: {eprice_str}"
        )
        print(f"  TPs:     {', '.join(tps) or 'none'}")
        print(f"  SL:      {'NOT DEFINED' if not sl else f'${sl:,.0f}'}")
        print(f"  Conf:    {conf}/5")
        print("  Triggers:")
        for t in triggers:
            print(f"    - {t}")
        print(f"  Quote:   {raw_quote}")

        if price:
            trigger_str = " ".join(triggers).lower()
            if "71,000" in trigger_str or (
                "71" in trigger_str and "above" in trigger_str
            ):
                if "above" in trigger_str:
                    status = "TRIGGERED" if price > 71000 else "NOT TRIGGERED"
                    print(f"  [BTC=${price:,.0f}] Close ABOVE $71K trigger: {status}")
            elif "68,714" in trigger_str or ("68714" in trigger_str):
                status = "TRIGGERED" if price < 68714 else "NOT TRIGGERED"
                print(f"  [BTC=${price:,.0f}] Close BELOW $68,714 trigger: {status}")
            else:
                print(f"  [BTC=${price:,.0f}] Cannot determine trigger state")

print("\n" + "=" * 60)
print("  PENDING SETUPS (actionable - engine should execute)")
print("=" * 60)

if not pending:
    print("  No pending setups.")
else:
    for i, s in enumerate(pending):
        entry = s.get("entry", {})
        ep = entry.get("price")
        zone_low = entry.get("zone_low")
        zone_high = entry.get("zone_high")
        if ep:
            eprice_str = f"${ep:,.0f}"
        elif zone_low and zone_high:
            eprice_str = f"${zone_low:,.0f}-${zone_high:,.0f}"
        elif zone_low:
            eprice_str = f"${zone_low:,.0f}-?"
        else:
            eprice_str = "no entry price"
        tps = [f"${t['price']:,.0f}" for t in s.get("targets", [])]
        sl = s.get("stop_loss", {}).get("price")
        conf = s.get("confidence")
        vid = s.get("source", {}).get("video_id", "")[:12]
        vdate = s.get("source", {}).get("published_at", "")[:10]
        channel = s.get("source", {}).get("channel_title", "?")[:20]

        sl_str = "NOT DEFINED" if not sl else f"${sl:,.0f}"
        print(f"\nSETUP {i + 1}: {s['setup_id'][:12]} | {channel} ({vdate})")
        print(
            f"  {s['asset']['ticker']} {s['direction'].upper():5}  Entry: {eprice_str}"
        )
        print(f"  SL: {sl_str}  TPs: {', '.join(tps) or 'none'}  Conf: {conf}/5")

print()
