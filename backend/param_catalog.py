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

from typing import Any, Literal, Optional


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
        "description": "Days to trade (bot confined to these days)",
        # WhisperTrades lets a bot run "Mon/Wed/Fri" etc.; expose the compact
        # weekday sets as sweep values so the UI can sweep trading days.
        "sweep_values": [
            "MTWRF",
            "MWF",
            "TTF",
            "MON",
            "TUE",
            "WED",
            "THU",
            "FRI",
        ],
    },
    "ENTRY_TIME_START": {
        "label": "Earliest Entry Time",
        "param_type": "string",
        "default": "09:31",
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Earliest entry time in ET (HH:MM). Bot confined to 09:31-15:59",
    },
    "ENTRY_TIME_END": {
        "label": "Latest Entry Time",
        "param_type": "string",
        "default": "15:59",
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Latest entry time in ET (HH:MM). Bot confined to 09:31-15:59",
    },
    "MAX_DAILY_TRADES": {
        "label": "Max Entries Per Day",
        "param_type": "number",
        "default": 5,
        "min_value": 1,
        "max_value": 20,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Maximum number of entries per day (WhisperTrades allows 1-5)",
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
        "description": "How often entries may repeat: every day, once per week, or sequential",
    },
    "SAME_DAY_REENTRY": {
        "label": "Same Day Re-entry",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Allow re-entry on the same day after an exit",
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
        "description": "Cooldown between entries in minutes",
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
        "default": 20.0,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "VIX level threshold that must be exceeded to arm signals",
        "sweep_min": 15.0,
        "sweep_max": 30.0,
        "sweep_step": 1.0,
    },
    "VIX_MOVE_GATE": {
        "label": "VIX Move Gate",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 5.0,
        "step": 0.1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Required intraday VIX move (points) to allow entry",
        "sweep_min": 0.0,
        "sweep_max": 1.0,
        "sweep_step": 0.1,
    },
    "IV_RANK_MIN": {
        "label": "IV Rank Minimum",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Minimum IV rank required for entry (0 disables)",
        "sweep_min": 0.0,
        "sweep_max": 50.0,
        "sweep_step": 5.0,
    },
    "IV_RANK_MAX": {
        "label": "IV Rank Maximum",
        "param_type": "number",
        "default": 100.0,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Maximum IV rank allowed for entry (100 disables)",
        "sweep_min": 30.0,
        "sweep_max": 70.0,
        "sweep_step": 5.0,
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
        "description": "Minimum IV difference (VIX vs IV rank spread) required (0 disables)",
    },
    # ------------------------------------------------------------------
    # ENTRY - Price movement filters
    # ------------------------------------------------------------------
    "MOVE_FROM_PRIOR_CLOSE": {
        "label": "Move from Prior Close %",
        "param_type": "number",
        "default": 0.0,
        "min_value": -1000.0,
        "max_value": 1000.0,
        "step": 5.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Required move from prior close in percent (1 = 1%; 0 disables)",
        "sweep_min": 0.0,
        "sweep_max": 100.0,
        "sweep_step": 5.0,
    },
    "MOVE_FROM_OPEN": {
        "label": "Move from Open %",
        "param_type": "number",
        "default": 0.0,
        "min_value": -1000.0,
        "max_value": 1000.0,
        "step": 5.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Required move from today's open in percent (1 = 1%; 0 disables)",
        "sweep_min": 0.0,
        "sweep_max": 100.0,
        "sweep_step": 5.0,
    },
    "MOVE_FROM_TODAY_HIGH": {
        "label": "From Today's High %",
        "param_type": "number",
        "default": 5.0,
        "min_value": -1000.0,
        "max_value": 1000.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Move from today's high in percent (ORB trigger; 1 = 1%; 0 disables)",
        "sweep_min": 1.0,
        "sweep_max": 50.0,
        "sweep_step": 1.0,
    },
    "MOVE_FROM_TODAY_LOW": {
        "label": "From Today's Low %",
        "param_type": "number",
        "default": 0.0,
        "min_value": -1000.0,
        "max_value": 1000.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Move from today's low in percent (1 = 1%; 0 disables)",
        "sweep_min": 1.0,
        "sweep_max": 50.0,
        "sweep_step": 1.0,
    },
    "MOVE_FROM_PRIOR_HIGH": {
        "label": "From Prior Day High %",
        "param_type": "number",
        "default": 0.0,
        "min_value": -1000.0,
        "max_value": 1000.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Move from prior day's high in percent (1 = 1%; 0 disables)",
        "sweep_min": 1.0,
        "sweep_max": 50.0,
        "sweep_step": 1.0,
    },
    "MOVE_FROM_PRIOR_LOW": {
        "label": "From Prior Day Low %",
        "param_type": "number",
        "default": 0.0,
        "min_value": -1000.0,
        "max_value": 1000.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Move from prior day's low in percent (1 = 1%; 0 disables)",
        "sweep_min": 1.0,
        "sweep_max": 50.0,
        "sweep_step": 1.0,
    },
    "MOVE_FROM_CLOSE": {
        "label": "Move from Close %",
        "param_type": "number",
        "default": 50.0,
        "min_value": -1000.0,
        "max_value": 1000.0,
        "step": 5.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Distance from session close in percent for entry window (1 = 1%)",
        "sweep_min": 10.0,
        "sweep_max": 100.0,
        "sweep_step": 5.0,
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
        "description": "Enable candle-in-candle (CIC) crossover entries. Supported by the 0dtespx backtester signal engine",
    },
    "CIC_FAST_LENGTH": {
        "label": "CIC Fast Length",
        "param_type": "number",
        "default": 2,
        "min_value": 1,
        "max_value": 20,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Candle-in-candle fast (outer) lookback in bars",
        "sweep_min": 1,
        "sweep_max": 5,
        "sweep_step": 1,
    },
    "CIC_SLOW_LENGTH": {
        "label": "CIC Slow Length",
        "param_type": "number",
        "default": 4,
        "min_value": 2,
        "max_value": 50,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Candle-in-candle slow (inner) lookback in bars",
        "sweep_min": 2,
        "sweep_max": 10,
        "sweep_step": 1,
    },
    "CIC_DIRECTION": {
        "label": "CIC Crossover Direction",
        "param_type": "select",
        "default": "BOTH",
        "options": ["ABOVE", "BELOW", "BOTH"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Enter when fast CIC crosses above (calls), below (puts), or either",
    },
    "EMA_ENABLED": {
        "label": "EMA Filter",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Enable minute EMA price-vs-MA filter (resets daily, like WhisperTrades EMA)",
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
        "description": "Minute EMA period used for price-vs-MA checks",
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
        "description": "Required relationship between price and EMA (NONE disables)",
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
        "description": "Percent threshold for price-vs-EMA comparison (1 = 1%; 0 = any)",
        "sweep_min": 0.0,
        "sweep_max": 100.0,
        "sweep_step": 5.0,
    },
    "SMA_ENABLED": {
        "label": "SMA Filter",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Enable daily SMA filter (computed on daily closes)",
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
        "description": "Daily SMA period (e.g. 10-day SMA)",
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
        "description": "Required relationship between close and SMA (NONE disables)",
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
        "description": "Percent threshold for close-vs-SMA comparison (1 = 1%; 0 = any)",
        "sweep_min": 0.0,
        "sweep_max": 100.0,
        "sweep_step": 5.0,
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
        "description": "Days to expiration mode for the option legs",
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
        "description": "Minimum days to expiration for leg selection",
    },
    "DTE_MAX": {
        "label": "DTE Maximum",
        "param_type": "number",
        "default": 3,
        "min_value": 0,
        "max_value": 14,
        "step": 1,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "Maximum days to expiration for leg selection",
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
        "description": "Delta for short put selection (fraction; 0.20 = 0.20 delta)",
        "sweep_min": 0.10,
        "sweep_max": 0.40,
        "sweep_step": 0.05,
    },
    "SHORT_CALL_DELTA": {
        "label": "Short Call Delta (fraction)",
        "param_type": "number",
        "default": 0.022,
        "min_value": 0.01,
        "max_value": 0.99,
        "step": 0.01,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "Delta for short call selection (credit call strategies; fraction; 0.20 = 0.20 delta)",
        "sweep_min": 0.01,
        "sweep_max": 0.20,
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
        "description": "How far below the short put the long put wing sits: WIDTH = points, PREMIUM = dollars (WhisperTrades target premium), DELTA = delta. The first $0.05 strike inside MAX SPREAD_WIDTH is used, so the bot never over-buys width.",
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
        "description": "Width of the long put wing in the units of Long Put Width Method: points (WIDTH), dollars of the long leg's mid (PREMIUM), or delta fraction (DELTA). The long wing is placed at the first $0.05 strike inside MAX SPREAD_WIDTH.",
        "sweep_min": 2.0,
        "sweep_max": 25.0,
        "sweep_step": 1.0,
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
        "description": "WhisperTrades max spread width: the long wing is pulled back to this distance from the short strike when a premium/delta pick would exceed it",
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
        "description": "Credit spread width in points",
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
        "description": "Avoid entries this many days around FOMC meetings (0 disables)",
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
        "description": "Avoid entries this many days around CPI releases (0 disables)",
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
        "description": "Avoid entries this many days around NFP releases (0 disables)",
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
        "description": "Commission per contract per leg",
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
        "description": "Fee charged when a position is assigned",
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
        "description": "Slippage percentage applied at entry (5 = 5%)",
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
        "description": "Slippage percentage applied at exit (5 = 5%)",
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
        "description": "Profit target as percentage of credit received (25 = 25%). Set 0 to disable the target so the position is held to expiry unless the stop fires.",
        "sweep_min": 10.0,
        "sweep_max": 80.0,
        "sweep_step": 5.0,
    },
    "STOP_LOSS_PCT": {
        "label": "Stop Loss %",
        "param_type": "number",
        "default": 200.0,
        "min_value": 10.0,
        "max_value": 2000.0,
        "step": 10.0,
        "category": "whispertrades",
        "group": "exit",
        "section": "Monitored Stops",
        "description": "Stop loss as percentage of credit received (WhisperTrades uses 300%-2000%)",
        "sweep_min": 50.0,
        "sweep_max": 200.0,
        "sweep_step": 10.0,
    },
    "PREMIUM_STOP": {
        "label": "Premium Value Stop ($)",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 10.0,
        "step": 0.05,
        "category": "whispertrades",
        "group": "exit",
        "section": "Monitored Stops",
        "description": "Close when position premium falls below this dollar value (0 disables)",
        "sweep_min": 0.0,
        "sweep_max": 1.0,
        "sweep_step": 0.05,
    },
    "STOP_SENSITIVITY": {
        "label": "Stop Sensitivity",
        "param_type": "select",
        "default": "AGGRESSIVE",
        "options": ["SUPER_PATIENT", "PATIENT", "NEUTRAL", "AGGRESSIVE", "SUPER_AGGRESSIVE"],
        "category": "whispertrades",
        "group": "exit",
        "section": "Monitored Stops",
        "description": "How quickly stops are checked and acted on",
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
            "How the position is closed after entry. 'Trailing profit' (WhisperTrades) "
            "trails peak profit once ARM % is reached; 'Trailing stop' (custom) trails "
            "peak profit with no arm requirement. The two 'Graduated' entries are custom "
            "time-bucketed schedules."
        ),
    },
    "USE_TRAILING_STOP": {
        "label": "Trailing Stop Enabled",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "exit",
        "section": "Exit Method",
        "description": "Legacy toggle for the un-gated trailing stop. Prefer EXIT_METHOD = trailing_stop; kept so imported strategies keep working.",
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
        "description": "Profit % that arms the trailing stop (20 = 20%; only used when EXIT_METHOD = trailing_profit)",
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
        "description": "Give-back from peak profit before the trailing stop fires (20 = 20%; used by both trailing exit methods)",
        "sweep_min": 5.0,
        "sweep_max": 50.0,
        "sweep_step": 5.0,
    },
    "ENTRY_MIN_EPOCH": {
        "label": "Time Reference (minutes to close at entry)",
        "param_type": "number",
        "default": 390,
        "min_value": 1,
        "max_value": 390,
        "step": 1,
        "category": "non_whispertrades",
        "group": "exit",
        "section": "Exit Method",
        "description": "Minutes-to-close epoch that timed exits and graduated schedules count from (default 390 = 3:30pm close; larger means an earlier reference). Required whenever GRADUATED_TP / GRADUATED_SL or a timed exit is used.",
    },
    "GRADUATED_TP": {
        "label": "Graduated Take Profit %",
        "param_type": "graduated",
        "default": "[]",
        "category": "non_whispertrades",
        "group": "exit",
        "section": "Exit Method",
        "description": "Custom schedule of (minutes from entry, profit % to close at), e.g. \"(30,50)\" or \"(30,50),(60,80),(120,90)\". Used when EXIT_METHOD = graduated_tp.",
    },
    "GRADUATED_SL": {
        "label": "Graduated Stop Loss %",
        "param_type": "graduated",
        "default": "[]",
        "category": "non_whispertrades",
        "group": "exit",
        "section": "Exit Method",
        "description": "Custom schedule of (minutes from entry, stop-loss % to apply at), e.g. \"(30,150)\" or \"(30,150),(60,200),(120,300)\". Used when EXIT_METHOD = graduated_sl.",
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
        "description": "Close position after N minutes if no target hit (0 disables)",
        "sweep_min": 30,
        "sweep_max": 180,
        "sweep_step": 15,
    },
    "CLOSE_SHORT_ONLY": {
        "label": "Close Short Strike Only",
        "param_type": "boolean",
        "default": True,
        "category": "whispertrades",
        "group": "exit",
        "section": "Exit Miscellaneous",
        "description": "Only close short position (leave long as protection)",
    },
    "SELL_ABANDONED_LONG": {
        "label": "Sell Abandoned Long Strike",
        "param_type": "boolean",
        "default": False,
        "category": "whispertrades",
        "group": "exit",
        "section": "Exit Miscellaneous",
        "description": "Sell the long leg when the short leg is closed on a stop",
    },
    "SHORT_DELTA_STOP": {
        "label": "Short Delta Stop (fraction)",
        "param_type": "number",
        "default": 0.50,
        "min_value": 0.01,
        "max_value": 1.0,
        "step": 0.01,
        "category": "whispertrades",
        "group": "exit",
        "section": "Monitored Stops",
        "description": "Delta threshold to close short position early (fraction; 0.50 = 0.50 delta)",
        "sweep_min": 0.40,
        "sweep_max": 0.70,
        "sweep_step": 0.05,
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
        "description": "First bar of the opening range window (HH:MM ET). Defaults to ORB First Bar Time when empty",
    },
    "ORB_TIME_END": {
        "label": "ORB Time End",
        "param_type": "string",
        "default": None,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "Last bar of the opening range window (HH:MM ET). Defaults to ORB Range End Time when empty",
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
        "description": "Require price to extend this far beyond the opening range before entry (1 = 1%; 0 disables)",
    },
    "ORB_ENABLED": {
        "label": "ORB Filter",
        "param_type": "boolean",
        "default": True,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Enable Opening Range Breakout. Custom descriptor calculated by the 0dtespx backtester",
    },
    "ORB_RANGE_END": {
        "label": "ORB Range End Time",
        "param_type": "string",
        "default": "09:45",
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Time the opening range ends (HH:MM ET). Breakouts may only trigger after this time",
    },
    "ORB_FIRST_BAR": {
        "label": "ORB First Bar Time",
        "param_type": "string",
        "default": "09:31",
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Start of first bar used for range calculation (HH:MM ET)",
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
        "description": "Close level offset for the ORB candle (% from candle close)",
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
        "description": "Breakout padding above/below the ORB high/low (0.1 = 0.1%)",
        "sweep_min": 0.0,
        "sweep_max": 0.5,
        "sweep_step": 0.05,
    },
    "ORB_CONFIRMATION_CANDLES": {
        "label": "ORB Confirmation Candles",
        "param_type": "number",
        "default": 1,
        "min_value": 0,
        "max_value": 10,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Number of candles the break must hold before entry",
        "sweep_min": 0,
        "sweep_max": 3,
        "sweep_step": 1,
    },
    "ORB_DIRECTION": {
        "label": "ORB Direction",
        "param_type": "select",
        "default": "BOTH",
        "options": ["UP", "DOWN", "BOTH"],
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Breakout direction allowed: up (calls), down (puts), or both",
    },
    # ------------------------------------------------------------------
    # ENTRY - Generic breakout levels (manual ORB levels)
    # ------------------------------------------------------------------
    "LOWER_CANDLE_CLOSE": {
        "label": "Lower Candle Close",
        "param_type": "number",
        "default": None,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Close level for lower ORB candle (manual override)",
    },
    "UPPER_CANDLE_CLOSE": {
        "label": "Upper Candle Close",
        "param_type": "number",
        "default": None,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Close level for upper ORB candle (manual override)",
    },
    "LOWER_RANGE_END": {
        "label": "Lower Range End",
        "param_type": "string",
        "default": None,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "End time for lower range (HH:MM format)",
    },
    "UPPER_RANGE_END": {
        "label": "Upper Range End",
        "param_type": "string",
        "default": None,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "End time for upper range (HH:MM format)",
    },
    # ------------------------------------------------------------------
    # ENTRY - Dual-range ORB (independent lower/upper ranges)
    # ------------------------------------------------------------------
    "ENABLE_LOWER": {
        "label": "Enable Lower Range",
        "param_type": "boolean",
        "default": False,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "Track the lower opening range and allow downside breakouts",
    },
    "ENABLE_UPPER": {
        "label": "Enable Upper Range",
        "param_type": "boolean",
        "default": False,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "Track the upper opening range and allow upside breakouts",
    },
    "LOWER_FIRST_BAR": {
        "label": "Lower Range First Bar Time",
        "param_type": "string",
        "default": None,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "Start of the lower range's first bar (HH:MM ET)",
    },
    "UPPER_FIRST_BAR": {
        "label": "Upper Range First Bar Time",
        "param_type": "string",
        "default": None,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "Start of the upper range's first bar (HH:MM ET)",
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
        "description": "Breakout padding below the lower range low (1 = 1%)",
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
        "description": "Breakout padding above the upper range high (1 = 1%)",
    },
    "LOWER_CONFIRMATION_CANDLES": {
        "label": "Lower Range Confirmation Candles",
        "param_type": "number",
        "default": 1,
        "min_value": 0,
        "max_value": 10,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "Candles the lower-range break must hold before entry",
    },
    "UPPER_CONFIRMATION_CANDLES": {
        "label": "Upper Range Confirmation Candles",
        "param_type": "number",
        "default": 1,
        "min_value": 0,
        "max_value": 10,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "Candles the upper-range break must hold before entry",
    },
    # ------------------------------------------------------------------
    # ENTRY - trade caps for dual-range ORB triggers
    # ------------------------------------------------------------------
    "MAX_VALID_TRIGGERS": {
        "label": "Max Valid Triggers",
        "param_type": "number",
        "default": 2,
        "min_value": 1,
        "max_value": 10,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Maximum distinct range triggers that may fire in one day (lower + upper combined)",
    },
    "MAX_LOWER_TRIGGERS": {
        "label": "Max Lower Triggers",
        "param_type": "number",
        "default": 1,
        "min_value": 0,
        "max_value": 10,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Maximum downside (lower range) breakouts per day",
    },
    "MAX_UPPER_TRIGGERS": {
        "label": "Max Upper Triggers",
        "param_type": "number",
        "default": 1,
        "min_value": 0,
        "max_value": 10,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Maximum upside (upper range) breakouts per day",
    },
    # ------------------------------------------------------------------
    # ENTRY - Trade frequency caps
    # ------------------------------------------------------------------
    "MAX_WEEKLY_TRADES": {
        "label": "Max Weekly Trades",
        "param_type": "number",
        "default": 15,
        "min_value": 1,
        "max_value": 50,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Maximum number of trades per week",
    },
    "MAX_MONTHLY_TRADES": {
        "label": "Max Monthly Trades",
        "param_type": "number",
        "default": 50,
        "min_value": 1,
        "max_value": 200,
        "step": 1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Maximum number of trades per month",
    },
    # ------------------------------------------------------------------
    # EXIT - risk extensions
    # ------------------------------------------------------------------
    "TRAILING_STOP_ENABLED": {
        "label": "Enable Trailing Stop (Custom)",
        "param_type": "boolean",
        "default": False,
        "category": "non_whispertrades",
        "group": "exit",
        "section": "Trailing Stops",
        "description": "Enable trailing stop (non-WT version, checked every bar)",
    },
    # ------------------------------------------------------------------
    # ENTRY - structure selection (0DTE SPX only)
    # ------------------------------------------------------------------
    "STRUCTURE": {
        "label": "Option Structure",
        "param_type": "select",
        "default": "pcs",
        "options": [
            "pcs", "ccs", "ic", "short_straddle", "short_strangle",
            "long_straddle", "put_debit_spread", "call_debit_spread",
            "short_butterfly",
        ],
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "Which defined-risk structure to trade. Every leg is a same-day SPX option.",
    },
    "DIRECTION": {
        "label": "Direction",
        "param_type": "select",
        "default": "put",
        "options": ["put", "call", "both"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "Trade puts, calls, or both sides",
    },
    "LOWER_CANDLE_CLOSE": {
        "label": "Lower Candle Close",
        "param_type": "number",
        "default": None,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Close level for lower ORB candle (manual override)",
    },
    "UPPER_CANDLE_CLOSE": {
        "label": "Upper Candle Close",
        "param_type": "number",
        "default": None,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Timing",
        "description": "Close level for upper ORB candle (manual override)",
    },
    # ------------------------------------------------------------------
    # ENTRY - GEX regime (WhisperTrades GEX filter emulated offline)
    # ------------------------------------------------------------------
    "GEX_ENABLED": {
        "label": "GEX Regime Filter",
        "param_type": "boolean",
        "default": False,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Only enter when dealer gamma exposure is positive and price sits the configured distance from the walls/flip",
    },
    "GEX_MIN": {
        "label": "Total GEX Minimum",
        "param_type": "number",
        "default": 0.0,
        "min_value": -1000.0,
        "max_value": 1000.0,
        "step": 50.0,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Minimum total dealer gamma exposure to allow entry",
    },
    "GEX_FROM_CALL_WALL_PCT": {
        "label": "From Call Wall %",
        "param_type": "number",
        "default": 1.0,
        "min_value": 0.0,
        "max_value": 5.0,
        "step": 0.25,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Required distance above the GEX call wall (1 = 1% of spot)",
        "sweep_min": 0.5,
        "sweep_max": 2.0,
        "sweep_step": 0.5,
    },
    "GEX_FROM_PUT_WALL_PCT": {
        "label": "From Put Wall %",
        "param_type": "number",
        "default": 1.0,
        "min_value": 0.0,
        "max_value": 5.0,
        "step": 0.25,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Required distance below the GEX put wall (1 = 1% of spot)",
        "sweep_min": 0.5,
        "sweep_max": 2.0,
        "sweep_step": 0.5,
    },
    "GEX_FROM_FLIP_PCT": {
        "label": "From Flip Level %",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 3.0,
        "step": 0.25,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Required distance beyond the GEX flip level (1 = 1% of spot; 0 disables)",
    },
    # ------------------------------------------------------------------
    # ENTRY - SPX beta weight gate (hedged book)
    # ------------------------------------------------------------------
    "BETA_WEIGHT_ENABLED": {
        "label": "SPX Beta Weight Gate",
        "param_type": "boolean",
        "default": False,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Allocation",
        "description": "Only enter while the book's SPX beta weight is inside the band",
    },
    "BETA_WEIGHT_MIN": {
        "label": "Beta Weight Min",
        "param_type": "number",
        "default": 0.8,
        "min_value": 0.0,
        "max_value": 2.0,
        "step": 0.1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Allocation",
        "description": "Lower bound of the acceptable SPX beta weight",
        "sweep_min": 0.6,
        "sweep_max": 1.0,
        "sweep_step": 0.1,
    },
    "BETA_WEIGHT_MAX": {
        "label": "Beta Weight Max",
        "param_type": "number",
        "default": 1.2,
        "min_value": 0.0,
        "max_value": 3.0,
        "step": 0.1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Allocation",
        "description": "Upper bound of the acceptable SPX beta weight",
        "sweep_min": 1.0,
        "sweep_max": 2.0,
        "sweep_step": 0.1,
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
        "description": "Width for wings on condors/straddles/butterflies",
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
        "description": "How far above the short call the long call wing sits: WIDTH = points, PREMIUM = dollars (WhisperTrades target premium), DELTA = delta. The first $0.05 strike inside MAX SPREAD_WIDTH is used, so the bot never over-buys width.",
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
        "description": "Width of the long call wing in the units of Long Call Width Method: points (WIDTH), dollars of the long leg's mid (PREMIUM), or delta fraction (DELTA). The long wing is placed at the first $0.05 strike inside MAX SPREAD_WIDTH.",
    },
    "STRANGLE_LONG_METHOD": {
        "label": "Strangle Wing Method",
        "param_type": "select",
        "default": "WIDTH",
        "options": ["WIDTH", "DELTA"],
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "How the strangle wings are placed",
    },
    "STRANGLE_LONG_VALUE": {
        "label": "Strangle Wing OTM Points",
        "param_type": "number",
        "default": 25.0,
        "min_value": 5.0,
        "max_value": 100.0,
        "step": 5.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "Points out-of-the-money for the strangle wings",
        "sweep_min": 10.0,
        "sweep_max": 50.0,
        "sweep_step": 10.0,
    },
    # ------------------------------------------------------------------
    # ENTRY - volatility percentile / move gates (non-WT)
    # ------------------------------------------------------------------
    "VIX_RANK_MIN": {
        "label": "VIX Percentile Rank Min",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 5.0,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Minimum VIX percentile rank (computed offline from history)",
        "sweep_min": 0.0,
        "sweep_max": 60.0,
        "sweep_step": 10.0,
    },
    "VIX_RANK_MAX": {
        "label": "VIX Percentile Rank Max",
        "param_type": "number",
        "default": 100.0,
        "min_value": 0.0,
        "max_value": 100.0,
        "step": 5.0,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Maximum VIX percentile rank (100 disables)",
        "sweep_min": 40.0,
        "sweep_max": 100.0,
        "sweep_step": 10.0,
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
        "description": "Require at least this absolute VIX move from the open",
        "sweep_min": 0.0,
        "sweep_max": 20.0,
        "sweep_step": 5.0,
    },
    # ------------------------------------------------------------------
    # ENTRY - ORB fade extras
    # ------------------------------------------------------------------
    "ORB_CANDLE_MINUTES": {
        "label": "ORB Candle Minutes",
        "param_type": "number",
        "default": 5.0,
        "min_value": 1.0,
        "max_value": 30.0,
        "step": 1.0,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "Candle aggregation used to confirm the range break",
    },
    "ORB_FADE_PCT": {
        "label": "ORB Fade Extension %",
        "param_type": "number",
        "default": 0.4,
        # Value is a fraction (0.4 == 0.4%); _pct() also accepts whole percents,
        # so the floor only guards against a nonsensical zero.
        "min_value": 0.0001,
        "max_value": 2.0,
        "step": 0.1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry ORB Filters",
        "description": "Extension beyond the opening range that triggers a fade (0.4 = 0.4%)",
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
        "description": "Latest time an ORB fade entry may trigger (HH:MM ET)",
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
        "description": "Only trade when the gap from the prior close points this way",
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
        "description": "Minimum gap from the prior close in percent (sign follows GAP_DIR; 0 disables)",
    },
    "MOVE_FROM_OPEN_PCT": {
        "label": "Move From Open %",
        "param_type": "number",
        "default": None,
        "min_value": -5.0,
        "max_value": 5.0,
        "step": 0.1,
        "category": "non_whispertrades",
        "group": "entry",
        "section": "Entry Filters",
        "description": "Signed move from today's open in percent (-0.2 = price at least 0.2% below the open)",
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
        "description": "Credit spread width as a percent of spot (3 = 3% of spot). Overrides Spread Width when set",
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
        "description": "Enable minute RSI momentum filter (resets daily)",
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
        "description": "Minute RSI period (Wilder smoothing)",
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
        "description": "Direction the MA/price filter allows",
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
        "description": "Target DTE; all strategies here are pinned to 0DTE SPX",
    },
    # ------------------------------------------------------------------
    # ENTRY - premium bounds
    # ------------------------------------------------------------------
    "PREMIUM_MIN": {
        "label": "Minimum Credit ($/share)",
        "param_type": "number",
        "default": 0.0,
        "min_value": 0.0,
        "max_value": 10.0,
        "step": 0.25,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "Skip the structure when net credit is below this per-share value",
    },
    "PREMIUM_MAX": {
        "label": "Maximum Debit ($/share)",
        "param_type": "number",
        "default": 50.0,
        "min_value": 1.0,
        "max_value": 100.0,
        "step": 1.0,
        "category": "whispertrades",
        "group": "entry",
        "section": "Strike Selection",
        "description": "Skip debit structures priced above this per-share value",
    },
}

