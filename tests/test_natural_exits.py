"""Exits decided and closed at the natural price (the bid / ask), not at the mids.

The position's value for every price-based exit is its natural cost to close:
each short leg bought back at its ask, each long leg sold at its bid, with the
signs and quantities of ``ctx.net_mid`` (a missing or better-than-mid side at
the leg's mid; a leg without a mid makes the position unpriceable for that
tick). When an exit trips, the close is one limit (``ctx.take_profit_order``)
for every leg held at that natural price rounded against us onto the tick grid
(a credit book's cost up, a debit book's value down), or ``ctx.close_trade``
when no such limit exists. The limit is never re-priced or placed again (the
platform has no cancel and no replace): one still open EXIT_RETRY_S after the
request, or reported unfilled sooner (then on the next tick), is handed to
``ctx.close_trade(trade, reason + "_escalated")``; that hand-over comes at
15:59:00 at the latest (ESCALATE_BEFORE_CLOSE_S before ``ctx.session_close()``),
and an exit decided from then on has no time for a limit and is
``ctx.close_trade`` at once.

(a) the natural cost on every structure (credit, debit and mixed books, long
and short legs, POSITION_SIZE 2) with wide and lopsided spreads; (b) every
price-based exit decided at the natural price; (c) the missing-side and
missing-mid fallbacks; (d) the close's rounding and price conventions; (e)
escalation timing (unfilled, cancelled, duplicate callbacks, close failures,
persisted state without ``on_session_start``, the session's last minute),
never two live closing orders; (f) the exit reasons and same-tick priorities.
"""

from __future__ import annotations

import math

import pytest

pytest.importorskip("starlark")

from starlark_harness import Harness, ScriptedChain, session  # noqa: E402

from backend.engine_parts import ESCALATE_BEFORE_CLOSE_S, EXIT_RETRY_S  # noqa: E402
from backend.param_catalog import validate_definition  # noqa: E402
from backend.signals.entrymodels import STRUCTURES  # noqa: E402
from backend.starlark_gen import generate_strategy_code  # noqa: E402
from test_strategy_exits import DAY, SPX, _at, _exit, _filled, _legs, _mids, run  # noqa: E402
from test_strategy_exits import _late as _late_session  # noqa: E402

START = "09:45"          # entry tick; the scripted quotes start a minute later (k >= 1)


def close_limit(natural: float, debit: bool) -> float:
    """The nearest tick-grid price ($0.05 below $3.00, $0.10 from $3.00) never better than the natural
    one: a credit book's cost to close rounded up (at least $0.05), a debit book's value rounded down."""
    v = -natural if debit else natural
    tick = 0.05 if v < 3.0 else 0.10
    p = (math.floor if debit else math.ceil)(round(v / tick, 6)) * tick
    return round(p if debit else max(p, 0.05), 2)


def _definition(structure: str, **params) -> dict:
    p = {"signal_type": "time", "STRUCTURE": structure, "ENTRY_TIME_START": START, "ENTRY_TIME_END": "15:00"}
    if structure in ("short_straddle", "short_strangle", "short_butterfly"):
        p["WING_WIDTH"] = 25
    p.update(params)
    assert validate_definition(p) == [], (structure, validate_definition(p))
    return p


def _fixed_quotes(code: str, structure: str, short_mid: float, long_mid: float, step: float = 0.1,
                  **chain) -> tuple[ScriptedChain, list, dict]:
    """A chain whose legs keep fixed mids from a minute after the entry (shorts ``short_mid`` + i x
    ``step``, longs ``long_mid`` + i x ``step``, i the leg's index); ``(chain, legs, mids)``."""
    legs = _legs(code, structure, START)
    mids = {}
    for i, (action, kind, strike, _) in enumerate(legs):
        mids[(strike, kind)] = round((short_mid if action == "sell" else long_mid) + i * step, 4)
    scripted = {key: (lambda k, m=m: None if k < 1 else m) for key, m in mids.items()}
    return ScriptedChain(mids=scripted, t0=START, **chain), legs, mids


def _natural_by_hand(legs: list, mids: dict, bid_spread, ask_spread, missing=()) -> float:
    """The per-unit cost to close at the natural price, from the scripted mids and spreads: a short
    leg (entered with a sell) bought at mid + ask spread, a long leg sold at max(mid - bid spread, 0);
    a side named in ``missing`` (``(strike, type, "bid" | "ask")``) counts as the mid."""
    total, unit = 0.0, None
    for action, kind, strike, qty in legs:
        m = mids[(strike, kind)]
        if action == "sell":
            x = m if (strike, kind, "ask") in missing else m + ask_spread
            total += x * qty
        else:
            x = m if (strike, kind, "bid") in missing else max(m - bid_spread, 0.0)
            total -= x * qty
        unit = qty if unit is None else min(unit, qty)
    return total / unit


