"""Behavioural check of every canonical strategy and every sample.

``samples/strategies_import.json`` is the canonical 0DTE SPX strategy set and
``samples/*.json`` are subsets of it with sweep ranges. Every definition goes
through the import path (``canonicalise_params`` -> ``validate_definition`` ->
``generate_strategy_code``) and the generated Starlark is then *run* in the
mock-ctx harness (``tests/starlark_harness.py``) over synthetic sessions. The
check never reads the generated text: it judges what the strategy does.

For each definition (:func:`check_strategy`):

a. ``validate_definition`` passes and nothing is reported as having no effect;
b. the code generates, is below the platform's 24 KB limit and parses;
c. it runs a trending-up, a trending-down and a flat session, a move that
   reverses after the entry (fixed-time models: rise then fall, fall then
   rise; ORB models: an upside breakout, a downside breakdown, each also
   reversing back through the range, and an inside day) without a Starlark
   runtime error;
d. every trade opens inside the definition's effective entry window (ORB
   models: not before the first candle that can close beyond the completed
   range, fades only before ORB_FADE_BEFORE), on an allowed weekday, on a real
   signal in a direction the structure trades (inside days open nothing),
   with the legs the definition specifies (structure shape, credit/debit,
   short or anchor strike at SHORT_*_DELTA -- the nearest one with |delta|
   inside SHORT_*_DELTA_MIN / _MAX when bounded --, a butterfly body at the
   ATM strike or at CENTER_CALL_DELTA / CENTER_PUT_DELTA, wings by their
   method and cap, PREMIUM_MIN), and within MAX_DAILY_TRADES (sequential
   positions, each after the previous one is finished plus
   MINUTES_BETWEEN_POSITIONS) or the dual-side trigger caps; a disallowed
   weekday, a VIX outside the gate (half a point beyond each bound too), a
   move from the open or from the prior close just outside a bound of its
   MOVE_FROM_OPEN_MIN / _MAX or MOVE_FROM_PRIOR_CLOSE_MIN / _MAX band (and
   far outside it) and a session inside an FOMC / CPI / NFP / OpEx blackout
   open nothing; and a signal is not missed: when nothing but the window, the
   weekday, the VIX band and the move bands gates the entry, the first open is
   requested on the first minute the signal holds (fixed-time models: the
   window start, or the first minute the moves are inside their bands; ORB
   models: each side's first qualifying candle close in the window; a builder
   that finds no priceable spread, or no strike inside its delta bounds, may
   still skip that tick) -- also with the VIX half a point inside each bound,
   a move just inside and exactly at each move bound (the bounds are
   inclusive) and on the session just outside each side of an event blackout
   window. EXIT_TIME ends the entry window;
e. once the marks the strategy sees cross a threshold it set (CONTRACT
   section 4, every price read at the natural price, each short leg bought
   at its ask and each long leg sold at its bid: the profit target, the stop
   loss, the trail, the profit premium value, the short delta stop with its
   STOP_SENSITIVITY confirmation, the trail with its TRAIL_SENSITIVITY
   confirmation, the time stop, the EXIT_TIME clock exit, the graduated step
   in force: step i from minute m(i-1) through m(i) after the fill, m(0) =
   the fill, none after the last, when only PROFIT_TARGET_PCT / STOP_LOSS_PCT
   apply) the exit is taken on that tick, and no exit is taken before its
   threshold was reached (a tick on which a leg has no quote or no mid
   checks no price-based exit). Every exit closes the legs the definition
   says: under CLOSE_SHORT_ONLY one buy order for exactly the short legs at
   their natural price rounded up onto the tick grid, otherwise the whole
   position with one limit at its natural price rounded against us (a
   credit book's cost up, a debit book's value down), or with
   ctx.close_trade when no such limit exists (unpriceable, a credit cost
   not above $0, a debit value below $0.05). Every configured exit is driven across its
   threshold: where the market paths do not reach it, an exit drill re-runs a
   session with the quotes of exactly the legs the position holds scripted
   (ScriptedChain) to cross it -- a rise to the first target, a fall through
   the stop, a rise past the trail's arm and a give-back (and one peaking just
   below the arm, which must not close), a short delta rising through the
   delta stop (a stop or trail breach is held for its sensitivity), a held
   position for the time stop and the clock-time exit, a jump across each
   graduated step inside its window and one past the last step (which the
   schedule must no longer close). The monitored loss
   stops (stop loss, graduated stop, delta stop) count only inside
   EARLIEST_STOP_TIME .. LATEST_STOP_TIME (latest minute inclusive), and a
   drill breaches them after the latest stop time, which must not close.
   Each configured exit must be taken at
   its threshold at least once, or be reported in ``not_reached`` with the
   reason no path can reach it (a stop beyond the spread's maximum loss, a
   premium value the profit target always reaches first ...). ITM_STOP_PCT is
   one of them: a drill moves SPX through the short strike nearest the money
   past the threshold (held for STOP_SENSITIVITY), and one stops a quarter
   point short of it, which must not close;
f. the filters that read bundled market data are judged against the bundled
   series themselves (``backend.signals.market_data``, always embedded where a
   definition reads it). Each session of such a definition is set
   where its gates hold on that date: SPX SMA_MARGIN % beyond DAILY_SMA_PCT of
   the date's N-day SMA of completed closes, or at the date's fast EMA seed,
   with the VIX inside the date's IV-rank band. An entry must pass the daily
   SMA, the IV rank (VIX proxy: (VIX - 252-day low) / (high - low) x 100), the
   chain's ATM IV (IV_SOURCE ATM_0DTE) and the EMA crossover, and is due on
   the first minute they all hold. DAILY_SMA_*: sessions (ORB models: a
   breakout held flat) 0.01 % beyond and short of DAILY_SMA_PCT, and on the
   wrong side of the SMA, on the definition's week and the same weekday one
   and two years earlier; IV_RANK_*: the VIX 0.05 rank points inside and
   outside each bound; IV_MIN / IV_MAX on the ATM IV: the chain priced 3 %
   inside and outside each bound; EMA_CROSS_*: a session holding the fast seed
   that then crosses up, one that crosses down, a move that keeps the seed
   state and a flat session (an entry only within the 5-minute bar after a
   fresh crossover in EMA_CROSS_DIRECTION, by a reference EMA of the session's
   5-minute closes); a session before the bundled dates follows
   OUTSIDE_MARKET_DATA. Short strikes set by SHORT_*_OTM_PCT are the listed
   strikes nearest spot -/+ that percent; by SHORT_EM_PCT they are the
   strikes at that share of the expected move (STRIKES) or the pair whose
   breakevens are nearest spot -/+ it (BREAKEVENS; the put and the call chosen
   independently, checked by a brute force over every listed pair, also with
   spot off the strike at a low and a high VIX), under both expected-move
   models (live, and the straddle at the open).

Samples repeat their canonical entry's values, so each distinct definition is
run once (:func:`unique_definitions`). Every combination of a sample's sweep
values must also be a valid definition (:func:`sweep_problems`).
``CODE_DEFECTS`` proves the check catches the audited defect classes in
generated code (a dropped signal gate or VIX gate, an inverted dual range
(ORB-3), a move bound read 100x too small (ENTRY-15), moved, made exclusive
or ignored, delta bounds or a body delta ignored, a stop window ignored,
a daily SMA, IV rank, ATM IV or EMA crossover gate dropped or moved, the
bundled dates ignored, EM / OTM strikes moved, the ITM stop disabled,
wrong weekdays,
legs, slots, and every exit disabled or moved: stops on time, ORB, fade and
debit strategies, trails that never arm or arm too early, targets 7-10
points off, the delta stop, the premium value; VIX bounds 2-3 points off, a
move-from-open threshold 0.1 points off, an FOMC decision day traded or its
window a day too wide, EXIT_TIME ignored, a close-short-only exit closing
every leg, a stop / trail sensitivity dropped or too slow, a resting target
on the nearest tick instead of the profit-keeping one, exits decided at the
mids, a close priced a tick better than the natural price or handed to
ctx.close_trade while it could be priced).
``scripts/build_sample_strategies.py --check`` runs the same check.
"""

from __future__ import annotations

import functools
import itertools
import json
import math
import re
from dataclasses import dataclass, field, replace
from datetime import date as _date, timedelta
from pathlib import Path
from typing import Any, Iterable, Optional

import pytest

pytest.importorskip("starlark")

from starlark_harness import (  # noqa: E402
    BlackScholesChain, Harness, ScriptedChain, Session, atm_iv_reference, session,
)
from test_strategy_sources import sweep_points  # noqa: E402

from backend.engine_parts import CSO_LOSS_EXITS, ESCALATE_BEFORE_CLOSE_S  # noqa: E402
from backend.param_catalog import canonicalise_definition, definition_warnings, validate_definition  # noqa: E402
from backend.signals import market_data as md  # noqa: E402
from backend.signals.economic_calendar import blackout_windows, default_calendar  # noqa: E402
from backend.signals.entry import analyse_entry  # noqa: E402
from backend.signals.entrymodels import ENTRY_MODELS, STRUCTURES, applied_defaults, canonical_structure  # noqa: E402
from backend.signals.schedule import parse_days_of_week  # noqa: E402
from backend.starlark_gen import MAX_CODE_BYTES, generate_strategy_code  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CANONICAL = ROOT / "samples" / "strategies_import.json"

#: A week with no FOMC / CPI / NFP / OpEx session (Monday .. Friday).
WEEK = ("2025-04-21", "2025-04-22", "2025-04-23", "2025-04-24", "2025-04-25")
OPEN = 5000.0
TOL = 1e-9
#: The harness's default half spread: every bid / ask is the mid -/+ HALF (the bid floored at $0).
HALF = BlackScholesChain().half_spread
#: The session's last minute (the scenario and drill sessions are regular days closing at 16:00;
#: engine_parts.ESCALATE_BEFORE_CLOSE_S): from this second a CLOSE_SHORT_ONLY get-me-out is a full
#: close at once, and any other exit (no CLOSE_SHORT_ONLY) is ctx.close_trade at once, without a limit.
CSO_LAST_MINUTE_S = 16 * 3600 - ESCALATE_BEFORE_CLOSE_S


# ---------------------------------------------------------------------------
# The strategy set
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Entry:
    where: str            # "<file>:<strategy_id>"
    strategy_id: str
    signal_type: str
    parameters: dict      # as written in the file (sample values may be {"value", "sweep"})


def strategy_set() -> list[Entry]:
    """Every canonical strategy, then every sample entry."""
    out = []
    files = [CANONICAL] + sorted(p for p in CANONICAL.parent.glob("*.json") if p != CANONICAL)
    for path in files:
        for s in json.loads(path.read_text(encoding="utf-8"))["strategies"]:
            out.append(Entry("%s:%s" % (path.name, s["strategy_id"]), s["strategy_id"], s["signal_type"],
                             s["parameters"]))
    return out


def plain_parameters(entry: Entry) -> dict:
    return {k: (v["value"] if isinstance(v, dict) and "value" in v else v) for k, v in entry.parameters.items()}


def import_definition(signal_type: str, parameters: dict) -> dict:
    """The definition as the import endpoint builds it (``backend.main.canonicalise_params``)."""
    from backend.main import canonicalise_params

    return canonicalise_params({**parameters, "signal_type": signal_type})


def unique_definitions(entries: Optional[list[Entry]] = None) -> dict[str, Entry]:
    """One entry per distinct (signal_type, parameters); samples repeat canonical values."""
    out: dict[str, Entry] = {}
    for e in entries if entries is not None else strategy_set():
        key = json.dumps([e.signal_type, plain_parameters(e)], sort_keys=True)
        out.setdefault(key, e)
    return out


# ---------------------------------------------------------------------------
# Definition reading (the expectations come from the definition, not the code)
# ---------------------------------------------------------------------------


def _num(p: dict, name: str, default: Optional[float] = None) -> Optional[float]:
    value = p.get(name)
    if value is None or value == "" or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _on(p: dict, name: str) -> bool:
    value = p.get(name)
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1", "on")
    return bool(value)


def _minute(text: str) -> int:
    h, m = text.split(":")[:2]
    return int(h) * 60 + int(m)


