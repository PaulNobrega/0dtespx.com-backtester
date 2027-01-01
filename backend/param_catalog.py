"""Parameter catalog with WhisperTrades vs Non-WhisperTrades classification.

Each parameter definition includes:
  - label: human-readable name
  - param_type: number | boolean | string | list | select | graduated
  - default: default value
  - min_value / max_value / step: numeric constraints (numbers only)
  - options: allowed values (select / list params)
  - category: "whispertrades" | "non_whispertrades"
  - group: "entry" | "exit" | "position" (drives builder tabs)
  - section: sub-section within the group (drives builder sections)
  - description: shown as help text in the builder
  - sweep_min / sweep_max / sweep_step: optional sweep range defaults

The taxonomy is derived from the WhisperTrades bot configuration guides
(whispertrades_docs/*.md): entry filters (timing, volatility, price
movement, technical indicators like CIC/EMA/SMA), entry conditions,
position sizing, and exit / risk management settings.
"""

import math
import os
from dataclasses import dataclass
from datetime import date
from typing import Any, Optional, Sequence

from .signals.schedule import (canonical_clock_time, canonical_days_of_week, clock_clamp, format_clock,
                               parse_clock_time, parse_days_of_week)


# ============================================================================
# Parameter Definitions
# ============================================================================

#: WhisperTrades bot-configuration section names, in display order. The builder
#: groups parameters by these sections so it mirrors the WhisperTrades UI
#: (Entry tab: Allocation / Strike Selection / Entry Filters / Miscellaneous;
#: Exit tab: Profit / Monitored Stops / Trailing Stops / Misc).
WT_SECTION_ORDER = [
    "Allocation",
    "Strike Selection",
    "Entry Timing",
    "Entry Filters",
    "Profit Target",
    "Monitored Stops",
    "Trailing Stops",
    "Exit Miscellaneous",
]

#: Extra sections shown after the WT ones, per builder group. Custom
#: (non-WhisperTrades) sections sort last inside each list.
EXTRA_SECTION_ORDER = {
    "entry": ["Entry ORB Filters", "Entry Technical Filters"],
    "exit": ["Exit Method"],
}


def section_sort_key(name: str, group: str) -> tuple[float, str]:
    """Sort key placing a section after the WT sections of its group.

    WhisperTrades sections come first (in WT_SECTION_ORDER); extra sections
    for the group follow in EXTRA_SECTION_ORDER; unknown sections sort last
    alphabetically.
    """
    order = {sec: i for i, sec in enumerate(WT_SECTION_ORDER)}
    base = len(WT_SECTION_ORDER)
    extras = EXTRA_SECTION_ORDER.get(group, [])
    for i, sec in enumerate(extras):
        if sec not in order:
            order[sec] = base + i
    if name in order:
        return (order[name], "")
    return (float("inf"), name)


