"""Behavioural tests of the generated exits (G2: CONTRACT sections 3-4).

Every scenario generates a strategy, probes its builder for the legs, then
scripts the marks of exactly those legs (``ScriptedChain``) so the position's
profit follows a known path, and asserts the tick each exit fires on. Paths
are given as the profit fraction ``f(k)`` of the entry premium after ``k``
whole minutes (entry at 09:45, so ``k`` = minutes since the entry fill):

* credit book (premium C): cost to close = C * (1 - f);
* debit book (premium D): value = D * (1 + f).

The cost and value are the natural ones the exits decide on (every short leg
bought at its ask, every long leg sold at its bid; the harness quotes each
side HALF from the mid), from the first tick after the entry; the entry
tick's mids are the premium itself, which the entry fills at.

So PT 50 on a credit closes when f >= 0.5 (cost <= C/2) and SL 200 when
f <= -2 (cost >= 3C); on a debit PT 100 closes when f >= 1 (value >= 2D) and
SL 50 when f <= -0.5 (value <= D/2). ``_exit`` is the tick the exit is decided
on and its reason (the position's first ``exit`` log); the close is a limit
at the natural price placed then, which fills on the next tick.
"""

from __future__ import annotations

import math
import re

import pytest

pytest.importorskip("starlark")

from starlark_harness import Harness, ScriptedChain, flat_session, session  # noqa: E402

from backend.engine_parts import (  # noqa: E402
    CSO_LOSS_EXITS, CSO_PROFIT_EXITS, ESCALATE_BEFORE_CLOSE_S, EXIT_ESCALATE_S, exit_problems,
)
from backend.param_catalog import (  # noqa: E402
    ALL_PARAMS,
    canonicalise_definition,
    definition_warnings,
    get_catalog_for_builder,
    normalise_param_value,
    validate_definition,
    validate_exit_method,
)
from backend.signals.entrymodels import STRUCTURES  # noqa: E402
from backend.starlark_gen import StrategyDefinitionError, generate_strategy_code  # noqa: E402

SPX = 5000.0
DAY = "2025-03-04"
PREMIUM = {"pcs": 2.0, "ic": 4.0, "short_straddle": 10.0, "put_debit_spread": 2.0}
CREDIT = ("pcs", "ic", "short_straddle")
DEBIT = ("put_debit_spread",)
ALL = CREDIT + DEBIT
WING = 0.50                       # constant mid of every bought wing / sold debit wing
HALF = 0.05                       # the harness's half spread: every bid / ask is the mid -/+ HALF


# ---------------------------------------------------------------------------
# Scenario machinery
# ---------------------------------------------------------------------------


def _code(structure: str, start: str = "09:45", **params) -> str:
    p = {"signal_type": "time", "STRUCTURE": structure, "ENTRY_TIME_START": start, "ENTRY_TIME_END": "15:00"}
    if structure == "short_straddle":
        p["WING_WIDTH"] = 25
    p.update(params)
    return generate_strategy_code("t_exit", p)


def _legs(code: str, structure: str, start: str = "09:45") -> list[tuple]:
    h, m = (int(x) for x in start.split(":"))
    probe = Harness(code).probe_builder("build_" + structure, spx=SPX, minutes_to_close=(16 - h) * 60 - m)
    assert not probe.returned_none and probe.problems == [], probe
    return probe.legs


def _mids(structure: str, legs: list[tuple], path, stepped: bool = True, natural: bool = True) -> dict:
    """Leg mids that make the position's profit fraction at the natural price follow ``path`` after the
    entry tick (``natural=False``: at the mids); the entry tick's net mid is the premium."""
    prem = PREMIUM[structure]
    debit = structure in DEBIT
    sold = [(s, t) for a, t, s, _ in legs if a == "sell"]
    bought = [(s, t) for a, t, s, _ in legs if a == "buy"]
    h = HALF if natural else 0.0

    def f(k):
        return path(math.floor(k + 1e-9) if stepped else k)

    out: dict = {}
    if debit:
        for key in sold:
            out[key] = WING
        for key in bought:
            out[key] = lambda k, n=len(bought): (
                (prem + WING * len(sold)) / n if k <= 1e-9 else (prem * (1 + f(k)) + (WING + h) * len(sold)) / n + h)
    else:
        for key in bought:
            out[key] = WING
        for key in sold:
            out[key] = lambda k, n=len(sold): (
                (prem + WING * len(bought)) / n if k <= 1e-9 else (prem * (1 - f(k)) + (WING - h) * len(bought)) / n - h)
    return out


def run(structure: str, path, *, deltas=None, step_s: int = 60, start: str = "09:45", days: int = 1,
        stepped: bool = True, end: str = "11:00", harness: dict | None = None, **params):
    """Run one scripted session (or ``days`` identical ones); returns ``(result, legs, code)``.

    Sessions end at ``end`` (11:00 by default; every scripted exit is earlier):
    a position still open then settles, which stands for "held to expiry".
    """
    code = _code(structure, start=start, **params)
    legs = _legs(code, structure, start)
    chain = ScriptedChain(mids=_mids(structure, legs, path, stepped), deltas=deltas(legs) if deltas else None,
                          t0=start)
    dates = ["2025-03-04", "2025-03-05", "2025-03-06"][:days]
    sessions = [session(d, SPX, step_s=step_s, start="09:44" if step_s < 60 else "09:30", end=end) for d in dates]
    result = Harness(code, chain=chain, **(harness or {})).run(sessions)
    assert result.errors == [], result.errors[:3]
    return result, legs, code


def _exit(result, label: str = "primary", date: str = DAY) -> tuple:
    """``(time, reason)`` the position's exit was decided: its first ``exit`` log (or, a get-me-out handed
    over whole at once, its ``exit_escalated`` log); ``(exit_at, "settlement")`` when it was held."""
    (trade,) = result.by_label(label, date)
    for name in ("exit", "exit_escalated"):
        for e in result.logs(name):
            if e["date"] == date and e["fields"].get("trade") == label:
                return e["time"], e["fields"].get("reason")
    return trade.exit_at, trade.exit_reason


def _filled(result, label: str = "primary", date: str = DAY) -> tuple:
    """``(time, reason)`` the position was closed (the harness's trade exit)."""
    (trade,) = result.by_label(label, date)
    return trade.exit_at, trade.exit_reason


def _limit(natural: float, debit: bool) -> float:
    """The close's limit for a natural cost to close (``Harness.natural``: a debit book's is negative),
    rounded against us onto the tick grid ($0.05 below $3, $0.10 from $3): a credit book's cost up (at
    least $0.05), a debit book's value down."""
    v = -natural if debit else natural
    tick = 0.05 if v < 3.0 else 0.10
    p = (math.floor if debit else math.ceil)(round(v / tick, 6)) * tick
    return round(p if debit else max(p, 0.05), 2)


def _mark(result, trade, time: str):
    """The trade's mark (cost at the mids, natural cost) at the start of the tick ``time``."""
    (m,) = [m for m in result.marks[trade.id] if m.time == time]
    return m


def _orders(result, trade_id: int) -> tuple[list, list]:
    """``(resting orders placed, close_trade calls)`` of one trade."""
    placed = [e for e in result.events if e["kind"] in ("take_profit_order", "stop_loss_order") and e["trade"] == trade_id]
    closes = [e for e in result.events if e["kind"] == "close_trade" and e["trade"] == trade_id]
    return placed, closes


def _no_duplicates(result) -> None:
    for t in result.trades:
        placed, closes = _orders(result, t.id)
        assert len(closes) <= 1, [(e["time"], e["reason"]) for e in closes]
        legs = [tuple(e["legs"]) for e in placed]
        assert len(legs) == len(set(legs)), [(e["time"], e["legs"]) for e in placed]


def _std(structure: str) -> dict:
    """Typical exits: PT 50 / SL 200 on credit, PT 100 / SL 50 on debit."""
    if structure in DEBIT:
        return {"PROFIT_TARGET_PCT": 100, "STOP_LOSS_PCT": 50}
    return {"PROFIT_TARGET_PCT": 50, "STOP_LOSS_PCT": 200}


def rise_then_fall(k):
    """Peak 0.30 at minute 6, then 0.04 lower each minute (0.18 at minute 9)."""
    return 0.05 * k if k <= 6 else 0.30 - 0.04 * (k - 6)


def _short_delta_ramp(structure: str, start: float):
    """Delta of one short strike: Black-Scholes until minute 1, then start + 0.0175/minute."""
    def build(legs):
        sold = [(s, t) for a, t, s, _ in legs if a == "sell"]
        key = next(k for k in sold if k[1] == "call") if structure != "pcs" else sold[0]
        sign = -1.0 if key[1] == "put" else 1.0
        return {key: lambda k: None if k < 1 else sign * (start + 0.0175 * math.floor(k + 1e-9))}
    return build


# ---------------------------------------------------------------------------
# Profit target and stop loss: credit AND debit books (ENTRY-3 / EXIT-1)
# ---------------------------------------------------------------------------


#: The harness's models of a resting order's fill (``"market"``: what the live platform did with a
#: take-profit resting away from the market, docs/platform_notes.md 5.7). The exits must not depend on it.
RESTING_FILLS = ("next_tick", "cross", "never", "market")


@pytest.mark.parametrize("resting_fill", RESTING_FILLS)
@pytest.mark.parametrize("structure", ALL)
def test_profit_target_fires_on_the_exact_tick(structure, resting_fill):
    """The target is checked on every tick at the natural price; the tick it is reached, one limit
    closes the whole position at that natural price rounded against us (nothing rests before). It fills
    at its price (next_tick, cross), at the market (market), or, never filling, the position is handed
    to ctx.close_trade a minute later (never)."""
    debit = structure in DEBIT
    path = (lambda k: 0.105 * k) if debit else (lambda k: 0.052 * k)
    result, legs, _ = run(structure, path, harness={"resting_fill": resting_fill}, **_std(structure))
    assert _exit(result) == ("09:55:00", "profit_target")
    (trade,) = result.trades
    placed, closes = _orders(result, trade.id)
    prem = PREMIUM[structure]
    # minute 10: a natural cost of 48 % of the credit, a natural value of 205 % of the debit
    natural = -prem * 2.05 if debit else prem * 0.48
    (order,) = placed
    assert (order["time"], order["effect"], order["marketable"]) == ("09:55:00", "credit" if debit else "debit", True)
    assert order["natural"] == pytest.approx(natural)
    assert order["price"] == pytest.approx(_limit(natural, debit))
    assert sorted((t, s, a) for a, t, s, _ in order["legs"]) == sorted(
        (t, s, "sell" if a == "buy" else "buy") for a, t, s, _ in legs)
    assert [e["fields"]["reason"] for e in result.logs("exit")] == ["profit_target"]
    if resting_fill in ("next_tick", "cross"):
        assert closes == [] and _filled(result) == ("09:55:00" if resting_fill == "cross" else "09:56:00",
                                                    "take_profit")
        assert trade.exit_cost == pytest.approx(-order["price"] if debit else order["price"])
        assert trade.pnl_per_share == pytest.approx(order["price"] - prem if debit else prem - order["price"])
    else:
        why = "profit_target_escalated" if resting_fill == "never" else "take_profit"
        assert [(e["time"], e["reason"]) for e in closes] == ([("09:56:00", why)] if resting_fill == "never" else [])
        assert _filled(result) == ("09:56:00", why)
        assert trade.exit_cost == pytest.approx(_mark(result, trade, "09:56:00").cost)


@pytest.mark.parametrize("structure", ALL)
def test_stop_loss_fires_on_the_exact_tick(structure):
    path = (lambda k: -0.026 * k) if structure in DEBIT else (lambda k: -0.105 * k)
    result, _, _ = run(structure, path, **_std(structure))
    assert _exit(result) == ("10:05:00", "stop_loss")
    _no_duplicates(result)


@pytest.mark.parametrize("structure", ALL)
def test_a_flat_position_is_never_closed_by_its_own_targets(structure):
    """The old debit sign bug made a debit book look like a 200 % loss on entry."""
    result, _, _ = run(structure, lambda k: 0.0, **_std(structure))
    assert _exit(result)[1] == "settlement"


def test_typical_values_produce_the_intended_thresholds():
    """PT 50 / SL 200 / ARM 25 / TRAIL 10 on a $2.00 credit: target $1.00,
    stop at a $6.00 cost, armed at 25 % profit, closed 10 points below the peak."""
    params = {"PROFIT_TARGET_PCT": 50, "STOP_LOSS_PCT": 200, "EXIT_METHOD": "trailing_profit",
              "ARM_PCT": 25, "TRAIL_PCT": 10}
    code = _code("pcs", **params)
    manage = code[code.index("def _manage"):code.index("def _exit")]
    # the header holds the catalog values and _manage reads them (no local fractions)
    for line in ("PROFIT_TARGET_PCT = 50\n", "STOP_LOSS_PCT = 200\n", "ARM_PCT = 25\n", "TRAIL_PCT = 10\n"):
        assert line in code
    for expr in ("ctx.cmp(fraction, PROFIT_TARGET_PCT / 100.0) >= 0", "-STOP_LOSS_PCT / 100.0", "ARM_PCT / 100.0",
                 "peak - TRAIL_PCT / 100.0"):
        assert expr in manage
    assert "_FRAC" not in code
    # a cost of exactly half the credit ($1.00) is the target; 0.49 of profit is not
    for f, reason in ((0.49, "settlement"), (0.5, "profit_target")):
        result, _, _ = run("pcs", lambda k, f=f: f if k >= 5 else 0.0, **params)
        assert _exit(result)[1] == reason and len(result.kinds("take_profit_order")) == (reason != "settlement")
    # a cost of exactly 3x the credit is the stop; 2.9x is not
    for f, reason in ((-1.95, "settlement"), (-2.0, "stop_loss")):
        result, _, _ = run("pcs", lambda k, f=f: f if k >= 5 else 0.0, **params)
        assert _exit(result)[1] == reason


def test_debit_detection_uses_the_resolved_structure():
    """EXIT-12: an alias ("pds") must be managed as the debit book it is."""
    code = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "pds", "PROFIT_TARGET_PCT": 100,
                                        "STOP_LOSS_PCT": 50})
    manage = code[code.index("def _manage"):code.index("def on_tick")]
    assert "(debit book" in manage and "fraction = None if cost == None else (-cost - prem) / prem" in manage
    assert 'why = "profit_target"' in manage and 'ctx.take_profit_order(trade, n[1], p, "credit")' in code


def _flat_definition(structure: str, pt: float) -> dict:
    p = {"signal_type": "time", "STRUCTURE": structure, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "15:00",
         "PROFIT_TARGET_PCT": pt}
    if structure == "short_straddle":
        p["WING_WIDTH"] = 25
    return p


#: Every structure; the credit ones with wings or none reach a 50 % target on a flat session.
_FLAT_REACHED = ("pcs", "ccs", "ic", "short_strangle", "short_straddle")


@pytest.mark.parametrize("structure", sorted(STRUCTURES))
def test_a_profit_target_is_not_taken_before_the_marks_reach_it(structure):
    """(a) The live platform filled a take-profit resting away from the market at once, at the market
    (docs/platform_notes.md 5.7): a profit target placed that way was a round trip a second after every
    entry. Under that fill model (resting_fill="market"), on a flat session, a position with
    PROFIT_TARGET_PCT and no CLOSE_SHORT_ONLY closes only on the tick its marks reach the target."""
    debit = STRUCTURES[structure].effect == "debit"
    pt = 100 if debit else 50
    code = generate_strategy_code("t_flat", _flat_definition(structure, pt))
    result = Harness(code, resting_fill="market").run([flat_session(DAY, step_s=60)])
    assert result.errors == []
    (trade,) = result.trades
    assert trade.fill_price is not None and trade.filled_at == "09:45:00"
    _target_not_early(result, trade, pt / 100.0)
    assert result.kinds("stop_loss_order") == []
    assert len(result.kinds("take_profit_order")) == (_exit(result)[1] != "settlement")
    if structure in _FLAT_REACHED:
        assert _exit(result)[1] == "profit_target", _exit(result)


# ---------------------------------------------------------------------------
# Trailing exits (EXIT-3 / EXIT-10)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("structure", ALL)
def test_trailing_profit_closes_ten_points_below_an_armed_peak(structure):
    """Subtractive trail (WhisperTrades): peak 0.30 -> closes at <= 0.20 (minute 9),
    not 10 % of the peak (0.27, minute 7)."""
    result, _, _ = run(structure, rise_then_fall, EXIT_METHOD="trailing_profit", ARM_PCT=25, TRAIL_PCT=10,
                       **_std(structure))
    assert _exit(result) == ("09:54:00", "trailing_profit")
    _no_duplicates(result)


@pytest.mark.parametrize("structure,expected", [
    ("pcs", "10:10:00"), ("ic", "10:10:00"), ("short_straddle", "10:10:00"), ("put_debit_spread", "09:56:00")])
def test_trailing_profit_never_armed_leaves_the_stop_in_charge(structure, expected):
    """Peak 0.20 < ARM 25: the 10-point give-back at minute 5 is not an exit;
    the fixed stop still is (EXIT-3: trailing methods used to drop SL/PT)."""
    path = lambda k: 0.05 * k if k <= 4 else 0.20 - 0.105 * (k - 4)  # noqa: E731
    result, _, _ = run(structure, path, EXIT_METHOD="trailing_profit", ARM_PCT=25, TRAIL_PCT=10,
                       **_std(structure))
    assert _exit(result) == (expected, "stop_loss")


@pytest.mark.parametrize("structure", ALL)
def test_trailing_profit_keeps_the_profit_target(structure):
    path = (lambda k: 0.105 * k) if structure in DEBIT else (lambda k: 0.052 * k)
    result, _, _ = run(structure, path, EXIT_METHOD="trailing_profit", ARM_PCT=25, TRAIL_PCT=10,
                       **_std(structure))
    assert _exit(result) == ("09:55:00", "profit_target")


@pytest.mark.parametrize("structure", ALL)
def test_trailing_stop_trails_from_entry(structure):
    """No arm: the peak starts at 0, so a 10-point loss from entry closes (minute 4)."""
    result, _, _ = run(structure, lambda k: -0.026 * k, EXIT_METHOD="trailing_stop", TRAIL_PCT=10,
                       **_std(structure))
    assert _exit(result) == ("09:49:00", "trailing_stop")
    result, _, _ = run(structure, rise_then_fall, EXIT_METHOD="trailing_stop", TRAIL_PCT=10, **_std(structure))
    assert _exit(result) == ("09:54:00", "trailing_stop")


def test_arm_at_or_above_the_target_skips_the_trail_instead_of_rejecting():
    params = {"signal_type": "time", "STRUCTURE": "pcs", "PROFIT_TARGET_PCT": 50, "EXIT_METHOD": "trailing_profit",
              "ARM_PCT": 50, "TRAIL_PCT": 10}
    assert validate_exit_method(params) == []
    code = generate_strategy_code("t", params)
    assert "trail skipped" in code and "TRAIL_PCT" not in code
    result, _, _ = run("pcs", lambda k: 0.052 * k, EXIT_METHOD="trailing_profit", ARM_PCT=50, TRAIL_PCT=10,
                       PROFIT_TARGET_PCT=50)
    assert _exit(result) == ("09:55:00", "profit_target")


@pytest.mark.parametrize("arm,pt,close_short_only", [(50, 50, False), (60, 50, False), (100, 100, True)])
def test_a_trail_dropped_by_the_target_is_reported(arm, pt, close_short_only):
    """Residual EXIT-10/11: ARM_PCT >= PROFIT_TARGET_PCT drops the trail; it was silent."""
    params = {"signal_type": "time", "STRUCTURE": "pcs", "PROFIT_TARGET_PCT": pt, "EXIT_METHOD": "trailing_profit",
              "ARM_PCT": arm, "TRAIL_PCT": 10, **({"CLOSE_SHORT_ONLY": True} if close_short_only else {})}
    assert validate_definition(params) == []
    (warning,) = [w for w in definition_warnings(params) if "ARM_PCT" in w]
    assert "have no effect" in warning and "trail never starts" in warning
    assert "PROFIT_TARGET_PCT=%g" % pt in warning
    # below the target the trail is live and nothing is reported
    live = dict(params, ARM_PCT=pt - 10)
    assert not [w for w in definition_warnings(live) if "ARM_PCT" in w]
    assert "peak - TRAIL_PCT / 100.0" in generate_strategy_code("t", live)