ALL_PARAMS: dict[str, dict[str, Any]] = {
    **WHISPERTRADES_PARAMS,
    **NON_WHISPERTRADES_PARAMS,
}


# ============================================================================
# Helper Functions
# ============================================================================

#: Accepted aliases for catalog parameter names (legacy import/sample files).
_PARAM_ALIASES = {
    "LONG_PUT_DELTA": "LONG_PUT_VALUE",
    "LONG_CALL_DELTA": "LONG_CALL_VALUE",
    "ENTRY_TIME": "ENTRY_TIME_START",
    "PROFIT_TARGET_DOLLARS": "PROFIT_TARGET_PCT",
    "SHORT_PUT_PREMIUM_MIN": "PREMIUM_MIN",
    "SHORT_PUT_PREMIUM_MAX": "PREMIUM_MAX",
    "TRAIL_ARM_PCT": "ARM_PCT",
    "TRAIL_AFTER_PCT": "ARM_PCT",
    "ORB_FILTER_ENABLED": "ORB_ENABLED",
    "SPREAD_WIDTH_POINTS": "SPREAD_WIDTH",
}

#: Whole-percent parameters normalised to the catalog's fraction convention
#: (0.20 == 20%). Import/sample files carry either unit.
#: Percent columns, stored as whole percents (200 == 200% of the credit).
_FRACTION_KEYS = (
    "PROFIT_TARGET_PCT",
    "STOP_LOSS_PCT",
    "ARM_PCT",
    "TRAIL_PCT",
)

