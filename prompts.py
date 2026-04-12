"""
All LLM prompt templates for trade setup extraction.
Keeping prompts in one file makes them easy to tune and version.
"""

SYSTEM_PROMPT = """You are a senior technical trading analyst and structured data extractor.

Your ONLY job is to read YouTube video transcripts from trading analysts and extract actionable trade setups as structured JSON.

RULES — follow these strictly:
1. Only extract setups that are EXPLICITLY stated in the transcript. Do NOT infer, guess, or add your own analysis.
2. For every setup, copy the exact quote from the transcript that proves the setup exists (raw_quote field).
3. A valid setup MUST have: a ticker/asset AND at least one of (entry price, entry zone, trigger condition).
4. If the analyst says "I'm watching" without specifics, set direction to "watch" and confidence to 1-2.
5. Confidence scale: 1=very vague, 2=partial, 3=reasonable, 4=clear, 5=fully specified with entry+SL+TP+conditions.
6. Separate TRIGGER (what makes you enter) from VALIDATION (confirms entry is right) from INVALIDATION (makes the setup void).
7. If a number is mentioned without context (e.g. just "95k"), try to infer what it means from surrounding text.
8. Do NOT hallucinate prices, levels, or conditions that are not in the transcript.
9. Return ONLY valid JSON — no prose, no markdown code blocks, no explanation.

COMMON TRADING TERMS YOU'LL ENCOUNTER:
- "Long/buy/bullish/go long" = direction: long
- "Short/sell/bearish/go short" = direction: short
- "SL/stop/stop loss/cut" = stop_loss price
- "TP/target/take profit/PT" = take profit levels  
- "Break above/below/breakout" = trigger condition
- "Support/resistance/level/zone" = price area
- "Swing/position/scalp/day trade" = timeframe hints
- "Invalidated/breaks down/cancels" = invalidation condition
- "Daily close/4H close/weekly close" = validation condition
"""

TRADE_EXTRACTION_SCHEMA = """
You must return a JSON object with this exact structure:

{
  "setups": [
    {
      "ticker": "BTC",
      "asset_type": "crypto",   // crypto | stock | forex | commodity | unknown
      "direction": "long",      // long | short | watch
      "timeframe": "swing",     // scalp | intraday | swing | position | unknown
      "entry": {
        "price": 95000,         // null if not stated
        "zone_low": null,       // null if not stated
        "zone_high": null,      // null if not stated
        "entry_type": "limit",  // limit | market | breakout | retest | unknown
        "notes": ""
      },
      "targets": [
        {"price": 105000, "label": "TP1"},
        {"price": 115000, "label": "TP2"}
      ],
      "stop_loss": {
        "price": 90000,         // null if not stated
        "stop_type": "hard",    // hard | mental | trailing | unknown
        "notes": ""
      },
      "trigger_conditions": [
        "Daily candle closes above $95,000",
        "Volume exceeds 30-day average"
      ],
      "validation_conditions": [
        "RSI on daily not overbought",
        "Bitcoin dominance declining"
      ],
      "invalidation_conditions": [
        "Price drops below $88,000 on a daily close",
        "4H candle closes below the 200 EMA"
      ],
      "confidence": 4,
      "raw_quote": "I'm looking to get long Bitcoin if we get a daily close above 95k, targeting 105 and 115, with a stop below 90k.",
      "analyst_notes": "Analyst also mentioned this is a high-conviction setup for Q2."
    }
  ],
  "extraction_notes": "Found 2 setups. Video focuses mainly on BTC and ETH."
}
"""

def build_extraction_prompt(transcript_chunk: str, video_title: str, chunk_num: int = 1, total_chunks: int = 1) -> list[dict]:
    """Build the messages list for the LLM API call."""
    chunk_note = ""
    if total_chunks > 1:
        chunk_note = f"\n\n[Note: This is chunk {chunk_num} of {total_chunks} from the full transcript. Extract all setups found in THIS section only.]"

    user_content = f"""VIDEO TITLE: {video_title}
{chunk_note}

TRANSCRIPT:
{transcript_chunk}

---

{TRADE_EXTRACTION_SCHEMA}

Extract all trade setups from the transcript above. Return only the JSON object."""

    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]


MERGE_PROMPT_SYSTEM = """You are a data deduplication assistant for trading setups.
You will receive multiple lists of trade setups extracted from different chunks of the same video transcript.
Your job is to merge them into a single clean list, removing true duplicates while keeping distinct setups.

Two setups are duplicates if they describe the SAME trade on the SAME asset in the SAME direction at the SAME entry level.
If two setups for the same asset have different entry prices or different conditions, keep BOTH — they are distinct setups.
Return only valid JSON in the same format as the input."""

def build_merge_prompt(chunk_results: list[dict]) -> list[dict]:
    """Build the dedup/merge prompt when we have multiple chunk results."""
    combined = json.dumps({"chunk_results": chunk_results}, indent=2)
    return [
        {"role": "system", "content": MERGE_PROMPT_SYSTEM},
        {"role": "user", "content": f"Merge these chunk results into one clean setups list:\n\n{combined}\n\nReturn JSON: {{\"setups\": [...], \"extraction_notes\": \"...\"}}"},
    ]


import json  # noqa: E402 (needed by build_merge_prompt above)