def _sec(text: str) -> int:
    parts = [int(x) for x in text.split(":")] + [0, 0]
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def _clock(minute: int) -> str:
    return "%02d:%02d" % (minute // 60, minute % 60)


@dataclass
class Side:
    """One opening-range signal: a single orb/orb_fade range or one dual side."""

    name: str                    # "orb" | "lower" | "upper"
    start: int                   # range start (minute of day)
    end: int                     # range end (exclusive)
    size: int                    # candle minutes
    confirm: int
    first_close: int             # earliest judged candle close (minute)
    directions: tuple            # "up" / "down" breaks this side trades
    k: float                     # padding / fade extension as a fraction
    structure: str
    cutoff: Optional[int] = None  # orb_fade: entries strictly before
    cap: int = 0


@dataclass
class Definition:
    sid: str
    model: str
    p: dict                      # canonical, with the model defaults it gets
    structure: str
    window: tuple[int, int]
    weekdays: tuple[int, ...]
    slots: int
    gap_min: float
    sides: list[Side] = field(default_factory=list)
    dual_cap: int = 0
    vix_band: tuple[Optional[float], Optional[float]] = (None, None)
    #: signed-percent (min, max) bands of the move from today's open / the prior close
    #: (inclusive; None in a band = no bound; None = no gate)
    move_from_open: Optional[tuple] = None
    move_from_prior_close: Optional[tuple] = None
    #: the entry has a gate besides the window, the weekdays, the VIX band and (on
    #: fixed-time models) the move bands: a missed signal is not judged
    other_gates: bool = False
    #: FOMC / CPI / NFP -> (days before, days after) blacked out; OpEx days blacked out
    blackouts: dict = field(default_factory=dict)
    opex_off: bool = False
    #: bundled market data: the daily SMA (days, ABOVE | BELOW, DAILY_SMA_PCT), the IV rank band
    #: (min, max), the EMA crossover (fast, slow, threshold %, EITHER | ABOVE | BELOW)
    sma: Optional[tuple] = None
    iv_rank: Optional[tuple] = None
    ema: Optional[tuple] = None
    outside_policy: str = "SKIP_SESSION"     # OUTSIDE_MARKET_DATA
    #: IV_MIN / IV_MAX on the chain's ATM IV (IV_SOURCE ATM_0DTE; with IV_SOURCE VIX they are in vix_band)
    iv_atm: Optional[tuple] = None
    #: short strikes by the expected move (SHORT_EM_PCT, SHORT_EM_RULE) or by percent OTM ({side: pct})
    em: Optional[tuple] = None
    otm: dict = field(default_factory=dict)

    @property
    def orb(self) -> bool:
        return self.model in ("orb", "orb_fade", "orb_dual_side")

    @property
    def bundled(self) -> bool:
        """The entry reads bundled market data (the daily SMA, the IV rank or the EMA seeds)."""
        return bool(self.sma or self.iv_rank or self.ema)

    def vix_gate_on(self, day: str) -> tuple:
        """The VIX band an entry needs on ``day``: VIX_MIN / VIX_MAX and that date's IV-rank band."""
        lo, hi = self.vix_band
        bounds = _rank_bounds(day) if self.iv_rank is not None else None
        if bounds is not None:
            vlo, vhi = bounds
            rmin, rmax = self.iv_rank
            if rmin is not None:
                at = vlo + rmin / 100.0 * (vhi - vlo)
                lo = at if lo is None else max(lo, at)
            if rmax is not None:
                at = vlo + rmax / 100.0 * (vhi - vlo)
                hi = at if hi is None else min(hi, at)
        return lo, hi

    def scenario_band(self, day: str) -> tuple:
        """:meth:`vix_gate_on` and the ATM IV band (the model chain's ATM IV is about the VIX)."""
        lo, hi = self.vix_gate_on(day)
        if self.iv_atm is not None:
            ilo, ihi = self.iv_atm
            lo = ilo if lo is None else (lo if ilo is None else max(lo, ilo))
            hi = ihi if hi is None else (hi if ihi is None else min(hi, ihi))
        return lo, hi

    def base_on(self, day: str) -> float:
        """The level a session on ``day`` is set at (the scenario paths are relative to OPEN).

        OPEN, or (bundled data) the date's fast EMA seed (holding there crosses
        nothing), or SMA_MARGIN % beyond DAILY_SMA_PCT of the date's daily SMA.
        """
        if self.ema is not None:
            seed = _ema_seed(self.ema, day)
            if seed is not None:
                return seed[0]
        if self.sma is not None:
            sma = _sma_on(self.sma[0], day)
            if sma is not None:
                x = (self.sma[2] + SMA_MARGIN) / 100.0
                return (math.ceil(sma * (1 + x) / 5.0) * 5.0 if self.sma[1] == "ABOVE"
                        else math.floor(sma * (1 - x) / 5.0) * 5.0)
        return OPEN

    def side_for(self, label: str) -> Optional[Side]:
        if self.model == "orb_dual_side":
            return next((s for s in self.sides if label == s.name or label.startswith(s.name + "_")), None)
        return self.sides[0] if self.sides else None

    def structure_for(self, label: str) -> str:
        side = self.side_for(label)
        return side.structure if side is not None else self.structure


def _first_signal(end: int, size: int, confirm: int, first_close: int) -> int:
    start = max(end, first_close - size)
    bucket = -(-start // size) * size
    return bucket + size * confirm


def _band(p: dict, base: str) -> Optional[tuple]:
    """``(min, max)`` of ``<base>_MIN`` / ``<base>_MAX`` (canonical: legacy names are folded); 0 is a bound."""
    lo, hi = _num(p, base + "_MIN"), _num(p, base + "_MAX")
    return None if lo is None and hi is None else (lo, hi)


def _outside(move: float, band: tuple) -> bool:
    lo, hi = band
    return (lo is not None and move < lo - TOL) or (hi is not None and move > hi + TOL)


def _band_text(base: str, band: tuple) -> str:
    return " and ".join("%s_%s is %g%%" % (base, end, v) for end, v in zip(("MIN", "MAX"), band) if v is not None)


#: The move gates: (name in scenarios, Definition attribute, catalog base name, what the move is from).
MOVE_GATES = (("move_from_open", "move_from_open", "MOVE_FROM_OPEN", "the open"),
              ("move_from_prior_close", "move_from_prior_close", "MOVE_FROM_PRIOR_CLOSE", "the prior close"))
#: Percent just inside / outside a move bound in the boundary scenarios, and far outside it.
MOVE_EDGE = 0.02
MOVE_FAR = 1.0


def read_definition(sid: str, flat: dict) -> Definition:
    p = canonicalise_definition(flat)
    model = ENTRY_MODELS[p.get("signal_type", "time")]
    p.update(applied_defaults(model, p))
    structure = canonical_structure(p["STRUCTURE"])
    window = (_minute(p["ENTRY_TIME_START"]), _minute(p["ENTRY_TIME_END"]))
    if p.get("EXIT_TIME"):
        # EXIT_TIME also ends the entry window (a later position would be closed at once)
        window = (window[0], min(window[1], _minute(p["EXIT_TIME"])))
    weekdays = tuple(parse_days_of_week(p.get("DAYS_OF_WEEK", "MTWRF")))
    d = Definition(sid=sid, model=model.key, p=p, structure=structure, window=window, weekdays=weekdays,
                   slots=int(_num(p, "MAX_DAILY_TRADES", 1)), gap_min=_num(p, "MINUTES_BETWEEN_POSITIONS", 0.0),
                   vix_band=(_num(p, "VIX_MIN") or None,
                             _num(p, "VIX_MAX") if (_num(p, "VIX_MAX") or 100) < 100 else None),
                   move_from_open=_band(p, "MOVE_FROM_OPEN"),
                   move_from_prior_close=_band(p, "MOVE_FROM_PRIOR_CLOSE"))
    plan, _, _ = analyse_entry(p, structure)
    # (the daily RSI decides per session from bundled closes: no canonical definition uses it, and
    # tests/test_strategy_daily_rsi.py judges it against an exact reference)
    gates = ["vix_level", "vol_move_pct", "vix_move_points", "from_today_high",
             "from_today_low", "gap", "averages", "rsi", "daily_rsi", "premium_min", "premium_max"]
    if model.key in ("orb", "orb_fade", "orb_dual_side"):
        # (the signal check judges the candles only)
        gates += ["move_from_open", "move_from_prior_close"]
    d.other_gates = plan is None or any(getattr(plan, name) for name in gates)
    d.blackouts, d.opex_off, _, _ = blackout_windows(p)
    days = _num(p, "DAILY_SMA_DAYS")
    if days:
        d.sma = (int(days), str(p.get("DAILY_SMA_MODE") or "ABOVE").upper(), _num(p, "DAILY_SMA_PCT", 0.0) or 0.0)
    rank = (_num(p, "IV_RANK_MIN"), _num(p, "IV_RANK_MAX"))
    if rank != (None, None):
        d.iv_rank = rank
    if _num(p, "EMA_CROSS_FAST") and _num(p, "EMA_CROSS_SLOW"):
        d.ema = (int(_num(p, "EMA_CROSS_FAST")), int(_num(p, "EMA_CROSS_SLOW")),
                 _num(p, "EMA_CROSS_THRESHOLD_PCT", 0.0) or 0.0,
                 str(p.get("EMA_CROSS_DIRECTION") or "EITHER").upper())
    d.outside_policy = str(p.get("OUTSIDE_MARKET_DATA") or "SKIP_SESSION").upper()
    level = (_num(p, "IV_MIN"), _num(p, "IV_MAX"))
    if level != (None, None):
        if str(p.get("IV_SOURCE") or "VIX").upper() == "ATM_0DTE":
            d.iv_atm = level
        else:  # IV_SOURCE VIX: the same comparison as VIX_MIN / VIX_MAX
            lo, hi = d.vix_band
            d.vix_band = (level[0] if lo is None else (lo if level[0] is None else max(lo, level[0])),
                          level[1] if hi is None else (hi if level[1] is None else min(hi, level[1])))
    if _num(p, "SHORT_EM_PCT"):
        d.em = (_num(p, "SHORT_EM_PCT"), str(p.get("SHORT_EM_RULE") or "STRIKES").upper())
    for side in ("put", "call"):
        pct = _num(p, "SHORT_%s_OTM_PCT" % side.upper())
        if pct:
            d.otm[side] = pct
    if model.key in ("orb", "orb_fade"):
        fade = model.key == "orb_fade"
        start = _minute(p.get("ORB_FIRST_BAR") or p.get("ORB_TIME_START") or "09:31")
        end = _minute(p.get("ORB_RANGE_END") or p.get("ORB_TIME_END"))
        bias = STRUCTURES[structure].bias
        if fade:
            dirs = {"bullish": ("down",), "bearish": ("up",), "neutral": ("up", "down")}[bias]
        else:
            dirs = {"bullish": ("up",), "bearish": ("down",), "neutral": ("up", "down")}[bias]
        wanted = str(p.get("ORB_DIRECTION") or "BOTH").upper()
        if wanted in ("UP", "DOWN"):
            dirs = tuple(x for x in dirs if x == wanted.lower())
        k = _num(p, "ORB_FADE_PCT" if fade else "ORB_PADDING_PCT", _num(p, "ORB_HIGH_PCT", 0.0)) / 100.0
        d.sides.append(Side("orb", start, end, int(_num(p, "ORB_CANDLE_MINUTES")),
                            int(_num(p, "ORB_CONFIRMATION_CANDLES")), end, dirs, k, structure,
                            cutoff=_minute(p["ORB_FADE_BEFORE"]) if fade else None))
    elif model.key == "orb_dual_side":
        for name, direction in (("lower", "down"), ("upper", "up")):
            prefix = name.upper()
            if not _on(p, "ENABLE_" + prefix):
                continue
            end = _minute(p[prefix + "_RANGE_END"])
            first = p.get(prefix + "_FIRST_BAR")
            first_close = max(end, _minute(first)) if first else end
            d.sides.append(Side(name, 9 * 60 + 31, end, int(_num(p, prefix + "_CANDLE_CLOSE")),
                                int(_num(p, prefix + "_CONFIRMATION_CANDLES")), first_close, (direction,),
                                _num(p, prefix + "_PADDING_PCT", 0.0) / 100.0,
                                canonical_structure(p.get(prefix + "_STRUCTURE") or structure),
                                cap=int(_num(p, "MAX_%s_TRIGGERS" % prefix, 1)) or 5))
        d.dual_cap = int(_num(p, "MAX_VALID_TRIGGERS", 0))
    return d


# ---------------------------------------------------------------------------
# Synthetic sessions
# ---------------------------------------------------------------------------


@dataclass
class Scenario:
    name: str
    date: str
    path: Any                    # waypoints for :func:`starlark_harness.session`
    vix: float
    no_trades: bool = False      # nothing may open (wrong weekday, VIX outside, inside day)
    prev_close: Optional[float] = None   # None: the first waypoint (a flat overnight)
    #: prices (path and prev_close) x scale: None = the definition's level that day / OPEN (Definition.base_on)
    scale: Optional[float] = None
    #: the chain prices at chain_scale x the VIX (VolScaledChain: the ATM IV apart from the VIX)
    chain_scale: float = 1.0
    #: ctx.expected_move(): "live" (the remaining ATM straddle) or "open" (the straddle at the open)
    em_model: str = "live"

    def build(self) -> Session:
        f = 1.0 if self.scale is None else self.scale
        if f == 1.0:
            path = self.path
        elif isinstance(self.path, (int, float)):
            path = self.path * f
        else:
            path = [(t, px * f) for t, px in self.path]
        return session(self.date, path, vix=self.vix,
                       prev_close=None if self.prev_close is None else self.prev_close * f)

    @property
    def default_market(self) -> bool:
        """Priced like a drill session (the model chain at the VIX, the live expected move)."""
        return self.chain_scale == 1.0 and self.em_model == "live"


class VolScaledChain(BlackScholesChain):
    """The model chain priced at ``scale`` x the VIX: the ATM IV apart from the VIX (IV_SOURCE ATM_0DTE)."""

    def __init__(self, scale: float) -> None:
        super().__init__()
        self.scale = float(scale)

    def theo(self, spx, strike, mtc, vix, option_type):
        return super().theo(spx, strike, mtc, vix * self.scale, option_type)


def _wiggle(until: int, lo: float, hi: float, every: int = 5) -> list[tuple[str, float]]:
    """The open, then alternating ``hi`` / ``lo`` every ``every`` minutes, back to the open at ``until``."""
    pts = [("09:30", OPEN)]
    m, up = 9 * 60 + 30 + every, True
    while m < until:
        pts.append((_clock(m), hi if up else lo))
        m += every
        up = not up
    pts.append((_clock(until), OPEN))
    return pts


def _vix_inside(band: tuple) -> float:
    lo, hi = band
    if lo is not None and hi is not None:
        return (lo + hi) / 2.0
    if hi is not None:
        return max(hi - 3.0, 9.0)
    if lo is not None:
        return lo + 4.0
    return 16.0


def scenarios(d: Definition) -> list[Scenario]:
    """The sessions a definition is run over (see the module docstring)."""
    day = WEEK[d.weekdays[0]]
    vix = _vix_inside(d.scenario_band(day))
    out = [Scenario("trend_up", day, [("09:30", OPEN), ("16:00", OPEN + 60)], vix),
           Scenario("trend_down", day, [("09:30", OPEN), ("16:00", OPEN - 60)], vix),
           Scenario("flat", day, OPEN, vix)]
    if d.orb:
        r = max(s.end for s in d.sides)
        rng = _wiggle(r, OPEN - 5, OPEN + 5)
        out += [
            # a break that clears even a 0.4 % padding within minutes of the range end
            Scenario("breakout", day, rng + [(_clock(r + 10), OPEN + 45), ("16:00", OPEN + 55)], vix),
            Scenario("breakdown", day, rng + [(_clock(r + 10), OPEN - 45), ("16:00", OPEN - 55)], vix),
            Scenario("inside_day", day, _wiggle(16 * 60, OPEN - 4, OPEN + 4), vix, no_trades=True),
            # the break reverses back through the range and beyond it (stops and trails on real marks;
            # a neutral or dual-side definition may also take the opposite break)
            Scenario("breakout_reversal", day, rng + [(_clock(r + 10), OPEN + 45), (_clock(r + 40), OPEN + 50),
                                                      (_clock(r + 110), OPEN - 60), ("16:00", OPEN - 60)], vix),
            Scenario("breakdown_reversal", day, rng + [(_clock(r + 10), OPEN - 45), (_clock(r + 40), OPEN - 50),
                                                       (_clock(r + 110), OPEN + 60), ("16:00", OPEN + 60)], vix),
        ]
    else:
        # flat to the window start (the entry), then a move and its reversal past the open
        e = d.window[0]
        span = 16 * 60 - e
        t1 = e + max(1, min(30, span // 4))
        t2 = min(16 * 60, e + max(2, min(120, (span * 3) // 4)))
        for name, sign in (("rise_then_fall", 1), ("fall_then_rise", -1)):
            out.append(Scenario(name, day, [("09:30", OPEN), (_clock(e), OPEN), (_clock(t1), OPEN + 40 * sign),
                                            (_clock(t2), OPEN - 80 * sign), ("16:00", OPEN - 80 * sign)], vix))
    out += _move_scenarios(d, day, vix)
    # the paths that should trade, again where nothing may open (and, half a VIX point
    # inside each bound of the band, where they must still trade)
    moving = [sc for sc in out if sc.name in ("trend_up", "trend_down", "breakout", "breakdown")
              + tuple(gate[0] for gate in MOVE_GATES)]
    off = [w for w in range(5) if w not in d.weekdays]
    lo, hi = d.vix_band
    for sc in moving:
        if off:
            out.append(Scenario(sc.name + "@disallowed_weekday", WEEK[off[0]], sc.path, vix, True, sc.prev_close))
        if hi is not None:
            out.append(Scenario(sc.name + "@vix_above_max", day, sc.path, hi + 5.0, True, sc.prev_close))
            out.append(Scenario(sc.name + "@vix_just_above_max", day, sc.path, hi + VIX_EDGE, True, sc.prev_close))
            out.append(Scenario(sc.name + "@vix_just_below_max", day, sc.path, hi - VIX_EDGE, False, sc.prev_close))
        if lo is not None:
            out.append(Scenario(sc.name + "@vix_below_min", day, sc.path, max(lo - 3.0, 1.0), True, sc.prev_close))
            out.append(Scenario(sc.name + "@vix_just_below_min", day, sc.path, lo - VIX_EDGE, True, sc.prev_close))
            out.append(Scenario(sc.name + "@vix_just_above_min", day, sc.path, lo + VIX_EDGE, False, sc.prev_close))
    blocked, edges = event_days(d)
    if moving:
        sc = moving[0]
        for iso in blocked:
            out.append(Scenario(sc.name + "@event_blackout_" + iso, iso, sc.path, _vix_inside(d.scenario_band(iso)),
                                True, sc.prev_close))
        for iso in edges:
            out.append(Scenario(sc.name + "@event_window_edge_" + iso, iso, sc.path,
                                _vix_inside(d.scenario_band(iso)), False, sc.prev_close))
    out += _bundled_scenarios(d, day, vix, moving)
    if d.em is not None and d.em[1] == "BREAKEVENS":
        # spot off the strike and a low / high VIX, where the independent put / call pick differs from
        # one symmetric step out (the BREAKEVENS search is a 2-D one); inside the definition's VIX band
        lo, hi = d.scenario_band(day)
        for name, level, v in (("em_off_strike_low_vix", OPEN + 12.3, 12.0), ("em_off_strike_high_vix", OPEN - 18.3, 30.0)):
            v = min(max(v, (lo or 0.0) + 0.5), (hi or 99.0) - 0.5)
            out.append(Scenario(name, day, level, v))
    if d.em is not None:
        # the strikes again under the other expected-move model (the day's straddle at the open)
        out += [Scenario(sc.name + "@em_open", sc.date, sc.path, sc.vix, sc.no_trades, sc.prev_close,
                         em_model="open") for sc in list(out) if sc.name in EM_PATHS]
    for sc in out:
        if sc.scale is None:
            sc.scale = d.base_on(sc.date) / OPEN
    return out


#: The paths re-run under the "open" expected-move model for a SHORT_EM_PCT definition.
EM_PATHS = ("trend_up", "trend_down", "flat", "rise_then_fall", "fall_then_rise", "breakout", "breakdown",
            "em_off_strike_low_vix", "em_off_strike_high_vix")


def _inside(band: tuple) -> float:
    """A move well inside ``band`` (percent)."""
    lo, hi = band
    if lo is not None and hi is not None:
        return (lo + hi) / 2.0
    return lo + 4 * MOVE_EDGE if lo is not None else hi - 4 * MOVE_EDGE


def _move_points(band: tuple) -> list[tuple[str, float, bool]]:
    """``(name, move %, trades)``: well inside, and per bound just inside, at it and just / far outside."""
    lo, hi = band
    width = (hi - lo) if lo is not None and hi is not None else None
    edge = MOVE_EDGE if width is None else min(MOVE_EDGE, width / 4.0)
    out = [("", _inside(band), True)]
    for end, bound, sign in (("min", lo, -1.0), ("max", hi, 1.0)):
        if bound is None:
            continue
        if edge > 0:
            out.append(("@%s_just_inside" % end, bound - sign * edge, True))
        out += [("@%s_at_bound" % end, bound, True), ("@%s_just_outside" % end, bound + sign * MOVE_EDGE, False),
                ("@%s_far_outside" % end, bound + sign * MOVE_FAR, False)]
    return out


def _move_scenarios(d: Definition, day: str, vix: float) -> list[Scenario]:
    """Sessions held at a set move from the open / the prior close from 09:31 (the bands' boundaries).

    The move from the open is the path (flat at OPEN x (1 + move)); the move from
    the prior close is set through the previous close (prev_close = spot / (1 + move)).
    A gate the scenario does not probe sits well inside its band.
    """
    out = []
    for name, attr, _, _ in MOVE_GATES:
        band = getattr(d, attr)
        if band is None:
            continue
        for suffix, move, trades in _move_points(band):
            moves = {a: (_inside(getattr(d, a)) if getattr(d, a) is not None else None) for _, a, _, _ in MOVE_GATES}
            moves[attr] = move
            spot = OPEN * (1 + (moves["move_from_open"] or 0.0) / 100.0)
            close = moves["move_from_prior_close"]
            out.append(Scenario(name + suffix, day, [("09:30", OPEN), ("09:31", spot), ("16:00", spot)], vix,
                                no_trades=not trades,
                                prev_close=None if close is None else spot / (1 + close / 100.0)))
    return out


#: VIX points beyond / inside a band bound in the boundary scenarios.
VIX_EDGE = 0.5
#: Year the event-blackout scenarios are taken from (inside the bundled event dates).
EVENT_YEAR = "2025"


def _event_dates(event: str) -> list[str]:
    return sorted(str(x) for x in default_calendar().event_days.get(event, ()))


def _blacked_out(d: Definition, day: str) -> bool:
    """``day`` is inside one of the definition's event windows (from the bundled dates, not the classifier)."""
    when = _date.fromisoformat(day)
    for event, (before, after) in d.blackouts.items():
        for x in _event_dates(event):
            x = _date.fromisoformat(x)
            if x - timedelta(days=before) <= when <= x + timedelta(days=after):
                return True
    return d.opex_off and day in _event_dates("OPEX")


def event_days(d: Definition) -> tuple[list[str], list[str]]:
    """``(blacked out, just outside)`` sessions of the definition's event blackouts (allowed weekdays).

    Per blacked-out event: its first EVENT_YEAR event day on an allowed weekday
    (nothing may open), and the first sessions just before and just after a
    window (``days before + 1`` before the event, ``days after + 1`` after it)
    on an allowed weekday outside every blackout (the entry is due as usual).
    """
    cal = default_calendar()
    blocked: list[str] = []
    edges: list[str] = []
    events = dict(d.blackouts)
    if d.opex_off:
        events["OPEX"] = (0, 0)
    for event, (before, after) in sorted(events.items()):
        days = [x for x in _event_dates(event) if x.startswith(EVENT_YEAR)]
        allowed = [x for x in days if _date.fromisoformat(x).weekday() in d.weekdays and cal.is_market_day(x)]
        if allowed:
            blocked.append(allowed[0])
        for offset in (-(before + 1), after + 1):
            for x in days:
                cand = (_date.fromisoformat(x) + timedelta(days=offset)).isoformat()
                if _date.fromisoformat(cand).weekday() in d.weekdays and cal.is_market_day(cand) \
                        and not _blacked_out(d, cand):
                    edges.append(cand)
                    break
    return sorted(set(blocked)), sorted(set(edges) - set(blocked))


# --- bundled market data (backend.signals.market_data) --------------------------

#: Percent beyond DAILY_SMA_PCT where a daily-SMA definition's sessions are set, and the percent
#: beyond / short of it in the boundary scenarios.
SMA_MARGIN = 2.0
SMA_EDGE = 0.01
#: The daily-SMA boundary scenarios also run on the same weekday this many days earlier.
SMA_DAYS_BACK = (364, 728)
#: IV-rank points inside / outside a bound, and the relative distance inside / outside an ATM IV bound.
RANK_EDGE = 0.05
IV_EDGE = 0.03
#: The EMA crossover sessions: held at the fast seed to EMA_HOLD, then EMA_MOVE % up or down by EMA_MOVED.
EMA_HOLD, EMA_MOVED, EMA_MOVE = "10:30", "11:00", 1.5


def _covered(iso: str) -> bool:
    first, last = md.coverage()
    return first <= iso <= last


@functools.lru_cache(maxsize=None)
def _sma_table(days: int) -> dict:
    return md.sma_series(days)


@functools.lru_cache(maxsize=None)
def _rank_table() -> dict:
    return md.vix_rank_bounds(252)


@functools.lru_cache(maxsize=None)
def _seed_table(fast: int, slow: int) -> dict:
    return md.ema_seed(fast, slow)


def _sma_on(days: int, iso: str) -> Optional[float]:
    """The mean of the ``days`` completed SPX closes before ``iso`` (None outside the bundled dates)."""
    return _sma_table(days).get(iso) if _covered(iso) else None


def _rank_bounds(iso: str) -> Optional[tuple[float, float]]:
    """The lowest / highest VIX close of the 252 market days before ``iso``."""
    return _rank_table().get(iso) if _covered(iso) else None


def _ema_seed(ema: tuple, iso: str) -> Optional[tuple[float, float]]:
    """The session's (fast, slow) EMA seeds as the code carries them (cents)."""
    v = _seed_table(ema[0], ema[1]).get(iso) if _covered(iso) else None
    return None if v is None else (round(v[0] * 100) / 100.0, round(v[1] * 100) / 100.0)


def _usable(d: Definition, iso: str) -> bool:
    x = _date.fromisoformat(iso)
    return x.weekday() in d.weekdays and default_calendar().is_market_day(iso) and not _blacked_out(d, iso)


def _inside_iv(band: tuple) -> float:
    lo, hi = band
    if lo is not None and hi is not None:
        return (lo + hi) / 2.0
    return lo * 1.25 if lo is not None else hi * 0.8


def _bundled_scenarios(d: Definition, day: str, vix: float, moving: list[Scenario]) -> list[Scenario]:
    """The daily SMA, IV rank, ATM IV, EMA crossover and outside-the-bundled-dates sessions."""
    out: list[Scenario] = []
    if d.sma is not None:
        out += _sma_scenarios(d, day)
    if d.iv_rank is not None:
        out += _rank_scenarios(d, day, moving)
    if d.iv_atm is not None:
        out += _iv_scenarios(d, day, vix, moving)
    if d.ema is not None:
        out += _ema_scenarios(d, day)
    if d.bundled and moving:
        iso = _outside_day(d)
        if iso is not None:
            sc = moving[0]
            out.append(Scenario(sc.name + "@outside_market_data_" + iso, iso, sc.path, vix,
                                d.outside_policy == "SKIP_SESSION", sc.prev_close))
    return out


def _sma_scenarios(d: Definition, day: str) -> list[Scenario]:
    """SPX just beyond, just short of DAILY_SMA_PCT and on the wrong side of the SMA, per bundled date."""
    days, mode, pct = d.sma
    sign = 1.0 if mode == "ABOVE" else -1.0
    out = []
    for back in (0,) + SMA_DAYS_BACK:
        iso = (_date.fromisoformat(day) - timedelta(days=back)).isoformat()
        sma = _sma_on(days, iso)
        if sma is None or not _usable(d, iso):
            continue
        vix = _vix_inside(d.scenario_band(iso))
        for suffix, beyond, trades in (("just_beyond", pct + SMA_EDGE, True), ("just_short", pct - SMA_EDGE, False),
                                       ("wrong_side", -1.0, False)):
            level = sma * (1 + sign * beyond / 100.0)
            if d.orb:
                # the range, then a break to the level held flat (the entry is judged at the level)
                r = max(s.end for s in d.sides)
                jump = OPEN + (45.0 if "up" in d.sides[0].directions else -45.0)
                path = _wiggle(r, OPEN - 5, OPEN + 5) + [(_clock(r + 1), jump), ("16:00", jump)]
                scale = level / jump
            else:
                path, scale = OPEN, level / OPEN
            out.append(Scenario("daily_sma_%s@%s" % (suffix, iso), iso, path, vix, not trades, scale=scale))
    return out


def _rank_scenarios(d: Definition, day: str, moving: list[Scenario]) -> list[Scenario]:
    """The VIX RANK_EDGE rank points inside / outside each IV_RANK bound of ``day``."""
    bounds = _rank_bounds(day)
    if bounds is None:
        return []
    vlo, vhi = bounds
    lo, hi = d.vix_band
    out = []
    for end, rank, sign in (("min", d.iv_rank[0], -1.0), ("max", d.iv_rank[1], 1.0)):
        if rank is None:
            continue
        at = vlo + rank / 100.0 * (vhi - vlo)
        step = RANK_EDGE / 100.0 * (vhi - vlo)
        inside, outside = round(at - sign * step, 4), round(at + sign * step, 4)
        if (lo is not None and inside < lo + TOL) or (hi is not None and inside > hi - TOL):
            continue  # VIX_MIN / VIX_MAX bind first
        scale = 1.0 if d.iv_atm is None else _inside_iv(d.iv_atm) / at
        for sc in moving:
            out.append(Scenario(sc.name + "@iv_rank_just_inside_" + end, day, sc.path, inside, False, sc.prev_close,
                                chain_scale=scale))
            out.append(Scenario(sc.name + "@iv_rank_just_outside_" + end, day, sc.path, outside, True, sc.prev_close,
                                chain_scale=scale))
    return out


def _iv_scenarios(d: Definition, day: str, vix: float, moving: list[Scenario]) -> list[Scenario]:
    """The chain priced IV_EDGE inside / outside each ATM IV bound (the VIX held inside its gates)."""
    out = []
    for end, bound, sign in (("min", d.iv_atm[0], -1.0), ("max", d.iv_atm[1], 1.0)):
        if bound is None:
            continue
        for suffix, target, trades in (("just_inside", bound * (1 - sign * IV_EDGE), True),
                                       ("just_outside", bound * (1 + sign * IV_EDGE), False)):
            for sc in moving:
                out.append(Scenario("%s@atm_iv_%s_%s" % (sc.name, suffix, end), day, sc.path, vix, not trades,
                                    sc.prev_close, chain_scale=target / vix))
    return out


def _ema_days(d: Definition, day: str) -> dict[int, str]:
    """The first usable session back from ``day`` whose seeds put the fast EMA above (1) / below (-1) the slow."""
    found: dict[int, str] = {}
    x = _date.fromisoformat(day)
    for _ in range(400):
        iso = x.isoformat()
        seed = _ema_seed(d.ema, iso)
        if seed is not None and _usable(d, iso):
            found.setdefault(1 if seed[0] >= seed[1] else -1, iso)
        if len(found) == 2:
            break
        x -= timedelta(days=1)
    return found


def _ema_scenarios(d: Definition, day: str) -> list[Scenario]:
    """Held at the fast seed, then a move across the seed state (a fresh crossover), one with it, and flat."""
    direction = d.ema[3]
    out = []
    for state, iso in sorted(_ema_days(d, day).items()):
        vix = _vix_inside(d.scenario_band(iso))
        for name, sign in (("ema_cross_up" if state < 0 else "ema_cross_down", -state),
                           ("ema_same_side_up" if state > 0 else "ema_same_side_down", state)):
            moved = OPEN * (1 + sign * EMA_MOVE / 100.0)
            path = [("09:30", OPEN), (EMA_HOLD, OPEN), (EMA_MOVED, moved), ("16:00", moved)]
            wanted = sign != state and direction in ("EITHER", "ABOVE" if sign > 0 else "BELOW")
            out.append(Scenario("%s@%s" % (name, iso), iso, path, vix, not wanted))
        out.append(Scenario("ema_no_cross@" + iso, iso, OPEN, vix, True))
    return out


def _outside_day(d: Definition) -> Optional[str]:
    """A usable session a week before the bundled dates begin."""
    x = _date.fromisoformat(md.coverage()[0]) - timedelta(days=7)
    for _ in range(60):
        if _usable(d, x.isoformat()):
            return x.isoformat()
        x -= timedelta(days=1)
    return None


def _ema_arms(d: Definition, s: Session, direction: Optional[str] = None) -> list[int]:
    """The bar-close minutes a fresh EMA crossover arms the entry (the reference model of EMA_CROSS_*).

    The fast / slow EMAs start at the session's bundled seeds (none: at the first
    5-minute close) and step on every 5-minute close (the last SPX before the
    bar's end); the state is +1 / -1 once (fast - slow) / slow x 100 is beyond
    EMA_CROSS_THRESHOLD_PCT that way, and a change of state at a bar close inside
    the entry window (in EMA_CROSS_DIRECTION, or ``direction``) arms the entry
    until the next bar close.
    """
    fast, slow, thr, want = d.ema
    want = want if direction is None else direction
    seed = _ema_seed(d.ema, s.date)
    f, w = seed if seed is not None else (None, None)
    st = None if f is None else (1 if f >= w else -1)
    arms: list[int] = []
    prev, last = None, None
    for t in s.ticks:
        if t.spx is None:
            continue
        b = t.sec // 60 // 5
        if prev is not None and b != prev and prev * 5 >= 9 * 60 + 30:
            c = last
            if f is None:
                f = w = c
            else:
                f += 2.0 / (fast + 1) * (c - f)
                w += 2.0 / (slow + 1) * (c - w)
            g = (f - w) / w * 100.0
            ns = 1 if g - thr > TOL else (-1 if -g - thr > TOL else st)
            if ns != st and st is not None and d.window[0] <= b * 5 < d.window[1] \
                    and want in ("EITHER", "ABOVE" if ns == 1 else "BELOW"):
                arms.append(b * 5)
            st = ns
        prev, last = b, t.spx
    return arms


def _atm_iv(chain, tick) -> Optional[float]:
    """The ATM 0DTE IV (annualised %) IV_SOURCE ATM_0DTE reads: the Black-Scholes IV of the ATM straddle
    on calendar time to the close (WhisperTrades' convention; ``atm_iv_reference``)."""
    if tick.spx is None or not tick.chain_ok:
        return None
    mins = tick.minutes_to_close
    k = chain.nearest(tick.spx)
    c = chain.quote(tick.spx, mins, tick.vix or 16.0, k, "call")
    p = chain.quote(tick.spx, mins, tick.vix or 16.0, k, "put")
    if c is None or p is None:
        return None
    return atm_iv_reference(tick.spx, k, c["mid"] + p["mid"], (tick.close_s - tick.sec) / 60.0)


def _bundled_gate(d: Definition, s: Session, tick, chain) -> Optional[str]:
    """Why the bundled-data and ATM IV gates refuse an entry on ``tick`` (None: they let it through)."""
    covered = _covered(s.date)
    if d.bundled and not covered and d.outside_policy == "SKIP_SESSION":
        return "%s is outside the bundled market data %s..%s (OUTSIDE_MARKET_DATA SKIP_SESSION)" % (
            (s.date,) + tuple(md.coverage()))
    if d.sma is not None and covered:
        days, mode, pct = d.sma
        sma = _sma_on(days, s.date)
        x = ((tick.spx - sma) if mode == "ABOVE" else (sma - tick.spx)) / sma * 100.0
        if x < pct - 1e-7:
            return "SPX %.2f is %+.4f%% from the %d-day SMA %.2f of %s (DAILY_SMA_MODE %s, DAILY_SMA_PCT %g)" % (
                tick.spx, (tick.spx - sma) / sma * 100.0, days, sma, s.date, mode, pct)
    if d.iv_rank is not None and covered:
        vlo, vhi = _rank_bounds(s.date)
        rank = (tick.vix - vlo) / (vhi - vlo) * 100.0
        rmin, rmax = d.iv_rank
        if (rmin is not None and rank < rmin - 1e-7) or (rmax is not None and rank > rmax + 1e-7):
            return "IV rank %.3f (VIX %.2f in the 252-day range %.2f-%.2f of %s) is outside IV_RANK %s-%s" % (
                rank, tick.vix, vlo, vhi, s.date, rmin, rmax)
    if d.iv_atm is not None:
        iv = _atm_iv(chain, tick)
        lo, hi = d.iv_atm
        if iv is None or (lo is not None and iv < lo - 1e-7) or (hi is not None and iv > hi + 1e-7):
            return "ATM IV %s is outside IV_MIN / IV_MAX %s-%s (IV_SOURCE ATM_0DTE)" % (
                "none" if iv is None else "%.3f" % iv, lo, hi)
    return None


def _scenario_design(d: Definition, sc: Scenario, s: Session, chain) -> list[str]:
    """The bundled-data scenarios probe what they are named for (a check of the scenarios themselves)."""
    out = []
    if d.ema is not None and sc.name.startswith("ema_"):
        crosses = _ema_arms(d, s, direction="EITHER")
        if sc.name.startswith("ema_cross_") != bool(crosses):
            out.append("scenario design: the reference EMA %s" % (
                "never crosses" if not crosses else "crosses at %s" % [_clock(a) for a in crosses]))
    if d.iv_atm is not None and "@atm_iv_" in sc.name:
        tick = next((t for t in s.ticks if t.sec >= d.window[0] * 60 and t.spx is not None), None)
        iv = None if tick is None else _atm_iv(chain, tick)
        lo, hi = d.iv_atm
        inside = iv is not None and not ((lo is not None and iv < lo) or (hi is not None and iv > hi))
        if inside != ("just_inside" in sc.name):
            out.append("scenario design: the ATM IV at the window start is %s (IV_MIN / IV_MAX %s-%s)" % (
                iv, lo, hi))
    return out


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------


@dataclass
class CheckResult:
    problems: list[str] = field(default_factory=list)
    trades: dict[str, int] = field(default_factory=dict)  # scenario -> trades opened
    exits: dict[str, int] = field(default_factory=dict)   # exit reason -> count (scenarios and drills)
    exercised: set = field(default_factory=set)            # exit reasons taken where their threshold was reached
    not_reached: dict[str, str] = field(default_factory=dict)  # configured exit -> why no path can reach it
    code_bytes: Optional[int] = None

    @property
    def ok(self) -> bool:
        return not self.problems


def check_strategy(sid: str, signal_type: str, parameters: dict) -> CheckResult:
    """Run checks (a)-(e) of the module docstring for one definition."""
    res = CheckResult()
    flat = import_definition(signal_type, parameters)
    problems = validate_definition(flat)
    if problems:
        res.problems += ["validate_definition: %s" % m for m in problems]
        return res
    # settings that change nothing are a definition defect; heads-ups (a counter-trend
    # dual side, the event calendar ending) are not
    res.problems += ["setting without effect: %s" % w for w in definition_warnings(flat) if "no effect" in w]
    try:
        code = generate_strategy_code(sid, flat)
    except Exception as exc:  # pragma: no cover - validate_definition agrees with generation
        res.problems.append("generation failed: %s: %s" % (type(exc).__name__, exc))
        return res
    res.code_bytes = len(code.encode("utf-8"))
    if res.code_bytes >= MAX_CODE_BYTES:
        res.problems.append("generated code is %d bytes (limit %d)" % (res.code_bytes, MAX_CODE_BYTES))
    try:
        Harness(code)
    except Exception as exc:
        res.problems.append("generated code does not parse/evaluate: %s" % exc)
        return res
    d = read_definition(sid, flat)
    books: dict[str, tuple] = {}   # structure -> (session, trade) with the most managed minutes left
    for sc in scenarios(d):
        harness = Harness(code, chain=VolScaledChain(sc.chain_scale) if sc.chain_scale != 1.0 else None,
                          expected_move=sc.em_model)
        built = sc.build()
        run = harness.run([built])
        res.trades[sc.name] = len(run.trades)
        where = "%s: " % sc.name
        res.problems += [where + "Starlark error: " + e for e in run.errors]
        res.problems += [where + m for m in _resting_problems(run)]
        res.problems += [where + m for m in _scenario_design(d, sc, built, harness.chain_model)]
        if sc.no_trades and run.trades:
            res.problems.append(where + "opened %s; nothing may open here" % [(t.label, t.opened_at) for t in run.trades])
        res.problems += [where + m for m in _check_entries(d, built, run, harness.chain_model, sc.em_model)]
        if not sc.no_trades and not d.other_gates:
            res.problems += [where + m for m in _check_signals_taken(d, built, run, harness.chain_model)]
        problems, used = _check_exits(d, run, res.exits, spx_at={t.hhmmss: t.spx for t in built.ticks})
        res.problems += [where + m for m in problems]
        res.exercised |= used
        for t in (run.trades if sc.default_market else []):
            if t.fill_price is not None and t.filled_at is not None:
                structure = d.structure_for(t.label)
                best = books.get(structure)
                if best is None or _sec(t.filled_at) < _sec(best[1].filled_at):
                    books[structure] = (built, t)
    if not any(n in ("trend_up", "trend_down", "flat", "breakout", "breakdown", "move_from_open",
                     "move_from_prior_close") or n.startswith(("daily_sma_just_beyond@", "ema_cross_"))
               for n, count in res.trades.items() if count):
        res.problems.append("never opened a trade in any scenario %s" % res.trades)
    # (e) every configured exit is driven across its threshold (see the exit drills)
    configured: dict[str, str] = {}
    why_not: dict[str, str] = {}
    for structure, (built, trade) in sorted(books.items()):
        x = Exits.of(d.p, debit=STRUCTURES[structure].effect != "credit")
        configured.update(x.reasons())
        book = Book.of(trade, structure, built)
        drills, unreachable = drills_for(x, book)
        for reason, why in unreachable.items():
            why_not.setdefault(reason, "%s: %s" % (book.describe(), why))
        for drill in drills:
            problems, used = run_drill(code, d, built, book, drill, res.exits)
            res.problems += problems
            res.exercised |= used
    for reason, setting in configured.items():
        if reason in res.exercised:
            continue
        if reason in why_not:
            res.not_reached[reason] = why_not[reason]
        else:
            res.problems.append("exit %s (%s) is configured but no scenario or drill took it at its threshold"
                                % (reason, setting))
    return res


# --- (d) entries -----------------------------------------------------------


def _range(s: Session, side: Side) -> tuple[float, float]:
    prices = [t.spx for t in s.ticks if side.start * 60 <= t.sec < side.end * 60 and t.spx is not None]
    return max(prices), min(prices)


def _closes(s: Session, size: int) -> dict[int, float]:
    """Close (last tick) of every clock-aligned ``size``-minute candle, by its start minute."""
    out: dict[int, float] = {}
    for t in s.ticks:
        if t.spx is not None:
            out[(t.sec // 60) // size * size] = t.spx
    return out


def _signal_ok(d: Definition, s: Session, side: Side, opened_min: int) -> Optional[str]:
    hi, lo = _range(s, side)
    closes = _closes(s, side.size)
    current = opened_min // side.size * side.size       # the candle in progress
    judged = [current - side.size * i for i in range(1, side.confirm + 1)]
    if any(b < side.end or b + side.size < side.first_close or b not in closes for b in judged):
        return "no %d completed %d-minute candle(s) after the range by then" % (side.confirm, side.size)
    for direction in side.directions:
        if direction == "up" and all(closes[b] > hi * (1 + side.k) + TOL for b in judged):
            return None
        if direction == "down" and all(closes[b] < lo * (1 - side.k) - TOL for b in judged):
            return None
    return ("no %s signal: the last %d close(s) %s vs range %.2f-%.2f (k=%g)"
            % ("/".join(side.directions), side.confirm, [closes[b] for b in judged], lo, hi, side.k))


def _quotes(chain: BlackScholesChain, tick, option_type: str) -> list[dict]:
    return [q for q in chain.chain(tick.spx, tick.minutes_to_close, tick.vix) if q["option_type"] == option_type]


def _nearest(candidates: list[tuple[float, float, int]]) -> set[int]:
    """Strikes with the smallest (gap, distance) key, ties within float noise."""
    if not candidates:
        return set()
    best = min(candidates)
    return {k for g, dist, k in candidates if abs(g - best[0]) <= 1e-7 and abs(dist - best[1]) <= 1e-7}


def _delta_strikes(chain, tick, option_type: str, delta: float, lo: float = 0.0, hi: float = 1.0) -> set[int]:
    """The listed strikes nearest ``delta`` (|delta|) among those with |delta| in [lo, hi] (inclusive)."""
    return _nearest([(abs(abs(q["delta"]) - delta), 0.0, q["strike"]) for q in _quotes(chain, tick, option_type)
                     if lo - TOL <= abs(q["delta"]) <= hi + TOL])


def _center(p: dict) -> Optional[tuple[str, float]]:
    """The butterfly body's ``(side, delta)`` (CENTER_CALL_DELTA / CENTER_PUT_DELTA), else None (ATM)."""
    for side in ("call", "put"):
        value = _num(p, "CENTER_%s_DELTA" % side.upper())
        if value is not None:
            return side, value
    return None


def _wing(p: dict, structure: str, side: str) -> Optional[tuple[str, float]]:
    s = side.upper()
    if p.get("LONG_%s_VALUE" % s) is not None:
        return str(p.get("LONG_%s_METHOD" % s) or "WIDTH").upper(), float(p["LONG_%s_VALUE" % s])
    if p.get("SPREAD_WIDTH_PCT") is not None and STRUCTURES[structure].family == "vertical":
        return "WIDTH_PCT", float(p["SPREAD_WIDTH_PCT"]) / 100.0
    if p.get("WING_WIDTH") is not None and STRUCTURES[structure].family in ("condor", "fly"):
        return "WIDTH", float(p["WING_WIDTH"])
    if p.get("SPREAD_WIDTH_PCT") is not None:
        return "WIDTH_PCT", float(p["SPREAD_WIDTH_PCT"]) / 100.0
    return None


def _wing_strikes(chain, tick, p: dict, structure: str, side: str, anchor: int,
                  quotes: Optional[list[dict]] = None) -> Optional[set[int]]:
    """The wing strike(s) of ``anchor``; ``quotes``: the side's chain, when the caller has it already."""
    wing = _wing(p, structure, side)
    if wing is None:
        return None
    method, value = wing
    if method == "WIDTH_PCT":
        method, value = "WIDTH", tick.spx * value
    cap = _num(p, "MAX_SPREAD_WIDTH")
    out = []
    for q in (quotes if quotes is not None else _quotes(chain, tick, side)):
        dist = anchor - q["strike"] if side == "put" else q["strike"] - anchor
        if dist <= 0 or (cap is not None and dist > cap + TOL):
            continue
        gap = {"WIDTH": dist - value, "DELTA": abs(q["delta"]) - value}.get(method, q["mid"] - value)
        out.append((abs(gap), dist, q["strike"]))
    return _nearest(out)


def _expected_move(s: Optional[Session], tick, chain, model: str) -> Optional[float]:
    """ctx.expected_move() of the harness model: the ATM straddle now ("live") or at the open ("open")."""
    if model == "open" and s is not None:
        spx, vix, mtc = s.spx_open, s.vix_open or 16.0, max((s.close_s - 9 * 3600 - 30 * 60) // 60, 0)
    else:
        spx, vix, mtc = tick.spx, tick.vix or 16.0, tick.minutes_to_close
    k = chain.nearest(spx)
    c, p = chain.quote(spx, mtc, vix, k, "call"), chain.quote(spx, mtc, vix, k, "put")
    return None if c is None or p is None else c["mid"] + p["mid"]


def _near(chain, x: float) -> set[int]:
    """The strike(s) nearest ``x`` (both on a tie within float noise)."""
    return {chain.nearest(x - 1e-6), chain.nearest(x + 1e-6)}


def _breakeven_picks(p: dict, structure: str, tick, chain, e: float) -> tuple[set, Optional[float]]:
    """``({(put, call) shorts}, gap)``: SHORT_EM_RULE BREAKEVENS by brute force.

    Every listed put / call pair (put strike <= call strike), the put and the call
    independently, each with its configured wings; the pick minimises
    |put strike - credit - (spot - e)| + |call strike + credit - (spot + e)|
    (the breakevens nearest the expected move, either side of it).
    """
    spx = tick.spx

    def spreads(side: str) -> list[tuple[int, float]]:
        out = []
        quotes = _quotes(chain, tick, side)
        for k in chain.strikes(spx):
            if not chain.is_listed(k, side, spx):
                continue
            wings = _wing_strikes(chain, tick, p, structure, side, k, quotes)
            if not wings:
                continue
            w = max(wings) if side == "put" else min(wings)
            a = chain.quote(spx, tick.minutes_to_close, tick.vix, k, side)
            b = chain.quote(spx, tick.minutes_to_close, tick.vix, w, side)
            if a is not None and b is not None:
                out.append((k, a["mid"] - b["mid"]))
        return out

    cands = []
    calls = spreads("call")
    for sp, cp in spreads("put"):
        for sc, cc in calls:
            if sp > sc:
                continue
            credit = cp + cc
            cands.append((abs(spx - sp + credit - e) + abs(sc - spx + credit - e), sp, sc))
    if not cands:
        return set(), None
    best = min(g for g, _, _ in cands)
    return {(sp, sc) for g, sp, sc in cands if g <= best + 1e-7}, best


def _strike_rule_problems(d: Definition, structure: str, anchors: dict, tick, chain, s: Optional[Session],
                          em_model: str) -> list[str]:
    """Short strikes by SHORT_*_OTM_PCT and by SHORT_EM_PCT (STRIKES / BREAKEVENS)."""
    out = []
    for side, pct in d.otm.items():
        if side not in anchors:
            continue
        want = _near(chain, tick.spx - tick.spx * pct / 100.0 if side == "put" else tick.spx + tick.spx * pct / 100.0)
        if anchors[side] not in want:
            out.append("short %s strike %d is not the strike nearest %g%% from spot %.2f %s" % (
                side, anchors[side], pct, tick.spx, sorted(want)))
    if d.em is None:
        return out
    pct, rule = d.em
    em = _expected_move(s, tick, chain, em_model)
    if em is None:
        return out + ["opened with no expected move (SHORT_EM_PCT)"]
    e = em * pct / 100.0
    if rule == "BREAKEVENS" and {"put", "call"} <= set(anchors):
        picks, gap = _breakeven_picks(d.p, structure, tick, chain, e)
        if (anchors["put"], anchors["call"]) not in picks:
            out.append("shorts %d/%d are not the BREAKEVENS pick %s (breakevens nearest spot %.2f -/+ %.2f, "
                       "the %s expected move %.2f x %g%%; gap %s)" % (
                           anchors["put"], anchors["call"], sorted(picks), tick.spx, e, em_model, em, pct, gap))
        return out
    for side in anchors:
        want = _near(chain, tick.spx - e if side == "put" else tick.spx + e)
        if anchors[side] not in want:
            out.append("short %s strike %d is not the strike nearest spot %.2f %s %.2f (the %s expected move "
                       "%.2f x %g%%) %s" % (side, anchors[side], tick.spx, "-" if side == "put" else "+", e,
                                            em_model, em, pct, sorted(want)))
    return out


def _legs_problems(d: Definition, structure: str, trade, tick, chain, s: Optional[Session] = None,
                   em_model: str = "live") -> list[str]:
    spec = STRUCTURES[structure]
    p = d.p
    session_ = s
    out = []
    legs = {}
    for action, kind, strike, qty in trade.leg_tuples:
        legs.setdefault((action, kind), []).append(strike)
    qtys = {q for _, _, _, q in trade.leg_tuples}
    shape = sorted((a, k, len(v)) for (a, k), v in legs.items())
    if trade.effect != spec.effect:
        out.append("%s opened as %s (expected %s)" % (structure, trade.effect, spec.effect))
    if len(qtys) != 1:
        out.append("unequal leg quantities %s" % trade.leg_tuples)
    sells = {k: v[0] for (a, k), v in legs.items() if a == "sell"}
    buys = {k: v[0] for (a, k), v in legs.items() if a == "buy"}
    expected_shape = {
        "pcs": [("buy", "put", 1), ("sell", "put", 1)],
        "ccs": [("buy", "call", 1), ("sell", "call", 1)],
        "put_debit_spread": [("buy", "put", 1), ("sell", "put", 1)],
        "call_debit_spread": [("buy", "call", 1), ("sell", "call", 1)],
        "long_straddle": [("buy", "call", 1), ("buy", "put", 1)],
        "long_strangle": [("buy", "call", 1), ("buy", "put", 1)],
    }.get(structure, [("buy", "call", 1), ("buy", "put", 1), ("sell", "call", 1), ("sell", "put", 1)])
    if shape != sorted(expected_shape):
        return out + ["%s legs %s do not have the %s shape" % (structure, trade.leg_tuples, structure)]
    atm = chain.nearest(tick.spx)
    if spec.family == "fly":
        anchors = {"put": sells["put"], "call": sells["call"]}
        center = _center(p)
        if center is None and not (sells["put"] == sells["call"] == atm):
            out.append("%s body %s/%s is not the ATM strike %d" % (structure, sells["put"], sells["call"], atm))
        elif center is not None:
            want = _delta_strikes(chain, tick, center[0], center[1])
            if sells["put"] != sells["call"] or sells[center[0]] not in want:
                out.append("%s body %s/%s is not the %g-delta %s strike %s" % (
                    structure, sells["put"], sells["call"], center[1], center[0], sorted(want)))
    elif structure == "long_straddle":
        anchors = {}
        if not (buys["put"] == buys["call"] == atm):
            out.append("long straddle %s/%s is not ATM %d" % (buys["put"], buys["call"], atm))
    else:
        held = sells if spec.effect == "credit" else buys
        anchors = {s: held[s] for s in spec.delta_sides}
        for s in spec.delta_sides:
            delta = _num(p, "SHORT_%s_DELTA" % s.upper())
            # SHORT_<SIDE>_DELTA_MIN / _MAX bound the strikes a credit structure sells
            lo = _num(p, "SHORT_%s_DELTA_MIN" % s.upper()) if spec.effect == "credit" else None
            hi = _num(p, "SHORT_%s_DELTA_MAX" % s.upper()) if spec.effect == "credit" else None
            bounds = (0.0 if lo is None else lo, 1.0 if hi is None else hi)
            want = _delta_strikes(chain, tick, s, delta, *bounds) if delta is not None else None
            if want is not None and anchors[s] not in want:
                out.append("%s %s strike %d is not the %g-delta strike %s%s" % (
                    "short" if spec.effect == "credit" else "bought", s, anchors[s], delta, sorted(want),
                    "" if lo is None and hi is None else " inside the delta bounds %g-%g" % bounds))
        if spec.effect == "credit":
            out += _strike_rule_problems(d, structure, anchors, tick, chain, session_, em_model)
    for s in spec.wing_sides:
        wing = (buys if spec.effect == "credit" else sells)[s]
        anchor = anchors[s]
        if (anchor - wing if s == "put" else wing - anchor) <= 0:
            out.append("%s wing %d is not beyond %d (out of the money)" % (s, wing, anchor))
            continue
        want = _wing_strikes(chain, tick, p, structure, s, anchor)
        if want is not None and wing not in want:
            out.append("%s wing %d is not the configured %s wing %s from %d" % (s, wing, _wing(p, structure, s),
                                                                                  sorted(want), anchor))
    pmin = _num(p, "PREMIUM_MIN")
    if pmin and trade.limit < pmin - TOL:
        out.append("premium %.2f is below PREMIUM_MIN %.2f" % (trade.limit, pmin))
    return out


def _exit_time(run, trade) -> tuple[Optional[str], Optional[str]]:
    """``(time, reason)`` the position's exit was taken (requested or filled); ``(None, None)`` if held.

    The request is the position's first ``exit`` log, or (a CLOSE_SHORT_ONLY get-me-out requested
    in the session's last minute, handed over whole at once) its ``exit_escalated`` log.
    """
    for name in ("exit", "exit_escalated"):
        for e in run.events:
            if e["kind"] == "log" and e.get("event") == name and e["date"] == trade.date \
                    and e["fields"].get("trade") == trade.label:
                return e["time"], e["fields"].get("reason")
    if trade.exit_reason and trade.exit_reason != "settlement":
        return trade.exit_at, trade.exit_reason
    return None, None


def _check_entries(d: Definition, s: Session, run, chain, em_model: str = "live") -> list[str]:
    out = []
    ticks = {t.hhmmss: t for t in s.ticks}
    arms = _ema_arms(d, s) if d.ema is not None else None
    trades = sorted(run.trades, key=lambda t: (t.date, _sec(t.opened_at)))
    for t in trades:
        m = _sec(t.opened_at) // 60
        tag = "%s %s %s: " % (t.label, t.date, t.opened_at)
        if Session(t.date, [], 0).weekday not in d.weekdays:
            out.append(tag + "opened on a weekday outside DAYS_OF_WEEK %s" % (d.weekdays,))
        if not d.window[0] <= m < d.window[1]:
            out.append(tag + "outside the entry window %s-%s" % (_clock(d.window[0]), _clock(d.window[1])))
        side = d.side_for(t.label)
        if d.orb:
            if side is None:
                out.append(tag + "label belongs to no enabled side")
                continue
            first = _first_signal(side.end, side.size, side.confirm, side.first_close)
            if m < first:
                out.append(tag + "before the first possible %s signal at %s (range end %s)" % (
                    side.name, _clock(first), _clock(side.end)))
            if side.cutoff is not None and m >= side.cutoff:
                out.append(tag + "at or after ORB_FADE_BEFORE %s" % _clock(side.cutoff))
            why = _signal_ok(d, s, side, m)
            if why:
                out.append(tag + why)
        tick = ticks[t.opened_at]
        lo, hi = d.vix_band
        if (lo is not None and tick.vix < lo - TOL) or (hi is not None and tick.vix > hi + TOL):
            out.append(tag + "VIX %.2f is outside the gate %s-%s" % (tick.vix, lo, hi))
        why = _bundled_gate(d, s, tick, chain)
        if why:
            out.append(tag + why)
        if arms is not None and not any(a <= m < a + 5 for a in arms):
            out.append(tag + "no fresh EMA crossover (EMA_CROSS_DIRECTION %s) armed the entry: %s" % (
                d.ema[3], "crossovers at %s" % [_clock(a) for a in arms] if arms else "none in the window"))
        for _, attr, base, what in MOVE_GATES:
            band, ref = getattr(d, attr), (s.spx_open if attr == "move_from_open" else s.prev_close)
            if band is None:
                continue
            if ref is None:
                out.append(tag + "opened without %s (%s)" % (what, _band_text(base, band)))
                continue
            move = (tick.spx - ref) / ref * 100.0
            if _outside(move, band):
                out.append(tag + "SPX moved %.3f%% from %s; %s" % (move, what, _band_text(base, band)))
        out += [tag + x for x in _legs_problems(d, d.structure_for(t.label), t, tick, chain, s, em_model)]
    by_day: dict[str, list] = {}
    for t in trades:
        by_day.setdefault(t.date, []).append(t)
    for day, ts in by_day.items():
        if d.model == "orb_dual_side":
            for side in d.sides:
                n = sum(1 for t in ts if t.label == side.name or t.label.startswith(side.name + "_"))
                if n > side.cap:
                    out.append("%s: %d %s positions, cap %d" % (day, n, side.name, side.cap))
            if d.dual_cap and len(ts) > d.dual_cap:
                out.append("%s: %d positions, MAX_VALID_TRIGGERS %d" % (day, len(ts), d.dual_cap))
            continue
        if len(ts) > d.slots:
            out.append("%s: %d positions, MAX_DAILY_TRADES %d" % (day, len(ts), d.slots))
        for prev, nxt in zip(ts, ts[1:]):
            done, _ = _exit_time(run, prev)
            if done is None:
                out.append("%s: %s opened %s while %s was still held" % (day, nxt.label, nxt.opened_at, prev.label))
            elif _sec(nxt.opened_at) <= _sec(done) or _sec(nxt.opened_at) - _sec(done) < d.gap_min * 60 - TOL:
                out.append("%s: %s opened %s, %s finished %s (MINUTES_BETWEEN_POSITIONS %g)" % (
                    day, nxt.label, nxt.opened_at, prev.label, done, d.gap_min))
    return out


def _check_signals_taken(d: Definition, s: Session, run, chain=None) -> list[str]:
    """The first open of each side is asked for on the first minute its signal holds.

    (An attempt the builder turns down because the chain prices no credit, or a
    PREMIUM wing finds no strike, counts: the entry decision was taken.) The
    bundled-data, ATM IV and EMA crossover gates must hold on that minute too.
    """
    minutes = sorted({t.sec // 60 for t in s.ticks if t.spx is not None})
    attempts = sorted((_sec(e["time"]) // 60, e["label"]) for e in run.events
                      if e["kind"] in ("open", "builder_none") and e["date"] == s.date)
    out = []
    at: dict[int, Any] = {}
    for t in s.ticks:
        if t.spx is not None:
            at.setdefault(t.sec // 60, t)
    arms = _ema_arms(d, s) if d.ema is not None else None
    model = chain if chain is not None else BlackScholesChain()

    def gates_open(m: int) -> bool:
        if arms is not None and not any(a <= m < a + 5 for a in arms):
            return False
        return _bundled_gate(d, s, at[m], model) is None

    if not d.orb:
        first_tick: dict[int, float] = {}
        for t in s.ticks:
            if t.spx is not None:
                first_tick.setdefault(t.sec // 60, t.spx)

        gated = [(attr, what) for _, attr, _, what in MOVE_GATES if getattr(d, attr) is not None]

        def moved(m: int) -> bool:
            for attr, _ in gated:
                ref = s.spx_open if attr == "move_from_open" else s.prev_close
                if ref is None or _outside((first_tick[m] - ref) / ref * 100.0, getattr(d, attr)):
                    return False
            return True

        due = next((m for m in minutes if d.window[0] <= m < d.window[1] and moved(m) and gates_open(m)), None)
        first = attempts[0][0] if attempts else None
        if due is not None and first != due:
            parts = ["the move from %s" % " and ".join(what for _, what in gated)] if gated else []
            if d.ema is not None:
                parts.append("a fresh EMA crossover")
            out.append("the entry was due at %s %s but %s" % (
                _clock(due), "(the window start)" if due == d.window[0] else "(%s)" % (
                    " and ".join(parts) or "the bundled-data and IV gates"),
                "nothing was opened" if first is None else "the first open came at %s" % _clock(first)))
        return out
    for side in d.sides:
        end = min(d.window[1], side.cutoff if side.cutoff is not None else d.window[1])
        due = next((m for m in minutes if max(d.window[0], side.end) <= m < end
                    and _signal_ok(d, s, side, m) is None and gates_open(m)), None)
        if due is None:
            continue
        opened_before = [t for t in run.trades if _sec(t.opened_at) // 60 < due]
        if d.dual_cap and len(opened_before) >= d.dual_cap:
            continue  # the combined trigger cap is used up
        mine = [m for m, label in attempts if d.side_for(label) is side]
        first = mine[0] if mine else None
        if first != due:
            out.append("the %s signal held from %s but %s" % (
                side.name, _clock(due), "nothing was opened" if first is None else "its first open came at %s"
                % _clock(first)))
    return out


# --- (e) exits ---------------------------------------------------------------

#: WhisperTrades stop sensitivity (catalog STOP_SENSITIVITY): N consecutive 10-second
#: checks, so the monitored stops must stay breached (N - 1) x 10 seconds.
_STOP_CONFIRM_S = {"SUPER_AGGRESSIVE": 0, "AGGRESSIVE": 10, "NEUTRAL": 20, "NORMAL": 20,
                   "PATIENT": 30, "SUPER_PATIENT": 40}


def _schedule(value: Any) -> tuple:
    """A graduated schedule as ``((minutes, fraction), ...)`` by minute (catalog GRADUATED_TP/SL).

    Read here from the documented forms ("(30,50),(60,25)" or [[30, 50], [60, 25]]), not with the
    generator's parser; the % keeps its sign (GRADUATED_SL steps are negative losses).
    """
    if isinstance(value, str):
        pairs = [(float(a), float(b)) for a, b in re.findall(r"\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*\)", value)]
        if not pairs and value.strip().startswith("["):
            pairs = [(float(a), float(b)) for a, b in json.loads(value)]
    else:
        pairs = [(float(a), float(b)) for a, b in (value or [])]
    return tuple(sorted((m, pct / 100.0) for m, pct in pairs))


@dataclass
class Exits:
    """The exits a definition configures (CONTRACT section 4), read from the definition."""

    pt: float
    sl: float
    method: str
    arm: float
    trail: float
    premium: float
    sds: float
    time_stop: float
    cso: bool
    confirm_s: int = 0
    schedule: tuple = ()
    exit_at: int = 0               # EXIT_TIME, seconds of the day (0 = off)
    trail_confirm_s: int = 0       # TRAIL_SENSITIVITY
    #: EARLIEST_STOP_TIME / LATEST_STOP_TIME: the monitored loss stops count from ``stop_from``
    #: up to (not including) ``stop_until``, seconds of the day (0 = open; the latest minute is inclusive)
    stop_from: int = 0
    stop_until: int = 0
    #: ITM_STOP_PCT: a short strike this far in the money (percent of spot) is a monitored loss stop
    itm: float = 0.0

    @classmethod
    def of(cls, p: dict, debit: bool) -> "Exits":
        method = str(p.get("EXIT_METHOD") or "standard").lower()
        sl = (_num(p, "STOP_LOSS_PCT", 0.0) or 0.0) / 100.0
        sens = str(p.get("STOP_SENSITIVITY") or "SUPER_AGGRESSIVE").strip().upper().replace(" ", "_")
        trail_sens = str(p.get("TRAIL_SENSITIVITY") or "SUPER_AGGRESSIVE").strip().upper().replace(" ", "_")
        schedule = ()
        if method in ("graduated_tp", "graduated_sl"):
            schedule = _schedule(p.get("GRADUATED_TP" if method == "graduated_tp" else "GRADUATED_SL"))
        return cls(pt=(_num(p, "PROFIT_TARGET_PCT", 0.0) or 0.0) / 100.0,
                   sl=0.0 if debit and sl > 1.0 else sl, method=method,
                   arm=(_num(p, "ARM_PCT", 0.0) or 0.0) / 100.0, trail=(_num(p, "TRAIL_PCT", 0.0) or 0.0) / 100.0,
                   premium=_num(p, "PREMIUM_STOP", 0.0) or 0.0,
                   sds=0.0 if debit else (_num(p, "SHORT_DELTA_STOP", 0.0) or 0.0),
                   time_stop=_num(p, "TIME_STOP_MINUTES", 0.0) or 0.0,
                   cso=_on(p, "CLOSE_SHORT_ONLY") and not debit,
                   confirm_s=_STOP_CONFIRM_S.get(sens, 0), schedule=schedule,
                   exit_at=_minute(p["EXIT_TIME"]) * 60 if p.get("EXIT_TIME") else 0,
                   trail_confirm_s=_STOP_CONFIRM_S.get(trail_sens, 0),
                   stop_from=_minute(p["EARLIEST_STOP_TIME"]) * 60 if p.get("EARLIEST_STOP_TIME") else 0,
                   stop_until=(_minute(p["LATEST_STOP_TIME"]) + 1) * 60 if p.get("LATEST_STOP_TIME") else 0,
                   itm=0.0 if debit else (_num(p, "ITM_STOP_PCT", 0.0) or 0.0))

    def stops_live(self, sec: int) -> bool:
        """The monitored loss stops are checked at this second of the day."""
        return not ((self.stop_from and sec < self.stop_from) or (self.stop_until and sec >= self.stop_until))

    @property
    def trailing(self) -> Optional[str]:
        if self.method == "trailing_profit" and self.arm and self.trail and not (self.pt and self.arm >= self.pt):
            return "trailing_profit"
        if self.method == "trailing_stop" and self.trail:
            return "trailing_stop"
        return None

    def reasons(self) -> dict[str, str]:
        """Exit reason -> the setting behind it, for every exit the definition can take."""
        out = {}
        if self.pt:
            out["profit_target"] = "PROFIT_TARGET_PCT"
        if self.method == "graduated_tp" and self.schedule:
            out["graduated_tp"] = "GRADUATED_TP"
        if self.method == "graduated_sl" and self.schedule:
            out["graduated_stop"] = "GRADUATED_SL"
            if self.sl:
                out["stop_loss"] = "STOP_LOSS_PCT (after the last GRADUATED_SL step)"
        elif self.sl:
            out["stop_loss"] = "STOP_LOSS_PCT"
        if self.trailing:
            out[self.trailing] = "ARM_PCT/TRAIL_PCT" if self.trailing == "trailing_profit" else "TRAIL_PCT"
        if self.premium:
            out["premium_target"] = "PREMIUM_STOP"
        if self.sds:
            out["short_delta_stop"] = "SHORT_DELTA_STOP"
        if self.itm:
            out["itm_stop"] = "ITM_STOP_PCT"
        if self.time_stop:
            out["time_stop"] = "TIME_STOP_MINUTES"
        if self.exit_at:
            out["exit_time"] = "EXIT_TIME"
        return out


def _in_force(schedule: tuple, mins: float) -> Optional[float]:
    """The fraction of the graduated step in force ``mins`` after the fill, ``None`` after the last.

    Step i lasts from the previous step's minute (the fill, for the first) through its own
    minute: the step with the smallest minute at or after ``mins``.
    """
    for minute, fraction in schedule:
        if mins <= minute + TOL:
            return fraction
    return None


def _itm_pct(trade, spx: Optional[float]) -> Optional[float]:
    """How far the deepest short strike is in the money, percent of ``spx`` (puts K - S, calls S - K)."""
    if spx is None or spx <= 0:
        return None
    xs = [(lg["strike"] - spx) if lg["option_type"] == "put" else (spx - lg["strike"])
          for lg in trade.original_legs if lg["direction"] == "short"]
    return max(xs) / spx * 100.0 if xs else None


def _natural_fraction(credit: bool, prem: float, mark) -> Optional[float]:
    """The profit fraction of the entry premium at the mark's natural price (what ``_manage`` compares);
    ``None`` on a mark the position cannot be priced at (no price-based exit is checked then)."""
    if mark.natural is None:
        return None
    return (prem - mark.natural) / prem if credit else (-mark.natural - prem) / prem


def _stops(x: Exits, frac: Optional[float], mark, mins: float, eps: float, itm: Optional[float] = None) -> list[str]:
    """The monitored stops breached on this mark (before any STOP_SENSITIVITY confirmation).

    Outside the EARLIEST_STOP_TIME .. LATEST_STOP_TIME window nothing is breached
    (so a STOP_SENSITIVITY confirmation starts over when the window opens).
    ``itm`` is :func:`_itm_pct` at the mark (ITM_STOP_PCT). ``frac`` is ``None`` on an unpriceable
    mark: only the delta and ITM stops can be breached then.
    """
    out = []
    if not x.stops_live(_sec(mark.time)):
        return out
    step = _in_force(x.schedule, mins) if x.method == "graduated_sl" and x.schedule else None
    if frac is None:
        pass
    elif step is not None:
        # the step in force (a negative fraction) replaces STOP_LOSS_PCT
        if frac <= step + eps:
            out.append("graduated_stop")
    elif x.sl and frac <= -x.sl + eps:
        out.append("stop_loss")
    if x.sds and mark.short_delta is not None and mark.short_delta >= x.sds - eps:
        out.append("short_delta_stop")
    if x.itm and itm is not None and itm >= x.itm - eps:
        out.append("itm_stop")
    return out


def _trail_hit(x: Exits, frac: Optional[float], peak: float, eps: float) -> bool:
    """The trail's give-back is reached on this mark (before any TRAIL_SENSITIVITY confirmation)."""
    if frac is None:
        return False
    if x.trailing == "trailing_profit":
        return peak >= x.arm - eps and frac <= peak - x.trail + eps
    if x.trailing == "trailing_stop":
        return frac <= peak - x.trail + eps
    return False


def _due(x: Exits, credit: bool, prem: float, mark, frac: Optional[float], peak: float,
         mins: float, index: int, eps: float, stops_confirmed: bool, trail_confirmed: bool = True,
         itm: Optional[float] = None) -> list[str]:
    """Exits whose threshold this mark reaches.

    ``eps`` is ``-TOL`` for "clearly reached" and ``+TOL`` for "reached, float
    noise included"; ``stops_confirmed`` / ``trail_confirmed`` say the
    monitored stops / the trail's give-back have held for STOP_SENSITIVITY /
    TRAIL_SENSITIVITY. ``frac`` (and the premium value) are read at the natural price; on an
    unpriceable mark (``frac`` None) only the time, delta and ITM exits can be due.
    """
    due = _stops(x, frac, mark, mins, eps, itm) if stops_confirmed else []
    if trail_confirmed and _trail_hit(x, frac, peak, eps):
        due.append(x.trailing)
    if frac is not None and x.method == "graduated_tp" and x.schedule:
        goal = _in_force(x.schedule, mins)
        if goal is not None and frac >= goal - eps:
            due.append("graduated_tp")
    if frac is not None and x.pt and frac >= x.pt - eps:  # on every path: checked on every tick
        due.append("profit_target")
    if frac is not None and x.premium:
        if credit and x.premium < prem - TOL and mark.natural <= x.premium + eps:
            due.append("premium_target")
        if not credit and x.premium > prem + TOL and -mark.natural >= x.premium - eps:
            due.append("premium_target")
    if x.time_stop and mins >= x.time_stop - TOL:
        due.append("time_stop")
    if x.exit_at and _sec(mark.time) >= x.exit_at:
        due.append("exit_time")
    return due


def _check_exits(d: Definition, run, tally: dict, only: Optional[set] = None,
                 spx_at: Optional[dict] = None) -> tuple[list[str], set]:
    """``(problems, exits exercised)``: every exit is taken on the first mark that reaches it.

    An exit counts as exercised when a position took it on a mark where its
    threshold was reached (a disabled or misplaced exit then shows up as a
    threshold passed without an exit, or as an exit that is never exercised).
    ``only`` limits the judgement to these trade ids; ``spx_at`` is the session's
    SPX by tick time (the ITM stop).
    """
    out: list[str] = []
    exercised: set = set()
    for t in run.trades:
        if t.fill_price is None or (only is not None and t.id not in only):
            continue
        structure = d.structure_for(t.label)
        credit = STRUCTURES[structure].effect == "credit"
        x = Exits.of(d.p, debit=not credit)
        prem = t.fill_price
        done, reason = _exit_time(run, t)
        tally[reason or "settlement"] = tally.get(reason or "settlement", 0) + 1
        tag = "%s %s: " % (t.label, t.date)
        peak, since, trail_since, seen_reason = 0.0, None, None, False
        for i, mark in enumerate(run.marks.get(t.id, [])):
            sec = _sec(mark.time)
            if done is not None and sec > _sec(done):
                break
            frac = _natural_fraction(credit, prem, mark)
            peak = peak if frac is None else max(peak, frac)
            mins = (sec - _sec(t.filled_at)) / 60.0
            itm = _itm_pct(t, (spx_at or {}).get(mark.time)) if x.itm else None
            since = (sec if since is None else since) if _stops(x, frac, mark, mins, TOL, itm) else None
            confirmed = since is not None and sec - since >= x.confirm_s - TOL
            trail_since = (sec if trail_since is None else trail_since) if _trail_hit(x, frac, peak, TOL) else None
            trail_ok = trail_since is not None and sec - trail_since >= x.trail_confirm_s - TOL
            if done is not None and mark.time == done:
                seen_reason = reason in _due(x, credit, prem, mark, frac, peak, mins, i, TOL, confirmed,
                                             trail_ok, itm)
                break
            due = _due(x, credit, prem, mark, frac, peak, mins, i, -TOL, confirmed, trail_ok, itm)
            if due:
                out.append(tag + "%s due at %s (natural cost %s on %.2f %s, profit %s) but %s" % (
                    "/".join(due), mark.time, "-" if frac is None else "%.4f" % mark.natural, prem, t.effect,
                    "-" if frac is None else "%.1f%%" % (frac * 100),
                    "no exit was taken" if done is None else "the exit came at %s" % done))
                break
        if done is not None and not seen_reason:
            out.append(tag + "exit %r at %s before its threshold was reached (definition: %s)" % (
                reason, done, {k: v for k, v in vars(x).items() if v}))
        elif done is not None:
            exercised.add(reason)
        out += [tag + m for m in _closing_legs_problems(run, t, x, done, reason)]
    return out, exercised


def _resting_problems(run) -> list[str]:
    """Every resting order is marketable when it is placed: a debit order priced at or above its legs'
    cost to close then, a credit order at or below their value (the harness records both). The live
    platform filled a take-profit resting away from the market at once, at the market
    (docs/platform_notes.md 5.7), so an order that would rest there is a defect."""
    return ["a %s at %s rests away from the market (%.2f %s; its legs' cost to close %s)" % (
        e["kind"], e["time"], e["price"], e["effect"], e.get("cost"))
        for e in run.events
        if e["kind"] in ("take_profit_order", "stop_loss_order") and e.get("marketable") is not True]


def _legs_of(event: dict) -> set:
    return {(action, kind, int(strike)) for action, kind, strike, _ in event.get("legs", [])}


def close_limit(natural: float, debit: bool) -> float:
    """The limit of a close at the natural cost to close ``natural`` (a debit book's is negative): the
    tick-grid price ($0.05 below $3.00, $0.10 from $3.00) nearest the natural price and never better --
    a credit book's cost rounded up (at least $0.05), a debit book's value rounded down."""
    v = -natural if debit else natural
    tick = 0.05 if v < 3.0 else 0.10
    p = (math.floor if debit else math.ceil)(round(v / tick, 6)) * tick
    return round(p if debit else max(p, 0.05), 2)


def _limit_problem(e: dict, debit: bool) -> Optional[str]:
    """Why the close order ``e`` is not at its natural price rounded against us (None when it is)."""
    if e.get("natural") is None:
        return "a %s at %s without a natural price for its legs" % (e["kind"], e["time"])
    want = close_limit(e["natural"], debit)
    effect = "credit" if debit else "debit"
    if e["effect"] != effect or abs(e["price"] - want) > 1e-9:
        return "a %s at %s for %.2f %s, not its natural price %.4f rounded against us (%.2f %s)" % (
            e["kind"], e["time"], e["price"], e["effect"], -e["natural"] if debit else e["natural"], want, effect)
    return None


def _closing_legs_problems(run, t, x: Exits, done: Optional[str], reason: Optional[str]) -> list[str]:
    """Every exit closes the legs the definition says.

    CLOSE_SHORT_ONLY (credit): an exit is one buy order for exactly the short
    legs, and no order before it closes a long leg (no resting target on the
    whole position); a get-me-out requested in the session's last minute
    (from CSO_LAST_MINUTE_S) has no time for that buy and is a close of every
    leg at once. Otherwise nothing rests (the live platform filled a resting
    take-profit at once, at the market): every exit, the profit target
    included, is a close of the whole position, a limit at the natural price
    (ctx.close_trade when it has none, and from CSO_LAST_MINUTE_S on, when no
    time is left for a limit).
    """
    shorts = {("buy", lg["option_type"], int(lg["strike"])) for lg in t.original_legs if lg["direction"] == "short"}
    every = {("buy" if lg["direction"] == "short" else "sell", lg["option_type"], int(lg["strike"]))
             for lg in t.original_legs}
    mine = [e for e in run.events if e.get("trade") == t.id and e["date"] == t.date
            and e["kind"] in ("take_profit_order", "stop_loss_order", "close_trade")]
    end = _sec(done) if done is not None else 24 * 3600
    at_exit = [e for e in mine if done is not None and e["time"] == done]
    before = [e for e in mine if _sec(e["time"]) < end]
    out = []
    if x.cso:
        for e in before:
            out.append("CLOSE_SHORT_ONLY: a %s at %s before any exit (%s)" % (
                e["kind"], e["time"], "every leg" if e["kind"] == "close_trade" else sorted(_legs_of(e))))
        if done is not None:
            first = at_exit[0] if at_exit else None
            if reason in CSO_LOSS_EXITS and _sec(done) >= CSO_LAST_MINUTE_S:
                if first is None or first["kind"] != "close_trade" or first.get("reason") != reason + "_escalated":
                    out.append("CLOSE_SHORT_ONLY: the %s exit at %s (the session's last minute) %s, not a close of "
                               "every leg" % (reason, done, "placed no order" if first is None else "was a %s" % (
                                   first["kind"] if first["kind"] == "close_trade" else sorted(_legs_of(first)))))
            elif first is None or first["kind"] != "take_profit_order" or _legs_of(first) != shorts:
                out.append("CLOSE_SHORT_ONLY: the %s exit at %s %s, not one buy of the short legs %s" % (
                    reason, done, "placed no order" if first is None else "was a %s of %s" % (
                        first["kind"], "every leg" if first["kind"] == "close_trade" else sorted(_legs_of(first))),
                    sorted(shorts)))
            else:
                why = _limit_problem(first, False)
                if why:
                    out.append("CLOSE_SHORT_ONLY: the buy-back of the %s exit is %s" % (reason, why))
        return out
    for e in before:
        out.append("a %s at %s on %s before any exit (an exit is decided first, then closed)" % (
            e["kind"], e["time"], "every leg" if e["kind"] == "close_trade" else sorted(_legs_of(e))))
    if done is None:
        return out
    debit = t.effect == "debit"
    first = at_exit[0] if at_exit else None
    if first is None:
        out.append("the %s exit at %s did not close the position" % (reason, done))
    elif first["kind"] == "take_profit_order" and _sec(done) >= CSO_LAST_MINUTE_S:
        out.append("the %s exit at %s (the session's last minute) placed a limit, not ctx.close_trade" % (
            reason, done))
    elif first["kind"] == "take_profit_order":
        if _legs_of(first) != every:
            out.append("the %s exit at %s closed %s, not every leg %s" % (reason, done, sorted(_legs_of(first)),
                                                                         sorted(every)))
        why = _limit_problem(first, debit)
        if why:
            out.append("the %s exit is %s" % (reason, why))
        elif (-first["natural"] < 0.05 - TOL) if debit else (first["natural"] <= TOL):
            out.append("the %s exit at %s placed a limit at %.2f for a natural price of %.4f (ctx.close_trade "
                       "then)" % (reason, done, first["price"], first["natural"]))
    elif first["kind"] != "close_trade" or first.get("reason") != reason:
        out.append("the %s exit at %s was a %s (%s), not a close of every leg" % (
            reason, done, first["kind"], first.get("reason")))
    elif _sec(done) < CSO_LAST_MINUTE_S:
        # ctx.close_trade only when no limit exists: unpriceable, a credit cost not above $0, a debit
        # value below $0.05 (or the session's last minute)
        (mark,) = [m for m in run.marks.get(t.id, []) if m.time == done] or [None]
        n = None if mark is None else mark.natural
        if n is not None and ((-n >= 0.05 - TOL) if debit else (n > TOL)):
            out.append("the %s exit at %s was handed to ctx.close_trade though it could be priced (natural %s "
                       "%.4f)" % (reason, done, "value" if debit else "cost", -n if debit else n))
    return out


# --- exit drills ---------------------------------------------------------------
#
# Market paths reach only some exits (a 2000 % stop, a trail that needs a rise
# and a give-back, a delta stop with the cost unchanged ...). A drill re-runs a
# session whose position opened, with the quotes of exactly the legs it holds
# scripted (ScriptedChain) from the fill on: its profit follows a path shaped
# to cross one configured threshold, then holds. Every configured exit must be
# exercised by a market scenario or a drill, or be reported as not reachable
# with the reason (a stop beyond the spread's maximum loss, a premium value the
# profit target always reaches first ...).

#: Marks a drill's ramp takes (fewer when the session ends sooner).
DRILL_STEPS = 20
#: How far past its threshold a drill drives the profit (fraction of the entry premium).
DRILL_OVERSHOOT = 0.10
#: The scenario and drill sessions mark once a minute.
MARK_S = 60
#: The ITM drills move SPX to ITM_STOP_PCT plus this (percent of spot), and to ITM_STOP_PCT minus ITM_SHORTFALL.
ITM_OVERSHOOT = 0.5
ITM_SHORTFALL = 0.25


def _confirm_marks(seconds: int) -> int:
    """The marks a breach must hold past the one that crosses it to satisfy a ``seconds`` confirmation."""
    return -(-int(seconds) // MARK_S) if seconds > 0 else 0


@dataclass
class Book:
    """The position a drill scripts: its legs at the fill and its profit range."""

    trade_id: int
    label: str
    date: str
    opened_at: str
    filled_at: str
    structure: str
    credit: bool
    prem: float
    legs: list                    # [(direction, option_type, strike, entry mid, entry delta)]
    lo: float                     # lowest profit fraction (the maximum loss)
    hi: float                     # highest profit fraction (the maximum profit)
    marks: int                    # managed marks left in the session after the fill
    width: Optional[float] = None  # wing distance bounding the book (points)
    spx: float = 0.0              # SPX at the fill

    @classmethod
    def of(cls, trade, structure: str, s: Session) -> "Book":
        chain = BlackScholesChain()
        tick = next(t for t in s.ticks if t.hhmmss == trade.filled_at)
        legs = []
        for lg in trade.original_legs:
            q = chain.quote(tick.spx, tick.minutes_to_close, tick.vix, lg["strike"], lg["option_type"])
            if q is None:  # not listed at this spot: the unsnapped value (as the harness marks it)
                value, delta = chain.theo(tick.spx, float(lg["strike"]), tick.minutes_to_close, tick.vix,
                                          lg["option_type"])
                q = {"mid": round(value, 4), "delta": delta}
            legs.append((lg["direction"], lg["option_type"], int(lg["strike"]), q["mid"], q["delta"]))
        credit = STRUCTURES[structure].effect == "credit"
        prem = trade.fill_price
        # (drill_chain) the drill holds a credit's longs at their fill mids, so its natural cost to close
        # cannot fall below the shorts' asks at a mid of $0 (HALF each) less those longs' bids
        floor = sum(HALF for dr, *_ in legs if dr == "short") - sum(
            round(max(m - HALF, 0.0), 4) for dr, _, _, m, _ in legs if dr == "long")
        widths = []
        for kind in ("put", "call"):
            shorts = [k for dr, ot, k, _, _ in legs if ot == kind and dr == "short"]
            longs = [k for dr, ot, k, _, _ in legs if ot == kind and dr == "long"]
            if shorts and longs:
                widths.append(abs(shorts[0] - longs[0]))
        width = max(widths) if widths else None
        if credit:
            lo, hi = (1.0 - width / prem) if width else -5.0, min(1.0, 1.0 - floor / prem)
        else:
            lo, hi = -1.0, (width / prem - 1.0) if width is not None and any(
                dr == "short" for dr, *_ in legs) else 5.0
        marks = sum(1 for t in s.ticks if t.sec > tick.sec)
        return cls(trade.id, trade.label, trade.date, trade.opened_at, trade.filled_at, structure, credit, prem,
                   legs, lo, hi, marks, width, tick.spx)

    def describe(self) -> str:
        return "%s %s opened %s for %.2f" % (self.structure, self.label, self.opened_at, self.prem)


@dataclass
class Drill:
    """Scripted marks for one held position, mark by mark from the first managed tick (then held)."""

    name: str
    profit: list                       # profit fraction of the entry premium
    delta: Optional[list] = None       # largest short |delta| (None: each short keeps its entry delta)
    spx: Optional[list] = None         # SPX from the first managed tick (None: the session's own path)


def _ramp(a: float, b: float, n: int) -> list[float]:
    return [a + (b - a) * i / n for i in range(1, n + 1)]


def drills_for(x: Exits, book: Book) -> tuple[list[Drill], dict[str, str]]:
    """The drills crossing each exit threshold ``book`` can reach, and ``{reason: why not}`` for the rest."""
    drills: list[Drill] = []
    why_not: dict[str, str] = {}
    reasons = x.reasons()
    n = min(DRILL_STEPS, book.marks - 1)
    if n < 2:
        why = "the position opened %s leaves %d managed minutes" % (book.opened_at, book.marks)
        return [], {r: why for r in reasons}
    c = book.prem
    fill = _sec(book.filled_at)

    def in_time(mark: int) -> bool:
        """Mark ``mark`` (minutes after the fill) comes before the time stop and EXIT_TIME."""
        return (not x.time_stop or mark < x.time_stop - TOL) and (not x.exit_at or fill + MARK_S * mark < x.exit_at)

    # managed minutes inside the graduated schedule: PROFIT_TARGET_PCT / STOP_LOSS_PCT
    # are drilled after it (under graduated_sl the stop loss applies only then)
    inside = int(math.floor(x.schedule[-1][0] + TOL)) if x.schedule and x.method in (
        "graduated_tp", "graduated_sl") else 0
    # rising targets: the profit fraction where each is first reached
    rising: dict[str, float] = {}
    if x.pt:
        rising["profit_target"] = x.pt
    if x.premium:
        if book.credit and x.premium < c - TOL:
            rising["premium_target"] = (c - x.premium) / c
        elif not book.credit and x.premium > c + TOL:
            rising["premium_target"] = (x.premium - c) / c
        else:
            why_not["premium_target"] = "PREMIUM_STOP %.2f is not beyond the %.2f entry premium" % (x.premium, c)
    for r in [r for r, f in rising.items() if f > book.hi + TOL]:
        why_not[r] = "needs a %.0f%% profit; the %s can gain at most %.0f%% (%g points wide)" % (
            rising.pop(r) * 100, book.structure, book.hi * 100, book.width or 0)
    upper = min([book.hi] + list(rising.values()))
    # EARLIEST_STOP_TIME after the fill: the stop drills hold their breach until the window opens
    early = max(0, -(-(x.stop_from - _sec(book.filled_at)) // MARK_S)) if x.stop_from else 0
    if early and book.marks < early + _confirm_marks(x.confirm_s) + 2:
        for r in ("stop_loss", "short_delta_stop", "itm_stop"):
            if r in reasons:
                why_not[r] = "the session ends %d minutes after the fill, before EARLIEST_STOP_TIME" % book.marks
        early = -1
    if rising:
        first = min(rising.values())
        for r, f in rising.items():
            if f > first + TOL:
                other = next(k for k, v in rising.items() if v == first)
                why_not[r] = "%s closes first (at a %.0f%% profit; %s needs %.0f%%)" % (other, first * 100, r,
                                                                                       f * 100)
        lower = [f for _, f in x.schedule if f < first + TOL] if x.method == "graduated_tp" else []
        if lower and (inside + n + 2 > book.marks or not in_time(inside + n + 1)):
            # a lower graduated step closes the ramp first, and the session ends inside the schedule
            for r in rising:
                why_not.setdefault(r, "a GRADUATED_TP step of %.0f%% closes first, and the schedule lasts "
                                      "through minute %d of the %d left" % (lower[0] * 100, inside, book.marks))
        else:
            ahead = [0.0] * inside if lower else []
            drills.append(Drill("drill_target", ahead + [0.0] + _ramp(0.0, min(book.hi, first + DRILL_OVERSHOOT), n)))
    # the fixed stop (under graduated_sl it applies after the last step only: flat until then)
    after = inside if x.method == "graduated_sl" else 0
    if x.sl and after and (after + n + 2 > book.marks or not in_time(after + n + 1) or (
            x.stop_until and fill + MARK_S * (after + n + 1) >= x.stop_until)):
        why_not["stop_loss"] = ("STOP_LOSS_PCT applies only after the last GRADUATED_SL step (minute %g), and the "
                                "position has %d managed minutes%s" % (
                                    x.schedule[-1][0], book.marks,
                                    " before LATEST_STOP_TIME" if x.stop_until else " before the close"))
    elif x.sl:
        if -x.sl < book.lo - TOL:
            why_not["stop_loss"] = ("STOP_LOSS_PCT %g needs a cost to close of %.2f; the %s costs at most "
                                    "%.2f (%g points wide)" % (x.sl * 100, c * (1 + x.sl), book.structure,
                                                               c * (1 - book.lo), book.width or 0))
        else:
            if x.trailing == "trailing_stop" and x.trail < x.sl - TOL:
                why_not["stop_loss"] = ("the trailing stop (TRAIL_PCT %g, from the entry) is always reached "
                                        "before the %g%% stop" % (x.trail * 100, x.sl * 100))
            hold = _confirm_marks(x.confirm_s)
            if n - hold < 1:
                why_not["stop_loss"] = "the session ends before STOP_SENSITIVITY confirms a breach"
            elif early >= 0:
                low = max(book.lo, -x.sl - DRILL_OVERSHOOT)
                drills.append(Drill("drill_stop", [0.0] * (after + 1) + _ramp(0.0, low, n - hold)
                                    + [low] * (hold + early)))
    # the trail: a rise, then a give-back of more than TRAIL_PCT
    m = max(1, n // 2)
    if x.trailing:
        arm = x.arm if x.trailing == "trailing_profit" else 0.0
        if upper - arm < 0.01:
            why_not[x.trailing] = "a target closes the position at a %.0f%% profit, before the trail arms at %g%%" % (
                upper * 100, arm * 100)
        else:
            peak = arm + min(0.05, (upper - arm) / 2) if x.trailing == "trailing_profit" else min(0.3, upper / 2)
            level = peak - x.trail
            if x.sl and x.method != "graduated_sl" and level <= -x.sl + TOL:
                why_not[x.trailing] = "the %g%% stop is reached before a %g-point give-back from %.0f%%" % (
                    x.sl * 100, x.trail * 100, peak * 100)
            elif level < book.lo - TOL:
                why_not[x.trailing] = "a %g-point give-back from %.0f%% exceeds the %s's maximum loss" % (
                    x.trail * 100, peak * 100, book.structure)
            elif m - _confirm_marks(x.trail_confirm_s) < 1:
                why_not[x.trailing] = "the session ends before TRAIL_SENSITIVITY confirms a give-back"
            else:
                hold = _confirm_marks(x.trail_confirm_s)
                low = max(book.lo, level - DRILL_OVERSHOOT / 2)
                drills.append(Drill("drill_trail", [0.0] + _ramp(0.0, peak, m)
                                    + _ramp(peak, low, m - hold) + [low] * hold))
        if x.trailing == "trailing_profit":
            # a give-back that peaks just below the arm: the trail must not close it
            below = x.arm - min(0.05, x.arm / 2)
            drills.append(Drill("drill_trail_unarmed", [0.0] + _ramp(0.0, below, m)
                                + _ramp(below, max(book.lo, below - x.trail - DRILL_OVERSHOOT / 2), m)))
    # the short delta stop: the delta rises, the cost stays at the entry premium
    shorts = [abs(dl) for dr, _, _, _, dl in book.legs if dr == "short"]
    if x.sds and book.credit and shorts:
        d0 = max(shorts)
        hold = _confirm_marks(x.confirm_s)
        if n - hold < 1:
            why_not["short_delta_stop"] = "the session ends before STOP_SENSITIVITY confirms a breach"
        elif early >= 0:
            top = min(1.0, x.sds + DRILL_OVERSHOOT)
            drills.append(Drill("drill_delta", [0.0] * (n + 1 + early),
                                delta=[d0] + _ramp(d0, top, n - hold) + [top] * (hold + early)))
    # the ITM stop: SPX moves through the short strike nearest the money (the cost stays at the
    # entry premium) past ITM_STOP_PCT and is held; and to ITM_SHORTFALL short of it, which must not close
    strikes = [(ot, k) for dr, ot, k, _, _ in book.legs if dr == "short"]
    if x.itm and book.credit and strikes and book.spx > 0:
        hold = _confirm_marks(x.confirm_s)
        if n - hold < 1:
            why_not["itm_stop"] = "the session ends before STOP_SENSITIVITY confirms a breach"
        elif early >= 0:
            kind, k = min(strikes, key=lambda leg: abs(leg[1] - book.spx))

            def spot(pct: float) -> float:
                return k / (1.0 + pct / 100.0) if kind == "put" else k / (1.0 - pct / 100.0)

            far, near = spot(x.itm + ITM_OVERSHOOT), spot(max(0.0, x.itm - ITM_SHORTFALL))
            drills.append(Drill("drill_itm", [0.0] * (n + 1 + early),
                                spx=[book.spx] + _ramp(book.spx, far, n - hold) + [far] * (hold + early)))
            drills.append(Drill("drill_itm_short", [0.0] * (n + 1), spx=[book.spx] + _ramp(book.spx, near, n)))
    # the stop window: a stop / delta-stop breach after LATEST_STOP_TIME, held, must not close
    if x.stop_until and book.credit and (x.sl and x.method != "graduated_sl" or x.sds):
        quiet = (x.stop_until - _sec(book.filled_at)) // MARK_S   # marks still inside the window
        if quiet >= 1 and book.marks >= quiet + 6:
            low = max(book.lo, -x.sl - DRILL_OVERSHOOT) if x.sl and x.method != "graduated_sl" else 0.0
            d0 = max([abs(dl) for dr, _, _, _, dl in book.legs if dr == "short"] or [0.0])
            top = min(1.0, x.sds + DRILL_OVERSHOOT) if x.sds else d0
            drills.append(Drill("drill_stop_after_window", [0.0] * (quiet + 1) + [low] * 5,
                                delta=[d0] * (quiet + 1) + [top] * 5))
    # the time stop: nothing moves
    if x.time_stop:
        if book.marks < x.time_stop + 2:
            why_not["time_stop"] = "the session ends %d minutes after the fill" % book.marks
        else:
            drills.append(Drill("drill_hold", [0.0] * (int(x.time_stop) + 2)))
    # the clock-time exit: nothing moves until past EXIT_TIME
    if x.exit_at:
        held = (x.exit_at - _sec(book.filled_at)) // 60
        if held < 1 or book.marks < held + 2:
            why_not["exit_time"] = "the position filled %s, %d minutes before EXIT_TIME" % (book.filled_at, held)
        else:
            drills.append(Drill("drill_hold_to_exit_time", [0.0] * (held + 2)))
    # the graduated steps: a jump across each step inside its window, and one past the last step
    if x.method in ("graduated_tp", "graduated_sl") and x.schedule:
        more, unreached = _graduated_drills(x, book, in_time)
        drills += more
        why_not.update(unreached)
    return drills, why_not


def _graduated_drills(x: Exits, book: Book, in_time) -> tuple[list[Drill], dict[str, str]]:
    """Drills for a graduated schedule (EXIT_METHOD graduated_tp / graduated_sl).

    For each step (minute m, fraction v) in force after the previous step's minute p: flat
    until the first whole managed minute k > p, then a jump just past v (held for
    STOP_SENSITIVITY under graduated_sl, inside the stop window) that must close by the
    schedule while the step is in force (k + hold <= m). A step the book cannot reach, that the
    resting PROFIT_TARGET_PCT fills first, or whose window has no such minute, is not drilled.
    Then one drill past the last step: the most demanding level is reached after the last
    minute and held, and the schedule must no longer close (only PROFIT_TARGET_PCT /
    STOP_LOSS_PCT may).
    """
    tp = x.method == "graduated_tp"
    reason = "graduated_tp" if tp else "graduated_stop"
    hold = 0 if tp else _confirm_marks(x.confirm_s)
    fill = _sec(book.filled_at)
    drills: list[Drill] = []
    skipped: list[str] = []
    prev = 0.0
    for minute, level in x.schedule:
        k = int(math.floor(prev + TOL)) + 1
        while not tp and k + hold <= minute + TOL and not all(
                x.stops_live(fill + MARK_S * j) for j in range(k, k + hold + 1)):
            k += 1
        target = min(book.hi, level + DRILL_OVERSHOOT) if tp else max(book.lo, level - DRILL_OVERSHOOT)
        step = "(%g,%g)" % (minute, level * 100)
        if k + hold > minute + TOL:
            skipped.append("%s has no managed minute inside its window%s" % (step, "" if tp else
                                                                               " and the stop window"))
        elif k + hold + 2 > book.marks or not in_time(k + hold):
            skipped.append("%s starts after the session (or a timed exit) ends" % step)
        elif (target < level - TOL) if tp else (target > level + TOL):
            skipped.append("%s is beyond the %s's range" % (step, book.structure))
        elif tp and x.pt and not x.cso and level >= x.pt - TOL:
            skipped.append("%s: the resting PROFIT_TARGET_PCT %g fills first" % (step, x.pt * 100))
        else:
            drills.append(Drill("drill_graduated_%g" % minute, [0.0] * (k - 1) + [target] * (hold + 2)))
        prev = minute
    unreached = {} if drills else {reason: "no step can be crossed while it is in force: " + "; ".join(skipped)}
    last = int(math.floor(x.schedule[-1][0] + TOL)) + 1
    if last + hold + 3 <= book.marks:
        level = max(f for _, f in x.schedule) if tp else min(f for _, f in x.schedule)
        target = min(book.hi, level + DRILL_OVERSHOOT) if tp else max(book.lo, level - DRILL_OVERSHOOT)
        drills.append(Drill("drill_graduated_after", [0.0] * (last - 1) + [target] * (hold + 3)))
    return drills, unreached


def _split(total: float, weights: list[float]) -> list[float]:
    """``total`` split over legs by ``weights``, rounded to 4 decimals, summing exactly."""
    if not weights:
        return []
    s = sum(weights)
    shares = [w / s for w in weights] if s > 0 else [1.0 / len(weights)] * len(weights)
    out = [round(total * share, 4) for share in shares[:-1]]
    return out + [round(total - sum(out), 4)]


def drill_chain(book: Book, drill: Drill, holder: dict) -> ScriptedChain:
    """A chain whose quotes of ``book``'s legs follow ``drill`` while the position is held.

    The natural cost to close (each short bought at its ask, each long sold at
    its bid: the mid +/- HALF, the bid floored at $0) is ``prem x (1 - profit)``
    (credit) or ``-prem x (1 + profit)`` (debit): the bought legs of a credit
    (sold legs of a debit) keep their mids at the fill and the other side
    carries the path, its asks (credit) or bids (debit) split over its legs by
    their mids at the fill. Short deltas stay at their
    fill values unless the drill scripts the largest one. Before the first
    managed tick, and once the position is finished, the chain is plain
    Black-Scholes.
    """
    held_side = "long" if book.credit else "short"      # fixed at the fill
    moving = [lg for lg in book.legs if lg[0] != held_side]
    # the fixed legs' bids (a credit's longs) or asks (a debit's shorts)
    fixed_total = sum(round(max(lg[3] - HALF, 0.0), 4) if book.credit else round(lg[3] + HALF, 4)
                      for lg in book.legs if lg[0] == held_side)
    biggest = max((i for i, lg in enumerate(book.legs) if lg[0] == "short"),
                  key=lambda i: abs(book.legs[i][4]), default=None)
    cache: dict[int, dict] = {}

    def at(k: float) -> Optional[dict]:
        harness = holder.get("harness")
        if harness is None or k < 0.5 or book.trade_id > len(harness.trades) \
                or harness.trades[book.trade_id - 1].status not in ("open", "closing"):
            return None
        j = min(int(round(k)) - 1, len(drill.profit) - 1)
        if j not in cache:
            f = drill.profit[j]
            # the moving legs' asks (credit) or bids (debit) add up to ``total``; their mids are HALF
            # below (credit) or above (debit)
            if book.credit:   # the shorts' mids: their asks less HALF each
                total = round(book.prem * (1.0 - f), 4) + fixed_total - HALF * len(moving)
            else:             # the longs' bids (their mids less HALF)
                total = round(book.prem * (1.0 + f), 4) + fixed_total
            mids = {(lg[2], lg[1]): lg[3] for lg in book.legs if lg[0] == held_side}
            parts = _split(total, [lg[3] for lg in moving])
            mids.update(zip([(lg[2], lg[1]) for lg in moving],
                            [p if book.credit else round(p + HALF, 4) for p in parts]))
            deltas = {}
            for i, (direction, kind, strike, _, delta) in enumerate(book.legs):
                if direction != "short":
                    continue
                if drill.delta is not None and i == biggest:
                    size = drill.delta[min(j, len(drill.delta) - 1)]
                    delta = -size if delta < 0 else size
                deltas[(strike, kind)] = delta
            cache[j] = {"mids": mids, "deltas": deltas}
        return cache[j]

    def mid_of(key):
        return lambda k: (at(k) or {}).get("mids", {}).get(key)

    def delta_of(key):
        return lambda k: (at(k) or {}).get("deltas", {}).get(key)

    keys = [(lg[2], lg[1]) for lg in book.legs]
    return ScriptedChain(mids={key: mid_of(key) for key in keys}, deltas={key: delta_of(key) for key in keys},
                         t0=book.filled_at)


def run_drill(code: str, d: Definition, s: Session, book: Book, drill: Drill, tally: dict) -> tuple[list[str], set]:
    """Run one drill on the session ``book`` opened in: ``(problems, exits exercised)``."""
    holder: dict = {}
    harness = Harness(code, chain=drill_chain(book, drill, holder))
    holder["harness"] = harness
    stop = _sec(book.filled_at) + 60 * (len(drill.profit) + 3)
    ticks = [t for t in s.ticks if t.sec <= stop]
    if drill.spx is not None:
        fill = _sec(book.filled_at)
        ticks = [t if t.sec <= fill or t.spx is None else
                 replace(t, spx=round(drill.spx[min((t.sec - fill) // MARK_S - 1, len(drill.spx) - 1)], 2))
                 for t in ticks]
    short = Session(s.date, ticks, s.spx_open, s.prev_close, s.vix_open, s.prev_vix_close)
    run = harness.run([short])
    where = "%s (%s): " % (drill.name, book.describe())
    out = [where + "Starlark error: " + e for e in run.errors] + [where + m for m in _resting_problems(run)]
    same = [t for t in run.trades if t.id == book.trade_id and t.label == book.label and t.opened_at == book.opened_at
            and t.filled_at == book.filled_at]
    if not same:
        return out + [where + "the drill did not reproduce the entry"], set()
    problems, exercised = _check_exits(d, run, tally, only={book.trade_id},
                                       spx_at={t.hhmmss: t.spx for t in ticks})
    return out + [where + m for m in problems], exercised


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

_UNIQUE = unique_definitions()


def test_the_set_has_every_canonical_strategy_and_sample():
    entries = strategy_set()
    canonical = [e for e in entries if e.where.startswith(CANONICAL.name)]
    assert len(canonical) == len(json.loads(CANONICAL.read_text(encoding="utf-8"))["strategies"])
    assert len({e.strategy_id for e in entries}) == len(entries), "strategy ids collide across files"
    assert all(e.signal_type in ENTRY_MODELS for e in entries)


#: Configured exits of the strategy set that no market path or drill can reach, by
#: strategy id (each with the reason check_strategy gives). None at present: every
#: configured exit of every canonical strategy and sample is taken at its threshold.
NOT_REACHED: dict[str, set] = {}


@pytest.mark.parametrize("entry", list(_UNIQUE.values()), ids=[e.where for e in _UNIQUE.values()])
def test_strategy_behaves_as_defined(entry):
    result = check_strategy(entry.strategy_id, entry.signal_type, plain_parameters(entry))
    assert result.ok, "\n".join([entry.where] + result.problems)
    # (a configured exit neither taken at its threshold nor explained is a problem above)
    assert set(result.not_reached) == NOT_REACHED.get(entry.strategy_id, set()), result.not_reached


_WEEK_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
_BASE = {"DAYS_OF_WEEK": _WEEK_DAYS, "ENTRY_TIME_START": "10:00", "ENTRY_TIME_END": "15:59",
         "MAX_DAILY_TRADES": 1}
_PCS = {**_BASE, "STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.2, "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 10.0}

#: (name, definition, exits that must be taken at their threshold, {exit: reason text it is not reached})
EXIT_KINDS = (
    ("time stop", {**_PCS, "TIME_STOP_MINUTES": 30}, {"time_stop"}, {}),
    ("clock-time exit", {**_PCS, "ENTRY_TIME_END": "14:00", "EXIT_TIME": "14:00"}, {"exit_time"}, {}),
    ("clock-time exit with close short only", {**_PCS, "ENTRY_TIME_END": "13:30", "EXIT_TIME": "13:30",
                                               "CLOSE_SHORT_ONLY": True}, {"exit_time"}, {}),
    ("trail confirmed for TRAIL_SENSITIVITY", {**_PCS, "EXIT_METHOD": "trailing_stop", "TRAIL_PCT": 20.0,
                                              "TRAIL_SENSITIVITY": "PATIENT"}, {"trailing_stop"}, {}),
    ("stops confirmed for STOP_SENSITIVITY", {**_PCS, "STOP_LOSS_PCT": 100.0, "SHORT_DELTA_STOP": 0.5,
                                              "STOP_SENSITIVITY": "PATIENT"}, {"stop_loss", "short_delta_stop"}, {}),
    # the drill breaches the stop at about 10:20 (held): due when the window opens, never after it closes
    ("stops inside EARLIEST_STOP_TIME .. LATEST_STOP_TIME", {**_PCS, "STOP_LOSS_PCT": 100.0,
                                                            "SHORT_DELTA_STOP": 0.5, "EARLIEST_STOP_TIME": "10:30",
                                                            "LATEST_STOP_TIME": "14:00"},
     {"stop_loss", "short_delta_stop"}, {}),
    # graduated steps: each in force from the previous step's minute through its own, none after the last
    ("graduated target", {**_PCS, "EXIT_METHOD": "graduated_tp", "GRADUATED_TP": "(30,80),(60,40),(390,20)"},
     {"graduated_tp"}, {}),
    ("graduated target, then the profit target", {**_PCS, "EXIT_METHOD": "graduated_tp", "PROFIT_TARGET_PCT": 60.0,
                                                 "GRADUATED_TP": "(30,25),(60,50)"}, {"graduated_tp", "profit_target"},
     {}),
    ("graduated stop, then the stop loss", {**_PCS, "EXIT_METHOD": "graduated_sl", "STOP_LOSS_PCT": 200.0,
                                           "GRADUATED_SL": "(30,-100),(60,-50)", "STOP_SENSITIVITY": "PATIENT"},
     {"graduated_stop", "stop_loss"}, {}),
    ("graduated stop inside the stop times", {**_PCS, "EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(45,-150),(90,-80)",
                                              "EARLIEST_STOP_TIME": "10:20", "LATEST_STOP_TIME": "14:00"},
     {"graduated_stop"}, {}),
    ("debit graduated target and stop", {**_BASE, "STRUCTURE": "call_debit_spread", "SHORT_CALL_DELTA": 0.5,
                                         "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 10.0,
                                         "EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(30,-60),(60,-40)",
                                         "STOP_LOSS_PCT": 50.0}, {"graduated_stop", "stop_loss"}, {}),
    ("debit graduated target", {**_BASE, "STRUCTURE": "call_debit_spread", "SHORT_CALL_DELTA": 0.5,
                                "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 10.0,
                                "EXIT_METHOD": "graduated_tp", "GRADUATED_TP": "(30,40),(60,20)"},
     {"graduated_tp"}, {}),
    ("close short only target", {**_PCS, "PROFIT_TARGET_PCT": 60.0, "CLOSE_SHORT_ONLY": True,
                                 "STOP_LOSS_PCT": 150.0}, {"profit_target", "stop_loss"}, {}),
    ("debit premium value and stop", {**_BASE, "STRUCTURE": "call_debit_spread", "SHORT_CALL_DELTA": 0.5,
                                      "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 10.0, "PREMIUM_STOP": 7.0,
                                      "STOP_LOSS_PCT": 50.0}, {"premium_target", "stop_loss"}, {}),
    ("long straddle target, stop and trail", {**_BASE, "STRUCTURE": "long_straddle", "PROFIT_TARGET_PCT": 50.0,
                                              "STOP_LOSS_PCT": 40.0, "EXIT_METHOD": "trailing_profit",
                                              "ARM_PCT": 20.0, "TRAIL_PCT": 10.0},
     {"profit_target", "stop_loss", "trailing_profit"}, {}),
    ("premium value behind the profit target", {**_PCS, "PROFIT_TARGET_PCT": 50.0, "PREMIUM_STOP": 0.05},
     {"profit_target"}, {"premium_target": "profit_target closes first"}),
    ("stop beyond the spread's maximum loss", {**_PCS, "STOP_LOSS_PCT": 2000.0}, set(),
     {"stop_loss": "the pcs costs at most"}),
    ("trailing stop ahead of the fixed stop", {**_PCS, "EXIT_METHOD": "trailing_stop", "TRAIL_PCT": 30.0,
                                               "STOP_LOSS_PCT": 100.0},
     {"trailing_stop"}, {"stop_loss": "is always reached before"}),
    ("ITM stop confirmed for STOP_SENSITIVITY", {**_PCS, "ITM_STOP_PCT": 1.0, "STOP_SENSITIVITY": "PATIENT"},
     {"itm_stop"}, {}),
    ("ITM stop beside the delta stop on an iron condor",
     {**_BASE, "STRUCTURE": "ic", "SHORT_PUT_DELTA": 0.2, "SHORT_CALL_DELTA": 0.2, "LONG_PUT_METHOD": "WIDTH",
      "LONG_PUT_VALUE": 10.0, "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 10.0, "ITM_STOP_PCT": 0.5,
      "SHORT_DELTA_STOP": 0.6}, {"itm_stop", "short_delta_stop"}, {}),
)


@pytest.mark.parametrize("name,definition,taken,missed", EXIT_KINDS, ids=[k[0] for k in EXIT_KINDS])
def test_every_exit_kind_is_driven_across_its_threshold(name, definition, taken, missed):
    result = check_strategy("kind", "time", definition)
    assert result.ok, "\n".join([name] + result.problems)
    assert taken <= result.exercised, (taken, result.exercised)
    assert set(result.not_reached) == set(missed), result.not_reached
    for reason, text in missed.items():
        assert text in result.not_reached[reason], result.not_reached


def _book(credit: bool = True, prem: float = 1.0, width: float = 10.0, marks: int = 300) -> Book:
    lo, hi = (1.0 - width / prem, 1.0) if credit else (-1.0, width / prem - 1.0)
    legs = [("short", "put", 4990, 2.0, -0.2), ("long", "put", 4980, 1.0, -0.1)]
    return Book(1, "primary", WEEK[0], "10:00:00", "10:00:00", "pcs" if credit else "put_debit_spread",
                credit, prem, legs, lo, hi, marks, width)


def _exits(**kw) -> Exits:
    base = dict(pt=0.0, sl=0.0, method="standard", arm=0.0, trail=0.0, premium=0.0, sds=0.0, time_stop=0.0,
                cso=False)
    return Exits(**{**base, **kw})


def test_drills_say_why_an_exit_cannot_be_reached():
    drills, why = drills_for(_exits(sl=1.0), _book(marks=2))
    assert drills == [] and "leaves 2 managed minutes" in why["stop_loss"]
    drills, why = drills_for(_exits(sl=20.0), _book(prem=1.0, width=10.0))
    assert "needs a cost to close of 21.00" in why["stop_loss"] and "at most 10.00" in why["stop_loss"]
    drills, why = drills_for(_exits(premium=1.50), _book(prem=1.0))
    assert "is not beyond the 1.00 entry premium" in why["premium_target"]
    drills, why = drills_for(_exits(pt=2.0), _book(credit=False, prem=4.0, width=10.0))
    assert "can gain at most 150%" in why["profit_target"]
    drills, why = drills_for(_exits(method="trailing_profit", arm=0.5, trail=0.2, premium=0.6), _book(prem=1.0))
    assert "before the trail arms at 50%" in why["trailing_profit"]
    drills, why = drills_for(_exits(method="trailing_profit", arm=0.5, trail=0.9, sl=0.3), _book(prem=1.0))
    assert "the 30% stop is reached before" in why["trailing_profit"]
    # everything reachable: one drill per threshold (and the give-back below the arm)
    drills, why = drills_for(_exits(pt=0.5, sl=1.0, method="trailing_profit", arm=0.3, trail=0.2, sds=0.5,
                                    time_stop=30), _book(prem=1.0))
    assert why == {} and [d.name for d in drills] == ["drill_target", "drill_stop", "drill_trail",
                                                      "drill_trail_unarmed", "drill_delta", "drill_hold"]
    # the stop window (the book fills 10:00): a breach held until 10:30 opens it; one after 14:01 is drilled
    drills, why = drills_for(_exits(sl=1.0, sds=0.5, stop_from=37800, stop_until=50460), _book(prem=1.0))
    named = {d.name: d for d in drills}
    assert why == {} and set(named) == {"drill_stop", "drill_delta", "drill_stop_after_window"}
    assert len(named["drill_stop"].profit) == DRILL_STEPS + 1 + 30 and named["drill_stop"].profit[-31] <= -1.0
    assert named["drill_delta"].delta[-1] >= 0.5 and len(named["drill_delta"].delta) == DRILL_STEPS + 1 + 30
    after = named["drill_stop_after_window"]
    assert after.profit[:242] == [0.0] * 242 and after.profit[242:] == [after.profit[-1]] * 5 \
        and after.profit[-1] <= -1.0
    drills, why = drills_for(_exits(sl=1.0, stop_from=37800), _book(prem=1.0, marks=25))
    assert drills == [] and "before EARLIEST_STOP_TIME" in why["stop_loss"]


def test_graduated_drills_cross_each_step_inside_its_window():
    """A jump across each step while it is in force (the first whole minute after the previous step's
    minute), one past the last step, and the stop loss only after the schedule."""
    sl = _exits(method="graduated_sl", sl=2.0, schedule=((30.0, -1.0), (60.0, -0.5)), confirm_s=30)
    drills, why = drills_for(sl, _book(prem=1.0))
    named = {d.name: d.profit for d in drills}
    assert why == {} and set(named) == {"drill_stop", "drill_graduated_30", "drill_graduated_60",
                                        "drill_graduated_after"}
    # step 1 from minute 1 (held for the 30 s confirmation), step 2 from minute 31, the last level from 61
    assert named["drill_graduated_30"][:1] == [-1.1] * 1 and len(named["drill_graduated_30"]) == 3
    assert named["drill_graduated_60"][:30] == [0.0] * 30 and named["drill_graduated_60"][30] == pytest.approx(-0.6)
    assert named["drill_graduated_after"][:60] == [0.0] * 60 and named["drill_graduated_after"][60] == pytest.approx(-1.1)
    # the fixed stop is drilled after minute 60 only
    assert named["drill_stop"][:61] == [0.0] * 61 and min(named["drill_stop"]) <= -2.0
    # a schedule lasting to the close leaves STOP_LOSS_PCT nothing to do
    _, why = drills_for(_exits(method="graduated_sl", sl=1.5, schedule=((30.0, -2.0), (390.0, -1.0))), _book())
    assert "applies only after the last GRADUATED_SL step (minute 390)" in why["stop_loss"]
    # a take-profit step above what the book can gain, or one the resting target fills first, is not drilled
    tp = _exits(method="graduated_tp", pt=0.5, schedule=((30.0, 0.6), (60.0, 0.3)))
    drills, why = drills_for(tp, _book(prem=1.0))
    assert {d.name for d in drills} == {"drill_target", "drill_graduated_60", "drill_graduated_after"} and why == {}
    _, why = drills_for(_exits(method="graduated_tp", schedule=((30.0, 3.0),)), _book(credit=False, prem=4.0))
    assert "(30,300) is beyond the put_debit_spread's range" in why["graduated_tp"]
    # a window without a whole managed minute is not drilled
    drills, _ = drills_for(_exits(method="graduated_tp", schedule=((30.0, 0.5), (30.5, 0.2))), _book())
    assert "drill_graduated_30.5" not in {d.name for d in drills}


def test_the_itm_drills_move_spx_through_the_short_strike():
    book = replace(_book(prem=1.0), spx=5000.0)    # short put 4990
    drills, why = drills_for(_exits(itm=2.0), book)
    named = {d.name: d for d in drills}
    assert why == {} and set(named) == {"drill_itm", "drill_itm_short"}
    far, near = named["drill_itm"].spx[-1], named["drill_itm_short"].spx[-1]
    assert (4990 - far) / far * 100 == pytest.approx(2.0 + ITM_OVERSHOOT)
    assert (4990 - near) / near * 100 == pytest.approx(2.0 - ITM_SHORTFALL)
    assert named["drill_itm"].spx[0] == 5000.0 and set(named["drill_itm"].profit) == {0.0}
    # a debit structure has no short strike at risk; a call side is ITM above its strike
    assert drills_for(_exits(itm=2.0), replace(book, credit=False))[0] == []
    call = replace(book, legs=[("short", "call", 5010, 2.0, 0.2), ("long", "call", 5020, 1.0, 0.1)])
    top = {d.name: d for d in drills_for(_exits(itm=2.0), call)[0]}["drill_itm"].spx[-1]
    assert (top - 5010) / top * 100 == pytest.approx(2.0 + ITM_OVERSHOOT)


#: Each filter's probes (scenario name parts) on both sides of its bounds.
_PROBES = (("sma", ("daily_sma_just_beyond@", "daily_sma_just_short@", "daily_sma_wrong_side@")),
           ("iv_rank", ("@iv_rank_just_inside_", "@iv_rank_just_outside_")),
           ("iv_atm", ("@atm_iv_just_inside_", "@atm_iv_just_outside_")),
           ("ema", ("ema_cross_up@", "ema_cross_down@", "ema_same_side_", "ema_no_cross@")),
           ("em", ("@em_open",)), ("otm", ("trend_up",)))


def test_every_bundled_data_filter_and_strike_rule_is_probed():
    seen = set()
    for e in _UNIQUE.values():
        d = read_definition(e.strategy_id, import_definition(e.signal_type, plain_parameters(e)))
        names = [sc.name for sc in scenarios(d)]
        for attr, probes in _PROBES:
            if getattr(d, attr):
                seen.add(attr)
                for probe in probes:
                    assert any(probe in n for n in names), (e.where, probe)
        if d.bundled:
            assert any("@outside_market_data_" in n for n in names), e.where
            # the daily-SMA probes run on three bundled dates (a year apart)
            if d.sma:
                assert len({n.split("@")[1] for n in names if n.startswith("daily_sma_")}) == 3, e.where
    assert seen == {attr for attr, _ in _PROBES}


def test_the_reference_ema_arms_on_a_fresh_crossover_only():
    d = read_definition("x", import_definition("trend", {**_BASE, "STRUCTURE": "long_straddle", "ENTRY_TIME_START":
                                                         "09:45", "EMA_CROSS_FAST": 20, "EMA_CROSS_SLOW": 40,
                                                         "EMA_CROSS_THRESHOLD_PCT": 0.05}))
    states = _ema_days(d, WEEK[0])
    assert set(states) == {1, -1}
    for state, iso in states.items():
        f0, w0 = _ema_seed(d.ema, iso)
        assert (f0 >= w0) == (state == 1)
        across = session(iso, [("09:30", f0), ("10:30", f0), ("11:00", f0 * (1 - state * 0.015)),
                               ("16:00", f0 * (1 - state * 0.015))])
        arms = _ema_arms(d, across)
        assert len(arms) == 1 and 630 < arms[0] <= 960, arms
        assert _ema_arms(replace(d, ema=d.ema[:3] + ("ABOVE" if state == 1 else "BELOW",)), across) == []
        assert _ema_arms(d, session(iso, f0)) == []
    # outside the bundled dates the EMAs start at the first 5-minute close (OUTSIDE_MARKET_DATA TRADE)
    assert _ema_seed(d.ema, "2021-04-19") is None


def test_every_file_imports_without_errors(api):
    for path in [CANONICAL] + sorted(p for p in CANONICAL.parent.glob("*.json") if p != CANONICAL):
        payload = json.loads(path.read_text(encoding="utf-8"))
        response = api.post("/api/strategies/import", json=payload)
        assert response.status_code == 200, (path.name, response.text)
        body = response.json()
        assert body["errors"] == [] and body["imported"] == len(payload["strategies"]), (path.name, body)


#: Above this many sweep combinations only the per-axis points and the corners of the
#: swept box are checked (every pairwise constraint is monotone in each parameter).
MAX_SWEEP_COMBINATIONS = 20000


def sweep_combinations(axes: list[tuple[str, list]]) -> Iterable[dict]:
    """Every combination of the swept values (or the per-axis points plus the corners)."""
    names = [n for n, _ in axes]
    if math.prod(max(1, len(points)) for _, points in axes) <= MAX_SWEEP_COMBINATIONS:
        for combo in itertools.product(*(points for _, points in axes)):
            yield dict(zip(names, combo))
        return
    for name, points in axes:
        for point in points:
            yield {name: point}
    for corner in itertools.product(*((min(p), max(p)) for _, p in axes)):
        yield dict(zip(names, corner))


def _axes(entry: Entry) -> list[tuple[str, list]]:
    return [(n, sweep_points(v["sweep"])) for n, v in entry.parameters.items()
            if isinstance(v, dict) and (v.get("sweep") or {}).get("enabled")]


def swept_entries() -> list[Entry]:
    return [e for e in strategy_set() if _axes(e)]


def sweep_problems(entry: Entry) -> list[str]:
    """Every combination of a sample's swept values must be a valid definition.

    (A combination may still report a setting without effect, for example the
    specification's PROFIT_TARGET_PCT 50 at its 50% trailing arm: that point runs
    without the trail, and validation says so.)
    """
    base = plain_parameters(entry)
    first: dict[str, dict] = {}
    for change in sweep_combinations(_axes(entry)):
        for problem in validate_definition(import_definition(entry.signal_type, {**base, **change})):
            first.setdefault(problem, change)
    return ["%s %s: %s" % (entry.where, change, problem) for problem, change in first.items()]


@pytest.mark.parametrize("entry", swept_entries(), ids=lambda e: e.where)
def test_every_sweep_combination_is_a_valid_definition(entry):
    assert sweep_problems(entry) == []


def test_a_sweep_crossing_a_constraint_is_reported():
    """VIX_MIN / VIX_MAX sweeps whose combination (20, 15) can never trade (CLEAN-11)."""
    entry = next(e for e in swept_entries() if e.strategy_id == "sweep_pcs_vix_filtered_0dte")
    params = dict(entry.parameters)
    params["VIX_MIN"] = {**params["VIX_MIN"], "sweep": {"enabled": True, "values": [10.0, 20.0]}}
    params["VIX_MAX"] = {**params["VIX_MAX"], "sweep": {"enabled": True, "values": [15.0, 25.0]}}
    problems = sweep_problems(Entry(entry.where, entry.strategy_id, entry.signal_type, params))
    assert any("'VIX_MIN': 20.0, 'VIX_MAX': 15.0" in m and "VIX_MIN=20 must be below VIX_MAX=15" in m
               for m in problems), problems


def test_large_sweeps_are_checked_on_every_axis_point_and_every_corner():
    axes = [("A", list(range(30))), ("B", list(range(30))), ("C", list(range(30)))]
    combos = list(sweep_combinations(axes))
    assert len(combos) == 90 + 8
    assert {"A": 29, "B": 0, "C": 29} in combos and {"B": 17} in combos
    assert len(list(sweep_combinations(axes[:2]))) == 900


# ---------------------------------------------------------------------------
# The check catches defective code (each generated text is changed the way an
# audited defect would have written it)
# ---------------------------------------------------------------------------

#: ``_natural``'s pricing of one leg (a short at its ask, a long at its bid), and the same at the mid
_NATURAL_LEG = ("                c += max(o.ask or 0.0, o.mid) * q if s else "
                "-min(o.mid if o.bid == None else o.bid, o.mid) * q\n")
_MID_LEG = "                c += o.mid * q if s else -o.mid * q\n"

#: (defect, strategy id, generated text, replacement(s), a problem the check must report)
CODE_DEFECTS = (
    ("ORB signal gate removed", "orb_iron_condor",
     {'    if ctx.state["orb_sig"] == None:\n        return\n': ""}, "inside_day: opened"),
    ("ORB range tracked past ORB_RANGE_END", "orb_iron_condor",
     {"if m >= 571 and m < 585:": "if m >= 571 and m < 600:"}, "breakout: the orb signal held from"),
    ("inverted dual-side range window (ORB-3)", "orb_vix_pcs_v1",
     {"if m >= 571 and m < 600:": "if m >= 605 and m < 600:"}, "the lower signal held from"),
    ("MOVE_FROM_OPEN_MAX read as a fraction, 100x too small (ENTRY-15)", "ccs_25_60_open",
     {"MOVE_FROM_OPEN_MAX = -0.2\n": "MOVE_FROM_OPEN_MAX = -0.002\n"}, "MOVE_FROM_OPEN_MAX is -0.2%"),
    ("every weekday allowed", "whisper_monday_vix_filter_pcs",
     {"_ALLOWED_WEEKDAYS = [0]\n": "_ALLOWED_WEEKDAYS = [0, 1, 2, 3, 4]\n", ', "days": [0]}': "}"},
     "@disallowed_weekday: opened"),
    ("VIX_MAX gate dropped", "orb_vix_pcs_v1",
     {"    if ctx.cmp(vix, VIX_MAX) > 0:\n        return\n": ""}, "@vix_above_max: opened"),
    ("sequential slot check bypassed", "sequential_theta_harvest",
     {'elif _slot_free(ctx, "primary_2", "primary"):': "elif True:"}, "while primary was still held"),
    ("cooldown between positions dropped", "sequential_theta_harvest",
     {"MIN_ENTRY_GAP = 60\n": "MIN_ENTRY_GAP = 0\n"}, "(MINUTES_BETWEEN_POSITIONS 60)"),
    ("wrong wing width", "orb_iron_condor",
     {"LONG_PUT_VALUE = 5.0\n": "LONG_PUT_VALUE = 10.0\n"}, "is not the configured"),
    # (G9: the defects below edit the header constant the code reads, or the expression reading it)
    ("short strike at the wrong delta", "pcs_vix_filtered_0dte",
     {"SHORT_PUT_DELTA = 0.2\n": "SHORT_PUT_DELTA = 0.3\n"}, "is not the 0.2-delta strike"),
    ("short strike read off a shifted delta", "pcs_vix_filtered_0dte",
     {'find_strike_by_delta("put", SHORT_PUT_DELTA)': 'find_strike_by_delta("put", SHORT_PUT_DELTA + 0.1)'},
     "is not the 0.2-delta strike"),
    ("wing width read from the wrong value", "orb_iron_condor",
     {'"WIDTH", LONG_PUT_VALUE, None)': '"WIDTH", LONG_PUT_VALUE * 2, None)'}, "is not the configured"),
    ("stop loss disabled", "pcs_vix_filtered_0dte",
     {"STOP_LOSS_PCT = 200.0\n": "STOP_LOSS_PCT = 10000.0\n"}, "stop_loss due at"),
    ("profit target taken early", "pcs_vix_filtered_0dte",
     {"PROFIT_TARGET_PCT = 25.0\n": "PROFIT_TARGET_PCT = 10.0\n"}, "'profit_target' at"),
    ("trailing stop disabled", "lib_dadley_flytrap",
     {"TRAIL_PCT = 55.0\n": "TRAIL_PCT = 5055.0\n"}, "trailing_stop due at"),
    ("trailing stop too tight", "lib_dadley_flytrap",
     {"TRAIL_PCT = 55.0\n": "TRAIL_PCT = 25.0\n"}, "exit 'trailing_stop' at"),
    ("trailing profit never arms", "pcs_10_40_mf_am",
     {"ctx.cmp(peak, ARM_PCT / 100.0) >= 0": "ctx.cmp(peak, ARM_PCT / 100.0 + 50) >= 0"},
     "trailing_profit due at"),
    ("trailing profit never arms (dual-side specification)", "orb_vix_pcs_v1",
     {"ARM_PCT = 50.0\n": "ARM_PCT = 5050.0\n"}, "trailing_profit due at"),
    ("trailing profit arms at 5% instead of 50%", "orb_vix_pcs_v1",
     {"ARM_PCT = 50.0\n": "ARM_PCT = 5.0\n"}, "exit 'trailing_profit' at"),
    ("ORB credit stop disabled", "whisper_orb_pcs_35d_1100",
     {"STOP_LOSS_PCT = 200.0\n": "STOP_LOSS_PCT = 5000.0\n"}, "stop_loss due at"),
    ("orb_fade stop disabled", "orb_fade_credit_spread",
     {"STOP_LOSS_PCT = 150.0\n": "STOP_LOSS_PCT = 5000.0\n"}, "stop_loss due at"),
    ("debit stop disabled", "orb_up_call_debit",
     {"STOP_LOSS_PCT = 50.0\n": "STOP_LOSS_PCT = 500.0\n"}, "stop_loss due at"),
    ("2000% stop disabled", "lib_230_0dte_put",
     {"STOP_LOSS_PCT = 2000.0\n": "STOP_LOSS_PCT = 20000.0\n"}, "stop_loss due at"),
    ("profit target 10 points late", "pcs_vix_filtered_0dte",
     {"PROFIT_TARGET_PCT = 25.0\n": "PROFIT_TARGET_PCT = 35.0\n"}, "profit_target due at"),
    ("profit target 7 points late", "pcs_vix_filtered_0dte",
     {"PROFIT_TARGET_PCT = 25.0\n": "PROFIT_TARGET_PCT = 32.0\n"}, "profit_target due at"),
    ("profit target 7 points early", "pcs_vix_filtered_0dte",
     {"PROFIT_TARGET_PCT = 25.0\n": "PROFIT_TARGET_PCT = 18.0\n"}, "exit 'profit_target' at"),
    ("debit profit target 10 points late", "orb_down_put_debit",
     {"PROFIT_TARGET_PCT = 50.0\n": "PROFIT_TARGET_PCT = 60.0\n"}, "profit_target due at"),
    ("short delta stop disabled", "whisper_benchmark_1100_pcs",
     {"SHORT_DELTA_STOP = 0.65\n": "SHORT_DELTA_STOP = 5.0\n"}, "short_delta_stop due at"),
    ("profit premium value moved from $0.05 to $0.60", "ccs_25_60_open",
     {"PREMIUM_STOP = 0.05\n": "PREMIUM_STOP = 0.6\n"}, "exit 'premium_target' at"),
    # (at the natural price a cost to close of $0.05 is the floor of this pcs, whose wing bids $0: its
    # drill reaches the value exactly, so the check reports the exit as never taken at its threshold)
    ("profit premium value disabled", "whisper_benchmark_1300_pcs",
     {"PREMIUM_STOP = 0.05\n": "PREMIUM_STOP = -1.0\n"},
     "exit premium_target (PREMIUM_STOP) is configured but no scenario or drill took it at its threshold"),
    # rework round 2: the bounds, windows and exits the earlier scenarios could not tell apart
    ("VIX_MIN 2 points high", "pcs_vix_filtered_0dte",
     {"VIX_MIN = 10.0\n": "VIX_MIN = 12.0\n"}, "@vix_just_above_min: the entry was due"),
    ("VIX_MAX 3 points low", "ccs_vix_iv_dual_filter",
     {"VIX_MAX = 25.0\n": "VIX_MAX = 22.0\n"}, "@vix_just_below_max: the entry was due"),
    ("MOVE_FROM_OPEN_MAX -0.3 for -0.2", "ccs_25_60_open",
     {"MOVE_FROM_OPEN_MAX = -0.2\n": "MOVE_FROM_OPEN_MAX = -0.3\n"}, "(the move from the open) but nothing was opened"),
    # G1: signed, inclusive bands; 0 is a bound
    ("MOVE_FROM_OPEN_MAX made exclusive (the bound itself refused)", "ccs_25_60_open",
     {"ctx.cmp(mo, MOVE_FROM_OPEN_MAX) > 0": "ctx.cmp(mo, MOVE_FROM_OPEN_MAX) >= 0"},
     "move_from_open@max_at_bound: the entry was due"),
    ("MOVE_FROM_OPEN_MIN 0.3 read as 0.2 (enters 0.1 points early)", "whisper_call_debit_1000_up03",
     {"MOVE_FROM_OPEN_MIN = 0.3\n": "MOVE_FROM_OPEN_MIN = 0.2\n"}, "move_from_open@min_just_outside: opened"),
    ("the lower end of the open band dropped", "lib_dadley_flytrap",
     {"    if ctx.cmp(mo, MOVE_FROM_OPEN_MIN) < 0:\n        return\n": ""}, "move_from_open@min_far_outside: opened"),
    ("'Max % From Close 0.00%' treated as off", "pcs_10_40_mf_am",
     {"    if ctx.cmp(mc, MOVE_FROM_PRIOR_CLOSE_MAX) > 0:\n        return\n": ""},
     "move_from_prior_close@max_just_outside: opened"),
    ("the prior-close move read with its sign flipped", "pcs_10_40_mf_am",
     {"mc = (spx - pc) / pc * 100.0": "mc = (pc - spx) / pc * 100.0"}, "move_from_prior_close@max_just_outside: opened"),
    # G2 / G4: delta bounds and the body delta
    ("SHORT_PUT_DELTA_MAX 0.11 read as 0.06", "pcs_10_40_mf_am",
     {"SHORT_PUT_DELTA_MAX = 0.11\n": "SHORT_PUT_DELTA_MAX = 0.06\n"}, "inside the delta bounds 0.05-0.11"),
    # (the ATM strike and the 0.51-delta call coincide on the model chain: the body is moved to 0.7)
    ("the body at the 0.7-delta call instead of the 0.51-delta call", "lib_dadley_flytrap",
     {"CENTER_CALL_DELTA = 0.51\n": "CENTER_CALL_DELTA = 0.7\n"}, "is not the 0.51-delta call strike"),
    # G3: the monitored-stop window
    ("LATEST_STOP_TIME ignored (stops checked to the close)", "delta_targeted_ic",
     {"live = _sec(ctx) < 55860": "live = True"}, "drill_stop_after_window"),
    ("FOMC decision day traded", "orb_pcs_30_60",
     {'"2025-01-29", ': ""}, "@event_blackout_2025-01-29: opened"),
    ("FOMC event-day blackout a day too wide", "orb_pcs_30_60",
     {'"2025-01-29", ': '"2025-01-28", "2025-01-29", "2025-01-30", '},
     "@event_window_edge_2025-01-28: the orb signal held from"),
    ("EXIT_TIME ignored", "orb_iron_condor",
     {">= 56700:  # EXIT_TIME 15:45": ">= 99999:  # EXIT_TIME 15:45"}, "exit_time due at 15:45:00"),
    ("close short only exit closes every leg", "whisper_monday_60t40_pcs",
     {"[now, why, _close_shorts(ctx, trade),": "[now, why, ctx.close_trade(trade, why),"},
     "was a close_trade of every leg, not one buy of the short legs"),
    ("close short only buys back the shorts in the session's last minute (no time left to escalate)",
     "ic_0355", {"    late = now >= ": "    late = False and now >= "}, "(the session's last minute) was a [("),
    ("STOP_SENSITIVITY confirmation dropped", "whisper_monday_vix_filter_pcs",
     {"if _sec(ctx) - seen[label] < 10:": "if _sec(ctx) - seen[label] < 0:"}, "exit 'stop_loss' at"),
    ("TRAIL_SENSITIVITY confirmation dropped", "orb_pcs_30_60",
     {"_sec(ctx) - tseen[label] >= 20:": "_sec(ctx) - tseen[label] >= 0:"}, "exit 'trailing_profit' at"),
    ("TRAIL_SENSITIVITY confirmation too slow", "orb_pcs_30_60",
     {"_sec(ctx) - tseen[label] >= 20:": "_sec(ctx) - tseen[label] >= 80:"}, "trailing_profit due at"),
    # the live-run defect: the profit target placed as a limit resting at the target right after the
    # fill (the platform filled it at once, at the market)
    ("profit target resting away from the market", "sequential_theta_harvest",
     {'    if why == None and fraction != None and ctx.cmp(fraction, PROFIT_TARGET_PCT / 100.0) >= 0:\n'
      '        why = "profit_target"\n':
      '    if not ctx.state["closing"].get(label, False):\n'
      '        legs = []\n'
      '        for p in trade.legs:\n'
      '            legs.append(ctx.leg(p.instrument, "buy" if p.direction == "short" else "sell", p.quantity))\n'
      '        tp = ctx.snap_to_tick(prem * (1.0 - PROFIT_TARGET_PCT / 100.0))\n'
      '        if ctx.take_profit_order(trade, legs, tp, "debit") != None:\n'
      '            ctx.state["closing"][label] = True\n'},
     "rests away from the market"),
    ("profit target dropped", "zero_dte_breakeven_ic",
     {'    if why == None and fraction != None and ctx.cmp(fraction, PROFIT_TARGET_PCT / 100.0) >= 0:\n'
      '        why = "profit_target"\n': ""}, "profit_target due at"),
    # exits decided and closed at the bid / ask (the natural price), not at the mids
    ("exits decided at the mids", "pcs_vix_filtered_0dte",
     {_NATURAL_LEG: _MID_LEG}, "exit 'profit_target' at"),
    ("exits decided at the mids (debit)", "orb_down_put_debit", {_NATURAL_LEG: _MID_LEG}, "exit 'profit_target' at"),
    ("the close rounded to the nearest tick, a tick better than the natural price", "delta_targeted_ic",
     {"            if ctx.cmp(p, c) < 0:\n"
      "                p = ctx.snap_to_tick(p + (0.10 if ctx.cmp(p, 3.0) >= 0 else 0.05))\n": ""},
     "rounded against us"),
    ("the close handed to ctx.close_trade (the market) while it can be priced", "delta_targeted_ic",
     {'            ok = ctx.take_profit_order(trade, n[1], p, "debit") != None\n': "            ok = False\n"},
     "was handed to ctx.close_trade though it could be priced"),
    ("a limit for an exit in the session's last minute (no time left to escalate it)", "whisper_pcs_1540_vix_gate",
     {" and not _late(ctx):": ":"}, "(the session's last minute) placed a limit"),
    ("the close short only buy-back at the mids", "whisper_monday_60t40_pcs", {_NATURAL_LEG: _MID_LEG},
     "rounded against us"),
    # bundled market data (DAILY_SMA_*, IV_RANK_*, EMA_CROSS_*, OUTSIDE_MARKET_DATA), the ATM IV,
    # the OTM / expected-move strikes and the ITM stop
    ("daily SMA gate dropped", "pcs_price_vs_sma_pullback",
     {"    if ctx.cmp((sma - spx) / sma * 100.0, DAILY_SMA_PCT) < 0:\n        return\n": ""},
     "daily_sma_just_short@2025-04-21: opened"),
    ("DAILY_SMA_PCT 0.5 read as 0.48", "pcs_price_vs_sma_pullback",
     {"DAILY_SMA_PCT = 0.5\n": "DAILY_SMA_PCT = 0.48\n"}, "daily_sma_just_short@2025-04-21: opened"),
    ("DAILY_SMA_PCT 0.5 read as 0.52", "pcs_price_vs_sma_pullback",
     {"DAILY_SMA_PCT = 0.5\n": "DAILY_SMA_PCT = 0.52\n"}, "daily_sma_just_beyond@2025-04-21: the entry was due"),
    ("the daily SMA read on the wrong side (BELOW for ABOVE)", "whisper_iron_condor_narrow_135pm",
     {"ctx.cmp((spx - sma) / sma * 100.0, DAILY_SMA_PCT)": "ctx.cmp((sma - spx) / sma * 100.0, DAILY_SMA_PCT)"},
     "(the window start) but nothing was opened"),
    ("the 8-day SMA taken over 7 closes", "whisper_iron_condor_narrow_135pm",
     {"slot, 3, 200000, 8)": "slot, 3, 200000, 7)", "sma / 800.0": "sma / 700.0"}, "daily_sma_just_"),
    ("the daily SMA of a breakout ignored", "whisper_orb_pcs_35d_1100",
     {"DAILY_SMA_PCT = 0.01\n": "DAILY_SMA_PCT = -5.0\n"}, "daily_sma_just_short@2025-04-21: opened"),
    ("IV_RANK_MAX gate dropped", "ccs_iv_rank_breakout",
     {"    if ctx.cmp(ivr, IV_RANK_MAX) > 0:\n        return\n": ""}, "@iv_rank_just_outside_max: opened"),
    ("IV_RANK_MIN 30 read as 31", "ccs_iv_rank_breakout",
     {"IV_RANK_MIN = 30.0\n": "IV_RANK_MIN = 31.0\n"}, "@iv_rank_just_inside_min: the entry was due"),
    ("IV_RANK_MAX 20 read as 21", "whisper_monday_vix_filter_pcs",
     {"IV_RANK_MAX = 20.0\n": "IV_RANK_MAX = 21.0\n"}, "@iv_rank_just_outside_max: opened"),
    ("the ATM IV read as the VIX", "ccs_vix_iv_dual_filter",
     {"iv = _atm_iv(ctx)  # IV_SOURCE ATM_0DTE": "iv = vix  # IV_SOURCE ATM_0DTE"},
     "@atm_iv_just_outside_max: opened"),
    ("IV_MAX 37 read as 40", "whisper_iron_condor_narrow_135pm",
     {"IV_MAX = 37.0\n": "IV_MAX = 40.0\n"}, "@atm_iv_just_outside_max: opened"),
    ("IV_MIN gate dropped", "ccs_iv_rank_breakout",
     {"    if ctx.cmp(iv, IV_MIN) < 0:\n        return\n": ""}, "@atm_iv_just_outside_min: opened"),
    ("EMA crossover gate dropped", "mech_ema_crossover_straddle",
     {'    if ctx.state["xarm"] == None:  # no fresh EMA crossover\n        return\n': "",
      '    if xn != ctx.state["xarm"]:  # it opened one already\n        return\n': ""},
     "ema_no_cross@2025-04-21: opened"),
    ("only upward EMA crossovers arm the entry", "mech_ema_crossover_straddle",
     {"    if ns != st and st != None and": "    if ns == 1 and ns != st and st != None and"},
     "ema_cross_down@2025-04-15: the entry was due"),
    ("the bundled dates ignored (OUTSIDE_MARKET_DATA SKIP_SESSION)", "ccs_iv_rank_breakout",
     {'    if not ctx.state["md_ok"]:  # outside the bundled market data (OUTSIDE_MARKET_DATA)\n        return\n': ""},
     "@outside_market_data_2022-05-09: "),
    ("the put OTM distance halved", "ccs_iv_rank_breakout",
     {"spx * SHORT_PUT_OTM_PCT / 100.0": "spx * SHORT_PUT_OTM_PCT / 200.0"}, "is not the strike nearest 1% from spot"),
    ("the expected move halved", "zero_dte_breakeven_ic",
     {"e = em * SHORT_EM_PCT / 100.0": "e = em * SHORT_EM_PCT / 200.0"}, "are not the BREAKEVENS pick"),
    ("the BREAKEVENS search stops after two candidates", "zero_dte_breakeven_ic",
     {"        out.append(j)\n": "        out.append(j)\n        if len(out) == 2:\n            break\n"},
     "are not the BREAKEVENS pick"),
    ("the BREAKEVENS search steps both shorts out together", "zero_dte_breakeven_ic",
     {"        for j in range(s, len(cc)):\n": "        for j in range(cp.index(a), min(cp.index(a) + 1, len(cc))):\n"},
     "are not the BREAKEVENS pick"),
    ("the BREAKEVENS pair window skips calls a put can pick", "zero_dte_breakeven_ic",
     {"        xt = x - t\n": "        xt = x - t + 5.0\n"}, "are not the BREAKEVENS pick"),
    ("ITM stop disabled", "pcs_price_vs_sma_pullback",
     {"ITM_STOP_PCT = 2.0\n": "ITM_STOP_PCT = 200.0\n"}, "itm_stop due at"),
    ("ITM stop half a point early", "pcs_price_vs_sma_pullback",
     {"ITM_STOP_PCT = 2.0\n": "ITM_STOP_PCT = 1.5\n"}, "exit 'itm_stop' at"),
)


@pytest.mark.parametrize("defect,sid,changes,wanted", CODE_DEFECTS, ids=[d[0] for d in CODE_DEFECTS])
def test_the_check_catches_defective_code(defect, sid, changes, wanted, monkeypatch):
    entry = next(e for e in _UNIQUE.values() if e.strategy_id == sid)
    real = generate_strategy_code

    def defective(strategy_id, params):
        code = real(strategy_id, params)
        for old, new in changes.items():
            assert old in code, "the defect does not apply: %r is not in the generated code" % old
            code = code.replace(old, new)
        return code

    # (the problems are in the message, so a failure says whether the clean code or the defect check failed)
    clean = check_strategy(sid, entry.signal_type, plain_parameters(entry)).problems
    assert not clean, ("the clean code already fails", defect, clean[:4])
    monkeypatch.setitem(globals(), "generate_strategy_code", defective)
    problems = check_strategy(sid, entry.signal_type, plain_parameters(entry)).problems
    assert any(wanted in m for m in problems), (defect, wanted, problems[:4])


#: the EXIT_KINDS stop-window definition: loss stops live 10:30 .. 14:00 (14:00 inclusive)
_WINDOWED = next(k[1] for k in EXIT_KINDS if "EARLIEST_STOP_TIME" in k[0])
_WINDOW_LINE = "live = _sec(ctx) >= 37800 and _sec(ctx) < 50460"


WINDOW_DEFECTS = (
    ("EARLIEST_STOP_TIME ignored", "live = _sec(ctx) < 50460", "before its threshold"),
    ("LATEST_STOP_TIME ignored", "live = _sec(ctx) >= 37800", "drill_stop_after_window"),
    ("the window opens a minute late", "live = _sec(ctx) >= 37860 and _sec(ctx) < 50460", "stop_loss due at 10:30"),
)


@pytest.mark.parametrize("defect,line,wanted", WINDOW_DEFECTS, ids=[d[0] for d in WINDOW_DEFECTS])
def test_the_check_catches_a_stop_window_defect(defect, line, wanted, monkeypatch):
    real = generate_strategy_code

    def defective(strategy_id, params):
        code = real(strategy_id, params)
        assert _WINDOW_LINE in code, "the defect does not apply"
        return code.replace(_WINDOW_LINE, line)

    clean = check_strategy("kind", "time", _WINDOWED).problems
    assert not clean, ("the clean code already fails", defect, clean[:4])
    monkeypatch.setitem(globals(), "generate_strategy_code", defective)
    problems = check_strategy("kind", "time", _WINDOWED).problems
    assert any(wanted in m for m in problems), (defect, wanted, problems[:4])