WHISPERTRADES_PARAMS: dict[str, dict[str, Any]] = {
    # ------------------------------------------------------------------
    # ENTRY - Timing filters
    # ------------------------------------------------------------------
    "DAYS_OF_WEEK": {
        "label": "Days of Week",
        "param_type": "list",
        "default": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"],
        "options": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "Days to trade (the platform's PLATFORM_ENTRY_WINDOW days). Accepts a list or "
            "a string of full names, 3-letter or 2-letter abbreviations (\"Mon, Thu\", "
            "\"THU\", \"TH\") or WhisperTrades letters (\"MTWRF\"; R = Thursday). A repeated "
            "letter is refused as ambiguous (\"MTWTF\": T is Tuesday). Stored as sorted full names."
        ),
        # WhisperTrades lets a bot run "Mon/Wed/Fri" etc.; expose the compact
        # weekday sets as sweep values so the UI can sweep trading days
        # (TRF = Tuesday, Thursday, Friday: R is Thursday).
        "sweep_values": [
            "MTWRF",
            "MWF",
            "TRF",
            "MON",
            "TUE",
            "WED",
            "THU",
            "FRI",
        ],
    },
    "ENTRY_TIME_START": {
        "label": "Earliest Entry Window Time",
        "param_type": "string",
        "default": "09:31",
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "Earliest entry window start time, ET: HH:MM (24-hour) or h:mm AM/PM; WhisperTrades' "
            "suffix-less 01:00-03:59 are afternoon times. Must be 09:31-15:59 ET (09:30 "
            "is read as 09:31, with a validation warning); window end must be <= 16:00 ET."
        ),
    },
    "ENTRY_TIME_END": {
        "label": "Latest Entry Time",
        "param_type": "string",
        "default": "15:59",
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "End of the entry window, ET (same formats as the earliest time), at most "
            "15:59. Exclusive: entries may open up to but not including this minute, so "
            "WhisperTrades' inclusive 'Latest Time of Day' 15:00 is 15:01 here."
        ),
    },
    "ENTRY_MODE": {
        "label": "Entry Timing Mode",
        "param_type": "select",
        "default": "exact",
        "options": ["exact", "window"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "exact: enter at a single entry time (legacy single-timestamp). "
            "window: scan an entry window (window start to end or duration) at "
            "scan_interval_minutes until conditions are met."
        ),
    },
    "ENTRY_WINDOW_MINUTES": {
        "label": "Entry Window Duration (min)",
        "param_type": "number",
        "default": None,
        "min_value": 1,
        "max_value": 389,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "Duration of the entry window in minutes starting at Earliest Entry Window Time "
            "(alternative to ENTRY_TIME_END when ENTRY_MODE is 'window'). "
            "End time must stay at or before 16:00 EST (exclusive)."
        ),
        "sweep_min": 5,
        "sweep_max": 60,
        "sweep_step": 5,
    },
    "SCAN_INTERVAL_MINUTES": {
        "label": "Entry Scan Interval (min)",
        "param_type": "number",
        "default": None,
        "min_value": 1,
        "max_value": 60,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "Minutes between entry condition checks within the entry window starting from "
            "Earliest Entry Window Time (e.g., 1 = every minute, 5 = every 5 minutes). "
            "Distinct from the outer sweep increment. Window duration must be at least this interval."
        ),
        "sweep_min": 1,
        "sweep_max": 15,
        "sweep_step": 1,
    },
    "CONDITION_POLICY": {
        "label": "Condition Policy",
        "param_type": "select",
        "default": "first_match",
        "options": ["first_match"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "How the strategy acts when entry conditions are evaluated across a window. "
            "first_match opens on the first scan point where all conditions pass."
        ),
    },
    "MAX_DAILY_TRADES": {
        "label": "Max Entries Per Day",
        "param_type": "number",
        "default": 1,
        "min_value": 1,
        "max_value": 5,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "Maximum positions per day (WhisperTrades sequential bot, 1-5). Each "
            "position gets its own label and its own entry/exit state; a later "
            "position opens only after the previous one has closed (plus Minutes "
            "Between Positions). Absent = 1."
        ),
        "sweep_min": 1,
        "sweep_max": 5,
        "sweep_step": 1,
    },
    "FREQUENCY": {
        "label": "Frequency",
        "param_type": "select",
        "default": "DAILY",
        "options": ["DAILY", "WEEKLY", "SEQUENTIAL"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "How often entries may repeat. Only DAILY is available on the 0dtespx "
            "platform (each session is traded on its own); repeated positions within a "
            "day are set with Max Entries Per Day."
        ),
    },
    "SAME_DAY_REENTRY": {
        "label": "Same Day Re-entry",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "Not used: re-entries after an exit are Max Entries Per Day > 1 (sequential "
            "positions). true is rejected so it is never silently ignored."
        ),
    },
    "MINUTES_BETWEEN_POSITIONS": {
        "label": "Minutes Between Positions",
        "param_type": "number",
        "default": 30,
        "min_value": 0,
        "max_value": 390,
        "step": 5,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "Cooldown after a position closes before the next one may open "
            "(only with Max Entries Per Day > 1). Absent = 0 (WhisperTrades: "
            "immediate re-entry after close)."
        ),
        "sweep_min": 0,
        "sweep_max": 120,
        "sweep_step": 15,
    },
    # ------------------------------------------------------------------
    # ENTRY - Volatility filters
    # ------------------------------------------------------------------
    "VIX_MIN": {
        "label": "VIX Level Minimum",
        "param_type": "number",
        "default": 15.0,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 0.5,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Minimum VIX level to allow entry",
        "sweep_min": 10.0,
        "sweep_max": 30.0,
        "sweep_step": 1.0,
    },
    "VIX_MAX": {
        "label": "VIX Level Maximum",
        "param_type": "number",
        "default": 35.0,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 0.5,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Maximum VIX level to allow entry",
        "sweep_min": 20.0,
        "sweep_max": 50.0,
        "sweep_step": 1.0,
    },
    "VIX_LEVEL_GATE": {
        "label": "VIX Level Gate",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Enter only while the VIX is at or above this level (empty or 0 = off)",
        "sweep_min": 15.0,
        "sweep_max": 30.0,
        "sweep_step": 1.0,
    },
    "VIX_MOVE_GATE": {
        "label": "VIX Move Gate",
        "param_type": "number",
        "default": None,
        "min_value": -10.0,
        "max_value": 10.0,
        "step": 0.1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Signed VIX move from today's VIX open, in VIX points: 1.5 = VIX at least 1.5 "
            "points above its open, -1 = at least 1 point below (empty or 0 = off)"
        ),
        "sweep_min": -2.0,
        "sweep_max": 2.0,
        "sweep_step": 0.5,
    },
    "IV_RANK_MIN": {
        "label": "IV Rank Minimum",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Enter only while the IV rank is at least this (0-100, inclusive). The IV rank is a "
            "VIX proxy: (live VIX - low) / (high - low) x 100, with low / high the lowest and "
            "highest VIX close of the 252 market days before the session (bundled market data). "
            "The rank is read on a 0-100 scale: a live VIX below "
            "that low counts as 0 and one above that high as 100. Empty = off; 0 has no effect."
        ),
        "sweep_min": 10.0,
        "sweep_max": 70.0,
        "sweep_step": 10.0,
    },
    "IV_RANK_MAX": {
        "label": "IV Rank Maximum",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Enter only while the IV rank is at most this (0-100, inclusive); the VIX-proxy rank "
            "of IV Rank Minimum (252 prior VIX closes, bundled market data; a live VIX above the "
            "252-close high counts as 100). Empty = off; 100 has no effect."
        ),
        "sweep_min": 30.0,
        "sweep_max": 90.0,
        "sweep_step": 10.0,
    },
    "IV_DIFF_MIN": {
        "label": "IV Difference Minimum",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Not available: the IV difference compares two expirations, and the 0dtespx platform trades same-day options only. 0 (off) only.",
    },
    "IV_MIN": {
        "label": "IV Minimum (annualised %)",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 200.0,
        "step": 0.5,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Enter only while the implied volatility is at least this, an annualised percent "
            "(20 = 20%), inclusive. IV Source decides the IV: VIX (the live VIX level) or ATM_0DTE: "
            "today's at-the-money implied volatility on WhisperTrades' convention (the Black-Scholes "
            "IV of the ATM straddle, annualised over the actual calendar time to the close), which "
            "intraday reads well above the VIX: about 2x on real quotes (VIX 20 is an IV near 40-46). "
            "Empty = off; 0 has no effect."
        ),
        "sweep_min": 10.0,
        "sweep_max": 40.0,
        "sweep_step": 5.0,
    },
    "IV_MAX": {
        "label": "IV Maximum (annualised %)",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 200.0,
        "step": 0.5,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Enter only while the implied volatility is at most this, an annualised percent "
            "(37 = 37%), inclusive; the IV of IV Source. With ATM_0DTE that is the at-the-money "
            "implied volatility on WhisperTrades' convention, annualised over the actual calendar "
            "time to the close, so intraday it reads well above the VIX: about 2x on real quotes "
            "(IV 50 is about VIX 22-25). Empty = off."
        ),
        "sweep_min": 20.0,
        "sweep_max": 60.0,
        "sweep_step": 5.0,
    },
    # ------------------------------------------------------------------
    # ENTRY - Price movement filters
    # ------------------------------------------------------------------
    "MOVE_FROM_OPEN_MIN": {
        "label": "Min % From Open",
        "param_type": "number",
        "default": None,
        "min_value": -10.0,
        "max_value": 10.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "WhisperTrades 'Min % From Open': enter only while SPX's signed move from today's "
            "open, (SPX - open) / open in percent, is at or above this value (0.3 = at least "
            "0.3% above the open; -0.5 = no more than 0.5% below it). Inclusive; checked on every "
            "tick of the entry window. Empty = off; 0 is a bound (at or above the open)."
        ),
        "sweep_min": -1.0,
        "sweep_max": 1.0,
        "sweep_step": 0.25,
    },
    "MOVE_FROM_OPEN_MAX": {
        "label": "Max % From Open",
        "param_type": "number",
        "default": None,
        "min_value": -10.0,
        "max_value": 10.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "WhisperTrades 'Max % From Open': enter only while SPX's signed move from today's "
            "open is at or below this value (-0.2 = at least 0.2% below the open; 0.5 = no more "
            "than 0.5% above it). Inclusive; with Min % From Open it is a band (Min <= move <= "
            "Max). Empty = off; 0 is a bound (at or below the open)."
        ),
        "sweep_min": -1.0,
        "sweep_max": 1.0,
        "sweep_step": 0.25,
    },
    "MOVE_FROM_PRIOR_CLOSE_MIN": {
        "label": "Min % From Close (prior close)",
        "param_type": "number",
        "default": None,
        "min_value": -10.0,
        "max_value": 10.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "WhisperTrades 'Min % From Close' (the previous session's close): enter only while "
            "(SPX - prior close) / prior close in percent is at or above this value (0.5 = at "
            "least 0.5% above the prior close). Inclusive. Empty = off; 0 is a bound (at or above "
            "the prior close)."
        ),
        "sweep_min": -1.0,
        "sweep_max": 1.0,
        "sweep_step": 0.25,
    },
    "MOVE_FROM_PRIOR_CLOSE_MAX": {
        "label": "Max % From Close (prior close)",
        "param_type": "number",
        "default": None,
        "min_value": -10.0,
        "max_value": 10.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "WhisperTrades 'Max % From Close' (the previous session's close): enter only while "
            "the signed move from the prior close is at or below this value (-0.5 = at least "
            "0.5% below it). Inclusive; with the Min it is a band. Empty = off; 0 is a bound (SPX "
            "at or below the prior close)."
        ),
        "sweep_min": -1.0,
        "sweep_max": 1.0,
        "sweep_step": 0.25,
    },
    "MOVE_FROM_PRIOR_CLOSE": {
        "label": "Move from Prior Close % (legacy)",
        "param_type": "number",
        "default": None,
        "min_value": -10.0,
        "max_value": 10.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "deprecated": True,
        "description": (
            "Legacy one-sided form of Min / Max % From Close: a positive value is stored as "
            "MOVE_FROM_PRIOR_CLOSE_MIN, a negative one as MOVE_FROM_PRIOR_CLOSE_MAX (0 = off, "
            "dropped). Kept so imported strategies keep their meaning; set the Min / Max instead."
        ),
    },
    "MOVE_FROM_OPEN": {
        "label": "Move from Open % (legacy)",
        "param_type": "number",
        "default": None,
        "min_value": -10.0,
        "max_value": 10.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "deprecated": True,
        "description": (
            "Legacy one-sided form of Min / Max % From Open: a positive value is stored as "
            "MOVE_FROM_OPEN_MIN, a negative one as MOVE_FROM_OPEN_MAX (0 = off, dropped). Kept "
            "so imported strategies keep their meaning; set the Min / Max instead."
        ),
    },
    "MOVE_FROM_TODAY_HIGH": {
        "label": "From Today's High %",
        "param_type": "number",
        "default": None,
        "min_value": -100.0,
        "max_value": 0.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "WhisperTrades 'Under X% from today's high': a negative value -X enters only "
            "while SPX is at least X% below the session high so far (a pullback; empty or "
            "0 = off). A positive value (over the high) is not accepted: the running "
            "high includes the current price; for a break above an opening-range high use "
            "the orb model (Range End + Padding %)."
        ),
        "sweep_min": -1.0,
        "sweep_max": -0.1,
        "sweep_step": 0.1,
    },
    "MOVE_FROM_TODAY_LOW": {
        "label": "From Today's Low %",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "WhisperTrades 'Over X% from today's low': enter only while SPX is at least "
            "X% above the session low so far (a bounce; 0 = off). Negative values (under "
            "the low) are not accepted: the running low includes the current price; use "
            "the orb model for a break below an opening-range low."
        ),
        "sweep_min": 0.1,
        "sweep_max": 1.0,
        "sweep_step": 0.1,
    },
    "MOVE_FROM_PRIOR_HIGH": {
        "label": "From Prior Day High %",
        "param_type": "number",
        "default": 0.0,
        "min_value": -100.0,
        "max_value": 100.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Not available: the 0dtespx platform has no prior-session high or low (only the previous close; use Move from Prior Close %). 0 (off) only.",
    },
    "MOVE_FROM_PRIOR_LOW": {
        "label": "From Prior Day Low %",
        "param_type": "number",
        "default": 0.0,
        "min_value": -100.0,
        "max_value": 100.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Not available: the 0dtespx platform has no prior-session high or low (only the previous close; use Move from Prior Close %). 0 (off) only.",
    },
    "MOVE_FROM_CLOSE": {
        "label": "Move from Close %",
        "param_type": "number",
        "default": None,
        "min_value": -100.0,
        "max_value": 100.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Not available: a move measured against today's closing price cannot be known "
            "before the close. WhisperTrades % From Close is the previous session's close: use "
            "Min / Max % From Close (MOVE_FROM_PRIOR_CLOSE_MIN / _MAX). Empty only."
        ),
    },
    # ------------------------------------------------------------------
    # ENTRY - Technical indicator filters (CIC / EMA / SMA)
    # ------------------------------------------------------------------
    "CIC_ENABLED": {
        "label": "CIC Crossover Filter",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Not available: candle-in-candle crossovers are not implemented by the 0dtespx strategy generator. false only.",
    },
    "CIC_FAST_LENGTH": {
        "label": "CIC Fast Length",
        "param_type": "number",
        "default": None,
        "min_value": 1,
        "max_value": 20,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Not available: candle-in-candle crossovers are not implemented by the 0dtespx strategy generator (fast lookback in bars).",
    },
    "CIC_SLOW_LENGTH": {
        "label": "CIC Slow Length",
        "param_type": "number",
        "default": None,
        "min_value": 2,
        "max_value": 50,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Not available: candle-in-candle crossovers are not implemented by the 0dtespx strategy generator (slow lookback in bars).",
    },
    "CIC_DIRECTION": {
        "label": "CIC Crossover Direction",
        "param_type": "select",
        "default": None,
        "options": ["ABOVE", "BELOW", "BOTH"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Not available: candle-in-candle crossovers are not implemented by the 0dtespx strategy generator (crossover direction).",
    },
    "EMA_ENABLED": {
        "label": "EMA Filter",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Enable the EMA filter: an exponential moving average of 1-minute SPX closes, "
            "seeded with the simple mean of the first EMA Length closes and reset every "
            "session (intraday, like WhisperTrades' EMA)"
        ),
    },
    "EMA_LENGTH": {
        "label": "EMA Length",
        "param_type": "number",
        "default": 21,
        "min_value": 2,
        "max_value": 200,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "EMA period in 1-minute closes (no value until that many minutes of the session have closed)",
        "sweep_min": 10,
        "sweep_max": 50,
        "sweep_step": 5,
    },
    "EMA_PRICE_MODE": {
        "label": "EMA Price Relationship",
        "param_type": "select",
        "default": "NONE",
        "options": ["NONE", "PRICE_ABOVE_EMA", "PRICE_BELOW_EMA", "EMA_CROSS_UP", "EMA_CROSS_DOWN"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "PRICE_ABOVE/BELOW_EMA: live SPX above/below the EMA (by at least the "
            "threshold). EMA_CROSS_UP/DOWN: the last 1-minute close crossed the EMA "
            "(previous close at or below / above it); valid until the next minute close. "
            "NONE disables."
        ),
    },
    "EMA_THRESHOLD_PCT": {
        "label": "EMA Threshold %",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 5.0,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Minimum distance of price beyond the EMA for PRICE_ABOVE/BELOW_EMA, percent (0.1 = 0.1%; 0 = any)",
        "sweep_min": 0.0,
        "sweep_max": 0.5,
        "sweep_step": 0.1,
    },
    "SMA_ENABLED": {
        "label": "SMA Filter",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Enable the SMA filter: a simple moving average of the last SMA Length 1-minute "
            "SPX closes of the session (a daily SMA is Daily SMA Days)."
        ),
    },
    "SMA_LENGTH": {
        "label": "SMA Length",
        "param_type": "number",
        "default": 10,
        "min_value": 2,
        "max_value": 200,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "SMA period in 1-minute closes (no value until that many minutes of the session have closed)",
        "sweep_min": 5,
        "sweep_max": 30,
        "sweep_step": 5,
    },
    "SMA_PRICE_MODE": {
        "label": "SMA Price Relationship",
        "param_type": "select",
        "default": "NONE",
        "options": ["NONE", "PRICE_ABOVE_SMA", "PRICE_BELOW_SMA", "SMA_CROSS_UP", "SMA_CROSS_DOWN"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "PRICE_ABOVE/BELOW_SMA: live SPX above/below the SMA (by at least the "
            "threshold). SMA_CROSS_UP/DOWN: the last 1-minute close crossed the SMA; "
            "valid until the next minute close. NONE disables."
        ),
    },
    "SMA_THRESHOLD_PCT": {
        "label": "SMA Threshold %",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 5.0,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Minimum distance of price beyond the SMA for PRICE_ABOVE/BELOW_SMA, percent (0.1 = 0.1%; 0 = any)",
        "sweep_min": 0.0,
        "sweep_max": 0.5,
        "sweep_step": 0.1,
    },
    "DAILY_SMA_DAYS": {
        "label": "Daily SMA Days",
        "param_type": "number",
        "default": None,
        "min_value": 2,
        "max_value": 200,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Daily SMA filter: the mean of the SPX closes of the last N completed market days "
            "before the session (NYSE market days, bundled market data), compared with the "
            "live SPX. Needs Daily SMA Price "
            "Relationship. Empty = off."
        ),
        "sweep_min": 10,
        "sweep_max": 200,
        "sweep_step": 10,
    },
    "DAILY_SMA_MODE": {
        "label": "Daily SMA Price Relationship",
        "param_type": "select",
        "default": None,
        "options": ["ABOVE", "BELOW"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "ABOVE: enter only while the live SPX is at least Daily SMA Distance % above the daily "
            "SMA; BELOW: at least that far below it."
        ),
    },
    "DAILY_SMA_PCT": {
        "label": "Daily SMA Distance %",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 20.0,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "How far beyond the daily SMA the live SPX must be, percent of the SMA (0.5 = 0.5%), "
            "inclusive. Empty or 0 = at or beyond the SMA."
        ),
        "sweep_min": 0.0,
        "sweep_max": 2.0,
        "sweep_step": 0.25,
    },
    "DAILY_RSI_PERIOD": {
        "label": "Daily RSI Period",
        "param_type": "number",
        "default": None,
        "min_value": 2,
        "max_value": 50,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Daily RSI filter: Wilder's RSI of the SPX closes of completed market days up to the "
            "previous one (today's close is not known at entry), over this many days, typically 14 "
            "(bundled market data). Needs Daily RSI Relationship "
            "and Daily RSI Level. Each session's decision is bundled: about 1 KB of the 24 KB code "
            "limit (2.8 KB as the only bundled filter, with the shared decoders). Empty = off."
        ),
        "sweep_min": 2,
        "sweep_max": 14,
        "sweep_step": 4,
    },
    "DAILY_RSI_LEVEL": {
        "label": "Daily RSI Level",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 1.0,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "The RSI level (0-100) the daily RSI is compared with, inclusive: typically 30 "
            "(oversold), 50 or 70 (overbought)."
        ),
        "sweep_min": 30.0,
        "sweep_max": 70.0,
        "sweep_step": 10.0,
    },
    "DAILY_RSI_MODE": {
        "label": "Daily RSI Relationship",
        "param_type": "select",
        "default": None,
        "options": ["ABOVE", "BELOW"],
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "ABOVE: enter only on sessions whose daily RSI is at or above Daily RSI Level; BELOW: "
            "at or below it."
        ),
    },
    "EMA_CROSS_FAST": {
        "label": "EMA Crossover Fast Period (5-min bars)",
        "param_type": "number",
        "default": None,
        "min_value": 10,
        "max_value": 30,
        "step": 5,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "EMA crossover entry: the fast EMA of 5-minute SPX closes (bars 09:30-09:35, "
            "09:35-09:40 ..., each closed by the last SPX price before its end). Both EMAs continue "
            "at the open from the bundled previous-session values (bundled market data; periods "
            "10, 15, 20, 25 or 30). Entry on a fresh crossover: a "
            "bar closing inside the entry window crossed, and the entry follows before the next bar "
            "closes; one crossover opens at most one position. The seeds take about 7 KB of the "
            "24 KB code limit, so the crossover may not fit next to several other bundled filters "
            "or event blackouts. Empty = off."
        ),
        "sweep_min": 10,
        "sweep_max": 30,
        "sweep_step": 5,
    },
    "EMA_CROSS_SLOW": {
        "label": "EMA Crossover Slow Period (5-min bars)",
        "param_type": "number",
        "default": None,
        "min_value": 40,
        "max_value": 100,
        "step": 5,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "The slow EMA of the crossover, in 5-minute bars, above the fast period (bundled "
            "periods 40 to 100 in steps of 5)."
        ),
        "sweep_min": 40,
        "sweep_max": 100,
        "sweep_step": 5,
    },
    "EMA_CROSS_THRESHOLD_PCT": {
        "label": "EMA Crossover Threshold %",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 5.0,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "A crossover counts once the EMAs are more than this far apart, percent of the slow EMA "
            "(0.05 = 0.05%): |fast - slow| / slow x 100 above it. 0 = any crossover."
        ),
        "sweep_min": 0.01,
        "sweep_max": 0.10,
        "sweep_step": 0.03,
    },
    "EMA_CROSS_DIRECTION": {
        "label": "EMA Crossover Direction",
        "param_type": "select",
        "default": "EITHER",
        "options": ["EITHER", "ABOVE", "BELOW"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "EITHER: a crossover either way. ABOVE: only the fast EMA crossing above the slow; "
            "BELOW: only crossing below. The structure is not chosen by the direction."
        ),
    },
    # ------------------------------------------------------------------
    # ENTRY - Position conditions (option selection)
    # ------------------------------------------------------------------
    "DTE_MODE": {
        "label": "DTE Mode",
        "param_type": "select",
        "default": "0DTE",
        "options": ["0DTE", "1DTE", "MULTI"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "Only same-day (0DTE) SPX options are traded on the 0dtespx platform: 0DTE only (1DTE / MULTI are rejected).",
    },
    "DTE_MIN": {
        "label": "DTE Minimum",
        "param_type": "number",
        "default": 0,
        "min_value": 0,
        "max_value": 14,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "Only same-day (0DTE) SPX options are traded on the 0dtespx platform: 0 only.",
    },
    "DTE_MAX": {
        "label": "DTE Maximum",
        "param_type": "number",
        "default": 0,
        "min_value": 0,
        "max_value": 14,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "Only same-day (0DTE) SPX options are traded on the 0dtespx platform: 0 only.",
    },
    "SHORT_PUT_DELTA": {
        "label": "Short Put Delta (fraction)",
        "param_type": "number",
        "default": 0.20,
        "min_value": 0.01,
        "max_value": 0.99,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "Absolute delta of the delta-selected put strike, as a fraction (0.20 = 20-delta). "
            "Credit structures sell this strike; debit spreads and long strangles buy it."
        ),
        "sweep_min": 0.10,
        "sweep_max": 0.40,
        "sweep_step": 0.05,
    },
    "SHORT_CALL_DELTA": {
        "label": "Short Call Delta (fraction)",
        "param_type": "number",
        "default": 0.20,
        "min_value": 0.01,
        "max_value": 0.99,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "Absolute delta of the delta-selected call strike, as a fraction (0.20 = 20-delta). "
            "Credit structures sell this strike; debit spreads and long strangles buy it."
        ),
        "sweep_min": 0.10,
        "sweep_max": 0.40,
        "sweep_step": 0.05,
    },
    "SHORT_PUT_OTM_PCT": {
        "label": "Short Put OTM %",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 10.0,
        "step": 0.25,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "Sell the put strike this percent of SPX below spot (1 = the listed strike nearest "
            "SPX x 0.99; 0 = the strike nearest spot) instead of choosing it by delta. Credit "
            "structures only; empty = by delta."
        ),
        "sweep_min": 0.5,
        "sweep_max": 2.0,
        "sweep_step": 0.25,
    },
    "SHORT_CALL_OTM_PCT": {
        "label": "Short Call OTM %",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 10.0,
        "step": 0.25,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "Sell the call strike this percent of SPX above spot (1 = the listed strike nearest "
            "SPX x 1.01; 0 = the strike nearest spot) instead of choosing it by delta. Credit "
            "structures only; empty = by delta."
        ),
        "sweep_min": 0.5,
        "sweep_max": 2.0,
        "sweep_step": 0.25,
    },
    "SHORT_PUT_DELTA_MIN": {
        "label": "Put Short Strike Min Delta (fraction)",
        "param_type": "number",
        "default": None,
        "min_value": 0.01,
        "max_value": 0.99,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "WhisperTrades 'Put Short Strike Min Delta': absolute delta as a fraction (0.11 = "
            "11-delta). The sold put is the strike nearest SHORT_PUT_DELTA whose |delta| is inside "
            "[MIN, MAX] (inclusive); none inside = no entry on that tick (tried again on the next). "
            "Applies to the strike a credit structure sells (pcs, ccs, ic, short_strangle). Empty "
            "= no bound."
        ),
    },
    "SHORT_PUT_DELTA_MAX": {
        "label": "Put Short Strike Max Delta (fraction)",
        "param_type": "number",
        "default": None,
        "min_value": 0.01,
        "max_value": 0.99,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "WhisperTrades 'Put Short Strike Max Delta': absolute delta as a fraction (0.11 = "
            "11-delta). The sold put is the strike nearest SHORT_PUT_DELTA whose |delta| is inside "
            "[MIN, MAX] (inclusive); none inside = no entry on that tick (tried again on the next). "
            "Applies to the strike a credit structure sells (pcs, ccs, ic, short_strangle). Empty "
            "= no bound."
        ),
    },
    "SHORT_CALL_DELTA_MIN": {
        "label": "Call Short Strike Min Delta (fraction)",
        "param_type": "number",
        "default": None,
        "min_value": 0.01,
        "max_value": 0.99,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "WhisperTrades 'Call Short Strike Min Delta': absolute delta as a fraction (0.11 = "
            "11-delta). The sold call is the strike nearest SHORT_CALL_DELTA whose |delta| is inside "
            "[MIN, MAX] (inclusive); none inside = no entry on that tick (tried again on the next). "
            "Applies to the strike a credit structure sells (pcs, ccs, ic, short_strangle). Empty "
            "= no bound."
        ),
    },
    "SHORT_CALL_DELTA_MAX": {
        "label": "Call Short Strike Max Delta (fraction)",
        "param_type": "number",
        "default": None,
        "min_value": 0.01,
        "max_value": 0.99,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "WhisperTrades 'Call Short Strike Max Delta': absolute delta as a fraction (0.11 = "
            "11-delta). The sold call is the strike nearest SHORT_CALL_DELTA whose |delta| is inside "
            "[MIN, MAX] (inclusive); none inside = no entry on that tick (tried again on the next). "
            "Applies to the strike a credit structure sells (pcs, ccs, ic, short_strangle). Empty "
            "= no bound."
        ),
    },
    "CENTER_CALL_DELTA": {
        "label": "Center Call Target Delta (fraction)",
        "param_type": "number",
        "default": None,
        "min_value": 0.01,
        "max_value": 0.99,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "WhisperTrades 'Center Call Target Delta': the body of a short_butterfly / "
            "short_straddle (call and put sold at the same strike) is the strike whose call delta "
            "is nearest this value (0.51 = 51-delta) instead of the ATM strike; wings are measured "
            "from it. Set this or Center Put Target Delta, not both. Empty = ATM body."
        ),
        "sweep_min": 0.40,
        "sweep_max": 0.60,
        "sweep_step": 0.01,
    },
    "CENTER_PUT_DELTA": {
        "label": "Center Put Target Delta (fraction)",
        "param_type": "number",
        "default": None,
        "min_value": 0.01,
        "max_value": 0.99,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "WhisperTrades 'Center Put Target Delta': the body of a short_butterfly / "
            "short_straddle is the strike whose |put delta| is nearest this value (0.49 = "
            "49-delta) instead of the ATM strike. Set this or Center Call Target Delta, not both. "
            "Empty = ATM body."
        ),
        "sweep_min": 0.40,
        "sweep_max": 0.60,
        "sweep_step": 0.01,
    },
    "LONG_PUT_METHOD": {
        "label": "Long Put Width Method",
        "param_type": "select",
        "default": "WIDTH",
        "options": ["WIDTH", "PREMIUM", "DELTA"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "How the put wing is placed beyond the delta-selected put strike: WIDTH = points, "
            "PREMIUM = the strike whose mid is nearest this many dollars "
            "(WhisperTrades target premium), DELTA = the strike whose |delta| is nearest this "
            "value. The wing is always a listed strike strictly further OTM than the anchor "
            "and never further than Max Spread Width when that is set."
        ),
    },
    "LONG_PUT_VALUE": {
        "label": "Long Put Width",
        "param_type": "number",
        "default": 5.0,
        "min_value": 0.01,
        "max_value": 600.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "Put wing in the unit of Long Put Width Method: points (WIDTH, >= 1), dollars of "
            "the wing's mid (PREMIUM) or a delta fraction (DELTA, below the anchor's delta). "
            "For debit spreads the wing is the SOLD put below the bought one. " + 'Wing precedence (first one set wins): Long Put/Call Width for that leg; then, by structure family, verticals (pcs, ccs, debit spreads): Spread Width % > Spread Width > Wing Width; condor/iron fly (ic, short_straddle, short_butterfly): Wing Width > Spread Width % > Spread Width; short_strangle: Strangle Wing > Wing Width > Spread Width % > Spread Width; otherwise the family default (5 points; strangle 25 points). A width that is not a listed strike resolves to the listed strike nearest to it that lies strictly beyond the anchor strike (ties go to the narrower wing).'
        ),
        "sweep_min": 2.0,
        "sweep_max": 25.0,
        "sweep_step": 1.0,
    },
    "LONG_PUT_DELTA": {
        "label": "Long Put Delta (legacy)",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 1.0,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "deprecated": True,
        "description": (
            "Legacy name of a DELTA put wing: stored as Long Put Width = this delta with Long "
            "Put Width Method = DELTA. Kept so imported strategies keep their meaning; set "
            "those two instead."
        ),
    },
    "LONG_CALL_DELTA": {
        "label": "Long Call Delta (legacy)",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 1.0,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "deprecated": True,
        "description": (
            "Legacy name of a DELTA call wing: stored as Long Call Width = this delta with "
            "Long Call Width Method = DELTA. Kept so imported strategies keep their meaning; "
            "set those two instead."
        ),
    },
    "MAX_SPREAD_WIDTH": {
        "label": "Max Spread Width",
        "param_type": "number",
        "default": 600.0,
        "min_value": 1.0,
        "max_value": 600.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "WhisperTrades max spread width (points): wing strikes further than this from "
            "their anchor strike are never used. Applied only when set."
        ),
        "sweep_min": 50.0,
        "sweep_max": 600.0,
        "sweep_step": 50.0,
    },
    "SPREAD_WIDTH": {
        "label": "Spread Width",
        "param_type": "number",
        "default": 5.0,
        "min_value": 1.0,
        "max_value": 600.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "Vertical spread width in points (pcs, ccs, debit spreads). " + 'Wing precedence (first one set wins): Long Put/Call Width for that leg; then, by structure family, verticals (pcs, ccs, debit spreads): Spread Width % > Spread Width > Wing Width; condor/iron fly (ic, short_straddle, short_butterfly): Wing Width > Spread Width % > Spread Width; short_strangle: Strangle Wing > Wing Width > Spread Width % > Spread Width; otherwise the family default (5 points; strangle 25 points). A width that is not a listed strike resolves to the listed strike nearest to it that lies strictly beyond the anchor strike (ties go to the narrower wing).',
        "sweep_min": 2.0,
        "sweep_max": 15.0,
        "sweep_step": 1.0,
    },
    # ------------------------------------------------------------------
    # ENTRY - Economic event filters
    # ------------------------------------------------------------------
    "FOMC_AVOIDANCE_DAYS": {
        "label": "FOMC Avoidance Days",
        "param_type": "number",
        "default": 0,
        "min_value": 0,
        "max_value": 7,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Avoid entries from this many days before to this many days after each FOMC decision "
            "day (0 disables). For a one-sided window or the decision day only use Avoid FOMC "
            "with FOMC Days Before / After."
        ),
    },
    "CPI_AVOIDANCE_DAYS": {
        "label": "CPI Avoidance Days",
        "param_type": "number",
        "default": 0,
        "min_value": 0,
        "max_value": 7,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Avoid entries from this many days before to this many days after each CPI release "
            "(0 disables). For a one-sided window or the release day only use Avoid CPI with CPI "
            "Days Before / After."
        ),
    },
    "NFP_AVOIDANCE_DAYS": {
        "label": "NFP Avoidance Days",
        "param_type": "number",
        "default": 0,
        "min_value": 0,
        "max_value": 7,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Avoid entries from this many days before to this many days after each NFP release "
            "(0 disables). For a one-sided window or the release day only use Avoid NFP with NFP "
            "Days Before / After."
        ),
    },
    "AVOID_FOMC": {
        "label": "Avoid FOMC",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "WhisperTrades 'Avoid FOMC': no entry from FOMC Days Before to FOMC Days After "
            "around each FOMC decision day (0 / 0 = the decision day only, 'Avoid 0 days before to 0 days "
            "after FOMC'). FOMC Avoidance Days is the symmetric shorthand; set one or the other."
        ),
    },
    "FOMC_DAYS_BEFORE": {
        "label": "FOMC Days Before",
        "param_type": "number",
        "default": 0,
        "min_value": 0,
        "max_value": 7,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "With Avoid FOMC: calendar days before the decision day that also have no entry (0 = none).",
    },
    "FOMC_DAYS_AFTER": {
        "label": "FOMC Days After",
        "param_type": "number",
        "default": 0,
        "min_value": 0,
        "max_value": 7,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "With Avoid FOMC: calendar days after the decision day that also have no entry (0 = none).",
    },
    "AVOID_CPI": {
        "label": "Avoid CPI",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "WhisperTrades 'Avoid CPI': no entry from CPI Days Before to CPI Days After "
            "around each CPI release (0 / 0 = the release day only, 'Avoid 0 days before to 0 days "
            "after CPI'). CPI Avoidance Days is the symmetric shorthand; set one or the other."
        ),
    },
    "CPI_DAYS_BEFORE": {
        "label": "CPI Days Before",
        "param_type": "number",
        "default": 0,
        "min_value": 0,
        "max_value": 7,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "With Avoid CPI: calendar days before the release day that also have no entry (0 = none).",
    },
    "CPI_DAYS_AFTER": {
        "label": "CPI Days After",
        "param_type": "number",
        "default": 0,
        "min_value": 0,
        "max_value": 7,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "With Avoid CPI: calendar days after the release day that also have no entry (0 = none).",
    },
    "AVOID_NFP": {
        "label": "Avoid NFP",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "WhisperTrades 'Avoid NFP': no entry from NFP Days Before to NFP Days After "
            "around each NFP (Employment Situation) release (0 / 0 = the release day only, 'Avoid 0 days before to 0 days "
            "after NFP'). NFP Avoidance Days is the symmetric shorthand; set one or the other."
        ),
    },
    "NFP_DAYS_BEFORE": {
        "label": "NFP Days Before",
        "param_type": "number",
        "default": 0,
        "min_value": 0,
        "max_value": 7,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "With Avoid NFP: calendar days before the release day that also have no entry (0 = none).",
    },
    "NFP_DAYS_AFTER": {
        "label": "NFP Days After",
        "param_type": "number",
        "default": 0,
        "min_value": 0,
        "max_value": 7,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "With Avoid NFP: calendar days after the release day that also have no entry (0 = none).",
    },
    # ------------------------------------------------------------------
    # POSITION
    # ------------------------------------------------------------------
    "POSITION_SIZE": {
        "label": "Position Size (Contracts)",
        "param_type": "number",
        "default": 1,
        "min_value": 1,
        "max_value": 100,
        "step": 1,
        "category": "whispertrades",
        "group": "position",
        "section": "Allocation",
        "description": "Number of contracts per entry",
        "sweep_min": 1,
        "sweep_max": 10,
        "sweep_step": 1,
    },
    "FEE_PER_CONTRACT": {
        "label": "Fee Per Contract",
        "param_type": "number",
        "default": 0.80,
        "min_value": 0.0,
        "max_value": 5.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "position",
        "section": "Costs",
        "description": "Commission per contract per leg. Informational: not used by the generated strategy (the platform applies its own fills and fees).",
    },
    "ASSIGNMENT_FEE": {
        "label": "Assignment Fee",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 20.0,
        "step": 0.1,
        "category": "whispertrades",
        "group": "position",
        "section": "Costs",
        "description": "Fee charged when a position is assigned. Informational: not used by the generated strategy (the platform applies its own fills and fees).",
    },
    "SLIPPAGE_ENTRY_PCT": {
        "label": "Slippage Entry %",
        "param_type": "number",
        "default": 5.0,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "position",
        "section": "Costs",
        "description": "Slippage percentage applied at entry (5 = 5%). Informational: not used by the generated strategy (the platform applies its own fills and fees).",
    },
    "SLIPPAGE_EXIT_PCT": {
        "label": "Slippage Exit %",
        "param_type": "number",
        "default": 5.0,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "position",
        "section": "Costs",
        "description": "Slippage percentage applied at exit (5 = 5%). Informational: not used by the generated strategy (the platform applies its own fills and fees).",
    },
    # ------------------------------------------------------------------
    # EXIT / RISK MANAGEMENT
    # ------------------------------------------------------------------
    "PROFIT_TARGET_PCT": {
        "label": "Profit Target %",
        "param_type": "number",
        "default": 25.0,
        "min_value": 0.0,
        "max_value": 500.0,
        "step": 5.0,
        "category": "whispertrades",
        "group": "exit",
        "section": "Profit Target",
        "description": (
            "Profit to take, in % of the entry premium (whole percents: 50 = 50%). Credit "
            "structures: the position is closed once its cost to close is credit x (1 - PT) or "
            "less, e.g. PT 50 on a $2.00 credit closes at $1.00; PT 100 waits for $0, which often "
            "comes only near the close, or never. Debit structures: once it is "
            "worth debit x (1 + PT) or more, e.g. PT 100 on a $2.00 debit at $4.00. Checked on "
            "every tick, like the stops, at the prices a close trades at: short legs bought back "
            "at the ask, long legs sold at the bid (no order rests at the target). It then closes "
            "with one limit order at that price, rounded to the tick against us; one not filled "
            "within a minute is closed at the market. With Close Short Strike Only the short legs "
            "are bought back. 0 or absent = no target (held until a stop, a timed exit or expiry)."
        ),
        "sweep_min": 10.0,
        "sweep_max": 80.0,
        "sweep_step": 5.0,
    },
    "STOP_LOSS_PCT": {
        "label": "Stop Loss %",
        "param_type": "number",
        "default": 200.0,
        "min_value": 0.0,
        "max_value": 2000.0,
        "step": 10.0,
        "category": "whispertrades",
        "group": "exit",
        "section": "Monitored Stops",
        "description": (
            "Loss that closes the position, in % of the entry premium (whole percents: 200 = "
            "200%), monitored every tick at the bid/ask (short legs at the ask, long legs at the "
            "bid), closed like the profit target. Credit: closes when the cost to close "
            "reaches credit x (1 + SL), e.g. SL 200 on a $2.00 credit at $6.00. Debit: closes "
            "when the value falls to debit x (1 - SL), e.g. SL 50 on $2.00 at $1.00; above 100 "
            "it can never trigger on a debit. Stays active under every exit method except "
            "graduated_sl, where the step in force replaces it (it applies after the last step). "
            "0 or absent = no stop; on credit structures 1-9 gets a heads-up as a likely unit "
            "mistake."
        ),
        "sweep_min": 50.0,
        "sweep_max": 200.0,
        "sweep_step": 10.0,
    },
    "PREMIUM_STOP": {
        "label": "Profit Premium Value ($)",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "exit",
        "section": "Profit Target",
        "description": (
            "WhisperTrades 'Premium Value' profit target, in USD per share (the key keeps its "
            "legacy name). Credit: close when the cost to close falls to this value or below "
            "(0.05 = buy back at $0.05). Debit: close when the position is worth this value or "
            "more. Only acts when the value is better than the entry premium, so it never "
            "closes at a loss or on entry. Monitored every tick at the bid/ask (short legs at the "
            "ask, long legs at the bid); 0 or absent = off."
        ),
        "sweep_min": 0.0,
        "sweep_max": 1.0,
        "sweep_step": 0.05,
    },
    "STOP_SENSITIVITY": {
        "label": "Stop Sensitivity",
        "param_type": "select",
        "default": "SUPER_AGGRESSIVE",
        "options": ["SUPER_PATIENT", "PATIENT", "NEUTRAL", "AGGRESSIVE", "SUPER_AGGRESSIVE"],
        "category": "whispertrades",
        "group": "exit",
        "section": "Monitored Stops",
        "description": (
            "How long the monitored stops (Stop Loss %, the graduated stop step and the Short "
            "Delta Stop) must stay breached before they close, as in WhisperTrades' "
            "consecutive 10-second checks: Super Aggressive 1 check (closes at once), "
            "Aggressive 2 (10 s), Neutral/Normal 3 (20 s), Patient 4 (30 s), Super Patient 5 "
            "(40 s). Measured on the clock. Absent = Super Aggressive."
        ),
    },
    "EXIT_METHOD": {
        "label": "Exit Method",
        "param_type": "select",
        "default": "standard",
        "options": ["standard", "trailing_profit", "trailing_stop", "graduated_tp", "graduated_sl"],
        "category": "whispertrades",
        "group": "exit",
        "section": "Exit Method",
        "description": (
            "Adds one managed exit to the profit target and stop loss, which stay active under "
            "every method (under 'graduated_sl' the step in force replaces the stop loss, which "
            "applies after the last step). 'standard': target and stop only. 'trailing_profit' "
            "(WhisperTrades): once profit reaches ARM %, close when it falls TRAIL % of the entry "
            "premium below its peak. 'trailing_stop' (custom): the same trail with no arm, measured from "
            "entry. 'graduated_tp' / 'graduated_sl' (custom): a profit target / stop in "
            "(minute, %) steps, each in force up to its minute after the entry fill: (30,50),(60,25) "
            "takes profit at 50% or more through minute 30, then at 25% or more through minute 60, "
            "then the rule ends."
        ),
    },
    "USE_TRAILING_STOP": {
        "label": "Trailing Stop Enabled (legacy)",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "exit",
        "section": "Exit Method",
        "deprecated": True,
        "description": (
            "Legacy WhisperTrades trailing toggle: true is stored as EXIT_METHOD = "
            "trailing_profit (with ARM % and TRAIL %). Kept so imported strategies keep "
            "working; set EXIT_METHOD instead."
        ),
    },
    "ARM_PCT": {
        "label": "ARM % (trailing trigger)",
        "param_type": "number",
        "default": 20.0,
        "min_value": 1.0,
        "max_value": 200.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "exit",
        "section": "Exit Method",
        "description": (
            "Profit, in % of the entry premium, that arms the trail (25 = 25%; EXIT_METHOD = "
            "trailing_profit only). At or above PROFIT_TARGET_PCT the target fills first and "
            "the trail is skipped."
        ),
        "sweep_min": 10.0,
        "sweep_max": 60.0,
        "sweep_step": 5.0,
    },
    "TRAIL_PCT": {
        "label": "Trail % (trailing distance)",
        "param_type": "number",
        "default": 20.0,
        "min_value": 1.0,
        "max_value": 100.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "exit",
        "section": "Exit Method",
        "description": (
            "Give-back that closes a trailing exit, in points of the entry premium below the "
            "peak profit (WhisperTrades: a $1.00 pullback on a $2.00 entry is 50%). ARM 25 / "
            "TRAIL 10: armed at 25% profit, a 30% peak closes at 20%. trailing_stop has no "
            "arm: its peak starts at 0, so it also closes at a 10% loss from entry. The profit "
            "and its peak are read at the bid/ask, like every exit."
        ),
        "sweep_min": 5.0,
        "sweep_max": 50.0,
        "sweep_step": 5.0,
    },
    "TRAIL_SENSITIVITY": {
        "label": "Trailing Stop Sensitivity",
        "param_type": "select",
        "default": "SUPER_AGGRESSIVE",
        "options": ["SUPER_PATIENT", "PATIENT", "NEUTRAL", "AGGRESSIVE", "SUPER_AGGRESSIVE"],
        "category": "whispertrades",
        "group": "exit",
        "section": "Trailing Stops",
        "description": (
            "How long the trail's give-back (trailing_profit / trailing_stop) must hold before it "
            "closes, as in WhisperTrades' consecutive 10-second checks: Super Aggressive 1 check "
            "(closes at once), Aggressive 2 (10 s), Neutral/Normal 3 (20 s), Patient 4 (30 s), "
            "Super Patient 5 (40 s). Measured on the clock; a recovery above the trail level "
            "starts it again. Absent = Super Aggressive."
        ),
    },
    "ENTRY_MIN_EPOCH": {
        "label": "Time Reference (deprecated, ignored)",
        "param_type": "number",
        "default": None,
        "min_value": 1,
        "max_value": 390,
        "step": 1,
        "category": "non_whispertrades",
        "group": "exit",
        "section": "Exit Method",
        "deprecated": True,
        "description": (
            "Deprecated and ignored: timed exits and graduated schedules count minutes from "
            "the recorded entry fill. Accepted so older definitions still validate; it is "
            "dropped when a definition is canonicalised."
        ),
    },
    "GRADUATED_TP": {
        "label": "Graduated Take Profit %",
        "param_type": "graduated",
        "default": "[]",
        "sweep_values": [
            "(30,50),(60,25)",
            "(30,40),(90,20)",
            "(45,50),(120,25),(390,25)",
            "(30,50),(60,30),(90,25)",
        ],
        # A graduated schedule is swept per step (see expand_graduated_step_ranges):
        # the UI's row lists the strategy's own steps, each with a minutes and a
        # % range.
        "category": "non_whispertrades",
        "group": "exit",
        "section": "Exit Method",
        "description": (
            "EXIT_METHOD = graduated_tp: (minute, profit %) steps, minutes counted from the entry "
            "fill. A step is in force from the previous step's minute (the fill, for the first) "
            "up to and including its own minute, and closes the position once profit reaches its "
            "% or more. Entered at 10:01, \"(30,50),(60,25)\" takes profit at 50% or more from "
            "10:01 through 10:31, then at 25% or more through 11:01. After the last step the rule "
            "ends: there is no graduated target (PROFIT_TARGET_PCT still applies if set); end "
            "with a long step such as (390,25) to keep a level until the close. Steps are "
            "positive. Credit (sold premium): % of the credit kept, 100 at most ((30,50) on a "
            "2.00 credit buys back at 1.00 or less). Debit (bought premium): % gain on the debit "
            "paid, may exceed 100 ((30,50) on a 2.00 debit sells at 3.00 or more; 150 = 5.00). "
            "Stop loss, timed exit and PROFIT_TARGET_PCT stay active."
        ),
    },
    "GRADUATED_SL": {
        "label": "Graduated Stop Loss %",
        "param_type": "graduated",
        "default": "[]",
        "sweep_values": [
            "(30,-200),(60,-100)",
            "(30,-150),(60,-100)",
            "(30,-150),(90,-80)",
            "(30,-150),(60,-80),(390,-80)",
            "(30,-200),(60,-120),(90,-100)",
        ],
        # A graduated schedule is swept per step (see expand_graduated_step_ranges):
        # the UI's row lists the strategy's own steps, each with a minutes and a
        # % range.
        "category": "non_whispertrades",
        "group": "exit",
        "section": "Exit Method",
        "description": (
            "EXIT_METHOD = graduated_sl: (minute, loss %) steps with NEGATIVE percents, minutes "
            "counted from the entry fill. A step is in force from the previous step's minute (the "
            "fill, for the first) up to and including its own minute, replaces STOP_LOSS_PCT "
            "meanwhile, and closes the position once profit falls to its % or lower. Entered at "
            "10:01, \"(30,-200),(60,-100)\" stops at a 200% loss from 10:01 through 10:31, then "
            "at a 100% loss through 11:01. After the last step the rule ends: STOP_LOSS_PCT "
            "applies if set, else there is no % stop; end with a long step such as (390,-100) to "
            "keep a level until the close. Same unit as STOP_LOSS_PCT: -200 here = STOP_LOSS_PCT "
            "200. Credit (sold premium): loss as a % of the credit received, any size ((30,-200) "
            "on a 2.00 credit closes when the cost to close reaches 6.00). Debit (bought "
            "premium): loss as a % of the debit paid, from -100 up to just below 0 ((30,-50) on a "
            "2.00 debit closes when the position is worth 1.00 or less; -100 only at $0)."
        ),
    },
    "TIME_STOP_MINUTES": {
        "label": "Timed Exit (Minutes)",
        "param_type": "number",
        "default": 0,
        "min_value": 0,
        "max_value": 390,
        "step": 5,
        "category": "whispertrades",
        "group": "exit",
        "section": "Exit Miscellaneous",
        "description": (
            "Close the position this many minutes after its entry fill (on the clock) if no "
            "other exit has. 0 or absent = off; a time past the close lets it settle."
        ),
        "sweep_min": 30,
        "sweep_max": 180,
        "sweep_step": 15,
    },
    "CLOSE_SHORT_ONLY": {
        "label": "Close Short Strike Only",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "exit",
        "section": "Exit Miscellaneous",
        "description": (
            "Exits (decided at the bid/ask, like every exit) first buy back only the short "
            "strikes at the ask; the long strikes stay on to "
            "expiration (or, with Sell Abandoned Long Strike, are sold at $0.05 once their bids add "
            "up to $0.05). A buy-back that ends unfilled is placed again at the current ask. The "
            "platform cannot re-price or cancel a resting order, so a stale buy-back is bounded: a "
            "loss exit (stop loss, graduated stop, short delta stop, ITM stop, trailing stop, time "
            "stop, exit time) whose shorts are still open 2 minutes after it was requested, or 1 "
            "minute before the session close (15:59; 12:59 on a half-day) if that comes first, is "
            "escalated to a full close "
            "of the whole position, wings included (logged as exit_escalated; the close reason "
            "ends in _escalated). A loss exit requested in the last minute of the session (an "
            "exit time of 15:59 included) is a full close at once. A profit exit (profit target, "
            "graduated target, profit premium value, trailing profit) keeps waiting for its "
            "limit while every loss exit is still checked; a loss exit that trips while the "
            "profit buy-back rests escalates at once. Credit "
            "structures with wings only (ignored for debit structures). Off unless set."
        ),
    },
    "SELL_ABANDONED_LONG": {
        "label": "Sell Abandoned Long Strike",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "exit",
        "section": "Exit Miscellaneous",
        "description": (
            "With Close Short Strike Only: after the shorts are bought back, sell the leftover "
            "long wings with a sell-to-close limit at the $0.05 minimum (WhisperTrades), placed "
            "as soon as their bids add up to $0.05 that day (until then the wings are held). No "
            "effect without Close Short Strike Only (and none after an exit was escalated to a "
            "full close, which sells the wings with the shorts)."
        ),
    },
    "EARLIEST_STOP_TIME": {
        "label": "Earliest Stop Time",
        "param_type": "string",
        "default": None,
        "category": "whispertrades",
        "group": "exit",
        "section": "Monitored Stops",
        "description": (
            "Monitored loss stops (Stop Loss %, the graduated stop, Short Delta Stop) are checked "
            "only from this minute (ET, HH:MM or h:mm AM/PM); trailing stops, profit targets and "
            "timed exits are not affected, and an exit already requested is still retried. A "
            "breach before it counts from this minute. Empty = from the session start."
        ),
    },
    "LATEST_STOP_TIME": {
        "label": "Latest Stop Time",
        "param_type": "string",
        "default": None,
        "category": "whispertrades",
        "group": "exit",
        "section": "Monitored Stops",
        "description": (
            "Monitored loss stops (Stop Loss %, the graduated stop, Short Delta Stop) are checked "
            "only through this minute, inclusive (15:30 = until 15:30:59 ET); trailing stops, "
            "profit targets and timed exits are not affected, and an exit already requested is "
            "still retried. Empty = to the close."
        ),
    },
    "SHORT_DELTA_STOP": {
        "label": "Short Delta Stop (fraction)",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 1.0,
        "step": 0.01,
        "category": "whispertrades",
        "group": "exit",
        "section": "Monitored Stops",
        "description": (
            "Close when the absolute delta of any short leg reaches this value (a fraction: "
            "0.40 = 40-delta), monitored every tick. Must be above the delta the shorts are "
            "sold at (0.5 for an ATM straddle/fly body), or it would close on entry. Credit "
            "structures only. 0 or absent = off."
        ),
        "sweep_min": 0.40,
        "sweep_max": 0.70,
        "sweep_step": 0.05,
    },
    "ITM_STOP_PCT": {
        "label": "ITM % Stop",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 50.0,
        "step": 0.5,
        "category": "whispertrades",
        "group": "exit",
        "section": "Monitored Stops",
        "description": (
            "Close when SPX is this percent of spot beyond a short strike, in the money: puts "
            "(strike - SPX) / SPX x 100, calls (SPX - strike) / SPX x 100, at or above the value "
            "(2 = 2%). A monitored stop: Stop Sensitivity and the stop times apply. Credit "
            "structures only; 0 or empty = off."
        ),
        "sweep_min": 1.0,
        "sweep_max": 5.0,
        "sweep_step": 0.5,
    },
}