#: Delta columns, stored as catalog fractions (0.40 == 40 delta).
_DELTA_KEYS = (
    "SHORT_PUT_DELTA",
    "SHORT_CALL_DELTA",
    "SHORT_DELTA_STOP",
)


#: Fractional conventions deliberately preserved by :func:`_fraction`. These
#: parameters are genuinely stored as fractions, so a small value means a
#: fraction and must never be reinterpreted as a whole percent.
_FRACTION_UNSCALED = frozenset({
    "ORB_HIGH_PCT",
    "GEX_FROM_CALL_WALL_PCT",
    "GEX_FROM_PUT_WALL_PCT",
    "GEX_FROM_FLIP_PCT",
    "MOVE_FROM_OPEN_PCT",
    "MOVE_FROM_CLOSE",
    "SPREAD_WIDTH_PCT",
    "ORB_PADDING_PCT",
})


#: Lowest legitimate whole-percent value for a parameter. Anything strictly
#: below it is an older row carrying the generator's fraction (0.75), which
#: :func:`_fraction` scales up to its percent form.
_PERCENT_SCALE_FLOOR = {
    "PROFIT_TARGET_PCT": 1.0,
    "ARM_PCT": 1.0,
    "TRAIL_PCT": 1.0,
    "STOP_LOSS_PCT": 10.0,
}


