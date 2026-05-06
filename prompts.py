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
8. Do NOT extract educational explanation, tutorial/demo/framework content, macro commentary, market color, or speculation as a trade setup.
   - REJECT videos from "TA 101" or educational series - these are lessons, not actionable trades
   - REJECT generic strategy rules like "how to trade opening range breakouts" unless anchored to current market levels
   - REJECT example trades used for teaching purposes
9. Do NOT extract historical recap of a trade already taken, a plan attributed to weeks earlier / a prior video, or existing-position narration unless the speaker gives a NEW add, re-entry, or fresh invalidation/management decision in this video.
   - WATCH FOR PAST TENSE: "I followed my plan", "it worked perfectly", "I took the trade at..." = REJECT
   - "I'm already long from..." = existing position, NOT a fresh setup unless new add/re-entry given
   - Victory laps and retrospective recaps are NOT fresh setups
10. For BTC scope, do NOT convert generic strategy rules into BTC setups unless the quote or local context explicitly anchors the idea to Bitcoin.
    - If video discusses "NQ" or "Nasdaq" or generic examples, do NOT hallucinate BTC
    - Check that the asset mentioned in transcript matches the scope
11. If the analyst repeats the same trade idea several times, return ONE setup with the best-supported fields instead of multiple duplicates.
12. Do NOT hallucinate prices, levels, or conditions that are not in the transcript.
13. Return ONLY valid JSON — no prose, no markdown code blocks, no explanation.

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

TRADE_EXTRACTION_SCHEMA = """You must return a JSON object with this exact structure:

{
 "setups": [
  {
  "ticker": "BTC",
  "asset_type": "crypto", // crypto | stock | forex | commodity | unknown
  "direction": "long", // long | short | watch
  "timeframe": "swing", // scalp | intraday | swing | position | unknown
  "setup_type": "immediate", // immediate | conditional -- USE CONDITIONAL IF TRIGGER CONDITIONS MUST BE MET FIRST
  "entry": {
   "price": 95000, // null if not stated
   "zone_low": null, // null if not stated
   "zone_high": null, // null if not stated
   "entry_type": "limit", // limit | market | breakout | retest | unknown
   "notes": ""
  },
  "targets": [
   {"price": 105000, "label": "TP1"},
   {"price": 115000, "label": "TP2"}
  ],
  "stop_loss": {
   "price": 90000, // null if not stated
   "stop_type": "hard", // hard | mental | trailing | unknown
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

SETUP TYPE GUIDANCE:
- Use "immediate" when the analyst is recommending entry now or at a specific price level
- Use "conditional" when the analyst describes a setup that REQUIRES a trigger condition first
- Examples of conditional: "If we break above $76k, I'm looking for longs", "Waiting for a retest of $70k before entering"
- Even if an analyst says "I wouldn't buy here", if they give specific triggers for when they WOULD buy, use "conditional"
- Do NOT turn tutorial/example rules into conditional setups just because they describe a repeatable framework
- Do NOT turn an already taken trade or a recap from weeks earlier into a fresh conditional setup unless the speaker gives a new add/re-entry/management decision now

NEGATIVE EXAMPLES — do NOT extract these as trade setups:
- "Would I buy today? No." → skip entirely, this is a disclaimer
- "it's not there just yet" → skip, monitoring commentary, not a setup
- "I am not in a short from this zone" → skip, position statement, not a fresh setup
- "Here is how to trade an opening range breakout with VWAP" → reject as tutorial/TA-101
- "I followed my plan and it worked perfectly" → reject as past-tense recap
- "We took this trade last week and hit TP1" → reject as historical recap
- "I'm already long from the lows" → existing position, NOT a fresh setup unless new add given
- "If this breaks down, I would sell" without concrete entry/SL/TP → skip as vague speculation
- Any mention of price levels that are clearly historical context for past trades → skip
- Multiple repeated mentions of the same idea → return ONE setup, not many duplicates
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
If two setups for the same asset have different entry prices or different conditions, keep BOTH - they are distinct setups.
Return only valid JSON in the same format as the input."""


def build_merge_prompt(chunk_results: list[dict]) -> list[dict]:
    """Build the dedup/merge prompt when we have multiple chunk results."""
    combined = json.dumps({"chunk_results": chunk_results}, indent=2)
    return [
        {"role": "system", "content": MERGE_PROMPT_SYSTEM},
        {
            "role": "user",
            "content": f'Merge these chunk results into one clean setups list:\n\n{combined}\n\nReturn JSON: {{"setups": [...], "extraction_notes": "..."}}',
        },
    ]