@pytest.mark.parametrize("structure", CREDIT)
def test_a_credit_profit_target_above_100_is_refused(structure):
    """Residual EXIT-16/17: PT 150 on a credit was clamped silently to a $0.05 buy-back."""
    params = {"signal_type": "time", "STRUCTURE": structure, "PROFIT_TARGET_PCT": 150}
    (problem,) = [m for m in validate_definition(params) if "PROFIT_TARGET_PCT" in m]
    assert "impossible" in problem and "100%" in problem
    with pytest.raises(StrategyDefinitionError, match="PROFIT_TARGET_PCT=150 is impossible"):
        generate_strategy_code("t", params)
    with pytest.raises(StrategyDefinitionError, match="impossible"):
        generate_strategy_code("t", dict(params, CLOSE_SHORT_ONLY=True))
    # the whole credit is the limit itself
    assert validate_definition(dict(params, PROFIT_TARGET_PCT=100)) == []


@pytest.mark.parametrize("structure", DEBIT)
def test_a_debit_profit_target_above_100_is_a_normal_target(structure):
    params = {"signal_type": "time", "STRUCTURE": structure, "PROFIT_TARGET_PCT": 150}
    assert validate_definition(params) == []
    code = generate_strategy_code("t", params)
    assert "PROFIT_TARGET_PCT = 150\n" in code and "ctx.cmp(fraction, PROFIT_TARGET_PCT / 100.0) >= 0" in code
    # worth 2.5x the debit: 149 % is not the target, 150 % is
    for f, reason in ((1.49, "settlement"), (1.5, "profit_target")):
        result, _, _ = run(structure, lambda k, f=f: f if k >= 5 else 0.0, PROFIT_TARGET_PCT=150)
        assert _exit(result)[1] == reason


@pytest.mark.parametrize("structure", CREDIT)
def test_a_credit_profit_target_of_100_gets_a_heads_up_without_close_short_only(structure):
    """PROFIT_TARGET_PCT=100 on a credit is monitored like every target, so it closes only once the cost to
    close at the natural price is $0 (it used to rest as a $0.05 buy-back): in practice the position is usually
    held to settlement. Without CLOSE_SHORT_ONLY that is a heads-up (never a refusal), modelled on the
    GRADUATED_TP 100 one. The heads-up is validation output only: the code is the monitored target's (a cost of
    $0 cannot be a limit price: that close goes to ctx.close_trade)."""
    params = {"signal_type": "time", "STRUCTURE": structure, "PROFIT_TARGET_PCT": 100}
    assert validate_definition(params) == []
    (note,) = [w for w in definition_warnings(params) if w.startswith("PROFIT_TARGET_PCT=")]
    assert note == ("PROFIT_TARGET_PCT=100 on %s, a credit structure, closes only once the cost to close is $0 "
                    "(100%% of the credit kept), with the shorts bought back at their asks and the wings sold at "
                    "their bids. That rarely happens, so the position is usually held to settlement (this target "
                    "used to buy back at $0.05). Use a smaller target such as 95 to close while it still costs a "
                    "few cents." % structure)
    code = generate_strategy_code("t", params)
    manage = code[code.index("def _manage"):code.index("def _exit")]
    assert "PROFIT_TARGET_PCT = 100\n" in code and "ctx.cmp(fraction, PROFIT_TARGET_PCT / 100.0) >= 0" in manage
    # 99 % of the credit kept is not the target; the whole credit is
    for f, reason in ((0.99, "settlement"), (1.0, "profit_target")):
        result, _, _ = run(structure, lambda k, f=f: f if k >= 5 else 0.0, PROFIT_TARGET_PCT=100)
        assert _exit(result)[1] == reason
        if reason == "profit_target":   # a natural cost of $0: no limit at $0, the position goes to close_trade
            assert result.kinds("take_profit_order") == [] and [
                (e["time"], e["reason"]) for e in result.kinds("close_trade")] == [("09:50:00", "profit_target")]
    # no heads-up below 100, on a debit structure, or under CLOSE_SHORT_ONLY (where the rule was always this)
    quiet = [dict(params, PROFIT_TARGET_PCT=95), dict(params, STRUCTURE="put_debit_spread")]
    if structure in ("pcs", "ic"):   # CLOSE_SHORT_ONLY is for credit structures with wings
        quiet.append(dict(params, CLOSE_SHORT_ONLY=True))
    for other in quiet:
        assert not [w for w in definition_warnings(other) if w.startswith("PROFIT_TARGET_PCT=")], other


def test_the_starter_strategy_keeps_its_warnings_under_close_short_only():
    """The canonical orb_vix_pcs_v1 (the specification's starter, PROFIT_TARGET_PCT=100 with CLOSE_SHORT_ONLY)
    gets no PROFIT_TARGET_PCT heads-up: under CLOSE_SHORT_ONLY the target was always monitored."""
    import json
    from pathlib import Path

    canon = json.loads((Path(__file__).resolve().parents[1] / "samples" / "strategies_import.json").read_text(
        encoding="utf-8"))
    (starter,) = [s for s in canon["strategies"] if s["strategy_id"] == "orb_vix_pcs_v1"]
    params = dict(starter["parameters"], signal_type=starter["signal_type"])
    assert params["PROFIT_TARGET_PCT"] == 100 and params["CLOSE_SHORT_ONLY"] is True
    assert not [w for w in definition_warnings(params) if w.startswith("PROFIT_TARGET_PCT=")]


def test_legacy_use_trailing_stop_runs_as_trailing_profit():
    result, _, _ = run("pcs", rise_then_fall, USE_TRAILING_STOP=True, ARM_PCT=25, TRAIL_PCT=10, STOP_LOSS_PCT=200)
    assert _exit(result) == ("09:54:00", "trailing_profit")
    assert canonicalise_definition({"USE_TRAILING_STOP": True})["EXIT_METHOD"] == "trailing_profit"
    assert canonicalise_definition({"TRAILING_STOP_ENABLED": "true"})["EXIT_METHOD"] == "trailing_stop"
    assert "USE_TRAILING_STOP" not in canonicalise_definition({"USE_TRAILING_STOP": False})


# ---------------------------------------------------------------------------
# Graduated schedules (EXIT-4 / EXIT-5 / EXIT-15)
#
# A step is in force from the previous step's minute (the entry fill, for the
# first) through its own minute: entered at 10:01, (30,50),(60,25) takes profit
# at 50 % or more from 10:01:00 through 10:31:00 and at 25 % or more after that
# through 11:01:00. After the last step the graduated rule ends (PROFIT_TARGET_PCT
# / STOP_LOSS_PCT still apply when set). GRADUATED_TP steps are positive profit
# percents, GRADUATED_SL steps negative loss percents (STOP_LOSS_PCT's unit).
# ---------------------------------------------------------------------------

#: The graduated scenarios enter at 10:01 and tick every 6 s, so 29.9, 30.0 and
#: 30.1 minutes after the fill are ticks of their own.
G_START, G_TICK, G_END = "10:01", 6, "11:10"


def _g_run(structure: str, path, *, harness: dict | None = None, **params):
    """One 10:01 entry with 6 s ticks to G_END; ``path(k)``: profit fraction k exact minutes after the fill."""
    return _windowed(structure, path, start=G_START, end=G_END, step_s=G_TICK, harness=harness, **params)


def _after(minute: float, value: float):
    """A path: profit fraction 0 until ``minute`` after the fill, then ``value`` (held)."""
    return lambda k: value if k >= minute - 1e-9 else 0.0