NON_WHISPERTRADES_PARAMS: dict[str, dict[str, Any]] = {
    # ------------------------------------------------------------------
    # ENTRY - ORB (Opening Range Breakout) custom descriptor
    # ------------------------------------------------------------------
    "ORB_TIME_START": {
        "label": "ORB Time Start",
        "param_type": "string",
        "default": None,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": (
            "orb / orb_fade: first minute of the opening range (ET). Same setting as ORB "
            "First Bar Time; set only one of the two."
        ),
    },
    "ORB_TIME_END": {
        "label": "ORB Time End",
        "param_type": "string",
        "default": None,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": (
            "orb / orb_fade: end of the opening range (ET, exclusive: the range covers the "
            "minutes before it). Same setting as ORB Range End Time; set only one of the two."
        ),
    },
    "ORB_HIGH_PCT": {
        "label": "ORB Extension %",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 10.0,
        "step": 0.01,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": (
            "orb: how far a candle must close beyond the range high/low, percent (0.1 = "
            "0.1%). Same setting as ORB Padding %; set only one of the two."
        ),
    },
    "ORB_ENABLED": {
        "label": "ORB Filter",
        "param_type": "boolean",
        "default": True,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "orb / orb_fade: false turns the opening-range signal off (the strategy then "
            "enters like the fixed-time model, which validation reports)"
        ),
    },
    "ORB_RANGE_END": {
        "label": "ORB Range End Time",
        "param_type": "string",
        "default": "10:30",
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "orb / orb_fade: end of the opening range (ET, exclusive). Candles are judged "
            "only once they start at or after this time, so the first signal comes at the "
            "close of the first candle after it."
        ),
    },
    "ORB_FIRST_BAR": {
        "label": "ORB First Bar Time",
        "param_type": "string",
        "default": "09:31",
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "orb / orb_fade: first minute of the opening range (ET)",
    },
    "ORB_CANDLE_CLOSE": {
        "label": "ORB Candle Close Offset",
        "param_type": "number",
        "default": 0.0,
        "min_value": -5.0,
        "max_value": 5.0,
        "step": 0.05,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "deprecated": True,
        "description": (
            "Not used: a breakout is judged on candle closes (ORB Candle Minutes) beyond "
            "the range plus ORB Padding %. Values other than 0 are rejected."
        ),
    },
    "ORB_PADDING_PCT": {
        "label": "ORB Padding %",
        "param_type": "number",
        "default": 0.1,
        "min_value": 0.0,
        "max_value": 5.0,
        "step": 0.01,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "orb: a candle must close above range high x (1 + padding) or below range low "
            "x (1 - padding), percent (0.1 = 0.1%)"
        ),
        "sweep_min": 0.0,
        "sweep_max": 0.5,
        "sweep_step": 0.05,
    },
    "ORB_CONFIRMATION_CANDLES": {
        "label": "ORB Confirmation Candles",
        "param_type": "number",
        "default": 1,
        "min_value": 1,
        "max_value": 10,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "orb / orb_fade: consecutive ORB Candle Minutes candles that must close beyond "
            "the level; a close back inside resets the count. The signal then holds until "
            "the next candle close."
        ),
        "sweep_min": 1,
        "sweep_max": 3,
        "sweep_step": 1,
    },
    "ORB_DIRECTION": {
        "label": "ORB Direction",
        "param_type": "select",
        "default": None,
        "options": ["UP", "DOWN", "BOTH"],
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "Which opening-range move to trade. orb: UP = close above the range high, "
            "DOWN = close below the range low. orb_fade: the extension being faded. Empty "
            "= what the structure profits from: breakouts UP for bullish pcs / "
            "call_debit_spread, DOWN for bearish ccs / put_debit_spread, either for "
            "neutral structures; fades the reverse (UP fades for bearish, DOWN for "
            "bullish). A direction the structure loses on is rejected."
        ),
    },
    # ------------------------------------------------------------------
    # ENTRY - Generic breakout levels (manual ORB levels)
    # ------------------------------------------------------------------
    "LOWER_CANDLE_CLOSE": {
        "label": "Lower Candle Minutes",
        "param_type": "number",
        "default": 5,
        "min_value": 1,
        "max_value": 30,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "orb_dual_side: candle size in minutes for lower-side (breakdown) closes (model default 5)",
    },
    "UPPER_CANDLE_CLOSE": {
        "label": "Upper Candle Minutes",
        "param_type": "number",
        "default": 5,
        "min_value": 1,
        "max_value": 30,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "orb_dual_side: candle size in minutes for upper-side (breakout) closes (model default 5)",
    },
    "LOWER_RANGE_END": {
        "label": "Lower Range End",
        "param_type": "string",
        "default": "10:30",
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "orb_dual_side: the lower range is the low from 09:31 until this time (ET, exclusive)",
    },
    "UPPER_RANGE_END": {
        "label": "Upper Range End",
        "param_type": "string",
        "default": "10:30",
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "orb_dual_side: the upper range is the high from 09:31 until this time (ET, exclusive)",
    },
    # ------------------------------------------------------------------
    # ENTRY - Dual-range ORB (independent lower/upper ranges)
    # ------------------------------------------------------------------
    "ENABLE_LOWER": {
        "label": "Enable Lower Range",
        "param_type": "boolean",
        "default": True,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "orb_dual_side: trade breakdowns below the lower range (with Lower Structure)",
    },
    "ENABLE_UPPER": {
        "label": "Enable Upper Range",
        "param_type": "boolean",
        "default": True,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "orb_dual_side: trade breakouts above the upper range (with Upper Structure)",
    },
    "LOWER_FIRST_BAR": {
        "label": "Lower First Bar Time",
        "param_type": "string",
        "default": None,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": (
            "orb_dual_side: earliest candle close (ET) that may trigger a breakdown. Candles "
            "are judged only after Lower Range End, so an earlier time has no effect (empty = "
            "the first candle after the range)"
        ),
    },
    "UPPER_FIRST_BAR": {
        "label": "Upper First Bar Time",
        "param_type": "string",
        "default": None,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": (
            "orb_dual_side: earliest candle close (ET) that may trigger a breakout. Candles "
            "are judged only after Upper Range End, so an earlier time has no effect (empty = "
            "the first candle after the range)"
        ),
    },
    "LOWER_PADDING_PCT": {
        "label": "Lower Range Padding %",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 5.0,
        "step": 0.01,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "orb_dual_side: a candle must close below range low x (1 - padding), percent (0.1 = 0.1%)",
    },
    "UPPER_PADDING_PCT": {
        "label": "Upper Range Padding %",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 5.0,
        "step": 0.01,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "orb_dual_side: a candle must close above range high x (1 + padding), percent (0.1 = 0.1%)",
    },
    "LOWER_CONFIRMATION_CANDLES": {
        "label": "Lower Range Confirmation Candles",
        "param_type": "number",
        "default": 1,
        "min_value": 1,
        "max_value": 10,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": (
            "orb_dual_side: consecutive lower-side candle closes below the level that make "
            "one breakdown trigger (a close back above resets the count)"
        ),
    },
    "UPPER_CONFIRMATION_CANDLES": {
        "label": "Upper Range Confirmation Candles",
        "param_type": "number",
        "default": 1,
        "min_value": 1,
        "max_value": 10,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": (
            "orb_dual_side: consecutive upper-side candle closes above the level that make "
            "one breakout trigger (a close back below resets the count)"
        ),
    },
    # ------------------------------------------------------------------
    # ENTRY - trade caps for dual-range ORB triggers
    # ------------------------------------------------------------------
    "MAX_VALID_TRIGGERS": {
        "label": "Max Valid Triggers",
        "param_type": "number",
        "default": 2,
        "min_value": 0,
        "max_value": 10,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "orb_dual_side: most positions per day over both sides together (0 = no combined cap)",
    },
    "MAX_LOWER_TRIGGERS": {
        "label": "Max Lower Triggers",
        "param_type": "number",
        "default": 1,
        "min_value": 0,
        "max_value": 5,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "orb_dual_side: most breakdown positions per day; each needs a new trigger "
            "(0 = unlimited, i.e. the 5-position maximum)"
        ),
    },
    "MAX_UPPER_TRIGGERS": {
        "label": "Max Upper Triggers",
        "param_type": "number",
        "default": 1,
        "min_value": 0,
        "max_value": 5,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": (
            "orb_dual_side: most breakout positions per day; each needs a new trigger "
            "(0 = unlimited, i.e. the 5-position maximum)"
        ),
    },
    # ------------------------------------------------------------------
    # ENTRY - Trade frequency caps
    # ------------------------------------------------------------------
    "MAX_WEEKLY_TRADES": {
        "label": "Max Weekly Trades",
        "param_type": "number",
        "default": None,
        "min_value": 1,
        "max_value": 50,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Not available: the 0dtespx platform runs each session on its own and does not guarantee strategy state across sessions, so a weekly/monthly count cannot be kept. Empty only.",
    },
    "MAX_MONTHLY_TRADES": {
        "label": "Max Monthly Trades",
        "param_type": "number",
        "default": None,
        "min_value": 1,
        "max_value": 200,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Not available: the 0dtespx platform runs each session on its own and does not guarantee strategy state across sessions, so a weekly/monthly count cannot be kept. Empty only.",
    },
    # ------------------------------------------------------------------
    # EXIT - risk extensions
    # ------------------------------------------------------------------
    "TRAILING_STOP_ENABLED": {
        "label": "Enable Trailing Stop (legacy)",
        "param_type": "boolean",
        "default": False,
        "category": "non_whispertrades",
        "group": "exit",
        "section": "Trailing Stops",
        "deprecated": True,
        "description": (
            "Legacy custom toggle: true is stored as EXIT_METHOD = trailing_stop (with "
            "TRAIL %). Set EXIT_METHOD instead."
        ),
    },
    "EXIT_TIME": {
        "label": "Exit Time (clock)",
        "param_type": "string",
        "default": None,
        "category": "non_whispertrades",
        "group": "exit",
        "section": "Exit Miscellaneous",
        "description": (
            "Close every position still open at this time (ET, HH:MM, 09:32-15:59; e.g. 15:45 for "
            "'flat by 3:45pm'), whatever its profit. It also ends the entry window: no position "
            "opens at or after it. Empty = off (positions are held to their other exits or "
            "settlement). Timed Exit (Minutes) counts from the entry fill instead."
        ),
    },
    # ------------------------------------------------------------------
    # ENTRY - structure selection (0DTE SPX only)
    # ------------------------------------------------------------------
    "STRUCTURE": {
        "label": "Option Structure",
        "param_type": "select",
        # Mandatory and deliberately without a default: a definition without a
        # structure used to be traded silently as a put credit spread.
        "default": None,
        "required": True,
        "options": [
            "pcs", "ccs", "ic", "short_straddle", "short_strangle",
            "long_straddle", "long_strangle", "put_debit_spread", "call_debit_spread",
            "short_butterfly",
        ],
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "Required. Which defined-risk structure to trade (every leg is a same-day SPX "
            "option): pcs/ccs = put/call credit spread, ic = iron condor, short_strangle = "
            "winged short strangle, short_straddle / short_butterfly = short iron butterfly "
            "(ATM body plus wings; the platform refuses naked shorts), long_straddle / "
            "long_strangle = bought ATM / delta-selected put and call, put/call_debit_spread "
            "= buy the delta-selected strike and sell a wing further OTM."
        ),
    },
    "DIRECTION": {
        "label": "Direction",
        "param_type": "select",
        "default": "put",
        "options": ["put", "call", "both"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "Informational: the structure decides the legs (pcs/ccs etc.); a value that "
            "contradicts the structure is reported"
        ),
    },
    "LOWER_STRUCTURE": {
        "label": "Lower Structure",
        "param_type": "select",
        "default": None,
        "options": [
            "pcs", "ccs", "ic", "short_straddle", "short_strangle",
            "long_straddle", "long_strangle", "put_debit_spread", "call_debit_spread",
            "short_butterfly",
        ],
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": (
            "orb_dual_side: structure opened on a lower-range breakdown. Bearish (ccs, "
            "put_debit_spread) or neutral follows the break; a bullish one is a "
            "counter-trend entry (reported). Empty = STRUCTURE. Both sides must be credit "
            "or both debit (one exit plan)."
        ),
    },
    "UPPER_STRUCTURE": {
        "label": "Upper Structure",
        "param_type": "select",
        "default": None,
        "options": [
            "pcs", "ccs", "ic", "short_straddle", "short_strangle",
            "long_straddle", "long_strangle", "put_debit_spread", "call_debit_spread",
            "short_butterfly",
        ],
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": (
            "orb_dual_side: structure opened on an upper-range breakout. Bullish (pcs, "
            "call_debit_spread) or neutral follows the break; a bearish one is a "
            "counter-trend entry (reported). Empty = STRUCTURE."
        ),
    },
    "ORB_DEBUG_LOG": {
        "label": "ORB Diagnostic Log",
        "param_type": "boolean",
        "default": False,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": (
            "orb / orb_fade / orb_dual_side: write ctx.log lines for diagnosis: the opening "
            "range when it closes ('orb_range': high, low, spx) and every candle the breakout "
            "logic judges ('orb_candle': close, levels, consecutive count, signal / trigger "
            "state). Off by default; it changes no trading decision."
        ),
    },
    # ------------------------------------------------------------------
    # ENTRY - GEX regime (not available on the 0dtespx platform)
    # ------------------------------------------------------------------
    "GEX_ENABLED": {
        "label": "GEX Regime Filter",
        "param_type": "boolean",
        "default": False,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Not available: the 0dtespx platform exposes option prices and deltas only (no gamma, no open interest), so dealer gamma exposure cannot be computed. false only.",
    },
    "GEX_MIN": {
        "label": "Total GEX Minimum",
        "param_type": "number",
        "default": None,
        "min_value": -1000.0,
        "max_value": 1000.0,
        "step": 50.0,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Not available: the 0dtespx platform exposes option prices and deltas only (no gamma, no open interest), so dealer gamma exposure cannot be computed. Empty only.",
    },
    "GEX_FROM_CALL_WALL_PCT": {
        "label": "From Call Wall %",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 5.0,
        "step": 0.25,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Not available: the 0dtespx platform exposes option prices and deltas only (no gamma, no open interest), so dealer gamma exposure cannot be computed. Empty only.",
    },
    "GEX_FROM_PUT_WALL_PCT": {
        "label": "From Put Wall %",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 5.0,
        "step": 0.25,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Not available: the 0dtespx platform exposes option prices and deltas only (no gamma, no open interest), so dealer gamma exposure cannot be computed. Empty only.",
    },
    "GEX_FROM_FLIP_PCT": {
        "label": "From Flip Level %",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 3.0,
        "step": 0.25,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Not available: the 0dtespx platform exposes option prices and deltas only (no gamma, no open interest), so dealer gamma exposure cannot be computed. Empty only.",
    },
    # ------------------------------------------------------------------
    # ENTRY - SPX beta weight gate (not available on the 0dtespx platform)
    # ------------------------------------------------------------------
    "BETA_WEIGHT_ENABLED": {
        "label": "SPX Beta Weight Gate",
        "param_type": "boolean",
        "default": False,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Allocation",
        "description": "Not available: strategies on the 0dtespx platform have no account or portfolio data, so a book's beta weight cannot be read. false only.",
    },
    "BETA_WEIGHT_MIN": {
        "label": "Beta Weight Min",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 2.0,
        "step": 0.1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Allocation",
        "description": "Not available: strategies on the 0dtespx platform have no account or portfolio data, so a book's beta weight cannot be read. Empty only.",
    },
    "BETA_WEIGHT_MAX": {
        "label": "Beta Weight Max",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 3.0,
        "step": 0.1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Allocation",
        "description": "Not available: strategies on the 0dtespx platform have no account or portfolio data, so a book's beta weight cannot be read. Empty only.",
    },
    # ------------------------------------------------------------------
    # ENTRY - economic event windows (calendar-driven)
    # ------------------------------------------------------------------
    "OPEX_AVOIDANCE_DAYS": {
        "label": "OpEx Blackout Days",
        "param_type": "number",
        "default": 0,
        "min_value": 0,
        "max_value": 1,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Black out monthly/quad OpEx sessions entirely (calendar-derived)",
    },
    "OUTSIDE_EVENT_CALENDAR": {
        "label": "Sessions Outside the Event Calendar",
        "param_type": "select",
        "default": "SKIP_SESSION",
        "options": ["SKIP_SESSION", "TRADE"],
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "With an FOMC / CPI / NFP / OpEx blackout on: what a session outside the bundled "
            "event dates does (FOMC/CPI/NFP are bundled 2022-01-01 to 2027-12-31; an N-day window "
            "ends N days earlier). SKIP_SESSION "
            "(default, fail closed): no entry that session, logged once as "
            "'event_calendar_gap'. TRADE: the session trades without the blackout, logged the "
            "same way. Validation warns while the bundled dates end within 90 days."
        ),
    },
    "OUTSIDE_MARKET_DATA": {
        "label": "Sessions Outside the Market Data",
        "param_type": "select",
        "default": "SKIP_SESSION",
        "options": ["SKIP_SESSION", "TRADE"],
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "With a filter that reads bundled market data (Daily SMA, Daily RSI, IV Rank, EMA Crossover): "
            "what a session outside the bundled dates does. SKIP_SESSION (default, fail closed): "
            "no entry that session. TRADE: the session trades without those filters (an EMA "
            "crossover then starts its EMAs at the first 5-minute close). Either way the session is "
            "noted once in the strategy log as market_data_gap."
        ),
    },
    "IV_SOURCE": {
        "label": "IV Source",
        "param_type": "select",
        "default": "VIX",
        "options": ["VIX", "ATM_0DTE"],
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "The IV that IV Minimum / Maximum compare. VIX: the live VIX level. ATM_0DTE: today's "
            "at-the-money implied volatility on WhisperTrades' convention: the Black-Scholes IV of "
            "the ATM straddle mid (call + put at ctx.atm_strike()), with the real SPX and strike "
            "(the strike's intrinsic value is priced), no rate or dividend, and the actual time to "
            "the close in calendar years (seconds to the close / (365 x 86400)), solved to "
            "convergence. Annualised over calendar time, intraday it reads well above the VIX: "
            "about 2x on real quotes. The chain is read only inside the entry window (never before "
            "09:31) and until the day's positions have opened; there is no entry on a tick without "
            "quotes."
        ),
    },
    # ------------------------------------------------------------------
    # STRIKE SELECTION - wings / strangles
    # ------------------------------------------------------------------
    "WING_WIDTH": {
        "label": "Wing Width (points)",
        "param_type": "number",
        "default": 5.0,
        "min_value": 1.0,
        "max_value": 50.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "Wing width in points for condors, iron flies and strangles. " + 'Wing precedence (first one set wins): Long Put/Call Width for that leg; then, by structure family, verticals (pcs, ccs, debit spreads): Spread Width % > Spread Width > Wing Width; condor/iron fly (ic, short_straddle, short_butterfly): Wing Width > Spread Width % > Spread Width; short_strangle: Strangle Wing > Wing Width > Spread Width % > Spread Width; otherwise the family default (5 points; strangle 25 points). A width that is not a listed strike resolves to the listed strike nearest to it that lies strictly beyond the anchor strike (ties go to the narrower wing).',
        "sweep_min": 1.0,
        "sweep_max": 30.0,
        "sweep_step": 5.0,
    },
    "LONG_CALL_METHOD": {
        "label": "Long Call Width Method",
        "param_type": "select",
        "default": "WIDTH",
        "options": ["WIDTH", "PREMIUM", "DELTA"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "How the call wing is placed beyond the delta-selected call strike: WIDTH = points, "
            "PREMIUM = the strike whose mid is nearest this many dollars "
            "(WhisperTrades target premium), DELTA = the strike whose |delta| is nearest this "
            "value. The wing is always a listed strike strictly further OTM than the anchor "
            "and never further than Max Spread Width when that is set."
        ),
    },
    "LONG_CALL_VALUE": {
        "label": "Long Call Width",
        "param_type": "number",
        "default": 5.0,
        "min_value": 0.01,
        "max_value": 600.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "Call wing in the unit of Long Call Width Method: points (WIDTH, >= 1), dollars of "
            "the wing's mid (PREMIUM) or a delta fraction (DELTA, below the anchor's delta). "
            "For debit spreads the wing is the SOLD call above the bought one. " + 'Wing precedence (first one set wins): Long Put/Call Width for that leg; then, by structure family, verticals (pcs, ccs, debit spreads): Spread Width % > Spread Width > Wing Width; condor/iron fly (ic, short_straddle, short_butterfly): Wing Width > Spread Width % > Spread Width; short_strangle: Strangle Wing > Wing Width > Spread Width % > Spread Width; otherwise the family default (5 points; strangle 25 points). A width that is not a listed strike resolves to the listed strike nearest to it that lies strictly beyond the anchor strike (ties go to the narrower wing).'
        ),
    },
    "STRANGLE_LONG_METHOD": {
        "label": "Strangle Wing Method",
        "param_type": "select",
        "default": "WIDTH",
        "options": ["WIDTH", "DELTA"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "How the short strangle's wings are placed beyond each short strike: WIDTH = points, DELTA = |delta| target",
    },
    "STRANGLE_LONG_VALUE": {
        "label": "Strangle Wing",
        "param_type": "number",
        "default": 25.0,
        "min_value": 0.01,
        "max_value": 100.0,
        "step": 5.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "Short strangle wing beyond each short strike (not from spot), in the unit of "
            "Strangle Wing Method: points (WIDTH, >= 1) or a delta fraction (DELTA). " + 'Wing precedence (first one set wins): Long Put/Call Width for that leg; then, by structure family, verticals (pcs, ccs, debit spreads): Spread Width % > Spread Width > Wing Width; condor/iron fly (ic, short_straddle, short_butterfly): Wing Width > Spread Width % > Spread Width; short_strangle: Strangle Wing > Wing Width > Spread Width % > Spread Width; otherwise the family default (5 points; strangle 25 points). A width that is not a listed strike resolves to the listed strike nearest to it that lies strictly beyond the anchor strike (ties go to the narrower wing).'
        ),
        "sweep_min": 10.0,
        "sweep_max": 50.0,
        "sweep_step": 10.0,
    },
    "SHORT_EM_PCT": {
        "label": "Short Strikes at Expected Move %",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 300.0,
        "step": 5.0,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "Place the short strikes by the expected move ctx.expected_move() (points, from the "
            "option prices) instead of by delta: this percent of it from spot (100 = at the "
            "expected move, 0 = at spot). Expected Move Rule decides whether the strikes or their breakevens "
            "sit there. pcs, ccs, ic and short_strangle; no entry while the expected move is not "
            "known yet. Empty = by delta."
        ),
        "sweep_min": 50.0,
        "sweep_max": 150.0,
        "sweep_step": 25.0,
    },
    "SHORT_EM_RULE": {
        "label": "Expected Move Rule",
        "param_type": "select",
        "default": "STRIKES",
        "options": ["STRIKES", "BREAKEVENS"],
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "STRIKES: each short strike is the listed strike nearest spot -/+ the expected-move "
            "distance. BREAKEVENS: the short strikes whose breakevens (put strike - total credit, "
            "call strike + total credit, wings included) are nearest spot -/+ that distance, on "
            "either side of it. The builder prices every listed short of each side, from the money "
            "out to two strikes beyond the distance, with its wing at the live mids, then scores "
            "every put / call pair on its own (the summed distance of the two breakevens from their "
            "targets) and keeps the least; on a tie, the pair nearer the money."
        ),
    },
    # ------------------------------------------------------------------
    # ENTRY - volatility percentile / move gates (non-WT)
    # ------------------------------------------------------------------
    "VIX_RANK_MIN": {
        "label": "VIX Rank Min (legacy)",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 5.0,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "deprecated": True,
        "description": (
            "Legacy name of IV Rank Minimum (IV_RANK_MIN), the VIX-proxy rank: stored as "
            "IV_RANK_MIN. The rank is the VIX's position in its 252-day low-high range, not a "
            "percentile."
        ),
    },
    "VIX_RANK_MAX": {
        "label": "VIX Rank Max (legacy)",
        "param_type": "number",
        "default": None,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 5.0,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "deprecated": True,
        "description": (
            "Legacy name of IV Rank Maximum (IV_RANK_MAX), the VIX-proxy rank: stored as "
            "IV_RANK_MAX."
        ),
    },
    "VOL_MOVE_PCT": {
        "label": "VIX Move From Open %",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 50.0,
        "step": 1.0,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Enter only when the VIX has moved at least this many percent from its open, either way (10 = 10%; 0 = off)",
        "sweep_min": 0.0,
        "sweep_max": 20.0,
        "sweep_step": 5.0,
    },
    # ------------------------------------------------------------------
    # ENTRY - ORB candles and fade
    # ------------------------------------------------------------------
    "ORB_CANDLE_MINUTES": {
        "label": "ORB Candle Minutes",
        "param_type": "number",
        "default": 5,
        "min_value": 1,
        "max_value": 30,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": (
            "orb / orb_fade: candle size in minutes (clock-aligned: 5 = 10:30-10:35 ...). "
            "Breaks are judged on candle closes, the last SPX price of each candle."
        ),
    },
    "ORB_FADE_PCT": {
        "label": "ORB Fade Extension %",
        "param_type": "number",
        "default": 0.4,
        "min_value": 0.01,
        "max_value": 2.0,
        "step": 0.1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": (
            "orb_fade: a candle must close at least this far beyond the broken boundary, "
            "percent of it: above range high x (1 + X%) for an up fade, below range low x "
            "(1 - X%) for a down fade (0.4 = 0.4%)"
        ),
        "sweep_min": 0.2,
        "sweep_max": 1.0,
        "sweep_step": 0.1,
    },
    "ORB_FADE_BEFORE": {
        "label": "ORB Fade Cutoff Time",
        "param_type": "string",
        "default": "11:00",
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "orb_fade: fades may open only before this time (ET, exclusive); after the range end",
    },
    # ------------------------------------------------------------------
    # ENTRY - gap / open move gates
    # ------------------------------------------------------------------
    "GAP_DIR": {
        "label": "Gap Direction",
        "param_type": "select",
        "default": "any",
        "options": ["any", "up", "down"],
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Direction of today's opening gap from the previous close: up = open above it, "
            "down = below it, any = either. Alone (Gap Gate 0) it only requires the sign."
        ),
    },
    "GAP_GATE": {
        "label": "Gap Gate %",
        "param_type": "number",
        "default": 0.0,
        "min_value": -10.0,
        "max_value": 10.0,
        "step": 0.1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "Minimum opening gap, percent of the previous close: (open - prev close) / prev "
            "close. A positive X needs a gap of at least X% in the Gap Direction (any = "
            "either way); a negative X a gap down of at least |X|% (0 = off)"
        ),
    },
    "MOVE_FROM_OPEN_PCT": {
        "label": "Move From Open % (signed, legacy)",
        "param_type": "number",
        "default": None,
        "min_value": -5.0,
        "max_value": 5.0,
        "step": 0.1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "deprecated": True,
        "description": (
            "Legacy one-sided form of Min / Max % From Open (same filter as the legacy Move "
            "from Open %): -0.2 is stored as MOVE_FROM_OPEN_MAX=-0.2 (at least 0.2% below the "
            "open), 0.3 as MOVE_FROM_OPEN_MIN=0.3 (0 = off, dropped). Set the Min / Max instead."
        ),
    },
    # ------------------------------------------------------------------
    # ENTRY - strike width as a percent of spot
    # ------------------------------------------------------------------
    "SPREAD_WIDTH_PCT": {
        "label": "Spread Width % of Spot",
        "param_type": "number",
        "default": None,
        "min_value": 0.1,
        "max_value": 20.0,
        "step": 0.5,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "Spread width as a percent of live spot (3 = 3% of spot, so 150 points at 5000). "
            + 'Wing precedence (first one set wins): Long Put/Call Width for that leg; then, by structure family, verticals (pcs, ccs, debit spreads): Spread Width % > Spread Width > Wing Width; condor/iron fly (ic, short_straddle, short_butterfly): Wing Width > Spread Width % > Spread Width; short_strangle: Strangle Wing > Wing Width > Spread Width % > Spread Width; otherwise the family default (5 points; strangle 25 points). A width that is not a listed strike resolves to the listed strike nearest to it that lies strictly beyond the anchor strike (ties go to the narrower wing).'
        ),
    },
    # ------------------------------------------------------------------
    # ENTRY - RSI momentum filter
    # ------------------------------------------------------------------
    "RSI_ENABLED": {
        "label": "RSI Filter",
        "param_type": "boolean",
        "default": False,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Enable the RSI filter: Wilder RSI of 1-minute SPX closes, reset every session",
    },
    "RSI_PERIOD": {
        "label": "RSI Period",
        "param_type": "number",
        "default": 14,
        "min_value": 2,
        "max_value": 200,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": (
            "RSI period in 1-minute closes: seeded with the mean gain/loss of the first "
            "period changes, then Wilder smoothing avg = (avg x (period - 1) + change) / period"
        ),
        "sweep_min": 5,
        "sweep_max": 30,
        "sweep_step": 5,
    },
    "RSI_LEVEL": {
        "label": "RSI Level",
        "param_type": "number",
        "default": 50.0,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 1.0,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "RSI threshold the relationship is checked against (typically 30 or 70)",
    },
    "RSI_MODE": {
        "label": "RSI Relationship",
        "param_type": "select",
        "default": "NONE",
        "options": ["NONE", "ABOVE_LEVEL", "BELOW_LEVEL"],
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Require RSI above (momentum up) or below (oversold) the level; NONE disables",
    },
    # ------------------------------------------------------------------
    # ENTRY - trend direction
    # ------------------------------------------------------------------
    "TREND_DIRECTION": {
        "label": "Trend Direction",
        "param_type": "select",
        "default": "both",
        "options": ["up", "down", "both"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Technical Filters",
        "description": (
            "Not used: the direction of an MA filter is its mode (PRICE_ABOVE/BELOW, "
            "CROSS_UP/DOWN). both only; up/down are rejected so they are never ignored."
        ),
    },
    # ------------------------------------------------------------------
    # ENTRY - expiry selection
    # ------------------------------------------------------------------
    "DTE": {
        "label": "Days To Expiration",
        "param_type": "number",
        "default": 0,
        "min_value": 0,
        "max_value": 1,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "Only same-day (0DTE) SPX options are traded on the 0dtespx platform: 0 only.",
    },
    # ------------------------------------------------------------------
    # ENTRY - premium bounds
    # ------------------------------------------------------------------
    "PREMIUM_MIN": {
        "label": "Minimum Premium ($/share)",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 10.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "Skip the entry (no order that tick) when the order's premium, the credit "
            "received or debit paid after tick rounding, is below this (0 = off)"
        ),
    },
    "PREMIUM_MAX": {
        "label": "Maximum Premium ($/share)",
        "param_type": "number",
        "default": None,
        "min_value": 0.05,
        "max_value": 100.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": (
            "Skip the entry (no order that tick) when the order's premium, the credit "
            "received or debit paid after tick rounding, is above this (empty = off)"
        ),
    },
}