def _closes(result, trade) -> list:
    return [e for e in result.events if e.get("trade") == trade.id
            and e["kind"] in ("take_profit_order", "close_trade")]


def _one_close_order_at_a_time(result) -> None:
    """Never two live closing orders on a trade: no resting order refused, and every placement after
    the first comes after the previous one ended (filled or cancelled)."""
    assert result.kinds("resting_refused") == []
    for t in result.trades:
        placed = [e for e in result.events if e["kind"] == "take_profit_order" and e["trade"] == t.id]
        ended = [e for e in result.events if e["kind"] == "cancelled" and e["trade"] == t.id]
        assert len(ended) >= len(placed) - 1, ([e["time"] for e in placed], [e["time"] for e in ended])


# ---------------------------------------------------------------------------
# (a) the natural cost on every structure
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("size", [1, 2])
@pytest.mark.parametrize("structure", sorted(STRUCTURES))
def test_the_close_is_one_limit_at_the_natural_price_on_every_structure(structure, size):
    """A time stop (no price needed) closes every leg with one limit at the natural price, computed
    here by hand from the quotes: bids 0.10 and asks 0.20 from the mid (lopsided), quantities 2."""
    debit = STRUCTURES[structure].effect == "debit"
    code = generate_strategy_code("t_nat", _definition(structure, TIME_STOP_MINUTES=5, POSITION_SIZE=size))
    # a credit book's shorts are worth more than its wings; a debit book's longs more than its shorts
    chain, legs, mids = _fixed_quotes(code, structure, 1.0 if not debit else 0.4, 0.4 if not debit else 1.5,
                                      bid_spread=0.10, ask_spread=0.20)
    assert {q for *_, q in legs} == {size}
    result = Harness(code, chain=chain).run([session(DAY, SPX, end="10:30")])
    assert result.errors == []
    (trade,) = result.trades
    natural = _natural_by_hand(legs, mids, 0.10, 0.20)
    assert _exit(result) == ("09:50:00", "time_stop")
    (order,) = _closes(result, trade)
    assert order["kind"] == "take_profit_order" and order["time"] == "09:50:00"
    assert order["natural"] == pytest.approx(natural)
    assert order["effect"] == ("credit" if debit else "debit")
    assert order["price"] == pytest.approx(close_limit(natural, debit))
    # every leg, the other way round, at its quantity
    assert sorted(order["legs"]) == sorted(("buy" if a == "sell" else "sell", k, s, q) for a, k, s, q in legs)
    assert order["marketable"] is True
    assert _filled(result) == ("09:51:00", "take_profit")
    assert trade.exit_cost == pytest.approx(-order["price"] if debit else order["price"])


@pytest.mark.parametrize("ask_spread", [0.05, lambda strike, kind, mid: 0.05 + 0.1 * mid])
def test_spreads_that_widen_with_the_price_are_read_leg_by_leg(ask_spread):
    code = generate_strategy_code("t_nat", _definition("ic", TIME_STOP_MINUTES=5))
    chain, legs, mids = _fixed_quotes(code, "ic", 1.2, 0.3, bid_spread=0.05, ask_spread=ask_spread)
    result = Harness(code, chain=chain).run([session(DAY, SPX, end="10:30")])
    (order,) = result.kinds("take_profit_order")
    asks = {k: (ask_spread(*k, m) if callable(ask_spread) else ask_spread) for k, m in mids.items()}
    natural = sum((mids[(s, k)] + asks[(s, k)]) if a == "sell" else -(mids[(s, k)] - 0.05) for a, k, s, _ in legs)
    assert order["natural"] == pytest.approx(natural) and order["price"] == close_limit(natural, False)


# ---------------------------------------------------------------------------
# (b) every price-based exit decides at the natural price
# ---------------------------------------------------------------------------
#
# The scripted paths are profit fractions at the natural price (test_strategy_exits._mids): at the
# mids the same position shows HALF x legs more profit (pcs: 0.05 of its 2.00 credit, put debit
# spread: 0.05 of its 2.00 debit), so each path below is reached at the mids before (a target) or
# after (a stop) it is reached at the natural price.


