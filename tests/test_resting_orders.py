"""No generated order rests away from the market; the profit target is a monitored exit.

Live runs on the platform showed that a profit target placed as a resting
``ctx.take_profit_order`` right after the entry fill (at the CONTRACT
section 4 price, away from the market) was filled at once, at the market:
every such trade was a round trip a second long that paid the slippage twice
(docs/platform_notes.md 5.7 and section 6). The harness models that as
``resting_fill="market"``. The generator checks PROFIT_TARGET_PCT on every
tick like every other exit, at the natural price (each short at its ask, each
long at its bid), and places an order only once an exit is decided: one limit
for the whole position at that natural price rounded against us (the exit's
close, ``ctx.close_trade`` when it has no such price), the CLOSE_SHORT_ONLY
buy-back at the shorts' asks, the SELL_ABANDONED_LONG wing sale once the
wings' bids reach $0.05. Each is marketable when it is placed.

* (b) every canonical definition (``samples/strategies_import.json``; its
  excluded entries have no parameters and generate nothing) and a matrix of
  exit settings on every structure: every ``take_profit_order`` /
  ``stop_loss_order`` is marketable when it is placed (a debit order priced at
  or above its legs' cost to close then, a credit order at or below their
  value), and without CLOSE_SHORT_ONLY the only one is the close of every leg
  on the tick an exit is decided. The behavioural check of the whole library
  (``tests/test_strategy_set.py``) applies the same rule to every scenario and
  drill it runs.
* (c) the definitions whose profit target used to rest: the same exits,
  decided on the same ticks, under ``resting_fill="market"`` and
  ``"next_tick"`` on the sessions of the live-loss reproduction (synthetic
  random-walk days) and on the definition's own scenarios from the library
  check; the limit fills at its price (``next_tick``), never better than the
  market fill.

(a), the per-structure flat session, is in ``tests/test_strategy_exits.py``.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import random
import re
from pathlib import Path

import pytest

pytest.importorskip("starlark")

from starlark_harness import Harness, session  # noqa: E402

from backend.param_catalog import validate_definition  # noqa: E402
from backend.signals.entrymodels import STRUCTURES  # noqa: E402
from backend.starlark_gen import generate_strategy_code  # noqa: E402

CANONICAL = Path(__file__).resolve().parents[1] / "samples" / "strategies_import.json"

#: The canonical definitions with PROFIT_TARGET_PCT > 0 and no CLOSE_SHORT_ONLY: their target used
#: to rest as a limit from the first tick after the fill (the live runs won 0-15 % of sessions).
FORMERLY_RESTING = (
    "ccs_iv_rank_breakout", "ccs_vix_iv_dual_filter", "delta_targeted_ic", "mech_ema_crossover_straddle",
    "orb_down_put_debit", "orb_fade_credit_spread", "orb_iron_condor", "orb_short_call_0dte", "orb_up_call_debit",
    "orb_vix_pcs_sweep", "pcs_price_vs_sma_pullback", "pcs_vix_filtered_0dte", "sequential_theta_harvest",
    "short_strangle_0dte", "zero_dte_breakeven_ic", "zero_dte_iron_condor_intraday",
)

RESTING_EVENTS = ("take_profit_order", "stop_loss_order")


def _canonical() -> dict:
    return json.loads(CANONICAL.read_text(encoding="utf-8"))


def _flag(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1", "on")
    return bool(value)


def _code_of(entry: dict) -> str:
    return generate_strategy_code(entry["strategy_id"], {**entry["parameters"], "signal_type": entry["signal_type"]})


def _not_an_exit_close(result) -> list:
    """Without CLOSE_SHORT_ONLY: resting orders that are not the close of every leg placed on the tick
    the position's exit was decided (its ``exit`` log)."""
    out = []
    for e in result.events:
        if e["kind"] not in RESTING_EVENTS:
            continue
        t = result.trades[e["trade"] - 1]
        decided = [x for x in result.logs("exit") if x["date"] == e["date"] and x["time"] == e["time"]
                   and x["fields"].get("trade") == t.label]
        every = sorted(("buy" if lg["direction"] == "short" else "sell", lg["option_type"], lg["strike"])
                       for lg in t.original_legs)
        if e["kind"] != "take_profit_order" or not decided or sorted(a[:3] for a in e["legs"]) != every:
            out.append((e["date"], e["time"], e["kind"], e["legs"]))
    return out


def _away_from_the_market(result) -> list:
    """Resting orders that were not marketable when they were placed (see the module doc)."""
    return [(e["date"], e["time"], e["kind"], e["price"], e["effect"], e.get("cost"))
            for e in result.events if e["kind"] in RESTING_EVENTS and e.get("marketable") is not True]


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------