ALL_PARAMS: dict[str, dict[str, Any]] = {
    **WHISPERTRADES_PARAMS,
    **NON_WHISPERTRADES_PARAMS,
}


# ============================================================================
# Units (CONTRACT section 1): every parameter declares its unit
# ============================================================================

#: Allowed ``unit`` values. ``ratio`` (dimensionless: beta weight, GEX) is an
#: addition to the contract list for quantities that are none of the others.
PARAM_UNITS = (
    "percent", "delta", "points", "usd", "minutes", "time", "count",
    "bool", "enum", "list", "text", "ratio",
)

#: Units of the numeric parameters. ``percent``: 50 means 50 %, 0.25 means
#: 0.25 %, converted to a fraction only by :func:`percent_to_fraction`.
#: ``delta``: a fraction 0-1. ``points``: SPX index points (VIX/RSI levels are
#: index points of their own index). ``usd``: dollars per share.
_NUMBER_UNITS: dict[str, str] = {
    "MAX_DAILY_TRADES": "count",
    "MINUTES_BETWEEN_POSITIONS": "minutes",
    "VIX_MIN": "points",
    "VIX_MAX": "points",
    "VIX_LEVEL_GATE": "points",
    "VIX_MOVE_GATE": "points",
    "IV_RANK_MIN": "percent",
    "IV_RANK_MAX": "percent",
    "IV_DIFF_MIN": "points",
    "IV_MIN": "percent",
    "IV_MAX": "percent",
    "DAILY_SMA_DAYS": "count",
    "DAILY_SMA_PCT": "percent",
    "DAILY_RSI_PERIOD": "count",
    "DAILY_RSI_LEVEL": "points",
    "EMA_CROSS_FAST": "count",
    "EMA_CROSS_SLOW": "count",
    "EMA_CROSS_THRESHOLD_PCT": "percent",
    "SHORT_PUT_OTM_PCT": "percent",
    "SHORT_CALL_OTM_PCT": "percent",
    "SHORT_EM_PCT": "percent",
    "ITM_STOP_PCT": "percent",
    "MOVE_FROM_PRIOR_CLOSE": "percent",
    "MOVE_FROM_OPEN": "percent",
    "MOVE_FROM_OPEN_MIN": "percent",
    "MOVE_FROM_OPEN_MAX": "percent",
    "MOVE_FROM_PRIOR_CLOSE_MIN": "percent",
    "MOVE_FROM_PRIOR_CLOSE_MAX": "percent",
    "MOVE_FROM_TODAY_HIGH": "percent",
    "MOVE_FROM_TODAY_LOW": "percent",
    "MOVE_FROM_PRIOR_HIGH": "percent",
    "MOVE_FROM_PRIOR_LOW": "percent",
    "MOVE_FROM_CLOSE": "percent",
    "CIC_FAST_LENGTH": "count",
    "CIC_SLOW_LENGTH": "count",
    "EMA_LENGTH": "count",
    "EMA_THRESHOLD_PCT": "percent",
    "SMA_LENGTH": "count",
    "SMA_THRESHOLD_PCT": "percent",
    "DTE_MIN": "count",
    "DTE_MAX": "count",
    "SHORT_PUT_DELTA": "delta",
    "SHORT_CALL_DELTA": "delta",
    "SHORT_PUT_DELTA_MIN": "delta",
    "SHORT_PUT_DELTA_MAX": "delta",
    "SHORT_CALL_DELTA_MIN": "delta",
    "SHORT_CALL_DELTA_MAX": "delta",
    "CENTER_CALL_DELTA": "delta",
    "CENTER_PUT_DELTA": "delta",
    "LONG_PUT_VALUE": "points",
    "LONG_CALL_VALUE": "points",
    "LONG_PUT_DELTA": "delta",
    "LONG_CALL_DELTA": "delta",
    "STRANGLE_LONG_VALUE": "points",
    "MAX_SPREAD_WIDTH": "points",
    "SPREAD_WIDTH": "points",
    "WING_WIDTH": "points",
    "SPREAD_WIDTH_PCT": "percent",
    "FOMC_AVOIDANCE_DAYS": "count",
    "CPI_AVOIDANCE_DAYS": "count",
    "NFP_AVOIDANCE_DAYS": "count",
    "FOMC_DAYS_BEFORE": "count",
    "FOMC_DAYS_AFTER": "count",
    "CPI_DAYS_BEFORE": "count",
    "CPI_DAYS_AFTER": "count",
    "NFP_DAYS_BEFORE": "count",
    "NFP_DAYS_AFTER": "count",
    "OPEX_AVOIDANCE_DAYS": "count",
    "POSITION_SIZE": "count",
    "FEE_PER_CONTRACT": "usd",
    "ASSIGNMENT_FEE": "usd",
    "SLIPPAGE_ENTRY_PCT": "percent",
    "SLIPPAGE_EXIT_PCT": "percent",
    "PROFIT_TARGET_PCT": "percent",
    "STOP_LOSS_PCT": "percent",
    "PREMIUM_STOP": "usd",
    "ARM_PCT": "percent",
    "TRAIL_PCT": "percent",
    "ENTRY_MIN_EPOCH": "minutes",
    "ENTRY_WINDOW_MINUTES": "minutes",
    "SCAN_INTERVAL_MINUTES": "minutes",
    "TIME_STOP_MINUTES": "minutes",
    "SHORT_DELTA_STOP": "delta",
    "ORB_HIGH_PCT": "percent",
    "ORB_CANDLE_CLOSE": "percent",
    "ORB_PADDING_PCT": "percent",
    "ORB_CONFIRMATION_CANDLES": "count",
    "ORB_CANDLE_MINUTES": "minutes",
    "ORB_FADE_PCT": "percent",
    "LOWER_CANDLE_CLOSE": "minutes",
    "UPPER_CANDLE_CLOSE": "minutes",
    "LOWER_PADDING_PCT": "percent",
    "UPPER_PADDING_PCT": "percent",
    "LOWER_CONFIRMATION_CANDLES": "count",
    "UPPER_CONFIRMATION_CANDLES": "count",
    "MAX_VALID_TRIGGERS": "count",
    "MAX_LOWER_TRIGGERS": "count",
    "MAX_UPPER_TRIGGERS": "count",
    "MAX_WEEKLY_TRADES": "count",
    "MAX_MONTHLY_TRADES": "count",
    "GEX_MIN": "ratio",
    "GEX_FROM_CALL_WALL_PCT": "percent",
    "GEX_FROM_PUT_WALL_PCT": "percent",
    "GEX_FROM_FLIP_PCT": "percent",
    "BETA_WEIGHT_MIN": "ratio",
    "BETA_WEIGHT_MAX": "ratio",
    "VIX_RANK_MIN": "percent",
    "VIX_RANK_MAX": "percent",
    "VOL_MOVE_PCT": "percent",
    "GAP_GATE": "percent",
    "MOVE_FROM_OPEN_PCT": "percent",
    "RSI_PERIOD": "count",
    "RSI_LEVEL": "points",
    "DTE": "count",
    "PREMIUM_MIN": "usd",
    "PREMIUM_MAX": "usd",
}