@pytest.mark.parametrize("structure,params,path,decided", [
    # natural 45 % (50 % at the mids) for 9 minutes, then 50 %
    ("pcs", {"PROFIT_TARGET_PCT": 50}, lambda k: 0.45 if k < 10 else 0.5, ("09:55:00", "profit_target")),
    # the same under CLOSE_SHORT_ONLY (its buy-back decides on the whole position's natural price)
    ("pcs", {"PROFIT_TARGET_PCT": 50, "CLOSE_SHORT_ONLY": True}, lambda k: 0.45 if k < 10 else 0.5,
     ("09:55:00", "profit_target")),
    # a debit book: natural 97.5 % (102.5 % at the mids), then 100 %
    ("put_debit_spread", {"PROFIT_TARGET_PCT": 100}, lambda k: 0.975 if k < 10 else 1.0,
     ("09:55:00", "profit_target")),
    # the stop: natural -200 % at minute 5 (-195 % at the mids; -205 % from minute 10)
    ("pcs", {"STOP_LOSS_PCT": 200}, lambda k: 0.0 if k < 5 else -2.0 if k < 10 else -2.1,
     ("09:50:00", "stop_loss")),
    ("put_debit_spread", {"STOP_LOSS_PCT": 50}, lambda k: 0.0 if k < 5 else -0.5 if k < 10 else -0.55,
     ("09:50:00", "stop_loss")),
    # a graduated target of 40 % through minute 30: natural 37 % (42 % at the mids), then 41 %
    ("pcs", {"EXIT_METHOD": "graduated_tp", "GRADUATED_TP": "(30,40)"}, lambda k: 0.37 if k < 20 else 0.41,
     ("10:05:00", "graduated_tp")),
    # a graduated stop of -100 % through minute 30: natural -100 % at minute 5 (-95 % at the mids)
    ("pcs", {"EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(30,-100)"},
     lambda k: 0.0 if k < 5 else -1.0 if k < 10 else -1.1, ("09:50:00", "graduated_stop")),
    # the profit premium value: a natural cost of 0.55 (0.45 at the mids) for 9 minutes, then 0.50
    ("pcs", {"PREMIUM_STOP": 0.5}, lambda k: 0.725 if k < 10 else 0.75, ("09:55:00", "premium_target")),
    # the trailing stop (from the entry): the natural peak 30 % at minute 6, given back 20 points at
    # minute 11 (the mids show the same shape 2.5 points higher, so this one is the same on both)
    ("pcs", {"EXIT_METHOD": "trailing_stop", "TRAIL_PCT": 20},
     lambda k: min(0.05 * k, 0.3) if k <= 6 else 0.3 - 0.04 * (k - 6), ("09:56:00", "trailing_stop")),
])
def test_every_price_based_exit_decides_at_the_natural_price(structure, params, path, decided):
    result, _, _ = run(structure, path, **params)
    assert _exit(result) == decided


def test_a_trail_arms_on_the_natural_profit():
    """ARM_PCT 20: a natural peak of 18 % (20.5 % at the mids) never arms the trail, so the give-back to
    5 % does not close; a natural peak of 22 % does."""
    params = {"EXIT_METHOD": "trailing_profit", "ARM_PCT": 20, "TRAIL_PCT": 10}
    for top, decided in ((0.18, "settlement"), (0.22, "trailing_profit")):
        path = (lambda k, top=top: top * min(k, 6) / 6 if k <= 6 else max(0.05, top - 0.03 * (k - 6)))
        result, _, _ = run("pcs", path, **params)
        assert _exit(result)[1] == decided, (top, _exit(result))


def test_the_target_waits_for_the_natural_price_on_one_second_ticks():
    """The mids reach the target a whole minute before the natural price does: no close before."""
    result, _, _ = run("ic", lambda k: 0.47 if k < 10 else 0.5, PROFIT_TARGET_PCT=50, step_s=1, end="10:00")
    assert _exit(result) == ("09:55:00", "profit_target")
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["09:55:00"]


# ---------------------------------------------------------------------------
# (c) a missing bid / ask counts as the mid; a missing mid makes the position unpriceable
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("side", ["ask", "bid"])
def test_a_missing_side_counts_as_the_mid(side):
    code = generate_strategy_code("t_nat", _definition("ic", TIME_STOP_MINUTES=5))
    legs = _legs(code, "ic", START)
    # the first short (ask) / the first long (bid) quotes without that side
    strike, kind = next((s, k) for a, k, s, _ in legs if (a == "sell") == (side == "ask"))
    chain, legs, mids = _fixed_quotes(code, "ic", 1.0, 0.4, missing=lambda s, k: (side,) if (s, k) == (
        strike, kind) else ())
    result = Harness(code, chain=chain).run([session(DAY, SPX, end="10:30")])
    assert result.errors == []
    (order,) = result.kinds("take_profit_order")
    natural = _natural_by_hand(legs, mids, 0.05, 0.05, missing={(strike, kind, side)})
    assert order["natural"] == pytest.approx(natural) and order["price"] == close_limit(natural, False)


def _dark(times: set):
    """``missing`` for ScriptedChain: every leg without a mid while the chain's clock is in ``times``."""
    holder = {}

    def missing(strike, kind):
        return ("mid", "bid", "ask") if holder["chain"].sec in times else ()
    return holder, missing


def _seconds(a: str, b: str) -> set:
    h1, m1 = map(int, a.split(":"))
    h2, m2 = map(int, b.split(":"))
    return set(range(h1 * 3600 + m1 * 60, h2 * 3600 + m2 * 60 + 1))