def _g_clock(minutes: float) -> str:
    """The clock ``minutes`` after the 10:01 fill."""
    sec = _sec_of(G_START) + round(minutes * 60)
    return "%02d:%02d:%02d" % (sec // 3600, sec // 60 % 60, sec % 60)


def _steps_of(text: str) -> list[tuple[float, float]]:
    """``"(30,50),(60,25)"`` as [(30.0, 50.0), (60.0, 25.0)] (the test's own reading)."""
    return [(float(a), float(b)) for a, b in re.findall(r"\((-?[\d.]+),(-?[\d.]+)\)", text.replace(" ", ""))]


def _step_in_force(steps: list[tuple[float, float]], mins: float):
    """The % of the step in force ``mins`` after the fill (the smallest minute >= mins), else None."""
    for minute, pct in sorted(steps):
        if mins <= minute + 1e-9:
            return pct
    return None


def _oracle_exit(path, params: dict) -> tuple:
    """``(clock, reason)`` the definition's monitored exits take on ``path``; ``(None, "settlement")`` if none.

    A pure-Python reading of the documented meaning, independent of the generator: every 6 s
    tick after the fill, the graduated step in force (none after the last) is compared with
    the profit; under graduated_sl STOP_LOSS_PCT applies only after the last step. (Only
    monitored exits: the scenarios set no resting PROFIT_TARGET_PCT.)
    """
    method = params["EXIT_METHOD"]
    steps = _steps_of(params["GRADUATED_TP" if method == "graduated_tp" else "GRADUATED_SL"])
    stop = params.get("STOP_LOSS_PCT")
    for sec in range(_sec_of(G_START) + G_TICK, _sec_of(G_END) + 1, G_TICK):
        mins = (sec - _sec_of(G_START)) / 60.0
        profit = path(mins) * 100.0
        pct = _step_in_force(steps, mins)
        if method == "graduated_tp" and pct is not None and profit >= pct - 1e-7:
            return _g_clock(mins), "graduated_tp"
        if method == "graduated_sl" and pct is not None and profit <= pct + 1e-7:
            return _g_clock(mins), "graduated_stop"
        if method == "graduated_sl" and pct is None and stop and profit <= -stop + 1e-7:
            return _g_clock(mins), "stop_loss"
    return None, "settlement"


_TP = {"EXIT_METHOD": "graduated_tp", "GRADUATED_TP": "(30,50),(60,25)"}
_TP_RISING = {"EXIT_METHOD": "graduated_tp", "GRADUATED_TP": "(30,25),(60,50)"}
_SL_CREDIT = {"EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(30,-200),(60,-100)"}
_SL_DEBIT = {"EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(30,-50),(60,-30)"}

#: (structure, exits, path, (minutes after the fill, reason) expected; None = held to settlement)
_GRADUATED_PATHS = [
    # take profit: step 1 (50 %) from the fill through minute 30 inclusive, step 2 (25 %) after it
    ("pcs", _TP, _after(29.9, 0.5), (29.9, "graduated_tp")),
    ("pcs", _TP, _after(29.9, 0.4), (30.1, "graduated_tp")),     # 40 %: not at 29.9 / 30.0 (50 %), at 30.1 (25 %)
    ("pcs", _TP_RISING, _after(30.0, 0.3), (30.0, "graduated_tp")),  # 30.0 is still step 1 (25 %)
    ("pcs", _TP_RISING, _after(30.1, 0.3), None),                # 30.1 is step 2 (50 %), then the rule ends
    ("pcs", _TP, _after(45.0, 0.3), (45.0, "graduated_tp")),
    ("pcs", _TP, _after(60.0, 0.3), (60.0, "graduated_tp")),     # the last minute is inclusive
    ("pcs", _TP, _after(60.5, 0.3), None),                       # after the last step: no graduated target
    ("put_debit_spread", _TP, _after(29.9, 0.5), (29.9, "graduated_tp")),
    ("put_debit_spread", _TP, _after(29.9, 0.4), (30.1, "graduated_tp")),
    ("put_debit_spread", _TP_RISING, _after(30.0, 0.3), (30.0, "graduated_tp")),
    ("put_debit_spread", _TP_RISING, _after(30.1, 0.3), None),
    ("put_debit_spread", _TP, _after(45.0, 0.3), (45.0, "graduated_tp")),
    ("put_debit_spread", _TP, _after(60.5, 0.3), None),
    # a debit step may ask for more than 100 % (150 = worth 2.5x the debit)
    ("put_debit_spread", {"EXIT_METHOD": "graduated_tp", "GRADUATED_TP": "(30,150)"}, _after(20.0, 1.6),
     (20.0, "graduated_tp")),
    ("put_debit_spread", {"EXIT_METHOD": "graduated_tp", "GRADUATED_TP": "(30,150)"}, _after(20.0, 1.4), None),
    # stop loss (credit): -200 % through minute 30, -100 % after it through minute 60
    ("pcs", _SL_CREDIT, _after(29.9, -2.1), (29.9, "graduated_stop")),
    ("pcs", _SL_CREDIT, _after(29.9, -1.5), (30.1, "graduated_stop")),
    ("pcs", _SL_CREDIT, _after(60.0, -1.5), (60.0, "graduated_stop")),
    ("pcs", _SL_CREDIT, _after(60.5, -1.5), None),               # after the last step, no STOP_LOSS_PCT: none
    ("pcs", dict(_SL_CREDIT, STOP_LOSS_PCT=140), _after(60.5, -1.5), (60.5, "stop_loss")),
    ("pcs", dict(_SL_CREDIT, STOP_LOSS_PCT=160), _after(60.5, -1.5), None),
    # STOP_LOSS_PCT does not apply while a step is in force (the first one from the fill)
    ("pcs", {"EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(30,-200)", "STOP_LOSS_PCT": 100}, _after(1.0, -1.5),
     (30.1, "stop_loss")),
    # stop loss (debit): -50 % through minute 30, -30 % after it through minute 60
    ("put_debit_spread", _SL_DEBIT, _after(29.9, -0.55), (29.9, "graduated_stop")),
    ("put_debit_spread", _SL_DEBIT, _after(29.9, -0.4), (30.1, "graduated_stop")),
    ("put_debit_spread", _SL_DEBIT, _after(60.5, -0.4), None),
    ("put_debit_spread", dict(_SL_DEBIT, STOP_LOSS_PCT=35), _after(60.5, -0.4), (60.5, "stop_loss")),
]


@pytest.mark.parametrize("structure,exits,path,expected", _GRADUATED_PATHS,
                         ids=["%s-%s-%d" % (s, e["EXIT_METHOD"], i) for i, (s, e, _, _) in enumerate(_GRADUATED_PATHS)])
def test_a_graduated_step_is_in_force_through_its_minute_and_the_rule_ends_after_the_last(
        structure, exits, path, expected):
    want = (None, "settlement") if expected is None else (_g_clock(expected[0]), expected[1])
    assert _oracle_exit(path, exits) == want  # the documented meaning, read independently
    result, _ = _g_run(structure, path, **exits)
    if expected is None:
        assert _exit(result)[1] == "settlement", _exit(result)
    else:
        assert _exit(result) == want


@pytest.mark.parametrize("structure", ["pcs", "put_debit_spread"])
def test_after_the_last_take_profit_step_only_the_profit_target_applies(structure):
    """(30,50),(60,25) with PROFIT_TARGET_PCT 30: 30 % reached at 60.5 minutes, after the last step,
    closes through the profit target, never through the ended schedule."""
    exits = dict(_TP, PROFIT_TARGET_PCT=30)
    assert any("GRADUATED_TP step (30,50) has no effect" in w
               for w in definition_warnings({"signal_type": "time", "STRUCTURE": structure, **exits}))
    result, _ = _g_run(structure, _after(60.5, 0.35), **exits)
    assert _exit(result) == (_g_clock(60.5), "profit_target")
    # the only exit requested is the profit target (the ended schedule requested none)
    assert [e["fields"]["reason"] for e in result.logs("exit")] == ["profit_target"]


@pytest.mark.parametrize("structure", ALL)
def test_graduated_tp_keeps_the_stop_and_the_timed_exit(structure):
    path = (lambda k: -0.026 * k) if structure in DEBIT else (lambda k: -0.105 * k)
    params = dict(EXIT_METHOD="graduated_tp", GRADUATED_TP="(30,80),(60,50),(390,25)")
    result, _, _ = run(structure, path, STOP_LOSS_PCT=200 if structure in CREDIT else 50, **params)
    assert _exit(result) == ("10:05:00", "stop_loss")
    result, _, _ = run(structure, lambda k: 0.0, TIME_STOP_MINUTES=45, **params)
    assert _exit(result) == ("10:30:00", "time_stop")


@pytest.mark.parametrize("structure", ALL)
def test_graduated_tp_steps_relax_with_minutes_since_entry(structure):
    """Profit 0.40 held from the first minute (09:45 entry, 1-minute ticks): 80 % through minute 30
    and 50 % through minute 60 are not met; 25 % from minute 61 (through 390) is."""
    result, _, _ = run(structure, lambda k: 0.40 if k >= 1 else 0.0, EXIT_METHOD="graduated_tp",
                       GRADUATED_TP="(30,80),(60,50),(390,25)", STOP_LOSS_PCT=200 if structure in CREDIT else 50)
    assert _exit(result) == ("10:46:00", "graduated_tp")


@pytest.mark.parametrize("structure", ALL)
def test_graduated_sl_uses_the_step_in_force(structure):
    """Loss held from the first minute: the first two steps hold, the third (from minute 61) stops."""
    if structure in DEBIT:
        params, loss = {"GRADUATED_SL": "(30,-90),(60,-80),(390,-40)"}, -0.6
    else:
        params, loss = {"GRADUATED_SL": "(30,-200),(60,-150),(390,-100)"}, -1.2
    result, _, _ = run(structure, lambda k: loss if k >= 1 else 0.0, EXIT_METHOD="graduated_sl", **params)
    assert _exit(result) == ("10:46:00", "graduated_stop")
    # a profitable position is never closed by it (the hidden 10 % target is gone)
    result, _, _ = run(structure, lambda k: 0.12 if k >= 1 else 0.0, EXIT_METHOD="graduated_sl", **params)
    assert _exit(result)[1] == "settlement"


def test_the_first_graduated_stop_step_is_in_force_from_the_fill():
    """EXIT-5: there is no gap before the first step (once an exit on the first loss, later
    STOP_LOSS_PCT until the first step's minute): (30,-150) stops a 250 % loss at once."""
    result, _, _ = run("pcs", lambda k: -2.5 if k >= 1 else 0.0, EXIT_METHOD="graduated_sl", GRADUATED_SL="(30,-150)")
    assert _exit(result) == ("09:46:00", "graduated_stop")


@pytest.mark.parametrize("exits,path,expected", [
    # the breach starts when step 2 (-100 %) takes over at 30.1 minutes: confirmed 30 s later
    (dict(_SL_CREDIT, STOP_SENSITIVITY="PATIENT"), _after(29.5, -1.5), (30.6, "graduated_stop")),
    # a breach of the last step that the end of the rule interrupts is never confirmed
    (dict(_SL_CREDIT, STOP_SENSITIVITY="PATIENT"), _after(59.8, -1.5), None),
    # ... unless STOP_LOSS_PCT takes over and is breached too: the confirmation runs on
    (dict(_SL_CREDIT, STOP_SENSITIVITY="PATIENT", STOP_LOSS_PCT=140), _after(59.8, -1.5), (60.3, "stop_loss")),
    # EARLIEST_STOP_TIME 10:30: a breach held from 10:11 stops when the window opens
    (dict(EXIT_METHOD="graduated_sl", GRADUATED_SL="(60,-100)", EARLIEST_STOP_TIME="10:30"), _after(10.0, -1.5),
     (29.0, "graduated_stop")),
    # LATEST_STOP_TIME 10:40: a breach at 10:46 (step in force) is not checked; one at 10:31 is
    (dict(EXIT_METHOD="graduated_sl", GRADUATED_SL="(60,-100)", LATEST_STOP_TIME="10:40"), _after(45.0, -1.5), None),
    (dict(EXIT_METHOD="graduated_sl", GRADUATED_SL="(60,-100)", LATEST_STOP_TIME="10:40"), _after(30.0, -1.5),
     (30.0, "graduated_stop")),
])
def test_graduated_stop_sensitivity_and_stop_times(exits, path, expected):
    result, code = _g_run("pcs", path, **exits)
    if expected is None:
        assert _exit(result)[1] == "settlement", _exit(result)
    else:
        assert _exit(result) == (_g_clock(expected[0]), expected[1])
    if "LATEST_STOP_TIME" in exits:
        assert "if live and stop != None and fraction != None and ctx.cmp(fraction, stop) <= 0:" in code


@pytest.mark.parametrize("structure,exits", [
    ("pcs", dict(_TP, STOP_LOSS_PCT=200)),
    ("pcs", dict(_SL_CREDIT, STOP_LOSS_PCT=140, STOP_SENSITIVITY="AGGRESSIVE")),
    ("pcs", dict(_SL_CREDIT, CLOSE_SHORT_ONLY=True, SELL_ABANDONED_LONG=True)),
    ("pcs", dict(_TP, PROFIT_TARGET_PCT=40, CLOSE_SHORT_ONLY=True)),
    ("put_debit_spread", dict(_TP, STOP_LOSS_PCT=50)),
    ("put_debit_spread", dict(_SL_DEBIT, STOP_LOSS_PCT=35)),
])
def test_graduated_exits_never_raise_on_request_shaped_order_legs(structure, exits):
    """The platform's pre-run check hands order legs back as requests (``._instrument``), with the
    closes left unfilled: every graduated exit path runs without a Starlark error."""
    knobs = {"order_leg_shape": "request", "cancel_callbacks": True, "resting_fill": "never",
             "cancel_resting_at": ["10:20", "10:40", "11:00"]}
    big, small = (-0.6, -0.4) if structure in DEBIT else (-2.1, -1.5)
    for path in (_after(20.0, 0.6), _after(45.0, 0.3), _after(29.9, big), _after(62.0, small), lambda k: 0.0):
        result, _ = _g_run(structure, path, harness=knobs, **exits)  # asserts result.errors == []
        assert result.trades


def _graduated(structure: str, method: str, steps, **extra) -> dict:
    name = "GRADUATED_TP" if method == "graduated_tp" else "GRADUATED_SL"
    return {"signal_type": "time", "STRUCTURE": structure, "EXIT_METHOD": method, name: steps, **extra}


@pytest.mark.parametrize("structure,method,steps,refusal", [
    # stop-loss steps are losses: negative, never 0 (also the old positive form)
    ("pcs", "graduated_sl", "(30,150),(60,100)", "GRADUATED_SL steps are losses and must be negative: (30,-150) "
                                                 "closes at a 150% loss through minute 30. (30,150) is refused."),
    ("put_debit_spread", "graduated_sl", "(30,-50),(60,40)",
     "GRADUATED_SL steps are losses and must be negative: (60,-40) closes at a 40% loss through minute 60. "
     "(60,40) is refused."),
    ("pcs", "graduated_sl", "(30,0)", "GRADUATED_SL steps are losses and must be negative: (30,-50) closes at a "
                                      "50% loss through minute 30. (30,0) is refused."),
    # a bought position cannot lose more than its debit
    ("put_debit_spread", "graduated_sl", "(30,-150)",
     "GRADUATED_SL step (30,-150) is impossible on put_debit_spread, a debit structure: a bought position can "
     "lose at most 100% of the debit paid."),
    # take-profit steps are profits: positive, and at most the whole credit on a credit structure
    ("pcs", "graduated_tp", "(30,-50)", "GRADUATED_TP step (30,-50) is not a profit: take-profit steps are "
                                        "positive percents"),
    ("put_debit_spread", "graduated_tp", "(30,0)", "For a loss use EXIT_METHOD=graduated_sl with negative steps"),
    ("ic", "graduated_tp", "(30,50),(60,101)", "GRADUATED_TP step (60,101) is impossible on ic, a credit "
                                               "structure"),
    # minute 0 covers no time (the old "from minute 0" form), with today's form spelled out
    ("pcs", "graduated_tp", "(0,80),(30,50),(60,25)",
     "GRADUATED_TP step (0,80) is at minute 0, which covers no time"),
    ("pcs", "graduated_tp", "(0,80),(30,50),(60,25)", "In today's form that is (30,80),(60,50),(390,25)."),
    ("pcs", "graduated_sl", "(0,150),(60,100)", "In today's form that is (60,-150),(390,-100)."),
    ("pcs", "graduated_tp", "(-5,50)", "GRADUATED_TP step (-5,50) has a negative minute"),
    # digits are ASCII, as the builder reads them (float() would take full-width or Arabic-Indic ones)
    ("pcs", "graduated_tp", "(\uff13\uff10,50)", 'GRADUATED_TP is not a list of (minutes, %) pairs, e.g. '
                                              '"(30,50),(60,25)".'),
    ("pcs", "graduated_sl", "(\u0663\u0660,-150)", 'GRADUATED_SL is not a list of (minutes, %) pairs'),
    ("pcs", "graduated_sl", "(\uff13\uff10,50)", 'GRADUATED_SL is not a list of (minutes, %) pairs'),
    # one step per minute
    ("pcs", "graduated_tp", "(30,50),(30,80)", "GRADUATED_TP has two steps at minute 30: (30,50) and (30,80)."),
    ("pcs", "graduated_sl", "(60,-100),(30,-200),(60,-150)", "GRADUATED_SL has two steps at minute 60"),
    # no schedule, or not one
    ("pcs", "graduated_tp", "", "EXIT_METHOD=graduated_tp needs GRADUATED_TP, a list of (minutes since the entry "
                                "fill, %) steps, e.g. (30,50),(60,25)."),
    ("pcs", "graduated_sl", "[]", "e.g. (30,-200),(60,-100)."),
    ("put_debit_spread", "graduated_sl", "", "e.g. (30,-50),(60,-30)."),
    ("pcs", "graduated_tp", "(30,50),abc", "GRADUATED_TP is not a list of (minutes, %) pairs"),
    # the unreadable-schedule refusal gives the field's example: a stop example is negative
    ("pcs", "graduated_tp", "(30,50);(60,25)", 'GRADUATED_TP is not a list of (minutes, %) pairs, e.g. '
                                               '"(30,50),(60,25)".'),
    ("pcs", "graduated_sl", "(30,-200);(60,-100)", 'GRADUATED_SL is not a list of (minutes, %) pairs, e.g. '
                                                   '"(30,-200),(60,-100)".'),
    ("pcs", "graduated_sl", "(30,-200),abc", 'e.g. "(30,-200),(60,-100)".'),
    ("put_debit_spread", "graduated_sl", "abc", 'e.g. "(30,-50),(60,-30)".'),
    ("pcs", "graduated_sl", "[[30, -200], [60, -100]", 'e.g. "(30,-200),(60,-100)".'),
    # a step that is not a pair (the message crashed on its own "%)")
    ("pcs", "graduated_sl", [30, -150], 'GRADUATED_SL has a step that is not a (minutes, %) pair: 30. Write each '
                                        'step as (minutes, %), e.g. "(30,-200),(60,-100)".'),
    ("pcs", "graduated_sl", "[30,-150]", "GRADUATED_SL has a step that is not a (minutes, %) pair: 30."),
    ("pcs", "graduated_tp", [[30]], "GRADUATED_TP has a step that is not a (minutes, %) pair: [30]."),
    ("pcs", "graduated_tp", "[[30, 50, 1]]", "GRADUATED_TP has a step that is not a (minutes, %) pair: [30, 50, 1]."),
    ("pcs", "graduated_tp", "[(30,50,1)]", "GRADUATED_TP has a step that is not a (minutes, %) pair: (30, 50, 1)."),
    # the suggestions are legal on the structure: a debit stop is never below -100
    ("put_debit_spread", "graduated_sl", "(30,150)",
     "GRADUATED_SL steps are losses and must be negative (from -100 up to just below 0 on a debit structure): "
     "(30,-50) closes at a 50% loss through minute 30. (30,150) is refused."),
    ("call_debit_spread", "graduated_sl", "(0,200),(30,100)", "e.g. (30,-50) = from the fill through minute 30."),
    ("put_debit_spread", "graduated_tp", "(30,-5)",
     "For a loss use EXIT_METHOD=graduated_sl with negative steps, e.g. (30,-50)."),
    ("pcs", "graduated_tp", "(30,-5)", "For a loss use EXIT_METHOD=graduated_sl with negative steps, e.g. (30,-150)."),
])
def test_graduated_schedule_refusals_explain_the_format(structure, method, steps, refusal):
    params = _graduated(structure, method, steps)
    problems = validate_definition(params)
    assert any(refusal in p for p in problems), problems
    with pytest.raises(StrategyDefinitionError):
        generate_strategy_code("t", params)


@pytest.mark.parametrize("structure,method,steps,warning", [
    ("put_debit_spread", "graduated_sl", "(30,-100),(60,-50)",
     "GRADUATED_SL step (30,-100) on put_debit_spread, a debit structure, closes only once the position is worth $0"),
    ("pcs", "graduated_sl", "(30,-5),(60,-200)", "GRADUATED_SL step (30,-5) is a 5% stop"),
    ("pcs", "graduated_tp", "(400,25)", "GRADUATED_TP step (400,25) ends at minute 400, after a full session"),
    ("pcs", "graduated_tp", "(390,25),(420,10)", "GRADUATED_TP step (420,10) is never in force"),
    ("pcs", "graduated_tp", "(30,100),(60,50)",
     "GRADUATED_TP step (30,100) on pcs, a credit structure, closes only once the cost to close is $0 (100% of "
     "the credit kept). Use a smaller target such as (30,95) to close while it still costs a few cents."),
])
def test_graduated_schedule_heads_ups_are_not_refusals(structure, method, steps, warning):
    params = _graduated(structure, method, steps)
    assert validate_definition(params) == []
    assert any(warning in w for w in definition_warnings(params)), definition_warnings(params)
    generate_strategy_code("t", params)


def test_graduated_schedules_that_are_allowed_now():
    # each step is its own window: a rising target is legal (it was refused as "must relax")
    assert validate_definition(_graduated("pcs", "graduated_tp", "(30,25),(60,50),(120,80)")) == []
    # credit steps up to the whole credit, debit steps beyond 100 %
    assert validate_definition(_graduated("pcs", "graduated_tp", "(30,100)")) == []
    assert validate_definition(_graduated("put_debit_spread", "graduated_tp", "(30,250)")) == []
    # credit stops of any size, debit stops down to -100; decimal minutes; any order
    assert validate_definition(_graduated("pcs", "graduated_sl", "(30,-400),(60,-100)")) == []
    assert validate_definition(_graduated("put_debit_spread", "graduated_sl", "(30,-100),(60,-1)")) == []
    assert validate_definition(_graduated("pcs", "graduated_sl", "(60.5,-100),(0.5,-300)")) == []
    # a step at or above PROFIT_TARGET_PCT is a heads-up (the target is active the whole time)
    covered = _graduated("pcs", "graduated_tp", "(30,60),(60,40)", PROFIT_TARGET_PCT=50)
    assert validate_definition(covered) == []
    assert any("GRADUATED_TP step (30,60) has no effect: PROFIT_TARGET_PCT=50 is active the whole time" in w
               for w in definition_warnings(covered))
    # a last stop step lasting to the close leaves STOP_LOSS_PCT nothing to do
    whole = _graduated("pcs", "graduated_sl", "(30,-200),(390,-100)", STOP_LOSS_PCT=150)
    assert validate_definition(whole) == []
    assert any(w.startswith("STOP_LOSS_PCT=150 has no effect: under EXIT_METHOD=graduated_sl") for w in
               definition_warnings(whole))
    assert "STOP_LOSS_PCT" not in generate_strategy_code("t", whole).split("def _manage")[1]


@pytest.mark.parametrize("given,canonical", [
    ("(60,25),(30,50)", "(30,50),(60,25)"),
    (" ( 30 , 50 ) , ( 60.50 , 25 ) ", "(30,50),(60.5,25)"),
    ([[60, -100], [30, -200]], "(30,-200),(60,-100)"),
    ("[[60.0, -100.0], [30.0, -200.0]]", "(30,-200),(60,-100)"),
    ("(0,80),(30,50)", "(0,80),(30,50)"),          # kept for validation to explain
    ("(30,50),(30,80)", "(30,50),(30,80)"),
    ("(30,50),abc", "(30,50),abc"),                # not a schedule: as given
    ("(\uff13\uff10,50)", "(\uff13\uff10,50)"),            # full-width digits: not a schedule either
    ("[]", "[]"),
])
def test_graduated_schedules_have_one_canonical_text(given, canonical):
    for name in ("GRADUATED_TP", "GRADUATED_SL"):
        assert normalise_param_value(name, given) == canonical
        assert normalise_param_value(name, canonical) == canonical  # idempotent
        assert canonicalise_definition({name: given})[name] == canonical


def test_a_credit_take_profit_step_of_100_heads_up_is_left_out_when_a_target_covers_it():
    """PROFIT_TARGET_PCT=50 closes first, so only the "no effect" heads-up is given; a debit step of 100
    (a 100 % gain) and a step below 100 get none."""
    covered = definition_warnings(_graduated("pcs", "graduated_tp", "(30,100)", PROFIT_TARGET_PCT=50))
    assert any("GRADUATED_TP step (30,100) has no effect" in w for w in covered), covered
    assert not any("closes only once the cost to close is $0" in w for w in covered), covered
    for params in (_graduated("put_debit_spread", "graduated_tp", "(30,100)"),
                   _graduated("pcs", "graduated_tp", "(30,95)")):
        assert not any("is $0" in w for w in definition_warnings(params))


@pytest.mark.parametrize("structure,method,steps,extra,translation", [
    # every step positive: the old meaning (each step from its minute on), with STOP_LOSS_PCT before the first
    ("pcs", "graduated_sl", "(30,150),(60,100)", {"STOP_LOSS_PCT": 200},
     "Written with each step in force from its minute on and STOP_LOSS_PCT=200 before the first (the old "
     "meaning)? In today's form that is (30,-200),(60,-150),(390,-100), and STOP_LOSS_PCT can then be removed (the last step lasts to the close)."),
    # ... without a STOP_LOSS_PCT there was no stop before the first step, which today's form cannot say
    ("pcs", "graduated_sl", "(30,150),(60,100)", {},
     "Written with each step in force from its minute on (the old meaning)? The closest is now "
     "(60,-150),(390,-100): today the first step applies from the fill (the old schedule had no % stop before "
     "minute 30)."),
    ("put_debit_spread", "graduated_sl", "(30,50),(60,30)", {"STOP_LOSS_PCT": 80},
     "In today's form that is (30,-80),(60,-50),(390,-30), and STOP_LOSS_PCT can then be removed (the last step lasts to the close)."),
    # a debit STOP_LOSS_PCT above 100 never triggered: there was no stop before the first step
    ("put_debit_spread", "graduated_sl", "(30,50),(60,30)", {"STOP_LOSS_PCT": 200},
     "The closest is now (60,-50),(390,-30)"),
    # a debit step above 100 never triggered: no schedule today is the same
    ("put_debit_spread", "graduated_sl", "(30,50),(60,150)", {},
     "Its steps above 100 never triggered on put_debit_spread, a debit structure (a bought position loses at "
     "most 100% of the debit paid), so no schedule today is the same."),
    ("put_debit_spread", "graduated_sl", "(0,80),(30,50)", {}, "In today's form that is (30,-80),(390,-50)."),
    ("put_debit_spread", "graduated_sl", "(0,200),(30,100)", {},
     "Its steps above 100 never triggered on put_debit_spread, a debit structure"),
    ("pcs", "graduated_sl", "(400,150)", {"STOP_LOSS_PCT": 200}, "In today's form that is (390,-200), and STOP_LOSS_PCT can then be removed (the last step lasts to the close)."),
])
def test_old_form_schedules_are_translated_into_todays_form(structure, method, steps, extra, translation):
    params = _graduated(structure, method, steps, **extra)
    (problem,) = [p for p in validate_definition(params) if p.startswith(("GRADUATED_SL", "GRADUATED_TP"))]
    assert translation in problem, problem
    with pytest.raises(StrategyDefinitionError):
        generate_strategy_code("t", params)


@pytest.mark.parametrize("structure,method,steps", [
    # the old code accepted positive steps only: no translation for another sign
    ("call_debit_spread", "graduated_tp", "(0,-150),(30,-100)"),
    ("pcs", "graduated_tp", "(0,50),(30,-20)"),
    ("pcs", "graduated_sl", "(0,-200),(30,-100)"),
    ("pcs", "graduated_sl", "(30,150),(60,-100)"),
    ("pcs", "graduated_sl", "(30,0),(60,100)"),
])
def test_only_old_form_schedules_get_a_translation(structure, method, steps):
    problems = validate_definition(_graduated(structure, method, steps))
    assert problems and not any("old meaning" in p or "today's form" in p for p in problems), problems


def test_a_debit_stop_with_a_wrong_sign_step_also_refuses_a_step_below_minus_100():
    """One round of fixes is enough: next to the wrong-sign step, a step below -100 on a debit structure
    is refused too (fixing only the sign would be refused again)."""
    problems = validate_definition(_graduated("put_debit_spread", "graduated_sl", "(30,-150),(60,150)"))
    assert len(problems) == 2, problems
    assert problems[0].startswith("GRADUATED_SL steps are losses and must be negative (from -100 up to just below 0 "
                                  "on a debit structure): (60,-50) closes at a 50% loss through minute 60. (60,150) "
                                  "is refused."), problems
    assert problems[1].startswith("GRADUATED_SL step (30,-150) is impossible on put_debit_spread, a debit structure"), \
        problems
    # a credit structure has no floor: the sign alone
    (problem,) = validate_definition(_graduated("pcs", "graduated_sl", "(30,-150),(60,150)"))
    assert problem.startswith("GRADUATED_SL steps are losses and must be negative: "), problem


#: A suggested schedule in a refusal: after "e.g.", "that is", "is now" or "such as", or the
#: "(m,v) closes at" example of the wrong-sign stop message.
_SUGGESTED = re.compile(r'(?:e\.g\. |that is |is now |such as )"?((?:\(-?[\d.]+,-?[\d.]+\),?)+)'
                        r'|(\(-?[\d.]+,-?[\d.]+\)) closes at')


@pytest.mark.parametrize("structure", ["pcs", "ic", "put_debit_spread", "call_debit_spread", "long_straddle"])
@pytest.mark.parametrize("method,steps", [
    ("graduated_sl", "(30,150),(60,100)"), ("graduated_sl", "(30,250)"), ("graduated_sl", "(30,0)"),
    ("graduated_sl", "(0,200),(30,100)"), ("graduated_sl", "(0,80),(30,50)"), ("graduated_sl", "(30,-150)"),
    ("graduated_sl", "(30,-100)"), ("graduated_sl", "abc"), ("graduated_sl", "[30,-150]"), ("graduated_sl", ""),
    ("graduated_tp", "(30,-5)"), ("graduated_tp", "(0,-150),(30,-100)"), ("graduated_tp", "(0,80),(30,50)"),
    ("graduated_tp", "(0,150)"), ("graduated_tp", "(30,150)"), ("graduated_tp", "(30,100)"), ("graduated_tp", "abc"),
])
def test_every_suggested_schedule_is_legal_on_the_structure(structure, method, steps):
    """The contract type is applied carefully: a schedule a refusal or heads-up suggests is accepted on the
    same structure (a debit stop is never suggested below -100, a credit target never above 100)."""
    params = _graduated(structure, method, steps)
    messages = [m for m in validate_definition(params) + definition_warnings(params) if "GRADUATED_" in m]
    for message in messages:
        for found in _SUGGESTED.finditer(message):
            suggestion = (found.group(1) or found.group(2)).rstrip(",")
            loss = suggestion.split(",")[1].startswith("-")
            again = _graduated(structure, "graduated_sl" if loss else "graduated_tp", suggestion)
            assert validate_definition(again) == [], (message, suggestion, validate_definition(again))


_DUAL = {"signal_type": "orb_dual_side", "ENABLE_LOWER": True, "ENABLE_UPPER": True,
         "LOWER_RANGE_END": "10:00", "UPPER_RANGE_END": "10:00"}
_DEBIT_SIDES = {"STRUCTURE": "pcs", "LOWER_STRUCTURE": "put_debit_spread", "UPPER_STRUCTURE": "call_debit_spread"}
_CREDIT_SIDES = {"STRUCTURE": "put_debit_spread", "LOWER_STRUCTURE": "ccs", "UPPER_STRUCTURE": "pcs"}


@pytest.mark.parametrize("sides,exits,refusal", [
    # STRUCTURE trades nothing in dual mode: the sides' books decide, as in generation
    (_CREDIT_SIDES, {"EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(30,-150)"}, None),
    (_DEBIT_SIDES, {"EXIT_METHOD": "graduated_tp", "GRADUATED_TP": "(30,150)"}, None),
    (_DEBIT_SIDES, {"EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(30,-150)"},
     "GRADUATED_SL step (30,-150) is impossible on put_debit_spread, a debit structure"),
    (_CREDIT_SIDES, {"EXIT_METHOD": "graduated_tp", "GRADUATED_TP": "(30,150)"},
     "GRADUATED_TP step (30,150) is impossible on ccs, a credit structure"),
    (_DEBIT_SIDES, {"PROFIT_TARGET_PCT": 150}, None),
    (_CREDIT_SIDES, {"PROFIT_TARGET_PCT": 150}, "PROFIT_TARGET_PCT=150 is impossible on ccs, a credit structure"),
])
def test_dual_side_exits_are_judged_by_the_structures_the_sides_trade(sides, exits, refusal):
    params = {**_DUAL, **sides, **exits}
    problems = validate_definition(params)
    if refusal is None:
        assert problems == [], problems
        generate_strategy_code("t", params)
    else:
        assert [p for p in problems if refusal in p] == problems[:1] and len(problems) == 1, problems
        with pytest.raises(StrategyDefinitionError, match=re.escape(refusal.split(" is impossible")[0])):
            generate_strategy_code("t", params)


def test_dual_side_heads_ups_follow_the_traded_books_once():
    """A -100 stop on two debit sides gets the $0 heads-up once (not per side, not judged by the credit
    STRUCTURE); a credit STOP_LOSS_PCT unit heads-up is not given for debit sides."""
    params = {**_DUAL, **_DEBIT_SIDES, "EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(30,-100)"}
    assert validate_definition(params) == []
    found = [w for w in definition_warnings(params) if "closes only once the position is worth $0" in w]
    assert found == ["GRADUATED_SL step (30,-100) on put_debit_spread, a debit structure, closes only once the "
                     "position is worth $0 (a 100% loss of the debit paid). Use a smaller loss such as (30,-90) "
                     "to close while it still has value."], found
    unit = {**_DUAL, **_DEBIT_SIDES, "STOP_LOSS_PCT": 5}
    assert not any("likely unit mistake" in w for w in definition_warnings(unit))
    credit = {**_DUAL, **_CREDIT_SIDES, "STOP_LOSS_PCT": 5}
    assert sum("likely unit mistake" in w for w in definition_warnings(credit)) == 1


@pytest.mark.parametrize("params", [
    {**_DUAL, **_DEBIT_SIDES},
    {**_DUAL, **_CREDIT_SIDES},
    {**_DUAL, "STRUCTURE": "pcs", "UPPER_STRUCTURE": "ccs"},               # the lower side trades STRUCTURE
    {**_DUAL, "STRUCTURE": "ccs", "LOWER_STRUCTURE": "ccs", "UPPER_STRUCTURE": "ccs"},
    {**_DUAL, "ENABLE_UPPER": False, "STRUCTURE": "pcs", "LOWER_STRUCTURE": "ccs"},
    {"signal_type": "time", "STRUCTURE": "pcs"},
])
def test_exit_structures_are_the_entry_plans_structures(params):
    from backend.signals.entry import analyse_entry, exit_structures
    from backend.signals.entrymodels import canonical_structure

    p = canonicalise_definition(params)
    plan, fatal, _ = analyse_entry(p, canonical_structure(p.get("STRUCTURE")))
    assert not fatal and plan is not None, fatal
    assert exit_structures(p) == plan.structures


def test_the_canonical_schedule_text_generates_the_same_strategy():
    """Text, list and any order read as one schedule: the generated code is the same."""
    base = {"signal_type": "time", "STRUCTURE": "pcs", "EXIT_METHOD": "graduated_sl", "STOP_LOSS_PCT": 300}
    codes = {re.sub(r"# Generated: .*", "", generate_strategy_code("t", dict(base, GRADUATED_SL=steps))) for steps in
             ("(30,-200),(60,-100)", "(60,-100),(30,-200)", [[30, -200], [60, -100]], "[[60, -100], [30, -200]]")}
    (code,) = codes
    assert 'GRADUATED_SL = "(30,-200),(60,-100)"' in code
    assert "for step in [[60.0, -1.0], [30.0, -2.0]]:" in code


def test_minutes_since_entry_count_from_the_fill_not_a_fixed_epoch():
    """EXIT-4: the old ENTRY_MIN_EPOCH formula was constant. A 10:30 entry with a
    45-minute timed exit closes at 11:15."""
    result, _, _ = run("pcs", lambda k: 0.0, start="10:30", TIME_STOP_MINUTES=45, end="12:00")
    assert _exit(result) == ("11:15:00", "time_stop")


@pytest.mark.parametrize("structure", ALL)
def test_time_stop_fires_on_the_exact_tick(structure):
    result, _, _ = run(structure, lambda k: 0.0, TIME_STOP_MINUTES=45)
    assert _exit(result) == ("10:30:00", "time_stop")


# ---------------------------------------------------------------------------
# Short delta stop (EXIT-V1)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("structure,threshold,start", [
    ("pcs", 0.40, 0.20), ("ic", 0.40, 0.20), ("short_straddle", 0.70, 0.50)])