#: Wing values whose unit follows a method parameter. ``unit`` carries the
#: unit of the default method (WIDTH); ``units_by_method`` the full mapping.
_UNITS_BY_METHOD: dict[str, tuple[str, dict[str, str]]] = {
    "LONG_PUT_VALUE": ("LONG_PUT_METHOD", {"WIDTH": "points", "PREMIUM": "usd", "DELTA": "delta"}),
    "LONG_CALL_VALUE": ("LONG_CALL_METHOD", {"WIDTH": "points", "PREMIUM": "usd", "DELTA": "delta"}),
    "STRANGLE_LONG_VALUE": ("STRANGLE_LONG_METHOD", {"WIDTH": "points", "DELTA": "delta"}),
}


def _assign_units() -> None:
    """Attach ``unit`` (and method-dependent units) to every definition."""
    by_type = {"boolean": "bool", "select": "enum", "list": "list", "graduated": "list", "string": "time"}
    for name, definition in ALL_PARAMS.items():
        if definition["param_type"] == "number":
            unit = _NUMBER_UNITS.get(name)
        else:
            unit = by_type.get(definition["param_type"], "text")
        if unit not in PARAM_UNITS:
            raise RuntimeError("catalog parameter %s has no declared unit" % name)
        definition["unit"] = unit
        if name in _UNITS_BY_METHOD:
            method_param, units = _UNITS_BY_METHOD[name]
            definition["unit_method_param"] = method_param
            definition["units_by_method"] = dict(units)


_assign_units()


# ============================================================================
# Support (additive catalog field ``support``): what each parameter does
# ============================================================================
#
# * ``strategy`` -- read by the generated strategy: setting it changes the
#   code (tests/test_strategy_param_coverage.py proves this for every one).
# * ``informational`` -- stored and shown, never read by the strategy (costs:
#   the platform applies its own fill and fee model; DIRECTION: the structure
#   decides the legs; DTE_MAX: every leg is 0DTE, which any maximum allows).
# * ``unsupported`` -- the 0dtespx platform cannot express it. Only the
#   ``neutral`` value(s) are accepted; anything else is rejected with
#   ``unsupported_reason`` instead of being silently ignored.