def _fraction(value: Any, name: str = "") -> Any:
    """Bring an imported percent onto the catalog's unit convention.

    Most percent columns are catalogued in whole percents (``PROFIT_TARGET_PCT``
    defaults to 25, ``STOP_LOSS_PCT`` to 200), so ``75`` means 75%. Older rows
    store the generator's fraction instead (``0.75`` == 75%); such a value is
    always below the parameter's smallest meaningful whole percent, so it is
    the only range where scaling is safe. Anything at or above the floor is
    already a whole percent and passes through. Fractional-convention
    parameters (:data:`_FRACTION_UNSCALED`) are never touched.
    """
    if name in _FRACTION_UNSCALED:
        return value
    try:
        num = float(value)
    except (TypeError, ValueError):
        return value
    floor = _PERCENT_SCALE_FLOOR.get(name, 1.0)
    if 0.0 < num < floor:
        return num * 100.0
    return num



def _delta(value: Any) -> Any:
    """Delta columns are stored as fractions (0.40 == 40 delta).

    Older rows carry whole deltas (40) or already-fractional values; the
    generator expects a fraction either way.
    """
    try:
        num = float(value)
    except (TypeError, ValueError):
        return value
    return num / 100.0 if num >= 1.0 else num


def _normalise_clock_time(value: Any) -> Any:
    """Convert WhisperTrades 12-hour clock times to the platform's 24-hour form.

    WhisperTrades docs write afternoon times without AM/PM ("3:56 PM" as
    "03:56"). The platform entry window requires zero-padded HH:MM between
    09:31 and 15:59 ET, so any time before 09:00 is an afternoon time written
    in 12-hour form and gains 12 hours ("03:56" -> "15:56"). Morning times
    (hour >= 9) pass through unchanged.
    """
    if not isinstance(value, str):
        return value
    text = value.strip()
    parts = text.split(":")
    if len(parts) != 2:
        return value
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError:
        return value
    if not (0 <= minute < 60):
        return value
    if hour < 9:
        hour += 12
    return f"{hour:02d}:{minute:02d}"


