"""Entry side of a generated strategy: the one implementation.

:func:`analyse_entry` reads a canonical definition (what it sets, plus the
entry model's defaults for what it omits:
:func:`backend.signals.entrymodels.applied_defaults`) and returns an :class:`EntryPlan` plus the
problems found: *fatal* ones make the definition untradeable as written
(generation raises, validation reports), *no-effect* ones are settings that
change nothing (validation reports them). The ``emit_*`` functions render
the plan as Starlark for :mod:`backend.starlark_gen`.

Robust to the platform behaviours that are not documented:

* no ``ctx.between`` anywhere: every window uses the minute of day from
  ``ctx.now()`` (so an inverted window can never reach the platform, and a
  range can never keep growing past its end);
* candles are clock-aligned buckets closed by the first tick of the next
  bucket, so 1-second and 1-minute ticks build the same candles;
* all tracking (opening range, candles, indicators) runs in ``_track``
  before any gate can return, and every key is reset by ``_reset_session``
  (correct whether or not ``ctx.state`` persists and ``on_session_start``
  runs);
* signals are state (the last candle closes), not one-tick events, so an
  entry the platform or a builder could not take on one tick is retried
  while the signal holds.

Opening-range breakout (``orb``) and fade (``orb_fade``):

* range: high and low of every tick with ORB_FIRST_BAR <= now < ORB_RANGE_END;
* candles of ORB_CANDLE_MINUTES are judged only when they start at or after
  the range end; ``up`` = close above high x (1 + k), ``down`` = close below
  low x (1 - k), k = ORB_PADDING_PCT (orb) or ORB_FADE_PCT (orb_fade, the
  extension beyond the broken boundary). ORB_CONFIRMATION_CANDLES
  consecutive such closes make the signal; any other close resets it;
* the direction traded follows the structure's bias
  (:func:`backend.signals.entrymodels.orb_sides_for`); an explicit
  ORB_DIRECTION the structure loses on is fatal;
* positions: MAX_DAILY_TRADES sequential slots (``primary`` ..), each opened
  while the signal holds; fades only before ORB_FADE_BEFORE.

Dual-side ORB (``orb_dual_side``, the known-good platform example):

* lower range = low of 09:31 <= now < LOWER_RANGE_END, upper range = high of
  09:31 <= now < UPPER_RANGE_END;
* per side, LOWER_/UPPER_CANDLE_CLOSE-minute candles that start at or after
  the range end and close at or after the side's FIRST_BAR are judged; the
  CONFIRMATION_CANDLES-th consecutive close beyond the padded level is one
  *trigger* (a close back inside ends it);
* each trigger opens one position of that side's structure (labels
  ``lower``, ``lower_2`` .. / ``upper``, ``upper_2`` ..), retried while the
  trigger holds; a side structure against its break (a pcs on the lower
  side) is a counter-trend entry and is reported, not refused; MAX_LOWER/UPPER_TRIGGERS cap each side (0 = the 5-position
  maximum) and MAX_VALID_TRIGGERS both (0 = no combined cap).

Filters on bundled market data (:mod:`backend.signals.market_data`, embedded
into the generated code; private backtesting only):

* daily SMA (DAILY_SMA_DAYS / _MODE / _PCT): the mean of the N completed
  market-day closes before the session (true NYSE market days, not platform
  sessions), compared with the live ``ctx.spx()``: ABOVE passes while
  ``(spx - sma) / sma * 100 >= DAILY_SMA_PCT`` ("at least"), BELOW mirrors it;
* daily RSI (DAILY_RSI_PERIOD / _LEVEL / _MODE, inclusive): Wilder's RSI(N)
  of the completed market-day closes before the session (warmed up from the
  first bundled close), ABOVE passes while it is at or above DAILY_RSI_LEVEL,
  BELOW while at or below. Nothing in it is live, so each session's decision
  is bundled (one bit per weekday) and logged once (``daily_rsi``);
* IV rank (IV_RANK_MIN / _MAX, inclusive): the VIX proxy
  ``(ctx.vix() - low) / (high - low) * 100`` with low / high the lowest and
  highest VIX close of the 252 market days before the session (close-based,
  252-session window). It is read on a 0-100 scale: a live VIX outside the
  252-close range compares as 0 / 100 (the emitted rank is not clamped, but
  a bound inside 0-100 decides the same either way), so a bound of 0 / 100
  has no effect and is dropped;
* EMA crossover (EMA_CROSS_FAST / _SLOW / _THRESHOLD_PCT / _DIRECTION): EMAs
  of 5-minute closes (bar close = the last SPX price before each 5-minute
  boundary; the first bar is 09:30-09:35) continued from today's bundled seed
  (the EMAs after the previous market day's last bar). The banded state is
  +1 / -1 (the seeds' sign at the open; a bar moves it only when the EMAs are
  more than the threshold apart the other way); a change of state on a bar
  closing inside the entry window, in the direction asked for, arms the entry
  until the next bar closes (a fresh crossover: the last completed bar crossed,
  the rule of the minute-EMA CROSS_UP / CROSS_DOWN modes). The seed tier is
  logged once per session (``ema_seed``).

Every session reads its bundled values once (``_md_load``); a session outside
the bundled dates is logged once (``market_data_gap``) and follows
OUTSIDE_MARKET_DATA: SKIP_SESSION (default) enters nothing, TRADE trades
without those filters (the EMAs then start at the first 5-minute close).

IV level (IV_MIN / IV_MAX, annualised %, inclusive) reads IV_SOURCE: VIX (the
live VIX; merged with VIX_MIN / VIX_MAX, the looser bound has no effect) or
ATM_0DTE (``_atm_iv``, WhisperTrades' convention: the Black-Scholes implied
volatility of the ATM straddle mid at ``ctx.atm_strike()``, with the real SPX and
strike, no rate or dividend, and the actual time to the close in calendar years,
``(session_close - now)`` in seconds / (365 x 86400), solved to convergence; on
real quotes it reads about 2 x the VIX). The chain is read only inside
ENTRY_TIME_START..END and never before 09:31 (``_chain_window_lines``), after
every other gate and only while a position can still open (``_chain_gate_lines``);
no entry on a tick where the IV is unknown (``ctx.option_chain()`` is ``None``, a
quote or the strike is missing, the straddle has no time value): ``None``, never
an error.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional

from ..param_catalog import ALL_PARAMS, percent_to_fraction, unsupported_problems
from .entrymodels import (
    ENTRY_MODELS,
    MODEL_SPECIFIC_PARAMS,
    STRUCTURES,
    EntryModel,
    applied_defaults,
    canonical_structure,
    dual_side_allows,
    model_choices,
    orb_sides_for,
    resolve_model_key,
)
from .schedule import SESSION_FIRST_MIN, days_of_week_report, format_clock, parse_clock_time

#: Most positions per day, per label family (WhisperTrades allows 1-5).
MAX_POSITIONS = 5

#: The dual-side ranges always start at the first platform minute.
DUAL_RANGE_START = SESSION_FIRST_MIN


@dataclass(frozen=True)
class OrbSignal:
    """Single opening range (orb / orb_fade)."""

    start: int
    end: int
    size: int
    confirm: int
    up_k: float
    dn_k: float
    sides: tuple[str, ...]
    fade: bool
    cutoff: Optional[int] = None


@dataclass(frozen=True)
class DualSide:
    """One side of the dual-range ORB."""

    name: str  # "lower" | "upper"
    end: int
    first_close: int
    size: int
    confirm: int
    k: float
    structure: str
    cap: int


@dataclass(frozen=True)
class MovingAverage:
    kind: str  # "ema" | "sma"
    length: int
    mode: str  # PRICE_ABOVE / PRICE_BELOW / CROSS_UP / CROSS_DOWN
    threshold: float  # fraction


@dataclass(frozen=True)
class Rsi:
    length: int
    mode: str  # ABOVE_LEVEL | BELOW_LEVEL
    level: float


@dataclass(frozen=True)
class DailySma:
    days: int
    mode: str  # ABOVE | BELOW
    pct: float  # percent of the SMA (0 = at or beyond it)


@dataclass(frozen=True)
class DailyRsi:
    period: int  # market days
    mode: str  # ABOVE | BELOW
    level: float  # 0-100, inclusive


@dataclass(frozen=True)
class IvLevel:
    low: Optional[float]  # annualised % (None = that bound is off)
    high: Optional[float]
    source: str  # VIX | ATM_0DTE


@dataclass(frozen=True)
class EmaCross:
    fast: int  # 5-minute bars
    slow: int
    pct: float  # percent of the slow EMA
    direction: str  # EITHER | ABOVE | BELOW


#: Bundled-data filters' catalog parameters (the coverage settings name them).
BUNDLED_PARAMS = ("DAILY_SMA_DAYS", "DAILY_RSI_PERIOD", "IV_RANK_MIN", "IV_RANK_MAX", "EMA_CROSS_FAST",
                  "EMA_CROSS_SLOW")

#: The 5-minute bars of the EMA crossover close at these minutes of day.
EMA_BAR_MINUTES = 5
EMA_FIRST_BAR_CLOSE = 9 * 60 + 35


@dataclass
class EntryPlan:
    model: str
    window: tuple[int, int]
    weekdays: tuple[int, ...]
    structures: tuple[str, ...]
    orb: Optional[OrbSignal] = None
    dual: tuple[DualSide, ...] = ()
    dual_cap: int = 0
    vix_min: Optional[float] = None
    vix_max: Optional[float] = None
    vix_level: Optional[float] = None
    vol_move_pct: Optional[float] = None
    vix_move_points: Optional[float] = None
    #: (min, max) signed percent move from today's open / the prior close
    #: (None = that bound is off; the whole tuple None = no filter)
    move_from_open: Optional[tuple[Optional[float], Optional[float]]] = None
    move_from_prior_close: Optional[tuple[Optional[float], Optional[float]]] = None
    from_today_high: Optional[float] = None  # negative %
    from_today_low: Optional[float] = None  # positive %
    gap: Optional[tuple[str, float]] = None  # (direction any|up|down, threshold %)
    averages: tuple[MovingAverage, ...] = ()
    rsi: Optional[Rsi] = None
    premium_min: Optional[float] = None
    premium_max: Optional[float] = None
    #: bundled-data filters (backend.signals.market_data)
    daily_sma: Optional[DailySma] = None
    daily_rsi: Optional[DailyRsi] = None
    iv_rank: Optional[tuple[Optional[float], Optional[float]]] = None
    ema_cross: Optional[EmaCross] = None
    #: OUTSIDE_MARKET_DATA: SKIP_SESSION | TRADE
    market_policy: str = "SKIP_SESSION"
    iv_level: Optional[IvLevel] = None
    #: Entry timing window & scan interval (None = legacy single/window default)
    entry_mode: Optional[str] = None
    window_minutes: Optional[int] = None
    scan_interval_minutes: Optional[int] = None
    condition_policy: Optional[str] = None
    gates: list[str] = field(default_factory=list)
    #: ORB_DEBUG_LOG: log the range and every judged candle (no trading effect)
    debug: bool = False

    @property
    def needs_min_helper(self) -> bool:
        """True when emitted entry code calls ``_min(ctx)``."""
        return bool(
            self.tracks_session
            or self.gates_read_chain
            or (self.scan_interval_minutes is not None and self.scan_interval_minutes > 1)
        )

    @property
    def window_text(self) -> tuple[str, str]:
        return format_clock(self.window[0]), format_clock(self.window[1])

    @property
    def tracks_session(self) -> bool:
        """The entry reads state built from the session's first ticks (range, candles, highs)."""
        return bool(self.orb or self.dual or self.needs_minute_bars or self.ema_cross
                    or self.from_today_high is not None or self.from_today_low is not None)

    @property
    def gates_read_chain(self) -> bool:
        """An entry gate reads the option chain in ``on_tick`` (the ATM IV, IV_SOURCE ATM_0DTE).

        Such a gate reads it only inside the entry window, never before 09:31: outside the
        builders, the only other chain reads in ``on_tick`` are the exits' reads of open
        positions, and reading it from the session's first ticks ended those sessions'
        entries (docs/platform_notes.md, section 7).
        """
        return self.iv_level is not None and self.iv_level.source == "ATM_0DTE"

    @property
    def platform_window(self) -> tuple[str, str]:
        """``PLATFORM_ENTRY_WINDOW`` start/end.

        A strategy that tracks the session from 09:31 opens the platform window
        there and checks ENTRY_TIME_START / ENTRY_TIME_END itself (correct
        whether or not the platform calls ``on_tick`` outside the entry window).
        """
        if self.tracks_session:
            return format_clock(SESSION_FIRST_MIN), format_clock(self.window[1])
        return self.window_text

    @property
    def needs_spx(self) -> bool:
        return bool(self.move_from_open or self.move_from_prior_close is not None
                    or self.from_today_high is not None or self.from_today_low is not None
                    or self.daily_sma is not None
                    or any(a.mode.startswith("PRICE") for a in self.averages))

    @property
    def bundled(self) -> bool:
        """The entry reads bundled market data (daily SMA, daily RSI, IV rank, EMA crossover)."""
        return bool(self.daily_sma or self.daily_rsi or self.iv_rank or self.ema_cross)

    @property
    def reads_vix(self) -> bool:
        return (any(v is not None for v in (self.vix_min, self.vix_max, self.vix_level, self.vol_move_pct,
                                            self.vix_move_points))
                or self.iv_rank is not None
                or (self.iv_level is not None and self.iv_level.source == "VIX"))

    @property
    def needs_minute_bars(self) -> bool:
        return bool(self.averages or self.rsi)


