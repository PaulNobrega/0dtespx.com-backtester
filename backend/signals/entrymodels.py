"""Entry models and the option structures they can build on 0DTE SPX.

This module is the single source of truth for:

* ``ENTRY_MODELS`` — the selectable signal/entry models the builder UI and the
  Starlark generator both read. Keys are the ``signal_type`` values stored on a
  strategy row.
* ``Structure`` — the option structure a strategy sells or buys.
* ``PARAM_SPECS`` — the strategy parameters each model consumes, mapped to
  catalog parameter names so the builder and the generator stay in sync.

Every parameter is tagged ``whispertrades`` (a setting a WhisperTrades bot can
replicate) or ``non_whispertrades`` (computed by this backtester's own signal
engine, e.g. multi-candle ORB confirmation or GEX distance derived from
simulated 0DTE chain exposure).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal


class Direction(str, Enum):
    """Which side of the structure a strategy trades."""

    PUT = "put"
    CALL = "call"
    BOTH = "both"


class Structure(str, Enum):
    """Option structure, always 0DTE SPX (SPXW-style PM-settled legs)."""

    PCS = "pcs"          # put credit spread
    CCS = "ccs"          # call credit spread
    IC = "ic"            # iron condor (pcs + ccs, managed jointly)
    STRADDLE_SHORT = "short_straddle"
    STRADDLE_LONG = "long_straddle"
    STRANGLE_SHORT = "short_strangle"
    STRANGLE_LONG = "long_strangle"
    CS_PUT = "call_debit_spread_put"   # long put debit spread (bearish)
    CS_CALL = "call_debit_spread_call" # long call debit spread (bullish)
    BUTTERFLY_SHORT = "short_butterfly"
    NAKED_PUT = "naked_put"


# --- Entry models ---------------------------------------------------------


@dataclass(frozen=True)
class EntryModel:
    """One selectable entry model."""

    key: str
    label: str
    description: str
    defaults: dict[str, Any] = field(default_factory=dict)


ENTRY_MODELS: dict[str, EntryModel] = {
    "time": EntryModel(
        key="time",
        label="Fixed time entry",
        description=(
            "Enter at a configured time window (WhisperTrades daily/one-shot style). "
            "The PLATFORM_ENTRY_WINDOW is the signal; optional price/vol/trend "
            "filters still gate the entry."
        ),
        defaults={"ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "15:59"},
    ),
    "orb": EntryModel(
        key="orb",
        label="Opening range breakout",
        description=(
            "Track the 09:31 ET opening range; enter on a break of the range "
            "high/low with padding and consecutive-close confirmation."
        ),
        defaults={
            "ORB_ENABLED": True,
            "ORB_FIRST_BAR": "09:31",
            "ORB_RANGE_END": "10:30",
            "ORB_CANDLE_MINUTES": 5,
            "ORB_PADDING_PCT": 0.1,
            "ORB_CONFIRMATION_CANDLES": 1,
            "ORB_DIRECTION": "BOTH",
        },
    ),
    "orb_fade": EntryModel(
        key="orb_fade",
        label="Opening range fade (mean reversion)",
        description=(
            "Trade the fade back toward the open after price extends beyond the "
            "opening range by a configured percentage."
        ),
        defaults={
            "ORB_ENABLED": True,
            "ORB_RANGE_END": "10:30",
            "ORB_CANDLE_MINUTES": 5,
            "ORB_FADE_PCT": 0.4,
            "ORB_FADE_BEFORE": "11:00",
            "ORB_DIRECTION": "BOTH",
        },
    ),
    "trend": EntryModel(
        key="trend",
        label="MA crossover / price-vs-MA trend",
        description=(
            "Enter in the direction of a moving-average crossover or a price-vs-MA "
            "regime (EMA intraday, SMA daily)."
        ),
        defaults={
            "EMA_ENABLED": True,
            "EMA_LENGTH": 21,
            "EMA_PRICE_MODE": "PRICE_ABOVE_EMA",
            "SMA_ENABLED": False,
            "SMA_LENGTH": 10,
            "SMA_PRICE_MODE": "NONE",
            "TREND_DIRECTION": "BOTH",
        },
    ),
    "iv": EntryModel(
        key="iv",
        label="IV / VIX regime entry",
        description=(
            "Enter only in a configured volatility regime: VIX level band, VIX "
            "percentile rank, IV-rank style percentile, or a volatility-spike move."
        ),
        defaults={
            "VIX_MIN": 0.0,
            "VIX_MAX": 100.0,
            "VOL_MOVE_PCT": 0.0,
            "IV_RANK_MIN": 0.0,
            "IV_RANK_MAX": 100.0,
        },
    ),
    "gex": EntryModel(
        key="gex",
        label="GEX regime (dealer gamma) entry",
        description=(
            "WhisperTrades GEX filter emulated: trade only when the simulated dealer "
            "gamma regime is positive/negative and price sits a configured distance "
            "from the call/put walls and flip level (non-WhisperTrades parameter)."
        ),
        defaults={
            "GEX_ENABLED": True,
            "GEX_MIN": 0.0,
            "GEX_FROM_CALL_WALL_PCT": 1.0,
            "GEX_FROM_PUT_WALL_PCT": 1.0,
            "GEX_FROM_FLIP_PCT": 0.0,
        },
    ),
    "orb_dual_side": EntryModel(
        key="orb_dual_side",
        label="Dual-range ORB (lower + upper breakouts)",
        description=(
            "Track a lower and an upper opening range separately and enter on either "
            "breakout, each with its own window, padding, confirmation count and "
            "trigger budget."
        ),
        defaults={
            "ENABLE_LOWER": True,
            "ENABLE_UPPER": True,
            "LOWER_FIRST_BAR": "09:31",
            "UPPER_FIRST_BAR": "09:31",
            "LOWER_RANGE_END": "10:30",
            "UPPER_RANGE_END": "10:30",
            "LOWER_PADDING_PCT": 0.0,
            "UPPER_PADDING_PCT": 0.0,
            "LOWER_CONFIRMATION_CANDLES": 1,
            "UPPER_CONFIRMATION_CANDLES": 1,
            "MAX_LOWER_TRIGGERS": 1,
            "MAX_UPPER_TRIGGERS": 1,
            "MAX_VALID_TRIGGERS": 2,
        },
    ),    "beta": EntryModel(
        key="beta",
        label="SPX beta-weight (hedged book) gate",
        description=(
            "WhisperTrades SPX Beta Weight filter emulated for a 0DTE SPX book: enter "
            "only while the portfolio's beta weight sits in a configured band "
            "(non-WhisperTrades parameter)."
        ),
        defaults={
            "BETA_WEIGHT_ENABLED": True,
            "BETA_WEIGHT_MIN": 0.8,
            "BETA_WEIGHT_MAX": 1.2,
        },
    ),
}


# --- Parameter catalogue --------------------------------------------------


@dataclass(frozen=True)
class ParamSpec:
    """Catalog binding for one strategy parameter."""

    name: str
    category: Literal["whispertrades", "non_whispertrades"]
    default: Any = None
    sweep_min: float | None = None
    sweep_max: float | None = None
    sweep_step: float | None = None
    sweep_values: list[Any] | None = None


#: Parameters consumed by the entry models / structures, with their category
#: and suggested sweep ranges. Names mirror ``backend.param_catalog`` keys so
#: the builder dropdown, sweep editor and generator all agree.
PARAM_SPECS: dict[str, ParamSpec] = {
    # timing
    "ENTRY_TIME_START": ParamSpec("ENTRY_TIME_START", "whispertrades", "09:45"),
    "ENTRY_TIME_END": ParamSpec("ENTRY_TIME_END", "whispertrades", "15:59"),
    "MAX_DAILY_TRADES": ParamSpec("MAX_DAILY_TRADES", "whispertrades", 1, 1, 5, 1),
    "MINUTES_BETWEEN_POSITIONS": ParamSpec(
        "MINUTES_BETWEEN_POSITIONS", "whispertrades", 30, 0, 120, 15
    ),
    # volatility filters
    "VIX_MIN": ParamSpec("VIX_MIN", "whispertrades", 0.0, 10.0, 30.0, 1.0),
    "VIX_MAX": ParamSpec("VIX_MAX", "whispertrades", 100.0, 20.0, 50.0, 1.0),
    "VIX_RANK_MIN": ParamSpec("VIX_RANK_MIN", "non_whispertrades", 0.0, 0.0, 60.0, 5.0),
    "VIX_RANK_MAX": ParamSpec("VIX_RANK_MAX", "non_whispertrades", 100.0, 40.0, 100.0, 5.0),
    "IV_RANK_MIN": ParamSpec("IV_RANK_MIN", "whispertrades", 0.0, 0.0, 50.0, 5.0),
    "IV_RANK_MAX": ParamSpec("IV_RANK_MAX", "whispertrades", 100.0, 30.0, 70.0, 5.0),
    "VOL_MOVE_PCT": ParamSpec("VOL_MOVE_PCT", "non_whispertrades", 0.0, 0.0, 30.0, 5.0),
    "MOVE_FROM_OPEN": ParamSpec(
        "MOVE_FROM_OPEN", "whispertrades", 0.0, 0.0, 1.0, 0.2, [0.1, 0.3, 0.5]
    ),
    "MOVE_FROM_TODAY_HIGH": ParamSpec(
        "MOVE_FROM_TODAY_HIGH", "whispertrades", 0.0, 0.0, 1.0, 0.2
    ),
    "MOVE_FROM_TODAY_LOW": ParamSpec(
        "MOVE_FROM_TODAY_LOW", "whispertrades", 0.0, 0.0, 1.0, 0.2
    ),
    # ORB
    "ORB_ENABLED": ParamSpec("ORB_ENABLED", "non_whispertrades", True),
    "ORB_RANGE_END": ParamSpec("ORB_RANGE_END", "non_whispertrades", "10:30"),
    "ORB_CANDLE_MINUTES": ParamSpec(
        "ORB_CANDLE_MINUTES", "non_whispertrades", 5, 1, 30, 1
    ),
    "ORB_PADDING_PCT": ParamSpec(
        "ORB_PADDING_PCT", "non_whispertrades", 0.1, 0.0, 0.5, 0.05
    ),
    "ORB_CONFIRMATION_CANDLES": ParamSpec(
        "ORB_CONFIRMATION_CANDLES", "non_whispertrades", 1, 0, 3, 1
    ),
    "ORB_DIRECTION": ParamSpec(
        "ORB_DIRECTION", "non_whispertrades", "BOTH", sweep_values=["UP", "DOWN", "BOTH"]
    ),
    "ORB_FADE_PCT": ParamSpec(
        "ORB_FADE_PCT", "non_whispertrades", 0.4, 0.2, 1.0, 0.1
    ),
    "ORB_FADE_BEFORE": ParamSpec("ORB_FADE_BEFORE", "non_whispertrades", "11:00"),
    # trend
    "EMA_ENABLED": ParamSpec("EMA_ENABLED", "whispertrades", False),
    "EMA_LENGTH": ParamSpec("EMA_LENGTH", "whispertrades", 21, 5, 50, 5),
    "EMA_PRICE_MODE": ParamSpec(
        "EMA_PRICE_MODE",
        "whispertrades",
        "NONE",
        sweep_values=["NONE", "PRICE_ABOVE_EMA", "PRICE_BELOW_EMA", "EMA_CROSS_UP", "EMA_CROSS_DOWN"],
    ),
    "EMA_THRESHOLD_PCT": ParamSpec(
        "EMA_THRESHOLD_PCT", "whispertrades", 0.0, 0.0, 5.0, 1.0
    ),
    "SMA_ENABLED": ParamSpec("SMA_ENABLED", "whispertrades", False),
    "SMA_LENGTH": ParamSpec("SMA_LENGTH", "whispertrades", 10, 5, 200, 5),
    "SMA_PRICE_MODE": ParamSpec(
        "SMA_PRICE_MODE",
        "whispertrades",
        "NONE",
        sweep_values=["NONE", "PRICE_ABOVE_SMA", "PRICE_BELOW_SMA", "SMA_CROSS_UP", "SMA_CROSS_DOWN"],
    ),
    "SMA_THRESHOLD_PCT": ParamSpec(
        "SMA_THRESHOLD_PCT", "whispertrades", 0.0, 0.0, 5.0, 1.0
    ),
    "TREND_DIRECTION": ParamSpec(
        "TREND_DIRECTION", "whispertrades", "BOTH", sweep_values=["UP", "DOWN", "BOTH"]
    ),
    # GEX / beta
    "GEX_ENABLED": ParamSpec("GEX_ENABLED", "non_whispertrades", True),
    "GEX_MIN": ParamSpec("GEX_MIN", "non_whispertrades", 0.0),
    "GEX_FROM_CALL_WALL_PCT": ParamSpec(
        "GEX_FROM_CALL_WALL_PCT", "non_whispertrades", 1.0, 0.0, 5.0, 0.5
    ),
    "GEX_FROM_PUT_WALL_PCT": ParamSpec(
        "GEX_FROM_PUT_WALL_PCT", "non_whispertrades", 1.0, 0.0, 5.0, 0.5
    ),
    "GEX_FROM_FLIP_PCT": ParamSpec(
        "GEX_FROM_FLIP_PCT", "non_whispertrades", 0.0, 0.0, 3.0, 0.25
    ),
    "BETA_WEIGHT_ENABLED": ParamSpec("BETA_WEIGHT_ENABLED", "non_whispertrades", False),
    "BETA_WEIGHT_MIN": ParamSpec(
        "BETA_WEIGHT_MIN", "non_whispertrades", 0.8, 0.0, 1.2, 0.1
    ),
    "BETA_WEIGHT_MAX": ParamSpec(
        "BETA_WEIGHT_MAX", "non_whispertrades", 1.2, 0.8, 2.0, 0.1
    ),
    # economic events
    "FOMC_AVOIDANCE_DAYS": ParamSpec("FOMC_AVOIDANCE_DAYS", "whispertrades", 0, 0, 2, 1),
    "CPI_AVOIDANCE_DAYS": ParamSpec("CPI_AVOIDANCE_DAYS", "whispertrades", 0, 0, 2, 1),
    "NFP_AVOIDANCE_DAYS": ParamSpec("NFP_AVOIDANCE_DAYS", "whispertrades", 0, 0, 2, 1),
    "OPEX_AVOIDANCE_DAYS": ParamSpec(
        "OPEX_AVOIDANCE_DAYS", "non_whispertrades", 0, 0, 1, 1
    ),
    # structure / strikes
    "STRUCTURE": ParamSpec(
        "STRUCTURE",
        "whispertrades",
        "pcs",
        sweep_values=[s.value for s in Structure],
    ),
    "DIRECTION": ParamSpec(
        "DIRECTION", "whispertrades", "put", sweep_values=["put", "call", "both"]
    ),
    "DTE": ParamSpec("DTE", "whispertrades", 0, 0, 0, 1),
    "SHORT_PUT_DELTA": ParamSpec("SHORT_PUT_DELTA", "whispertrades", 0.20, 0.10, 0.40, 0.05),
    "SHORT_CALL_DELTA": ParamSpec("SHORT_CALL_DELTA", "whispertrades", 0.20, 0.05, 0.40, 0.05),
    "LONG_PUT_METHOD": ParamSpec(
        "LONG_PUT_METHOD", "whispertrades", "WIDTH",
        sweep_values=["AUTO", "WIDTH", "DELTA", "PREMIUM"],
    ),
    "LONG_PUT_VALUE": ParamSpec("LONG_PUT_VALUE", "whispertrades", 5.0, 2.0, 25.0, 1.0),
    "SPREAD_WIDTH": ParamSpec("SPREAD_WIDTH", "whispertrades", 5.0, 1.0, 30.0, 1.0),
    "WING_WIDTH": ParamSpec("WING_WIDTH", "whispertrades", 5.0, 1.0, 30.0, 1.0),
    "STRANGLE_LONG_METHOD": ParamSpec(
        "STRANGLE_LONG_METHOD", "whispertrades", "WIDTH", sweep_values=["WIDTH", "DELTA"]
    ),
    "STRANGLE_LONG_VALUE": ParamSpec("STRANGLE_LONG_VALUE", "whispertrades", 5.0, 2.0, 30.0, 1.0),
    "PREMIUM_MIN": ParamSpec("PREMIUM_MIN", "whispertrades", 0.0, 0.0, 5.0, 0.25),
    "PREMIUM_MAX": ParamSpec("PREMIUM_MAX", "whispertrades", 100.0, 5.0, 30.0, 5.0),
    # exits / risk
    "PROFIT_TARGET_PCT": ParamSpec("PROFIT_TARGET_PCT", "whispertrades", 50.0, 10.0, 80.0, 5.0),
    "STOP_LOSS_PCT": ParamSpec("STOP_LOSS_PCT", "whispertrades", 200.0, 50.0, 400.0, 25.0),
    "SHORT_DELTA_STOP": ParamSpec("SHORT_DELTA_STOP", "whispertrades", 0.0, 0.40, 0.70, 0.05),
    "USE_TRAILING_STOP": ParamSpec("USE_TRAILING_STOP", "whispertrades", False),
    "ARM_PCT": ParamSpec("ARM_PCT", "whispertrades", 20.0, 10.0, 60.0, 5.0),
    "TRAIL_PCT": ParamSpec("TRAIL_PCT", "whispertrades", 20.0, 5.0, 50.0, 5.0),
    "TIME_STOP_MINUTES": ParamSpec(
        "TIME_STOP_MINUTES", "whispertrades", 0, 30, 180, 15
    ),
    "CLOSE_SHORT_ONLY": ParamSpec("CLOSE_SHORT_ONLY", "whispertrades", True),
    "POSITION_SIZE": ParamSpec("POSITION_SIZE", "whispertrades", 1, 1, 5, 1),
    "DAYS_OF_WEEK": ParamSpec("DAYS_OF_WEEK", "whispertrades", "MTWRF"),
}

#: (model_key, structure) pairs that are meaningful. Used by the UI to filter
#: the structure dropdown and by the generator to reject nonsense.
VALID_MODEL_STRUCTURES: dict[str, tuple[str, ...]] = {
    "time": tuple(s.value for s in Structure),
    "orb": (
        Structure.PCS.value,
        Structure.CCS.value,
        Structure.IC.value,
        Structure.STRADDLE_SHORT.value,
        Structure.CS_PUT.value,
        Structure.CS_CALL.value,
    ),
    "orb_fade": (
        Structure.PCS.value,
        Structure.CCS.value,
        Structure.IC.value,
    ),
    "orb_dual_side": (
        Structure.PCS.value,
        Structure.CCS.value,
        Structure.IC.value,
        Structure.STRADDLE_SHORT.value,
        Structure.CS_PUT.value,
        Structure.CS_CALL.value,
    ),
    "trend": (
        Structure.PCS.value,
        Structure.CCS.value,
        Structure.IC.value,
        Structure.CS_PUT.value,
        Structure.CS_CALL.value,
    ),
    "iv": (
        Structure.PCS.value,
        Structure.CCS.value,
        Structure.IC.value,
        Structure.STRADDLE_SHORT.value,
    ),
    "gex": (
        Structure.PCS.value,
        Structure.CCS.value,
        Structure.IC.value,
        Structure.STRADDLE_SHORT.value,
    ),
    "beta": (
        Structure.PCS.value,
        Structure.CCS.value,
        Structure.IC.value,
    ),
}


def model_keys() -> list[str]:
    """Return entry model keys in catalogue order."""
    return list(ENTRY_MODELS.keys())


def get_model(key: str) -> EntryModel:
    """Look up an entry model, falling back to ``time``."""
    if key in ENTRY_MODELS:
        return ENTRY_MODELS[key]
    raise KeyError(f"Unknown entry model: {key}")