def test_a_stop_waits_while_the_position_cannot_be_priced():
    """The natural stop is reached at 09:50, but no leg has a mid 09:50 - 09:53: decided at 09:54."""
    code = generate_strategy_code("t_nat", _definition("pcs", STOP_LOSS_PCT=200))
    legs = _legs(code, "pcs", START)
    holder, missing = _dark(_seconds("09:50", "09:53"))
    chain = ScriptedChain(mids=_mids("pcs", legs, lambda k: 0.0 if k < 5 else -2.1), t0=START, missing=missing)
    holder["chain"] = chain
    result = Harness(code, chain=chain).run([session(DAY, SPX, end="10:30")])
    assert result.errors == []
    assert _exit(result) == ("09:54:00", "stop_loss")


@pytest.mark.parametrize("params,decided", [
    ({"TIME_STOP_MINUTES": 5, "STOP_LOSS_PCT": 200}, ("09:50:00", "time_stop")),
    ({"EXIT_TIME": "09:51", "STOP_LOSS_PCT": 200}, ("09:51:00", "exit_time")),
])
def test_time_exits_fire_while_unpriceable_and_close_with_close_trade(params, decided):
    """No mids from 09:48: the time exits still fire; with no natural price the close is ctx.close_trade."""
    code = generate_strategy_code("t_nat", _definition("pcs", **params))
    legs = _legs(code, "pcs", START)
    holder, missing = _dark(_seconds("09:48", "10:29"))
    chain = ScriptedChain(mids=_mids("pcs", legs, lambda k: 0.0), t0=START, missing=missing)
    holder["chain"] = chain
    result = Harness(code, chain=chain).run([session(DAY, SPX, end="10:30")])
    assert result.errors == []
    assert _exit(result) == decided
    assert result.kinds("take_profit_order") == []
    assert [(e["time"], e["reason"]) for e in result.kinds("close_trade")] == [decided]


def test_the_delta_stop_fires_while_unpriceable():
    """SHORT_DELTA_STOP reads the deltas, which stay quoted without a mid."""
    code = generate_strategy_code("t_nat", _definition("pcs", SHORT_DELTA_STOP=0.5, STOP_LOSS_PCT=300))
    legs = _legs(code, "pcs", START)
    short = next((s, k) for a, k, s, _ in legs if a == "sell")
    holder, missing = _dark(_seconds("09:48", "10:29"))
    chain = ScriptedChain(mids=_mids("pcs", legs, lambda k: 0.0), t0=START, missing=missing,
                          deltas={short: lambda k: None if k < 1 else (-0.3 if k < 5 else -0.6)})
    holder["chain"] = chain
    result = Harness(code, chain=chain).run([session(DAY, SPX, end="10:30")])
    assert _exit(result) == ("09:50:00", "short_delta_stop")
    assert [e["reason"] for e in result.kinds("close_trade")] == ["short_delta_stop"]


# ---------------------------------------------------------------------------
# (d) rounding against us, price conventions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("natural,price", [
    (1.07, 1.10), (1.05, 1.05), (0.725, 0.75), (0.01, 0.05), (2.97, 3.00), (3.04, 3.10), (3.10, 3.10),
    (0.0, None), (-0.20, None),
])
def test_a_credit_close_pays_its_natural_cost_rounded_up(natural, price):
    """pcs: the short's ask less the wing's bid (0.40 below its mid of 0.50 + its ask spread): the limit
    is the natural cost rounded up to the tick grid; a cost of $0 or less is no limit (ctx.close_trade)."""
    code = generate_strategy_code("t_nat", _definition("pcs", TIME_STOP_MINUTES=5))
    chain, legs, mids = _fixed_quotes(code, "pcs", natural + 0.40, 0.50, step=0.0)
    assert _natural_by_hand(legs, mids, 0.05, 0.05) == pytest.approx(natural)
    result = Harness(code, chain=chain).run([session(DAY, SPX, end="10:30")])
    (trade,) = result.trades
    (order,) = _closes(result, trade)
    if price is None:
        assert (order["kind"], order["reason"]) == ("close_trade", "time_stop")
    else:
        assert (order["kind"], order["effect"], order["price"]) == ("take_profit_order", "debit", price)


@pytest.mark.parametrize("value,price", [
    (1.03, 1.00), (1.05, 1.05), (2.99, 2.95), (3.06, 3.00), (3.10, 3.10), (0.07, 0.05), (0.04, None),
])
def test_a_debit_close_receives_its_natural_value_rounded_down(value, price):
    """put debit spread: the long's bid less the sold wing's ask (0.55): the limit is the value rounded
    down to the tick grid; a value below $0.05 is no limit (ctx.close_trade)."""
    code = generate_strategy_code("t_nat", _definition("put_debit_spread", TIME_STOP_MINUTES=5))
    chain, legs, mids = _fixed_quotes(code, "put_debit_spread", 0.50, value + 0.60, step=0.0)
    assert -_natural_by_hand(legs, mids, 0.05, 0.05) == pytest.approx(value)
    result = Harness(code, chain=chain).run([session(DAY, SPX, end="10:30")])
    (trade,) = result.trades
    (order,) = _closes(result, trade)
    if price is None:
        assert (order["kind"], order["reason"]) == ("close_trade", "time_stop")
    else:
        assert (order["kind"], order["effect"], order["price"]) == ("take_profit_order", "credit", price)