class _Reader:
    """Typed reads of a canonical definition, collecting problems."""

    def __init__(self, params: dict[str, Any], model: Optional[EntryModel]):
        self.p = {k: v for k, v in params.items() if v is not None}
        self.model = model
        #: the model defaults this definition gets for what it omits
        self.defaults = applied_defaults(model, self.p) if model is not None else {}
        self.fatal: list[str] = []
        self.dead: list[str] = []

    def explicit(self, name: str) -> bool:
        value = self.p.get(name)
        return value is not None and not (isinstance(value, str) and not value.strip())

    def raw(self, name: str) -> Any:
        """The definition's value, else the entry model's default (never the catalog's)."""
        if self.explicit(name):
            return self.p[name]
        return self.defaults.get(name)

    def val(self, name: str) -> Any:
        """:meth:`raw`, else the catalog default (filter sub-parameters only)."""
        value = self.raw(name)
        return ALL_PARAMS.get(name, {}).get("default") if value is None else value

    def flag(self, name: str, default: bool = False) -> bool:
        value = self.val(name)
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("true", "yes", "1", "on")
        if isinstance(value, (int, float)):
            return value != 0
        return default

    def number(self, name: str, value: Any = "__read__", *, lo: Optional[float] = None,
               hi: Optional[float] = None, integer: bool = False, what: str = "a number") -> Optional[float]:
        if value == "__read__":
            value = self.val(name)
        if value is None:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = float("nan")
        bad = (isinstance(value, bool) or not math.isfinite(number)
               or (lo is not None and number < lo) or (hi is not None and number > hi)
               or (integer and number != int(number)))
        if bad:
            self.fatal.append("%s=%r must be %s." % (name, value, what))
            return None
        return number

    def time(self, name: str, value: Any = "__read__") -> Optional[int]:
        if value == "__read__":
            value = self.raw(name)
        if value is None:
            return None
        minute = parse_clock_time(value)
        if minute is None:
            self.fatal.append(
                "%s=%r is not a session time: use HH:MM (24-hour) or h:mm AM/PM between "
                "09:31 and 15:59 ET." % (name, value))
        return minute

    def no_effect(self, names: list[str], why: str) -> None:
        set_names = [n for n in names if self.explicit(n)]
        if set_names:
            self.dead.append("%s %s %s." % (", ".join(set_names), "has" if len(set_names) == 1 else "have",
                                             why))


def analyse_entry(params: dict[str, Any], structure: Optional[str] = None) -> tuple[Optional[EntryPlan], list[str], list[str]]:
    """``(plan, fatal problems, no-effect problems)`` of a definition's entry side.

    ``params`` is a canonical definition (:func:`backend.param_catalog.canonicalise_definition`).
    ``structure`` is its canonical STRUCTURE (``None`` when missing/unknown:
    structure problems are reported by ``validate_structure``; the
    structure-dependent checks are then skipped). ``plan`` is ``None`` when
    there are fatal problems.
    """
    key = resolve_model_key(params.get("signal_type", params.get("SIGNAL_TYPE")))
    model = ENTRY_MODELS.get(key) if key else None
    r = _Reader(params, model)
    if model is None:
        r.fatal.append("Unknown entry model (signal_type) %r: choose one of %s."
                       % (params.get("signal_type", params.get("SIGNAL_TYPE")), model_choices()))
        return None, r.fatal, r.dead
    if not model.available:
        r.fatal.append("Entry model %s is not available on the 0dtespx platform: %s"
                       % (model.key, model.description))
        return None, r.fatal, r.dead

    rejected, no_effect = unsupported_problems(r.p)
    r.fatal += rejected
    r.dead += no_effect

    # --- window and days -----------------------------------------------------
    from .schedule import SESSION_LAST_MIN

    start = r.time("ENTRY_TIME_START")  # (every available model has a default window)
    end = r.time("ENTRY_TIME_END")

    entry_mode: Optional[str] = None
    window_minutes: Optional[int] = None
    scan_interval_minutes: Optional[int] = None
    condition_policy: Optional[str] = None

    if r.explicit("ENTRY_MODE"):
        raw_mode = str(r.p["ENTRY_MODE"]).strip().lower()
        if raw_mode not in ("exact", "window"):
            r.fatal.append("ENTRY_MODE=%r must be 'exact' or 'window'." % (r.p["ENTRY_MODE"],))
        else:
            entry_mode = raw_mode
    if r.explicit("CONDITION_POLICY"):
        raw_pol = str(r.p["CONDITION_POLICY"]).strip().lower()
        if raw_pol not in ("first_match",):
            r.fatal.append("CONDITION_POLICY=%r must be 'first_match'." % (r.p["CONDITION_POLICY"],))
        else:
            condition_policy = raw_pol

    has_window_cfg = r.explicit("ENTRY_WINDOW_MINUTES") or r.explicit("SCAN_INTERVAL_MINUTES")
    if entry_mode == "exact" and has_window_cfg:
        r.no_effect(
            ["ENTRY_WINDOW_MINUTES", "SCAN_INTERVAL_MINUTES", "CONDITION_POLICY"],
            "no effect when ENTRY_MODE='exact'",
        )
    elif entry_mode == "window" or has_window_cfg:
        entry_mode = "window"
        if condition_policy is None:
            condition_policy = "first_match"
        if r.explicit("ENTRY_WINDOW_MINUTES"):
            max_dur = (16 * 60) - SESSION_FIRST_MIN  # 09:31 -> 16:00 EST = 389 min
            wm = r.number(
                "ENTRY_WINDOW_MINUTES",
                r.p["ENTRY_WINDOW_MINUTES"],
                lo=1,
                hi=max_dur,
                integer=True,
                what="a whole number of minutes from 1 to %d" % max_dur,
            )
            if wm is not None and start is not None:
                window_minutes = int(wm)
                derived_end = start + window_minutes
                if derived_end > 16 * 60:
                    r.fatal.append(
                        "ENTRY_TIME_START=%s + ENTRY_WINDOW_MINUTES=%d ends at %s, after 16:00 EST."
                        % (format_clock(start), window_minutes, format_clock(derived_end))
                    )
                elif r.explicit("ENTRY_TIME_END") and end is not None and end != derived_end:
                    r.fatal.append(
                        "ENTRY_TIME_END=%s conflicts with ENTRY_TIME_START=%s + ENTRY_WINDOW_MINUTES=%d (%s)."
                        % (format_clock(end), format_clock(start), window_minutes, format_clock(derived_end))
                    )
                else:
                    end = min(derived_end, SESSION_LAST_MIN)
        elif start is not None and end is not None and end > start:
            window_minutes = end - start

        if r.explicit("SCAN_INTERVAL_MINUTES"):
            si = r.number(
                "SCAN_INTERVAL_MINUTES",
                r.p["SCAN_INTERVAL_MINUTES"],
                lo=1,
                hi=60,
                integer=True,
                what="a whole number of minutes from 1 to 60",
            )
            if si is not None:
                scan_interval_minutes = int(si)
                if start is not None and end is not None and end > start:
                    dur = end - start
                    if scan_interval_minutes > dur:
                        r.fatal.append(
                            "SCAN_INTERVAL_MINUTES=%d is larger than the entry window duration (%d min, %s-%s)."
                            % (scan_interval_minutes, dur, format_clock(start), format_clock(end))
                        )
                    elif dur % scan_interval_minutes != 0:
                        r.dead.append(
                            "Entry window duration (%d min) is not evenly divisible by SCAN_INTERVAL_MINUTES=%d; "
                            "the last scan runs before %s."
                            % (dur, scan_interval_minutes, format_clock(end))
                        )
        else:
            scan_interval_minutes = 1

    if start is not None and end is not None and start >= end:
        r.fatal.append("ENTRY_TIME_START=%s must be before ENTRY_TIME_END=%s (the end is exclusive)."
                       % (format_clock(start), format_clock(end)))
    days_raw = r.p.get("DAYS_OF_WEEK", "MTWRF")
    days, why = days_of_week_report(days_raw)
    if days is None:
        r.fatal.append("DAYS_OF_WEEK=%r: %s. Use day names ([\"Monday\", \"Thursday\"], \"MON,THU\") "
                       "or WhisperTrades letters (\"MTWRF\", R = Thursday)." % (days_raw, why))
    elif not days or any(d >= 5 for d in days):
        r.fatal.append("DAYS_OF_WEEK=%r: SPX trades Monday to Friday only." % (days_raw,))

    # --- parameters of other entry models -------------------------------------
    # (a switch left off, e.g. a seeded ORB_DEBUG_LOG=false, is harmless anywhere)
    foreign = sorted(n for n in MODEL_SPECIFIC_PARAMS
                     if n not in model.params and r.explicit(n) and r.p[n] is not False)
    if foreign:
        r.no_effect(foreign, "no effect on the %s entry model" % model.key)

    # EXIT_TIME (an exit setting) also ends the entry window: a position opened at
    # or after it would be closed on its first tick.
    # (an unreadable EXIT_TIME is reported by the exit analysis, engine_parts._analyse_exits)
    exit_at = parse_clock_time(r.p["EXIT_TIME"]) if r.explicit("EXIT_TIME") else None
    if exit_at is not None and exit_at > SESSION_FIRST_MIN and start is not None and end is not None \
            and start < end:
        if start >= exit_at:
            r.fatal.append("ENTRY_TIME_START=%s is at or after EXIT_TIME=%s: every position would be closed "
                           "as it opens. Start the entry window earlier or move EXIT_TIME later."
                           % (format_clock(start), format_clock(exit_at)))
        elif end > exit_at:
            if r.explicit("ENTRY_TIME_END"):
                r.dead.append("ENTRY_TIME_END=%s has no effect after EXIT_TIME=%s: entries stop at %s (a "
                              "position opened later would be closed at once)."
                              % (format_clock(end), format_clock(exit_at), format_clock(exit_at)))
            end = exit_at

    structures: tuple[str, ...] = (structure,) if structure else ()
    plan = EntryPlan(
        model=model.key,
        window=(start or SESSION_FIRST_MIN, end or 959),
        weekdays=tuple(days or ()),
        structures=structures,
        entry_mode=entry_mode,
        window_minutes=window_minutes,
        scan_interval_minutes=scan_interval_minutes,
        condition_policy=condition_policy,
    )

    if model.key in ("orb", "orb_fade"):
        _analyse_orb(r, plan, model.key, structure)
    elif model.key == "orb_dual_side":
        _analyse_dual(r, plan, structure)
    if model.key != "orb_dual_side":
        _analyse_positions(r)
    plan.debug = bool(plan.orb or plan.dual) and r.flag("ORB_DEBUG_LOG")
    _analyse_filters(r, plan)
    _analyse_market_data(r, plan)
    _analyse_default_gate(r, model)
    _analyse_calendar(r)

    if model.needs_gate and not r.fatal and not _own_gate_active(model.key, plan):
        # (a definition that sets none of the gate settings gets the model's
        # default gate, so this is one that switched its gates off)
        r.fatal.append(
            "Entry model %s needs an active %s; as written (%s) it would enter like the fixed-time "
            "model. Turn one on, or use signal_type time." % (
                model.key,
                "EMA / SMA / RSI filter, daily SMA (DAILY_SMA_DAYS), daily RSI (DAILY_RSI_PERIOD) or EMA "
                "crossover (EMA_CROSS_FAST)"
                if model.key == "trend"
                else "VIX gate (VIX_MIN / VIX_MAX, VIX_LEVEL_GATE, VOL_MOVE_PCT, VIX_MOVE_GATE, IV_MIN / "
                     "IV_MAX or IV_RANK_MIN / IV_RANK_MAX)",
                ", ".join("%s=%r" % (n, r.p[n]) for n in model.gate_params if r.explicit(n)) or "no gate set"))
    if r.fatal:
        return None, r.fatal, r.dead
    return plan, r.fatal, r.dead


def _analyse_positions(r: _Reader) -> None:
    """MINUTES_BETWEEN_POSITIONS spaces sequential positions; with one a day it changes nothing.

    (The value checks of MAX_DAILY_TRADES / MINUTES_BETWEEN_POSITIONS are the
    generator's; an unreadable value is left to them.)
    """
    try:
        slots = float(r.p.get("MAX_DAILY_TRADES", 1))
        gap = float(r.p.get("MINUTES_BETWEEN_POSITIONS", 0) or 0)
    except (TypeError, ValueError):
        return
    if slots == 1 and gap > 0:
        r.dead.append("MINUTES_BETWEEN_POSITIONS=%g has no effect with MAX_DAILY_TRADES=1: it is the wait "
                      "between one position finishing and the next opening, and only one position opens "
                      "per day. Raise MAX_DAILY_TRADES to re-enter, or remove it." % gap)


def _analyse_default_gate(r: _Reader, model: EntryModel) -> None:
    """A default-gate setting written next to another active gate keeps the default gate on: say so.

    (:func:`backend.signals.entrymodels.drops_default_gate`: writing any of
    the default gate's settings keeps the rest of it, so EMA_LENGTH on an
    SMA-only trend definition -- a sweep axis, say -- adds the default EMA
    gate.) The definition stays valid; the heads-up names the switch that
    decides.
    """
    switch = model.gate_switch
    if not switch or r.explicit(switch):
        return
    written = [n for n in model.gate_defaults if n != switch and r.explicit(n)]
    others = [n for n in model.gate_params if n not in model.gate_defaults and r.explicit(n) and r.flag(n)]
    if not (written and others):
        return
    default_gate = ", ".join("%s=%s" % (n, model.defaults[n]) for n in model.gate_defaults
                             if n in model.defaults and not r.explicit(n))
    r.dead.append(
        "%s keeps the %s model's default %s gate on next to %s (%s is not written, so %s applies): entries "
        "need both. Write %s=true to keep it, or %s=false to trade %s alone."
        % (", ".join("%s=%r" % (n, r.p[n]) for n in written), model.key, switch.split("_")[0], ", ".join(others),
           switch, default_gate or "%s=true" % switch, switch, switch, ", ".join(others)))


def _own_gate_active(model: str, plan: EntryPlan) -> bool:
    """The filter a gate-defined model (trend, iv) is named after is on."""
    if model == "trend":
        return bool(plan.averages or plan.rsi or plan.daily_sma or plan.daily_rsi or plan.ema_cross)
    if model == "iv":
        return plan.iv_level is not None or plan.iv_rank is not None or any(
            v is not None for v in (plan.vix_min, plan.vix_max, plan.vix_level,
                                    plan.vol_move_pct, plan.vix_move_points))
    return True


