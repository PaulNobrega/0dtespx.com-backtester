"""Offline mock-ctx harness for GENERATED 0dtespx Starlark strategies.

The harness evaluates a generated strategy with ``starlark-pyo3`` and drives it
tick by tick over synthetic SPX sessions, with a Black-Scholes option chain and
an order book that fills resting orders when marks cross. It is the shared
behavioural test bed for the generator (structures, entries, exits).

It models the platform as documented in ``docs/reference/platform_starlark_examples.md`` (the
platform's own reference) and ``docs/reference/orb_dual_side_known_working.star``.
Where the platform is undocumented, the behaviour is a *knob* so tests can
assert the generated code is correct under every possibility.

Quick start
-----------
::

    pytest.importorskip("starlark")
    from starlark_harness import Harness, session

    code = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "pcs"})
    result = Harness(code).run([session("2025-03-04", [("09:30", 5000), ("16:00", 5010)])])
    assert result.errors == []
    trade = result.trades[0]          # Trade(label="primary", effect="credit", ...)

    # Probe one builder against a priced chain, without running a session.
    probe = Harness(code).probe_builder("build_pcs", spx=5000.0, minutes_to_close=330)
    probe.legs   # [("sell", "put", 4985, 1), ("buy", "put", 4980, 1)]

    # Platform unknowns are knobs, so a test can demand correctness under all:
    Harness(code, state_mode="persist", call_session_start=False)
    session("2025-03-04", 5000.0, step_s=1)       # 1-second ticks

Modelled platform semantics
---------------------------
* ``on_tick`` runs on every tick of the session (default cadence 60 s; pass
  ``step_s=1`` to :func:`session` for the platform's 1 s cadence).
  ``on_session_start`` / ``on_session_end`` run when the strategy defines them.
* ``PLATFORM_ENTRY_WINDOW`` gates ``ctx.open_trade`` only: start <= now < end
  and, when present, weekday in ``days`` (Monday=0).
* ``ctx.open_trade(label, builder)``: the label is a **per-session latch**
  (``docs/reference/platform_starlark_examples.md``: "the label is the latch", "opens once"). A builder
  returning ``None`` means "skip this tick"; the latch is consumed only by an
  order that is actually placed. Builders get a restricted ctx whose ``state``
  is ``None`` and whose side-effect functions fail (builders are pure; reading
  ``ctx.state`` is banned). The builder result is validated: shape, positive
  snapped price, ``credit``/``debit`` matching the legs' net mid, no strike
  bought and sold in the same order.
* Entry orders fill at the end of the tick they are placed in, at the limit
  (minus/plus ``entry_slippage``), then ``on_order_filled`` is delivered.
* ``ctx.take_profit_order`` / ``ctx.stop_loss_order`` rest one close per trade
  (``strict_one_resting``). They are checked at the start of every tick
  (``resting_fill="next_tick"``, the default); ``"cross"`` also checks an
  order at the end of the tick it was placed in (a marketable limit fills at
  once), ``"never"`` never fills one (exits must not rely on it). A
  debit-effect take-profit fills when cost-to-close <= price, a credit-effect
  one when value (= -cost) >= price; a debit stop triggers when cost >= price,
  a credit stop when value <= price; these fill at their price.
  ``"market"`` is what the live platform did with a take-profit resting away
  from the market (docs/platform_notes.md 5.7): every resting order fills on
  the next tick at the current cost to close its legs, whatever its price.
  Every placement is recorded with ``cost`` (the order's legs' cost to close
  at the mids then), ``marketable`` (a debit order priced at or above that
  cost, a credit one at or below the value -cost; ``None`` when a leg is not
  held) and ``natural`` (their cost to close at the natural price then, see
  ``ctx.option`` below; ``None`` when a leg is not held or has no mid).
  An order covering only some legs closes
  just those legs (``CLOSE_SHORT_ONLY``-style); their cost is kept in
  ``Trade.partial_cost`` and included in ``exit_cost`` / ``pnl_per_share``.
* ``ctx.close_trade`` fills at the current net mid at the end of the tick and
  cancels resting closes; ``ctx.liquidate`` closes every open trade. Knobs:
  ``close_delay_ticks`` (the fill comes that many ticks later),
  ``closing_status`` (``"closing"``, or ``"open"`` while the close is pending:
  a repeated call is then recorded, so duplicates are visible) and
  ``close_failures`` (the first N closes come back unfilled: the trade is
  ``open`` again and ``on_order_filled`` gets a ``"cancelled"`` order).
  ``cancel_resting_at`` lists ``HH:MM[:SS]`` times at which every resting
  order is cancelled (with a ``"cancelled"`` callback, or the
  ``unfilled_status`` given, e.g. ``"rejected"``); an entry
  ``("HH:MM", label)`` cancels only that position's resting orders.
* ``ctx.open_orders()`` returns order handles (``id``, ``status``, ``legs``),
  the same shape ``on_order_filled`` receives.
* Trade statuses: ``working`` -> ``open`` -> ``closing`` -> ``closed``;
  a stop-order fill ends as ``stopped``. Trades still open at the end of the
  session settle at intrinsic value (``closed``, reason ``settlement``).
* ``ctx.net_mid(legs)`` is the per-share cost to close one unit: +mid for
  short legs, -mid for long legs (a debit book's value is its negation).
* ``ctx.option`` quotes a bid and an ask around the mid: ``half_spread``
  (0.05) each side by default; ``BlackScholesChain(bid_spread=...,
  ask_spread=...)`` widens or skews them (a number or a function of the
  strike, type and mid) and ``missing=`` drops a leg's bid, ask or mid
  (``None``). :meth:`Harness.natural` is the position's cost to close at the
  natural price (a short bought at its ask, a long sold at its bid, a missing
  side at the mid; ``None`` without a mid), what the generated exits decide on.
* ``ctx.state``: ``state_mode="session"`` gives every session a fresh dict;
  ``state_mode="persist"`` keeps one dict for the whole run (both are possible
  on the platform; generated code must work under both).
* ``ctx.session_close()`` / ``ctx.minutes_to_close()`` follow the session's
  ``close`` (16:00 by default; ``session(..., close="13:00")`` is a half-day,
  whose ticks then end at 13:00); ``ctx.session_open()`` is 09:30.
  ``ctx.minutes_to_close()`` is the whole minutes left (rounded down);
  ``session_close_type`` makes ``ctx.session_close()`` a Time (default), an
  ``"HH:MM"`` string or ``None`` (its type is undocumented).
* ``ctx.between(a, b)`` is half-open; ``start > end`` returns ``False`` and is
  recorded in ``result.misuse`` (``between_mode="raise"`` makes it an error).
* ``ctx.find_strike_at`` is undocumented: ``find_strike_at="nearest"`` (nearest
  listed strike), ``"exact"`` (``None`` unless listed) or ``"outward"`` (next
  listed strike further OTM).
* ``ctx.find_strike_by_offset`` ("strike a given number of points from spot")
  does not document its rounding: ``find_strike_by_offset="nearest"`` (the
  listed strike nearest spot -/+ points, default), ``"outward"`` (the next
  listed strike further OTM) or ``"none"`` (always ``None``). The generator
  scans the chain instead (``_near``), so its strikes do not depend on it.
* ``ctx.cmp`` raises on ``None`` operands, so None-unsafe arithmetic surfaces
  as an error instead of passing silently.
* ``ctx.expected_move()`` ("option-implied daily move in points,
  straddle-derived; None early") is undocumented in detail:
  ``expected_move="live"`` (default) is the remaining ATM straddle at the
  tick (call mid + put mid at the strike nearest spot); ``"open"`` is the
  day-level move anchored at the open (that straddle priced at the session's
  open SPX / VIX with the whole session left), fixed all day.
  ``expected_move_from="HH:MM[:SS]"`` makes it ``None`` before that time.

Every Starlark runtime error in a callback is recorded in ``result.errors``
(the platform kills that tick); ``raise_errors=True`` re-raises instead.

The platform's opening, as the live IV evidence suggests it (docs/platform_notes.md,
section 7): :class:`OpeningHarness` starts every session at 09:31 (the project
owner: "the earliest time is 9:31"), serves no 0DTE quotes for its first
``unquoted_ticks`` ticks (chain reads raise, return ``None`` or quote no prices:
``unquoted``; ``sentinels``: whether ``ctx.option_chain()`` / ``ctx.expected_move()``
then return ``None``), ends the strategy for the rest of a session after a callback error
(``error_ends_session``) and records every chain read (``chain_reads``: when, which
call, from which callback, inside a builder or not). :class:`IntradayVolChain`
prices the chain at a realistic intraday volatility (calendar sigma about 2.2 x
the VIX), where :class:`BlackScholesChain` puts the ATM IV at the VIX.

Step meter (opt-in): the platform runs each callback under a step budget
(starlark-go counts one step per bytecode instruction; Validate refused a
strategy with "strategy step budget exceeded: Starlark computation cancelled:
too many steps"). ``starlark-pyo3`` cannot count steps (its cancellation hook
is polled once per 1000 loop iterations), so ``count_steps=True`` evaluates a
rewrite of the strategy that adds a modelled instruction count as it runs
(``tests/starlark_steps.py``; same results, only slower). ``result.steps``
then lists a :class:`StepCount` per callback invocation and per builder call
(``callback="builder:<label>"``, also counted in the callback that called it),
and ``probe_builder(...).steps`` is the builder's count. ``max_steps=N``
(implies ``count_steps``) makes a callback that exceeds N steps fail as the
platform's does ("Starlark computation cancelled: too many steps"), recorded
in ``result.errors``.

``result.marks[trade_id]`` lists, for every tick a position is open, the
marks the strategy sees on that tick before it acts (``Mark``: time,
per-share cost to close at the mids, largest short-leg |delta|, and the cost
to close at the natural price, ``None`` when unpriceable), so exit timing can
be checked against the thresholds it should have hit.
"""

from __future__ import annotations

import datetime as _dt
import json
import math
import re
import weakref
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional, Sequence

import starlark as _sl

__all__ = [
    "BlackScholesChain",
    "Mark",
    "ScriptedChain",
    "BuilderProbe",
    "Harness",
    "RunResult",
    "Session",
    "StepCount",
    "Tick",
    "Trade",
    "session",
    "flat_session",
    "snap_to_tick",
    "ChainRead",
    "IntradayVolChain",
    "OpeningHarness",
    "atm_iv_reference",
]