def test_short_delta_stop_fires_when_a_short_leg_reaches_it(structure, threshold, start):
    """|delta| of a short reaches the threshold at minute 12 (on the call side for ic/straddle)."""
    result, _, _ = run(structure, lambda k: 0.0, deltas=_short_delta_ramp(structure, start),
                       SHORT_DELTA_STOP=threshold, STOP_LOSS_PCT=200)
    assert _exit(result) == ("09:57:00", "short_delta_stop")


@pytest.mark.parametrize("structure", ("short_straddle", "short_butterfly"))
def test_atm_bodies_without_exits_are_not_stopped_at_entry(structure):
    """ENTRY-11 / EXIT-6: a materialised 0.50 delta stop closed every ATM body
    on its first tick; nothing is materialised now."""
    code = _code(structure)
    assert "SHORT_DELTA_STOP" not in code and "close_trade" not in code
    result = Harness(code).run([session(DAY, SPX)])
    assert result.errors == []
    assert _exit(result)[1] == "settlement"
    assert result.kinds("take_profit_order") == [] and result.kinds("close_trade") == []


def test_short_delta_stop_validation():
    base = {"signal_type": "time", "STRUCTURE": "short_straddle", "WING_WIDTH": 25}
    with pytest.raises(StrategyDefinitionError, match="ATM body"):
        generate_strategy_code("t", {**base, "SHORT_DELTA_STOP": 0.5})
    with pytest.raises(StrategyDefinitionError, match="SHORT_DELTA_STOP"):
        generate_strategy_code("t", {**base, "SHORT_DELTA_STOP": 40})           # a whole delta: no unit cliff
    assert "SHORT_DELTA_STOP" not in generate_strategy_code("t", {**base, "SHORT_DELTA_STOP": 0})
    # a dead setting is a warning, never a reason to reject (EXIT-11 rework)
    assert validate_exit_method({"STRUCTURE": "put_debit_spread", "SHORT_DELTA_STOP": 0.4}) == []
    warnings = definition_warnings({"signal_type": "time", "STRUCTURE": "put_debit_spread", "SHORT_DELTA_STOP": 0.4})
    assert any("SHORT_DELTA_STOP has no effect" in w for w in warnings)
    assert validate_definition({"signal_type": "time", "STRUCTURE": "pcs", "SHORT_DELTA_STOP": 0}) == []
    assert ALL_PARAMS["SHORT_DELTA_STOP"]["default"] == 0.0 and ALL_PARAMS["SHORT_DELTA_STOP"]["min_value"] == 0.0


# ---------------------------------------------------------------------------
# Close short strike only / sell abandoned long (ENTRY-4 / EXIT-2)
# ---------------------------------------------------------------------------


def _shorts(legs):
    return sorted((t, s) for a, t, s, _ in legs if a == "sell")


@pytest.mark.parametrize("structure", CREDIT)
def test_close_short_only_buys_back_every_short_once(structure):
    result, legs, code = run(structure, lambda k: -0.105 * k, CLOSE_SHORT_ONLY=True, PROFIT_TARGET_PCT=50,
                             STOP_LOSS_PCT=200, harness={"resting_fill": "cross"})
    (trade,) = result.trades
    placed, closes = _orders(result, trade.id)
    # no resting target under CSO (it is monitored), one buy-back of all shorts at the stop
    assert [e["time"] for e in placed] == ["10:05:00"] and closes == []
    assert sorted((t, s) for a, t, s, _ in placed[0]["legs"]) == _shorts(legs)
    assert {a for a, *_ in placed[0]["legs"]} == {"buy"} and placed[0]["effect"] == "debit"
    (partial,) = result.kinds("partial_close")
    assert partial["time"] == "10:05:00" and {d for d, *_ in partial["remaining"]} == {"long"}
    # the wings ride to settlement: nothing else is placed on them
    assert _filled(result)[1] == "settlement"


@pytest.mark.parametrize("structure", CREDIT)
def test_close_short_only_profit_target_is_monitored(structure):
    result, legs, _ = run(structure, lambda k: 0.052 * k, CLOSE_SHORT_ONLY=True, PROFIT_TARGET_PCT=50,
                          harness={"resting_fill": "cross"})
    placed = result.kinds("take_profit_order")
    assert [e["time"] for e in placed] == ["09:55:00"]
    assert sorted((t, s) for a, t, s, _ in placed[0]["legs"]) == _shorts(legs)


@pytest.mark.parametrize("structure", CREDIT)
def test_sell_abandoned_long_offers_the_wings_at_the_minimum(structure):
    result, legs, _ = run(structure, lambda k: -0.105 * k, CLOSE_SHORT_ONLY=True, SELL_ABANDONED_LONG=True,
                          STOP_LOSS_PCT=200, harness={"resting_fill": "cross"})
    placed = result.kinds("take_profit_order")
    assert [e["time"] for e in placed] == ["10:05:00", "10:06:00"]
    wings = placed[1]
    assert wings["price"] == 0.05 and wings["effect"] == "credit"
    assert sorted((t, s) for a, t, s, _ in wings["legs"]) == sorted((t, s) for a, t, s, _ in legs if a == "buy")
    assert {a for a, *_ in wings["legs"]} == {"sell"}
    assert _filled(result) == ("10:06:00", "take_profit")


@pytest.mark.parametrize("resting_fill,sold_at", [("cross", "10:15:00"), ("next_tick", "10:16:00"),
                                                  ("market", "10:16:00"), ("never", None)])
def test_sell_abandoned_long_waits_until_the_wings_are_worth_the_minimum(resting_fill, sold_at):
    """The wings are offered at $0.05 only once their bid reaches it (a marketable sale): a sale
    resting below the market is never left working (the live platform filled such orders at once)."""
    code = _code("pcs", CLOSE_SHORT_ONLY=True, SELL_ABANDONED_LONG=True, STOP_LOSS_PCT=200)
    legs = _legs(code, "pcs")
    mids = _mids("pcs", legs, lambda k: -0.105 * k if k <= 20 else -2.1)
    (wing,) = [(s, t) for a, t, s, _ in legs if a == "buy"]
    # the stop's buy-back (10:05; filled then or on the next tick) leaves the wing at 0.03 (bid 0),
    # then at 0.12 (bid 0.07) from 10:15
    mids[wing] = lambda k: WING if k < 21 else (0.03 if k < 30 else 0.12)
    chain = ScriptedChain(mids=mids, t0="09:45")
    result = Harness(code, chain=chain, resting_fill=resting_fill).run([session(DAY, SPX, end="11:00")])
    assert result.errors == []
    placed = result.kinds("take_profit_order")
    assert placed[0]["time"] == "10:05:00" and {a for a, *_ in placed[0]["legs"]} == {"buy"}
    wings = placed[1:]
    if resting_fill == "never":
        # the buy-back never fills, so the shorts are still held: no wing is ever offered
        assert wings == []
        return
    assert [(e["time"], e["price"], e["effect"]) for e in wings] == [("10:15:00", 0.05, "credit")]
    assert wings[0]["marketable"] is True
    assert _filled(result) == (sold_at, "take_profit")


def test_sell_abandoned_long_offers_the_wings_again_after_a_platform_cancel():
    result, legs, _ = run("pcs", lambda k: -0.105 * k if k <= 20 else -2.1, CLOSE_SHORT_ONLY=True,
                          SELL_ABANDONED_LONG=True, STOP_LOSS_PCT=200, step_s=1, end="10:08",
                          harness={"cancel_resting_at": ["10:05:02"]})
    placed, closes = _orders(result, 1)
    assert closes == [] and result.kinds("resting_refused") == []
    # the buy-back fills at 10:05:01; the wings offered then are cancelled at 10:05:02 and offered again
    assert [e["time"] for e in placed] == ["10:05:00", "10:05:01", "10:05:02"]
    assert [{a for a, *_ in e["legs"]} for e in placed] == [{"buy"}, {"sell"}, {"sell"}]
    assert _filled(result) == ("10:05:03", "take_profit")


_SAL_DUAL = {"signal_type": "orb_dual_side", "STRUCTURE": "ic", "LOWER_STRUCTURE": "ccs", "UPPER_STRUCTURE": "pcs",
             "STOP_LOSS_PCT": 200, "CLOSE_SHORT_ONLY": True, "SELL_ABANDONED_LONG": True}
# breakdown (lower ccs) at 10:40, breakout (upper pcs) at 11:30: two positions on different strikes
_SAL_DUAL_PATH = [("09:30", 5000), ("10:30", 5005), ("10:50", 4985), ("11:20", 4990), ("11:40", 5025),
                  ("16:00", 5025)]


@pytest.mark.parametrize("rests", ["lower", "upper"])
def test_a_cancelled_wing_sale_is_placed_again_while_another_positions_wing_sale_rests(rests):
    """Two positions, each with CLOSE_SHORT_ONLY + SELL_ABANDONED_LONG: both stop at 12:00 and buy back their
    shorts, and both wing sales are placed at 12:01. One position's wings then fall below the $0.05 sale, so its
    sale keeps resting; the platform cancels the other's at 12:02. ``_note_unfilled`` marks only the cancelled
    position (``refresh``) and ``_rearm`` clears only its latch, so its sale is placed again at once while the
    other one still rests (the "nothing works any more" re-arm cannot help: an order still works), and the resting
    sale is never doubled. (The two-position re-arm path the resting profit targets used to cover.)"""
    code = generate_strategy_code("t", _SAL_DUAL)
    probe = Harness(code).run([session(DAY, _SAL_DUAL_PATH)])
    assert probe.errors == [] and [(t.label, t.opened_at) for t in probe.trades] == [
        ("lower", "10:40:00"), ("upper", "11:30:00")]
    opened = {"lower": 71, "upper": 121}       # the minute after each entry (minutes since 09:30)
    mids = {}
    for t in probe.trades:
        o = opened[t.label]
        for leg in t.legs:
            if leg["direction"] == "short":       # flat (cost 0.95) until the stop at 12:00
                rule = lambda k, o=o: None if k < o else (1.20 if k < 150 else 10.0)  # noqa: E731
            elif t.label == rests:                 # bid 0.07 at 12:00-12:01, then mid 0.03: the sale rests
                rule = lambda k, o=o: None if k < o else (0.25 if k < 150 else 0.12 if k < 152 else 0.03)  # noqa: E731
            else:                                  # bid 0.07 from 12:00: the sale fills on the next tick
                rule = lambda k, o=o: None if k < o else (0.25 if k < 150 else 0.12)  # noqa: E731
            mids[(leg["strike"], leg["option_type"])] = rule
    cancelled = "upper" if rests == "lower" else "lower"
    result = Harness(code, chain=ScriptedChain(mids=mids, t0="09:30"),
                     cancel_resting_at=[("12:02", cancelled)]).run([session(DAY, _SAL_DUAL_PATH)])
    assert result.errors == [] and result.kinds("resting_refused") == []
    placed = sorted((e["time"], e["label"], "".join(sorted({a for a, *_ in e["legs"]})))
                    for e in result.kinds("take_profit_order"))
    assert placed == sorted([("12:00:00", "lower", "buy"), ("12:00:00", "upper", "buy"),
                             ("12:01:00", "lower", "sell"), ("12:01:00", "upper", "sell"),
                             ("12:02:00", cancelled, "sell")])
    assert [e["order_kind"] for e in result.kinds("cancelled")] == ["take_profit"]
    assert all(e["marketable"] for e in result.kinds("take_profit_order"))
    exits = {t.label: (t.exit_at, t.exit_reason) for t in result.trades}
    assert exits[cancelled] == ("12:03:00", "take_profit")
    assert exits[rests][1] == "settlement"        # its sale rested all day and was never placed twice


def _assert_shorts_only(result, legs, trade_id: int = 1, before: str = "24:00:00") -> list:
    """Every order of the trade (before ``before``) buys back exactly its shorts, and nothing closes the wings."""
    placed, closes = _orders(result, trade_id)
    placed = [e for e in placed if e["time"] < before]
    closes = [e for e in closes if e["time"] < before]
    assert closes == [], [(e["time"], e["reason"]) for e in closes]
    for order in placed:
        assert sorted((t, s) for a, t, s, _ in order["legs"]) == _shorts(legs)
        assert {a for a, *_ in order["legs"]} == {"buy"} and order["effect"] == "debit"
    assert result.kinds("resting_refused") == []
    return placed


def _closes(result, trade_id: int = 1) -> list:
    """``[(time, reason)]`` of the trade's ctx.close_trade calls."""
    return [(e["time"], e["reason"]) for e in result.kinds("close_trade") if e["trade"] == trade_id]


def _escalated(result) -> list:
    """``[(time, reason)]`` of the exit_escalated logs (a CLOSE_SHORT_ONLY exit handed over whole)."""
    return [(e["time"], e["fields"]["reason"]) for e in result.logs("exit_escalated")]


def _after_exit(result, trade) -> list:
    """Order activity on ``trade`` after it ended (there must be none)."""
    ends = [i for i, e in enumerate(result.events) if e["kind"] == "exit" and e["trade"] == trade.id]
    assert len(ends) == 1, ends
    return [e for e in result.events[ends[0] + 1:] if e.get("trade") == trade.id and e["kind"] in (
        "take_profit_order", "stop_loss_order", "close_trade", "close_ignored", "resting_refused")]


#: The CLOSE_SHORT_ONLY escalation bound (engine_parts.EXIT_ESCALATE_S): the 10:05:00 stop of the
#: -0.105/minute path is handed over whole at 10:07:00 when it has not taken effect by then.
STOP_AT, BOUND_AT = "10:05:00", "10:07:00"


@pytest.mark.parametrize("step_s,resting_fill,end,partial_at", [
    (60, "cross", "11:00", "10:05:00"), (1, "next_tick", "10:09", "10:05:01")])
def test_close_short_only_stop_buy_back_that_fills_leaves_the_wings_untouched(step_s, resting_fill, end, partial_at):
    """(a) The usual case: the stop's buy-back fills (at once, or on the next 1 s tick) and the
    wings ride to settlement; the escalation bound passes without any full close."""
    assert EXIT_ESCALATE_S == 120
    result, legs, _ = run("ic", lambda k: -0.105 * k, CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200, step_s=step_s,
                          end=end, harness={"resting_fill": resting_fill})
    (trade,) = result.trades
    placed = _assert_shorts_only(result, legs)
    assert [e["time"] for e in placed] == [STOP_AT]
    (partial,) = result.kinds("partial_close")
    assert partial["time"] == partial_at and {d for d, *_ in partial["remaining"]} == {"long"}
    assert _closes(result) == [] and _escalated(result) == [] and result.logs("exit_retry") == []
    assert trade.exit_reason == "settlement" and _after_exit(result, trade) == []


@pytest.mark.parametrize("step_s,resting_fill", [(60, "never"), (1, "never"), (60, "next_tick")])
def test_close_short_only_buy_back_that_never_fills_is_escalated_at_the_bound(step_s, resting_fill):
    """(b) G5 follow-up. The platform cannot re-price or cancel a resting buy-back, so one the
    market runs away from let the position ride to settlement (the fidelity review's crash day:
    -43.35 against -5.8). A get-me-out still holding a short EXIT_ESCALATE_S after its first
    request is handed to the platform whole: ctx.close_trade(trade, "stop_loss_escalated") at
    10:07:00, not a tick before, which cancels the buy-back and closes the wings with the shorts.
    (60 s ticks with next_tick fills: the mark has passed the 10:05 limit by every later tick.)"""
    result, legs, _ = run("ic", lambda k: -0.105 * k, CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200, step_s=step_s,
                          end="10:09", harness={"resting_fill": resting_fill})
    (trade,) = result.trades
    placed = _assert_shorts_only(result, legs, before=BOUND_AT)
    assert [e["time"] for e in placed] == [STOP_AT]
    assert [e["time"] for e in result.logs("exit")] == [STOP_AT] and result.logs("exit_retry") == []
    assert _closes(result) == [(BOUND_AT, "stop_loss_escalated")]
    assert _escalated(result) == [(BOUND_AT, "stop_loss")]
    cancelled = [(e["time"], e["order_kind"]) for e in result.kinds("cancelled") if e["by"] == "close_trade"]
    assert cancelled == [(BOUND_AT, "take_profit")]
    assert (trade.exit_at, trade.exit_reason) == (BOUND_AT, "stop_loss_escalated")
    assert result.kinds("partial_close") == [] and len(trade.legs) == 4  # every leg closed together
    assert _after_exit(result, trade) == []


def _sec_of(text: str) -> int:
    h, m, s = (int(x) for x in (text + ":00")[:8].split(":"))
    return h * 3600 + m * 60 + s