REVIEW_RUBRIC = """
Evaluate the setup using these criteria. Each score must be a float from 0.0 to 1.0.
- evidence_alignment: Does the cited quote and evidence excerpt directly support the extracted setup?
- commentary_vs_setup: Is this a fresh current-video trade decision / monitoring condition rather than general commentary, education, a tutorial/demo/framework example, historical recap, or existing-position narration?
- trade_structure: Are direction, entry, stop, targets, and conditions internally coherent?
- price_plausibility: Are the prices and scales plausible for the cited asset in context?
- actionability_completeness: Is there enough explicit detail for this to be treated as a useful setup?

CONDITIONAL SETUPS:
A conditional setup is one where the analyst provides clear trigger conditions but is NOT recommending immediate entry.
These are valuable for monitoring and should be accepted as "conditional_accept" if ALL of the following are true:
1. The trigger_conditions are explicit and specific (e.g., "daily close above $76k", "break above resistance at $85k")
2. The analyst is describing what they would do IF a condition is met, not what they are doing now
3. The setup has coherent structure: clear asset, direction, and at least some price context
4. The analyst is NOT just speculating vaguely ("maybe it goes up") but giving specific actionable triggers
5. The setup is anchored to the asset in the evidence and is presented as a fresh current-video condition, not a reusable framework or prior-plan recap
6. STOP LOSS IS PRESENT. A setup without a stop loss price cannot be managed by a trading engine and is NOT actionable, even if it has trigger conditions. Mark as "reject" if stop_loss.price is missing or null.

STOP LOSS REQUIREMENTS:
- Every setup, including conditional ones, MUST have a stop_loss.price to be actionable.
- "I would use a mental stop" is not sufficient — the stop loss must have an explicit numeric price.
- If the analyst describes entry and targets but does not mention a stop loss, mark as "reject".
- The only exception is if the analyst explicitly says "I have no stop loss" or the transcript shows the analyst is watching without a defined risk level.

Examples of valid conditional setups:
- "If Bitcoin closes a weekly candle above $76k, I'll be looking for longs toward $85k" -> conditional_accept
- "I'm waiting for a break above $85k with volume before considering longs, stop below $83k" -> conditional_accept
- "The next opportunity would be a retest of $70.5k support, stop at $69k" -> conditional_accept (if already positioned)

SETUPS WITHOUT STOP LOSS:
- A setup WITHOUT stop loss but WITH explicit trigger conditions should be marked "conditional_accept" (stored as MONITORING for manual review).
- A setup WITHOUT stop loss AND WITHOUT trigger conditions should be marked "reject".
- The pipeline's deterministic validation layer will place stop-loss-less setups into MONITORING status for your review.

STOP LOSS REQUIREMENTS:
- A setup with a stop loss price gets full marks for trade structure.
- A setup without a stop loss is NOT automatically rejected — it is accepted as "conditional_accept" and placed in MONITORING for manual verification.
- Setups in MONITORING status are visible in the database for manual activation but are NOT auto-executed by the trading engine.

Examples of valid conditional setups (no stop loss, with triggers):
- "If Bitcoin closes above $76k, I'm looking for longs toward $85k" (no stop mentioned, has trigger) -> conditional_accept
- "I'm watching $70k as a potential buy zone, would look long" (no stop, has trigger) -> conditional_accept

Examples of setups to REJECT (no stop, no trigger):
- "I think Bitcoin might go up" (no stop, no trigger) -> reject
- "The support zone is around $70k" (no stop, no trigger) -> reject

Examples of invalid commentary to reject:
- "I think Bitcoin might go up eventually" -> reject (no specific trigger)
- "The support zone is around $70k" -> reject (no trade structure, just observation)
- "I'm already long from the lows so I wouldn't buy here" -> reject if no trigger given for new entries
- "I followed the plan from a few weeks earlier and already took the trade" -> reject unless a new add/re-entry is given now
- "Here is how to trade an opening-range breakout with VWAP" -> reject as tutorial/framework content
- "This options position makes money between 63k and 73.4k" -> reject as existing-position payoff math, not a fresh setup
- "I followed my plan and it worked perfectly" -> reject as past-tense victory lap
- "We took this trade last week and hit TP1" -> reject as historical recap
- "This is part of my TA 101 series" -> reject as educational content
"""


def build_judge_prompt(evidence_packet: dict, setup_payload: dict) -> list[dict]:
    """Build the prompt for the setup judge."""
    return [
        {
            "role": "system",
            "content": (
                "You are a strict trade-extraction reviewer. "
                "Judge only what is explicitly supported by the provided transcript evidence. "
                "Do not trust the setup JSON unless the evidence supports it. "
                "Reject tutorial/framework examples, already-open position commentary, prior-plan recaps from weeks earlier, "
                "and existing-position payoff math unless the evidence gives a fresh current-video trade decision. "
                "IMPORTANT: Conditional setups (with explicit trigger conditions but no immediate entry) "
                "should receive 'conditional_accept' verdict, not 'reject'. These are valuable for monitoring."
            ),
        },
        {
            "role": "user",
            "content": (
                f"{REVIEW_RUBRIC}\n\n"
                "Return a JSON object with this exact structure:\n"
                "{\n"
                '  "verdict": "accept | revise | reject | conditional_accept",\n'
                '  "overall_score": 0.0,\n'
                '  "assessments": [\n'
                '    {"criterion": "evidence_alignment", "score": 0.0, "rationale": ""}\n'
                "  ],\n"
                '  "issue_codes": ["..."],\n'
                '  "setup_type": "immediate | conditional",\n'
                '  "summary": ""\n'
                "}\n\n"
                f"EVIDENCE PACKET:\n{json.dumps(evidence_packet, indent=2)}\n\n"
                f"SETUP JSON:\n{json.dumps(setup_payload, indent=2)}"
            ),
        },
    ]


def build_refiner_prompt(
    evidence_packet: dict, setup_payload: dict, critique_payload: dict
) -> list[dict]:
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


def build_video_reconciler_prompt(
    video_context: dict, setup_payloads: list[dict]
) -> list[dict]:
    """Build the prompt for the video-level reconciler."""
    return [
        {
            "role": "system",
            "content": (
                "You reconcile reviewed trade setups from one video. "
                "Drop commentary-derived leftovers, conflicting duplicates, and repeated mentions of the same trade idea. "
                "Keep different trigger families when they imply different viewer actions, such as a support-retest setup versus a breakout-backtest continuation setup."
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