class _LooseSnap(Harness):
    """A platform whose ctx.snap_to_tick returns $3.00 with float noise (``noise``) below ctx.cmp's
    tolerance: the $0.05 / $0.10 tick switch must read it as $3.00 (ctx.cmp, as the old resting
    target's _tick_round did), not compare the raw float."""

    noise = 0.0

    def py_snap_to_tick(self, price):
        p = super().py_snap_to_tick(price)
        return p + self.noise if p is not None and abs(p - 3.0) < 1e-9 else p


@pytest.mark.parametrize("structure,params,mid,noise,effect,price", [
    # a credit cost of 3.04: snapped to 3.00 - noise, one $0.10 tick up (not $0.05: 3.00, below the cost)
    ("pcs", {}, None, -1e-12, "debit", 3.10),
    # a debit value of 2.98: snapped to 3.00 + noise, one $0.05 tick down (not $0.10: 2.90)
    ("put_debit_spread", {}, None, 1e-12, "credit", 2.95),
    # the CLOSE_SHORT_ONLY buy-back: the short's ask of 3.04
    ("pcs", {"CLOSE_SHORT_ONLY": True}, 2.99, -1e-12, "debit", 3.10),
])
def test_the_tick_switch_at_3_reads_the_snapped_price_with_ctx_cmp(structure, params, mid, noise, effect, price):
    code = generate_strategy_code("t_nat", _definition(structure, TIME_STOP_MINUTES=5, **params))
    if structure == "pcs":
        chain, legs, mids = _fixed_quotes(code, "pcs", mid or 3.04 + 0.40, 0.50, step=0.0)
    else:
        chain, legs, mids = _fixed_quotes(code, "put_debit_spread", 0.50, 2.98 + 0.60, step=0.0)
    harness = _LooseSnap(code, chain=chain)
    harness.noise = noise
    result = harness.run([session(DAY, SPX, end="10:30")])
    assert result.errors == []
    (trade,) = result.trades
    order = _closes(result, trade)[0]
    assert (order["kind"], order["effect"]) == ("take_profit_order", effect)
    assert order["price"] == pytest.approx(price)


# ---------------------------------------------------------------------------
# (e) unfilled closes: never re-priced or placed again; escalated to ctx.close_trade after
# EXIT_RETRY_S, or on the next tick once reported unfilled
# ---------------------------------------------------------------------------


def _cso_free_stop(**harness):
    """A pcs stop decided at 09:50:00 on 1 s ticks (the natural price runs away after it)."""
    return run("pcs", lambda k: 0.0 if k < 5 else -2.0 - 0.01 * (k - 5), STOP_LOSS_PCT=200, step_s=1,
               stepped=False, end="09:55", harness=harness)


def test_a_close_that_never_fills_is_escalated_once_after_exit_retry_s():
    result, _, _ = _cso_free_stop(resting_fill="never", cancel_callbacks=True)
    (trade,) = result.trades
    assert EXIT_RETRY_S == 60
    assert [(e["time"], e["kind"]) for e in _closes(result, trade)] == [
        ("09:50:00", "take_profit_order"), ("09:51:00", "close_trade")]
    assert result.kinds("close_trade")[0]["reason"] == "stop_loss_escalated"
    assert [(e["time"], e["event"]) for e in result.logs() if e["event"].startswith("exit")] == [
        ("09:50:00", "exit"), ("09:51:00", "exit_escalated")]
    # ctx.close_trade cancelled the limit before it closed the trade: one closing order at a time
    (cancel,) = result.kinds("cancelled")
    assert cancel["time"] == "09:51:00" and cancel["by"] == "close_trade"
    _one_close_order_at_a_time(result)
    assert _filled(result) == ("09:51:00", "stop_loss_escalated")


@pytest.mark.parametrize("status", ["cancelled", "rejected", "expired"])
@pytest.mark.parametrize("duplicate", [False, True])
def test_a_close_reported_unfilled_goes_to_close_trade_at_once(duplicate, status):
    """The platform ends the limit at 09:50:20 (reported to on_order_filled, twice with duplicate
    callbacks): nothing of the close works any more, so the escalation comes at once instead of at
    09:51:00 -- one ctx.close_trade, no second limit (a limit is never placed again)."""
    result, _, _ = _cso_free_stop(resting_fill="never", cancel_resting_at=["09:50:20"], cancel_callbacks=True,
                                  duplicate_callbacks=duplicate, unfilled_status=status)
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["09:50:00"]
    assert [(e["time"], e["event"]) for e in result.logs() if e["event"].startswith("exit")] == [
        ("09:50:00", "exit"), ("09:50:20", "exit_escalated")]
    assert [(e["time"], e["reason"]) for e in result.kinds("close_trade")] == [("09:50:20", "stop_loss_escalated")]
    assert _filled(result) == ("09:50:20", "stop_loss_escalated")
    _one_close_order_at_a_time(result)