@pytest.mark.parametrize("back,escalated", [("10:06:59", False), ("10:07:00", False), ("10:07:01", True)])
def test_close_short_only_bound_is_exact_to_the_second(back, escalated):
    """Both sides of the bound (1 s ticks): the stop trips at 10:05:00, the mark runs away from
    the buy-back's limit at once and comes back to it at `back`. Resting orders fill before
    on_tick runs, so a fill on the 10:07:00 tick itself still keeps the wings; a second later the
    position has already been handed over whole."""
    since = _sec_of(back) - _sec_of("09:45:00")

    def path(k):  # profit fraction by the second since the entry
        s = round(k * 60)
        return 0.0 if s < 1200 else -2.1 if s == 1200 else -3.0 if s < since else -2.0

    result, legs, _ = run("pcs", path, stepped=False, CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200, step_s=1,
                          end="10:08")
    (trade,) = result.trades
    placed = _assert_shorts_only(result, legs, before=BOUND_AT)
    assert [e["time"] for e in placed] == [STOP_AT]
    if escalated:
        assert _closes(result) == [(BOUND_AT, "stop_loss_escalated")] and result.kinds("partial_close") == []
        assert (trade.exit_at, trade.exit_reason) == (BOUND_AT, "stop_loss_escalated")
    else:
        assert _closes(result) == [] and _escalated(result) == []
        (partial,) = result.kinds("partial_close")
        assert partial["time"] == back and trade.exit_reason == "settlement"


@pytest.mark.parametrize("structure", ["pcs", "ic"])
def test_close_short_only_buy_back_that_ends_unfilled_is_placed_again_at_the_current_ask(structure):
    """A cancelled buy-back is placed again (both shorts of an ic in one order again),
    on the tick of the unfilled callback (early re-arm), at the ask of that moment,
    and nothing is escalated before the bound (the sessions end at 10:07)."""
    result, legs, _ = run(structure, lambda k: -0.105 * k, CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200, step_s=1,
                          end="10:07", harness={"resting_fill": "never", "cancel_resting_at": ["10:05:30"]})
    placed = _assert_shorts_only(result, legs)
    assert [e["time"] for e in placed] == ["10:05:00", "10:05:30"]
    assert [e["time"] for e in result.logs("exit_retry")] == ["10:05:30"]
    assert _filled(result)[1] == "settlement"
    # a minute later the mark has run away: the new buy-back is at the higher current ask
    result, legs, _ = run(structure, lambda k: -0.105 * k, CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200, step_s=1,
                          end="10:07", harness={"resting_fill": "never", "cancel_resting_at": ["10:06:30"]})
    placed = _assert_shorts_only(result, legs)
    assert [e["time"] for e in placed] == ["10:05:00", "10:06:30"]
    assert placed[1]["price"] > placed[0]["price"]
    # without the unfilled callback the clock retry places it EXIT_RETRY_S after the first
    result, legs, _ = run(structure, lambda k: -0.105 * k, CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200, step_s=1,
                          end="10:07", harness={"resting_fill": "never", "cancel_resting_at": ["10:05:30"],
                                                "deliver_fill_callbacks": False})
    placed = _assert_shorts_only(result, legs)
    assert [e["time"] for e in placed] == ["10:05:00", "10:06:00"]


@pytest.mark.parametrize("status", ["cancelled", "rejected"])
@pytest.mark.parametrize("structure", ["pcs", "ic"])
def test_close_short_only_re_placing_keeps_the_buy_back_alive_but_not_past_the_bound(structure, status):
    """(c) A buy-back that comes back unfilled (cancelled or rejected) is placed again at once at
    the ask of that moment. Re-placing keeps it alive within the bound but does not move the
    bound: still unfilled, the stop is handed over whole EXIT_ESCALATE_S after its first request,
    even one second after a fresh re-placement."""
    for cancel_at in ("10:06:30", "10:06:59"):
        result, legs, _ = run(structure, lambda k: -0.105 * k, CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200, step_s=1,
                              end="10:08", harness={"resting_fill": "never", "cancel_resting_at": [cancel_at],
                                                    "unfilled_status": status})
        placed = _assert_shorts_only(result, legs, before=BOUND_AT)
        assert [e["time"] for e in placed] == [STOP_AT, cancel_at]
        assert placed[1]["price"] > placed[0]["price"]  # the mark ran away: placed at the new ask
        assert [e["time"] for e in result.logs("exit_retry")] == [cancel_at]
        assert _closes(result) == [(BOUND_AT, "stop_loss_escalated")]
        assert [e["time"] for e in result.kinds("take_profit_order")] == [STOP_AT, cancel_at]


def test_close_short_only_re_placed_buy_back_that_fills_leaves_the_wings_open():
    result, legs, _ = run("ic", lambda k: -0.105 * k if k <= 20 else -2.1, CLOSE_SHORT_ONLY=True,
                          STOP_LOSS_PCT=200, step_s=1, end="10:08", harness={"cancel_resting_at": ["10:05:01"]})
    placed = _assert_shorts_only(result, legs)
    assert [e["time"] for e in placed] == ["10:05:00", "10:05:01"]
    (partial,) = result.kinds("partial_close")
    assert partial["time"] == "10:05:02" and {d for d, *_ in partial["remaining"]} == {"long"}
    assert _filled(result)[1] == "settlement" and _escalated(result) == []


def test_close_short_only_duplicated_unfilled_callbacks_place_one_buy_back():
    """on_order_filled can be delivered twice: one re-placement per unfilled outcome, and one
    escalation at the bound (the duplicated callbacks for the buy-back that ctx.close_trade
    cancels bring no buy-back back)."""
    result, legs, _ = run("ic", lambda k: -0.105 * k, CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200, step_s=1,
                          end="10:09", harness={"resting_fill": "never", "cancel_resting_at": ["10:05:30", "10:06:45"],
                                                "duplicate_callbacks": True, "cancel_callbacks": True})
    placed = _assert_shorts_only(result, legs, before=BOUND_AT)
    assert [e["time"] for e in placed] == ["10:05:00", "10:05:30", "10:06:45"]
    assert [e["time"] for e in result.logs("exit_retry")] == ["10:05:30", "10:06:45"]
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["10:05:00", "10:05:30", "10:06:45"]
    assert _closes(result) == [(BOUND_AT, "stop_loss_escalated")]
    assert _after_exit(result, result.trades[0]) == []


def test_close_short_only_buy_back_without_a_quote_is_tried_on_the_next_tick():
    """No chain when the stop would fire: the position cannot be priced, so the stop is decided on the
    first tick with quotes and its buy-back goes out then; the ticks in between log nothing. A time
    exit needs no price: requested without quotes, its buy-back goes out at the first tick with quotes."""
    code = _code("pcs", CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200)
    legs = _legs(code, "pcs")
    chain = ScriptedChain(mids=_mids("pcs", legs, lambda k: -0.105 * k), t0="09:45")
    result = Harness(code, chain=chain, resting_fill="never").run(
        [session(DAY, SPX, step_s=1, start="09:44", end="10:07", no_chain=["10:05:00", "10:05:01", "10:05:02"])])
    assert result.errors == []
    placed = _assert_shorts_only(result, legs)
    assert [e["time"] for e in placed] == ["10:05:03"]
    assert [e["time"] for e in result.logs("exit")] == ["10:05:03"] and result.logs("exit_retry") == []
    code = _code("pcs", CLOSE_SHORT_ONLY=True, TIME_STOP_MINUTES=20)
    chain = ScriptedChain(mids=_mids("pcs", legs, lambda k: 0.0), t0="09:45")
    result = Harness(code, chain=chain, resting_fill="never").run(
        [session(DAY, SPX, step_s=1, start="09:44", end="10:07", no_chain=["10:05:00", "10:05:01", "10:05:02"])])
    assert result.errors == []
    placed = _assert_shorts_only(result, legs)
    assert [e["time"] for e in placed] == ["10:05:03"]
    assert [e["time"] for e in result.logs("exit")] == ["10:05:00"] and result.logs("exit_retry") == []


def test_close_short_only_buy_back_that_can_never_be_priced_is_escalated_at_the_bound():
    """No quotes from the time stop on (a time exit needs no price): the buy-back is never placed
    (tried silently every tick) and the bound still applies, counted from the request: the platform
    gets the whole trade. A price exit cannot be decided without quotes at all."""
    code = _code("pcs", CLOSE_SHORT_ONLY=True, TIME_STOP_MINUTES=20)
    legs = _legs(code, "pcs")
    chain = ScriptedChain(mids=_mids("pcs", legs, lambda k: 0.0), t0="09:45")
    dark = ["10:%02d:%02d" % divmod(s, 60) for s in range(5 * 60, 9 * 60)]
    result = Harness(code, chain=chain).run([session(DAY, SPX, step_s=1, start="09:44", end="10:09", no_chain=dark)])
    assert result.errors == []
    assert result.kinds("take_profit_order") == []
    assert [e["time"] for e in result.logs("exit")] == [STOP_AT] and result.logs("exit_retry") == []
    assert _closes(result) == [(BOUND_AT, "time_stop_escalated")]
    code = _code("pcs", CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200)
    chain = ScriptedChain(mids=_mids("pcs", legs, lambda k: -0.105 * k), t0="09:45")
    result = Harness(code, chain=chain).run([session(DAY, SPX, step_s=1, start="09:44", end="10:09", no_chain=dark)])
    assert result.errors == [] and result.logs("exit") == [] and _closes(result) == []


#: Get-me-outs (CSO_LOSS_EXITS) and profit exits (CSO_PROFIT_EXITS) under CLOSE_SHORT_ONLY with a
#: buy-back that never fills: (exits, path, deltas, first request, reason).
_EVERY_CSO_EXIT = [
    (dict(PROFIT_TARGET_PCT=50), lambda k: 0.052 * k, None, "09:55:00", "profit_target"),
    (dict(EXIT_TIME="10:30", ENTRY_TIME_END="10:30"), lambda k: 0.0, None, "10:30:00", "exit_time"),
    (dict(TIME_STOP_MINUTES=30), lambda k: 0.0, None, "10:15:00", "time_stop"),
    (dict(SHORT_DELTA_STOP=0.40, STOP_LOSS_PCT=200), lambda k: 0.0, _short_delta_ramp("pcs", 0.20), "09:57:00",
     "short_delta_stop"),
    (dict(EXIT_METHOD="trailing_profit", ARM_PCT=25, TRAIL_PCT=10), rise_then_fall, None, "09:54:00",
     "trailing_profit"),
    (dict(EXIT_METHOD="trailing_stop", TRAIL_PCT=10), rise_then_fall, None, "09:54:00", "trailing_stop"),
    (dict(STOP_LOSS_PCT=200), lambda k: -0.105 * k, None, "10:05:00", "stop_loss"),
    (dict(EXIT_METHOD="graduated_sl", GRADUATED_SL="(390,-100)"), lambda k: -0.105 * k, None, "09:55:00",
     "graduated_stop"),
    (dict(EXIT_METHOD="graduated_tp", GRADUATED_TP="(390,50)"), lambda k: 0.052 * k, None, "09:55:00",
     "graduated_tp"),
    (dict(PREMIUM_STOP=1.0), lambda k: 0.052 * k, None, "09:55:00", "premium_target"),
]