# ---------------------------------------------------------------------------
# Leg actions (docs/platform_notes.md 5.4)
# ---------------------------------------------------------------------------
#
# A bare "buy"/"sell" opens in a builder's legs and closes in an exit order's
# legs; spelled out it names its intent. Where a bare leg may be BUILT (only in
# a builder, in the exit call or in a helper used only there) is a static
# Validate rule the harness cannot see at run time: the generated code is
# checked against it by tests/test_starlark_gen.py::_leg_action_problems.

_OPEN_ACTIONS = ("buy", "sell", "buy to open", "sell to open")
_CLOSE_ACTIONS = ("buy", "sell", "buy to close", "sell to close")


def _exit_legs(legs: list[dict]) -> tuple[list[dict], Optional[str]]:
    """An exit order's legs with each action reduced to its verb, or a problem.

    ``"buy to close"`` is recorded as ``"buy"``; ``"... to open"`` (or anything
    else) in an exit order is refused.
    """
    out = []
    for lg in legs:
        action = lg.get("action")
        if action not in _CLOSE_ACTIONS:
            return legs, "leg action %r cannot close a position" % (action,)
        out.append({**lg, "action": str(action).split(" ")[0]})
    return out, None


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------


def snap_to_tick(price: Optional[float]) -> Optional[float]:
    """SPX option tick: 0.05 below $3.00, 0.10 at or above (platform rule)."""
    if price is None:
        return None
    tick = 0.10 if abs(price) >= 3.0 else 0.05
    return round(round(price / tick) * tick, 2)


def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


class BlackScholesChain:
    """0DTE SPX chain: listed strikes every ``strike_step`` points, BS pricing.

    * time to expiry = minutes to close (floored at ``min_minutes``) in years;
    * volatility = VIX / 100 plus an optional linear ``skew`` per 100 points
      below spot (puts richer, as on SPX);
    * mids are snapped to the tick when ``snap_mids`` (real quotes are), with a
      floor of 0.05 for any option worth more than ``zero_below``;
    * ``listed(strike, option_type, spx)`` may be supplied to thin the chain
      (return False to de-list a strike).
    * quotes: ``bid = max(mid - bid_spread, 0)``, ``ask = mid + ask_spread``;
      both default to ``half_spread`` (0.05), and either may be a function of
      ``(strike, option_type, mid)`` for spreads that widen with the price or
      lean one way. ``missing(strike, option_type)`` may return the fields a
      quote lacks this tick (``"bid"``, ``"ask"``, ``"mid"``: ``None`` in
      ``ctx.option`` and the chain); a missing mid still marks and fills at the
      unsnapped theoretical value, as a de-listed strike does.
    """

    def __init__(
        self,
        strike_step: int = 5,
        strikes_each_side: int = 60,
        snap_mids: bool = True,
        half_spread: float = 0.05,
        skew: float = 0.0,
        min_minutes: float = 0.5,
        zero_below: float = 0.005,
        listed: Optional[Callable[[int, str, float], bool]] = None,
        bid_spread: Any = None,
        ask_spread: Any = None,
        missing: Optional[Callable[[int, str], Iterable[str]]] = None,
    ) -> None:
        self.strike_step = int(strike_step)
        self.strikes_each_side = int(strikes_each_side)
        self.snap_mids = snap_mids
        self.half_spread = half_spread
        self.skew = skew
        self.min_minutes = min_minutes
        self.zero_below = zero_below
        self.listed = listed
        self.bid_spread = half_spread if bid_spread is None else bid_spread
        self.ask_spread = half_spread if ask_spread is None else ask_spread
        self.missing = missing
        self._cache: dict = {}

    # -- strikes -------------------------------------------------------------
    def nearest(self, x: float) -> int:
        return int(round(float(x) / self.strike_step)) * self.strike_step

    def strikes(self, spx: float) -> list[int]:
        c = self.nearest(spx)
        return [c + self.strike_step * i for i in range(-self.strikes_each_side, self.strikes_each_side + 1)]

    def is_listed(self, strike: Any, option_type: str, spx: float) -> bool:
        try:
            k = float(strike)
        except (TypeError, ValueError):
            return False
        if abs(k - round(k)) > 1e-9 or int(round(k)) % self.strike_step:
            return False
        k = int(round(k))
        lo = self.nearest(spx) - self.strike_step * self.strikes_each_side
        hi = self.nearest(spx) + self.strike_step * self.strikes_each_side
        if k < lo or k > hi:
            return False
        if self.listed is not None and not self.listed(k, option_type, spx):
            return False
        return True

    # -- pricing -------------------------------------------------------------
    def sides(self, strike: int, option_type: str, mid: float) -> tuple[float, float]:
        """``(bid, ask)`` of a quote whose mid is ``mid`` (the bid floored at 0)."""
        lo = self.bid_spread(strike, option_type, mid) if callable(self.bid_spread) else self.bid_spread
        hi = self.ask_spread(strike, option_type, mid) if callable(self.ask_spread) else self.ask_spread
        return round(max(mid - lo, 0.0), 4), round(mid + hi, 4)

    def drop(self, q: dict) -> dict:
        """``q`` without the fields ``missing`` names for its strike (a copy)."""
        if self.missing is not None:
            for name in self.missing(q["strike"], q["option_type"]) or ():
                if name not in ("bid", "ask", "mid"):
                    raise ValueError("missing() names bid, ask or mid, not %r" % (name,))
                q[name] = None
        return q

    def theo(self, spx: float, strike: float, mtc: float, vix: float, option_type: str) -> tuple[float, float]:
        t = max(float(mtc), self.min_minutes) / (365.0 * 24.0 * 60.0)
        sig = max(float(vix), 1.0) / 100.0
        if self.skew:
            sig = max(0.01, sig + self.skew * (spx - strike) / 100.0)
        sq = sig * math.sqrt(t)
        d1 = (math.log(spx / strike) + 0.5 * sig * sig * t) / sq
        d2 = d1 - sq
        if option_type == "call":
            return max(spx * _ncdf(d1) - strike * _ncdf(d2), 0.0), _ncdf(d1)
        return max(strike * _ncdf(-d2) - spx * _ncdf(-d1), 0.0), _ncdf(d1) - 1.0

    def quote(self, spx: float, mtc: float, vix: float, strike: Any, option_type: str) -> Optional[dict]:
        if strike is None or option_type not in ("put", "call"):
            return None
        if not self.is_listed(strike, option_type, spx):
            return None
        k = int(round(float(strike)))
        key = (round(spx, 6), mtc, vix, k, option_type)
        hit = self._cache.get(key)
        if hit is not None:
            return self.drop(dict(hit))
        theo, delta = self.theo(spx, k, mtc, vix, option_type)
        mid = theo
        if self.snap_mids:
            mid = snap_to_tick(theo)
            if mid < 0.05 and theo > self.zero_below:
                mid = 0.05
        mid = round(mid, 4)
        bid, ask = self.sides(k, option_type, mid)
        q = {
            "strike": k,
            "option_type": option_type,
            "mid": mid,
            "bid": bid,
            "ask": ask,
            "delta": delta,
        }
        if len(self._cache) > 200000:
            self._cache.clear()
        self._cache[key] = q
        return self.drop(dict(q))

    def chain(self, spx: float, mtc: float, vix: float) -> list[dict]:
        out = []
        for k in self.strikes(spx):
            for ot in ("put", "call"):
                q = self.quote(spx, mtc, vix, k, ot)
                if q is not None:
                    out.append(q)
        return out


class ScriptedChain(BlackScholesChain):
    """A Black-Scholes chain whose chosen quotes follow scripted paths.

    ``mids`` / ``deltas`` map ``(strike, option_type)`` to a function of
    ``k``, the minutes since ``t0`` (fractional on sub-minute ticks, 0 before
    ``t0``), or to a constant. A function may return ``None`` to keep the
    Black-Scholes value. Everything else (strike selection, other strikes) is
    the plain chain, so a test can probe a builder first, then script the
    marks of exactly the legs it bought and sold. The harness calls
    :meth:`set_clock` before every tick and builder probe.
    """

    def __init__(self, mids: Optional[dict] = None, deltas: Optional[dict] = None, t0: str = "09:45",
                 **kw: Any) -> None:
        super().__init__(**kw)
        self.mids = dict(mids or {})
        self.deltas = dict(deltas or {})
        self.t0 = _hms(t0)
        self.sec = self.t0

    def set_clock(self, sec: int) -> None:
        self.sec = int(sec)

    @property
    def k(self) -> float:
        return max(self.sec - self.t0, 0) / 60.0

    def _scripted(self, table: dict, key: tuple) -> Optional[float]:
        rule = table.get(key)
        if rule is None:
            return None
        value = rule(self.k) if callable(rule) else rule
        return None if value is None else float(value)

    def quote(self, spx: float, mtc: float, vix: float, strike: Any, option_type: str) -> Optional[dict]:
        missing, self.missing = self.missing, None   # dropped once the scripted mid is in
        try:
            q = super().quote(spx, mtc, vix, strike, option_type)
        finally:
            self.missing = missing
        if q is None:
            return None
        key = (q["strike"], q["option_type"])
        mid = self._scripted(self.mids, key)
        if mid is not None:
            q["mid"] = round(max(mid, 0.0), 4)
            q["bid"], q["ask"] = self.sides(q["strike"], q["option_type"], q["mid"])
        delta = self._scripted(self.deltas, key)
        if delta is not None:
            q["delta"] = delta
        return self.drop(q)

    def theo(self, spx: float, strike: float, mtc: float, vix: float, option_type: str) -> tuple[float, float]:
        value, delta = super().theo(spx, strike, mtc, vix, option_type)
        mid = self._scripted(self.mids, (int(round(float(strike))), option_type))
        return (value if mid is None else mid), delta


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

_OPEN_S = 9 * 3600 + 30 * 60
_CLOSE_S = 16 * 3600