_INFORMATIONAL = {
    "DIRECTION": "The structure decides the legs; DIRECTION is checked against it.",
    "FEE_PER_CONTRACT": "The platform applies its own fee model.",
    "ASSIGNMENT_FEE": "The platform applies its own fee model.",
    "SLIPPAGE_ENTRY_PCT": "The platform applies its own fill model.",
    "SLIPPAGE_EXIT_PCT": "The platform applies its own fill model.",
    "ENTRY_MIN_EPOCH": "Deprecated and dropped from definitions.",
    "DTE_MAX": "Every leg is a same-day (0DTE) option, which any maximum allows.",
    "ENTRY_MODE": "Selects exact vs window entry timing; effective behaviour is driven by the window bounds and SCAN_INTERVAL_MINUTES.",
    "CONDITION_POLICY": "Policy for window entries (only first_match is currently supported).",
}

#: Unsupported features: reason, optional on/off switch, and each parameter's
#: neutral values (``None`` is always neutral). While a feature's switch is
#: off its other parameters have no effect (reported, not rejected).
UNSUPPORTED_FEATURES: dict[str, dict[str, Any]] = {
    "IV difference": {
        "reason": (
            "IV difference is not available on the 0dtespx platform: it compares the IV of "
            "two expirations, and strategies see only same-day (0DTE) options"
        ),
        "params": {"IV_DIFF_MIN": (0,)},
    },
    "GEX": {
        "reason": (
            "Dealer gamma exposure (GEX) is not available on the 0dtespx platform: the "
            "option chain carries prices and deltas only (no gamma, no open interest)"
        ),
        "switch": "GEX_ENABLED",
        "params": {"GEX_ENABLED": (False,), "GEX_MIN": (), "GEX_FROM_CALL_WALL_PCT": (),
                   "GEX_FROM_PUT_WALL_PCT": (), "GEX_FROM_FLIP_PCT": ()},
    },
    "beta weight": {
        "reason": (
            "Portfolio beta weight is not available on the 0dtespx platform: strategies "
            "have no account or portfolio data"
        ),
        "switch": "BETA_WEIGHT_ENABLED",
        "params": {"BETA_WEIGHT_ENABLED": (False,), "BETA_WEIGHT_MIN": (), "BETA_WEIGHT_MAX": ()},
    },
    "prior-session high/low": {
        "reason": (
            "The previous session's high and low are not available on the 0dtespx "
            "platform (only its close: use MOVE_FROM_PRIOR_CLOSE_MIN / _MAX)"
        ),
        "params": {"MOVE_FROM_PRIOR_HIGH": (0,), "MOVE_FROM_PRIOR_LOW": (0,)},
    },
    "move from close": {
        "reason": (
            "WhisperTrades % From Close is the previous session's close: use "
            "MOVE_FROM_PRIOR_CLOSE_MIN / MOVE_FROM_PRIOR_CLOSE_MAX"
        ),
        "params": {"MOVE_FROM_CLOSE": (0,)},
    },
    "candle-in-candle": {
        "reason": "Candle-in-candle (CIC) crossovers are not implemented by the 0dtespx strategy generator",
        "switch": "CIC_ENABLED",
        "params": {"CIC_ENABLED": (False,), "CIC_FAST_LENGTH": (), "CIC_SLOW_LENGTH": (),
                   "CIC_DIRECTION": ()},
    },
    "expiry": {
        "reason": "Only same-day (0DTE) SPX options are traded on the 0dtespx platform",
        "params": {"DTE": (0,), "DTE_MIN": (0,), "DTE_MODE": ("0DTE",)},
    },
    "frequency": {
        "reason": (
            "Only daily trading is available: the 0dtespx platform runs each session on "
            "its own and does not guarantee strategy state across sessions, so weekly or "
            "monthly counts cannot be kept. Repeated positions within a day are "
            "MAX_DAILY_TRADES (with MINUTES_BETWEEN_POSITIONS)"
        ),
        "params": {"FREQUENCY": ("DAILY",), "SAME_DAY_REENTRY": (False,),
                   "MAX_WEEKLY_TRADES": (), "MAX_MONTHLY_TRADES": ()},
    },
    "ORB candle close offset": {
        "reason": (
            "ORB_CANDLE_CLOSE is not used: a breakout is judged on ORB_CANDLE_MINUTES "
            "candle closes beyond the range plus ORB_PADDING_PCT"
        ),
        "params": {"ORB_CANDLE_CLOSE": (0,)},
    },
    "trend direction": {
        "reason": (
            "TREND_DIRECTION is not used: an MA filter's direction is its mode "
            "(EMA_PRICE_MODE / SMA_PRICE_MODE: PRICE_ABOVE/BELOW, CROSS_UP/DOWN)"
        ),
        "params": {"TREND_DIRECTION": ("both",)},
    },
}

_UNSUPPORTED_PARAM_FEATURE = {
    name: feature for feature, spec in UNSUPPORTED_FEATURES.items() for name in spec["params"]
}


def _is_neutral(value: Any, neutral: tuple) -> bool:
    if value is None or (isinstance(value, str) and not value.strip()):
        return True
    for option in neutral:
        if isinstance(option, bool) or isinstance(value, bool):
            if isinstance(option, bool) and isinstance(value, bool) and option == value:
                return True
            continue
        if isinstance(option, str):
            if isinstance(value, str) and value.strip().lower() == option.lower():
                return True
            continue
        try:
            if float(value) == float(option):
                return True
        except (TypeError, ValueError):
            pass
    return False


def _assign_support() -> None:
    for name, definition in ALL_PARAMS.items():
        if name in _INFORMATIONAL:
            definition["support"] = "informational"
            definition["support_note"] = _INFORMATIONAL[name]
        elif name in _UNSUPPORTED_PARAM_FEATURE:
            feature = UNSUPPORTED_FEATURES[_UNSUPPORTED_PARAM_FEATURE[name]]
            definition["support"] = "unsupported"
            definition["support_note"] = feature["reason"] + "."
            definition["neutral"] = list(feature["params"][name]) or [None]
        else:
            definition["support"] = "strategy"


_assign_support()


def unsupported_problems(params: dict[str, Any]) -> tuple[list[str], list[str]]:
    """``(rejected, no_effect)`` messages for features the platform cannot express.

    ``rejected``: a feature is switched on, or one of its parameters has a
    value other than its neutral one. ``no_effect``: parameters of a feature
    whose switch is off. ``params`` is a canonical definition (only what the
    definition itself sets, never catalog defaults).
    """
    rejected: list[str] = []
    no_effect: list[str] = []
    for feature, spec in UNSUPPORTED_FEATURES.items():
        switch = spec.get("switch")
        switched_on = switch is not None and not _is_neutral(params.get(switch), spec["params"][switch])
        active = []
        for name, neutral in spec["params"].items():
            if name in params and not _is_neutral(params[name], neutral):
                active.append("%s=%r" % (name, params[name]))
        if not active:
            continue
        if switch is not None and not switched_on:
            no_effect.append("%s has no effect (%s is off). %s." % (", ".join(active), switch, spec["reason"]))
        else:
            rejected.append("%s: %s." % (", ".join(active), spec["reason"]))
    return rejected, no_effect


def percent_to_fraction(value: Any) -> float:
    """The single percent -> fraction conversion: exactly ``value / 100``.

    Applies to every ``unit == "percent"`` parameter; there is deliberately no
    magnitude-dependent guessing (0.5 means 0.5 %, never 50 %).
    """
    return float(value) / 100.0


# ============================================================================
# Helper Functions
# ============================================================================

#: Accepted aliases for catalog parameter names (legacy import/sample files).
_PARAM_ALIASES = {
    "ENTRY_TIME": "ENTRY_TIME_START",
    "entry_mode": "ENTRY_MODE",
    "window_start": "ENTRY_TIME_START",
    "window_end": "ENTRY_TIME_END",
    "window_minutes": "ENTRY_WINDOW_MINUTES",
    "scan_interval_minutes": "SCAN_INTERVAL_MINUTES",
    "condition_policy": "CONDITION_POLICY",
    "PROFIT_TARGET_DOLLARS": "PROFIT_TARGET_PCT",
    "SHORT_PUT_PREMIUM_MIN": "PREMIUM_MIN",
    "SHORT_PUT_PREMIUM_MAX": "PREMIUM_MAX",
    "TRAIL_ARM_PCT": "ARM_PCT",
    "TRAIL_AFTER_PCT": "ARM_PCT",
    "ORB_FILTER_ENABLED": "ORB_ENABLED",
    "SPREAD_WIDTH_POINTS": "SPREAD_WIDTH",
    "EMA_CROSS_TYPE": "EMA_CROSS_DIRECTION",
    "EMA_CROSS_PCT": "EMA_CROSS_THRESHOLD_PCT",
}

#: Legacy per-leg wing deltas: ``LONG_PUT_DELTA`` is a DELTA wing, i.e.
#: ``LONG_PUT_VALUE`` *with* ``LONG_PUT_METHOD=DELTA`` (read as a plain
#: ``LONG_PUT_VALUE`` it was a 0.1-point width). They are deprecated catalog
#: names of their own, not entries of :data:`_PARAM_ALIASES`, so the meaning
#: survives every per-name canonicalisation (an import path that renames
#: names one at a time with :func:`normalise_param_name`) and is applied by
#: :func:`canonicalise_definition`, which generation and every ``validate_*``
#: run. Legacy name -> (value parameter, method parameter).
LEGACY_WING_DELTAS = {
    "LONG_PUT_DELTA": ("LONG_PUT_VALUE", "LONG_PUT_METHOD"),
    "LONG_CALL_DELTA": ("LONG_CALL_VALUE", "LONG_CALL_METHOD"),
}

def _fold_legacy_wing_deltas(out: dict[str, Any]) -> None:
    """Fold ``LONG_<SIDE>_DELTA`` into ``LONG_<SIDE>_VALUE`` + ``METHOD=DELTA`` (in place).

    A legacy name that disagrees with the definition's own value or method
    parameter is kept, so :func:`validate_structure` reports the conflict
    (and generation refuses it) instead of one of them silently winning.
    """
    for legacy, (value_key, method_key) in LEGACY_WING_DELTAS.items():
        if legacy not in out:
            continue
        method = str(out.get(method_key) or "").strip().upper()
        if method not in ("", "DELTA"):
            continue
        if value_key in out and not (method == "DELTA" and _same_number(out[value_key], out[legacy])):
            continue
        out[value_key] = out.pop(legacy)
        out[method_key] = "DELTA"


#: Legacy one-sided price-move filters, folded by :func:`canonicalise_definition`
#: into the WhisperTrades two-sided bounds: legacy name -> (MIN name, MAX name).
#: A positive legacy value is a minimum ("at least X% above"), a negative one a
#: maximum ("at least |X|% below"); 0 was "off" and is dropped. Like
#: :data:`LEGACY_WING_DELTAS` they stay catalog names of their own (deprecated)
#: so the meaning survives per-name canonicalisation.
LEGACY_MOVE_BOUNDS = {
    "MOVE_FROM_OPEN": ("MOVE_FROM_OPEN_MIN", "MOVE_FROM_OPEN_MAX"),
    "MOVE_FROM_OPEN_PCT": ("MOVE_FROM_OPEN_MIN", "MOVE_FROM_OPEN_MAX"),
    "MOVE_FROM_PRIOR_CLOSE": ("MOVE_FROM_PRIOR_CLOSE_MIN", "MOVE_FROM_PRIOR_CLOSE_MAX"),
}


def legacy_move_bound(name: str, value: Any) -> Optional[tuple[str, float]]:
    """``(bound name, value)`` a legacy move value folds into; ``None`` for 0 (off) or a non-number."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number == 0:
        return None
    lo, hi = LEGACY_MOVE_BOUNDS[name]
    return (lo if number > 0 else hi), number


def _fold_legacy_moves(out: dict[str, Any]) -> None:
    """Fold MOVE_FROM_OPEN / MOVE_FROM_OPEN_PCT / MOVE_FROM_PRIOR_CLOSE into the MIN / MAX bounds (in place).

    A legacy value that conflicts (the bound it maps to holds another value,
    or the opposite bound is set too, or the two MOVE_FROM_OPEN spellings
    disagree) is kept, so validation reports the conflict (and generation
    refuses it) instead of one of them silently winning. A legacy 0 (off) is
    dropped; a non-number is kept for validation to report.
    """
    fa = legacy_move_bound("MOVE_FROM_OPEN", out.get("MOVE_FROM_OPEN"))
    fb = legacy_move_bound("MOVE_FROM_OPEN_PCT", out.get("MOVE_FROM_OPEN_PCT"))
    spellings_disagree = fa is not None and fb is not None and fa != fb
    for legacy, (lo, hi) in LEGACY_MOVE_BOUNDS.items():
        if legacy not in out or (legacy.startswith("MOVE_FROM_OPEN") and spellings_disagree):
            continue
        folded = legacy_move_bound(legacy, out[legacy])
        if folded is None:
            if _is_zero(out[legacy]):
                del out[legacy]
            continue
        target, value = folded
        other = hi if target == lo else lo
        if out.get(other) is not None:
            continue
        if out.get(target) is not None and not _same_number(out[target], value):
            continue
        out[target] = value
        del out[legacy]


#: Legacy names of the IV rank bounds (VIX percentile rank), folded by
#: :func:`canonicalise_definition` into IV_RANK_MIN / IV_RANK_MAX, the VIX-proxy
#: IV rank. Like :data:`LEGACY_MOVE_BOUNDS` they stay deprecated catalog names,
#: so the meaning survives per-name canonicalisation; one that disagrees with
#: the IV_RANK_* value it maps to is kept for validation to report.
LEGACY_RANK_BOUNDS = {"VIX_RANK_MIN": "IV_RANK_MIN", "VIX_RANK_MAX": "IV_RANK_MAX"}


def _fold_legacy_ranks(out: dict[str, Any]) -> None:
    """Fold VIX_RANK_MIN / VIX_RANK_MAX into IV_RANK_MIN / IV_RANK_MAX (in place)."""
    for legacy, target in LEGACY_RANK_BOUNDS.items():
        if legacy not in out:
            continue
        if target in out and not _same_number(out[target], out[legacy]):
            continue
        value = out.pop(legacy)
        out.setdefault(target, value)


def _is_zero(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        return float(value) == 0
    except (TypeError, ValueError):
        return False


def _same_number(a: Any, b: Any) -> bool:
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return a == b


def _normalise_clock_time(value: Any) -> Any:
    """Canonical ``HH:MM`` of a session time (see :mod:`backend.signals.schedule`).

    WhisperTrades' suffix-less afternoon times ("03:56" = 15:56) and
    "3:55 PM" forms become 24-hour times; a value that is not a session time
    ("08:45", "16:00", "12:00:30") is returned unchanged so validation reports
    it instead of it being guessed at.
    """
    return canonical_clock_time(value)


#: Clock-time parameters (every ``string`` parameter is a session time).
TIME_PARAMS = frozenset(n for n, d in ALL_PARAMS.items() if d["param_type"] == "string") | {"ENTRY_TIME"}

#: Parameters naming a structure.
STRUCTURE_PARAMS = ("STRUCTURE", "LOWER_STRUCTURE", "UPPER_STRUCTURE")


def _canonical_option(options: list, value: Any) -> Any:
    """Map ``value`` case-insensitively onto the catalog's canonical option."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    for option in options:
        if isinstance(option, str) and option.lower() == text.lower():
            return option
    return value


def canonical_structure(value: Any) -> Optional[str]:
    """Canonical STRUCTURE key (aliases and any case accepted), else ``None``."""
    from .signals.entrymodels import canonical_structure as _canonical

    return _canonical(value)


def normalise_param_value(name: str, value: Any) -> Any:
    """Bring one imported/swept value onto the catalog's canonical form.

    * Numbers are never rescaled: every value is already in its declared
      ``unit`` (CONTRACT section 1). A whole delta (25) or a fractional
      percent (0.5 meaning 50 %) is not guessed at; validation rejects values
      outside the catalog range instead. A numeric string of a number
      parameter is parsed (``'0.25'`` -> 0.25, ``'200'`` -> 200.0), so the
      per-name check agrees with ``validate_definition`` and generation.
    * Select values are matched case-insensitively and returned in the
      catalog's canonical spelling (``"BOTH"`` -> ``"both"`` for
      TREND_DIRECTION); STRUCTURE aliases (``iron_condor``) become their key.
    * Clock times (every time parameter) become ``HH:MM`` 24-hour session
      times; DAYS_OF_WEEK becomes sorted full day names.
    * Graduated schedules (GRADUATED_TP / GRADUATED_SL) become their
      canonical text, sorted by minute: ``[[60, 25], [30, 50]]`` and
      ``"(60,25), (30,50)"`` are ``"(30,50),(60,25)"`` (see
      :func:`canonical_schedule`).
    """
    if name in TIME_PARAMS:
        return _normalise_clock_time(value)
    if ALL_PARAMS.get(name, {}).get("param_type") == "graduated":
        return canonical_schedule(value)
    if name in STRUCTURE_PARAMS:
        return canonical_structure(value) or value
    if name == "DAYS_OF_WEEK":
        # One decoder for every accepted form (full names, abbreviations,
        # WhisperTrades letters); an undecodable value stays as given.
        return canonical_days_of_week(value)
    if name in ("STOP_SENSITIVITY", "TRAIL_SENSITIVITY") and isinstance(value, str):
        # WhisperTrades spells the levels "Super Patient" ... "Normal" ...
        key = "_".join(value.strip().upper().replace("-", " ").split())
        value = {"NORMAL": "NEUTRAL"}.get(key, key)
    definition = ALL_PARAMS.get(name)
    if definition is not None and definition.get("param_type") == "select":
        return _canonical_option(definition.get("options", []), value)
    if definition is not None and definition.get("param_type") == "number" and isinstance(value, str):
        # Parsing, not unit guessing: '0.25' -> 0.25, '200' -> 200.0 (never rescaled).
        # A string that is not a finite number stays as given for validation to refuse.
        try:
            number = float(value.strip())
        except ValueError:
            return value
        return number if math.isfinite(number) else value
    return value


#: Legacy exit toggles and the EXIT_METHOD each one means (CONTRACT section 4).
_LEGACY_EXIT_TOGGLES = (("USE_TRAILING_STOP", "trailing_profit"), ("TRAILING_STOP_ENABLED", "trailing_stop"))

#: Parameters that are accepted but ignored, and dropped from canonical definitions.
_DROPPED_PARAMS = ("ENTRY_MIN_EPOCH",)


def _canonical_exit_toggles(out: dict[str, Any]) -> None:
    """Fold the legacy trailing toggles into EXIT_METHOD (in place).

    ``USE_TRAILING_STOP=true`` without an EXIT_METHOD becomes
    ``EXIT_METHOD=trailing_profit`` (``TRAILING_STOP_ENABLED`` likewise
    ``trailing_stop``) and the toggle is dropped; a false toggle, or one that
    agrees with the method, is dropped too. A toggle contradicting an explicit
    EXIT_METHOD is kept so validation reports it.
    """
    from .engine_parts import _flag

    for legacy, method in _LEGACY_EXIT_TOGGLES:
        if legacy not in out:
            continue
        current = str(out.get("EXIT_METHOD") or "").strip().lower()
        if not _flag(out[legacy]) or current == method:
            del out[legacy]
        elif not current:
            out["EXIT_METHOD"] = method
            del out[legacy]
    for name in _DROPPED_PARAMS:
        out.pop(name, None)