@pytest.mark.parametrize("exits,path,deltas,first,reason", _EVERY_CSO_EXIT, ids=[x[4] for x in _EVERY_CSO_EXIT])
def test_close_short_only_every_exit_buys_back_the_shorts_first_and_only_get_me_outs_escalate(
        exits, path, deltas, first, reason):
    """Every exit under CSO first buys back the shorts only. With a buy-back that never fills, a
    get-me-out (CSO_LOSS_EXITS) is handed over whole EXIT_ESCALATE_S later; a profit exit
    (CSO_PROFIT_EXITS) waits for its limit (no loss exit here could be breached unseen)."""
    assert reason in CSO_LOSS_EXITS + CSO_PROFIT_EXITS
    result, legs, _ = run("pcs", path, deltas=deltas, CLOSE_SHORT_ONLY=True, end="12:00",
                          harness={"resting_fill": "never"}, **exits)
    (trade,) = result.trades
    at = "%02d:%02d:00" % divmod(_sec_of(first) // 60 + EXIT_ESCALATE_S // 60, 60)
    placed = _assert_shorts_only(result, legs, before=at if reason in CSO_LOSS_EXITS else "24:00:00")
    assert [e["time"] for e in result.kinds("take_profit_order")] == [first]
    assert [(e["time"], e["fields"]["reason"]) for e in result.logs("exit")] == [(first, reason)]
    if reason in CSO_LOSS_EXITS:
        assert _closes(result) == [(at, reason + "_escalated")] and _escalated(result) == [(at, reason)]
        assert (trade.exit_at, trade.exit_reason) == (at, reason + "_escalated")
    else:
        assert _closes(result) == [] and _escalated(result) == []
        assert trade.exit_reason == "settlement"


def _up_then_away(k):
    """Profit 0.052/minute up to the 50 % target at minute 10 (09:55), then -100 % at once (the
    target's buy-back is passed by the market) and -210 % from minute 40 (10:25)."""
    return 0.052 * k if k <= 10 else -1.0 if k < 40 else -2.1


def test_close_short_only_stop_breached_over_a_stale_profit_buy_back_is_escalated_at_once():
    """(d) A profit buy-back has no deadline, so the get-me-outs keep being evaluated while it
    rests. The 09:55 target buy-back is passed by the market at once and rests stale (it cannot
    be re-priced): no escalation for half an hour, then the stop is breached at 10:25 and the
    position is handed over whole on that tick, not after another bound."""
    result, legs, _ = run("pcs", _up_then_away, CLOSE_SHORT_ONLY=True, PROFIT_TARGET_PCT=50, STOP_LOSS_PCT=200)
    (trade,) = result.trades
    placed = _assert_shorts_only(result, legs, before="10:25:00")
    assert [e["time"] for e in placed] == ["09:55:00"]
    assert [e["time"] for e in result.logs("exit")] == ["09:55:00"] and result.logs("exit_retry") == []
    assert _closes(result) == [("10:25:00", "stop_loss_escalated")]
    assert _escalated(result) == [("10:25:00", "stop_loss")]
    assert (trade.exit_at, trade.exit_reason) == ("10:25:00", "stop_loss_escalated")
    assert _after_exit(result, trade) == []


def test_close_short_only_stale_profit_buy_back_waits_when_no_get_me_out_is_set():
    """(d) The other side of the rule: with nothing that could be breached unseen (no loss exit
    configured), the stale profit buy-back keeps resting and the position settles as it would
    with no exit at all; the wings are never sold."""
    result, legs, _ = run("pcs", _up_then_away, CLOSE_SHORT_ONLY=True, PROFIT_TARGET_PCT=50)
    placed = _assert_shorts_only(result, legs)
    assert [e["time"] for e in placed] == ["09:55:00"]
    assert _closes(result) == [] and _escalated(result) == [] and _filled(result)[1] == "settlement"


def test_close_short_only_exit_time_over_a_stale_profit_buy_back_is_escalated():
    """(d) A timed exit is a get-me-out too: EXIT_TIME passing while the profit buy-back rests
    stale hands the position over at that minute."""
    result, legs, _ = run("pcs", _up_then_away, CLOSE_SHORT_ONLY=True, PROFIT_TARGET_PCT=50, EXIT_TIME="10:15",
                          ENTRY_TIME_END="10:15")
    placed = _assert_shorts_only(result, legs, before="10:15:00")
    assert [e["time"] for e in placed] == ["09:55:00"]
    assert _closes(result) == [("10:15:00", "exit_time_escalated")]


def test_close_short_only_stop_after_a_profit_buy_back_ended_unfilled_buys_back_the_shorts():
    """(d) When the profit buy-back ended unfilled (cancelled on the stop's tick) nothing works:
    the stop becomes the exit with its own shorts-only buy-back at the current ask and its own
    bound, which here fills on the next tick and leaves the wings."""
    result, legs, _ = run("pcs", _up_then_away, CLOSE_SHORT_ONLY=True, PROFIT_TARGET_PCT=50, STOP_LOSS_PCT=200,
                          harness={"cancel_resting_at": ["10:25"]})
    placed = _assert_shorts_only(result, legs)
    assert [e["time"] for e in placed] == ["09:55:00", "10:25:00"]
    assert placed[1]["price"] > placed[0]["price"]
    assert [(e["time"], e["fields"]["reason"]) for e in result.logs("exit")] == [
        ("09:55:00", "profit_target"), ("10:25:00", "stop_loss")]
    (partial,) = result.kinds("partial_close")
    assert partial["time"] == "10:26:00" and _closes(result) == [] and _filled(result)[1] == "settlement"
    # never filling, that buy-back is escalated EXIT_ESCALATE_S after the stop's request
    result, legs, _ = run("pcs", _up_then_away, CLOSE_SHORT_ONLY=True, PROFIT_TARGET_PCT=50, STOP_LOSS_PCT=200,
                          harness={"cancel_resting_at": ["10:25"], "resting_fill": "never"})
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["09:55:00", "10:25:00"]
    assert _closes(result) == [("10:27:00", "stop_loss_escalated")]


def test_close_short_only_get_me_out_wins_a_tick_a_profit_exit_trips_on_too():
    """The target and the time stop both trip at 09:55: the exit is the time stop (a get-me-out),
    so a buy-back that never fills is escalated two minutes later."""
    result, legs, _ = run("pcs", lambda k: 0.052 * k, CLOSE_SHORT_ONLY=True, PROFIT_TARGET_PCT=50,
                          TIME_STOP_MINUTES=10, harness={"resting_fill": "never"})
    assert [(e["time"], e["fields"]["reason"]) for e in result.logs("exit")] == [("09:55:00", "time_stop")]
    assert _closes(result) == [("09:57:00", "time_stop_escalated")]


@pytest.mark.parametrize("harness,closed_at,closes", [
    ({"duplicate_callbacks": True, "cancel_callbacks": True}, BOUND_AT, [BOUND_AT]),
    # the trade stays "open" while the close is pending: _manage runs on, and must not close twice
    ({"closing_status": "open", "close_delay_ticks": 5, "cancel_callbacks": True, "duplicate_callbacks": True},
     "10:07:05", [BOUND_AT]),
    # the full close comes back unfilled: requested again EXIT_RETRY_S later, never a buy-back again
    ({"close_failures": 1, "duplicate_callbacks": True, "cancel_callbacks": True}, "10:08:00", [BOUND_AT, "10:08:00"]),
])
def test_close_short_only_escalation_is_one_close_and_idempotent(harness, closed_at, closes):
    """(e) No double close, no order after the trade is closed, and repeated callbacks (the
    cancelled buy-back, a failed close) change nothing."""
    result, legs, _ = run("ic", lambda k: -0.105 * k, CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200, step_s=1,
                          end="10:09", harness={"resting_fill": "never", **harness})
    (trade,) = result.trades
    assert [e["time"] for e in result.kinds("take_profit_order")] == [STOP_AT]
    assert _closes(result) == [(t, "stop_loss_escalated") for t in closes]
    assert _escalated(result) == [(BOUND_AT, "stop_loss")]
    assert [e["time"] for e in result.logs("exit_retry")] == closes[1:]
    assert result.kinds("close_ignored") == [] and result.kinds("resting_refused") == []
    assert (trade.exit_at, trade.exit_reason) == (closed_at, "stop_loss_escalated")
    assert _after_exit(result, trade) == []


# --- the end of the session (rework: a get-me-out requested in the last EXIT_ESCALATE_S of the
# session never reached its deadline, so its stale buy-back rode to settlement) ---------------


def _late(structure, path, *, start="15:40", close="16:00", end=None, entry_end=None, harness=None, **params):
    """One session of 1 s ticks from a minute before ``start`` (the entry) to ``end`` (by default
    the session ``close``); the profit fraction follows ``path`` of the exact minutes since the
    entry. Returns ``(result, legs)``."""
    h, m = (int(x) for x in start.split(":"))
    entry_end = entry_end or "%02d:%02d" % divmod(h * 60 + m + 10, 60)
    code = _code(structure, start=start, ENTRY_TIME_END=entry_end, **params)
    mtc = (_sec_of(close) - _sec_of(start)) // 60
    probe = Harness(code).probe_builder("build_" + structure, spx=SPX, minutes_to_close=mtc)
    assert not probe.returned_none and probe.problems == [], probe
    legs = probe.legs
    chain = ScriptedChain(mids=_mids(structure, legs, path, stepped=False), t0=start)
    first = "%02d:%02d" % divmod(h * 60 + m - 1, 60)
    s = session(DAY, SPX, step_s=1, start=first, end=end, close=close)
    result = Harness(code, chain=chain, **({"resting_fill": "never"} | (harness or {}))).run([s])
    assert result.errors == [], result.errors[:3]
    return result, legs


def _at(minutes: float):
    """A path: flat until ``minutes`` after the entry, then -300 % (far past any buy-back's limit)."""
    return lambda k: 0.0 if k < minutes - 1e-9 else -3.0


#: EXIT_TIME near the close: (EXIT_TIME, buy-back placed, handed over whole). The deadline is
#: EXIT_ESCALATE_S after the request but never later than 15:59:00 (ESCALATE_BEFORE_CLOSE_S
#: before the 16:00 close); from 15:59:00 on there is no time for a buy-back.
_EXIT_TIME_NEAR_THE_CLOSE = [
    ("15:55", "15:55:00", "15:57:00"),
    ("15:56", "15:56:00", "15:58:00"),
    ("15:57", "15:57:00", "15:59:00"),
    ("15:58", "15:58:00", "15:59:00"),
    ("15:59", None, "15:59:00"),
]


@pytest.mark.parametrize("exit_time,placed_at,closed_at", _EXIT_TIME_NEAR_THE_CLOSE,
                         ids=[x[0] for x in _EXIT_TIME_NEAR_THE_CLOSE])
def test_close_short_only_exit_time_near_the_close_is_escalated_before_the_bell(exit_time, placed_at, closed_at):
    """EXIT_TIME 15:58 / 15:59 (the catalog allows up to 15:59) placed a buy-back that, never
    filling, settled. Now: up to 15:57 the bound is the usual +120 s; 15:58 is handed over at
    15:59:00 (+60 s); 15:59 is a full close at once. Never before the rule allows: the close list
    is exactly one close at that second."""
    assert EXIT_ESCALATE_S == 120 and ESCALATE_BEFORE_CLOSE_S == 60
    result, legs = _late("pcs", lambda k: 0.0, CLOSE_SHORT_ONLY=True, EXIT_TIME=exit_time)
    (trade,) = result.trades
    placed = _assert_shorts_only(result, legs, before=closed_at)
    assert [e["time"] for e in placed] == ([placed_at] if placed_at else [])
    assert [e["time"] for e in result.logs("exit")] == ([placed_at] if placed_at else [])
    assert _closes(result) == [(closed_at, "exit_time_escalated")]
    assert _escalated(result) == [(closed_at, "exit_time")]
    assert (trade.exit_at, trade.exit_reason) == (closed_at, "exit_time_escalated")
    assert result.kinds("partial_close") == [] and _after_exit(result, trade) == []
    if placed_at:
        cancelled = [(e["time"], e["order_kind"]) for e in result.kinds("cancelled") if e["by"] == "close_trade"]
        assert cancelled == [(closed_at, "take_profit")]


#: A stop tripping near the close: (minutes after the 15:40 entry, buy-back placed, handed over).
_STOP_NEAR_THE_CLOSE = [
    (16 + 59 / 60, "15:56:59", "15:58:59"),   # +120 s, earlier than the 15:59:00 cap
    (17.0, "15:57:00", "15:59:00"),           # +120 s is the cap
    (17.5, "15:57:30", "15:59:00"),
    (18.5, "15:58:30", "15:59:00"),           # the fidelity review's case: settled before
    (18 + 59 / 60, "15:58:59", "15:59:00"),
    (19.0, None, "15:59:00"),                 # the last minute: at once
    (19.5, None, "15:59:30"),
    (19 + 59 / 60, None, "15:59:59"),         # the last tick
]


@pytest.mark.parametrize("minutes,placed_at,closed_at", _STOP_NEAR_THE_CLOSE,
                         ids=["stop_%02d:%02d:%02d" % (15, 40 + int(x[0] * 60) // 60, int(x[0] * 60) % 60)
                              for x in _STOP_NEAR_THE_CLOSE])
@pytest.mark.parametrize("structure", ["pcs", "ic"])
def test_close_short_only_stop_near_the_close_is_escalated_before_the_bell(structure, minutes, placed_at, closed_at):
    result, legs = _late(structure, _at(minutes), CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200)
    (trade,) = result.trades
    placed = _assert_shorts_only(result, legs, before=closed_at)
    assert [e["time"] for e in placed] == ([placed_at] if placed_at else [])
    assert _closes(result) == [(closed_at, "stop_loss_escalated")]
    assert _escalated(result) == [(closed_at, "stop_loss")]
    assert (trade.exit_at, trade.exit_reason) == (closed_at, "stop_loss_escalated")
    assert len(trade.legs) == len(legs) and _after_exit(result, trade) == []


@pytest.mark.parametrize("exits,path,placed_at,closed_at,reason", [
    (dict(TIME_STOP_MINUTES=18), lambda k: 0.0, "15:58:00", "15:59:00", "time_stop"),
    (dict(TIME_STOP_MINUTES=19), lambda k: 0.0, None, "15:59:00", "time_stop"),
    (dict(EXIT_METHOD="trailing_stop", TRAIL_PCT=10), lambda k: 0.0 if k < 1 else (0.3 if k < 18.5 else 0.1),
     "15:58:30", "15:59:00", "trailing_stop"),
    (dict(EXIT_METHOD="graduated_sl", GRADUATED_SL="(390,-100)"), lambda k: 0.0 if k < 19.5 else -1.1, None,
     "15:59:30", "graduated_stop"),
    (dict(STOP_LOSS_PCT=200, LATEST_STOP_TIME="15:58"), _at(18.5), "15:58:30", "15:59:00", "stop_loss"),
])
def test_close_short_only_every_get_me_out_is_bounded_by_the_close(exits, path, placed_at, closed_at, reason):
    """Every get-me-out kind, not only the stop and EXIT_TIME: one tripping from 15:57:00 on is
    handed over at 15:59:00, one tripping from 15:59:00 on at once (a stop window that closed
    meanwhile does not hold an escalation back: the exit was already requested)."""
    assert reason in CSO_LOSS_EXITS
    result, legs = _late("pcs", path, CLOSE_SHORT_ONLY=True, **exits)
    (trade,) = result.trades
    placed = _assert_shorts_only(result, legs, before=closed_at)
    assert [e["time"] for e in placed] == ([placed_at] if placed_at else [])
    assert _closes(result) == [(closed_at, reason + "_escalated")] and _escalated(result) == [(closed_at, reason)]
    assert (trade.exit_at, trade.exit_reason) == (closed_at, reason + "_escalated")


@pytest.mark.parametrize("exits,path,placed_at,filled_at", [
    (dict(EXIT_TIME="15:58"), lambda k: 0.0, "15:58:00", "15:58:01"),
    (dict(STOP_LOSS_PCT=200), lambda k: 0.0 if k < 18.5 else -2.1, "15:58:30", "15:58:31"),
    (dict(STOP_LOSS_PCT=200), lambda k: 0.0 if k < 18.95 else -2.1, "15:58:57", "15:58:58"),
])
def test_close_short_only_buy_back_that_fills_before_the_last_minute_keeps_the_wings(exits, path, placed_at,
                                                                                       filled_at):
    """(a) near the close: a buy-back that fills before 15:59:00 is the exit; nothing escalates."""
    result, legs = _late("ic", path, CLOSE_SHORT_ONLY=True, harness={"resting_fill": "next_tick"}, **exits)
    (trade,) = result.trades
    placed = _assert_shorts_only(result, legs)
    assert [e["time"] for e in placed] == [placed_at]
    (partial,) = result.kinds("partial_close")
    assert partial["time"] == filled_at and {d for d, *_ in partial["remaining"]} == {"long"}
    assert _closes(result) == [] and _escalated(result) == [] and trade.exit_reason == "settlement"


@pytest.mark.parametrize("minutes,placed_at,closed_at", [
    (16.0, "12:56:00", "12:58:00"),
    (17.0, "12:57:00", "12:59:00"),
    (18.5, "12:58:30", "12:59:00"),
    (19 + 10 / 60, None, "12:59:10"),
])
def test_close_short_only_half_day_bounds_the_deadline_by_its_own_close(minutes, placed_at, closed_at):
    """The bound comes from ctx.session_close(), not a 16:00 clock: on a 13:00 half-day a stop at
    12:58:30 is handed over at 12:59:00, and one in the last minute at once."""
    result, legs = _late("pcs", _at(minutes), start="12:40", close="13:00", CLOSE_SHORT_ONLY=True,
                         STOP_LOSS_PCT=200)
    (trade,) = result.trades
    placed = _assert_shorts_only(result, legs, before=closed_at)
    assert [e["time"] for e in placed] == ([placed_at] if placed_at else [])
    assert _closes(result) == [(closed_at, "stop_loss_escalated")]
    assert (trade.exit_at, trade.exit_reason) == (closed_at, "stop_loss_escalated")


def test_close_short_only_same_stop_on_a_full_day_keeps_its_whole_bound():
    """The other side of the half-day case: the 12:58:30 stop on a 16:00 day escalates at
    13:00:30 (+120 s), not at 12:59:00."""
    result, legs = _late("pcs", _at(18.5), start="12:40", end="13:02", CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200)
    placed = _assert_shorts_only(result, legs, before="13:00:30")
    assert [e["time"] for e in placed] == ["12:58:30"]
    assert _closes(result) == [("13:00:30", "stop_loss_escalated")]


def test_close_short_only_stale_profit_buy_back_in_the_last_minute():
    """(d) at the close. A profit buy-back has no deadline, also in the last minute: with no
    get-me-out set, the stale 15:58:30 target buy-back rests to settlement. With a stop set, the
    stop breached at 15:59:30 over that stale buy-back is a full close on that tick."""
    up_then_away = lambda k: 0.6 if 18.5 <= k < 18.6 else (-3.0 if k >= 19.5 else 0.0)  # noqa: E731
    result, legs = _late("pcs", up_then_away, CLOSE_SHORT_ONLY=True, PROFIT_TARGET_PCT=50)
    (trade,) = result.trades
    placed = _assert_shorts_only(result, legs)
    assert [e["time"] for e in placed] == ["15:58:30"]
    assert _closes(result) == [] and _escalated(result) == [] and trade.exit_reason == "settlement"
    result, legs = _late("pcs", up_then_away, CLOSE_SHORT_ONLY=True, PROFIT_TARGET_PCT=50, STOP_LOSS_PCT=200)
    (trade,) = result.trades
    placed = _assert_shorts_only(result, legs, before="15:59:30")
    assert [e["time"] for e in placed] == ["15:58:30"]
    assert [(e["time"], e["fields"]["reason"]) for e in result.logs("exit")] == [("15:58:30", "profit_target")]
    assert _closes(result) == [("15:59:30", "stop_loss_escalated")]
    assert (trade.exit_at, trade.exit_reason) == ("15:59:30", "stop_loss_escalated")
    # the profit buy-back ended unfilled before the stop: still no time for a new buy-back
    result, legs = _late("pcs", up_then_away, CLOSE_SHORT_ONLY=True, PROFIT_TARGET_PCT=50, STOP_LOSS_PCT=200,
                         harness={"cancel_resting_at": ["15:59:20"], "deliver_fill_callbacks": False})
    placed = _assert_shorts_only(result, legs, before="15:59:30")
    assert [e["time"] for e in placed] == ["15:58:30"]
    assert _closes(result) == [("15:59:30", "stop_loss_escalated")]


@pytest.mark.parametrize("kind", ["string", "none"])
def test_close_short_only_last_minute_without_a_session_close_time(kind):
    """ctx.session_close() is undocumented beyond "16:00": should it be no Time (a string, None)
    the code reads ctx.minutes_to_close() <= 1 instead, never an error. Rounded down (the
    harness) that is late from 15:58:01, up to 59 s sooner than with the Time, never later; far
    from the close nothing changes."""
    harness = {"session_close_type": kind}
    result, legs = _late("pcs", _at(19.5), CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200, harness=harness)
    assert result.kinds("take_profit_order") == [] and _closes(result) == [("15:59:30", "stop_loss_escalated")]
    result, legs = _late("pcs", lambda k: 0.0, CLOSE_SHORT_ONLY=True, EXIT_TIME="15:58", harness=harness)
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["15:58:00"]
    assert _closes(result) == [("15:58:01", "exit_time_escalated")]
    result, legs = _late("pcs", _at(16.0), CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200, harness=harness)
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["15:56:00"]
    assert _closes(result) == [("15:58:00", "stop_loss_escalated")]  # +120 s, before 15:58:01
    result, legs, _ = run("pcs", lambda k: -0.105 * k, CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200, step_s=1,
                          end="10:09", harness={"resting_fill": "never", **harness})
    assert [e["time"] for e in result.kinds("take_profit_order")] == [STOP_AT]
    assert _closes(result) == [(BOUND_AT, "stop_loss_escalated")]


@pytest.mark.parametrize("harness,closed_at,closes", [
    ({"duplicate_callbacks": True, "cancel_callbacks": True}, "15:59:00", ["15:59:00"]),
    ({"closing_status": "open", "close_delay_ticks": 5, "cancel_callbacks": True, "duplicate_callbacks": True},
     "15:59:05", ["15:59:00"]),
    ({"cancel_resting_at": ["15:58:40", "15:58:50"], "duplicate_callbacks": True, "cancel_callbacks": True},
     "15:59:00", ["15:59:00"]),
])
def test_close_short_only_escalation_at_the_close_is_one_close_and_idempotent(harness, closed_at, closes):
    """(e) at the close: one close at 15:59:00 whatever the callbacks (a pending close, duplicated
    cancels of the buy-back, re-placements just before the cap), nothing after the trade ended."""
    result, legs = _late("ic", _at(18.5), CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=200, harness=harness)
    (trade,) = result.trades
    _assert_shorts_only(result, legs, before="15:59:00")
    assert _closes(result) == [(t, "stop_loss_escalated") for t in closes]
    assert _escalated(result) == [("15:59:00", "stop_loss")]
    assert result.kinds("close_ignored") == [] and result.kinds("resting_refused") == []
    assert (trade.exit_at, trade.exit_reason) == (closed_at, "stop_loss_escalated")
    assert _after_exit(result, trade) == []


def test_close_short_only_sell_abandoned_long_after_a_re_placed_buy_back_fills():
    result, legs, _ = run("pcs", lambda k: -0.105 * k if k <= 20 else -2.1, CLOSE_SHORT_ONLY=True,
                          SELL_ABANDONED_LONG=True, STOP_LOSS_PCT=200, step_s=1, end="10:08",
                          harness={"cancel_resting_at": ["10:05:01"]})
    placed, closes = _orders(result, 1)
    assert closes == [] and result.kinds("resting_refused") == []
    assert [e["time"] for e in placed] == ["10:05:00", "10:05:01", "10:05:02"]
    wings = placed[2]
    assert wings["price"] == 0.05 and {a for a, *_ in wings["legs"]} == {"sell"}
    assert sorted((t, s) for a, t, s, _ in wings["legs"]) == sorted((t, s) for a, t, s, _ in legs if a == "buy")
    assert _filled(result) == ("10:05:03", "take_profit")


def test_non_close_short_only_exit_code_closes_at_the_natural_price():
    """(f) Every canonical / sample definition without CLOSE_SHORT_ONLY latches an exit and closes the
    whole position with one limit at the natural price (ctx.close_trade when it has none), and hands a
    limit still open a minute after the request, or reported unfilled sooner, to ctx.close_trade
    ("_escalated"), as the generator's text says; the session close is read only by ``_late`` (the
    last minute: a limit still open is escalated, an exit decided then is ctx.close_trade at once). A
    definition without monitored exits has none of it."""
    import json
    from pathlib import Path

    latch = ('    ex = ctx.state["exiting"].get(label)\n    if ex != None:\n'
             '        if _sec(ctx) - ex[0] >= 60 or (ex[2] and _late(ctx)):\n            _exit(ctx, trade, ex[1])\n'
             '        return\n')
    helper = ('    k = trade.label\n'
              '    ok = False\n'
              '    if n == None:\n'
              '        if ctx.state["exiting"][k][2]:\n'
              '            ctx.log("exit_escalated", reason=why, trade=k)\n'
              '            why += "_escalated"\n'
              '        else:\n'
              '            ctx.log("exit_retry", reason=why, trade=k)\n'
              '    else:\n'
              '        ctx.log("exit", reason=why, trade=k)\n')
    close = ('    if not ok:\n        ctx.close_trade(trade, why)\n    ctx.state["exiting"][k] = [_sec(ctx), why, ok]\n')
    tail = '    if why != None:\n        _exit(ctx, trade, why, n)\n        return\n'
    unfilled = ('def _note_unfilled(ctx, order):\n'
                '    # An unfilled close re-arms its position (if the legs say which), all once nothing rests.\n'
                '    ctx.state["rearm"] = True\n')
    replace = ('        if ex != None and ex[2] == True and _holds(ctx, t, order.legs):\n'
               '            ctx.state["exiting"][t.label] = [_sec(ctx) - 60, ex[1], True]\n')
    from backend.engine_parts import late_helper
    from backend.signals.entry import ATM_IV_HELPER

    seen = 0
    root = Path(__file__).resolve().parents[1] / "samples"
    for path in sorted(root.glob("*.json")):
        for s in json.loads(path.read_text(encoding="utf-8"))["strategies"]:
            params = {k: (v["value"] if isinstance(v, dict) and "value" in v else v)
                      for k, v in s["parameters"].items()}
            # Some definitions embed bundled market data (daily SMA, IV rank, EMA crossover).
            code = generate_strategy_code(s["strategy_id"], {**params, "signal_type": s["signal_type"]})
            if "_close_shorts" in code:
                continue
            seen += 1
            assert unfilled in code
            # IV_SOURCE ATM_0DTE's helper reads the minutes to the close; of the exit code only _late.
            exits = code.replace(ATM_IV_HELPER, "", 1).replace(late_helper(), "", 1)
            assert "session_close" not in exits and "minutes_to_close" not in exits
            assert (late_helper() in code) == ("def _exit(" in code), s["strategy_id"]
            if "def _exit(" in code:
                assert latch in code and helper in code and tail in code, s["strategy_id"]
                assert close in code and replace in code and "def _natural(" in code, s["strategy_id"]
                debit = "(debit book" in code
                assert ('ok = ctx.take_profit_order(trade, n[1], p, %s)' % ('"credit"' if debit else '"debit"')
                        ) in code and "_working" not in code, s["strategy_id"]
            else:
                assert "_escalated" not in code and "_working" not in code and "take_profit_order" not in code
    assert seen >= 40


def test_close_short_only_has_no_effect_on_debit_structures():
    code = _code("put_debit_spread", CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=50)
    assert "_close_shorts" not in code
    assert validate_exit_method({"STRUCTURE": "put_debit_spread", "CLOSE_SHORT_ONLY": True}) == []
    warnings = definition_warnings({"signal_type": "time", "STRUCTURE": "put_debit_spread", "CLOSE_SHORT_ONLY": True})
    assert any("CLOSE_SHORT_ONLY has no effect" in w for w in warnings)
    result, _, _ = run("put_debit_spread", lambda k: -0.026 * k, CLOSE_SHORT_ONLY=True, STOP_LOSS_PCT=50)
    assert _exit(result) == ("10:05:00", "stop_loss")


def test_close_short_only_remainder_frees_the_next_slot():
    result, _, _ = run("pcs", lambda k: -0.105 * k if k <= 20 else -2.1, CLOSE_SHORT_ONLY=True,
                       STOP_LOSS_PCT=200, MAX_DAILY_TRADES=2, harness={"resting_fill": "cross"})
    assert [t.label for t in result.trades] == ["primary", "primary_2"]
    assert result.trades[1].opened_at == "10:06:00"


def test_close_short_only_description_states_every_escalation_rule():
    """Users see in the catalog text that a stale buy-back escalates to a full close: after
    EXIT_ESCALATE_S, by 1 minute before the close at the latest, at once in the last minute or over
    a stale profit buy-back; profit exits wait while the loss exits keep being checked."""
    text = ALL_PARAMS["CLOSE_SHORT_ONLY"]["description"]
    assert EXIT_ESCALATE_S == 120 and ESCALATE_BEFORE_CLOSE_S == 60
    for phrase in ("2 minutes after it was requested", "1 minute before the session close (15:59; 12:59 on a "
                   "half-day)", "is escalated to a full close of the whole position, wings included",
                   "exit_escalated", "_escalated", "last minute of the session", "is a full close at once",
                   "keeps waiting for its limit while every loss exit is still checked",
                   "a loss exit that trips while the profit buy-back rests escalates at once"):
        assert phrase in text, phrase


def test_close_short_only_and_sell_abandoned_long_are_off_unless_set():
    assert ALL_PARAMS["CLOSE_SHORT_ONLY"]["default"] is False
    assert validate_exit_method({"STRUCTURE": "pcs", "SELL_ABANDONED_LONG": True}) == []
    assert any("SELL_ABANDONED_LONG has no effect" in w
               for w in definition_warnings({"signal_type": "time", "STRUCTURE": "pcs", "SELL_ABANDONED_LONG": True}))


# ---------------------------------------------------------------------------
# Profit premium value (EXIT-13), off values (EXIT-17), order legs (EXIT-18)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("structure,value,path", [
    ("pcs", 0.40, lambda k: 0.085 * k),               # cost 0.47 at minute 9, 0.30 at minute 10
    ("put_debit_spread", 3.0, lambda k: 0.052 * k),   # value 2.94 at minute 9, 3.04 at minute 10
])
def test_premium_value_target_closes_at_the_premium(structure, value, path):
    result, _, _ = run(structure, path, PREMIUM_STOP=value)
    assert _exit(result) == ("09:55:00", "premium_target")


