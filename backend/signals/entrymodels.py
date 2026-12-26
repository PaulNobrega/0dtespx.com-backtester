"""Entry models and the option structures they can build on 0DTE SPX.

This module is the single source of truth for:

* ``ENTRY_MODELS`` -- the selectable signal/entry models the builder UI and the
  Starlark generator both read. Keys are the ``signal_type`` values stored on a
  strategy row.
* ``STRUCTURES`` / ``Structure`` -- the option structures a strategy sells or
  buys, with their geometry and market bias.

Parameter metadata (labels, units, defaults, ranges, sweep values) lives in
:mod:`backend.param_catalog` only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class Direction(str, Enum):
    """Which side of the structure a strategy trades."""

    PUT = "put"
    CALL = "call"
    BOTH = "both"


class Structure(str, Enum):
    """Option structure, always 0DTE SPX (SPXW-style PM-settled legs).

    Values are the canonical ``STRUCTURE`` keys; every one has a builder in
    :mod:`backend.engine_parts` (a test keeps the enum, :data:`STRUCTURES`,
    the builders and the catalog options identical). Naked short structures
    are absent on purpose: the platform refuses naked shorts of any kind.
    """

    PUT_CREDIT_SPREAD = "pcs"
    CALL_CREDIT_SPREAD = "ccs"
    IRON_CONDOR = "ic"
    SHORT_STRADDLE = "short_straddle"
    LONG_STRADDLE = "long_straddle"
    SHORT_STRANGLE = "short_strangle"
    LONG_STRANGLE = "long_strangle"
    PUT_DEBIT_SPREAD = "put_debit_spread"
    CALL_DEBIT_SPREAD = "call_debit_spread"
    SHORT_IRON_BUTTERFLY = "short_butterfly"


#: Market bias of a structure: what it needs SPX to do to make money.
BIASES = ("bullish", "bearish", "neutral")


@dataclass(frozen=True)
class StructureSpec:
    """Geometry of one structure.

    * ``effect`` -- ``credit`` or ``debit`` (the builder's order effect).
    * ``family`` -- wing-width family (``vertical``, ``condor``, ``fly``,
      ``strangle``) or ``long`` (no wings).
    * ``delta_sides`` -- sides whose strike is chosen by ``SHORT_<SIDE>_DELTA``
      (sold by credit structures, bought by debit spreads/long strangles).
    * ``wing_sides`` -- sides that carry a wing placed beyond an anchor strike.
    * ``bias`` -- ``bullish`` (profits when SPX holds or rises: pcs,
      call_debit_spread), ``bearish`` (holds or falls: ccs, put_debit_spread)
      or ``neutral`` (two-sided: condors, butterflies, straddles, strangles).
      Directional entry models (opening-range breakouts and fades) only trade
      a break in the direction the bias profits from.
    """

    key: str
    label: str
    effect: str
    family: str
    delta_sides: tuple[str, ...]
    wing_sides: tuple[str, ...]
    description: str
    bias: str = "neutral"


STRUCTURES: dict[str, StructureSpec] = {
    "pcs": StructureSpec(
        "pcs", "Put credit spread", "credit", "vertical", ("put",), ("put",),
        "Sell the SHORT_PUT_DELTA put, buy a put wing below it.", "bullish",
    ),
    "ccs": StructureSpec(
        "ccs", "Call credit spread", "credit", "vertical", ("call",), ("call",),
        "Sell the SHORT_CALL_DELTA call, buy a call wing above it.", "bearish",
    ),
    "ic": StructureSpec(
        "ic", "Iron condor", "credit", "condor", ("put", "call"), ("put", "call"),
        "Put credit spread plus call credit spread, one order.", "neutral",
    ),
    "short_strangle": StructureSpec(
        "short_strangle", "Short strangle (winged)", "credit", "strangle", ("put", "call"), ("put", "call"),
        "Sell the delta-selected put and call; buy a wing beyond each short strike.", "neutral",
    ),
    "short_straddle": StructureSpec(
        "short_straddle", "Short straddle (winged = iron butterfly)", "credit", "fly", (), ("put", "call"),
        "Sell the ATM put and call; buy a wing beyond each (naked shorts are refused).", "neutral",
    ),
    "short_butterfly": StructureSpec(
        "short_butterfly", "Short iron butterfly", "credit", "fly", (), ("put", "call"),
        "Sell the ATM put and call, buy a put wing below and a call wing above.", "neutral",
    ),
    "put_debit_spread": StructureSpec(
        "put_debit_spread", "Put debit spread", "debit", "vertical", ("put",), ("put",),
        "Buy the SHORT_PUT_DELTA put, sell a cheaper put wing further OTM (below).", "bearish",
    ),
    "call_debit_spread": StructureSpec(
        "call_debit_spread", "Call debit spread", "debit", "vertical", ("call",), ("call",),
        "Buy the SHORT_CALL_DELTA call, sell a cheaper call wing further OTM (above).", "bullish",
    ),
    "long_straddle": StructureSpec(
        "long_straddle", "Long straddle", "debit", "long", (), (),
        "Buy the ATM put and call.", "neutral",
    ),
    "long_strangle": StructureSpec(
        "long_strangle", "Long strangle", "debit", "long", ("put", "call"), (),
        "Buy the delta-selected put and call.", "neutral",
    ),
}

#: Accepted spellings for structures (legacy import rows, earlier enum values).
STRUCTURE_ALIASES: dict[str, str] = {
    "put_credit_spread": "pcs",
    "call_credit_spread": "ccs",
    "iron_condor": "ic",
    "iron_butterfly": "short_butterfly",
    "iron_fly": "short_butterfly",
    "short_iron_butterfly": "short_butterfly",
    "short_iron_fly": "short_butterfly",
    "call_debit_spread_put": "put_debit_spread",
    "call_debit_spread_call": "call_debit_spread",
    "pds": "put_debit_spread",
    "cds": "call_debit_spread",
}


def canonical_structure(value: Any) -> str | None:
    """Canonical structure key for ``value`` (any case / alias), else None."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    text = STRUCTURE_ALIASES.get(text, text)
    return text if text in STRUCTURES else None


def structure_choices() -> str:
    """Human-readable list of the structures, for validation messages."""
    return ", ".join("%s (%s)" % (k, v.label.lower()) for k, v in STRUCTURES.items())


#: Opening-range move directions a structure's bias trades.
#: * ``orb`` (breakout): ``up`` = a close above the range high, ``down`` = a
#:   close below the range low. A bullish structure trades ``up`` breakouts,
#:   a bearish one ``down`` breakouts, a neutral one either.
#: * ``orb_fade``: the extension being faded. Fading an ``up`` extension bets
#:   on a move back down (bearish structure); fading a ``down`` extension bets
#:   on a move back up (bullish structure); a neutral structure fades either.
#: * ``orb_dual_side``: the lower side trades breakdowns, the upper side
#:   breakouts. A bearish or neutral lower structure and a bullish or neutral
#:   upper one follow the break (the known-good pairing is LOWER_STRUCTURE=ccs,
#:   UPPER_STRUCTURE=pcs); any other side structure is traded as written, as a
#:   counter-trend entry (:func:`dual_side_allows` is False and validation
#:   reports it).
_BREAKOUT_SIDES = {"bullish": ("up",), "bearish": ("down",), "neutral": ("up", "down")}
_FADE_SIDES = {"bullish": ("down",), "bearish": ("up",), "neutral": ("up", "down")}


def orb_sides_for(model: str, structure: str) -> tuple[str, ...]:
    """Directions (``up`` / ``down``) an ORB-family model may trade with ``structure``."""
    bias = STRUCTURES[structure].bias
    if model == "orb_fade":
        return _FADE_SIDES[bias]
    return _BREAKOUT_SIDES[bias]


def dual_side_allows(side: str, structure: str) -> bool:
    """True when ``structure`` profits from the dual-side ``side`` break (``lower``/``upper``).

    False means a counter-trend side (traded as written, and reported)."""
    bias = STRUCTURES[structure].bias
    return bias == "neutral" or bias == ("bearish" if side == "lower" else "bullish")


# --- Entry models ---------------------------------------------------------


@dataclass(frozen=True)
class EntryModel:
    """One selectable entry model.

    * ``defaults`` -- the values a definition gets for every setting it
      omits, on every path: the builder UI seeds exactly these
      (``/api/signals``) and the generator fills them in for an import, API,
      validation or sweep definition (:func:`applied_defaults`), so one
      definition yields one strategy whichever way it arrives.
    * ``gate_params`` -- the model's own filter settings, for models defined by
      a filter (trend, iv).
    * ``gate_defaults`` -- the keys of ``defaults`` forming the model's default
      gate (trend: an EMA(21) with price above it; iv: the VIX band 15-35).
      Each of them is defaulted on its own, like any other default: writing
      one (a default value included) keeps the rest of the default gate, so
      ``EMA_LENGTH=50`` is an EMA(50) above-EMA filter and ``VIX_MAX=25`` the
      band 15-25 (write ``VIX_MIN=0`` for no floor). The default gate is left
      out only when the definition chooses another gate instead -- one of
      the other ``gate_params`` (SMA_ENABLED, RSI_ENABLED, VIX_LEVEL_GATE,
      VOL_MOVE_PCT, VIX_MOVE_GATE) set active while none of the default
      gate's settings is written -- or switches it off (``gate_switch``
      false, e.g. ``EMA_ENABLED=false``).
    * ``gate_switch`` -- the on/off setting of the default gate, if it has one.
    * ``params`` -- parameters only this model reads (an ORB window on a
      fixed-time strategy has no effect and is reported as such).
    * ``needs_gate`` -- the model is defined by its filters (trend, iv): a
      definition whose gates are all off (``EMA_ENABLED=false`` and nothing
      else, ``VIX_MIN=0`` with ``VIX_MAX=100`` ...) is refused, never traded as
      a fixed-time entry.
    * ``available`` -- False when the 0dtespx platform has no data for the
      model; such a model is listed (so old rows explain themselves) but
      rejected by validation and generation.
    """

    key: str
    label: str
    description: str
    defaults: dict[str, Any] = field(default_factory=dict)
    params: tuple[str, ...] = ()
    gate_params: tuple[str, ...] = ()
    gate_defaults: tuple[str, ...] = ()
    gate_switch: Optional[str] = None
    needs_gate: bool = False
    available: bool = True


#: The volatility gates (the iv model's own filters).
VIX_GATE_PARAMS = ("VIX_MIN", "VIX_MAX", "VIX_LEVEL_GATE", "VOL_MOVE_PCT", "VIX_MOVE_GATE")

#: The IV level and IV rank bounds (also gates of the iv model).
IV_GATE_PARAMS = ("IV_RANK_MIN", "IV_RANK_MAX", "IV_MIN", "IV_MAX")

#: Parameters of the single opening range (orb and orb_fade).
_RANGE_PARAMS = (
    "ORB_ENABLED", "ORB_FIRST_BAR", "ORB_RANGE_END", "ORB_TIME_START", "ORB_TIME_END",
    "ORB_CANDLE_MINUTES", "ORB_CONFIRMATION_CANDLES", "ORB_DIRECTION", "ORB_DEBUG_LOG",
)
_DUAL_PARAMS = (
    "ENABLE_LOWER", "ENABLE_UPPER", "LOWER_RANGE_END", "UPPER_RANGE_END",
    "LOWER_FIRST_BAR", "UPPER_FIRST_BAR", "LOWER_CANDLE_CLOSE", "UPPER_CANDLE_CLOSE",
    "LOWER_PADDING_PCT", "UPPER_PADDING_PCT", "LOWER_CONFIRMATION_CANDLES",
    "UPPER_CONFIRMATION_CANDLES", "MAX_VALID_TRIGGERS", "MAX_LOWER_TRIGGERS",
    "MAX_UPPER_TRIGGERS", "LOWER_STRUCTURE", "UPPER_STRUCTURE", "ORB_DEBUG_LOG",
)

#: The entry window a definition without ENTRY_TIME_START / ENTRY_TIME_END
#: gets, for every available model (ORB models enter only after their first
#: signal anyway; the window caps them).
_WINDOW_DEFAULTS = {"ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "15:59"}

_ORB_DEFAULTS = {
    "ORB_ENABLED": True,
    "ORB_FIRST_BAR": "09:31",
    "ORB_RANGE_END": "10:30",
    "ORB_CANDLE_MINUTES": 5,
    "ORB_PADDING_PCT": 0.1,
    "ORB_CONFIRMATION_CANDLES": 1,
}
_FADE_DEFAULTS = {
    "ORB_ENABLED": True,
    "ORB_FIRST_BAR": "09:31",
    "ORB_RANGE_END": "10:30",
    "ORB_CANDLE_MINUTES": 5,
    "ORB_CONFIRMATION_CANDLES": 1,
    "ORB_FADE_PCT": 0.4,
    "ORB_FADE_BEFORE": "11:00",
}
_DUAL_DEFAULTS = {
    "ENABLE_LOWER": True,
    "ENABLE_UPPER": True,
    "LOWER_RANGE_END": "10:30",
    "UPPER_RANGE_END": "10:30",
    "LOWER_CANDLE_CLOSE": 5,
    "UPPER_CANDLE_CLOSE": 5,
    "LOWER_PADDING_PCT": 0.0,
    "UPPER_PADDING_PCT": 0.0,
    "LOWER_CONFIRMATION_CANDLES": 1,
    "UPPER_CONFIRMATION_CANDLES": 1,
    "MAX_LOWER_TRIGGERS": 1,
    "MAX_UPPER_TRIGGERS": 1,
    "MAX_VALID_TRIGGERS": 2,
}

ENTRY_MODELS: dict[str, EntryModel] = {
    "time": EntryModel(
        key="time",
        label="Fixed time entry",
        description=(
            "Enter at a configured time window (WhisperTrades daily/one-shot style). "
            "The PLATFORM_ENTRY_WINDOW is the signal; optional price/vol/trend "
            "filters still gate the entry."
        ),
        defaults=dict(_WINDOW_DEFAULTS),
    ),
    "orb": EntryModel(
        key="orb",
        label="Opening range breakout",
        description=(
            "Track the opening range (ORB_FIRST_BAR to ORB_RANGE_END, 09:31-10:30 by "
            "default); enter when ORB_CONFIRMATION_CANDLES consecutive "
            "ORB_CANDLE_MINUTES candles close beyond the range high/low plus "
            "ORB_PADDING_PCT. The break direction follows the structure: bullish "
            "structures (pcs, call_debit_spread) trade upside breaks, bearish ones "
            "(ccs, put_debit_spread) downside breaks, neutral ones either."
        ),
        defaults={**_WINDOW_DEFAULTS, **_ORB_DEFAULTS},
        params=_RANGE_PARAMS + ("ORB_PADDING_PCT", "ORB_HIGH_PCT"),
    ),
    "orb_fade": EntryModel(
        key="orb_fade",
        label="Opening range fade (mean reversion)",
        description=(
            "After the opening range is complete, fade a candle close that extends "
            "at least ORB_FADE_PCT beyond the range high (bearish structures) or "
            "low (bullish structures), until ORB_FADE_BEFORE."
        ),
        defaults={**_WINDOW_DEFAULTS, **_FADE_DEFAULTS},
        params=_RANGE_PARAMS + ("ORB_FADE_PCT", "ORB_FADE_BEFORE"),
    ),
    "trend": EntryModel(
        key="trend",
        label="MA crossover / price-vs-MA trend",
        description=(
            "Enter on a moving-average condition: price versus, or crossing, an "
            "EMA or SMA of 1-minute closes, a 1-minute Wilder RSI level, price versus "
            "a daily SMA (DAILY_SMA_DAYS), a daily RSI level (DAILY_RSI_PERIOD) or a fresh "
            "crossover of two EMAs of 5-minute bars (EMA_CROSS_FAST / EMA_CROSS_SLOW); the "
            "daily SMA, the daily RSI and the EMA crossover read bundled market data."
        ),
        defaults={
            **_WINDOW_DEFAULTS,
            "EMA_ENABLED": True,
            "EMA_LENGTH": 21,
            "EMA_PRICE_MODE": "PRICE_ABOVE_EMA",
        },
        gate_params=("EMA_ENABLED", "SMA_ENABLED", "RSI_ENABLED", "DAILY_SMA_DAYS", "DAILY_RSI_PERIOD",
                     "EMA_CROSS_FAST"),
        gate_defaults=("EMA_ENABLED", "EMA_LENGTH", "EMA_PRICE_MODE"),
        gate_switch="EMA_ENABLED",
        needs_gate=True,
    ),
    "iv": EntryModel(
        key="iv",
        label="VIX regime entry",
        description=(
            "Enter only in a configured volatility regime: a VIX / IV / IV-rank band "
            "(VIX_MIN / VIX_MAX, IV_MIN / IV_MAX, IV_RANK_MIN / IV_RANK_MAX: the IV "
            "rank is the VIX's place in its 252-day range, from bundled market data), "
            "a minimum VIX (VIX_LEVEL_GATE) or a VIX move from its open (VOL_MOVE_PCT %, "
            "VIX_MOVE_GATE points)."
        ),
        defaults={**_WINDOW_DEFAULTS, "VIX_MIN": 15.0, "VIX_MAX": 35.0},
        gate_params=VIX_GATE_PARAMS + IV_GATE_PARAMS,
        gate_defaults=("VIX_MIN", "VIX_MAX"),
        needs_gate=True,
    ),
    "gex": EntryModel(
        key="gex",
        label="GEX regime (not available on 0dtespx)",
        description=(
            "Not available on the 0dtespx platform: strategies see only option "
            "prices and deltas (no gamma, no open interest), so dealer gamma "
            "exposure cannot be computed. Definitions using this model are rejected."
        ),
        available=False,
    ),
    "orb_dual_side": EntryModel(
        key="orb_dual_side",
        label="Dual-range ORB (lower + upper breakouts)",
        description=(
            "Track the 09:31 opening range low (to LOWER_RANGE_END) and high (to "
            "UPPER_RANGE_END). A side triggers when its confirmation count of "
            "consecutive candles (LOWER_/UPPER_CANDLE_CLOSE minutes) closes beyond its "
            "level, from its FIRST_BAR on; breakdowns open LOWER_STRUCTURE (bearish to "
            "follow the break, e.g. ccs), breakouts UPPER_STRUCTURE (bullish, e.g. pcs; "
            "either side may also trade counter-trend), each side capped by "
            "MAX_LOWER/UPPER_TRIGGERS and both by MAX_VALID_TRIGGERS."
        ),
        defaults={**_WINDOW_DEFAULTS, **_DUAL_DEFAULTS},
        params=_DUAL_PARAMS,
    ),
    "beta": EntryModel(
        key="beta",
        label="SPX beta-weight gate (not available on 0dtespx)",
        description=(
            "Not available on the 0dtespx platform: strategies have no account or "
            "portfolio data, so a book's beta weight cannot be read. Definitions "
            "using this model are rejected."
        ),
        available=False,
    ),
}

def _given(params: dict[str, Any], name: str) -> bool:
    value = params.get(name)
    return value is not None and not (isinstance(value, str) and not value.strip())


_OFF_WORDS = ("", "0", "false", "off", "no", "none")


def _switched_on(value: Any) -> bool:
    """A gate setting is active: True, a non-zero number, or a non-"off" text."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in _OFF_WORDS:
        return False
    try:
        return float(text) != 0
    except ValueError:
        return True


def drops_default_gate(model: EntryModel, params: dict[str, Any]) -> bool:
    """The definition replaces or switches off the model's default gate (see :class:`EntryModel`).

    True when the default gate's switch is written off, or when another of
    the model's gates is set active and none of the default gate's settings
    is written. Writing a default gate setting, its default value included,
    never drops the rest of the default gate.
    """
    if not model.gate_defaults:
        return False
    switch = model.gate_switch
    if switch and _given(params, switch) and not _switched_on(params[switch]):
        return True
    if any(_given(params, n) for n in model.gate_defaults):
        return False
    return any(_given(params, n) and _switched_on(params[n])
               for n in model.gate_params if n not in model.gate_defaults)


def applied_defaults(model: EntryModel, params: dict[str, Any]) -> dict[str, Any]:
    """The model defaults a definition gets for the settings it omits.

    The single rule every path uses (the generator, validation, imports, API
    rows and sweep candidates all go through it; the builder UI seeds the same
    ``defaults``): each default the definition does not set is filled in,
    except the model's default gate (``gate_defaults``) when the definition
    chooses another gate or switches it off (:func:`drops_default_gate`).
    So a definition that writes out a default gets exactly what omitting it
    gives. ``params`` is a canonical definition.
    """
    drop = drops_default_gate(model, params)
    return {name: value for name, value in model.defaults.items()
            if not _given(params, name) and not (drop and name in model.gate_defaults)}


#: Parameters read by one specific model (reported as having no effect on others).
MODEL_SPECIFIC_PARAMS: frozenset[str] = frozenset(
    name for model in ENTRY_MODELS.values() for name in model.params
)

#: (model_key, structure) pairs that are meaningful; served to the UI as
#: ``/api/signals`` -> ``model_structures`` and enforced by validation. Entry
#: models only decide *when* to enter and every structure has a builder; the
#: directional models choose the break direction from the structure's bias
#: (:func:`orb_sides_for`), so every pair is valid. Unavailable models list none.
VALID_MODEL_STRUCTURES: dict[str, tuple[str, ...]] = {
    key: (tuple(s.value for s in Structure) if model.available else ())
    for key, model in ENTRY_MODELS.items()
}

#: Legacy ``signal_type`` spellings.
SIGNAL_ALIASES: dict[str, str] = {
    "orb_vix_pcs": "orb",
    "time_entry": "time",
    "vix_pcs": "iv",
    "custom": "time",
    "": "time",
}


def resolve_model_key(value: Any) -> Optional[str]:
    """Entry-model key for a ``signal_type`` (aliases resolved; absent -> ``time``).

    Returns ``None`` for an unknown value: it is reported, never silently
    traded as the fixed-time model.
    """
    raw = str(value if value is not None else "time").strip().lower()
    key = SIGNAL_ALIASES.get(raw, raw)
    return key if key in ENTRY_MODELS else None


def model_choices() -> str:
    """Human-readable list of the available entry models, for messages."""
    return ", ".join(k for k, m in ENTRY_MODELS.items() if m.available)


def model_keys() -> list[str]:
    """Return entry model keys in catalogue order."""
    return list(ENTRY_MODELS.keys())


def get_model(key: str) -> EntryModel:
    """Look up an entry model (``KeyError`` for an unknown key)."""
    if key in ENTRY_MODELS:
        return ENTRY_MODELS[key]
    raise KeyError(f"Unknown entry model: {key}")