def canonicalise_definition(params: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Canonical form of a whole definition (idempotent).

    Unwraps ``{"value": ...}`` wrappers, drops ``None`` values, maps legacy
    names onto catalog names (plus the method a legacy name implies),
    canonicalises each value with :func:`normalise_param_value`, folds the
    legacy trailing toggles into EXIT_METHOD and drops ignored parameters
    (see :func:`_canonical_exit_toggles`).
    """
    source = params or {}
    out: dict[str, Any] = {}
    for name, value in source.items():
        if isinstance(value, dict) and "value" in value:
            value = value["value"]
        if value is None:
            continue
        canonical = normalise_param_name(str(name))
        out[canonical] = normalise_param_value(canonical, value)
    _fold_legacy_wing_deltas(out)
    _fold_legacy_moves(out)
    _fold_legacy_ranks(out)
    _canonical_exit_toggles(out)
    return out


@dataclass(frozen=True)
class DefinitionReport:
    """What validation found in a definition.

    ``problems`` are fatal: the definition cannot be traded as written, so
    generation raises (:class:`backend.engine_parts.StrategyDefinitionError`)
    and a caller must reject it. ``warnings`` are settings that have no effect
    (a stop that can never trigger, a parameter the chosen method or model
    does not read, a superseded wing width ...) or a heads-up about the
    bundled data (the event calendar ending soon). Generation accepts them
    and leaves the dead settings out; a caller shows them but never rejects
    on them.
    """

    problems: list[str]
    warnings: list[str]


def analyse_definition(params: Optional[dict[str, Any]], today: Optional[date] = None) -> DefinitionReport:
    """Every finding of :func:`validate_definition` and :func:`definition_warnings` at once."""
    p = canonicalise_definition(params)
    problems: list[str] = []
    warnings: list[str] = []
    s_fatal, s_dead = structure_report(p)
    e_fatal, e_dead = _entry_report(p)
    x_fatal, x_dead = _exit_report(p)
    for msg in s_fatal + e_fatal + x_fatal:
        if msg not in problems:
            problems.append(msg)
    if not problems:
        # What only the generator checks (MAX_DAILY_TRADES 1-5, whole avoidance
        # days, a delta outside 0-1, the 24 KB limit ...): validation accepts
        # exactly what generation accepts.
        from .starlark_gen import generate_strategy_code

        try:
            generate_strategy_code("validation", p)
        except ValueError as exc:  # StrategyDefinitionError included
            problems.append(str(exc))
        except Exception as exc:  # a definition the generator cannot read at all
            problems.append("The strategy cannot be generated: %s: %s" % (type(exc).__name__, exc))
    for msg in (s_dead + e_dead + x_dead + clock_warnings(p) + calendar_warnings(p, today)
                + market_data_warnings(p, today)):
        if msg not in problems and msg not in warnings:
            warnings.append(msg)
    return DefinitionReport(problems=problems, warnings=warnings)


def clock_warnings(params: Optional[dict[str, Any]]) -> list[str]:
    """A warning for every clock time the strategy reads as another minute (never fatal).

    The only such move is the opening bell: 09:30 is read as 09:31, the
    first minute the platform allows (``schedule.clock_clamp``). The
    canonical form keeps the time as written, so the warning names the
    parameter, the time given and the time used on every validation of the
    definition, raw or stored.
    """
    out: list[str] = []
    for name, value in (canonicalise_definition(params) or {}).items():
        if name not in TIME_PARAMS:
            continue
        clamp = clock_clamp(value)
        if clamp is None:
            continue
        written, used = (format_clock(m) for m in clamp)
        out.append("%s=%s is clamped to %s: %s (the opening bell) is before %s, the first minute the platform "
                   "allows, so the strategy uses %s. Enter %s to make that explicit."
                   % (name, written, used, written, used, used, used))
    return out


def validate_definition(params: Optional[dict[str, Any]]) -> list[str]:
    """Fatal definition problems: structure, legs and wings, entry, exits.

    Exactly the definitions generation refuses (an empty list means
    ``generate_strategy_code`` accepts it); safe for a caller to reject on.
    Settings that only have no effect are :func:`definition_warnings`, never
    in this list. Complements the per-parameter range checks of
    :func:`validate_param_value`; ``validate_strategy_params`` should call
    this rather than :func:`validate_exit_method` alone (it includes those
    checks plus the structure and entry ones).
    """
    return analyse_definition(params).problems


def definition_warnings(params: Optional[dict[str, Any]], today: Optional[date] = None) -> list[str]:
    """Settings of a definition that have no effect, and data heads-ups (never fatal).

    Shown to the user (and useful to skip inert sweep dimensions); see
    :class:`DefinitionReport`. ``today`` (default: the current date, or the
    tests-only :data:`CALENDAR_TODAY_ENV`) dates the event-calendar heads-up.
    """
    return analyse_definition(params, today).warnings


def _entry_report(p: dict[str, Any]) -> tuple[list[str], list[str]]:
    from .signals.entry import entry_report

    return entry_report(p)


def _exit_report(p: dict[str, Any]) -> tuple[list[str], list[str]]:
    """``(fatal, no-effect)`` exit findings, judged by every structure the definition trades.

    Usually STRUCTURE; on orb_dual_side the enabled sides' structures
    (:func:`backend.signals.entry.exit_structures`), which the generator
    resolves the exits against -- a STRUCTURE no side trades is not judged.
    A later side's copy of a message (the same words with its structure
    named instead of the first one's) is given once.
    """
    import re

    from .engine_parts import _analyse_exits
    from .signals.entry import exit_structures

    structures: tuple = exit_structures(p, canonical_structure(p.get("STRUCTURE"))) or (None,)
    first = structures[0]
    fatal: list[str] = []
    dead: list[str] = []
    seen: tuple[set, set] = (set(), set())
    for structure in structures:
        _, f, d = _analyse_exits(p, structure)
        for out, known, found in ((fatal, seen[0], f), (dead, seen[1], d)):
            for msg in found:
                key = msg
                if structure not in (None, first):
                    key = re.sub(r"\b%s\b" % re.escape(structure), first, msg)
                if key not in known:
                    known.add(key)
                    out.append(msg)
    return fatal, dead


def validate_entry(params: dict[str, Any]) -> list[str]:
    """Fatal problems with a definition's entry side (empty when sound).

    The generator's own analysis (:func:`backend.signals.entry.entry_report`):
    an unknown or unavailable entry model, an unparseable or inverted time
    window, an ORB direction the structure loses on, a feature the platform
    cannot express ... Settings that would have no effect (a parameter the
    entry model does not read, a filter that is switched off ...) are
    :func:`definition_warnings`.
    """
    p = canonicalise_definition(params if isinstance(params, dict) else {})
    return _entry_report(p)[0]


#: Days of bundled FOMC / CPI / NFP dates left below which validation warns.
CALENDAR_WARNING_DAYS = 90

#: Tests only: an environment variable holding an ISO date (``2027-12-23``) that
#: the heads-up above counts from when the caller passes no ``today``, so a test
#: server's heads-up does not depend on the real date (the e2e mock servers set
#: it, tests/e2e/ui_harness.py ``mock_server_env``). Unset or empty: the current date.
CALENDAR_TODAY_ENV = "CALENDAR_WARNING_TODAY"


def _calendar_today() -> date:
    """The date the bundled-dates heads-up counts from: :data:`CALENDAR_TODAY_ENV`, else the current date."""
    pinned = os.environ.get(CALENDAR_TODAY_ENV, "").strip()
    if not pinned:
        return date.today()
    try:
        return date.fromisoformat(pinned)
    except ValueError:
        raise ValueError("%s=%r is not an ISO date (YYYY-MM-DD)" % (CALENDAR_TODAY_ENV, pinned)) from None


def calendar_warnings(params: dict[str, Any], today: Optional[date] = None) -> list[str]:
    """Event-blackout heads-ups (never fatal, never "no effect").

    A blackout that never falls on an allowed weekday in the bundled dates
    (:func:`backend.signals.economic_calendar.blackout_weekday_report`), and
    the bundled dates ending soon (or ended).
    """
    from .signals.economic_calendar import blackout_weekday_report

    return blackout_weekday_report(params) + _calendar_end_warnings(params, today)


def _option_text(value: str) -> str:
    """An enum option as running text (``SKIP_SESSION`` -> ``Skip session``)."""
    text = str(value).replace("_", " ").strip().lower()
    return text[:1].upper() + text[1:]


def setting_text(name: str) -> str:
    """A setting as user text: its catalog label with the key in parentheses."""
    label = ALL_PARAMS.get(name, {}).get("label")
    return "%s (%s)" % (label, name) if label else name


def _days(n: int) -> str:
    return "%d day%s" % (n, "" if n == 1 else "s")


def _calendar_end_warnings(params: dict[str, Any], today: Optional[date] = None) -> list[str]:
    """A heads-up when an event blackout is on and the bundled dates end soon (or ended)."""
    from .signals.economic_calendar import COVERAGE_START, blackout_windows, event_coverage

    # the windows the generator uses (an unreadable value is validation's to report)
    windows, opex, _, _ = blackout_windows(params)
    events = list(windows) + (["OPEX"] if opex else [])  # OpEx blacks out the expiration day only
    if not events:
        return []
    # the span the generated strategy honours (see economic_calendar.event_coverage)
    end = event_coverage(events, windows)[1]
    today = today or _calendar_today()
    left = (date.fromisoformat(end) - today).days
    if left >= CALENDAR_WARNING_DAYS:
        return []
    policy = str(params.get("OUTSIDE_EVENT_CALENDAR") or "SKIP_SESSION").strip().upper()
    effect = ("Later sessions trade without the blackout" if policy == "TRADE"
              else "Later sessions are skipped")
    when = ("end in %s" % _days(left)) if left >= 0 else ("ended %s ago" % _days(-left))
    return ["The %s blackout covers only the bundled event dates (%s to %s), which %s. %s, as %s is set "
            "to %s; each such session is noted once in the strategy log. Later sessions need an update "
            "of the backtester's bundled event calendar." % (
                "/".join(e for e in events), COVERAGE_START, end, when, effect,
                setting_text("OUTSIDE_EVENT_CALENDAR"), _option_text(policy))]


#: Days after the end of the bundled market data before validation warns
#: (a backtest of the last few sessions before a refresh is normal).
MARKET_DATA_STALE_DAYS = 7


def market_data_warnings(params: dict[str, Any], today: Optional[date] = None) -> list[str]:
    """Heads-ups for definitions that read bundled market data (never fatal, never "no effect").

    * the bundled data ended more than :data:`MARKET_DATA_STALE_DAYS` days
      before ``today`` (later sessions follow OUTSIDE_MARKET_DATA);
    * a VIX bound (VIX_MIN / VIX_MAX, or IV_MIN / IV_MAX read from the VIX)
      that never binds next to an IV rank bound over the bundled sessions:
      a data-dependent heads-up like the event-blackout weekday one, so the
      setting is not reported as having no effect;
    * a daily RSI level that every bundled session passes (it never binds),
      or that none passes (no entry in the bundled dates), likewise.
    ``params`` is canonical; a definition the entry analysis refuses gets none.
    """
    from .signals.entry import _bundled_subjects, analyse_entry, bundled_names

    try:
        plan, fatal, _ = analyse_entry(params, canonical_structure(params.get("STRUCTURE")))
    except Exception:  # an unreadable definition is validation's to report
        return []
    if plan is None or fatal or not bundled_names(plan):
        return []
    from .signals import market_data as md

    try:
        first, last = md.coverage()
    except md.MarketDataError:  # unreadable bundled data is a fatal entry problem (entry.market_data_unavailable)
        return []
    out: list[str] = []
    late = ((today or date.today()) - date.fromisoformat(last)).days
    if late > MARKET_DATA_STALE_DAYS:
        policy = plan.market_policy
        subjects = _bundled_subjects(plan)
        joined = subjects[0] if len(subjects) == 1 else ", ".join(subjects[:-1]) + " and " + subjects[-1]
        effect = "Later sessions trade without %s" % joined if policy == "TRADE" else "Later sessions are skipped"
        out.append(
            "The bundled market data (daily SPX / VIX closes and EMA seeds) covers sessions %s to %s, which "
            "ended %s ago. %s, as %s is set to %s; each such session is noted once in the strategy log. "
            "To add the later sessions, refresh the market data (Refresh in the Market data panel)."
            % (first, last, _days(late), effect, setting_text("OUTSIDE_MARKET_DATA"), _option_text(policy)))
    out += _rank_bound_heads_up(plan)
    out += _daily_rsi_heads_up(plan)
    return out


def _daily_rsi_heads_up(plan: Any) -> list[str]:
    """A daily RSI level that every bundled session passes, or none does (a heads-up, data-dependent)."""
    x = plan.daily_rsi
    if x is None:
        return []
    from .signals import market_data as md
    from .signals.entry import daily_rsi_passes

    try:
        first, last = md.coverage()
        values = [v for iso, v in md.rsi_series(x.period).items() if first <= iso <= last]
    except md.MarketDataError:  # reported as a fatal entry problem
        return []
    if not values:
        return []
    passed = sum(1 for v in values if daily_rsi_passes(v, x.level, x.mode))
    above = x.mode == "ABOVE"
    rule = "%s %g with %s %s" % (setting_text("DAILY_RSI_LEVEL"), x.level, setting_text("DAILY_RSI_MODE"),
                                 _option_text(x.mode))
    if passed == len(values):
        # every RSI is at or beyond the level: its extreme nearest the level, as a true bound
        extreme = _rsi_extreme_text(min(values), x.level, up=False) if above else \
            _rsi_extreme_text(max(values), x.level, up=True)
        return ["%s never binds: in every bundled session (%s to %s) the daily RSI(%d) is at or %s %g (%s %s)." % (
            rule, first, last, x.period, "above" if above else "below", x.level,
            "lowest" if above else "highest", extreme)]
    if passed == 0:
        # every RSI is short of the level: a true bound on them that is short of it too
        bound = "at most %s" % _rsi_extreme_text(max(values), x.level, up=True, strict=True) if above else \
            "at least %s" % _rsi_extreme_text(min(values), x.level, up=False, strict=True)
        return ["%s passes no bundled session (%s to %s): the daily RSI(%d) is %s there, so the strategy does "
                "not enter on them." % (rule, first, last, x.period, bound)]
    return []


def _rsi_extreme_text(value: float, level: float, up: bool, strict: bool = False) -> str:
    """``value`` (the highest or lowest daily RSI) as text that stays on its side of ``level``.

    Rounded up (``up``: the text bounds the highest RSI from above) or down (the
    lowest, from below) to 2 decimals, or to as many more as keep the text on
    the same side of ``level`` as ``value``: ``up`` at or below it (below it
    when ``strict``), otherwise at or above it (above it when ``strict``). So
    a level within 0.005 of the extreme never reads as contradicting the rule
    ("at most 82.18" for a highest RSI of 82.1844 next to a level of 82.185
    reads "at most 82.1844").
    """
    from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

    exact, bound = Decimal(value), Decimal(repr(float(level)))
    for places in range(2, 13):
        text = exact.quantize(Decimal(1).scaleb(-places), rounding=ROUND_CEILING if up else ROUND_FLOOR)
        kept = (text < bound if strict else text <= bound) if up else (text > bound if strict else text >= bound)
        if kept:
            return format(text, "f")
    return repr(float(value))


def _rank_bound_heads_up(plan: Any) -> list[str]:
    """VIX bounds that the IV rank band makes inert over every bundled session (a heads-up)."""
    if plan.iv_rank is None:
        return []
    from .signals import market_data as md

    try:
        first, last = md.coverage()
        bounds = [lh for iso, lh in md.vix_rank_bounds(252).items() if first <= iso <= last]
    except md.MarketDataError:  # reported as a fatal entry problem
        return []
    if not bounds:
        return []
    lo_rank, hi_rank = plan.iv_rank
    out: list[str] = []
    vix_bounds = [("VIX_MIN", plan.vix_min, "min"), ("VIX_MAX", plan.vix_max, "max")]
    if plan.iv_level is not None and plan.iv_level.source == "VIX":
        vix_bounds += [("IV_MIN", plan.iv_level.low, "min"), ("IV_MAX", plan.iv_level.high, "max")]
    for name, value, kind in vix_bounds:
        rank = hi_rank if kind == "max" else lo_rank
        if value is None or rank is None:
            continue
        level = [lo + (hi - lo) * rank / 100.0 for lo, hi in bounds]
        if (kind == "max" and value >= max(level)) or (kind == "min" and value <= min(level)):
            rank_name = "IV_RANK_MAX" if kind == "max" else "IV_RANK_MIN"
            out.append(
                "%s %g never binds next to %s %g: in every bundled session (%s to %s) the IV rank already "
                "keeps the VIX %s." % (
                    setting_text(name), value, setting_text(rank_name), rank, first, last,
                    "at or below %.2f" % max(level) if kind == "max" else "at or above %.2f" % min(level)))
    return out


def structure_report(params: dict[str, Any]) -> tuple[list[str], list[str]]:
    """``(fatal problems, no-effect warnings)`` of a definition's structure, legs and wings.

    Fatal: no or an unknown STRUCTURE, one the entry model does not offer,
    leg settings that contradict the structure (only the other side's short
    delta set, a DIRECTION naming the other side, a legacy wing delta that
    disagrees with the wing's own value or method), short-strike delta bounds
    or a fly centre delta that cannot hold (:func:`backend.engine_parts.strike_report`)
    and the wing problems of :func:`backend.engine_parts.wing_report`.
    ``params`` is canonical.
    """
    from .engine_parts import strike_report, wing_report
    from .signals.entrymodels import (
        STRUCTURES,
        VALID_MODEL_STRUCTURES,
        resolve_model_key,
        structure_choices,
    )

    raw = params.get("STRUCTURE")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return [
            "STRUCTURE is required: choose one of %s. (A definition without a structure "
            "is no longer traded as a put credit spread by default.)" % structure_choices()
        ], []
    key = canonical_structure(raw)
    if key is None:
        if str(raw).strip().lower() in ("naked_put", "naked_call", "short_put", "short_call"):
            return [
                "STRUCTURE %r is not supported: the platform refuses naked short options; "
                "use a defined-risk structure such as pcs or ccs." % raw
            ], []
        return ["Unknown STRUCTURE %r: choose one of %s." % (raw, structure_choices())], []

    problems: list[str] = []
    warnings: list[str] = []
    model = resolve_model_key(params.get("signal_type", params.get("SIGNAL_TYPE")))
    allowed = VALID_MODEL_STRUCTURES.get(model, ()) if model is not None else tuple(STRUCTURES)
    if model is not None and allowed and key not in allowed:
        problems.append(
            "STRUCTURE %s is not available for entry model %s (allowed: %s)."
            % (key, model, ", ".join(allowed))
        )

    # The structures actually opened: a dual-range side may set its own
    # (LOWER_STRUCTURE / UPPER_STRUCTURE); unknown side values are reported by
    # validate_entry.
    used = [key]
    if model == "orb_dual_side":
        for name in ("LOWER_STRUCTURE", "UPPER_STRUCTURE"):
            side_key = canonical_structure(params.get(name)) if params.get(name) is not None else None
            if side_key is not None and side_key not in used:
                used.append(side_key)
    delta_sides = {side for k in used for side in STRUCTURES[k].delta_sides}
    if len(delta_sides) == 1:
        side = next(iter(delta_sides))
        other = "call" if side == "put" else "put"
        own_key = "SHORT_%s_DELTA" % side.upper()
        other_key = "SHORT_%s_DELTA" % other.upper()
        # the side's strike rule: its delta, its OTM % or the expected move
        own_rules = ("SHORT_%s_OTM_PCT" % side.upper(), "SHORT_EM_PCT")
        own_set = any(params.get(n) is not None for n in (own_key,) + own_rules)
        by_delta = not any(params.get(n) is not None for n in own_rules)
        others = [n for n in (other_key, "SHORT_%s_OTM_PCT" % other.upper()) if params.get(n) is not None]
        if not own_set and others:
            problems.append(
                "STRUCTURE %s trades %ss, but only %s is set (it has no effect on a %s "
                "structure). Set %s (or %s), or choose the %s-side structure."
                % (key, side, others[0], side, own_key, " / ".join(own_rules), other)
            )
        else:
            for name in others:
                warnings.append(
                    "%s=%r has no effect: STRUCTURE %s chooses only a %s strike%s."
                    % (name, params[name], key, side,
                       " by delta (%s)" % own_key if name == other_key and by_delta else ""))
    elif not delta_sides:
        for name in ("SHORT_PUT_DELTA", "SHORT_CALL_DELTA"):
            if params.get(name) is not None:
                warnings.append(
                    "%s=%r has no effect: STRUCTURE %s chooses no strike by delta (its strikes "
                    "are at the money)." % (name, params[name], key))
    # DIRECTION is informational (the structure decides the legs); a value that
    # contradicts the structure means the definition is mis-encoded.
    direction = params.get("DIRECTION")
    if isinstance(direction, str) and direction.strip():
        sides = {side for k in used for side in set(STRUCTURES[k].delta_sides) | set(STRUCTURES[k].wing_sides)}
        sides = sides or {"put", "call"}
        expected = "both" if sides == {"put", "call"} else next(iter(sides))
        if direction.strip().lower() != expected:
            problems.append(
                "DIRECTION=%s contradicts STRUCTURE %s, which trades %s. The structure "
                "decides the legs: choose the matching structure or drop DIRECTION."
                % (direction, key, "puts and calls" if expected == "both" else expected + "s")
            )
    # A legacy wing delta left by canonicalise_definition disagrees with the
    # wing's own settings.
    for legacy, (value_key, method_key) in LEGACY_WING_DELTAS.items():
        if legacy in params:
            problems.append(
                "%s=%r (legacy: a DELTA wing) conflicts with %s=%r / %s=%r: set only %s "
                "with %s=DELTA." % (legacy, params[legacy], value_key, params.get(value_key),
                                    method_key, params.get(method_key), value_key, method_key)
            )
    # Short-strike Min / Max Delta bounds and the fly centre delta.
    fatal, dead = strike_report(params, used)
    problems.extend(fatal)
    warnings.extend(dead)
    if len(used) == 1:
        fatal, dead = wing_report(params, key)
        problems.extend(fatal)
        warnings.extend(dead)
    else:
        # Several structures share the wing settings: report what breaks any of
        # them (a setting unused by one structure may be used by another).
        for k in used:
            for msg in wing_report(params, k)[0]:
                if msg not in problems:
                    problems.append(msg)
    return problems, warnings


def validate_structure(params: dict[str, Any]) -> list[str]:
    """Fatal structure problems: STRUCTURE is mandatory and its legs/wings must be meaningful.

    See :func:`structure_report` (its no-effect findings are warnings).
    """
    return structure_report(params)[0]


def normalise_param_name(name: str) -> str:
    """Map a legacy parameter name onto the catalog name."""
    return _PARAM_ALIASES.get(name, name)


def get_param_category(param_name: str) -> str:
    """Get category for a parameter."""
    if param_name in WHISPERTRADES_PARAMS:
        return "whispertrades"
    elif param_name in NON_WHISPERTRADES_PARAMS:
        return "non_whispertrades"
    return "unknown"


def get_all_whispertrades_params() -> list[str]:
    """Get list of all WhisperTrades parameter names."""
    return list(WHISPERTRADES_PARAMS.keys())


def get_all_non_whispertrades_params() -> list[str]:
    """Get list of all Non-WhisperTrades parameter names."""
    return list(NON_WHISPERTRADES_PARAMS.keys())


def get_sweepable_params() -> dict[str, dict[str, Any]]:
    """Get parameters that can be swept, either by range or by discrete values."""
    return {
        name: param
        for name, param in ALL_PARAMS.items()
        if ("sweep_min" in param and "sweep_max" in param)
        or param.get("sweep_values")
    }


def get_param_definition(param_name: str) -> dict[str, Any]:
    """Get full definition for a parameter."""
    if param_name in ALL_PARAMS:
        return ALL_PARAMS[param_name].copy()
    raise ValueError(f"Unknown parameter: {param_name}")


def get_catalog_for_builder() -> dict[str, Any]:
    """Get catalog metadata organized for the builder UI.

    Returns:
        {
          "groups": {"entry": {"label": ..., "sections": [{"name": ..., "params": [...]}]}},
          "definitions": {name: {label, param_type, default, options, group, section, ...}}
        }
    """
    group_labels = {
        "entry": "Entry",
        "exit": "Exit / Risk",
        "position": "Position",
    }
    groups: dict[str, dict[str, Any]] = {}
    for name, param in ALL_PARAMS.items():
        group = param.get("group", "entry")
        section = param.get("section", "General")
        groups.setdefault(group, {"label": group_labels.get(group, group), "sections": {}})
        groups[group]["sections"].setdefault(section, [])
        groups[group]["sections"][section].append(name)

    grouped = {}
    for group, info in groups.items():
        sections = sorted(info["sections"].items(), key=lambda kv: section_sort_key(kv[0], group))
        grouped[group] = {
            "label": info["label"],
            "sections": [
                {"name": section_name, "params": param_names}
                for section_name, param_names in sections
            ],
        }

    definitions = {}
    for name, param in ALL_PARAMS.items():
        definitions[name] = {
            "label": param.get("label", name),
            "param_type": param.get("param_type", "number"),
            "default": param.get("default"),
            "options": param.get("options", []),
            "group": param.get("group", "entry"),
            "section": param.get("section", "General"),
            "category": param.get("category", "non_whispertrades"),
            "description": param.get("description", ""),
            "min_value": param.get("min_value"),
            "max_value": param.get("max_value"),
            "step": param.get("step"),
            "sweep_min": param.get("sweep_min"),
            "sweep_max": param.get("sweep_max"),
            "sweep_step": param.get("sweep_step"),
            "sweep_values": param.get("sweep_values", []),
            "unit": param.get("unit"),
            "required": bool(param.get("required", False)),
            "deprecated": bool(param.get("deprecated", False)),
            # strategy | informational | unsupported (see UNSUPPORTED_FEATURES)
            "support": param.get("support", "strategy"),
        }
        if param.get("support_note"):
            definitions[name]["support_note"] = param["support_note"]
        if "neutral" in param:
            definitions[name]["neutral"] = list(param["neutral"])
        if "units_by_method" in param:
            definitions[name]["unit_method_param"] = param["unit_method_param"]
            definitions[name]["units_by_method"] = dict(param["units_by_method"])

    section_order_map = {
        group: [sec["name"] for sec in info["sections"]]
        for group, info in grouped.items()
    }
    return {"groups": grouped, "definitions": definitions, "section_order": section_order_map}


def validate_param_value(param_name: str, value: Any) -> bool:
    """Validate a parameter value against its constraints."""
    if param_name not in ALL_PARAMS:
        return False

    param_def = ALL_PARAMS[param_name]
    param_type = param_def["param_type"]

    if param_type == "number":
        if value is None:
            return True  # optional numeric param
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        if "min_value" in param_def and param_def["min_value"] is not None and value < param_def["min_value"]:
            return False
        if "max_value" in param_def and param_def["max_value"] is not None and value > param_def["max_value"]:
            return False
        return True

    elif param_type == "boolean":
        return isinstance(value, bool)

    elif param_type == "string":
        if value is None:
            return True  # optional string param
        # Every string parameter is a session clock time (09:31-15:59 ET).
        return parse_clock_time(value) is not None

    elif param_type == "list":
        if param_name == "DAYS_OF_WEEK":
            days = parse_days_of_week(value)
            # SPX trades Monday-Friday only.
            return days is not None and bool(days) and all(d < 5 for d in days)
        return isinstance(value, list)

    elif param_type == "graduated":
        # The shape only: a list of [minutes, %] pairs of finite numbers, or
        # the text form "(30,50),(60,25)" the builder writes. What the steps
        # may be (minutes above 0, positive GRADUATED_TP / negative
        # GRADUATED_SL percents, the credit / debit bounds) depends on the
        # method and the structure: the exit analysis explains each refusal.
        if isinstance(value, str):
            value = _parse_graduated_text(value)
        if not isinstance(value, (list, tuple)):
            return False
        for pair in value:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                return False
            for number in pair:
                if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number):
                    return False
        return True

    elif param_type == "select":
        if param_name in STRUCTURE_PARAMS:
            return canonical_structure(value) is not None
        # Case-insensitive on input; canonical spelling on output (CONTRACT 5).
        return _canonical_option(param_def.get("options", []), value) in param_def.get("options", [])

    return False


def exit_method_requires(method: str) -> list[str]:
    """Parameters an EXIT_METHOD cannot run without.

    ``ARM_PCT`` and ``TRAIL_PCT`` are whole percents of the entry premium
    (20 == 20%), matching the field labels in :data:`WHISPERTRADES_PARAMS`.
    """
    if method in ("trailing_profit", "trailing_stop"):
        return ["ARM_PCT", "TRAIL_PCT"] if method == "trailing_profit" else ["TRAIL_PCT"]
    if method == "graduated_tp":
        return ["GRADUATED_TP"]
    if method == "graduated_sl":
        return ["GRADUATED_SL"]
    return []


def validate_exit_method(params: dict[str, Any]) -> list[str]:
    """Fatal problems with a definition's exit settings (empty when sound).

    The generator's own analysis (:func:`backend.engine_parts.exit_problems`):
    exactly what makes generation fail (unknown method, a method without its
    parameters, a graduated step at minute 0 or with the wrong sign, a delta stop at or
    below the entry delta, negative values, a legacy trailing toggle that
    contradicts EXIT_METHOD ...). Settings that only have no effect
    (ARM/TRAIL/schedules the method does not use, a stop that can never
    trigger such as the catalog-default STOP_LOSS_PCT=200 on a debit
    structure, Close Short Strike Only on a debit structure ...) or look like
    a unit mistake (a credit stop below 10 %) are :func:`definition_warnings`:
    generation leaves them out or uses them as written, and a caller must not
    reject on them. ARM_PCT >= PROFIT_TARGET_PCT is not a problem either:
    the target fills first and the trail is skipped.
    """
    p = canonicalise_definition(params if isinstance(params, dict) else {})
    return _exit_report(p)[0]


def _fnum(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _schedule_number(value: float) -> str:
    """A schedule number as the text form writes it: ``30``, ``30.5``, ``-150``."""
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return ("%.10f" % value).rstrip("0").rstrip(".")


def canonical_schedule(value: Any) -> Any:
    """The canonical text of a graduated schedule: ``"(30,50),(60,25)"``, sorted by minute.

    Reads the text form (``"(m,v),(m,v)"``, any spacing and order) and the
    list form (``[[m, v], ...]``, also as text); each % keeps its sign. An
    empty schedule (``""``, ``"[]"``, ``[]``) and a value that is not a list
    of finite ``(minutes, %)`` pairs are returned as given, for validation to
    report. Only the order and the spelling change: a step at minute 0, two
    steps at one minute or a % of the wrong sign stay in the text, so
    validation explains them. Idempotent.
    """
    steps = _parse_graduated_text(value)
    if not isinstance(steps, (list, tuple)) or not steps:
        return value
    pairs = []
    for pair in steps:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return value
        if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in pair):
            return value
        pairs.append((float(pair[0]), float(pair[1])))
    if isinstance(value, str):
        # every character of the text must belong to a step (a stray "abc" stays for validation)
        import re

        stripped = value.strip()
        if not stripped.startswith("[") and re.sub(r"\(\s*-?[0-9]+(?:\.[0-9]+)?\s*,\s*-?[0-9]+(?:\.[0-9]+)?\s*\)", "",
                                                  stripped).replace(",", "").strip():
            return value
    pairs.sort(key=lambda pair: pair[0])
    return ",".join("(%s,%s)" % (_schedule_number(m), _schedule_number(v)) for m, v in pairs)


def expand_graduated_step_ranges(spec: Any, name: str, base: Any,
                                  swept: Optional[Sequence[int]] = None) -> tuple[list[str], str]:
    """Expand one compact per-step sweep into its explicit schedule list.

    ``"([15,60,5],[30,50,5])"`` gives each swept step a
    ``[minutesMin, minutesMax, minutesIncrement]`` range and a
    ``[pctMin, pctMax, pctIncrement]`` range; the sweep is the Cartesian product
    of all of them. ``spec`` is either that text or the equivalent
    list ``[[mLo, mHi, mI], [pLo, pHi, pI]]`` per step. Returns
    ``(values, base_text)``: the canonical schedule texts :func:`expand_range`
    accepts directly, and ``base``'s canonical text (the schedule the ranges
    rewrote, which the plan validates the method against). Raises
    ``ValueError`` for a malformed, mis-signed or empty range; a value that
    would collide two steps on one minute is refused, because engine_parts
    reads a schedule's steps by minute.
    """
    import re

    def shape() -> ValueError:
        return ValueError(
            f"Sweep '{name}' needs a range per step: ([minutesMin,minutesMax,increment],[pctMin,pctMax,increment]) "
            f"e.g. \"([15,60,5],[30,50,5])\" for one step; got {str(spec)[:80]!r}."
        )

    triples: list[tuple[float, float, float]] = []
    if isinstance(spec, str):
        text = spec.strip()
        found = re.findall(
            r"\[\s*(-?[0-9]+(?:\.[0-9]+)?)\s*,\s*(-?[0-9]+(?:\.[0-9]+)?)\s*,\s*(-?[0-9]+(?:\.[0-9]+)?)\s*\]",
            text)
        # nothing outside the triples: "[", "]", ",", "(", ")" and spaces only
        residue = re.sub(
            r"\[\s*-?[0-9]+(?:\.[0-9]+)?\s*,\s*-?[0-9]+(?:\.[0-9]+)?\s*,"
            r"\s*-?[0-9]+(?:\.[0-9]+)?\s*\]", "", text)
        if found and not residue.replace("[", "").replace("]", "").replace(",", "") \
                .replace("(", "").replace(")", "").strip():
            triples = [tuple(float(v) for v in match) for match in found]
        else:
            raise shape()
    elif isinstance(spec, (list, tuple)):
        for pair in spec:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2 or \
                    any(not isinstance(item, (list, tuple)) or len(item) != 3 for item in pair):
                raise shape()
            for item in pair:
                try:
                    triples.append(tuple(float(x) for x in item))
                except (TypeError, ValueError) as exc:
                    raise shape() from exc
    else:
        raise shape()
    if not triples or len(triples) % 2:
        raise shape()

    steps = _parse_graduated_text(base)
    if not isinstance(steps, (list, tuple)) or not steps:
        raise ValueError(
            f"Sweep '{name}' needs a base schedule to rewrite, e.g. "
            f'{{"ranges": "([15,60,5],[30,50,5])", "base": "(30,50),(60,25)"}}; got base {base!r}.'
        )
    per_step = [list(pair) for pair in steps]
    # ``swept`` names which base steps the ranges rewrite (0-based indexes);
    # every other step keeps its base value. Without it the ranges are one pair
    # per step -- and a base with fewer steps than pairs supplies the steps the
    # compact text names itself (its first value).
    triples_count = len(triples) // 2
    # The pairs are the swept steps, in the base's order: fewer than the base
    # has means the later steps stay at their base value.
    indexes = list(swept) if swept is not None else list(range(triples_count))
    if swept is None and triples_count > len(per_step):
        for position in range(len(per_step), triples_count):
            minutes_range, pct_range = (triples[2 * position], triples[2 * position + 1])
            per_step.append([minutes_range[0], pct_range[0]])
    if not indexes or any(isinstance(i, bool) or not isinstance(i, int) or i < 0 or i >= len(per_step)
                          for i in indexes):
        raise ValueError(
            f"Sweep '{name}' names step index{'es' if len(indexes) != 1 else ''} {indexes!r} outside its "
            f"{len(per_step)}-step base schedule."
        )
    if len(indexes) * 2 != len(triples):
        given = len(triples) // 2
        raise ValueError(
            f"Sweep '{name}' gives {given} step range{'s' if given != 1 else ''} for "
            f"{len(indexes)} swept step{'s' if len(indexes) != 1 else ''}; give one (minutes, %) pair per swept step."
        )

    ranges = [(triples[i], triples[i + 1]) for i in range(0, len(triples), 2)]
    for position, index in enumerate(indexes):
        minutes_range, pct_range = ranges[position]
        for lo, hi, step in (minutes_range, pct_range):
            if not all(math.isfinite(v) for v in (lo, hi, step)):
                raise ValueError(f"Sweep '{name}' step {index + 1} needs finite range numbers.")
            if step <= 0:
                raise ValueError(f"Sweep '{name}' step {index + 1} needs an increment above zero.")
            if lo > hi:
                raise ValueError(f"Sweep '{name}' step {index + 1} has a minimum {lo} above its maximum {hi}.")

    def span(lo: float, hi: float, step: float) -> list[float]:
        count = int(math.floor((hi - lo) / step + 1e-9)) + 1
        return [lo + i * step for i in range(count)]

    import itertools

    from .optimizers.params import MAX_VALUES_PER_PARAM

    # Each swept step is its own axis; a step the sweep leaves alone keeps its
    # base value, so its minutes can never collide with a swept step's.
    per_axis = [[] for _ in per_step]
    for position, index in enumerate(indexes):
        minutes_range, pct_range = ranges[position]
        per_axis[index] = [(minute, pct) for minute in span(*minutes_range) for pct in span(*pct_range)]
    for index, pair in enumerate(per_step):
        if not per_axis[index]:
            per_axis[index] = [(pair[0], pair[1])]
    total = 1
    for axis in per_axis:
        total *= len(axis)
    if total > MAX_VALUES_PER_PARAM:
        raise ValueError(f"Sweep '{name}' expands to {total} schedules; at most {MAX_VALUES_PER_PARAM}.")

    values: list[str] = []
    for combination in itertools.product(*per_axis):
        pairs = [list(pair) for pair in per_step]
        for index, (minute, pct) in zip(indexes, combination):
            pairs[index][0] = round(minute, 10)
            pairs[index][1] = round(pct, 10)
        minutes = [pair[0] for pair in pairs]
        if len(set(minutes)) != len(minutes):
            raise ValueError(
                f"Sweep '{name}' puts two steps at one minute ("
                + ", ".join(_schedule_number(m) for m in minutes)
                + "); the swept minutes must never meet another step's. The base's minutes are "
                + ", ".join(_schedule_number(pair[0]) for pair in per_step) + "."
            )
        text = canonical_schedule(pairs)
        if not isinstance(text, str):
            raise ValueError(f"Sweep '{name}' produced no schedule for {pairs!r}.")
        values.append(text)
    return values, canonical_schedule(base)


def _parse_graduated_text(text: Any) -> Any:
    """Parse "(30,50),(60,25)" into [[30, 50], [60, 25]]; None when malformed."""
    import ast
    import re

    if isinstance(text, (list, tuple)):
        return text
    cleaned = str(text or "").strip()
    if not cleaned:
        return None
    if cleaned.startswith("["):
        try:
            parsed = ast.literal_eval(cleaned)
            return parsed if isinstance(parsed, (list, tuple)) else None
        except (ValueError, SyntaxError):
            return None
    # (ASCII digits, as engine_parts._STEP_TEXT reads them)
    pairs = re.findall(r"\(\s*(-?[0-9]+(?:\.[0-9]+)?)\s*,\s*(-?[0-9]+(?:\.[0-9]+)?)\s*\)", cleaned)
    if not pairs:
        return None
    return [[float(a), float(b)] for a, b in pairs]