@pytest.mark.parametrize("structure,value", [("pcs", 3.0), ("put_debit_spread", 0.10)])
def test_premium_value_on_the_wrong_side_of_the_entry_never_fires(structure, value):
    """It used to close every debit book immediately (value 2.00 >= 0.10)."""
    result, _, _ = run(structure, lambda k: 0.0, PREMIUM_STOP=value)
    assert _exit(result)[1] == "settlement"


def test_premium_stop_is_labelled_as_what_it_does():
    definition = ALL_PARAMS["PREMIUM_STOP"]
    assert definition["label"] == "Profit Premium Value ($)" and definition["section"] == "Profit Target"


def test_zero_means_off_for_every_stop():
    """EXIT-17: SL 0 used to exit on the first managed tick."""
    result, _, code = run("pcs", lambda k: -0.105 * k, STOP_LOSS_PCT=0, PROFIT_TARGET_PCT=0, TIME_STOP_MINUTES=0,
                          SHORT_DELTA_STOP=0, PREMIUM_STOP=0)
    assert "close_trade" not in code
    assert _exit(result)[1] == "settlement"


def test_a_five_cent_credit_is_not_closed_at_breakeven():
    """A $0.05 credit held flat is never taken as a profit (no order rests at the $0.05 minimum)."""
    global PREMIUM
    saved = dict(PREMIUM)
    PREMIUM = {**PREMIUM, "pcs": 0.05}
    try:
        result, _, _ = run("pcs", lambda k: 0.0, PROFIT_TARGET_PCT=50, harness={"resting_fill": "market"})
    finally:
        PREMIUM = saved
    assert result.trades[0].fill_price == pytest.approx(0.05)
    assert result.kinds("take_profit_order") == [] and result.kinds("close_trade") == []
    assert _exit(result)[1] == "settlement"


def test_close_legs_are_spelled_out_where_they_are_built():
    """EXIT-18, revised 2026-12-24. The reference closes with bare "buy" / "sell" written inside the
    exit call, but ``_natural`` builds the closing legs outside it (they also price the decision),
    and Validate refused the bare form there (docs/platform_notes.md 5.4). So they are spelled out
    ("buy to close" / "sell to close"), and the platform and the harness read them as the verbs."""
    for params in ({"PROFIT_TARGET_PCT": 50}, {"CLOSE_SHORT_ONLY": True, "SELL_ABANDONED_LONG": True,
                                               "STOP_LOSS_PCT": 200}):
        code = _code("ic", **params)
        assert '"buy to close"' in code and '"sell to close"' in code
        assert '"buy" if s else "sell"' not in code and "to open" not in code
    # the resting closes that remain: the shorts' buy-back and the wings' sale (SELL_ABANDONED_LONG)
    result, _, _ = run("ic", lambda k: -0.105 * k, CLOSE_SHORT_ONLY=True, SELL_ABANDONED_LONG=True,
                       STOP_LOSS_PCT=200, harness={"resting_fill": "cross"})
    buy_back, wings = result.kinds("take_profit_order")
    assert sorted(a for a, *_ in buy_back["legs"]) == ["buy", "buy"]
    assert sorted(a for a, *_ in wings["legs"]) == ["sell", "sell"]


# ---------------------------------------------------------------------------
# Stop sensitivity
# ---------------------------------------------------------------------------


def test_stop_sensitivity_confirms_on_the_clock():
    path = lambda k: -0.105 * k  # noqa: E731
    result, _, _ = run("pcs", path, STOP_LOSS_PCT=200, STOP_SENSITIVITY="PATIENT")
    assert _exit(result) == ("10:06:00", "stop_loss")           # 60 s ticks: the next check
    result, _, _ = run("pcs", path, STOP_LOSS_PCT=200, STOP_SENSITIVITY="PATIENT", step_s=1, end="10:07")
    assert _exit(result) == ("10:05:30", "stop_loss")           # 4 checks = 30 s
    result, _, _ = run("pcs", path, STOP_LOSS_PCT=200, STOP_SENSITIVITY="SUPER_AGGRESSIVE", step_s=1, end="10:07")
    assert _exit(result) == ("10:05:00", "stop_loss")


def test_a_brief_breach_shorter_than_the_sensitivity_does_not_stop():
    spike = lambda k: -2.1 if 20 <= k < 20.25 else 0.0  # noqa: E731   15 s above the stop
    result, _, _ = run("pcs", spike, stepped=False, STOP_LOSS_PCT=200, STOP_SENSITIVITY="NEUTRAL", step_s=1,
                       end="10:07")
    assert _exit(result)[1] == "settlement"
    result, _, _ = run("pcs", spike, stepped=False, STOP_LOSS_PCT=200, step_s=1, end="10:07")
    assert _exit(result) == ("10:05:00", "stop_loss")
    assert normalise_param_value("STOP_SENSITIVITY", "Normal") == "NEUTRAL"
    assert normalise_param_value("STOP_SENSITIVITY", "super patient") == "SUPER_PATIENT"


# ---------------------------------------------------------------------------
# Order hygiene: one request per exit, unfilled exits, re-placed targets
# ---------------------------------------------------------------------------


def test_one_close_request_while_a_close_is_pending():
    """A pending close is never re-issued tick after tick (1 s ticks, status stays open): the limit that
    never fills rests alone for a minute, then one ctx.close_trade takes 30 ticks to fill."""
    result, _, _ = run("pcs", lambda k: -0.105 * k, STOP_LOSS_PCT=200, PROFIT_TARGET_PCT=50, step_s=1, end="10:07",
                       harness={"closing_status": "open", "close_delay_ticks": 30, "cancel_callbacks": True,
                                "resting_fill": "never"})
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["10:05:00"]
    assert [e["time"] for e in result.kinds("close_trade")] == ["10:06:00"]
    assert _exit(result) == ("10:05:00", "stop_loss")
    assert _filled(result) == ("10:06:30", "stop_loss_escalated")


@pytest.mark.parametrize("step_s", [60, 1])
def test_an_unfilled_close_is_requested_again_after_a_minute(step_s):
    """The limit never fills: escalated at 10:06; that close comes back unfilled and is requested
    again at 10:07, a minute later."""
    result, _, _ = run("pcs", lambda k: -0.105 * k, STOP_LOSS_PCT=200, PROFIT_TARGET_PCT=50, step_s=step_s,
                       end="10:08", harness={"close_failures": 1, "resting_fill": "never"})
    assert [e["time"] for e in result.kinds("close_unfilled")] == ["10:06:00"]
    assert [(e["time"], e["reason"]) for e in result.kinds("close_trade")] == [
        ("10:06:00", "stop_loss_escalated"), ("10:07:00", "stop_loss_escalated")]
    assert [(e["time"], e["event"]) for e in result.logs() if e["event"].startswith("exit")] == [
        ("10:05:00", "exit"), ("10:06:00", "exit_escalated"), ("10:07:00", "exit_retry")]
    assert _exit(result) == ("10:05:00", "stop_loss") and _filled(result) == ("10:07:00", "stop_loss_escalated")


def test_a_platform_cancel_cannot_take_the_profit_target_away():
    """The target is a check on every tick, not an order resting before it is reached that the platform
    could cancel: its limit goes out on the tick the target is reached."""
    result, _, _ = run("pcs", lambda k: 0.026 * k, PROFIT_TARGET_PCT=50, harness={"cancel_resting_at": ["10:00"]})
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["10:05:00"] and result.kinds("cancelled") == []
    assert _exit(result) == ("10:05:00", "profit_target")


_DUAL = {"signal_type": "orb_dual_side", "STRUCTURE": "ic", "LOWER_STRUCTURE": "ccs", "UPPER_STRUCTURE": "pcs",
         "PROFIT_TARGET_PCT": 50}
# breakdown (lower ccs) at 10:40, breakout (upper pcs) at 11:30: two positions at once
_DUAL_PATH = [("09:30", 5000), ("10:30", 5005), ("10:50", 4985), ("11:20", 4990), ("11:40", 5025), ("16:00", 5025)]


def _fraction(trade, mark) -> float:
    """The profit fraction of the entry premium a mark shows at the natural price (what ``_manage``
    compares); -inf when the position cannot be priced (no check then)."""
    prem = trade.fill_price
    if mark.natural is None:
        return -math.inf
    return (prem - mark.natural) / prem if trade.effect == "credit" else (-mark.natural - prem) / prem


def _target_not_early(result, trade, pt: float) -> None:
    """``trade``'s exit is decided only on a tick whose natural mark reached the target fraction ``pt``
    (or it settles), and closed by one limit at that natural price rounded against us."""
    at, why = _exit(result, trade.label, trade.date)
    if why == "settlement":
        at = None
    marks = result.marks.get(trade.id, [])
    early = [(m.time, round(_fraction(trade, m), 4)) for m in marks
             if (at is None or m.time < at) and _fraction(trade, m) >= pt + 1e-9]
    assert early == [], ("the target was reached before the exit", trade.label, at, early[:3])
    if at is not None:
        hit = [m for m in marks if m.time == at]
        assert why == "profit_target" and hit and _fraction(trade, hit[0]) >= pt - 1e-9, (
            trade.label, at, why, [round(_fraction(trade, m), 4) for m in hit])
        orders = [e for e in result.kinds("take_profit_order") if e["trade"] == trade.id and e["time"] == at]
        assert [e["price"] for e in orders] == [_limit(hit[0].natural, trade.effect == "debit")], orders


@pytest.mark.parametrize("resting_fill", RESTING_FILLS)
@pytest.mark.parametrize("cancel_callbacks", [False, True])
def test_concurrent_positions_each_take_their_own_profit_target(cancel_callbacks, resting_fill):
    """Two positions at once: each is closed at its own target (its own premium, its own latch), with
    nothing resting that a platform cancel could take away."""
    code = generate_strategy_code("t", _DUAL)
    result = Harness(code, resting_fill=resting_fill, cancel_callbacks=cancel_callbacks,
                     cancel_resting_at=[("12:00", "upper"), "13:00"]).run([session(DAY, _DUAL_PATH)])
    assert result.errors == []
    assert [(t.label, t.opened_at) for t in result.trades] == [("lower", "10:40:00"), ("upper", "11:30:00")]
    assert result.kinds("resting_refused") == []
    for trade in result.trades:
        _target_not_early(result, trade, 0.5)
    decided = [t for t in result.trades if _exit(result, t.label)[1] == "profit_target"]
    assert decided
    # each close is a limit at its natural price; only one that never fills is handed to ctx.close_trade
    for e in result.kinds("take_profit_order"):
        assert e["marketable"] and e["price"] == pytest.approx(_limit(e["natural"], False))
    assert len(result.kinds("close_trade")) == (len(decided) if resting_fill == "never" else 0)


@pytest.mark.parametrize("structure", ALL)
def test_no_duplicate_exit_orders_in_any_scenario(structure):
    std = _std(structure)
    for params, path in (
        (std, lambda k: 0.0),
        (dict(std, EXIT_METHOD="trailing_profit", ARM_PCT=25, TRAIL_PCT=10), rise_then_fall),
        (dict(std, TIME_STOP_MINUTES=45), lambda k: 0.0),
        (dict(EXIT_METHOD="graduated_tp", GRADUATED_TP="(30,80),(60,50),(390,25)"), lambda k: 0.4),
        (dict(std, EXIT_METHOD="graduated_sl", GRADUATED_SL="(30,-90),(60,-40)"), lambda k: -0.45),
    ):
        result, _, _ = run(structure, path, **params)
        _no_duplicates(result)


# ---------------------------------------------------------------------------
# Independence: positions, sessions, state handling, tick cadence
# ---------------------------------------------------------------------------


def test_each_position_has_its_own_exit_state():
    """Slot 2 opens after slot 1's trail exit: it must not inherit slot 1's armed
    peak (it would trail out at once) and its timed exit counts from its own fill."""
    path = lambda k: rise_then_fall(k) if k <= 9 else 0.18  # noqa: E731
    result, _, _ = run("short_straddle", path, MAX_DAILY_TRADES=2, EXIT_METHOD="trailing_profit", ARM_PCT=25,
                       TRAIL_PCT=10, TIME_STOP_MINUTES=120, end="12:00")
    first, second = result.trades
    assert _exit(result, first.label) == ("09:54:00", "trailing_profit")
    # entered at the mids of 09:55: 4 legs x $0.05 below the natural cost of 8.2
    assert second.opened_at == "09:55:00" and second.fill_price == pytest.approx(8.0)
    assert _exit(result, second.label) == ("11:55:00", "time_stop")


@pytest.mark.parametrize("state_mode,session_start", [("session", True), ("persist", False), ("persist", True)])
def test_exits_repeat_identically_on_every_session(state_mode, session_start):
    harness = {"state_mode": state_mode, "call_session_start": session_start}
    result, _, _ = run("ic", rise_then_fall, days=3, harness=harness, EXIT_METHOD="trailing_profit", ARM_PCT=25,
                       TRAIL_PCT=10, STOP_LOSS_PCT=200)
    for date in ("2025-03-04", "2025-03-05", "2025-03-06"):
        assert _exit(result, date=date) == ("09:54:00", "trailing_profit")
    result, _, _ = run("pcs", lambda k: -0.105 * k, days=2, harness=harness, STOP_LOSS_PCT=200,
                       STOP_SENSITIVITY="PATIENT")
    for date in ("2025-03-04", "2025-03-05"):
        assert _exit(result, date=date) == ("10:06:00", "stop_loss")


@pytest.mark.parametrize("params,path,expected", [
    ({"PROFIT_TARGET_PCT": 50}, lambda k: 0.052 * k, ("09:55:00", "profit_target")),
    ({"STOP_LOSS_PCT": 200}, lambda k: -0.105 * k, ("10:05:00", "stop_loss")),
    ({"EXIT_METHOD": "trailing_profit", "ARM_PCT": 25, "TRAIL_PCT": 10}, rise_then_fall,
     ("09:54:00", "trailing_profit")),
    ({"TIME_STOP_MINUTES": 20}, lambda k: 0.0, ("10:05:00", "time_stop")),
    ({"SHORT_DELTA_STOP": 0.4}, lambda k: 0.0, ("09:57:00", "short_delta_stop")),
    ({"CLOSE_SHORT_ONLY": True, "STOP_LOSS_PCT": 200}, lambda k: -0.105 * k, ("10:05:00", "short_only")),
])
def test_one_second_ticks_exit_on_the_same_second(params, path, expected):
    """The platform ticks every second; exits must not depend on the cadence
    (the paths move once a minute, so the 60 s expectations hold to the second)."""
    deltas = _short_delta_ramp("pcs", 0.20) if "SHORT_DELTA_STOP" in params else None
    end = "%02d:%02d" % divmod(int(expected[0][:2]) * 60 + int(expected[0][3:5]) + 2, 60)
    result, _, _ = run("pcs", path, step_s=1, end=end, deltas=deltas, **params)
    if expected[1] == "short_only":
        assert [e["time"] for e in result.kinds("take_profit_order")] == [expected[0]]
        assert result.kinds("close_trade") == [] and result.kinds("partial_close")
    else:
        assert _exit(result) == expected
    _no_duplicates(result)


# ---------------------------------------------------------------------------
# Definitions: nothing materialised, catalog and validation (EXIT-6/11/16)
# ---------------------------------------------------------------------------


def test_no_exit_parameter_is_materialised_from_the_catalog():
    exit_names = [n for n, d in ALL_PARAMS.items() if d.get("group") == "exit"]
    code = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "ic"})
    for name in exit_names:
        assert not re.search(r"^%s = " % name, code, re.M), name
    manage = code[code.index("def _manage"):code.index("def on_tick")]
    assert "close_trade" not in manage and "take_profit_order" not in manage


def test_validation_reports_settings_that_have_no_effect():
    """Fatal problems and no-effect warnings are separate lists (EXIT-11 / EXIT-16 rework).

    validate_exit_method returns only what generation refuses, so a caller can
    reject on it; dead settings come from definition_warnings.
    """
    def problems(**p):
        return validate_exit_method({"STRUCTURE": "pcs", **p})

    def warnings(structure="pcs", **p):
        return definition_warnings({"signal_type": "time", "STRUCTURE": structure, **p})

    assert problems(ARM_PCT=25, TRAIL_PCT=10) == []
    assert any("ARM_PCT" in m and "no effect" in m for m in warnings(ARM_PCT=25, TRAIL_PCT=10))
    # a contradiction is fatal, and generation agrees
    contradiction = dict(USE_TRAILING_STOP=True, EXIT_METHOD="graduated_sl", GRADUATED_SL="(30,-150)")
    assert any("contradicts" in m for m in problems(**contradiction))
    with pytest.raises(StrategyDefinitionError, match="contradicts"):
        generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "pcs", **contradiction})
    # a likely unit mistake is used as written (never rescaled) and flagged
    assert problems(STOP_LOSS_PCT=5) == []
    assert any("unit mistake" in m for m in warnings(STOP_LOSS_PCT=5))
    code = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "pcs", "STOP_LOSS_PCT": 5})
    assert "STOP_LOSS_PCT = 5\n" in code and "ctx.cmp(fraction, -STOP_LOSS_PCT / 100.0) <= 0" in code
    assert validate_exit_method({"STRUCTURE": "put_debit_spread", "STOP_LOSS_PCT": 5}) == []
    assert not any("unit mistake" in m for m in warnings("put_debit_spread", STOP_LOSS_PCT=5))
    assert validate_exit_method({"STRUCTURE": "put_debit_spread", "STOP_LOSS_PCT": 150}) == []
    assert any("can never trigger" in m for m in warnings("put_debit_spread", STOP_LOSS_PCT=150))
    assert problems(STOP_SENSITIVITY="PATIENT") == []
    assert any("STOP_SENSITIVITY has no effect" in m for m in warnings(STOP_SENSITIVITY="PATIENT"))
    # each graduated step is its own window: a later step may ask for more profit
    assert problems(EXIT_METHOD="graduated_tp", GRADUATED_TP="(30,50),(60,80)") == []
    covered = dict(EXIT_METHOD="graduated_tp", GRADUATED_TP="(30,80),(60,40)", PROFIT_TARGET_PCT=50)
    assert problems(**covered) == []
    assert any("(30,80) has no effect" in m and "closes the position first" in m for m in warnings(**covered))
    assert problems(EXIT_METHOD="graduated_tp", GRADUATED_TP="(30,80),(60,50),(390,25)") == []
    assert problems(PROFIT_TARGET_PCT=50, STOP_LOSS_PCT=200, EXIT_METHOD="trailing_profit", ARM_PCT=25,
                    TRAIL_PCT=10, STOP_SENSITIVITY="Normal") == []
    # graduated methods no longer need ENTRY_MIN_EPOCH, which is dropped
    assert problems(EXIT_METHOD="graduated_sl", GRADUATED_SL="(30,-150)") == []
    assert "ENTRY_MIN_EPOCH" not in canonicalise_definition({"ENTRY_MIN_EPOCH": 390})
    # generation itself refuses only what cannot run
    assert exit_problems({"EXIT_METHOD": "trailing_stop"}, "pcs", include_dead=False)
    assert exit_problems({"ARM_PCT": 25}, "pcs", include_dead=False) == []


def test_catalog_marks_deprecated_and_informational_parameters():
    definitions = get_catalog_for_builder()["definitions"]
    for name in ("USE_TRAILING_STOP", "TRAILING_STOP_ENABLED", "ENTRY_MIN_EPOCH"):
        assert definitions[name]["deprecated"] is True, name
    assert definitions["PROFIT_TARGET_PCT"]["deprecated"] is False
    for name in ("FEE_PER_CONTRACT", "ASSIGNMENT_FEE", "SLIPPAGE_ENTRY_PCT", "SLIPPAGE_EXIT_PCT"):
        assert "not used by the generated strategy" in definitions[name]["description"], name
    assert ALL_PARAMS["STOP_LOSS_PCT"]["min_value"] == 0.0
    assert "trailing_profit" in ALL_PARAMS["USE_TRAILING_STOP"]["description"]


# ---------------------------------------------------------------------------
# Trailing stop sensitivity (TRAIL_SENSITIVITY)
# ---------------------------------------------------------------------------


def _rise_then_give_back(k):
    """Up to a 30% profit at minute 10, then 2.1 points a minute back: 20 points given back at minute 20."""
    return 0.03 * k if k <= 10 else 0.30 - 0.021 * (k - 10)