def normalise_param_value(name: str, value: Any) -> Any:
    """Bring an imported/swept value onto the catalog's unit convention.

    Supports the three unit systems the codebase has accumulated: catalog
    fractions (0.20), whole deltas (25) and whole percents (50).
    """
    if name in ("ENTRY_TIME_START", "ENTRY_TIME_END", "ENTRY_TIME"):
        return _normalise_clock_time(value)
    if name in _DELTA_KEYS:
        return _delta(value)
    if name in ("LONG_PUT_VALUE", "LONG_CALL_VALUE"):
        # Method-dependent: DELTA values are fractions, PREMIUM/PERCENT are
        # dollars, so leave them for the builder to interpret.
        return value
    if name in _FRACTION_KEYS:
        return _fraction(value, name)
    if name == "DAYS_OF_WEEK":
        if isinstance(value, str):
            # Accept the compact "MTWRF" form the samples use.
            mapping = {"M": "Monday", "T": "Tuesday", "W": "Wednesday", "R": "Thursday", "F": "Friday"}
            return [mapping[c] for c in value.strip().upper() if c in mapping] or value
        if isinstance(value, list):
            # Accept full names, three-letter abbreviations ("MON"/"THU") and the
            # compact single letters WhisperTrades uses ("MTWRF").
            abbreviations = {"MON": "Monday", "TUE": "Tuesday", "WED": "Wednesday",
                             "THU": "Thursday", "FRI": "Friday"}
            letters = {"M": "Monday", "T": "Tuesday", "W": "Wednesday",
                       "R": "Thursday", "F": "Friday"}
            out = []
            for item in value:
                key = str(item).strip().upper()
                if key in abbreviations:
                    out.append(abbreviations[key])
                elif len(key) == 1 and key in letters:
                    out.append(letters[key])
                else:
                    out.append(item)
            return out or value
    return value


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
        }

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
        if not isinstance(value, (int, float)):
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
        return isinstance(value, str)

    elif param_type == "list":
        return isinstance(value, list)

    elif param_type == "graduated":
        # Accept a list of [minutes, pct] pairs, or the string form
        # "(30,50),(60,80)" produced by the builder.
        if isinstance(value, str):
            value = _parse_graduated_text(value)
        if not isinstance(value, list):
            return False
        for pair in value:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                return False
            minutes, pct = pair
            if not isinstance(minutes, (int, float)) or minutes < 0:
                return False
            if not isinstance(pct, (int, float)) or pct <= 0:
                return False
        return True

    elif param_type == "select":
        return value in param_def.get("options", [])

    return False