def test_a_cancel_that_is_not_reported_waits_for_the_clock():
    """An end of the limit the code never hears about: the clock escalates it a minute after the request."""
    result, _, _ = _cso_free_stop(resting_fill="never", cancel_resting_at=["09:50:20"], cancel_callbacks=True,
                                  deliver_fill_callbacks=False)
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["09:50:00"]
    assert [(e["time"], e["reason"]) for e in result.kinds("close_trade")] == [("09:51:00", "stop_loss_escalated")]


def test_an_escalated_close_that_comes_back_unfilled_is_requested_again_every_minute():
    result, _, _ = _cso_free_stop(resting_fill="never", close_failures=2)
    assert [(e["time"], e["reason"]) for e in result.kinds("close_trade")] == [
        ("09:51:00", "stop_loss_escalated"), ("09:52:00", "stop_loss_escalated"), ("09:53:00", "stop_loss_escalated")]
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["09:50:00"]
    assert _filled(result) == ("09:53:00", "stop_loss_escalated")


def test_a_close_trade_fallback_is_retried_as_before():
    """Unpriceable at the exit (no mids 09:50 - 09:52): ctx.close_trade at once; unfilled, again a
    minute later (not escalated: it already was the market close)."""
    code = generate_strategy_code("t_nat", _definition("pcs", TIME_STOP_MINUTES=5))
    legs = _legs(code, "pcs", START)
    holder, missing = _dark(_seconds("09:50", "09:52"))
    chain = ScriptedChain(mids=_mids("pcs", legs, lambda k: 0.0), t0=START, missing=missing)
    holder["chain"] = chain
    result = Harness(code, chain=chain, close_failures=1).run([session(DAY, SPX, end="10:30")])
    assert [(e["time"], e["reason"]) for e in result.kinds("close_trade")] == [
        ("09:50:00", "time_stop"), ("09:51:00", "time_stop")]
    assert result.kinds("take_profit_order") == []


@pytest.mark.parametrize("state_mode,session_start", [("persist", False), ("persist", True), ("session", False)])
def test_closes_work_on_every_session_with_persisted_state(state_mode, session_start):
    """Two sessions, the state kept (with or without on_session_start): each day's stop is closed by one
    limit at its natural price, escalated after a minute when it never fills."""
    result, _, _ = run("pcs", lambda k: 0.0 if k < 5 else -2.1, STOP_LOSS_PCT=200, days=2,
                       harness={"resting_fill": "never", "state_mode": state_mode,
                                "call_session_start": session_start})
    assert [(t.date, t.exit_reason) for t in result.trades] == [
        ("2025-03-04", "stop_loss_escalated"), ("2025-03-05", "stop_loss_escalated")]
    assert [(e["date"], e["time"]) for e in result.kinds("take_profit_order")] == [
        ("2025-03-04", "09:50:00"), ("2025-03-05", "09:50:00")]
    assert [(e["date"], e["time"]) for e in result.kinds("close_trade")] == [
        ("2025-03-04", "09:51:00"), ("2025-03-05", "09:51:00")]
    _one_close_order_at_a_time(result)


@pytest.mark.parametrize("fill,closed", [("next_tick", ("09:50:01", "take_profit")),
                                         ("cross", ("09:50:00", "take_profit")),
                                         ("market", ("09:50:01", "take_profit")),
                                         ("never", ("09:51:00", "stop_loss_escalated"))])
def test_the_close_fills_at_its_limit_or_at_the_market(fill, closed):
    """next_tick / cross fill the limit at its price, market at the mids, never not at all (escalated)."""
    result, _, _ = run("pcs", lambda k: 0.0 if k < 5 else -2.0, STOP_LOSS_PCT=200, step_s=1, stepped=False,
                       end="09:55", harness={"resting_fill": fill})
    (trade,) = result.trades
    (order,) = result.kinds("take_profit_order")
    assert _filled(result) == closed
    if fill in ("next_tick", "cross"):
        assert trade.exit_cost == pytest.approx(order["price"])
    else:
        mark = [m for m in result.marks[trade.id] if m.time == closed[0]][0]
        assert trade.exit_cost == pytest.approx(mark.cost)


# ---------------------------------------------------------------------------
# (e) the session's last minute (review: an exit decided from 15:59:00 on placed a limit that
# could not be escalated before the bell, so the 0DTE position settled; the CLOSE_SHORT_ONLY
# path already had this bound)
# ---------------------------------------------------------------------------


def _close_calls(result) -> list:
    return [(e["time"], e["reason"]) for e in result.kinds("close_trade")]