def test_trail_sensitivity_confirms_the_give_back_on_the_clock():
    """Rework: 'Trailing Stop Sensitivity' had no parameter; the trail closed on the first breach."""
    params = dict(EXIT_METHOD="trailing_stop", TRAIL_PCT=20, end="10:20")
    result, _, _ = run("pcs", _rise_then_give_back, step_s=1, **params)
    assert _exit(result) == ("10:05:00", "trailing_stop")          # default: SUPER_AGGRESSIVE, 1 check
    result, _, _ = run("pcs", _rise_then_give_back, step_s=1, TRAIL_SENSITIVITY="PATIENT", **params)
    assert _exit(result) == ("10:05:30", "trailing_stop")          # 4 checks = 30 s
    result, _, _ = run("pcs", _rise_then_give_back, TRAIL_SENSITIVITY="PATIENT", **params)
    assert _exit(result) == ("10:06:00", "trailing_stop")          # 60 s ticks: the next check
    # the stop's sensitivity does not delay the trail (and vice versa)
    result, _, _ = run("pcs", _rise_then_give_back, step_s=1, STOP_SENSITIVITY="SUPER_PATIENT",
                       STOP_LOSS_PCT=200, **params)
    assert _exit(result) == ("10:05:00", "trailing_stop")


def test_a_brief_give_back_shorter_than_the_trail_sensitivity_does_not_close():
    def blip(k):  # at 30% from minute 10; 15 s at a 25-point give-back from minute 20
        return min(0.03 * k, 0.30) if not 20 <= k < 20.25 else 0.05

    params = dict(EXIT_METHOD="trailing_stop", TRAIL_PCT=20, stepped=False, step_s=1, end="10:07")
    result, _, _ = run("pcs", blip, TRAIL_SENSITIVITY="NEUTRAL", **params)
    assert _exit(result)[1] == "settlement"
    result, _, _ = run("pcs", blip, **params)
    assert _exit(result) == ("10:05:00", "trailing_stop")
    assert normalise_param_value("TRAIL_SENSITIVITY", "Normal") == "NEUTRAL"
    assert normalise_param_value("TRAIL_SENSITIVITY", "super aggressive") == "SUPER_AGGRESSIVE"


def test_a_sensitivity_without_its_exit_has_no_effect():
    base = {"signal_type": "time", "STRUCTURE": "pcs"}
    assert any("TRAIL_SENSITIVITY has no effect" in w
               for w in definition_warnings(dict(base, TRAIL_SENSITIVITY="PATIENT", STOP_LOSS_PCT=200)))
    assert any("STOP_SENSITIVITY has no effect" in w
               for w in definition_warnings(dict(base, STOP_SENSITIVITY="PATIENT", EXIT_METHOD="trailing_stop",
                                                 TRAIL_PCT=20)))
    assert not definition_warnings(dict(base, STOP_SENSITIVITY="PATIENT", TRAIL_SENSITIVITY="PATIENT",
                                        STOP_LOSS_PCT=200, EXIT_METHOD="trailing_stop", TRAIL_PCT=20))


# ---------------------------------------------------------------------------
# Clock-time exit (EXIT_TIME)
# ---------------------------------------------------------------------------


def test_exit_time_closes_every_open_position_at_that_minute():
    """Rework: 'flat by 3:45pm' could only be approximated with TIME_STOP_MINUTES."""
    result, _, _ = run("pcs", lambda k: 0.0, EXIT_TIME="10:30", ENTRY_TIME_END="10:30", days=2)
    assert [(t.date,) + _exit(result, t.label, t.date) for t in result.trades] == [
        ("2025-03-04", "10:30:00", "exit_time"), ("2025-03-05", "10:30:00", "exit_time")]
    (trade,) = result.by_label("primary", DAY)
    placed, closes = _orders(result, trade.id)
    # closed with one limit at the natural price, filled on the next tick
    assert [e["time"] for e in placed] == ["10:30:00"] and closes == []
    assert placed[0]["price"] == _limit(placed[0]["natural"], False) and _filled(result) == ("10:31:00", "take_profit")
    result, _, _ = run("ic", lambda k: 0.0, EXIT_TIME="10:30", ENTRY_TIME_END="10:30", step_s=1, end="10:40")
    assert _exit(result) == ("10:30:00", "exit_time")
    # an earlier exit still wins
    result, _, _ = run("pcs", lambda k: -0.105 * k, EXIT_TIME="10:30", ENTRY_TIME_END="10:30", STOP_LOSS_PCT=200)
    assert _exit(result) == ("10:05:00", "stop_loss")


def test_exit_time_with_close_short_only_buys_back_the_shorts():
    result, legs, _ = run("pcs", lambda k: 0.0, EXIT_TIME="10:30", ENTRY_TIME_END="10:30", CLOSE_SHORT_ONLY=True)
    (placed,) = result.kinds("take_profit_order")
    assert placed["time"] == "10:30:00" and placed["effect"] == "debit"
    assert sorted((t, s) for a, t, s, _ in placed["legs"]) == _shorts(legs)
    assert {a for a, *_ in placed["legs"]} == {"buy"} and result.kinds("close_trade") == []
    (partial,) = result.kinds("partial_close")
    assert {d for d, *_ in partial["remaining"]} == {"long"}


def test_exit_time_also_ends_the_entry_window():
    """A position opened after EXIT_TIME would be closed at once: no entries after it."""
    result, _, _ = run("pcs", lambda k: 0.0, TIME_STOP_MINUTES=5, MAX_DAILY_TRADES=3)
    assert [t.opened_at for t in result.trades] == ["09:45:00", "09:51:00", "09:57:00"]
    result, _, _ = run("pcs", lambda k: 0.0, TIME_STOP_MINUTES=5, MAX_DAILY_TRADES=4, EXIT_TIME="09:58",
                       ENTRY_TIME_END="09:58")
    assert [(t.opened_at,) + _exit(result, t.label) for t in result.trades] == [
        ("09:45:00", "09:50:00", "time_stop"), ("09:51:00", "09:56:00", "time_stop"),
        ("09:57:00", "09:58:00", "exit_time")]
    # the window's default end is clipped silently; an explicit later end has no effect
    result, _, _ = run("pcs", lambda k: 0.0, TIME_STOP_MINUTES=5, MAX_DAILY_TRADES=4, EXIT_TIME="09:58")
    assert len(result.trades) == 3
    base = {"signal_type": "time", "STRUCTURE": "pcs", "ENTRY_TIME_START": "09:45", "EXIT_TIME": "15:45"}
    assert definition_warnings(base) == []
    (warning,) = definition_warnings(dict(base, ENTRY_TIME_END="15:50"))
    assert "ENTRY_TIME_END=15:50 has no effect after EXIT_TIME=15:45" in warning


@pytest.mark.parametrize("value, match", [
    ("09:45", "ENTRY_TIME_START=09:45 is at or after EXIT_TIME=09:45"),
    ("09:31", "is the first session minute"),
    ("25:00", "is not a session time"),
    ("16:00", "is not a session time"),
    ("soon", "is not a session time"),
])
def test_an_exit_time_outside_the_session_or_before_the_entries_is_refused(value, match):
    params = {"signal_type": "time", "STRUCTURE": "pcs", "ENTRY_TIME_START": "09:45", "EXIT_TIME": value}
    assert any(match in m for m in validate_definition(params)), validate_definition(params)
    with pytest.raises(StrategyDefinitionError, match=re.escape(match)):
        generate_strategy_code("t", params)


def test_an_empty_exit_time_is_no_clock_time_exit():
    base = {"signal_type": "time", "STRUCTURE": "pcs"}
    def logic(code):  # without the "# Generated:" clock line (generations may straddle a second)
        return "\n".join(ln for ln in code.splitlines() if not ln.startswith("# Generated:"))

    plain = generate_strategy_code("t", base)
    assert logic(generate_strategy_code("t", dict(base, EXIT_TIME=""))) == logic(plain)
    assert logic(generate_strategy_code("t", dict(base, EXIT_TIME=None))) == logic(plain)
    assert "EXIT_TIME" not in plain and "EXIT_TIME 15:45" in generate_strategy_code("t", dict(base, EXIT_TIME="3:45 PM"))


# ---------------------------------------------------------------------------
# Graduated targets on credits; the profit target on the mids
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("structure", CREDIT)
def test_a_credit_graduated_step_above_100_is_refused(structure):
    """A 120% step on a credit asks for a negative buy-back: it was clamped silently."""
    params = {"signal_type": "time", "STRUCTURE": structure, "EXIT_METHOD": "graduated_tp",
              "GRADUATED_TP": "(30,120),(60,50)"}
    (problem,) = validate_definition(params)
    assert "GRADUATED_TP step (30,120) is impossible on %s, a credit structure" % structure in problem
    with pytest.raises(StrategyDefinitionError, match=re.escape("GRADUATED_TP step (30,120)")):
        generate_strategy_code("t", params)
    assert validate_definition(dict(params, GRADUATED_TP="(30,100),(60,50)")) == []


def test_a_debit_graduated_step_above_100_is_a_normal_target():
    params = {"signal_type": "time", "STRUCTURE": "put_debit_spread", "EXIT_METHOD": "graduated_tp",
              "GRADUATED_TP": "(30,120),(60,50)"}
    assert validate_definition(params) == []
    assert "[[60.0, 0.5], [30.0, 1.2]]" in generate_strategy_code("t", params)


@pytest.mark.parametrize("resting_fill", RESTING_FILLS)
@pytest.mark.parametrize("structure, premium, pt", [
    ("pcs", 1.20, 30),               # bought back at a cost of 0.84 or less
    ("pcs", 0.90, 25),               # 0.675, off the tick grid
    ("pcs", 6.20, 50),
    ("put_debit_spread", 2.30, 40),  # sold at a value of 3.22 or more
    ("put_debit_spread", 2.00, 48),
])
def test_the_profit_target_is_the_exact_fraction_on_the_mids(monkeypatch, structure, premium, pt, resting_fill):
    """The target is the fraction itself at the natural price (no tick-grid target): a natural mark 0.2
    points short of it holds, the mark at it decides the exit on its own tick, under every resting-fill
    model; only the close's limit is then rounded against us onto the tick grid."""
    monkeypatch.setitem(PREMIUM, structure, premium)
    debit = structure in DEBIT
    goal = pt / 100.0
    path = lambda k: 0.0 if k < 1 else goal - 0.002 if k < 10 else goal  # noqa: E731
    result, _, _ = run(structure, path, PROFIT_TARGET_PCT=pt, harness={"resting_fill": resting_fill})
    assert _exit(result) == ("09:55:00", "profit_target")
    (order,) = result.kinds("take_profit_order")
    natural = -premium * (1 + goal) if debit else premium * (1 - goal)
    assert order["time"] == "09:55:00" and order["natural"] == pytest.approx(natural)
    assert order["price"] == pytest.approx(_limit(natural, debit))
    (trade,) = result.trades
    if resting_fill in ("next_tick", "cross"):
        assert trade.pnl_per_share == pytest.approx(order["price"] - premium if debit else premium - order["price"])
    else:
        assert trade.exit_cost == pytest.approx(_mark(result, trade, "09:56:00").cost)


# ---------------------------------------------------------------------------
# G3: monitored-stop window (WhisperTrades Earliest / Latest Stop Time)
# ---------------------------------------------------------------------------


def _windowed(structure: str, path, *, start: str, end: str, step_s: int = 1, harness: dict | None = None,
              deltas=None, **params):
    """One session from a minute before ``start`` (the entry) to ``end``; ``path`` is not stepped."""
    code = _code(structure, start=start, **params)
    legs = _legs(code, structure, start)
    chain = ScriptedChain(mids=_mids(structure, legs, path, stepped=False),
                          deltas=deltas(legs) if deltas else None, t0=start)
    h, m = (int(x) for x in start.split(":"))
    first = "%02d:%02d" % ((h * 60 + m - 1) // 60, (h * 60 + m - 1) % 60)
    result = Harness(code, chain=chain, **(harness or {})).run(
        [session(DAY, SPX, step_s=step_s, start=first, end=end)])
    assert result.errors == [], result.errors[:3]
    return result, code


def _from(second_of_entry_clock: float, value: float = -3.0):
    """Profit fraction ``value`` (SL 300 = a cost of 4x the credit) from ``k`` minutes after the entry on."""
    return lambda k: value if k >= second_of_entry_clock - 1e-9 else 0.0


_LATE = {"STOP_LOSS_PCT": 300, "LATEST_STOP_TIME": "15:30", "EXIT_TIME": "15:45", "ENTRY_TIME_END": "15:01"}


@pytest.mark.parametrize("breach,expected", [
    (30 + 59 / 60, ("15:30:59", "stop_loss")),     # the latest minute is inclusive
    (31.0, ("15:45:00", "exit_time")),             # from 15:31:00 the stop is not checked
])
def test_latest_stop_time_includes_its_minute(breach, expected):
    result, code = _windowed("ic", _from(breach), start="15:00", end="15:50", **_LATE)
    assert _exit(result) == expected
    assert "LATEST_STOP_TIME = \"15:30\"\n" in code and "live = _sec(ctx) < 55860" in code


@pytest.mark.parametrize("breach,expected", [
    (30.75, ("15:30:55", "stop_loss")),           # 15:30:45 + 10 s, inside the window
    (30 + 55 / 60, ("15:45:00", "exit_time")),    # the timer is cleared at 15:31:00
])
def test_stop_sensitivity_must_be_confirmed_inside_the_window(breach, expected):
    result, _ = _windowed("ic", _from(breach), start="15:00", end="15:50", STOP_SENSITIVITY="AGGRESSIVE", **_LATE)
    assert _exit(result) == expected


@pytest.mark.parametrize("sensitivity,expected", [(None, "10:00:00"), ("AGGRESSIVE", "10:00:10")])
def test_earliest_stop_time_starts_the_checks_and_the_breach_timer(sensitivity, expected):
    params = {"STOP_LOSS_PCT": 300, "EARLIEST_STOP_TIME": "10:00", "ENTRY_TIME_END": "09:46"}
    if sensitivity:
        params["STOP_SENSITIVITY"] = sensitivity
    result, code = _windowed("pcs", _from(5.0), start="09:45", end="10:05", **params)   # breach from 09:50
    assert _exit(result) == (expected, "stop_loss")
    assert "live = _sec(ctx) >= 36000" in code


def test_a_breach_that_recovers_before_the_earliest_stop_time_never_stops():
    path = lambda k: -3.0 if 10.0 <= k < 14 + 50 / 60 else 0.0  # noqa: E731  (09:55:00 - 09:59:50)
    result, _ = _windowed("pcs", path, start="09:45", end="10:05", STOP_LOSS_PCT=300, EARLIEST_STOP_TIME="10:00",
                          ENTRY_TIME_END="09:46")
    assert _exit(result)[1] == "settlement"


def _delta_from(minute: int, value: float):
    def build(legs):
        sold = [(s, t) for a, t, s, _ in legs if a == "sell"]
        return {key: (lambda k, key=key: None if k < minute else (-value if key[1] == "put" else value))
                for key in sold}
    return build


@pytest.mark.parametrize("minute,expected", [(35, ("15:45:00", "exit_time")), (20, ("15:20:00", "short_delta_stop"))])
def test_the_delta_stop_is_gated_by_the_latest_stop_time(minute, expected):
    result, _ = _windowed("pcs", lambda k: 0.0, start="15:00", end="15:50", step_s=60,
                          deltas=_delta_from(minute, 0.65), SHORT_DELTA_STOP=0.6, LATEST_STOP_TIME="15:30",
                          EXIT_TIME="15:45", ENTRY_TIME_END="15:01")
    assert _exit(result) == expected


def test_trailing_stops_and_profit_targets_are_not_gated():
    # the trail arms at +50 % and gives back 40 points at 15:40, after the 15:30 latest stop time
    path = lambda k: 0.0 if k < 1 else 0.6 if k < 40 else 0.15  # noqa: E731
    result, _ = _windowed("pcs", path, start="15:00", end="15:50", step_s=60, EXIT_METHOD="trailing_profit",
                          ARM_PCT=50, TRAIL_PCT=40, STOP_LOSS_PCT=300, LATEST_STOP_TIME="15:30", ENTRY_TIME_END="15:01")
    assert _exit(result) == ("15:40:00", "trailing_profit")
    # the profit target is taken at 15:50, after the window
    path = lambda k: 0.6 if k >= 50 else 0.0  # noqa: E731
    result, _ = _windowed("pcs", path, start="15:00", end="15:55", step_s=60, PROFIT_TARGET_PCT=50,
                          STOP_LOSS_PCT=300, LATEST_STOP_TIME="15:30", ENTRY_TIME_END="15:01")
    assert _exit(result) == ("15:50:00", "profit_target")


def test_an_exit_requested_inside_the_window_is_still_retried_after_it():
    """The stop's limit (15:30:50) never fills: it is escalated a minute later, after the window, and that
    close, unfilled, is requested again a minute after that."""
    result, _ = _windowed("pcs", _from(30 + 50 / 60), start="15:00", end="15:40",
                          harness={"close_failures": 1, "resting_fill": "never"}, **_LATE)
    assert [e["time"] for e in result.kinds("take_profit_order")] == ["15:30:50"]
    assert [e["time"] for e in result.kinds("close_trade")] == ["15:31:50", "15:32:50"]
    assert _exit(result) == ("15:30:50", "stop_loss")
    assert _filled(result) == ("15:32:50", "stop_loss_escalated")


def test_a_graduated_stop_step_after_the_latest_stop_time_does_not_stop():
    params = {"EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(120,-100)", "STOP_LOSS_PCT": 300,
              "LATEST_STOP_TIME": "11:00", "ENTRY_TIME_END": "09:46"}
    # -1.5 from 11:05 breaches the -100 % step (in force through 11:45); the stop is no longer checked
    result, code = _windowed("pcs", _from(80.0, -1.5), start="09:45", end="11:30", step_s=60, **params)
    assert _exit(result)[1] == "settlement"
    assert "if live and fraction != None and ctx.cmp(fraction, stop) <= 0:" in code
    # the same breach at 10:50, inside the window, stops
    result, _ = _windowed("pcs", _from(65.0, -1.5), start="09:45", end="11:30", step_s=60, **params)
    assert _exit(result) == ("10:50:00", "graduated_stop")


def test_stop_window_validation():
    base = {"signal_type": "time", "STRUCTURE": "pcs", "STOP_LOSS_PCT": 200}
    assert any("is after LATEST_STOP_TIME" in p for p in
               validate_definition(dict(base, EARLIEST_STOP_TIME="11:00", LATEST_STOP_TIME="10:00")))
    assert any("LATEST_STOP_TIME='25:00' is not a session time" in p for p in
               validate_definition(dict(base, LATEST_STOP_TIME="25:00")))
    assert validate_definition(dict(base, EARLIEST_STOP_TIME="10:00", LATEST_STOP_TIME="10:00")) == []
    assert validate_definition(dict(base, LATEST_STOP_TIME="3:30 PM")) == []
    only_target = {"signal_type": "time", "STRUCTURE": "pcs", "PROFIT_TARGET_PCT": 50, "LATEST_STOP_TIME": "15:30"}
    assert validate_definition(only_target) == []
    assert any(w.startswith("LATEST_STOP_TIME=15:30 has no effect") for w in definition_warnings(only_target))
    assert any(w.startswith("LATEST_STOP_TIME=15:59 has no effect")
               for w in definition_warnings(dict(base, LATEST_STOP_TIME="15:59")))
    assert any(w.startswith("EARLIEST_STOP_TIME=09:31 has no effect")
               for w in definition_warnings(dict(base, EARLIEST_STOP_TIME="09:31")))
    # legal but leaves the positions without a loss stop: a warning
    assert any("is before ENTRY_TIME_START" in w for w in
               definition_warnings(dict(base, LATEST_STOP_TIME="10:00", ENTRY_TIME_START="10:30")))
    assert any("is at or after EXIT_TIME" in w for w in
               definition_warnings(dict(base, EARLIEST_STOP_TIME="15:00", EXIT_TIME="15:00")))
    # an inert stop time changes nothing in the code
    plain = [ln for ln in generate_strategy_code("t", base).splitlines() if not ln.startswith("# Generated:")]
    inert = [ln for ln in generate_strategy_code("t", dict(base, LATEST_STOP_TIME="15:59")).splitlines()
             if not ln.startswith("# Generated:")]
    assert plain == inert and not any("live" in ln for ln in plain)
    for name in ("EARLIEST_STOP_TIME", "LATEST_STOP_TIME"):
        spec = ALL_PARAMS[name]
        assert spec["param_type"] == "string" and spec["default"] is None and spec["section"] == "Monitored Stops"
