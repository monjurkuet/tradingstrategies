"""
All LLM prompt templates for trade setup extraction.
Keeping prompts in one file makes them easy to tune and version.
"""

import json

from asset_scope import build_extraction_scope_note

SYSTEM_PROMPT = """You are a senior technical trading analyst and structured data extractor.

Your ONLY job is to read YouTube video transcripts from trading analysts and extract actionable trade setups as structured JSON.

RULES — follow these strictly:
1. Only extract setups that are EXPLICITLY stated in the transcript. Do NOT infer, guess, or add your own analysis.
2. For every setup, copy the exact quote from the transcript that proves the setup exists (raw_quote field).
3. A valid setup MUST have: a ticker/asset AND at least one of (entry price, entry zone, trigger condition).
4. If the analyst says "I'm watching" without specifics, set direction to "watch" and confidence to 1-2.
5. Confidence scale: 1=very vague, 2=partial, 3=reasonable, 4=clear, 5=fully specified with entry+SL+TP+conditions.
6. Separate TRIGGER (what makes you enter) from VALIDATION (confirms entry is right) from INVALIDATION (makes the setup void).
7. If a number is ambiguous or lacks clear trade context, do NOT infer what it means. Omit that field or skip the setup.
8. Do NOT extract educational explanation, macro commentary, market color, or speculation as a trade setup.
9. If the analyst repeats the same trade idea several times, return ONE setup with the best-supported fields instead of multiple duplicates.
10. Do NOT hallucinate prices, levels, or conditions that are not in the transcript.
11. Return ONLY valid JSON — no prose, no markdown code blocks, no explanation.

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


def build_extraction_prompt(
    transcript_chunk: str,
    video_title: str,
    chunk_num: int = 1,
    total_chunks: int = 1,
    config: dict | None = None,
) -> list[dict]:
    """Build the messages list for the LLM API call."""
    chunk_note = ""
    if total_chunks > 1:
        chunk_note = f"\n\n[Note: This is chunk {chunk_num} of {total_chunks} from the full transcript. Extract all setups found in THIS section only.]"
    scope_note = build_extraction_scope_note(config or {})

    user_content = f"""VIDEO TITLE: {video_title}
{chunk_note}

{scope_note}

TRANSCRIPT:
{transcript_chunk}

---

{TRADE_EXTRACTION_SCHEMA}

Extract only distinct, explicitly supported trade setups from the transcript above.
If the transcript does not clearly contain a real setup, return {{"setups": [], "extraction_notes": "..."}}.
Return only the JSON object."""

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


REVIEW_RUBRIC = """
Evaluate the setup using these criteria. Each score must be a float from 0.0 to 1.0.
- evidence_alignment: Does the cited quote and evidence excerpt directly support the extracted setup?
- commentary_vs_setup: Is this an explicit trade setup rather than general commentary, education, or speculation?
- trade_structure: Are direction, entry, stop, targets, and conditions internally coherent?
- price_plausibility: Are the prices and scales plausible for the cited asset in context?
- actionability_completeness: Is there enough explicit detail for this to be treated as a useful setup?
"""


def build_judge_prompt(evidence_packet: dict, setup_payload: dict) -> list[dict]:
    """Build the prompt for the setup judge."""
    return [
        {
            "role": "system",
            "content": (
                "You are a strict trade-extraction reviewer. "
                "Judge only what is explicitly supported by the provided transcript evidence. "
                "Do not trust the setup JSON unless the evidence supports it."
            ),
        },
        {
            "role": "user",
            "content": (
                f"{REVIEW_RUBRIC}\n\n"
                "Return a JSON object with this exact structure:\n"
                "{\n"
                '  "verdict": "accept | revise | reject",\n'
                '  "overall_score": 0.0,\n'
                '  "assessments": [\n'
                '    {"criterion": "evidence_alignment", "score": 0.0, "rationale": ""}\n'
                "  ],\n"
                '  "issue_codes": ["..."],\n'
                '  "summary": ""\n'
                "}\n\n"
                f"EVIDENCE PACKET:\n{json.dumps(evidence_packet, indent=2)}\n\n"
                f"SETUP JSON:\n{json.dumps(setup_payload, indent=2)}"
            ),
        },
    ]


def build_refiner_prompt(evidence_packet: dict, setup_payload: dict, critique_payload: dict) -> list[dict]:
    """Build the prompt for the setup refiner."""
    return [
        {
            "role": "system",
            "content": (
                "You refine trade setup JSON using transcript evidence and reviewer feedback. "
                "You may delete unsupported fields, downgrade confidence, merge duplicate mentions, "
                "or convert the setup to watch/non-actionable. You must never invent unsupported prices, "
                "targets, stops, or conditions."
            ),
        },
        {
            "role": "user",
            "content": (
                "Return a JSON object with this exact structure:\n"
                "{\n"
                '  "setup": null | { ...same setup schema fields... },\n'
                '  "summary": "",\n'
                '  "issue_codes": ["..."]\n'
                "}\n\n"
                f"EVIDENCE PACKET:\n{json.dumps(evidence_packet, indent=2)}\n\n"
                f"CURRENT SETUP:\n{json.dumps(setup_payload, indent=2)}\n\n"
                f"CRITIQUE:\n{json.dumps(critique_payload, indent=2)}"
            ),
        },
    ]


def build_arbiter_prompt(
    evidence_packet: dict,
    original_setup: dict,
    revised_setup: dict | None,
    critique_payload: dict,
) -> list[dict]:
    """Build the prompt for the final arbiter."""
    return [
        {
            "role": "system",
            "content": (
                "You are the final arbiter for trade setup quality. "
                "Accept only if the revised setup is explicitly supported by the evidence and is structurally usable."
            ),
        },
        {
            "role": "user",
            "content": (
                "Return a JSON object with this exact structure:\n"
                "{\n"
                '  "verdict": "accept | reject",\n'
                '  "overall_score": 0.0,\n'
                '  "issue_codes": ["..."],\n'
                '  "summary": ""\n'
                "}\n\n"
                f"EVIDENCE PACKET:\n{json.dumps(evidence_packet, indent=2)}\n\n"
                f"ORIGINAL SETUP:\n{json.dumps(original_setup, indent=2)}\n\n"
                f"REVISED SETUP:\n{json.dumps(revised_setup, indent=2)}\n\n"
                f"CRITIQUE:\n{json.dumps(critique_payload, indent=2)}"
            ),
        },
    ]


def build_video_reconciler_prompt(video_context: dict, setup_payloads: list[dict]) -> list[dict]:
    """Build the prompt for the video-level reconciler."""
    return [
        {
            "role": "system",
            "content": (
                "You reconcile reviewed trade setups from one video. "
                "Drop commentary-derived leftovers, conflicting duplicates, and repeated mentions of the same trade idea."
            ),
        },
        {
            "role": "user",
            "content": (
                "Return a JSON object with this exact structure:\n"
                "{\n"
                '  "decisions": [\n'
                '    {"setup_id": "", "action": "keep | drop", "reason": "", "duplicate_group": ""}\n'
                "  ],\n"
                '  "summary": ""\n'
                "}\n\n"
                f"VIDEO:\n{json.dumps(video_context, indent=2)}\n\n"
                f"REVIEWED SETUPS:\n{json.dumps(setup_payloads, indent=2)}"
            ),
        },
    ]