def repro_sessions(n: int, seed: int = 7, vix: float = 16.0, realized: float = 0.7) -> list:
    """The live-loss reproduction's sessions: 5-minute waypoints of a random walk with a daily sigma of
    ``realized`` x VIX / sqrt(252), weekdays from Mon 2025-01-06, each opening at the last close."""
    rng = random.Random(seed)
    out, day, spx = [], dt.date(2025, 1, 6), 5000.0
    while len(out) < n:
        if day.weekday() < 5:
            sig5 = realized * vix / 100.0 / math.sqrt(252) / math.sqrt(78)
            pts, px = [], spx
            for i in range(79):
                hh, mm = divmod(9 * 60 + 30 + 5 * i, 60)
                pts.append(("%02d:%02d" % (hh, mm), round(px, 2)))
                px *= math.exp(rng.gauss(0, sig5))
            out.append(session(day.isoformat(), pts, vix=vix, prev_close=spx))
            spx = pts[-1][1]
        day += dt.timedelta(days=1)
    return out


#: Generic sessions for the exit matrix (Tue 2025-03-04 ..): up, down, flat, up then back down.
_MATRIX_PATHS = (
    [("09:30", 5000.0), ("16:00", 5060.0)],
    [("09:30", 5000.0), ("16:00", 4940.0)],
    5000.0,
    [("09:30", 5000.0), ("11:30", 5035.0), ("16:00", 4985.0)],
)


def _matrix_sessions() -> list:
    days = ("2025-03-04", "2025-03-05", "2025-03-06", "2025-03-07")
    return [session(day, path) for day, path in zip(days, _MATRIX_PATHS)]


# ---------------------------------------------------------------------------
# The affected set
# ---------------------------------------------------------------------------


def test_the_formerly_resting_targets_are_exactly_the_canonical_targets_without_close_short_only():
    data = _canonical()
    found = sorted(s["strategy_id"] for s in data["strategies"]
                   if float(s["parameters"].get("PROFIT_TARGET_PCT") or 0) > 0
                   and not _flag(s["parameters"].get("CLOSE_SHORT_ONLY")))
    assert found == sorted(FORMERLY_RESTING)
    # the excluded sources carry no definition, so none of them generates code
    assert data["excluded"] and not any(e.get("parameters") for e in data["excluded"])


# ---------------------------------------------------------------------------
# (b) nothing rests away from the market
# ---------------------------------------------------------------------------


def test_no_canonical_strategy_rests_an_order_outside_close_short_only():
    """Statically: without CLOSE_SHORT_ONLY the only order the code places is the exit's close in
    ``_exit``, at the natural price (``_natural``) once an exit is decided; with it, only the shorts'
    buy-back (``_close_shorts``) and the wings' sale (``_sell_longs``) place one."""
    seen = 0
    for entry in _canonical()["strategies"]:
        code = _code_of(entry)
        seen += 1
        assert "stop_loss_order" not in code, entry["strategy_id"]
        assert "_place_target" not in code and "_tick_round" not in code, entry["strategy_id"]
        places = [m.start() for m in re.finditer(r"ctx\.take_profit_order\(", code)]
        # the function each call is in: the last top-level def before it
        owners = {re.findall(r"^def (\w+)\(", code[:at], re.M)[-1] for at in places}
        if "_close_shorts" not in code:
            assert owners == ({"_exit"} if "def _exit(" in code else set()), (entry["strategy_id"], owners)
            assert len(places) == len(owners) and ("def _natural(" in code) == bool(places), entry["strategy_id"]
            continue
        assert owners <= {"_close_shorts", "_sell_longs"}, (entry["strategy_id"], owners)
    assert seen == 81


def _matrix(structure: str) -> list[tuple[str, dict]]:
    """Exit settings crossed with ``structure`` (the ones validation accepts)."""
    debit = STRUCTURES[structure].effect == "debit"
    pt, sl = (100, 50) if debit else (50, 150)
    grad_sl = "(30,-50),(60,-30)" if debit else "(30,-150),(60,-100)"
    rows = [
        ("target", {"PROFIT_TARGET_PCT": pt}),
        ("target and stop", {"PROFIT_TARGET_PCT": pt, "STOP_LOSS_PCT": sl}),
        ("target, stop and exit time", {"PROFIT_TARGET_PCT": 25, "STOP_LOSS_PCT": sl, "EXIT_TIME": "15:45"}),
        ("trailing profit", {"PROFIT_TARGET_PCT": 60, "EXIT_METHOD": "trailing_profit", "ARM_PCT": 20,
                             "TRAIL_PCT": 10}),
        ("trailing stop", {"PROFIT_TARGET_PCT": pt, "EXIT_METHOD": "trailing_stop", "TRAIL_PCT": 30}),
        ("graduated target", {"PROFIT_TARGET_PCT": 40, "EXIT_METHOD": "graduated_tp",
                              "GRADUATED_TP": "(30,60),(90,30)"}),
        ("graduated stop", {"PROFIT_TARGET_PCT": pt, "STOP_LOSS_PCT": sl, "EXIT_METHOD": "graduated_sl",
                            "GRADUATED_SL": grad_sl}),
        ("time stop", {"PROFIT_TARGET_PCT": pt, "TIME_STOP_MINUTES": 60}),
        ("1 s ticks", {"PROFIT_TARGET_PCT": 10, "STOP_LOSS_PCT": sl}),
    ]
    if not debit:
        rows += [
            ("premium value", {"PROFIT_TARGET_PCT": 80, "PREMIUM_STOP": 0.05}),
            ("close short only", {"PROFIT_TARGET_PCT": 50, "STOP_LOSS_PCT": 100, "CLOSE_SHORT_ONLY": True}),
            ("close short only, sell abandoned long", {"PROFIT_TARGET_PCT": 30, "STOP_LOSS_PCT": 60,
                                                       "CLOSE_SHORT_ONLY": True, "SELL_ABANDONED_LONG": True}),
            ("close short only at the exit time", {"PROFIT_TARGET_PCT": 90, "EXIT_TIME": "13:00",
                                                   "CLOSE_SHORT_ONLY": True, "SELL_ABANDONED_LONG": True}),
        ]
    out = []
    for name, exits in rows:
        p = {"signal_type": "time", "STRUCTURE": structure, "ENTRY_TIME_START": "09:45",
             "ENTRY_TIME_END": "12:00", "MAX_DAILY_TRADES": 2, "MINUTES_BETWEEN_POSITIONS": 15, **exits}
        if structure in ("short_straddle", "short_strangle"):
            p["WING_WIDTH"] = 25
        if not validate_definition(p):
            out.append((name, p))
    return out