#: A stop tripping near the 16:00 close on 1 s ticks, the limit never filling: (minutes after the
#: 15:40 entry, limit placed, ctx.close_trade at, its reason).
_STOP_NEAR_THE_CLOSE = [
    (17.5, "15:57:30", "15:58:30", "stop_loss_escalated"),       # the usual EXIT_RETRY_S
    (18.0, "15:58:00", "15:59:00", "stop_loss_escalated"),
    (18.5, "15:58:30", "15:59:00", "stop_loss_escalated"),       # at 15:59:00, not at 15:59:30
    (18 + 59 / 60, "15:58:59", "15:59:00", "stop_loss_escalated"),
    (19.0, None, "15:59:00", "stop_loss"),                       # the last minute: at once
    (19.5, None, "15:59:30", "stop_loss"),                       # the review's case (settled)
    (19 + 59 / 60, None, "15:59:59", "stop_loss"),               # the last tick
]


@pytest.mark.parametrize("minutes,placed_at,closed_at,reason", _STOP_NEAR_THE_CLOSE,
                         ids=["stop_15:%02d:%02d" % divmod(40 * 60 + round(x[0] * 60), 60)
                              for x in _STOP_NEAR_THE_CLOSE])
@pytest.mark.parametrize("structure", ["pcs", "ic"])
def test_a_stop_near_the_close_reaches_close_trade_before_the_bell(structure, minutes, placed_at, closed_at,
                                                                     reason):
    """A limit placed before 15:59:00 is handed to ctx.close_trade at most EXIT_RETRY_S later and never
    later than 15:59:00 (ESCALATE_BEFORE_CLOSE_S before the close); a stop from 15:59:00 on is
    ctx.close_trade at once with its own reason, as before the bid/ask change."""
    assert ESCALATE_BEFORE_CLOSE_S == EXIT_RETRY_S == 60
    result, _ = _late_session(structure, _at(minutes), STOP_LOSS_PCT=200)
    (trade,) = result.trades
    assert [e["time"] for e in result.kinds("take_profit_order")] == ([placed_at] if placed_at else [])
    assert _close_calls(result) == [(closed_at, reason)]
    assert (trade.exit_at, trade.exit_reason) == (closed_at, reason)
    assert [(e["time"], e["event"]) for e in result.logs() if e["event"].startswith("exit")] == (
        [(placed_at, "exit"), (closed_at, "exit_escalated")] if placed_at else [(closed_at, "exit")])
    _one_close_order_at_a_time(result)


@pytest.mark.parametrize("model", ["next_tick", "cross", "never", "market"])
@pytest.mark.parametrize("structure", ["pcs", "ic", "put_debit_spread"])
def test_an_exit_time_of_15_59_is_a_market_close_at_once(structure, model):
    """EXIT_TIME 15:59 (the catalog's latest) on 1 min ticks, the session's last tick: no limit (it
    could not be escalated before the bell), ctx.close_trade at 15:59:00 under every fill model."""
    result, _, _ = run(structure, lambda k: 0.0, start="15:30", end="16:00", ENTRY_TIME_END="15:40",
                       EXIT_TIME="15:59", harness={"resting_fill": model})
    (trade,) = result.trades
    assert result.kinds("take_profit_order") == []
    assert _close_calls(result) == [("15:59:00", "exit_time")]
    assert (trade.exit_at, trade.exit_reason) == ("15:59:00", "exit_time")


@pytest.mark.parametrize("structure", ["pcs", "put_debit_spread"])
def test_an_exit_time_of_15_58_is_escalated_on_the_last_tick(structure):
    """The control: EXIT_TIME 15:58 still gets its limit, and one that never fills is handed over at 15:59:00."""
    result, _, _ = run(structure, lambda k: 0.0, start="15:30", end="16:00", ENTRY_TIME_END="15:40",
                       EXIT_TIME="15:58", harness={"resting_fill": "never"})
    (trade,) = result.trades
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["15:58:00"]
    assert _close_calls(result) == [("15:59:00", "exit_time_escalated")]
    assert (trade.exit_at, trade.exit_reason) == ("15:59:00", "exit_time_escalated")


def test_a_profit_target_in_the_last_minute_is_a_market_close_at_once():
    """Every exit, not only the stops: a target reached at 15:59:30 is ctx.close_trade on that tick."""
    result, _ = _late_session("pcs", lambda k: 0.0 if k < 19.5 else 0.6, PROFIT_TARGET_PCT=50)
    (trade,) = result.trades
    assert result.kinds("take_profit_order") == []
    assert _close_calls(result) == [("15:59:30", "profit_target")]
    assert (trade.exit_at, trade.exit_reason) == ("15:59:30", "profit_target")


def test_a_limit_that_fills_before_the_last_minute_is_the_close():
    """A limit placed at 15:58:30 that fills on the next tick: nothing escalates."""
    result, _ = _late_session("ic", _at(18.5), STOP_LOSS_PCT=200, harness={"resting_fill": "next_tick"})
    (trade,) = result.trades
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["15:58:30"]
    assert _close_calls(result) == [] and result.logs("exit_escalated") == []
    assert (trade.exit_at, trade.exit_reason) == ("15:58:31", "take_profit")