def _first_signal(range_end: int, size: int, confirm: int, first_close: int = 0) -> int:
    """Minute of the earliest possible signal: the confirm-th close of candles after the range."""
    first_start = max(range_end, first_close - size)
    first_bucket_start = -(-first_start // size) * size  # first candle starting at/after it
    return first_bucket_start + size * confirm


def _pair(r: _Reader, primary: str, alias: str, read) -> Any:
    """One setting with two names: both set and different is fatal; returns the one in effect."""
    a, b = read(primary), read(alias) if r.explicit(alias) else None
    if r.explicit(primary) and r.explicit(alias) and a is not None and b is not None and a != b:
        r.fatal.append("%s and %s are the same setting and disagree (%r vs %r): set only one."
                       % (primary, alias, r.p[primary], r.p[alias]))
    return b if r.explicit(alias) and not r.explicit(primary) else a


def _analyse_orb(r: _Reader, plan: EntryPlan, model: str, structure: Optional[str]) -> None:
    fade = model == "orb_fade"
    if not r.flag("ORB_ENABLED", True):
        r.dead.append("ORB_ENABLED=false: the %s model then has no opening-range signal and enters "
                      "like the fixed-time model." % model)
        others = [n for n in ENTRY_MODELS[model].params if n != "ORB_ENABLED"]
        r.no_effect(others, "no effect while ORB_ENABLED is false")
        return
    start = _pair(r, "ORB_FIRST_BAR", "ORB_TIME_START", r.time)
    end = _pair(r, "ORB_RANGE_END", "ORB_TIME_END", r.time)
    if start is not None and end is not None and start >= end:
        r.fatal.append("The opening range is empty: its start %s must be before its end %s."
                       % (format_clock(start), format_clock(end)))
    size = r.number("ORB_CANDLE_MINUTES", lo=1, hi=30, integer=True, what="a whole number of minutes from 1 to 30")
    confirm = r.number("ORB_CONFIRMATION_CANDLES", lo=1, hi=10, integer=True,
                       what="a whole number of candles from 1 to 10")
    if fade:
        k = r.number("ORB_FADE_PCT", lo=0, what="a percent > 0 (0.4 = 0.4%)")
        if k is not None and k <= 0:
            r.fatal.append("ORB_FADE_PCT must be > 0 (the extension beyond the range that is faded).")
        cutoff = r.time("ORB_FADE_BEFORE")
        if cutoff is None and not r.fatal:
            r.fatal.append("ORB_FADE_BEFORE is required for orb_fade (fades open only before it).")
    else:
        k = _pair(r, "ORB_PADDING_PCT", "ORB_HIGH_PCT",
                  lambda n: r.number(n, r.raw(n), lo=0, what="a percent >= 0 (0.1 = 0.1%)"))
        cutoff = None
    if None in (start, end, size, confirm, k):
        return
    size_i, confirm_i = int(size), int(confirm)
    frac = percent_to_fraction(k or 0.0)

    sides = orb_sides_for(model, structure) if structure else ("up", "down")
    direction = r.val("ORB_DIRECTION")
    if isinstance(direction, str) and direction.strip():
        wanted = {"UP": ("up",), "DOWN": ("down",), "BOTH": ("up", "down")}.get(direction.strip().upper())
        if wanted is None:
            r.fatal.append("ORB_DIRECTION=%r must be UP, DOWN or BOTH." % (direction,))
        elif structure:
            bias = STRUCTURES[structure].bias
            lost = [s for s in wanted if s not in sides]
            if lost and len(lost) == len(wanted):
                r.fatal.append(_direction_message(model, structure, bias, direction.strip().upper(), sides))
            elif lost:
                r.dead.append(
                    "ORB_DIRECTION=BOTH with %s structure %s: only %s %s are traded (the other "
                    "direction would %s)." % (bias, structure, "/".join(sides),
                                              "fades" if fade else "breakouts",
                                              "fade into the structure's losing side" if fade
                                              else "open the structure against the break"))
            else:
                sides = wanted
        else:
            sides = wanted

    window_end = plan.window[1]
    last = min(window_end, cutoff) if cutoff is not None else window_end
    first = _first_signal(end, size_i, confirm_i)
    if fade and cutoff is not None and cutoff <= end:
        r.fatal.append("ORB_FADE_BEFORE=%s must be after the range end %s: fades open only once "
                       "the range is complete." % (format_clock(cutoff), format_clock(end)))
    elif first >= last:
        r.fatal.append(
            "This definition can never enter: the first %s signal is possible at %s (range end %s + "
            "%d x %d-minute candle%s) but entries stop at %s. Move ENTRY_TIME_END%s later or the range "
            "end earlier." % ("fade" if fade else "breakout", format_clock(first), format_clock(end),
                              confirm_i, size_i, "s" if confirm_i > 1 else "", format_clock(last),
                              " / ORB_FADE_BEFORE" if fade else ""))
    plan.orb = OrbSignal(start=start, end=end, size=size_i, confirm=confirm_i,
                         up_k=1.0 + frac, dn_k=1.0 - frac, sides=tuple(sides), fade=fade, cutoff=cutoff)


def _direction_message(model: str, structure: str, bias: str, direction: str, sides: tuple[str, ...]) -> str:
    if model == "orb_fade":
        return ("ORB_DIRECTION=%s contradicts STRUCTURE %s (%s): fading an %s extension bets on a "
                "move back %s. Use ORB_DIRECTION=%s, or a %s structure."
                % (direction, structure, bias, direction.lower(),
                   "down" if direction == "UP" else "up", "/".join(s.upper() for s in sides),
                   "bearish (ccs, put_debit_spread)" if direction == "UP" else "bullish (pcs, call_debit_spread)"))
    return ("ORB_DIRECTION=%s contradicts STRUCTURE %s (%s): a %s would be traded with a structure "
            "that loses when the move continues. Use ORB_DIRECTION=%s, or a %s structure; to sell into "
            "the break (bet on it reversing), use signal_type orb_fade with ORB_FADE_PCT."
            % (direction, structure, bias, "breakout above the range" if direction == "UP"
               else "breakdown below the range", "/".join(s.upper() for s in sides),
               "bullish (pcs, call_debit_spread)" if direction == "UP" else "bearish (ccs, put_debit_spread)"))


def _analyse_dual(r: _Reader, plan: EntryPlan, structure: Optional[str]) -> None:
    sides: list[DualSide] = []
    enabled = [name for name in ("lower", "upper") if r.flag("ENABLE_%s" % name.upper())]
    if not enabled:
        r.fatal.append("orb_dual_side needs ENABLE_LOWER and/or ENABLE_UPPER = true (no side is traded).")
    r.no_effect(["MAX_DAILY_TRADES", "MINUTES_BETWEEN_POSITIONS"],
                "no effect on orb_dual_side: each trigger opens one position (MAX_LOWER_TRIGGERS, "
                "MAX_UPPER_TRIGGERS, MAX_VALID_TRIGGERS cap them)")
    effects = set()
    for name in ("lower", "upper"):
        prefix = name.upper()
        names = ["%s_%s" % (prefix, s) for s in ("RANGE_END", "FIRST_BAR", "CANDLE_CLOSE", "PADDING_PCT",
                                                 "CONFIRMATION_CANDLES", "STRUCTURE")] + ["MAX_%s_TRIGGERS" % prefix]
        if name not in enabled:
            r.no_effect(names, "no effect: ENABLE_%s is false" % prefix)
            continue
        end = r.time("%s_RANGE_END" % prefix)
        if end is None and not any(n.startswith("%s_RANGE_END" % prefix) for n in r.fatal):
            r.fatal.append("%s_RANGE_END is required when ENABLE_%s is true." % (prefix, prefix))
        if end is not None and end <= DUAL_RANGE_START:
            r.fatal.append("%s_RANGE_END=%s leaves an empty range (it starts at 09:31)."
                           % (prefix, format_clock(end)))
            end = None
        first_bar = r.time("%s_FIRST_BAR" % prefix)
        if first_bar is not None and end is not None and first_bar <= end:
            # The known-good platform example evaluates candles from FIRST_BAR on;
            # a candle closing inside the range can never be beyond it, so an
            # earlier FIRST_BAR changes nothing.
            r.dead.append(
                "%s_FIRST_BAR=%s has no effect: it is not after %s_RANGE_END=%s, and candles are "
                "judged only once the range is complete (the range itself always starts at 09:31)."
                % (prefix, format_clock(first_bar), prefix, format_clock(end)))
            first_bar = None
        size = r.number("%s_CANDLE_CLOSE" % prefix, lo=1, hi=30, integer=True,
                        what="a whole number of candle minutes from 1 to 30")
        confirm = r.number("%s_CONFIRMATION_CANDLES" % prefix, lo=1, hi=10, integer=True,
                           what="a whole number of candles from 1 to 10")
        pad = r.number("%s_PADDING_PCT" % prefix, lo=0, what="a percent >= 0 (0.1 = 0.1%)")
        cap = r.number("MAX_%s_TRIGGERS" % prefix, lo=0, hi=MAX_POSITIONS, integer=True,
                       what="a whole number from 0 (unlimited, i.e. %d) to %d" % (MAX_POSITIONS, MAX_POSITIONS))
        side_raw = r.raw("%s_STRUCTURE" % prefix)
        side_structure = canonical_structure(side_raw) if side_raw is not None else structure
        if side_raw is not None and side_structure is None:
            r.fatal.append("%s_STRUCTURE=%r is not a structure." % (prefix, side_raw))
        if side_structure is not None:
            effects.add(STRUCTURES[side_structure].effect)
            if not dual_side_allows(name, side_structure):
                # Each side's structure is the definition's choice (the
                # known-good platform example builds pcs, ccs or ic on either
                # side; the specification's starter strategy sells a put credit
                # spread on the breakout and the breakdown): a structure
                # against the break is traded as a counter-trend entry, and said so.
                r.dead.append(
                    "%s side: %s structure %s is opened on a %s, against the break (counter-trend: it "
                    "profits only if the move reverses). The trend-following pairing is "
                    "LOWER_STRUCTURE=ccs, UPPER_STRUCTURE=pcs." % (
                        prefix.capitalize(), STRUCTURES[side_structure].bias, side_structure,
                        "breakdown below the range low" if name == "lower" else "breakout above the range high"))
        if None in (end, size, confirm, pad, cap) or side_structure is None:
            continue
        size_i, confirm_i = int(size), int(confirm)
        first_close = first_bar if first_bar is not None else end
        first = _first_signal(end, size_i, confirm_i, first_close)
        if first >= plan.window[1]:
            r.fatal.append(
                "%s side can never enter: its first trigger is possible at %s but entries stop at "
                "ENTRY_TIME_END=%s." % (prefix.capitalize(), format_clock(first), format_clock(plan.window[1])))
        frac = percent_to_fraction(pad)
        sides.append(DualSide(
            name=name, end=end, first_close=first_close, size=size_i, confirm=confirm_i,
            k=(1.0 - frac) if name == "lower" else (1.0 + frac), structure=side_structure,
            cap=int(cap) or MAX_POSITIONS))
    if len(effects) > 1:
        r.fatal.append("The lower and upper structures must both be credit or both debit structures "
                       "(one exit plan manages every position).")
    valid = r.number("MAX_VALID_TRIGGERS", lo=0, hi=2 * MAX_POSITIONS, integer=True,
                     what="a whole number from 0 (no combined cap) to %d" % (2 * MAX_POSITIONS))
    plan.dual = tuple(sides)
    plan.dual_cap = int(valid or 0)
    if plan.dual_cap and plan.dual_cap >= sum(s.cap for s in sides):
        plan.dual_cap = 0  # never binding
    used = [s.structure for s in sides]
    plan.structures = tuple(dict.fromkeys(([structure] if structure in used else []) + used))
    if structure and used and structure not in used:
        r.dead.append("STRUCTURE=%s has no effect: every enabled side sets its own structure "
                      "(LOWER_STRUCTURE / UPPER_STRUCTURE)." % structure)


def _analyse_calendar(r: _Reader) -> None:
    """Event blackouts (one reader: economic_calendar.blackout_windows) and OUTSIDE_EVENT_CALENDAR."""
    from .economic_calendar import blackout_windows

    windows, opex, fatal, dead = blackout_windows(r.p)
    r.fatal += fatal
    r.dead += dead
    raw = r.p.get("OUTSIDE_EVENT_CALENDAR")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return
    if str(raw).strip().upper() not in ("SKIP_SESSION", "TRADE"):
        r.fatal.append("OUTSIDE_EVENT_CALENDAR=%r must be SKIP_SESSION or TRADE." % (raw,))
        return
    if str(raw).strip().upper() == "TRADE" and not (windows or opex):
        # (SKIP_SESSION is the default behaviour: stating it is harmless)
        r.no_effect(["OUTSIDE_EVENT_CALENDAR"], "no effect without an FOMC / CPI / NFP / OpEx blackout")


def _legacy_move_conflicts(r: _Reader) -> None:
    """Legacy MOVE_FROM_OPEN / _OPEN_PCT / MOVE_FROM_PRIOR_CLOSE left by canonicalise_definition (fatal)."""
    from ..param_catalog import LEGACY_MOVE_BOUNDS, legacy_move_bound

    left = [n for n in LEGACY_MOVE_BOUNDS if r.explicit(n)]
    if "MOVE_FROM_OPEN" in left and "MOVE_FROM_OPEN_PCT" in left:
        a = legacy_move_bound("MOVE_FROM_OPEN", r.p["MOVE_FROM_OPEN"])
        b = legacy_move_bound("MOVE_FROM_OPEN_PCT", r.p["MOVE_FROM_OPEN_PCT"])
        if a is not None and b is not None and a != b:
            r.fatal.append("MOVE_FROM_OPEN=%g and MOVE_FROM_OPEN_PCT=%g are the same filter (signed %% move "
                           "from today's open) and disagree: set only one, or MOVE_FROM_OPEN_MIN / "
                           "MOVE_FROM_OPEN_MAX." % (a[1], b[1]))
            left = [n for n in left if not n.startswith("MOVE_FROM_OPEN")]
    for name in left:
        folded = legacy_move_bound(name, r.p[name])
        lo, hi = LEGACY_MOVE_BOUNDS[name]
        if folded is None:
            r.fatal.append("%s=%r must be a signed percent (legacy form of %s / %s)." % (name, r.p[name], lo, hi))
            continue
        r.fatal.append(
            "%s=%g (legacy: %s=%g) conflicts with %s=%r / %s=%r: set only the %s / %s bounds."
            % (name, folded[1], folded[0], folded[1], lo, r.p.get(lo), hi, r.p.get(hi),
               lo, hi))


def _move_band(r: _Reader, base: str) -> Optional[tuple[Optional[float], Optional[float]]]:
    """``(min, max)`` of a ``<base>_MIN`` / ``<base>_MAX`` signed-percent band, ``None`` when neither is set."""
    lo_name, hi_name = base + "_MIN", base + "_MAX"
    lo = r.number(lo_name, r.raw(lo_name), what="a signed percent (0.5 = 0.5%; empty = off)")
    hi = r.number(hi_name, r.raw(hi_name), what="a signed percent (0.5 = 0.5%; empty = off)")
    if lo is not None and hi is not None and lo > hi + 1e-12:
        r.fatal.append("%s=%g is above %s=%g: no move can pass." % (lo_name, lo, hi_name, hi))
        return None
    if lo is None and hi is None:
        return None
    return lo, hi


def _analyse_filters(r: _Reader, plan: EntryPlan) -> None:
    # --- volatility ------------------------------------------------------------
    vmin = r.number("VIX_MIN", r.raw("VIX_MIN"), lo=0, what="a VIX level >= 0")
    vmax = r.number("VIX_MAX", r.raw("VIX_MAX"), lo=0, what="a VIX level >= 0")
    plan.vix_min = vmin if vmin else None
    plan.vix_max = vmax if vmax is not None and vmax < 100 else None
    if vmax is not None and vmax <= 0:
        r.fatal.append("VIX_MAX=%g can never pass (VIX is always above 0): empty or 100 = off." % vmax)
    if plan.vix_min is not None and plan.vix_max is not None and plan.vix_min >= plan.vix_max:
        r.fatal.append("VIX_MIN=%g must be below VIX_MAX=%g." % (plan.vix_min, plan.vix_max))
    level = r.number("VIX_LEVEL_GATE", r.raw("VIX_LEVEL_GATE"), lo=0, what="a VIX level >= 0")
    plan.vix_level = level if level else None
    vol = r.number("VOL_MOVE_PCT", r.raw("VOL_MOVE_PCT"), lo=0, what="a percent >= 0")
    plan.vol_move_pct = vol if vol else None
    vmove = r.number("VIX_MOVE_GATE", r.raw("VIX_MOVE_GATE"), what="a signed number of VIX points")
    plan.vix_move_points = vmove if vmove else None

    # --- price moves -----------------------------------------------------------
    # WhisperTrades Min / Max % From Open and % From Close (the previous
    # session's close): signed percents, inclusive, None = off, 0 a real
    # bound. canonicalise_definition folds the legacy one-sided names into
    # them; one still present here conflicts with the bounds.
    _legacy_move_conflicts(r)
    plan.move_from_open = _move_band(r, "MOVE_FROM_OPEN")
    plan.move_from_prior_close = _move_band(r, "MOVE_FROM_PRIOR_CLOSE")
    high = r.number("MOVE_FROM_TODAY_HIGH", r.raw("MOVE_FROM_TODAY_HIGH"), what="a percent <= 0")
    if high is not None and high > 0:
        r.fatal.append(
            "MOVE_FROM_TODAY_HIGH=%g asks for SPX %g%% above today's high, which the running high "
            "always includes. Use a negative value for 'under X%% from today's high' (a pullback), or "
            "the orb model (ORB_RANGE_END + ORB_PADDING_PCT) for a break above an opening-range high."
            % (high, high))
    elif high:
        plan.from_today_high = high
    low = r.number("MOVE_FROM_TODAY_LOW", r.raw("MOVE_FROM_TODAY_LOW"), what="a percent >= 0")
    if low is not None and low < 0:
        r.fatal.append(
            "MOVE_FROM_TODAY_LOW=%g asks for SPX %g%% below today's low, which the running low always "
            "includes. Use a positive value for 'over X%% from today's low' (a bounce), or the orb model "
            "for a break below an opening-range low." % (low, -low))
    elif low:
        plan.from_today_low = low

    gate = r.number("GAP_GATE", r.raw("GAP_GATE"), what="a percent")
    gap_dir = str(r.raw("GAP_DIR") or "any").strip().lower()
    if gap_dir not in ("any", "up", "down"):
        r.fatal.append("GAP_DIR=%r must be any, up or down." % (r.raw("GAP_DIR"),))
    elif gate is not None and gate < 0 and gap_dir == "up":
        r.fatal.append("GAP_GATE=%g (a gap down) contradicts GAP_DIR=up." % gate)
    elif gate:
        plan.gap = ("down", -gate) if gate < 0 else (gap_dir, gate)
    elif gap_dir != "any":
        plan.gap = (gap_dir, 0.0)

    # --- moving averages and RSI -------------------------------------------------
    averages = []
    for kind in ("EMA", "SMA"):
        on = r.flag("%s_ENABLED" % kind)
        mode = str(r.val("%s_PRICE_MODE" % kind) or "NONE").strip().upper()
        names = ["%s_LENGTH" % kind, "%s_PRICE_MODE" % kind, "%s_THRESHOLD_PCT" % kind]
        if not on:
            r.no_effect(names, "no effect: %s_ENABLED is false" % kind)
            continue
        if mode == "NONE":
            r.dead.append("%s_ENABLED=true with %s_PRICE_MODE=NONE has no effect: choose a price mode."
                          % (kind, kind))
            continue
        length = r.number("%s_LENGTH" % kind, lo=2, hi=200, integer=True, what="a whole number of minutes from 2 to 200")
        threshold = r.number("%s_THRESHOLD_PCT" % kind, lo=0, what="a percent >= 0")
        short = mode.replace("_" + kind, "").replace(kind + "_", "")
        if short not in ("PRICE_ABOVE", "PRICE_BELOW", "CROSS_UP", "CROSS_DOWN"):
            r.fatal.append("%s_PRICE_MODE=%r is not a price mode." % (kind, mode))
            continue
        if short.startswith("CROSS") and threshold:
            r.no_effect(["%s_THRESHOLD_PCT" % kind], "no effect with a crossover mode (it applies to PRICE_ABOVE/BELOW)")
        if length is not None and threshold is not None:
            averages.append(MovingAverage(kind.lower(), int(length), short, percent_to_fraction(threshold)))
    plan.averages = tuple(averages)
    if r.flag("RSI_ENABLED"):
        mode = str(r.val("RSI_MODE") or "NONE").strip().upper()
        if mode == "NONE":
            r.dead.append("RSI_ENABLED=true with RSI_MODE=NONE has no effect: choose ABOVE_LEVEL or BELOW_LEVEL.")
        elif mode not in ("ABOVE_LEVEL", "BELOW_LEVEL"):
            r.fatal.append("RSI_MODE=%r must be ABOVE_LEVEL or BELOW_LEVEL." % (mode,))
        else:
            length = r.number("RSI_PERIOD", lo=2, hi=200, integer=True, what="a whole number of minutes from 2 to 200")
            lvl = r.number("RSI_LEVEL", lo=0, hi=100, what="an RSI level from 0 to 100")
            if length is not None and lvl is not None:
                plan.rsi = Rsi(int(length), mode, lvl)
    else:
        r.no_effect(["RSI_PERIOD", "RSI_LEVEL", "RSI_MODE"], "no effect: RSI_ENABLED is false")

    # --- premium bounds (checked by the builders) -------------------------------
    pmin = r.number("PREMIUM_MIN", r.raw("PREMIUM_MIN"), lo=0, what="a premium in USD per share >= 0")
    pmax = r.number("PREMIUM_MAX", r.raw("PREMIUM_MAX"), lo=0, what="a premium in USD per share >= 0")
    plan.premium_min = pmin if pmin else None
    plan.premium_max = pmax if pmax else None
    if plan.premium_min is not None and plan.premium_max is not None and plan.premium_min >= plan.premium_max:
        r.fatal.append("PREMIUM_MIN=%g must be below PREMIUM_MAX=%g." % (plan.premium_min, plan.premium_max))


# ---------------------------------------------------------------------------
# Bundled market data and the IV level
# ---------------------------------------------------------------------------

def market_data_problem_text(exc: Exception) -> str:
    """A :class:`~backend.signals.market_data.MarketDataError` as user text (file names, never paths).

    A value the generated-code encoding cannot hold
    (:class:`~backend.signals.market_data.MarketDataEncodingError`) is not a
    read problem: the data is fine and a refresh cannot help, the encoder needs
    a wider format. Anything else is a missing or damaged file.
    """
    import re

    from . import market_data as md

    text = re.sub(r"(?:[A-Za-z]:)?(?:[\\/][^\\/\s:]+)*[\\/]([^\\/\s:]+)", r"\1", str(exc)).strip().rstrip(".")
    if isinstance(exc, md.MarketDataEncodingError):
        return "a bundled value is outside what the generated code's encoding can hold (%s). The backtester's " \
               "encoder needs an update (a wider encoding); refreshing the data does not help." % (
                   exc.user or text)
    return "the backtester's bundled market data could not be read (%s). Restore the bundled market data " \
           "files (backtester update) or refresh them." % text


def market_data_unavailable() -> Optional[str]:
    """``None`` when the bundled market data loads, else the user text of why not."""
    from . import market_data as md

    try:
        md.coverage()
    except md.MarketDataError as exc:
        return market_data_problem_text(exc)
    return None


def bundled_names(plan: EntryPlan) -> list[str]:
    """Catalog parameters of ``plan``'s filters that read bundled market data."""
    out: list[str] = []
    if plan.daily_sma is not None:
        out.append("DAILY_SMA_DAYS")
    if plan.daily_rsi is not None:
        out.append("DAILY_RSI_PERIOD")
    if plan.iv_rank is not None:
        out += [n for n, v in zip(("IV_RANK_MIN", "IV_RANK_MAX"), plan.iv_rank) if v is not None]
    if plan.ema_cross is not None:
        out += ["EMA_CROSS_FAST", "EMA_CROSS_SLOW"]
    return out


def _bundled_subjects(plan: EntryPlan) -> list[str]:
    out = []
    if plan.daily_sma is not None:
        out.append("the daily SMA filter (DAILY_SMA_DAYS)")
    if plan.daily_rsi is not None:
        out.append("the daily RSI filter (DAILY_RSI_PERIOD)")
    if plan.iv_rank is not None:
        out.append("the IV rank filter (%s)" % " / ".join(
            n for n, v in zip(("IV_RANK_MIN", "IV_RANK_MAX"), plan.iv_rank) if v is not None))
    if plan.ema_cross is not None:
        out.append("the EMA crossover (EMA_CROSS_FAST / EMA_CROSS_SLOW)")
    return out


def _enum(r: _Reader, name: str, options: tuple[str, ...]) -> Optional[str]:
    """An enum setting (definition, else catalog default), case-insensitive; fatal when unknown."""
    raw = r.val(name)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    value = str(raw).strip().upper()
    if value not in options:
        r.fatal.append("%s=%r must be %s." % (name, raw, " or ".join(options)))
        return None
    return value


def _is_default(r: _Reader, name: str) -> bool:
    """The definition spells out the catalog default of ``name`` (harmless anywhere)."""
    default = ALL_PARAMS.get(name, {}).get("default")
    value = r.p.get(name)
    if isinstance(default, str) and isinstance(value, str):
        return value.strip().upper() == default.upper()
    try:
        return default is not None and not isinstance(value, bool) and float(value) == float(default)
    except (TypeError, ValueError):
        return False


def _analyse_market_data(r: _Reader, plan: EntryPlan) -> None:
    """Daily SMA, daily RSI, IV rank, IV level, EMA crossover and OUTSIDE_MARKET_DATA."""
    from ..param_catalog import LEGACY_RANK_BOUNDS
    from . import market_data as md

    # --- daily SMA ----------------------------------------------------------------
    if r.explicit("DAILY_SMA_DAYS"):
        days = r.number("DAILY_SMA_DAYS", r.p["DAILY_SMA_DAYS"], lo=2, hi=200, integer=True,
                        what="a whole number of market days from 2 to 200")
        pct = r.number("DAILY_SMA_PCT", r.raw("DAILY_SMA_PCT"), lo=0,
                       what="a percent of the SMA >= 0 (0.5 = 0.5%; empty or 0 = at or beyond it)")
        mode = _enum(r, "DAILY_SMA_MODE", ("ABOVE", "BELOW"))
        if not r.explicit("DAILY_SMA_MODE"):
            r.fatal.append("DAILY_SMA_DAYS=%r needs DAILY_SMA_MODE: ABOVE (SPX above the daily SMA) or BELOW "
                           "(SPX below it)." % (r.p["DAILY_SMA_DAYS"],))
        elif days is not None and mode is not None and (pct is not None or not r.explicit("DAILY_SMA_PCT")):
            plan.daily_sma = DailySma(int(days), mode, pct or 0.0)
    else:
        r.no_effect(["DAILY_SMA_MODE", "DAILY_SMA_PCT"], "no effect without DAILY_SMA_DAYS (the daily SMA "
                                                         "filter is off)")
    _analyse_daily_rsi(r, plan)

    # --- IV rank (VIX proxy) -------------------------------------------------------
    for legacy, target in LEGACY_RANK_BOUNDS.items():
        if r.explicit(legacy):
            # (canonicalise_definition folds an agreeing legacy value)
            r.fatal.append("%s=%r and %s=%r are the same setting (%s is its legacy name) and disagree: set "
                           "only %s." % (target, r.p.get(target), legacy, r.p[legacy], legacy, target))
    what = "an IV rank from 0 to 100 (empty = off)"
    lo = r.number("IV_RANK_MIN", r.raw("IV_RANK_MIN"), lo=0, hi=100, what=what)
    hi = r.number("IV_RANK_MAX", r.raw("IV_RANK_MAX"), lo=0, hi=100, what=what)
    if lo is not None and hi is not None and lo > hi + 1e-12:
        r.fatal.append("IV_RANK_MIN=%g is above IV_RANK_MAX=%g: no IV rank can pass." % (lo, hi))
    else:
        if lo is not None and lo <= 0:
            r.no_effect(["IV_RANK_MIN"], "no effect at 0: the IV rank is read on a 0-100 scale, a live VIX below "
                                         "its 252-close low counting as 0, so a minimum of 0 never binds "
                                         "(empty = off)")
            lo = None
        if hi is not None and hi >= 100:
            r.no_effect(["IV_RANK_MAX"], "no effect at 100: the IV rank is read on a 0-100 scale, a live VIX above "
                                         "its 252-close high counting as 100, so a maximum of 100 never binds "
                                         "(empty = off)")
            hi = None
        if lo is not None or hi is not None:
            plan.iv_rank = (lo, hi)

    # --- IV level -------------------------------------------------------------------
    source = _enum(r, "IV_SOURCE", ("VIX", "ATM_0DTE")) or "VIX"
    what = "an annualised IV percent >= 0 (20 = 20%; empty = off)"
    ivlo = r.number("IV_MIN", r.raw("IV_MIN"), lo=0, what=what)
    ivhi = r.number("IV_MAX", r.raw("IV_MAX"), lo=0, what=what)
    if ivhi is not None and ivhi <= 0:
        r.fatal.append("IV_MAX=%g can never pass (the IV is always above 0): empty = off." % ivhi)
        ivhi = None
    if ivlo is not None and ivlo <= 0:
        r.no_effect(["IV_MIN"], "no effect at 0: the IV is always above 0 (empty = off)")
        ivlo = None
    if ivlo is not None and ivhi is not None and ivlo >= ivhi:
        r.fatal.append("IV_MIN=%g must be below IV_MAX=%g." % (ivlo, ivhi))
    elif source == "VIX" and (ivlo is not None or ivhi is not None):
        # IV and VIX are one quantity under the VIX source: one band, the tighter bound of each side
        why = "no effect: %s=%g is tighter, and with IV_SOURCE=VIX both compare the live VIX"
        if ivhi is not None and plan.vix_max is not None:
            if ivhi >= plan.vix_max:
                r.no_effect(["IV_MAX"], why % ("VIX_MAX", plan.vix_max))
                ivhi = None
            else:
                r.no_effect(["VIX_MAX"], why % ("IV_MAX", ivhi))
                plan.vix_max = None
        if ivlo is not None and plan.vix_min is not None:
            if ivlo <= plan.vix_min:
                r.no_effect(["IV_MIN"], why % ("VIX_MIN", plan.vix_min))
                ivlo = None
            else:
                r.no_effect(["VIX_MIN"], why % ("IV_MIN", ivlo))
                plan.vix_min = None
        low = max([v for v in (ivlo, plan.vix_min) if v is not None], default=None)
        high = min([v for v in (ivhi, plan.vix_max) if v is not None], default=None)
        if low is not None and high is not None and low >= high:
            r.fatal.append("The VIX band from %s to %s is empty (IV_MIN / IV_MAX and VIX_MIN / VIX_MAX all compare "
                           "the live VIX with IV_SOURCE=VIX): no session can pass." % (_g(low), _g(high)))
    if ivlo is not None or ivhi is not None:
        plan.iv_level = IvLevel(ivlo, ivhi, source)
    elif r.explicit("IV_SOURCE") and not _is_default(r, "IV_SOURCE"):
        r.no_effect(["IV_SOURCE"], "no effect without IV_MIN / IV_MAX")

    # --- EMA crossover ----------------------------------------------------------------
    if r.explicit("EMA_CROSS_FAST") or r.explicit("EMA_CROSS_SLOW"):
        fast = r.number("EMA_CROSS_FAST", r.p.get("EMA_CROSS_FAST"), lo=md.EMA_FAST_PERIODS[0],
                        hi=md.EMA_FAST_PERIODS[-1], integer=True,
                        what="a whole number of 5-minute bars: %s" % _periods(md.EMA_FAST_PERIODS))
        slow = r.number("EMA_CROSS_SLOW", r.p.get("EMA_CROSS_SLOW"), lo=md.EMA_SLOW_PERIODS[0],
                        hi=md.EMA_SLOW_PERIODS[-1], integer=True,
                        what="a whole number of 5-minute bars: %s" % _periods(md.EMA_SLOW_PERIODS))
        pct = r.number("EMA_CROSS_THRESHOLD_PCT", lo=0, what="a percent >= 0 (0.05 = 0.05%; 0 = any crossover)")
        direction = _enum(r, "EMA_CROSS_DIRECTION", ("EITHER", "ABOVE", "BELOW")) or "EITHER"
        start, end = plan.window
        first_close = max(-(-start // EMA_BAR_MINUTES) * EMA_BAR_MINUTES, EMA_FIRST_BAR_CLOSE)
        if not (r.explicit("EMA_CROSS_FAST") and r.explicit("EMA_CROSS_SLOW")):
            r.fatal.append("The EMA crossover needs both periods, EMA_CROSS_FAST and EMA_CROSS_SLOW (only %s "
                           "is set)." % ("EMA_CROSS_FAST" if r.explicit("EMA_CROSS_FAST") else "EMA_CROSS_SLOW"))
        elif fast is not None and slow is not None:
            if fast >= slow:
                r.fatal.append("EMA_CROSS_FAST=%d must be below EMA_CROSS_SLOW=%d (the fast EMA has the shorter "
                               "period)." % (fast, slow))
            elif int(fast) not in md.EMA_FAST_PERIODS or int(slow) not in md.EMA_SLOW_PERIODS:
                r.fatal.append(
                    "EMA_CROSS_FAST=%d / EMA_CROSS_SLOW=%d: the bundled EMA seeds have fast periods %s and slow "
                    "periods %s (5-minute bars); choose one of each." % (
                        fast, slow, _periods(md.EMA_FAST_PERIODS), _periods(md.EMA_SLOW_PERIODS)))
            elif first_close >= end:
                r.fatal.append("The entry window %s-%s holds no 5-minute bar close (bars close at 09:35, 09:40 "
                               "...): the EMA crossover could never enter." % plan.window_text)
            elif pct is not None:
                plan.ema_cross = EmaCross(int(fast), int(slow), pct, direction)
    else:
        written = [n for n in ("EMA_CROSS_THRESHOLD_PCT", "EMA_CROSS_DIRECTION")
                   if r.explicit(n) and not _is_default(r, n)]
        r.no_effect(written, "no effect without EMA_CROSS_FAST / EMA_CROSS_SLOW (the EMA crossover is off)")

    # --- coverage guard -----------------------------------------------------------------
    policy = _enum(r, "OUTSIDE_MARKET_DATA", ("SKIP_SESSION", "TRADE")) or "SKIP_SESSION"
    plan.market_policy = policy
    if not plan.bundled:
        if policy == "TRADE" and r.explicit("OUTSIDE_MARKET_DATA"):
            r.no_effect(["OUTSIDE_MARKET_DATA"], "no effect without a filter that reads bundled market data "
                                                 "(DAILY_SMA_DAYS, DAILY_RSI_PERIOD, IV_RANK_MIN / IV_RANK_MAX, "
                                                 "EMA_CROSS_FAST)")
        return
    subjects = _bundled_subjects(plan)
    joined = subjects[0] if len(subjects) == 1 else ", ".join(subjects[:-1]) + " and " + subjects[-1]
    joined = joined[:1].upper() + joined[1:]
    # the bundled files must load (a checkout without them, a damaged file)
    problem = market_data_unavailable()
    if problem is not None:
        r.fatal.append("%s cannot run: %s" % (joined, problem))


def _analyse_daily_rsi(r: _Reader, plan: EntryPlan) -> None:
    """DAILY_RSI_PERIOD / _LEVEL / _MODE (the rules of the daily SMA: the period turns it on)."""
    from . import market_data as md

    if not r.explicit("DAILY_RSI_PERIOD"):
        r.no_effect(["DAILY_RSI_LEVEL", "DAILY_RSI_MODE"], "no effect without DAILY_RSI_PERIOD (the daily RSI "
                                                           "filter is off)")
        return
    raw = r.p["DAILY_RSI_PERIOD"]
    period = r.number("DAILY_RSI_PERIOD", raw, lo=md.RSI_MIN_PERIOD, hi=md.RSI_MAX_PERIOD, integer=True,
                      what="a whole number of market days from %d to %d" % (md.RSI_MIN_PERIOD, md.RSI_MAX_PERIOD))
    level = r.number("DAILY_RSI_LEVEL", r.raw("DAILY_RSI_LEVEL"), lo=0, hi=100, what="an RSI level from 0 to 100")
    mode = _enum(r, "DAILY_RSI_MODE", ("ABOVE", "BELOW"))
    if not r.explicit("DAILY_RSI_MODE"):
        r.fatal.append("DAILY_RSI_PERIOD=%r needs DAILY_RSI_MODE: ABOVE (enter while the daily RSI is at or above "
                       "DAILY_RSI_LEVEL) or BELOW (at or below it)." % (raw,))
    if not r.explicit("DAILY_RSI_LEVEL"):
        r.fatal.append("DAILY_RSI_PERIOD=%r needs DAILY_RSI_LEVEL: the RSI level from 0 to 100 that DAILY_RSI_MODE "
                       "compares with (typically 30, 50 or 70)." % (raw,))
    if period is None or level is None or mode is None:
        return
    if (mode == "ABOVE" and level <= 0) or (mode == "BELOW" and level >= 100):
        # (like an IV rank bound of 0 / 100: every session passes, nothing is bundled)
        r.no_effect(["DAILY_RSI_LEVEL"], "no effect at %g with DAILY_RSI_MODE=%s: the daily RSI is never %s %g, so "
                                         "every session passes (empty DAILY_RSI_PERIOD = off)"
                    % (level, mode, "below" if mode == "ABOVE" else "above", level))
        return
    if (mode == "ABOVE" and level >= 100) or (mode == "BELOW" and level <= 0):
        r.fatal.append(
            "DAILY_RSI_LEVEL=%g with DAILY_RSI_MODE=%s can never pass: the daily RSI is %g only while no close in "
            "its averages has %s, and Wilder's averages keep every earlier %s." % (
                level, mode, level, "fallen" if mode == "ABOVE" else "risen", "fall" if mode == "ABOVE" else "rise"))
        return
    plan.daily_rsi = DailyRsi(int(period), mode, level)


def _level_text(value: float) -> str:
    """A level as written in comments and logs: exact (shortest repr), without a trailing ``.0``."""
    text = repr(float(value))
    return text[:-2] if text.endswith(".0") else text


def daily_rsi_passes(rsi: float, level: float, mode: str) -> bool:
    """The daily RSI filter's rule (inclusive): ABOVE ``rsi >= level``, BELOW ``rsi <= level``."""
    return rsi >= level if mode == "ABOVE" else rsi <= level


def daily_rsi_decisions(plan_rsi: DailyRsi, first: str, last: str) -> dict[str, bool]:
    """``{weekday: enter?}`` from ``first`` to ``last`` for a daily RSI filter (the bundled bits).

    A holiday reads the next market day's RSI (the same completed closes).
    """
    from . import market_data as md

    rsi = md.weekday_values(md.rsi_series(plan_rsi.period), first, last)
    return {d: daily_rsi_passes(v, plan_rsi.level, plan_rsi.mode) for d, v in rsi.items()}


def _g(value: float) -> str:
    return "%g" % value


def _periods(values) -> str:
    """``10, 15, 20, 25 or 30``; a long even-stepped list as ``40 to 100 in steps of 5``."""
    values = [int(v) for v in values]
    if len(values) > 5 and all(b - a == values[1] - values[0] for a, b in zip(values, values[1:])):
        return "%d to %d in steps of %d" % (values[0], values[-1], values[1] - values[0])
    return ", ".join(str(v) for v in values[:-1]) + " or %d" % values[-1]


def exit_structures(params: dict[str, Any], structure: Optional[str] = None) -> tuple[str, ...]:
    """The structures one exit plan manages: the books the definition actually trades.

    STRUCTURE (``structure``, else read from ``params``), except on
    orb_dual_side: each enabled side's LOWER_/UPPER_STRUCTURE (else
    STRUCTURE), STRUCTURE first when a side trades it, and a STRUCTURE no
    side trades left out -- the entry plan's ``structures``
    (:func:`_analyse_dual`), which the generator resolves the exits against.
    Read without the rest of the entry analysis, so the exit checks judge the
    traded books also when the entry side has problems. Empty when unknown.
    """
    if structure is None:
        structure = canonical_structure(params.get("STRUCTURE"))
    own = (structure,) if structure else ()
    key = resolve_model_key(params.get("signal_type", params.get("SIGNAL_TYPE")))
    if key != "orb_dual_side" or key not in ENTRY_MODELS:
        return own
    r = _Reader(params, ENTRY_MODELS[key])
    used = []
    for name in ("LOWER", "UPPER"):
        if not r.flag("ENABLE_%s" % name):
            continue
        raw = r.raw("%s_STRUCTURE" % name)
        side = canonical_structure(raw) if raw is not None else structure
        if side is not None:
            used.append(side)
    if not used:
        return own
    return tuple(dict.fromkeys(([structure] if structure in used else []) + used))


def entry_report(params: dict[str, Any]) -> tuple[list[str], list[str]]:
    """``(fatal problems, no-effect warnings)`` of a canonical definition's entry side."""
    structure = canonical_structure(params.get("STRUCTURE"))
    _, fatal, dead = analyse_entry(params, structure)
    return list(dict.fromkeys(fatal)), [m for m in dict.fromkeys(dead) if m not in fatal]


def entry_problems(params: dict[str, Any], include_dead: bool = False) -> list[str]:
    """Fatal entry problems of a canonical definition (``include_dead`` appends the warnings)."""
    fatal, dead = entry_report(params)
    return fatal + (dead if include_dead else [])


# ===========================================================================
# Emission
# ===========================================================================


def _f(value: float) -> str:
    """A float literal (shortest exact form, always with a decimal point or exponent)."""
    return repr(float(value))


def emit_helpers(plan: EntryPlan) -> str:
    """Helper functions the entry code calls (``_min``, ``_candle``, ``_orb_close``, ``_bar``, ``_count``)."""
    out = []
    if plan.needs_min_helper:
        out.append('''\
def _min(ctx):
    # Minute of day (ET).
    now = ctx.now()
    return now.hour * 60 + now.minute''')
    if plan.orb or plan.dual or plan.needs_minute_bars or plan.ema_cross:
        out.append('''\
def _candle(ctx, key, size, first, spx, m):
    # Clock-aligned candles: the close of the one that just ended, if it began at `first` or later.
    b = m // size
    cb = ctx.state["cbucket"]
    cl = ctx.state["clast"]
    prev = cb.get(key)
    close = cl.get(key)
    cb[key] = b
    cl[key] = spx
    ctx.state["cbucket"] = cb
    ctx.state["clast"] = cl
    if prev == None or b == prev or prev * size < first:
        return None
    return close''')
    if plan.orb:
        out.append(_orb_close_block(plan.orb, plan.debug))
    if plan.needs_minute_bars:
        out.append(_bar_block(plan))
    if plan.ema_cross:
        out.append(_xbar_block(plan))
    if plan.iv_level is not None and plan.iv_level.source == "ATM_0DTE":
        out.append(ATM_IV_HELPER)
    if plan.dual:
        out.append('''\
def _count(ctx, side):
    # Positions a dual side opened today (labels side, side_2 ..).
    n = 0
    for t in ctx.trades():
        if t.label == side or t.label.startswith(side + "_"):
            n += 1
    return n''')
    return "\n\n\n".join(out)


def _orb_close_block(orb: OrbSignal, debug: bool = False) -> str:
    what = "extension beyond the broken boundary" if orb.fade else "padding"
    lines = [
        "def _orb_close(ctx, c):",
        "    # A candle close after the opening range: count consecutive closes",
        "    # beyond it (%s included); any other close resets the count." % what,
        "    # The signal holds until the next close.",
        '    hi = ctx.state["orb_high"]',
        '    lo = ctx.state["orb_low"]',
        "    if hi == None or lo == None:",
    ]
    if debug:
        lines.append('        ctx.log("orb_candle", close=c, high=hi, low=lo, signal=None, note="no range")')
    lines += [
        "        return",
        "    up = 0",
        "    dn = 0",
    ]
    keyword = "if"
    if "up" in orb.sides:
        lines += ["    if ctx.cmp(c, hi * %s) > 0:" % _f(orb.up_k),
                  '        up = ctx.state.get("orb_up", 0) + 1']
        keyword = "elif"
    if "down" in orb.sides:
        lines += ["    %s ctx.cmp(c, lo * %s) < 0:" % (keyword, _f(orb.dn_k)),
                  '        dn = ctx.state.get("orb_dn", 0) + 1']
    lines += [
        '    ctx.state["orb_up"] = up',
        '    ctx.state["orb_dn"] = dn',
        "    sig = None",
        "    if up >= %d:" % orb.confirm,
        '        sig = "up"',
        "    elif dn >= %d:" % orb.confirm,
        '        sig = "down"',
        '    ctx.state["orb_sig"] = sig',
    ]
    if debug:
        lines += [
            '    ctx.log("orb_candle", close=c, high=hi, low=lo, up_level=hi * %s, down_level=lo * %s,'
            % (_f(orb.up_k), _f(orb.dn_k)),
            "            up_count=up, down_count=dn, signal=sig)",
        ]
    return "\n".join(lines)


#: The most Newton steps ``_atm_iv`` takes. On tick-rounded ATM quotes it converged in at most 8
#: (60,000 random cases, 09:31-15:59, IV 5-300 %); a solve not converged by the cap gives no IV.
ATM_IV_MAX_STEPS = 20

#: IV_SOURCE ATM_0DTE: the live 0DTE ATM implied volatility on WhisperTrades' convention
#: (annualised %). The emitted code carries few comments (each IV strategy carries the helper);
#: what it does:
#:
#: * No chain, no IV: ``ctx.option_chain() == None`` first (documented "None when the tick has no
#:   chain data"; the check every builder makes before it reads the chain, these strategies' own
#:   builders included), then the ATM strike and quotes. The chain is checked on every read until
#:   the session's first tick with one (``ctx.state["iv_chain"]``, reset each session), not after:
#:   it is a list of the whole chain, and a strategy whose IV stays outside its band would build it
#:   on every tick of the window (the platform's cost of that is unknown; the harness' is about
#:   20 ms a call). From then on a missing strike or quote is still no IV (documented ``None``).
#: * The Black-Scholes volatility of the ATM straddle mid (call + put at ``ctx.atm_strike()``) with
#:   the real SPX ``s`` and strike ``k`` (so a strike off spot has its intrinsic value priced), no
#:   rate or dividend, and the actual time to the close in calendar years: the seconds from
#:   ``ctx.now()`` to ``ctx.session_close()`` (``ctx.minutes_to_close()`` when the close has no
#:   ``.hour``) / (365 x 86400).
#: * There is no math module: ``_iv_exp(y)`` is exp(y) for -25 <= y <= 0, the degree-10 Taylor
#:   series of exp(y / 256) squared 8 times (relative error 3.3e-14); ``_iv_ncdf(x, e)`` is the
#:   normal CDF at x given e = exp(-x * x / 2), Hart's rational form (West 2005; 7.7e-13; 0 / 1
#:   beyond |x| = 7.07); ln(s / k) is the atanh series 2u(1 + u^2/3 + u^4/5 + u^6/7 + u^8/9),
#:   u = (s - k) / (s + k); sqrt(minutes) takes 12 Newton steps from 20, then / sqrt(525600).
#: * Newton's method on the straddle price in w = sigma x sqrt(t): d = ln(s / k) / w + w / 2,
#:   price s (2N(d) - 1) - k (2N(d - w) - 1), vega 2 s phi(d) (phi(d - w) = phi(d) s / k, so one
#:   exp a step). The start is the larger of the time value's Brenner-Subrahmanyam estimate
#:   (q - |s - k|) / (0.7979 s) and 25 |ln(s / k)| + 0.02, at or above the price curve's inflection
#:   point sqrt(2 |ln(s / k)|). The first step can land below the root (by up to about 1 %), and
#:   the iterates then climb back to it. It stops at a relative change of 1e-10; with no vega
#:   (|d| > 7.07) w doubles or halves.
#: * ``None`` (no entry this tick, never an error): no chain, no SPX or strike, under a minute to
#:   the close, a missing quote or mid, a straddle at or below its intrinsic value |s - k| or at
#:   or above s + k (no volatility prices it), or no convergence within ATM_IV_MAX_STEPS.
ATM_IV_HELPER = '''\
def _iv_exp(y):
    # exp(y), -25 <= y <= 0
    z = y / 256.0
    e = 1.0 + z * (1.0 + z / 2.0 * (1.0 + z / 3.0 * (1.0 + z / 4.0 * (1.0 + z / 5.0 * (1.0 + z / 6.0 * (
        1.0 + z / 7.0 * (1.0 + z / 8.0 * (1.0 + z / 9.0 * (1.0 + z / 10.0)))))))))
    for i in range(8):
        e = e * e
    return e


def _iv_ncdf(x, e):
    # Normal CDF at x, e = exp(-x * x / 2) (Hart, West 2005)
    a = x if x >= 0 else -x
    n = 0.0
    if a <= 7.07:
        t = ((((((0.0352624965998911 * a + 0.700383064443688) * a + 6.37396220353165) * a + 33.912866078383) * a
              + 112.079291497871) * a + 221.213596169931) * a + 220.206867912376)
        b = (((((((0.0883883476483184 * a + 1.75566716318264) * a + 16.064177579207) * a + 86.7807322029461) * a
               + 296.564248779674) * a + 637.333633378831) * a + 793.826512519948) * a + 440.413735824752)
        n = e * t / b
    return 1.0 - n if x > 0 else n


def _atm_iv(ctx):
    # ATM 0DTE Black-Scholes IV, annualised %%, calendar time (None: no entry this tick)
    if not ctx.state["iv_chain"]:
        if ctx.option_chain() == None:
            return None
        ctx.state["iv_chain"] = True
    s = ctx.spx()
    k = ctx.atm_strike()
    if s == None or k == None or ctx.cmp(s, 0.0) <= 0 or ctx.cmp(k, 0.0) <= 0:
        return None
    now = ctx.now()
    cl = ctx.session_close()
    if hasattr(cl, "hour"):
        mins = (cl.hour * 3600 + cl.minute * 60 - now.hour * 3600 - now.minute * 60 - now.second) / 60.0
    else:
        mins = ctx.minutes_to_close()
    if mins == None or mins < 1:
        return None
    c = ctx.option(k, "call")
    p = ctx.option(k, "put")
    if c == None or p == None or c.mid == None or p.mid == None:
        return None
    q = c.mid + p.mid
    a = s - k
    if a < 0:
        a = -a
    if q <= a or q >= s + k:
        return None
    u = (s - k) / (s + k)
    v = u * u
    lg = 2.0 * u * (1.0 + v * (1.0 / 3.0 + v * (0.2 + v * (1.0 / 7.0 + v / 9.0))))
    r = 20.0
    for i in range(12):
        r = (r + mins / r) / 2.0
    r = r / 724.9827584156743
    w = (q - a) / (0.7978845608 * s)
    x = 25.0 * (lg if lg > 0 else -lg) + 0.02
    if w < x:
        w = x
    for i in range(%(steps)d):
        d = lg / w + w / 2.0
        e = 0.0
        if d <= 7.07 and d >= -7.07:
            e = _iv_exp(-d * d / 2.0)
        f = s * (2.0 * _iv_ncdf(d, e) - 1.0) - k * (2.0 * _iv_ncdf(d - w, e * s / k) - 1.0) - q
        if e > 0:
            n = w - f / (0.7978845608 * s * e)
        elif f < 0:
            n = w * 2.0
        else:
            n = w / 2.0
        if n <= 0:
            n = w / 2.0
        g = n - w
        w = n
        if g <= 1e-10 * w and g >= -1e-10 * w:
            return w / r * 100.0
    return None''' % {"steps": ATM_IV_MAX_STEPS}


def _xbar_block(plan: EntryPlan) -> str:
    x = plan.ema_cross
    start, end = plan.window
    want = {"ABOVE": " and ns == 1", "BELOW": " and ns == -1"}.get(x.direction, "")
    return "\n".join([
        "def _xbar(ctx, c, b):",
        "    # EMA crossover: the 5-minute close c of the bar ending at minute b moves EMA(%d) / EMA(%d)"
        % (x.fast, x.slow),
        "    # (continued from the bundled seeds), then the state: +1 / -1 once the fast EMA is more",
        "    # than EMA_CROSS_THRESHOLD_PCT % above / below the slow. A change of state on a bar closing",
        "    # in %s-%s%s arms one entry until the next bar closes (xarm: today's position count)."
        % (format_clock(start), format_clock(end), {"ABOVE": " (upward)", "BELOW": " (downward)"}.get(
            x.direction, "")),
        '    f = ctx.state["xf"]',
        '    w = ctx.state["xs"]',
        "    if f == None or w == None:",
        "        f = c  # no seed (outside the bundled dates): start at the first close",
        "        w = c",
        "    else:",
        "        f = f + %s * (c - f)" % _f(2.0 / (x.fast + 1.0)),
        "        w = w + %s * (c - w)" % _f(2.0 / (x.slow + 1.0)),
        '    ctx.state["xf"] = f',
        '    ctx.state["xs"] = w',
        "    g = (f - w) / w * 100.0",
        '    st = ctx.state["xst"]',
        "    ns = st",
        "    if ctx.cmp(g, EMA_CROSS_THRESHOLD_PCT) > 0:",
        "        ns = 1",
        "    elif ctx.cmp(-g, EMA_CROSS_THRESHOLD_PCT) > 0:",
        "        ns = -1",
        '    ctx.state["xst"] = ns',
        "    a = None",
        "    if ns != st and st != None and b >= %d and b < %d%s:" % (start, end, want),
        "        a = 0",
        "        for t in ctx.trades():",
        "            a += 1",
        '    ctx.state["xarm"] = a',
    ])


def emit_market_data(plan: EntryPlan) -> str:
    """The bundled market data block: coverage, encoded series, decoders and ``_md_load``.

    Needs ``_day_number`` (emitted once by the generator's day block, shared
    with the event bitmap). Raises :class:`ValueError` (a
    ``MarketDataError``) when a series cannot be encoded.
    """
    from . import market_data as md

    first, last = md.coverage()
    days = md.market_days()
    # the stream's last weekday: the day before the last covered session (holidays get the marker)
    from datetime import date as _date, timedelta as _td

    tail = _date.fromisoformat(last) - _td(days=1)
    while tail.weekday() > 4:
        tail -= _td(days=1)
    tail_iso = tail.isoformat()
    parts = [
        "# Bundled market data, sessions _MD_FROM to _MD_TO: values per",
        "# weekday slot from the Monday _MD_BASE, base-91 digits of _A91 (backend.signals.market_data).",
        '_MD_FROM = "%s"' % first,
        '_MD_TO = "%s"' % last,
        md.STARLARK_BASE,
    ]
    load = [
        "def _md_load(ctx):",
        "    # Today's bundled values, read once per session (md_ok False: not bundled; logged once).",
        '    if ctx.state["md_ok"] != None:',
        "        return",
        "    iso = ctx.session_date()",
        '    ctx.state["md_ok"] = False',
        "    if iso != None and len(iso) == 10 and iso >= _MD_FROM and iso <= _MD_TO:",
        "        slot = _md_slot(iso)",
    ]
    checks: list[str] = []
    sets: list[str] = []
    helpers = [md.STARLARK_B91, md.STARLARK_SLOT]
    if plan.daily_sma is not None:
        n = plan.daily_sma.days
        i = days.index(first)
        closes = dict(md.spx_closes())
        stream = md.encode_fixed(closes, first=days[i - n], last=tail_iso, label="SPX close")
        parts += ["# SPX closes (cents - %d)." % md.SPX_OFFSET_CENTS, stream.starlark("_SPX")]
        load.append("        sma = _md_prior_sum(_SPX, _SPX_START, slot, 3, %d, %d)" % (md.SPX_OFFSET_CENTS, n))
        checks.append("sma != None")
        sets.append('            ctx.state["md_sma"] = sma / %s  # the mean of the %d closes before today'
                    % (_f(100.0 * n), n))
        helpers.append(md.STARLARK_PRIOR_SUM)
    if plan.daily_rsi is not None:
        x = plan.daily_rsi
        stream = md.encode_bits(daily_rsi_decisions(x, first, last), first=first, last=last,
                                label="daily RSI(%d) decision" % x.period)
        parts += ["# 1: Wilder RSI(%d) of the closes before the session at or %s %s (bit per weekday slot)."
                  % (x.period, "above" if x.mode == "ABOVE" else "below", _level_text(x.level)),
                  stream.starlark("_DRSI")]
        load.append("        r = _md_bit(_DRSI, _DRSI_START, _DRSI_N, slot)")
        checks.append("r != None")
        sets += ['            ctx.state["md_rsi"] = r == 1',
                 '            ctx.log("daily_rsi", day=iso, rule="RSI(%d) %s %s", passed=r == 1)'
                 % (x.period, ">=" if x.mode == "ABOVE" else "<=", _level_text(x.level))]
    if plan.iv_rank is not None:
        bounds = {d: v for d, v in md.vix_rank_bounds(252).items() if first <= d <= last}
        lo = md.encode_runs({d: v[0] for d, v in bounds.items()}, first=first, last=last, value_width=3,
                            label="VIX 252-day low")
        hi = md.encode_runs({d: v[1] for d, v in bounds.items()}, first=first, last=last, value_width=3,
                            label="VIX 252-day high")
        parts += ["# Lowest / highest VIX close of the 252 market days before each session (cents, runs).",
                  lo.starlark("_VLO"), hi.starlark("_VHI")]
        load += ["        lo = _md_run(_VLO, _VLO_START, slot, 3, 2, 0)",
                 "        hi = _md_run(_VHI, _VHI_START, slot, 3, 2, 0)"]
        checks += ["lo != None", "hi != None", "hi > lo"]
        sets += ['            ctx.state["md_lo"] = lo / 100.0', '            ctx.state["md_hi"] = hi / 100.0']
    if plan.ema_cross is not None:
        x = plan.ema_cross
        seeds = md.ema_seed(x.fast, x.slow)
        seeds = {d: v for d, v in seeds.items() if first <= d <= last}
        fs = md.encode_fixed({d: v[0] for d, v in seeds.items()}, first=first, last=last,
                             label="EMA(%d) seed" % x.fast)
        ss = md.encode_fixed({d: v[1] for d, v in seeds.items()}, first=first, last=last,
                             label="EMA(%d) seed" % x.slow)
        ts = md.encode_runs({d: md.TIER_CODES[v[2]] for d, v in seeds.items()}, first=first, last=last,
                            value_width=1, scale=1, label="EMA seed tier")
        parts += ["# EMA(%d) / EMA(%d) of 5-minute SPX closes at the open of each session (cents - %d), and"
                  % (x.fast, x.slow, md.SPX_OFFSET_CENTS),
                  "# the seed tier (_MD_TIERS index, runs).",
                  fs.starlark("_XF"), ss.starlark("_XS"), ts.starlark("_XT"), md.STARLARK_TIER_NAMES]
        load += ["        f = _md_fixed(_XF, _XF_START, slot, 3, %d)" % md.SPX_OFFSET_CENTS,
                 "        w = _md_fixed(_XS, _XS_START, slot, 3, %d)" % md.SPX_OFFSET_CENTS,
                 "        t = _md_run(_XT, _XT_START, slot, 1, 2, 0)"]
        checks += ["f != None", "w != None", "t != None"]
        sets += ['            ctx.state["xf"] = f / 100.0', '            ctx.state["xs"] = w / 100.0',
                 '            ctx.state["xst"] = 1 if f >= w else -1',
                 '            ctx.log("ema_seed", day=iso, tier=_MD_TIERS[t], fast=f / 100.0, slow=w / 100.0)']
        helpers += [md.STARLARK_FIXED]
    if plan.iv_rank is not None or plan.ema_cross is not None:
        helpers.append(md.STARLARK_RUN)
    if plan.daily_rsi is not None:
        helpers.append(md.STARLARK_BIT)
    load += ["        if %s:" % " and ".join(checks), '            ctx.state["md_ok"] = True'] + sets
    action = "trade" if plan.market_policy == "TRADE" else "skip_session"
    load += [
        '    if not ctx.state["md_ok"]:',
        '        ctx.log("market_data_gap", day=iso, covered_from=_MD_FROM, covered_to=_MD_TO, action="%s")'
        % action,
    ]
    if plan.ema_cross is not None and plan.market_policy == "TRADE":
        load.append('        ctx.log("ema_seed", day=iso, tier="none")')
    return "\n".join(parts) + "\n\n\n" + "\n\n\n".join(helpers + ["\n".join(load)])


def shape_values(plan: EntryPlan) -> dict[str, Any]:
    """Code-shape settings of the entry (the emitted code does not read them back)."""
    out: dict[str, Any] = {}
    if plan.daily_sma is not None:
        out["DAILY_SMA_MODE"] = plan.daily_sma.mode
    if plan.daily_rsi is not None:
        # (the session decisions are bundled: the level and mode are in them)
        out["DAILY_RSI_MODE"] = plan.daily_rsi.mode
        out["DAILY_RSI_LEVEL"] = float(plan.daily_rsi.level)
    if plan.ema_cross is not None:
        out["EMA_CROSS_DIRECTION"] = plan.ema_cross.direction
    if plan.iv_level is not None:
        out["IV_SOURCE"] = plan.iv_level.source
    if plan.bundled:
        out["OUTSIDE_MARKET_DATA"] = plan.market_policy
    if plan.entry_mode is not None:
        out["ENTRY_MODE"] = plan.entry_mode
        if plan.entry_mode == "window":
            if plan.window_minutes is not None:
                out["ENTRY_WINDOW_MINUTES"] = plan.window_minutes
            if plan.condition_policy is not None:
                out["CONDITION_POLICY"] = plan.condition_policy
            if plan.scan_interval_minutes == 1:
                out["SCAN_INTERVAL_MINUTES"] = 1
    return out


def shape_comments(plan: EntryPlan) -> list[str]:
    """Header comments naming the code-shape numbers (periods are literals of the code)."""
    out = []
    if plan.daily_sma is not None:
        out.append("# Daily SMA of the %d completed market-day closes before the session (DAILY_SMA_DAYS)."
                   % plan.daily_sma.days)
    if plan.daily_rsi is not None:
        out.append("# Daily RSI(%d) of the market-day closes before the session (DAILY_RSI_PERIOD), decided in _DRSI."
                   % plan.daily_rsi.period)
    if plan.ema_cross is not None:
        out.append("# EMA crossover of EMA(%d) / EMA(%d), 5-minute bars (EMA_CROSS_FAST / EMA_CROSS_SLOW)."
                   % (plan.ema_cross.fast, plan.ema_cross.slow))
    return out


def _bar_block(plan: EntryPlan) -> str:
    lines = [
        "def _bar(ctx, c):",
        "    # Indicators from each completed 1-minute close.",
        '    pc = ctx.state["bar_prev"]',
    ]
    for ma in plan.averages:
        k, n = ma.kind, ma.length
        if k == "ema":
            lines += [
                "    # EMA(%d) of 1-minute closes, seeded with the mean of the first %d" % (n, n),
                '    n = ctx.state.get("ema_n", 0) + 1',
                '    ctx.state["ema_n"] = n',
                '    pe = ctx.state["ema"]',
                "    e = None",
                "    if n < %d:" % n,
                '        ctx.state["ema_sum"] = ctx.state.get("ema_sum", 0) + c',
                "    elif n == %d:" % n,
                '        e = (ctx.state.get("ema_sum", 0) + c) / %d.0' % n,
                "    else:",
                "        e = pe + %s * (c - pe)" % _f(2.0 / (n + 1.0)),
                '    ctx.state["ema"] = e',
            ]
        else:
            lines += [
                "    # SMA(%d) of the last %d 1-minute closes" % (n, n),
                '    w = ctx.state["sma_w"]',
                "    if w == None:",
                "        w = []",
                "    w = w + [c]",
                "    if len(w) > %d:" % n,
                "        w = w[1:]",
                '    ctx.state["sma_w"] = w',
                '    pe = ctx.state["sma"]',
                "    e = None",
                "    if len(w) == %d:" % n,
                "        tot = 0.0",
                "        for v in w:",
                "            tot += v",
                "        e = tot / %d.0" % n,
                '    ctx.state["sma"] = e',
            ]
        if ma.mode.startswith("CROSS"):
            lines += [
                "    x = None",
                "    if e != None and pe != None and pc != None:",
                "        if pc <= pe and c > e:",
                '            x = "up"',
                "        elif pc >= pe and c < e:",
                '            x = "down"',
                '    ctx.state["%s_x"] = x' % k,
            ]
    if plan.rsi:
        n = plan.rsi.length
        lines += [
            "    # Wilder RSI(%d): mean gain/loss of the first %d changes, then" % (n, n),
            "    # avg = (avg * %d + change) / %d" % (n - 1, n),
            "    if pc != None:",
            "        ch = c - pc",
            "        g = ch if ch > 0 else 0.0",
            "        l = -ch if ch < 0 else 0.0",
            '        n = ctx.state.get("rsi_n", 0) + 1',
            '        ctx.state["rsi_n"] = n',
            "        if n <= %d:" % n,
            '            ag = ctx.state.get("rsi_g", 0) + g / %d.0' % n,
            '            al = ctx.state.get("rsi_l", 0) + l / %d.0' % n,
            "        else:",
            '            ag = (ctx.state.get("rsi_g", 0) * %d.0 + g) / %d.0' % (n - 1, n),
            '            al = (ctx.state.get("rsi_l", 0) * %d.0 + l) / %d.0' % (n - 1, n),
            '        ctx.state["rsi_g"] = ag',
            '        ctx.state["rsi_l"] = al',
            "        if n >= %d:" % n,
            "            if al == 0:",
            '                ctx.state["rsi"] = 100.0 if ag > 0 else 50.0',
            "            else:",
            '                ctx.state["rsi"] = 100.0 - 100.0 / (1.0 + ag / al)',
        ]
    lines.append('    ctx.state["bar_prev"] = c')
    return "\n".join(lines)


def emit_track_lines(plan: EntryPlan) -> list[str]:
    """Body lines of ``_track`` after ``spx`` is known (indented one level)."""
    out: list[str] = []
    if plan.from_today_high is not None or plan.from_today_low is not None:
        out += [
            '    hi = ctx.state["day_high"]',
            '    lo = ctx.state["day_low"]',
            "    if hi == None or spx > hi:",
            '        ctx.state["day_high"] = spx',
            "    if lo == None or spx < lo:",
            '        ctx.state["day_low"] = spx',
        ]
    if plan.orb or plan.dual or plan.needs_minute_bars or plan.ema_cross:
        out.append("    m = _min(ctx)")
    if plan.orb:
        o = plan.orb
        out += [
            "    # opening range %s <= now < %s" % (format_clock(o.start), format_clock(o.end)),
            "    if m >= %d and m < %d:" % (o.start, o.end),
            '        if ctx.state["orb_high"] == None or spx > ctx.state["orb_high"]:',
            '            ctx.state["orb_high"] = spx',
            '        if ctx.state["orb_low"] == None or spx < ctx.state["orb_low"]:',
            '            ctx.state["orb_low"] = spx',
        ]
        if plan.debug:
            out += [
                '    if m >= %d and ctx.state["dbg_range"] == None:  # ORB_DEBUG_LOG' % o.end,
                '        ctx.state["dbg_range"] = True',
                '        ctx.log("orb_range", high=ctx.state["orb_high"], low=ctx.state["orb_low"], spx=spx)',
            ]
        out += [
            "    # %d-minute candles starting at or after %s" % (o.size, format_clock(o.end)),
            '    c = _candle(ctx, "orb", %d, %d, spx, m)' % (o.size, o.end),
            "    if c != None:",
            "        _orb_close(ctx, c)",
        ]
    for s in plan.dual:
        level = "%s_%s" % (s.name, "low" if s.name == "lower" else "high")
        beyond = "<" if s.name == "lower" else ">"
        first = max(s.end, s.first_close - s.size)
        out += [
            "    # %s range: %s from 09:31 until %s" % (s.name, "low" if s.name == "lower" else "high",
                                                       format_clock(s.end)),
            "    if m >= %d and m < %d:" % (DUAL_RANGE_START, s.end),
            '        if ctx.state["%s"] == None or spx %s ctx.state["%s"]:' % (level, beyond, level),
            '            ctx.state["%s"] = spx' % level,
        ]
        if plan.debug:
            out += [
                '    if m >= %d and ctx.state["dbg_%s"] == None:  # ORB_DEBUG_LOG' % (s.end, s.name),
                '        ctx.state["dbg_%s"] = True' % s.name,
                '        ctx.log("orb_range", side="%s", level=ctx.state["%s"], spx=spx)' % (s.name, level),
            ]
        padded = 'ctx.state["%s"]' % level + ("" if s.k == 1.0 else " * %s" % _f(s.k))
        out += [
            "    # %d-min closes from %s: %s beyond the level arm%s a trigger"
            % (s.size, format_clock(_first_signal(s.end, s.size, 1, s.first_close)),
               "one close" if s.confirm == 1 else "%d in a row" % s.confirm, "s" if s.confirm == 1 else ""),
            '    c = _candle(ctx, "%s", %d, %d, spx, m)' % (s.name, s.size, first),
            '    if c != None and ctx.state["%s"] != None:' % level,
            '        if ctx.cmp(c, %s) %s 0:' % (padded, beyond),
            '            n = ctx.state.get("%s_n", 0) + 1' % s.name,
            "        else:",
            "            n = 0",
            '        ctx.state["%s_n"] = n' % s.name,
            "        if n == %d:" % s.confirm,
            '            ctx.state["%s_arm"] = _count(ctx, "%s")' % (s.name, s.name),
            "        elif n == 0:",
            '            ctx.state["%s_arm"] = None' % s.name,
        ]
        if plan.debug:
            out += [
                '        ctx.log("orb_candle", side="%s", close=c, level=ctx.state["%s"], padded=%s,'
                % (s.name, level, padded),
                '                count=n, armed=ctx.state["%s_arm"])' % s.name,
            ]
    if plan.needs_minute_bars:
        out += [
            '    c = _candle(ctx, "m1", 1, 0, spx, m)',
            "    if c != None:",
            "        _bar(ctx, c)",
        ]
    if plan.ema_cross:
        out += [
            "    # 5-minute bars from 09:30: a close is the last SPX before the bar's end",
            '    c = _candle(ctx, "x5", 5, 570, spx, m)',
            "    if c != None:",
            "        _xbar(ctx, c, m // 5 * 5)",
        ]
    return out


def emit_gate_lines(plan: EntryPlan, slots: int = 1) -> list[str]:
    """Entry signal and filter lines for ``on_tick`` (unindented; each failing gate returns).

    ``slots``: the sequential position slots (MAX_DAILY_TRADES; a dual-range plan counts its
    sides' caps instead), for the ATM IV gate, which comes last (``_chain_gate_lines``).
    """
    g: list[str] = []
    if plan.tracks_session:
        start, end = plan.window
        if start > SESSION_FIRST_MIN:
            g += ["if _min(ctx) < %d:  # ENTRY_TIME_START %s" % (start, format_clock(start)), "    return"]
        g += ["if _min(ctx) >= %d:  # ENTRY_TIME_END %s (exclusive)" % (end, format_clock(end)), "    return"]
    if plan.entry_mode == "window" and plan.scan_interval_minutes is not None and plan.scan_interval_minutes > 1:
        start, end = plan.window
        dur = end - start
        g += [
            "# Scan every SCAN_INTERVAL_MINUTES min from %s to %s (%s)"
            % (format_clock(start), format_clock(end), plan.condition_policy or "first_match"),
            "_wm = _min(ctx) - %d" % start,
            "if _wm < 0 or _wm >= %d or _wm %% SCAN_INTERVAL_MINUTES != 0:" % dur,
            "    return",
        ]
    trade_outside = plan.market_policy == "TRADE"
    if plan.bundled and not trade_outside:
        g += ['if not ctx.state["md_ok"]:  # outside the bundled market data (OUTSIDE_MARKET_DATA)', "    return"]
    if plan.daily_rsi is not None:
        x = plan.daily_rsi
        g += ['if ctx.state["md_rsi"] == False:  # daily RSI(%d) not at or %s %s today%s'
              % (x.period, "above" if x.mode == "ABOVE" else "below", _level_text(x.level),
                 " (None: outside the bundled dates)" if trade_outside else ""), "    return"]
    if plan.ema_cross:
        g += ['if ctx.state["xarm"] == None:  # no fresh EMA crossover', "    return",
              "xn = 0", "for t in ctx.trades():", "    xn += 1",
              'if xn != ctx.state["xarm"]:  # it opened one already', "    return"]
    o = plan.orb
    if o:
        g += ['if ctx.state["orb_sig"] == None:', "    return"]
        if o.cutoff is not None:
            g += ["if _min(ctx) >= %d:  # fades only before %s" % (o.cutoff, format_clock(o.cutoff)),
                  "    return"]
    if plan.reads_vix:
        g += ["vix = ctx.vix()", "if vix == None:", "    return"]
        if plan.vix_min is not None:
            g += ["if ctx.cmp(vix, VIX_MIN) < 0:", "    return"]
        if plan.vix_max is not None:
            g += ["if ctx.cmp(vix, VIX_MAX) > 0:", "    return"]
        if plan.vix_level is not None:
            g += ["if ctx.cmp(vix, VIX_LEVEL_GATE) < 0:", "    return"]
        if plan.vol_move_pct is not None or plan.vix_move_points is not None:
            g += ["vo = ctx.vix_open()", "if vo == None or ctx.cmp(vo, 0.0) <= 0:", "    return"]
        if plan.vol_move_pct is not None:
            g += ["vm = (vix - vo) / vo * 100.0", "if vm < 0:", "    vm = -vm",
                  "if ctx.cmp(vm, VOL_MOVE_PCT) < 0:", "    return"]
        if plan.vix_move_points is not None:
            op = "<" if plan.vix_move_points > 0 else ">"
            g += ["if ctx.cmp(vix - vo, VIX_MOVE_GATE) %s 0:" % op, "    return"]
    if plan.iv_level is not None and not plan.gates_read_chain:
        g += _iv_band_lines(plan.iv_level, "vix")
    if plan.iv_rank is not None:
        lo, hi = plan.iv_rank
        g += ['lo = ctx.state["md_lo"]', 'hi = ctx.state["md_hi"]']
        pad = ""
        if trade_outside:
            g += ["if lo != None:  # (None: outside the bundled dates, traded without the IV rank)"]
            pad = "    "
        g += [pad + "ivr = (vix - lo) / (hi - lo) * 100.0  # IV rank, VIX proxy (252 prior closes)"]
        if lo is not None:
            g += [pad + "if ctx.cmp(ivr, IV_RANK_MIN) < 0:", pad + "    return"]
        if hi is not None:
            g += [pad + "if ctx.cmp(ivr, IV_RANK_MAX) > 0:", pad + "    return"]
    if plan.needs_spx:
        g += ["spx = ctx.spx()", "if spx == None:", "    return"]
    sma = plan.daily_sma
    if sma is not None:
        g += ['sma = ctx.state["md_sma"]']
        cond = "ctx.cmp((%s) / sma * 100.0, DAILY_SMA_PCT) < 0" % (
            "spx - sma" if sma.mode == "ABOVE" else "sma - spx")
        g += ["# SPX at least DAILY_SMA_PCT %% %s the %d-day SMA of completed closes"
              % ("above" if sma.mode == "ABOVE" else "below", sma.days)]
        g += ["if %s%s:" % ("sma != None and " if trade_outside else "", cond), "    return"]
    if plan.move_from_open or plan.gap:
        g += ["op = ctx.spx_open()", "if op == None or ctx.cmp(op, 0.0) <= 0:", "    return"]
    if plan.move_from_open:
        g += ["mo = (spx - op) / op * 100.0"]
        g += _band_lines("mo", "MOVE_FROM_OPEN", plan.move_from_open)
    if plan.move_from_prior_close or plan.gap:
        g += ["pc = ctx.prev_spx_close()", "if pc == None or ctx.cmp(pc, 0.0) <= 0:", "    return"]
    if plan.move_from_prior_close:
        g += ["mc = (spx - pc) / pc * 100.0"]
        g += _band_lines("mc", "MOVE_FROM_PRIOR_CLOSE", plan.move_from_prior_close)
    if plan.gap:
        direction, x = plan.gap
        g += ["gap = (op - pc) / pc * 100.0  # opening gap, percent of the previous close"]
        if direction == "up":
            g += ["if ctx.cmp(gap, %s) %s 0:" % (_f(x), "<" if x else "<="), "    return"]
        elif direction == "down":
            g += ["if ctx.cmp(gap, %s) %s 0:" % (_f(-x) if x else "0.0", ">" if x else ">="), "    return"]
        else:
            g += ["if ctx.cmp(gap, %s) < 0 and ctx.cmp(gap, %s) > 0:" % (_f(x), _f(-x)), "    return"]
    if plan.from_today_high is not None:
        g += ['hi = ctx.state["day_high"]', "if hi == None:", "    return",
              "# at least |X|% under the session high",
              "if ctx.cmp((spx - hi) / hi * 100.0, MOVE_FROM_TODAY_HIGH) > 0:", "    return"]
    if plan.from_today_low is not None:
        g += ['lo = ctx.state["day_low"]', "if lo == None:", "    return",
              "# at least X% over the session low",
              "if ctx.cmp((spx - lo) / lo * 100.0, MOVE_FROM_TODAY_LOW) < 0:", "    return"]
    for ma in plan.averages:
        if ma.mode.startswith("CROSS"):
            g += ['if ctx.state["%s_x"] != "%s":' % (ma.kind, "up" if ma.mode == "CROSS_UP" else "down"),
                  "    return"]
        else:
            g += ['%s = ctx.state["%s"]' % (ma.kind, ma.kind), "if %s == None:" % ma.kind, "    return"]
            if ma.mode == "PRICE_ABOVE":
                g += ["if ctx.cmp(spx, %s * %s) <= 0:" % (ma.kind, _f(1.0 + ma.threshold)), "    return"]
            else:
                g += ["if ctx.cmp(spx, %s * %s) >= 0:" % (ma.kind, _f(1.0 - ma.threshold)), "    return"]
    if plan.rsi:
        g += ['rsi = ctx.state["rsi"]', "if rsi == None:", "    return",
              "if ctx.cmp(rsi, RSI_LEVEL) %s 0:" % ("<=" if plan.rsi.mode == "ABOVE_LEVEL" else ">="),
              "    return"]
    if plan.gates_read_chain:
        g += _chain_gate_lines(plan, slots)
    return g


def _iv_band_lines(iv: IvLevel, var: str) -> list[str]:
    """IV_MIN / IV_MAX gate lines on ``var`` (inclusive)."""
    g = []
    if iv.low is not None:
        g += ["if ctx.cmp(%s, IV_MIN) < 0:" % var, "    return"]
    if iv.high is not None:
        g += ["if ctx.cmp(%s, IV_MAX) > 0:" % var, "    return"]
    return g


def _chain_gate_lines(plan: EntryPlan, slots: int) -> list[str]:
    """The ATM IV gate (IV_SOURCE ATM_0DTE), the last gate: the one that reads the chain.

    It reads it only inside the entry window and never before 09:31 (``_chain_window_lines``),
    after every cheaper gate, and only while a position can still open: once the day's
    positions have all opened (``slots``, or a dual-range plan's caps) it returns first, so
    no IV read runs beside the open position for the rest of the session.
    """
    room = slots
    if plan.dual:
        room = sum(s.cap for s in plan.dual)
        if plan.dual_cap:
            room = min(room, plan.dual_cap)
    g = _chain_window_lines(plan)
    if room >= 1:
        g += ["nt = 0", "for t in ctx.trades():", "    nt += 1",
              "if nt >= %d:  # the day's positions have opened" % room, "    return"]
    g += ["iv = _atm_iv(ctx)  # IV_SOURCE ATM_0DTE", "if iv == None:", "    return"]
    return g + _iv_band_lines(plan.iv_level, "iv")


def _chain_window_lines(plan: EntryPlan) -> list[str]:
    """Gate lines that keep an ``on_tick`` chain read (the ATM IV) inside ENTRY_TIME_START..END.

    Never before 09:31 either, though ``on_tick`` runs from the session's first tick. A
    session-tracking plan already returned outside the window at the top of its gates,
    except before a 09:31 start (its platform window opens there), so only that is added.
    """
    start, end = plan.window
    first = max(start, SESSION_FIRST_MIN)
    lines = []
    if not plan.tracks_session or start <= SESSION_FIRST_MIN:
        lines += ["if _min(ctx) < %d:  # ENTRY_TIME_START %s, no chain read before" % (first, format_clock(first)),
                  "    return"]
    if not plan.tracks_session:
        lines += ["if _min(ctx) >= %d:  # ENTRY_TIME_END %s (exclusive)" % (end, format_clock(end)), "    return"]
    return lines


def dual_labels(side: DualSide) -> list[str]:
    """Labels of a dual-range side's positions: lower, lower_2 .."""
    return [side.name] + ["%s_%d" % (side.name, k) for k in range(2, side.cap + 1)]


def emit_dual_entry_lines(plan: EntryPlan) -> list[str]:
    """``on_tick`` lines opening dual-range positions (indented for on_tick)."""
    out: list[str] = []
    for s in plan.dual:
        room = ""
        if plan.dual_cap:
            room = ' and _count(ctx, "lower") + _count(ctx, "upper") < %d' % plan.dual_cap
        out += [
            "    # %s trigger armed: the next %s (one per trigger, at most %d)"
            % (s.name, s.structure, s.cap),
            '    a = ctx.state["%s_arm"]' % s.name,
            '    if a != None and _count(ctx, "%s") == a%s:' % (s.name, room),
        ]
        for index, label in enumerate(dual_labels(s)):
            out += ['        %s a == %d:' % ("if" if index == 0 else "elif", index),
                    '            ctx.open_trade("%s", build_%s)' % (label, s.structure)]
    return out


def _band_lines(var: str, base: str, band: tuple[Optional[float], Optional[float]]) -> list[str]:
    """Gate lines of an inclusive ``<base>_MIN`` <= var <= ``<base>_MAX`` band."""
    lines = []
    if band[0] is not None:
        lines += ["if ctx.cmp(%s, %s_MIN) < 0:" % (var, base), "    return"]
    if band[1] is not None:
        lines += ["if ctx.cmp(%s, %s_MAX) > 0:" % (var, base), "    return"]
    return lines


def _band_values(base: str, band: Optional[tuple[Optional[float], Optional[float]]]) -> dict[str, float]:
    if not band:
        return {}
    return {name: value for name, value in zip((base + "_MIN", base + "_MAX"), band) if value is not None}


def required_constants(plan: EntryPlan) -> set[str]:
    """Catalog parameters the emitted gates reference by name."""
    names = set()
    if plan.vix_min is not None:
        names.add("VIX_MIN")
    if plan.vix_max is not None:
        names.add("VIX_MAX")
    if plan.vix_level is not None:
        names.add("VIX_LEVEL_GATE")
    if plan.vol_move_pct is not None:
        names.add("VOL_MOVE_PCT")
    if plan.vix_move_points is not None:
        names.add("VIX_MOVE_GATE")
    names.update(_band_values("MOVE_FROM_OPEN", plan.move_from_open))
    names.update(_band_values("MOVE_FROM_PRIOR_CLOSE", plan.move_from_prior_close))
    if plan.from_today_high is not None:
        names.add("MOVE_FROM_TODAY_HIGH")
    if plan.from_today_low is not None:
        names.add("MOVE_FROM_TODAY_LOW")
    if plan.rsi:
        names.add("RSI_LEVEL")
    if plan.daily_sma is not None:
        names.add("DAILY_SMA_PCT")
    if plan.iv_rank is not None:
        names.update(n for n, v in zip(("IV_RANK_MIN", "IV_RANK_MAX"), plan.iv_rank) if v is not None)
    if plan.iv_level is not None:
        names.update(n for n, v in zip(("IV_MIN", "IV_MAX"), (plan.iv_level.low, plan.iv_level.high))
                     if v is not None)
    if plan.ema_cross is not None:
        names.add("EMA_CROSS_THRESHOLD_PCT")
    if plan.entry_mode == "window" and plan.scan_interval_minutes is not None and plan.scan_interval_minutes > 1:
        names.add("SCAN_INTERVAL_MINUTES")
    return names


def constant_values(plan: EntryPlan) -> dict[str, Any]:
    """Values of :func:`required_constants` as the gates compare them."""
    values = {
        "VIX_MIN": plan.vix_min, "VIX_MAX": plan.vix_max, "VIX_LEVEL_GATE": plan.vix_level,
        "VOL_MOVE_PCT": plan.vol_move_pct, "VIX_MOVE_GATE": plan.vix_move_points,
        "MOVE_FROM_TODAY_HIGH": plan.from_today_high, "MOVE_FROM_TODAY_LOW": plan.from_today_low,
        "RSI_LEVEL": plan.rsi.level if plan.rsi else None,
        "DAILY_SMA_PCT": plan.daily_sma.pct if plan.daily_sma else None,
        "IV_RANK_MIN": plan.iv_rank[0] if plan.iv_rank else None,
        "IV_RANK_MAX": plan.iv_rank[1] if plan.iv_rank else None,
        "IV_MIN": plan.iv_level.low if plan.iv_level else None,
        "IV_MAX": plan.iv_level.high if plan.iv_level else None,
        "EMA_CROSS_THRESHOLD_PCT": plan.ema_cross.pct if plan.ema_cross else None,
        "SCAN_INTERVAL_MINUTES": plan.scan_interval_minutes,
    }
    values.update(_band_values("MOVE_FROM_OPEN", plan.move_from_open))
    values.update(_band_values("MOVE_FROM_PRIOR_CLOSE", plan.move_from_prior_close))
    return {k: v for k, v in values.items() if k in required_constants(plan)}


__all__ = [
    "ATM_IV_HELPER",
    "BUNDLED_PARAMS",
    "DailyRsi",
    "DailySma",
    "DualSide",
    "EmaCross",
    "EntryPlan",
    "IvLevel",
    "OrbSignal",
    "analyse_entry",
    "bundled_names",
    "daily_rsi_decisions",
    "daily_rsi_passes",
    "emit_market_data",
    "shape_comments",
    "shape_values",
    "constant_values",
    "dual_labels",
    "emit_dual_entry_lines",
    "emit_gate_lines",
    "emit_helpers",
    "emit_track_lines",
    "entry_problems",
    "entry_report",
    "required_constants",
]