def _hms(text: str) -> int:
    parts = [int(x) for x in str(text).split(":")]
    while len(parts) < 3:
        parts.append(0)
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def _fmt(sec: int) -> str:
    return "%02d:%02d:%02d" % (sec // 3600, (sec % 3600) // 60, sec % 60)


@dataclass
class Tick:
    """One market snapshot. ``sec`` is seconds since midnight ET."""

    sec: int
    spx: Optional[float]
    vix: Optional[float]
    chain_ok: bool = True
    close_s: int = _CLOSE_S  # the session close (16:00; 13:00 on a half-day)

    @property
    def hhmmss(self) -> str:
        return _fmt(self.sec)

    @property
    def minutes_to_close(self) -> int:
        return max((self.close_s - self.sec) // 60, 0)


@dataclass
class Session:
    """One trading day: ticks plus the day's reference prices."""

    date: str
    ticks: list[Tick]
    spx_open: float
    prev_close: Optional[float] = None
    vix_open: Optional[float] = None
    prev_vix_close: Optional[float] = None
    close_s: int = _CLOSE_S  # ctx.session_close(), seconds of the day

    @property
    def weekday(self) -> int:
        return _dt.date.fromisoformat(self.date).weekday()


def _interp(points: Sequence[tuple[int, float]], sec: int) -> float:
    if sec <= points[0][0]:
        return points[0][1]
    for (s0, p0), (s1, p1) in zip(points, points[1:]):
        if s0 <= sec <= s1:
            return p0 + (p1 - p0) * (sec - s0) / max(s1 - s0, 1)
    return points[-1][1]


def _points(waypoints) -> list[tuple[int, float]]:
    if isinstance(waypoints, (int, float)):
        return [(_OPEN_S, float(waypoints)), (_CLOSE_S, float(waypoints))]
    pts = sorted((_hms(t), float(px)) for t, px in waypoints)
    if not pts:
        raise ValueError("a path needs at least one waypoint")
    return pts


def session(
    date: str,
    waypoints,
    *,
    vix=16.0,
    step_s: int = 60,
    start: str = "09:30",
    end: Optional[str] = None,
    close: str = "16:00",
    prev_close: Optional[float] = None,
    prev_vix_close: Optional[float] = None,
    no_chain: Iterable[str] = (),
    no_spx: Iterable[str] = (),
    no_prev_close: bool = False,
) -> Session:
    """Build a session from ``[("HH:MM", spx), ...]`` waypoints (linear).

    ``vix`` is a constant or its own waypoint list. ``no_chain`` / ``no_spx``
    list ``HH:MM[:SS]`` times whose tick has no chain data (option lookups
    return ``None``) or no SPX print (``ctx.spx()`` returns ``None``).
    ``prev_close`` defaults to the first SPX waypoint; ``no_prev_close``
    makes ``ctx.prev_spx_close()`` return ``None`` (no recorded prior session).
    ``close`` is the session close ``ctx.session_close()`` and
    ``ctx.minutes_to_close()`` report ("13:00" for a half-day); the ticks run
    up to ``end`` (exclusive), by default the close.
    """
    close_s = _hms(close)
    if end is None:
        end = close
    spx_pts = _points(waypoints)
    vix_pts = _points(vix)
    gaps = {_hms(t) for t in no_chain}
    dark = {_hms(t) for t in no_spx}
    ticks = []
    s = _hms(start)
    stop = _hms(end)
    while s < stop:
        spx = round(_interp(spx_pts, s), 2)
        ticks.append(Tick(sec=s, spx=None if s in dark else spx, vix=round(_interp(vix_pts, s), 4),
                          chain_ok=s not in gaps, close_s=close_s))
        s += step_s
    return Session(
        date=date,
        ticks=ticks,
        spx_open=spx_pts[0][1],
        prev_close=None if no_prev_close else (prev_close if prev_close is not None else spx_pts[0][1]),
        vix_open=vix_pts[0][1],
        prev_vix_close=prev_vix_close if prev_vix_close is not None else vix_pts[0][1],
        close_s=close_s,
    )


def flat_session(date: str, spx: float = 5000.0, **kw) -> Session:
    """A session pinned at ``spx`` all day."""
    return session(date, spx, **kw)


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


@dataclass
class Trade:
    """A trade as seen by the harness (per-share prices, positive premiums)."""

    id: int
    label: str
    date: str
    effect: str
    legs: list[dict]                 # {"strike", "option_type", "direction", "quantity"}
    limit: float
    status: str = "working"
    fill_price: Optional[float] = None
    opened_at: Optional[str] = None
    filled_at: Optional[str] = None
    exit_at: Optional[str] = None
    exit_reason: Optional[str] = None
    exit_cost: Optional[float] = None    # per-share cost to close, all closes included (credit basis)
    original_legs: list[dict] = field(default_factory=list)
    partial_cost: float = 0.0            # cost of legs already closed by partial orders

    @property
    def leg_tuples(self) -> list[tuple]:
        """``[(action, option_type, strike, qty)]`` in builder order."""
        return [("sell" if l["direction"] == "short" else "buy", l["option_type"], l["strike"], l["quantity"])
                for l in self.original_legs]

    @property
    def pnl_per_share(self) -> Optional[float]:
        if self.fill_price is None or self.exit_cost is None:
            return None
        if self.effect == "credit":
            return round(self.fill_price - self.exit_cost, 4)
        return round(-self.exit_cost - self.fill_price, 4)


@dataclass
class BuilderProbe:
    """Decoded builder result (``None`` fields when the builder returned None)."""

    returned_none: bool
    legs: list[tuple] = field(default_factory=list)   # [(action, type, strike, qty)]
    price: Optional[float] = None
    effect: Optional[str] = None
    net_mid: Optional[float] = None                    # sells - buys, per unit
    error: Optional[str] = None
    problems: list[str] = field(default_factory=list)  # contract violations
    steps: Optional[int] = None                        # modelled steps (count_steps only)


@dataclass(frozen=True)
class StepCount:
    """Modelled steps of one callback invocation or builder call (``count_steps``)."""

    date: Optional[str]
    time: Optional[str]               # HH:MM:SS
    callback: str                     # "on_tick", "on_order_filled", ... or "builder:<label>"
    steps: int


@dataclass(frozen=True)
class Mark:
    """What an open position is worth at the start of one tick (what ``_manage`` sees)."""

    time: str                         # HH:MM:SS
    cost: float                       # per-share cost to close at the mids (+short, -long; closed legs included)
    short_delta: Optional[float]      # largest |delta| of the short legs still held (None: no short)
    #: per-share cost to close the legs still held at the natural price (:meth:`Harness.natural`;
    #: None: unpriceable this tick), closed legs included as in ``cost``
    natural: Optional[float] = None


@dataclass
class RunResult:
    trades: list[Trade]
    events: list[dict]
    errors: list[str]
    misuse: list[str]
    states: dict[str, dict]           # ctx.state snapshot at the end of each session
    marks: dict[int, list[Mark]] = field(default_factory=dict)  # trade id -> marks while open
    steps: list[StepCount] = field(default_factory=list)       # count_steps only

    def max_steps(self, callback: Optional[str] = None) -> Optional[StepCount]:
        """The costliest invocation (of ``callback``, or a ``"builder:"`` prefix for any builder)."""
        pool = [s for s in self.steps if callback is None or s.callback == callback
                or (callback.endswith(":") and s.callback.startswith(callback))]
        return max(pool, key=lambda s: s.steps) if pool else None

    def opens(self, date: Optional[str] = None) -> list[Trade]:
        return [t for t in self.trades if date is None or t.date == date]

    def on(self, date: str) -> list[Trade]:
        return [t for t in self.trades if t.date == date]

    def by_label(self, label: str, date: Optional[str] = None) -> list[Trade]:
        return [t for t in self.trades if t.label == label and (date is None or t.date == date)]

    def kinds(self, kind: str) -> list[dict]:
        return [e for e in self.events if e["kind"] == kind]

    def logs(self, event: Optional[str] = None) -> list[dict]:
        return [e for e in self.events if e["kind"] == "log" and (event is None or e["event"] == event)]


# ---------------------------------------------------------------------------
# Starlark prelude (the mock ctx)
# ---------------------------------------------------------------------------

_PRELUDE = r'''
STATE = {}
_CACHE = {"tick": None, "chain": None}
# Step meter (count_steps): n = modelled steps of the running callback, max = its cap (-1: none).
_STEPS = {"n": 0, "max": -1}

def _steps_(n, v = True):
    s = _STEPS
    s["n"] += n
    if s["max"] >= 0 and s["n"] > s["max"]:
        fail("Starlark computation cancelled: too many steps (step meter: more than max_steps=%d)" % s["max"])
    return v

def _steps_reset(cap):
    _STEPS["n"] = 0
    _STEPS["max"] = cap

def _instr(d):
    return struct(strike = d["strike"], option_type = d["option_type"], expiry_date = py_session_date())

def _mk_opt(d):
    if d == None:
        return None
    return struct(strike = d["strike"], option_type = d["option_type"], mid = d["mid"], bid = d["bid"],
                  ask = d["ask"], delta = d["delta"], instrument = _instr(d))

def _mk_pos(d):
    return struct(direction = d["direction"], quantity = d["quantity"], instrument = _instr(d),
                  avg_price = d["avg_price"], price = d["price"], unrealized_pl = d["unrealized_pl"])

def _mk_trade(d):
    if d == None:
        return None
    return struct(id = d["id"], label = d["label"], status = d["status"],
                  entry_fill_price = d["entry_fill_price"], legs = [_mk_pos(x) for x in d["legs"]],
                  unrealized_pl = d["unrealized_pl"], realized_pl = d["realized_pl"], mark = d["mark"])

def _mk_request_leg(d):
    # The platform's pre-run check delivers ctx.leg() requests: only private fields.
    return struct(_instrument = _instr(d), _action = "sell" if d["direction"] == "short" else "buy",
                  _quantity = d["quantity"])

def _mk_order(d):
    if py_order_leg_shape() == "request":
        return struct(id = d["id"], status = d["status"], legs = [_mk_request_leg(x) for x in d["legs"]])
    return struct(id = d["id"], status = d["status"], legs = [_mk_pos(x) for x in d["legs"]])

def _time(sec):
    return struct(hour = sec // 3600, minute = (sec % 3600) // 60, second = sec % 60,
                  weekday = lambda: py_weekday())

def _now():
    return _time(py_sec())

def _session_close():
    kind = py_session_close_type()
    if kind == "time":
        return _time(py_session_close())
    if kind == "string":
        return py_session_close_text()
    return None

def _hm(text):
    parts = text.split(":")
    if len(parts) < 2:
        fail("ctx.between/at expects HH:MM, got %r" % text)
    return int(parts[0]) * 3600 + int(parts[1]) * 60

def _between(a, b):
    sa = _hm(a)
    sb = _hm(b)
    if sa > sb:
        py_misuse("ctx.between(%s, %s): start after end" % (a, b))
        if py_between_raises():
            fail("ctx.between start > end: %s %s" % (a, b))
        return False
    s = py_sec()
    return s >= sa and s < sb

def _at(a):
    sa = _hm(a)
    s = py_sec()
    return s >= sa and s < sa + 60

def _option_chain():
    k = py_tick_key()
    if _CACHE["tick"] != k:
        raw = py_chain()
        _CACHE["tick"] = k
        _CACHE["chain"] = None if raw == None else [_mk_opt(d) for d in raw]
    return _CACHE["chain"]

def _option(strike, option_type):
    return _mk_opt(py_option(strike, option_type))

def _leg(x, action, qty):
    a = action.split(" ")[0]
    return struct(instrument = struct(strike = x.strike, option_type = x.option_type,
                                      expiry_date = py_session_date()),
                  action = action, quantity = qty, direction = "short" if a == "sell" else "long")

def _leg_dict(l):
    return {"strike": l.instrument.strike, "option_type": l.instrument.option_type,
            "action": l.action, "quantity": l.quantity}

def _pos_dict(p):
    return {"strike": p.instrument.strike, "option_type": p.instrument.option_type,
            "direction": p.direction, "quantity": p.quantity}

def _decode(r):
    # Builder result -> plain data for Python-side validation.
    if r == None:
        return None
    if type(r) != "list":
        return {"bad": "builder returned %s, not a list" % type(r)}
    if len(r) < 3:
        return {"bad": "builder returned %d elements" % len(r)}
    legs = []
    for l in r[0]:
        legs.append(_leg_dict(l))
    worst = None
    if len(r) > 3:
        worst = r[3]
    return {"legs": legs, "price": r[1], "effect": r[2], "worst": worst}

def _open_trade(label, builder):
    if not py_can_open(label):
        return None
    b = _STEPS["n"]
    r = builder(_BCTX)
    if b != _STEPS["n"]:
        py_builder_steps(label, _STEPS["n"] - b)
    tid = py_open(label, _decode(r))
    if tid == None:
        return None
    return _mk_trade(py_trade(tid))

def _trades():
    return [_mk_trade(d) for d in py_trades()]

def _net_mid(legs):
    return py_net_mid([_pos_dict(p) for p in legs])

def _tp(trade, legs, price, effect):
    oid = py_rest(trade.id, "take_profit", [_leg_dict(l) for l in legs], price, effect)
    if oid == None:
        return None
    return struct(id = oid)

def _sl(trade, legs, price, effect):
    oid = py_rest(trade.id, "stop_loss", [_leg_dict(l) for l in legs], price, effect)
    if oid == None:
        return None
    return struct(id = oid)

def _close_trade(trade, reason = ""):
    py_close(trade.id, reason)
    return None

def _liquidate(reason = ""):
    for t in _trades():
        if t.status == "open":
            py_close(t.id, reason)

def _kw(kw):
    return {k: str(kw[k]) for k in kw}

def _log(event, **kw):
    py_log("log", str(event), _kw(kw))

def _signal(event, **kw):
    py_log("signal", str(event), _kw(kw))

def _cmp(a, b):
    if a == None or b == None:
        fail("ctx.cmp received None: %r, %r" % (a, b))
    d = a - b
    if d > 1e-9:
        return 1
    if d < -1e-9:
        return -1
    return 0

def _forbidden(name):
    def _f(*args, **kw):
        fail("builders are pure: ctx.%s is not allowed inside a builder" % name)
    return _f

_F = {
    "state": STATE,
    "session_date": py_session_date,
    "now": _now,
    "session_open": lambda: _time(34200),
    "session_close": _session_close,
    "minutes_to_close": py_minutes_to_close,
    "between": _between,
    "at": _at,
    "spx": py_spx,
    "spx_open": py_spx_open,
    "prev_spx_close": py_prev_spx_close,
    "spx_change_pct": py_spx_change_pct,
    "vix": py_vix,
    "vix_open": py_vix_open,
    "prev_vix_close": py_prev_vix_close,
    "expected_move": py_expected_move,
    "option": _option,
    "option_chain": _option_chain,
    "find_strike_by_delta": py_find_strike_by_delta,
    "find_strike_by_offset": py_find_strike_by_offset,
    "find_strike_at": py_find_strike_at,
    "atm_strike": py_atm_strike,
    "leg": _leg,
    "snap_to_tick": py_snap_to_tick,
    "cmp": _cmp,
    "net_mid": _net_mid,
    "open_trade": _open_trade,
    "trades": _trades,
    "open_orders": lambda: [_mk_order(d) for d in py_open_orders()],
    "take_profit_order": _tp,
    "stop_loss_order": _sl,
    "close_trade": _close_trade,
    "liquidate": _liquidate,
    "log": _log,
    "signal": _signal,
}
ctx = struct(**_F)

def _builder_ctx():
    if not py_strict_builders():
        return ctx
    f = dict(_F)
    f["state"] = None
    for name in ("open_trade", "take_profit_order", "stop_loss_order", "close_trade", "liquidate", "log", "signal"):
        f[name] = _forbidden(name)
    return struct(**f)

_BCTX = _builder_ctx()

def _session_reset(fresh):
    if fresh:
        STATE.clear()
    _CACHE["tick"] = None
    _CACHE["chain"] = None
'''


class StrategyError(RuntimeError):
    """Raised (with ``raise_errors=True``) when a strategy callback fails."""


def _weak_method(ref: "weakref.ref[Harness]", name: str) -> Callable:
    # A bound method in the module would form a harness <-> module cycle that the
    # garbage collector cannot see through (the module is a Rust object), leaking
    # every harness and its Starlark heap.
    def call(*args, **kwargs):
        return getattr(ref(), name)(*args, **kwargs)

    call.__name__ = name
    return call


# ---------------------------------------------------------------------------
# The harness
# ---------------------------------------------------------------------------


class Harness:
    """Run one generated strategy over one or more sessions.

    Parameters (all keyword-only besides ``code``):

    ``chain``                 pricing model (default :class:`BlackScholesChain`)
    ``state_mode``            ``"session"`` (fresh ctx.state per session) or ``"persist"``
    ``call_session_start``    call ``on_session_start`` when defined (default True)
    ``find_strike_at``        ``"nearest" | "exact" | "outward"``
    ``find_strike_by_offset`` ``"nearest" | "outward" | "none"``
    ``between_mode``          ``"false"`` (start > end -> False) or ``"raise"``
    ``deliver_fill_callbacks`` deliver ``on_order_filled`` (default True)
    ``duplicate_callbacks``   deliver every callback twice (idempotency check)
    ``strict_one_resting``    a second resting close for a trade is refused
    ``strict_builders``       builders get a ctx without state / side effects
    ``entry_slippage``        fraction of the limit given up at the entry fill
    ``resting_fill``          ``"next_tick" | "cross" | "never" | "market"`` (see the module doc)
    ``close_delay_ticks``     ticks before a ``ctx.close_trade`` fills
    ``closing_status``        trade status while a close is pending (``"closing"`` / ``"open"``)
    ``close_failures``        number of ``ctx.close_trade`` calls that come back unfilled
    ``cancel_resting_at``     times at which every resting order is cancelled, or
                              ``(time, label)`` pairs cancelling one position's
    ``cancel_callbacks``      ``on_order_filled`` also hears about the resting
                              closes ``ctx.close_trade`` cancels (``"cancelled"``)
    ``unfilled_status``       the status ``cancel_resting_at`` delivers
                              (``"cancelled"``, ``"rejected"``, ``"expired"``)
    ``session_close_type``    what ``ctx.session_close()`` returns (undocumented):
                              ``"time"`` (a Time like ``ctx.now()``, the default),
                              ``"string"`` (``"16:00"``) or ``"none"``
    ``expected_move``         ``"live"`` (remaining ATM straddle, default) or ``"open"``
                              (the day's straddle at the open, fixed all day)
    ``expected_move_from``    ``HH:MM[:SS]`` before which ``ctx.expected_move()`` is ``None``
    ``raise_errors``          re-raise Starlark errors instead of recording them
    ``order_leg_shape``       legs of order handles (``on_order_filled``, ``ctx.open_orders()``):
                              ``"position"`` (``.instrument``, ``.direction``, ..., as in
                              backtests) or ``"request"`` (``ctx.leg()`` requests with only
                              private fields such as ``._instrument``, as the platform's
                              pre-run validation check delivers them)
    ``count_steps``           run a metered rewrite of the strategy and record the modelled
                              steps of every callback and builder call (``result.steps``)
    ``max_steps``             fail a callback that exceeds this many modelled steps, as the
                              platform's step budget does (implies ``count_steps``)
    """

    def __init__(
        self,
        code: str,
        *,
        chain: Optional[BlackScholesChain] = None,
        state_mode: str = "session",
        call_session_start: bool = True,
        find_strike_at: str = "nearest",
        find_strike_by_offset: str = "nearest",
        between_mode: str = "false",
        deliver_fill_callbacks: bool = True,
        duplicate_callbacks: bool = False,
        strict_one_resting: bool = True,
        strict_builders: bool = True,
        entry_slippage: float = 0.0,
        resting_fill: str = "next_tick",
        close_delay_ticks: int = 0,
        closing_status: str = "closing",
        close_failures: int = 0,
        cancel_resting_at: Iterable[Any] = (),
        cancel_callbacks: bool = False,
        unfilled_status: str = "cancelled",
        session_close_type: str = "time",
        expected_move: str = "live",
        expected_move_from: Optional[str] = None,
        raise_errors: bool = False,
        order_leg_shape: str = "position",
        count_steps: bool = False,
        max_steps: Optional[int] = None,
    ) -> None:
        if resting_fill not in ("next_tick", "cross", "never", "market"):
            raise ValueError("resting_fill must be next_tick, cross, never or market")
        if closing_status not in ("closing", "open"):
            raise ValueError("closing_status must be closing or open")
        if state_mode not in ("session", "persist"):
            raise ValueError("state_mode must be 'session' or 'persist'")
        if find_strike_at not in ("nearest", "exact", "outward"):
            raise ValueError("find_strike_at must be nearest, exact or outward")
        if find_strike_by_offset not in ("nearest", "outward", "none"):
            raise ValueError("find_strike_by_offset must be nearest, outward or none")
        self.code = code
        self.chain_model = chain or BlackScholesChain()
        self.state_mode = state_mode
        self.call_session_start = call_session_start
        self.find_strike_at_mode = find_strike_at
        self.find_strike_by_offset_mode = find_strike_by_offset
        self.between_raises = between_mode == "raise"
        self.deliver_fill_callbacks = deliver_fill_callbacks
        self.duplicate_callbacks = duplicate_callbacks
        self.strict_one_resting = strict_one_resting
        self.strict_builders = strict_builders
        self.entry_slippage = float(entry_slippage)
        self.resting_fill = resting_fill
        self.close_delay_ticks = int(close_delay_ticks)
        self.closing_status = closing_status
        self.close_failures = int(close_failures)
        #: second -> labels whose resting orders are cancelled (None = every order)
        self.cancel_resting_at: dict[int, set] = {}
        for item in cancel_resting_at:
            at, label = (item[0], item[1]) if isinstance(item, (tuple, list)) else (item, None)
            self.cancel_resting_at.setdefault(_hms(at), set()).add(label)
        self.cancel_callbacks = cancel_callbacks
        if unfilled_status == "filled":
            raise ValueError("unfilled_status must be a non-fill status")
        self.unfilled_status = unfilled_status
        if session_close_type not in ("time", "string", "none"):
            raise ValueError("session_close_type must be time, string or none")
        self.session_close_type = session_close_type
        if expected_move not in ("live", "open"):
            raise ValueError("expected_move must be live or open")
        self.expected_move_model = expected_move
        self.expected_move_from = None if expected_move_from is None else _hms(expected_move_from)
        self.raise_errors = raise_errors
        if order_leg_shape not in ("position", "request"):
            raise ValueError("order_leg_shape must be position or request")
        self.order_leg_shape = order_leg_shape
        if max_steps is not None and int(max_steps) < 0:
            raise ValueError("max_steps must be >= 0")
        self.max_steps = None if max_steps is None else int(max_steps)
        self.count_steps = bool(count_steps) or self.max_steps is not None
        self.steps: list[StepCount] = []

        self._globals = _sl.Globals.extended_by(
            [_sl.LibraryExtension.StructType, _sl.LibraryExtension.Print]
        )
        self._module = _sl.Module()
        self_ref = weakref.ref(self)
        for name in dir(self):
            if name.startswith("py_"):
                self._module.add_callable(name, _weak_method(self_ref, name))

        self._session: Optional[Session] = None
        self._tick: Optional[Tick] = None
        self._tick_index = 0
        self._labels_used: set[str] = set()
        self.trades: list[Trade] = []
        self.orders: list[dict] = []
        self.events: list[dict] = []
        self.errors: list[str] = []
        self.misuse: list[str] = []
        self.states: dict[str, dict] = {}
        self.marks: dict[int, list[Mark]] = {}
        self._pending: list[dict] = []
        self._in_callback = ""

        _sl.eval(self._module, _sl.parse("harness_prelude.star", _PRELUDE), self._globals)
        # The strategy must parse in the *standard* dialect (no f-strings, no
        # top-level statements), like the platform.
        program = _sl.parse("strategy.star", code, _sl.Dialect.standard())
        if self.count_steps:
            try:
                from starlark_steps import instrument
            except ImportError:  # imported as tests.starlark_harness
                from tests.starlark_steps import instrument

            # the metered rewrite runs instead (same definitions, same results)
            program = _sl.parse("strategy_metered.star", instrument(code), _sl.Dialect.standard())
        _sl.eval(self._module, program, self._globals)
        self.window = self._read_window()
        self.has_session_start = re.search(r"^def on_session_start\(", code, re.M) is not None
        self.has_session_end = re.search(r"^def on_session_end\(", code, re.M) is not None
        self.has_fill_cb = re.search(r"^def on_order_filled\(", code, re.M) is not None

    # ----------------------------------------------------------------- setup
    def _eval(self, src: str):
        return _sl.eval(self._module, _sl.parse("call.star", src), self._globals)

    def _read_window(self) -> dict:
        if not re.search(r"^PLATFORM_ENTRY_WINDOW\s*=", self.code, re.M):
            raise ValueError("strategy has no PLATFORM_ENTRY_WINDOW")
        w = self._eval("PLATFORM_ENTRY_WINDOW")
        if not isinstance(w, dict) or "start" not in w or "end" not in w:
            raise ValueError("PLATFORM_ENTRY_WINDOW must be a dict with start/end: %r" % (w,))
        return w

    def _callback(self, name: str, src: str) -> None:
        self._in_callback = name
        if self.count_steps:
            self._eval("_steps_reset(%d)" % (-1 if self.max_steps is None else self.max_steps))
        try:
            self._eval(src)
        except _sl.StarlarkError as exc:
            where = "%s %s %s" % (self._session.date if self._session else "-",
                                  self._tick.hhmmss if self._tick else "-", name)
            msg = "%s: %s" % (where, str(exc).strip())
            if self.raise_errors:
                raise StrategyError(msg) from exc
            self.errors.append(msg)
        finally:
            self._in_callback = ""
            if self.count_steps:
                self._record_steps(name, self._eval('_STEPS["n"]'))

    def _record_steps(self, callback: str, steps: int) -> None:
        self.steps.append(StepCount(date=self._session.date if self._session else None,
                                    time=self._tick.hhmmss if self._tick else None,
                                    callback=callback, steps=int(steps)))

    def py_builder_steps(self, label, steps):
        if self.count_steps:
            self._record_steps("builder:%s" % label, steps)
        return None

    def _event(self, kind: str, **kw) -> None:
        e = {"kind": kind, "date": self._session.date if self._session else None,
             "time": self._tick.hhmmss if self._tick else None}
        e.update(kw)
        self.events.append(e)

    # ------------------------------------------------------------ market reads
    def _spx(self) -> Optional[float]:
        return None if self._tick is None else self._tick.spx

    def _mark_spx(self) -> float:
        """Last known SPX (pricing still works on a tick without a print)."""
        if self._tick is not None and self._tick.spx is not None:
            return self._tick.spx
        for t in reversed(self._session.ticks[: self._tick_index + 1]):
            if t.spx is not None:
                return t.spx
        return self._session.spx_open

    def _quote(self, strike, option_type) -> Optional[dict]:
        t = self._tick
        return self.chain_model.quote(self._mark_spx(), t.minutes_to_close, t.vix or 16.0, strike, option_type)

    def _mid(self, strike, option_type) -> float:
        q = self._quote(strike, option_type)
        if q is not None and q["mid"] is not None:
            return q["mid"]
        # De-listed after entry (or no mid quoted): fall back to the unsnapped theoretical value.
        t = self._tick
        theo, _ = self.chain_model.theo(self._mark_spx(), float(strike), t.minutes_to_close, t.vix or 16.0, option_type)
        return theo

    def _cost(self, legs: list[dict]) -> float:
        """Per-share cost to close one unit (+short, -long)."""
        tot = 0.0
        unit = None
        for lg in legs:
            q = int(lg["quantity"])
            unit = q if unit is None else min(unit, q)
            sign = 1.0 if lg["direction"] == "short" else -1.0
            tot += sign * self._mid(lg["strike"], lg["option_type"]) * q
        return tot / (unit or 1)

    def natural(self, legs: list[dict]) -> Optional[float]:
        """Per-share cost to close one unit at the natural price: a short leg bought at its ask, a
        long leg sold at its bid (+short, -long, quantities as in ``ctx.net_mid``). A missing ask or
        bid counts as the mid, and so does an ask below the mid or a bid above it (a close is never
        priced better than the mids); ``None`` when a leg has no quote or no mid, or the tick has no
        chain (what ``ctx.option`` shows the strategy)."""
        if self._tick is None or not self._tick.chain_ok or self._spx() is None:
            return None
        tot = 0.0
        unit = None
        for lg in legs:
            q = self._quote(lg["strike"], lg["option_type"])
            if q is None or q["mid"] is None:
                return None
            n = int(lg["quantity"])
            unit = n if unit is None else min(unit, n)
            if lg["direction"] == "short":
                tot += (q["ask"] if q["ask"] is not None and q["ask"] > q["mid"] else q["mid"]) * n
            else:
                tot -= (q["bid"] if q["bid"] is not None and q["bid"] < q["mid"] else q["mid"]) * n
        return tot / (unit or 1)

    # ------------------------------------------------------------ py_ callables
    def py_sec(self):
        return self._tick.sec

    def py_tick_key(self):
        return "%s|%d" % (self._session.date, self._tick_index)

    def py_weekday(self):
        return self._session.weekday

    def py_session_date(self):
        return self._session.date

    def py_minutes_to_close(self):
        return self._tick.minutes_to_close

    def py_session_close(self):
        return self._session.close_s if self._session is not None else _CLOSE_S

    def py_session_close_type(self):
        return self.session_close_type

    def py_order_leg_shape(self):
        return self.order_leg_shape

    def py_session_close_text(self):
        return _fmt(self.py_session_close())[:5]

    def py_between_raises(self):
        return self.between_raises

    def py_misuse(self, text):
        self.misuse.append("%s %s: %s" % (self._session.date, self._tick.hhmmss, text))
        return None

    def py_strict_builders(self):
        return self.strict_builders

    def py_spx(self):
        return self._spx()

    def py_spx_open(self):
        return self._session.spx_open

    def py_prev_spx_close(self):
        return self._session.prev_close

    def py_spx_change_pct(self):
        spx = self._spx()
        if spx is None or not self._session.spx_open:
            return None
        return (spx - self._session.spx_open) / self._session.spx_open

    def py_vix(self):
        return self._tick.vix

    def py_vix_open(self):
        return self._session.vix_open

    def py_prev_vix_close(self):
        return self._session.prev_vix_close

    def py_expected_move(self):
        if not self._tick.chain_ok or self._spx() is None:
            return None
        if self.expected_move_from is not None and self._tick.sec < self.expected_move_from:
            return None
        if self.expected_move_model == "open":
            s = self._session
            spx, vix = s.spx_open, s.vix_open or 16.0
            mtc = max((s.close_s - _OPEN_S) // 60, 0)
            k = self.chain_model.nearest(spx)
            c = self.chain_model.quote(spx, mtc, vix, k, "call")
            p = self.chain_model.quote(spx, mtc, vix, k, "put")
        else:
            k = self.chain_model.nearest(self._spx())
            c = self._quote(k, "call")
            p = self._quote(k, "put")
        if c is None or p is None or c["mid"] is None or p["mid"] is None:
            return None
        return c["mid"] + p["mid"]

    def py_chain(self):
        if not self._tick.chain_ok or self._spx() is None:
            return None
        t = self._tick
        return self.chain_model.chain(t.spx, t.minutes_to_close, t.vix or 16.0)

    def py_option(self, strike, option_type):
        if not self._tick.chain_ok or self._spx() is None:
            return None
        return self._quote(strike, option_type)

    def py_find_strike_by_delta(self, option_type, delta):
        if not self._tick.chain_ok or self._spx() is None or delta is None:
            return None
        target = abs(float(delta))
        best, gap = None, None
        for q in self.chain_model.chain(self._tick.spx, self._tick.minutes_to_close, self._tick.vix or 16.0):
            if q["option_type"] != option_type:
                continue
            g = abs(abs(q["delta"]) - target)
            if gap is None or g < gap - 1e-12:
                best, gap = q["strike"], g
        return best

    def py_find_strike_by_offset(self, option_type, points):
        spx = self._spx()
        if not self._tick.chain_ok or spx is None or points is None or self.find_strike_by_offset_mode == "none":
            return None
        x = spx - float(points) if option_type == "put" else spx + float(points)
        if self.find_strike_by_offset_mode == "outward":
            step = self.chain_model.strike_step
            k = int(math.floor(x / step) * step) if option_type == "put" else int(math.ceil(x / step) * step)
        else:
            k = self.chain_model.nearest(x)
        return k if self.chain_model.is_listed(k, option_type, spx) else None

    def py_find_strike_at(self, option_type, price, *flags):
        spx = self._spx()
        if not self._tick.chain_ok or spx is None or price is None:
            return None
        step = self.chain_model.strike_step
        x = float(price)
        mode = self.find_strike_at_mode
        if mode == "exact":
            k = int(round(x))
            if abs(x - k) > 1e-9 or k % step:
                return None
        elif mode == "outward":
            k = int(math.floor(x / step) * step) if option_type == "put" else int(math.ceil(x / step) * step)
        else:
            k = self.chain_model.nearest(x)
        return k if self.chain_model.is_listed(k, option_type, spx) else None

    def py_atm_strike(self):
        spx = self._spx()
        if not self._tick.chain_ok or spx is None:
            return None
        return self.chain_model.nearest(spx)

    def py_snap_to_tick(self, price):
        if price is None:
            return None
        return snap_to_tick(float(price))

    def py_log(self, channel, event, kw):
        self._event(channel, event=event, fields=dict(kw or {}))
        return None

    def py_open_orders(self):
        return [{"id": o["id"], "status": "working",
                 "legs": [{**l, "avg_price": 0.0, "price": 0.0, "unrealized_pl": 0.0} for l in self._order_legs(o)]}
                for o in self.orders if o["state"] == "resting"]

    def _in_window(self) -> bool:
        s = self._tick.sec
        if s < _hms(self.window["start"]) or s >= _hms(self.window["end"]):
            return False
        days = self.window.get("days")
        if days is not None and self._session.weekday not in days:
            return False
        return True

    def py_can_open(self, label):
        if self._in_callback != "on_tick":
            self.errors.append("%s %s: ctx.open_trade called from %s" % (
                self._session.date, self._tick.hhmmss, self._in_callback or "?"))
            return False
        if not isinstance(label, str) or not label:
            self.errors.append("open_trade label must be a non-empty string: %r" % (label,))
            return False
        if label in self._labels_used:
            return False
        if not self._in_window():
            return False
        return True

    def _validate_order(self, res: dict) -> list[str]:
        problems = []
        if "bad" in res:
            return [res["bad"]]
        legs = res.get("legs") or []
        if not legs:
            problems.append("builder returned no legs")
        seen: dict = {}
        for lg in legs:
            action = str(lg.get("action", "")).split(" ")[0]
            if lg.get("action") not in _OPEN_ACTIONS:
                problems.append("leg action %r is not buy/sell (or buy/sell to open)" % lg.get("action"))
            if not isinstance(lg.get("quantity"), int) or lg["quantity"] < 1:
                problems.append("leg quantity %r is not a positive int" % lg.get("quantity"))
            if self._quote(lg.get("strike"), lg.get("option_type")) is None:
                problems.append("leg %s %s is not a listed option" % (lg.get("option_type"), lg.get("strike")))
            key = (lg.get("strike"), lg.get("option_type"))
            if key in seen and seen[key] != action:
                problems.append("degenerate order: %s %s is both bought and sold" % (key[1], key[0]))
            seen[key] = action
        price = res.get("price")
        effect = res.get("effect")
        if effect not in ("credit", "debit"):
            problems.append("effect %r is not credit/debit" % (effect,))
        if not isinstance(price, (int, float)) or price <= 0:
            problems.append("limit price %r is not positive" % (price,))
        elif abs(snap_to_tick(price) - price) > 1e-6:
            problems.append("limit price %r is not snapped to the tick" % (price,))
        if not problems:
            net = self._net_sell_minus_buy(legs)
            if effect == "credit" and net <= 0:
                problems.append("credit order whose legs net a debit (%.4f)" % net)
            if effect == "debit" and net >= 0:
                problems.append("debit order whose legs net a credit (%.4f)" % net)
        return problems

    def _net_sell_minus_buy(self, legs: list[dict]) -> float:
        tot = 0.0
        unit = None
        for lg in legs:
            q = int(lg["quantity"])
            unit = q if unit is None else min(unit, q)
            sign = 1.0 if str(lg["action"]).startswith("sell") else -1.0
            tot += sign * self._mid(lg["strike"], lg["option_type"]) * q
        return tot / (unit or 1)

    def py_open(self, label, res):
        if res is None:
            self._event("builder_none", label=label)
            return None
        problems = self._validate_order(res)
        if problems:
            self.errors.append("%s %s: invalid order for %r: %s" % (
                self._session.date, self._tick.hhmmss, label, "; ".join(problems)))
            self._event("invalid_order", label=label, problems=problems)
            return None
        self._labels_used.add(label)
        legs = []
        for lg in res["legs"]:
            legs.append({"strike": int(lg["strike"]), "option_type": lg["option_type"],
                         "direction": "short" if str(lg["action"]).startswith("sell") else "long",
                         "quantity": int(lg["quantity"])})
        t = Trade(id=len(self.trades) + 1, label=label, date=self._session.date, effect=res["effect"],
                  legs=legs, original_legs=[dict(l) for l in legs], limit=float(res["price"]),
                  opened_at=self._tick.hhmmss)
        self.trades.append(t)
        self._pending.append({"kind": "entry", "trade": t.id})
        self._event("open", label=label, trade=t.id, limit=t.limit, effect=t.effect, legs=t.leg_tuples)
        return t.id

    def _trade_dict(self, t: Trade) -> dict:
        legs = []
        for lg in t.legs:
            m = self._mid(lg["strike"], lg["option_type"])
            legs.append({**lg, "avg_price": m, "price": m, "unrealized_pl": 0.0})
        cost = self._cost(t.legs) if t.legs else 0.0
        upl = 0.0
        if t.fill_price is not None and t.status == "open":
            per_share = (t.fill_price - cost) if t.effect == "credit" else (-cost - t.fill_price)
            upl = per_share * 100.0 * min(l["quantity"] for l in t.legs) if t.legs else 0.0
        realized = 0.0
        if t.pnl_per_share is not None:
            realized = t.pnl_per_share * 100.0 * min(l["quantity"] for l in t.original_legs)
        return {"id": t.id, "label": t.label, "status": t.status, "entry_fill_price": t.fill_price,
                "legs": legs, "unrealized_pl": upl, "realized_pl": realized, "mark": cost}

    def py_trade(self, tid):
        return self._trade_dict(self.trades[tid - 1])

    def py_trades(self):
        return [self._trade_dict(t) for t in self.trades if t.date == self._session.date]

    def py_net_mid(self, legs):
        return self._cost(legs)

    def _resting_for(self, tid: int) -> list[dict]:
        return [o for o in self.orders if o["trade"] == tid and o["state"] == "resting"]

    def py_rest(self, tid, kind, legs, price, effect):
        t = self.trades[tid - 1]
        legs, bad = _exit_legs(legs)
        if bad:
            self.errors.append("%s %s: %s order: %s" % (self._session.date, self._tick.hhmmss, kind, bad))
            return None
        if t.status != "open":
            self._event("resting_refused", trade=tid, order_kind=kind, reason="trade is %s" % t.status)
            return None
        if self.strict_one_resting and self._resting_for(tid):
            self._event("resting_refused", trade=tid, order_kind=kind, reason="one resting close per trade")
            return None
        if not isinstance(price, (int, float)) or price <= 0:
            self.errors.append("%s %s: %s order with non-positive price %r" % (
                self._session.date, self._tick.hhmmss, kind, price))
            return None
        oid = "o%d" % (len(self.orders) + 1)
        cost, marketable, natural = self._placement_cost(t, legs, float(price), effect)
        self.orders.append({"id": oid, "trade": tid, "kind": kind, "legs": list(legs), "price": float(price),
                            "effect": effect, "state": "resting", "placed": self._tick_key()})
        self._event(kind + "_order", trade=tid, label=t.label, price=float(price), effect=effect,
                    legs=[(l["action"], l["option_type"], l["strike"], l["quantity"]) for l in legs],
                    cost=cost, marketable=marketable, natural=natural)
        return oid

    def _placement_cost(self, t: Trade, legs: list[dict], price: float, effect: str) -> tuple:
        """``(cost, marketable, natural)`` of a resting order as it is placed (see the module doc).

        ``cost`` is the cost to close the order's legs at the mids, ``marketable``
        whether its price is at or beyond the market then (a debit order at or above
        the cost, a credit order at or below the value), ``natural`` their cost to
        close at the natural price (:meth:`natural`; ``None``: unpriceable):
        ``(None, None, None)`` when an order leg is not a leg of the trade.
        """
        held = {(l["strike"], l["option_type"]): l for l in t.legs}
        mine = []
        for ol in legs:
            key = (int(ol["strike"]), ol["option_type"])
            if key not in held:
                return None, None, None
            mine.append(dict(held[key]))
        cost = round(self._cost(mine), 6)
        marketable = cost <= price + 1e-9 if effect == "debit" else -cost >= price - 1e-9
        natural = self.natural(mine)
        return cost, marketable, None if natural is None else round(natural, 6)

    def py_close(self, tid, reason):
        t = self.trades[tid - 1]
        if t.status != "open":
            self._event("close_ignored", trade=tid, status=t.status)
            return None
        for o in self._resting_for(tid):
            o["state"] = "cancelled"
            self._event("cancelled", trade=tid, order=o["id"], order_kind=o["kind"], by="close_trade")
            if self.cancel_callbacks:
                # delivered after on_tick returns (callbacks never nest)
                self._pending.append({"kind": "notice", "trade": tid, "status": "cancelled",
                                      "legs": self._order_legs(o)})
        t.status = self.closing_status
        self._event("close_trade", trade=tid, label=t.label, reason=str(reason))
        if not any(p["kind"] == "close" and p["trade"] == tid for p in self._pending):
            self._pending.append({"kind": "close", "trade": tid, "reason": str(reason),
                                  "due": self._tick_index + self.close_delay_ticks})
        return None

    def _tick_key(self) -> tuple:
        return (self._session.date if self._session else None, self._tick_index)

    # ----------------------------------------------------------------- fills
    def _deliver(self, status: str, legs: list[dict]) -> None:
        if not (self.deliver_fill_callbacks and self.has_fill_cb):
            return
        payload = {"id": "f%d" % len(self.events), "status": status,
                   "legs": [{**l, "avg_price": 0.0, "price": 0.0, "unrealized_pl": 0.0} for l in legs]}
        for _ in range(2 if self.duplicate_callbacks else 1):
            self._module["_ORD"] = payload
            self._callback("on_order_filled", "on_order_filled(ctx, _mk_order(_ORD))")

    def _settle_pending(self) -> None:
        waiting = []
        while self._pending:
            p = self._pending.pop(0)
            t = self.trades[p["trade"] - 1]
            if p.get("due", 0) > self._tick_index:
                waiting.append(p)
                continue
            if p["kind"] == "notice":
                self._deliver(p["status"], p["legs"])
                continue
            if p["kind"] == "close" and self.close_failures > 0:
                self.close_failures -= 1
                t.status = "open"
                self._event("close_unfilled", trade=t.id, label=t.label, reason=p["reason"])
                self._deliver("cancelled", t.legs)
                continue
            if p["kind"] == "entry":
                s = self.entry_slippage
                fill = t.limit * (1.0 - s) if t.effect == "credit" else t.limit * (1.0 + s)
                t.fill_price = round(fill, 4)
                t.status = "open"
                t.filled_at = self._tick.hhmmss
                self._event("entry_filled", trade=t.id, label=t.label, price=t.fill_price)
                self._deliver("filled", t.legs)
            else:
                t.exit_cost = round(t.partial_cost + (self._cost(t.legs) if t.legs else 0.0), 4)
                self._finish(t, "closed", p["reason"])
                self._deliver("filled", t.legs)
        self._pending = waiting

    def _finish(self, t: Trade, status: str, reason: str) -> None:
        t.status = status
        t.exit_at = self._tick.hhmmss
        t.exit_reason = reason
        for o in self._resting_for(t.id):
            o["state"] = "cancelled"
        self._event("exit", trade=t.id, label=t.label, reason=reason, cost=t.exit_cost,
                    pnl_per_share=t.pnl_per_share)

    def _cancel_resting(self, labels: Optional[set] = None) -> None:
        for o in list(self.orders):
            label = self.trades[o["trade"] - 1].label
            if labels is not None and None not in labels and label not in labels:
                continue
            if o["state"] == "resting":
                o["state"] = "cancelled"
                self._event("cancelled", trade=o["trade"], order=o["id"], order_kind=o["kind"], by="platform",
                            status=self.unfilled_status)
                self._deliver(self.unfilled_status, self._order_legs(o))

    @staticmethod
    def _order_legs(o: dict) -> list[dict]:
        return [{"strike": int(l["strike"]), "option_type": l["option_type"],
                 "direction": "short" if str(l["action"]).startswith("sell") else "long",
                 "quantity": int(l["quantity"])} for l in o["legs"]]

    def _check_resting(self, only_new: bool = False) -> None:
        if self.resting_fill == "never":
            return
        for o in list(self.orders):
            if o["state"] != "resting":
                continue
            if only_new and o.get("placed") != self._tick_key():
                continue
            t = self.trades[o["trade"] - 1]
            if t.status != "open":
                o["state"] = "cancelled"
                continue
            held = {(l["strike"], l["option_type"]): l for l in t.legs}
            legs = []
            for ol in o["legs"]:
                key = (int(ol["strike"]), ol["option_type"])
                if key not in held:
                    o["state"] = "orphan"
                    self.errors.append("%s %s: %s order for a leg that is not held (%s %s)" % (
                        self._session.date, self._tick.hhmmss, o["kind"], key[1], key[0]))
                    break
                legs.append(dict(held[key]))
            if o["state"] != "resting":
                continue
            cost = self._cost(legs)
            value = -cost
            if self.resting_fill == "market":
                hit = True   # the live behaviour: filled at once at the market, whatever its price
            elif o["kind"] == "take_profit":
                hit = cost <= o["price"] + 1e-9 if o["effect"] == "debit" else value >= o["price"] - 1e-9
            else:
                hit = cost >= o["price"] - 1e-9 if o["effect"] == "debit" else value <= o["price"] + 1e-9
            if not hit:
                continue
            o["state"] = "filled"
            if self.resting_fill == "market":
                fill_cost = cost
            else:
                fill_cost = o["price"] if o["effect"] == "debit" else -o["price"]
            if len(legs) == len(t.legs):
                t.exit_cost = round(t.partial_cost + fill_cost, 4)
                self._finish(t, "stopped" if o["kind"] == "stop_loss" else "closed", o["kind"])
            else:
                t.partial_cost += fill_cost
                closed = {(l["strike"], l["option_type"]) for l in legs}
                t.legs = [l for l in t.legs if (l["strike"], l["option_type"]) not in closed]
                self._event("partial_close", trade=t.id, label=t.label, order_kind=o["kind"],
                            price=o["price"], remaining=[(l["direction"], l["option_type"], l["strike"]) for l in t.legs])
            self._deliver("filled", legs)

    def _settle_session(self) -> None:
        spx = self._mark_spx()
        for t in self.trades:
            if t.date != self._session.date or t.status not in ("open", "closing", "working"):
                continue
            if t.status == "working":
                t.status = "not_filled"
                continue
            cost = 0.0
            for lg in t.legs:
                k = lg["strike"]
                intrinsic = max(k - spx, 0.0) if lg["option_type"] == "put" else max(spx - k, 0.0)
                cost += (1.0 if lg["direction"] == "short" else -1.0) * intrinsic * lg["quantity"]
            unit = min(l["quantity"] for l in t.legs) if t.legs else 1
            t.exit_cost = round(t.partial_cost + cost / unit, 4)
            self._finish(t, "closed", "settlement")

    # ------------------------------------------------------------------ run
    def _begin_session(self, s: Session) -> None:
        self._session = s
        self._tick_index = 0
        self._tick = s.ticks[0]
        self._labels_used = set()
        self._eval("_session_reset(%s)" % ("True" if self.state_mode == "session" else "False"))
        if self.call_session_start and self.has_session_start:
            self._callback("on_session_start", "on_session_start(ctx)")

    def run(self, sessions: Sequence[Session]) -> RunResult:
        for s in sessions:
            if not s.ticks:
                continue
            self._begin_session(s)
            for i, tick in enumerate(s.ticks):
                self._tick_index = i
                self._tick = tick
                if hasattr(self.chain_model, "set_clock"):
                    self.chain_model.set_clock(tick.sec)
                if tick.sec in self.cancel_resting_at:
                    self._cancel_resting(self.cancel_resting_at[tick.sec])
                self._record_marks()
                self._check_resting()
                self._callback("on_tick", "on_tick(ctx)")
                if self.resting_fill == "cross":
                    self._check_resting(only_new=True)
                self._settle_pending()
            self._settle_session()
            if self.has_session_end:
                self._callback("on_session_end", "on_session_end(ctx)")
            self.states[s.date] = self.state()
        return RunResult(trades=list(self.trades), events=list(self.events), errors=list(self.errors),
                         misuse=list(self.misuse), states=dict(self.states),
                         marks={k: list(v) for k, v in self.marks.items()}, steps=list(self.steps))

    def _record_marks(self) -> None:
        """Marks of every open position at the start of this tick (see :class:`Mark`)."""
        for t in self.trades:
            if t.status != "open" or t.date != self._session.date or not t.legs:
                continue
            shorts = []
            for lg in t.legs:
                if lg["direction"] == "short":
                    q = self._quote(lg["strike"], lg["option_type"])
                    if q is not None:
                        shorts.append(abs(q["delta"]))
            natural = self.natural(t.legs)
            self.marks.setdefault(t.id, []).append(Mark(
                time=self._tick.hhmmss, cost=round(t.partial_cost + self._cost(t.legs), 6),
                short_delta=max(shorts) if shorts else None,
                natural=None if natural is None else round(t.partial_cost + natural, 6)))

    def state(self) -> dict:
        """Current ``ctx.state`` as plain Python data."""
        return json.loads(json.dumps(self._eval("STATE"), default=str))

    # --------------------------------------------------------------- probes
    def evaluate(self, expr: str, *, date: str = "2025-03-04", at: str = "09:45", spx: float = 5000.0,
                 vix: float = 16.0) -> Any:
        """Evaluate a Starlark expression (e.g. ``_day_allowed(ctx)``) on one tick of ``date``.

        The strategy's own session reset runs first, as on a real first tick.
        """
        s = Session(date=date, ticks=[Tick(sec=_hms(at), spx=spx, vix=vix)], spx_open=spx,
                    prev_close=spx, vix_open=vix, prev_vix_close=vix)
        self._session = s
        self._tick = s.ticks[0]
        self._tick_index = 0
        self._eval("_session_reset(True)")
        if re.search(r"^def _ensure_session\(", self.code, re.M):
            self._eval("_ensure_session(ctx)")
        return self._eval(expr)

    def probe_builder(
        self,
        builder: str,
        *,
        spx: float = 5000.0,
        minutes_to_close: int = 330,
        vix: float = 16.0,
        date: str = "2025-03-04",
        chain_ok: bool = True,
    ) -> BuilderProbe:
        """Call ``builder`` once against a priced chain and decode the result."""
        sec = _CLOSE_S - int(minutes_to_close) * 60
        s = Session(date=date, ticks=[Tick(sec=sec, spx=spx, vix=vix, chain_ok=chain_ok)], spx_open=spx,
                    prev_close=spx, vix_open=vix, prev_vix_close=vix)
        self._session = s
        self._tick = s.ticks[0]
        self._tick_index = 0
        if hasattr(self.chain_model, "set_clock"):
            self.chain_model.set_clock(sec)
        self._eval("_session_reset(True)")
        if self.count_steps:
            self._eval("_steps_reset(%d)" % (-1 if self.max_steps is None else self.max_steps))
        try:
            res = self._eval("_decode(%s(_BCTX))" % builder)
        except _sl.StarlarkError as exc:
            return BuilderProbe(returned_none=False, error=str(exc).strip(), steps=self._probe_steps())
        steps = self._probe_steps()
        if res is None:
            return BuilderProbe(returned_none=True, steps=steps)
        problems = self._validate_order(res)
        if "bad" in res:
            return BuilderProbe(returned_none=False, problems=problems, steps=steps)
        legs = [(str(l["action"]).split(" ")[0], l["option_type"], int(l["strike"]), int(l["quantity"]))
                for l in res["legs"]]
        net = self._net_sell_minus_buy(res["legs"]) if not any("not a listed" in p for p in problems) else None
        return BuilderProbe(returned_none=False, legs=legs, price=res["price"], effect=res["effect"],
                            net_mid=None if net is None else round(net, 4), problems=problems, steps=steps)

    def _probe_steps(self) -> Optional[int]:
        return int(self._eval('_STEPS["n"]')) if self.count_steps else None


# ---------------------------------------------------------------------------
# The platform's opening (the live IV evidence) and a realistic intraday volatility
# ---------------------------------------------------------------------------


def atm_iv_reference(spot: float, strike: float, price: float, minutes: float) -> Optional[float]:
    """The ATM IV (annualised %) IV_SOURCE ATM_0DTE reads, solved independently of the generated code.

    WhisperTrades' convention: the Black-Scholes volatility at which a straddle on ``strike``
    (call + put, no rate or dividend) with the underlying at ``spot`` is worth ``price``, with
    the actual time to expiry, ``minutes`` / (365 x 1440) years, found by bisection (200 halvings
    of 0-5000 %, with ``math.erfc``). ``None`` when no volatility gives that price (at or below the
    straddle's intrinsic value, or at or above spot + strike) or under a minute to the close.
    """
    if minutes < 1 or spot <= 0 or strike <= 0 or price <= abs(spot - strike) or price >= spot + strike:
        return None
    lnk = math.log(spot / strike)
    rt = math.sqrt(minutes / 525600.0)

    def straddle(sigma: float) -> float:
        w = sigma * rt
        d1 = lnk / w + w / 2.0
        d2 = d1 - w
        n1, n2 = 0.5 * math.erfc(-d1 / math.sqrt(2.0)), 0.5 * math.erfc(-d2 / math.sqrt(2.0))
        return spot * (2.0 * n1 - 1.0) - strike * (2.0 * n2 - 1.0)

    lo, hi = 1e-12, 50.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if straddle(mid) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2.0 * 100.0


class IntradayVolChain(BlackScholesChain):
    """:class:`BlackScholesChain` priced at ``scale`` x the VIX in calendar time (default 2.2).

    The plain chain prices at sigma = VIX on calendar minutes, so an ATM IV read on calendar
    time comes out at the VIX by construction. On real 0DTE SPX quotes it reads about 2 to 2.3
    times the VIX: a 0DTE straddle prices the variance left in the trading session, while
    calendar time spreads a day's variance over all its 1,440 minutes (were all of it in the
    390 trading minutes, the ratio would be sqrt(1440 / 390) = 1.9). Thresholds on that IV are
    tested here on that scale. Every other keyword is :class:`BlackScholesChain`'s.
    """

    def __init__(self, scale: float = 2.2, **kw: Any) -> None:
        super().__init__(**kw)
        self.scale = float(scale)

    def theo(self, spx: float, strike: float, mtc: float, vix: float, option_type: str) -> tuple[float, float]:
        return super().theo(spx, strike, mtc, vix * self.scale, option_type)


@dataclass(frozen=True)
class ChainRead:
    """One option-chain read a strategy made (:class:`OpeningHarness`)."""

    date: str
    time: str                         # HH:MM:SS
    call: str                         # option_chain, option, atm_strike, find_strike_*, expected_move
    callback: Optional[str]           # on_tick, on_order_filled, ...; None in a probe
    builder: bool                     # read inside a builder (called by ctx.open_trade)


#: The chain reads :class:`OpeningHarness` records (the ``ctx`` call each ``py_`` function serves).
_CHAIN_CALLS = {"py_chain": "option_chain", "py_option": "option", "py_atm_strike": "atm_strike",
                "py_find_strike_by_delta": "find_strike_by_delta",
                "py_find_strike_by_offset": "find_strike_by_offset", "py_find_strike_at": "find_strike_at",
                "py_expected_move": "expected_move"}


class OpeningHarness(Harness):
    """:class:`Harness` with the platform's opening as the live IV evidence suggests it.

    On the live platform the strategies that read the 0DTE chain from ``on_tick`` at the
    session's first ticks (the ATM IV, before the entry window) made no entry on almost every
    session, while the same gates without that read traded normally (docs/platform_notes.md,
    section 7). The model, knob by knob (``Harness``' own knobs pass through unchanged):

    ``first_tick``          ``HH:MM[:SS]``: the ticks of every session before it are dropped
                            (default ``"09:31"``: the project owner, "the earliest time is 9:31";
                            ``None`` keeps them)
    ``unquoted_ticks``      the first N ticks of every session have no 0DTE quotes (default 0)
    ``unquoted``            what a chain read does on those ticks: ``"raise"`` (default:
                            ``ctx.atm_strike``, ``ctx.option`` and ``ctx.find_strike_*`` fail with a
                            runtime error), ``"none"`` (they return ``None``) or ``"no_mid"``
                            (``ctx.option`` quotes no bid, ask or mid; the strike calls return
                            ``None`` but ``ctx.atm_strike``)
    ``sentinels``           the documented ``None`` sentinels that hold on those ticks, a subset of
                            ``("option_chain", "expected_move")`` (default both): each listed call
                            returns ``None`` there ("None when the tick has no chain data", "None
                            early"); one left out returns its usual value (the sentinel fails), so
                            a strategy relying on it reads on into the unquoted calls
    ``error_ends_session``  after a callback error the strategy gets no more callbacks that session
                            (default True; positions still fill and settle; ``ended`` maps each such
                            date to the time of the error)
    ``record_chain_reads``  record every chain read in ``chain_reads`` (:class:`ChainRead`; default True)

    The quotes, the clock and everything else are :class:`Harness`', and ``evaluate`` /
    ``probe_builder`` are never unquoted.
    """

    def __init__(self, code: str, *, first_tick: Optional[str] = "09:31", unquoted_ticks: int = 0,
                 unquoted: str = "raise", error_ends_session: bool = True, record_chain_reads: bool = True,
                 sentinels: Sequence[str] = ("option_chain", "expected_move"), **kw: Any) -> None:
        if unquoted not in ("raise", "none", "no_mid"):
            raise ValueError("unquoted must be raise, none or no_mid")
        if not set(sentinels) <= {"option_chain", "expected_move"}:
            raise ValueError("sentinels must name option_chain and/or expected_move")
        self.sentinels = frozenset(sentinels)
        if int(unquoted_ticks) < 0:
            raise ValueError("unquoted_ticks must be >= 0")
        self.first_tick = None if first_tick is None else _hms(first_tick)
        self.unquoted_ticks = int(unquoted_ticks)
        self.unquoted = unquoted
        self.error_ends_session = bool(error_ends_session)
        self.record_chain_reads = bool(record_chain_reads)
        self.chain_reads: list[ChainRead] = []
        self.ended: dict[str, Optional[str]] = {}
        self._running = False
        self._in_builder = False
        self._raised = False
        super().__init__(code, **kw)

    # ----------------------------------------------------------------- the run
    def run(self, sessions: Sequence[Session]) -> RunResult:
        if self.first_tick is not None:
            import dataclasses

            sessions = [dataclasses.replace(s, ticks=[t for t in s.ticks if t.sec >= self.first_tick])
                        for s in sessions]
        self._running = True
        try:
            return super().run(sessions)
        finally:
            self._running = False

    def _eval(self, src: str):
        try:
            return super()._eval(src)
        except _sl.StarlarkError:
            if self._in_callback:
                self._raised = True
            raise

    def _callback(self, name: str, src: str) -> None:
        day = self._session.date if self._session is not None else None
        if self.error_ends_session and day in self.ended:
            return
        self._raised = False
        try:
            super()._callback(name, src)
        finally:
            self._in_builder = False
        if self._raised and self.error_ends_session and day is not None:
            self.ended[day] = self._tick.hhmmss if self._tick is not None else None
            self._event("strategy_ended", callback=name)

    # ----------------------------------------------------------- chain reads
    def _read(self, fn: str) -> Optional[str]:
        """Record a chain read; the ``unquoted`` mode when this tick has no quotes, else ``None``."""
        if self.record_chain_reads and self._session is not None and self._tick is not None:
            self.chain_reads.append(ChainRead(date=self._session.date, time=self._tick.hhmmss,
                                              call=_CHAIN_CALLS[fn], callback=self._in_callback or None,
                                              builder=self._in_builder))
        if self._running and self._tick_index < self.unquoted_ticks:
            return self.unquoted
        return None

    def _refuse(self, fn: str):
        raise RuntimeError("ctx.%s: no 0DTE quotes yet (unquoted opening)" % _CHAIN_CALLS[fn])

    def py_can_open(self, label):
        ok = super().py_can_open(label)
        self._in_builder = bool(ok)  # the builder runs next
        return ok

    def py_open(self, label, res):
        self._in_builder = False
        return super().py_open(label, res)

    def py_chain(self):
        mode = self._read("py_chain")
        return None if mode and "option_chain" in self.sentinels else super().py_chain()

    def py_expected_move(self):
        mode = self._read("py_expected_move")
        return None if mode and "expected_move" in self.sentinels else super().py_expected_move()

    def py_option(self, strike, option_type):
        mode = self._read("py_option")
        if mode == "raise":
            self._refuse("py_option")
        if mode == "none":
            return None
        q = super().py_option(strike, option_type)
        if mode == "no_mid" and q is not None:
            q = dict(q, mid=None, bid=None, ask=None)
        return q

    def py_atm_strike(self):
        mode = self._read("py_atm_strike")
        if mode == "raise":
            self._refuse("py_atm_strike")
        return None if mode == "none" else super().py_atm_strike()

    def py_find_strike_by_delta(self, option_type, delta):
        mode = self._read("py_find_strike_by_delta")
        if mode == "raise":
            self._refuse("py_find_strike_by_delta")
        return None if mode else super().py_find_strike_by_delta(option_type, delta)

    def py_find_strike_by_offset(self, option_type, points):
        mode = self._read("py_find_strike_by_offset")
        if mode == "raise":
            self._refuse("py_find_strike_by_offset")
        return None if mode else super().py_find_strike_by_offset(option_type, points)

    def py_find_strike_at(self, option_type, price, *flags):
        mode = self._read("py_find_strike_at")
        if mode == "raise":
            self._refuse("py_find_strike_at")
        return None if mode else super().py_find_strike_at(option_type, price, *flags)

    def tick_reads(self, before: Optional[str] = None) -> list[ChainRead]:
        """The chain reads ``on_tick`` made outside a builder (before ``before`` when given)."""
        cut = None if before is None else _hms(before)
        return [r for r in self.chain_reads if r.callback == "on_tick" and not r.builder
                and (cut is None or _hms(r.time) < cut)]