@pytest.mark.parametrize("minutes,placed_at,closed_at,reason", [
    (18.5, "12:58:30", "12:59:00", "stop_loss_escalated"),
    (19 + 10 / 60, None, "12:59:10", "stop_loss"),
])
def test_the_last_minute_is_read_from_the_session_close(minutes, placed_at, closed_at, reason):
    """On a 13:00 half-day the bound is 12:59:00 (ctx.session_close(), not a 16:00 clock)."""
    result, _ = _late_session("pcs", _at(minutes), start="12:40", close="13:00", STOP_LOSS_PCT=200)
    assert [e["time"] for e in result.kinds("take_profit_order")] == ([placed_at] if placed_at else [])
    assert _close_calls(result) == [(closed_at, reason)]


def test_the_same_stop_on_a_full_day_waits_for_the_clock():
    """The other side of the half-day case: the 12:58:30 stop on a 16:00 day escalates at 12:59:30."""
    result, _ = _late_session("pcs", _at(18.5), start="12:40", end="13:02", STOP_LOSS_PCT=200)
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["12:58:30"]
    assert _close_calls(result) == [("12:59:30", "stop_loss_escalated")]


@pytest.mark.parametrize("kind", ["string", "none"])
def test_the_last_minute_without_a_session_close_time(kind):
    """ctx.session_close() without .hour (a string, None): ctx.minutes_to_close() <= 1 instead (the
    CLOSE_SHORT_ONLY rule; rounded down, as in the harness, that is from 15:58:01), never an error."""
    harness = {"session_close_type": kind}
    result, _ = _late_session("pcs", _at(19.5), STOP_LOSS_PCT=200, harness=harness)
    assert result.kinds("take_profit_order") == [] and _close_calls(result) == [("15:59:30", "stop_loss")]
    result, _ = _late_session("pcs", lambda k: 0.0, EXIT_TIME="15:58", harness=harness)
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["15:58:00"]
    assert _close_calls(result) == [("15:58:01", "exit_time_escalated")]
    result, _ = _late_session("pcs", _at(16.0), STOP_LOSS_PCT=200, harness=harness)
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["15:56:00"]
    assert _close_calls(result) == [("15:57:00", "stop_loss_escalated")]


def test_a_close_trade_in_the_last_minute_is_not_repeated_tick_after_tick():
    """A ctx.close_trade that stays pending (or comes back unfilled) in the last minute is requested
    again only on the EXIT_RETRY_S clock, like any other: no close per tick."""
    result, _ = _late_session("pcs", _at(18.5), STOP_LOSS_PCT=200,
                              harness={"closing_status": "open", "close_delay_ticks": 20})
    (trade,) = result.trades
    assert _close_calls(result) == [("15:59:00", "stop_loss_escalated")]
    assert (trade.exit_at, trade.exit_reason) == ("15:59:20", "stop_loss_escalated")


# ---------------------------------------------------------------------------
# (f) exit reasons and same-tick priorities
# ---------------------------------------------------------------------------


_UP = lambda k: 0.3 if k < 10 else 0.5     # noqa: E731  the natural profit reaches 50 % at minute 10
_DOWN = lambda k: 0.0 if k < 10 else -1.0  # noqa: E731  and -100 % at minute 10


@pytest.mark.parametrize("params,path,decided", [
    # the timed exits come before the target on the same tick
    ({"PROFIT_TARGET_PCT": 50, "TIME_STOP_MINUTES": 10}, _UP, ("09:55:00", "time_stop")),
    ({"PROFIT_TARGET_PCT": 50, "EXIT_TIME": "09:55"}, _UP, ("09:55:00", "exit_time")),
    ({"PROFIT_TARGET_PCT": 50}, _UP, ("09:55:00", "profit_target")),
    # the monitored stops before the timed exits
    ({"STOP_LOSS_PCT": 100, "TIME_STOP_MINUTES": 10}, _DOWN, ("09:55:00", "stop_loss")),
    ({"STOP_LOSS_PCT": 100, "EXIT_TIME": "09:55"}, _DOWN, ("09:55:00", "stop_loss")),
    # a trailing stop from the entry and the stop loss: the stop first
    ({"STOP_LOSS_PCT": 100, "EXIT_METHOD": "trailing_stop", "TRAIL_PCT": 90}, _DOWN, ("09:55:00", "stop_loss")),
])
def test_same_tick_priorities_are_kept(params, path, decided):
    result, _, _ = run("pcs", path, **params)
    assert _exit(result) == decided
    (order,) = result.kinds("take_profit_order")
    assert order["time"] == decided[0]
    assert [e["fields"]["reason"] for e in result.logs("exit")] == [decided[1]]