@pytest.mark.parametrize("structure", sorted(STRUCTURES))
def test_no_exit_setting_rests_an_order_away_from_the_market(structure):
    rows = _matrix(structure)
    assert len(rows) >= 8, [name for name, _ in rows]
    exits = 0
    for name, p in rows:
        code = generate_strategy_code("t_matrix", p)
        cso = "_close_shorts" in code
        ticks = 1 if name == "1 s ticks" else 60
        sessions = _matrix_sessions() if ticks == 60 else [session("2025-03-04", _MATRIX_PATHS[3], step_s=1,
                                                                  start="09:44", end="11:00")]
        for fill in ("next_tick", "market"):
            result = Harness(code, resting_fill=fill).run(sessions)
            assert result.errors == [], (name, result.errors[:2])
            assert _away_from_the_market(result) == [], (name, fill, _away_from_the_market(result)[:3])
            if not cso:
                assert _not_an_exit_close(result) == [], (name, fill, _not_an_exit_close(result)[:3])
            exits += sum(1 for t in result.trades if t.exit_reason not in (None, "settlement"))
    assert exits > 0


# ---------------------------------------------------------------------------
# (c) the formerly resting targets: the same trades under market and limit fills
# ---------------------------------------------------------------------------


def _trades(result) -> list:
    """Each trade's entry and its exit decision (the time and reason of its ``exit`` log)."""
    decided = {(e["date"], e["fields"].get("trade")): (e["time"], e["fields"].get("reason"))
               for e in reversed(result.logs("exit"))}
    return [(t.date, t.label, t.opened_at, t.filled_at, t.fill_price) + decided.get((t.date, t.label), (None, None))
            for t in result.trades]


@pytest.mark.parametrize("sid", FORMERLY_RESTING)
def test_a_formerly_resting_target_trades_the_same_under_market_and_limit_fills(sid):
    from test_strategy_set import import_definition, read_definition, scenarios

    entry = next(s for s in _canonical()["strategies"] if s["strategy_id"] == sid)
    flat = import_definition(entry["signal_type"], entry["parameters"])
    code = generate_strategy_code(sid, flat)
    own = [sc.build() for sc in scenarios(read_definition(sid, flat)) if sc.default_market and not sc.no_trades]
    runs = {}
    for fill in ("market", "next_tick"):
        runs[fill] = [Harness(code, resting_fill=fill).run(repro_sessions(6))]
        runs[fill] += [Harness(code, resting_fill=fill).run([s]) for s in own]
    for fill, results in runs.items():
        for result in results:
            assert result.errors == [], (fill, result.errors[:2])
            # no order before an exit is decided (the live-run pattern: a target resting from the fill)
            assert _not_an_exit_close(result) == [], (fill, _not_an_exit_close(result)[:3])
            assert _away_from_the_market(result) == [], (fill, _away_from_the_market(result)[:3])
    market = [_trades(r) for r in runs["market"]]
    limit = [_trades(r) for r in runs["next_tick"]]
    assert market == limit
    traded = [t for trades in market for t in trades if t[4] is not None]
    assert traded, "no scenario opened a position"
    # the limit fills at its price, the natural one rounded against us: never better than the market fill
    for m, n in zip(runs["market"], runs["next_tick"]):
        for a, b in zip(m.trades, n.trades):
            if a.exit_reason == "take_profit" and b.exit_reason == "take_profit" and a.exit_at == b.exit_at:
                assert b.pnl_per_share <= a.pnl_per_share + 1e-9, (a.label, a.date, a.pnl_per_share, b.pnl_per_share)