def exit_method_requires(method: str) -> list[str]:
    """Parameters an EXIT_METHOD cannot run without.

    ``ARM_PCT`` and ``TRAIL_PCT`` are whole percents of the entry premium
    (20 == 20%), matching the field labels in :data:`WHISPERTRADES_PARAMS`.
    """
    if method in ("trailing_profit", "trailing_stop"):
        return ["ARM_PCT", "TRAIL_PCT"] if method == "trailing_profit" else ["TRAIL_PCT"]
    if method == "graduated_tp":
        return ["GRADUATED_TP", "ENTRY_MIN_EPOCH"]
    if method == "graduated_sl":
        return ["GRADUATED_SL", "ENTRY_MIN_EPOCH"]
    return []


def validate_exit_method(params: dict[str, Any]) -> list[str]:
    """Return the catalog/params problems that would make this exit method a no-op."""
    method = str(params.get("EXIT_METHOD") or "standard").strip().lower()
    if method not in ("standard", "trailing_profit", "trailing_stop", "graduated_tp", "graduated_sl"):
        return [f"Unknown EXIT_METHOD '{method}'; expected standard, trailing_profit, "
                "trailing_stop, graduated_tp or graduated_sl."]
    problems: list[str] = []

    try:
        method_params = {str(k): v for k, v in (params or {}).items()}
    except AttributeError:
        method_params = {}

    for name in exit_method_requires(method):
        value = method_params.get(name)
        if isinstance(value, str) and name in ("GRADUATED_TP", "GRADUATED_SL"):
            value = _parse_graduated_text(value)
            if isinstance(value, list):
                value = [[float(a), float(b)] for a, b in value]
        if name not in method_params or value in (None, "", [], "{}"):
            label = ALL_PARAMS.get(name, {}).get("label", name)
            problems.append(f"{method} requires {label} ({name}) to be set.")

    if method == "trailing_profit":
        target = _fnum(method_params.get("PROFIT_TARGET_PCT"))
        arm = _fnum(method_params.get("ARM_PCT"))
        if target is not None and arm is not None and arm >= target:
            problems.append(
                "ARM_PCT must be below PROFIT_TARGET_PCT for the trailing profit to arm "
                "before the target fires."
            )
    return problems


def _fnum(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_graduated_text(text: Any) -> Any:
    """Parse "(30,50),(60,80)" into [[30, 50], [60, 80]]; None when malformed."""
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
    pairs = re.findall(r"\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)", cleaned)
    if not pairs:
        return None
    return [[float(a), float(b)] for a, b in pairs]