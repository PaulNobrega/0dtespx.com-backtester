"""Short-strike rules besides delta, and the ITM % stop.

* SHORT_EM_PCT (percent of ctx.expected_move()) with SHORT_EM_RULE:
  STRIKES sells the strikes nearest SPX -/+ the distance, BREAKEVENS the
  shorts whose breakevens (strike -/+ the credit) are nearest it. Both run
  under the harness' two expected-move models: "live" (the remaining ATM
  straddle) and "open" (the day's straddle at the open, fixed all day).
* SHORT_PUT_OTM_PCT / SHORT_CALL_OTM_PCT: the strike nearest SPX -/+ that
  percent of SPX.
* ITM_STOP_PCT: close once SPX is that far beyond a short strike in the money,
  in percent of SPX: puts (K - S) / S * 100 >= X, calls (S - K) / S * 100 >= X.
"""

from __future__ import annotations

import re

import pytest

pytest.importorskip("starlark")

from starlark_harness import Harness, session  # noqa: E402

from backend.param_catalog import ALL_PARAMS, analyse_definition  # noqa: E402
from backend.starlark_gen import generate_strategy_code  # noqa: E402

DAY = "2025-03-04"
IC = {"signal_type": "time", "STRUCTURE": "ic"}


def _code(structure: str = "ic", **params) -> str:
    return generate_strategy_code("s", dict(IC, STRUCTURE=structure, **params))


def _report(structure: str = "ic", **params):
    return analyse_definition(dict(IC, STRUCTURE=structure, **params))


def _sold(probe) -> dict[str, int]:
    assert probe.error is None and not probe.returned_none and probe.problems == [], probe
    return {t: k for a, t, k, _ in probe.legs if a == "sell"}


def _edit(code: str, name: str, value: str) -> str:
    pattern = r"(?m)^%s = .*$" % name
    assert len(re.findall(pattern, code)) == 1, name
    return re.sub(pattern, "%s = %s" % (name, value), code)


# ---------------------------------------------------------------------------
# expected-move strikes
# ---------------------------------------------------------------------------


def _em(h: Harness, spx: float, at: str, vix: float) -> float:
    return h.evaluate("ctx.expected_move()", at=at, spx=spx, vix=vix)


@pytest.mark.parametrize("model", ["live", "open"])
@pytest.mark.parametrize("pct", [50, 100, 150])
def test_em_strikes_sell_the_strikes_nearest_the_expected_move(model, pct):
    h = Harness(_code(SHORT_EM_PCT=pct), expected_move=model)
    spx, vix = 6002.3, 18.0
    e = _em(h, spx, "10:30", vix) * pct / 100.0
    sold = _sold(h.probe_builder("build_ic", spx=spx, minutes_to_close=330, vix=vix))
    assert sold == {"put": h.chain_model.nearest(spx - e), "call": h.chain_model.nearest(spx + e)}


def test_the_two_expected_move_models_differ_and_move_the_strikes():
    code = _code(SHORT_EM_PCT=100)
    live, fixed = Harness(code, expected_move="live"), Harness(code, expected_move="open")
    # at 14:00 the remaining straddle is smaller than the day's straddle at the open
    assert _em(live, 6000.0, "14:00", 16.0) < _em(fixed, 6000.0, "14:00", 16.0)
    a = _sold(live.probe_builder("build_ic", spx=6000.0, minutes_to_close=120))
    b = _sold(fixed.probe_builder("build_ic", spx=6000.0, minutes_to_close=120))
    assert a["put"] > b["put"] and a["call"] < b["call"]
    with pytest.raises(ValueError):
        Harness(code, expected_move="close")


def _brute_force(h: Harness, spx: float, mtc: int, vix: float, e: float, width: int = 5, sides=("put", "call")):
    """Every listed short (pair, put strike <= call strike) with its ``width``-point wings, scored by the
    summed distance of its breakevens from spx -/+ e: ``[(gap, put, call, credit)]`` sorted by gap.

    Independent of the generator's search: the whole harness chain, not a range around the target.
    """
    chain = h.chain_model

    def spread(k, side):
        wing = k - width if side == "put" else k + width
        a, b = chain.quote(spx, mtc, vix, k, side), chain.quote(spx, mtc, vix, wing, side)
        return None if a is None or b is None else a["mid"] - b["mid"]

    puts = [(k, spread(k, "put")) for k in chain.strikes(spx)] if "put" in sides else [(None, 0.0)]
    calls = [(k, spread(k, "call")) for k in chain.strikes(spx)] if "call" in sides else [(None, 0.0)]
    out = []
    for sp, cp in puts:
        for sc, cc in calls:
            if cp is None or cc is None or (sp is not None and sc is not None and sp > sc):
                continue
            credit = cp + cc
            gap = (abs(spx - sp + credit - e) if sp is not None else 0.0) + (
                abs(sc - spx + credit - e) if sc is not None else 0.0)
            out.append((gap, sp, sc, credit))
    return sorted(out, key=lambda r: r[0])


_BE_IC = dict(SHORT_EM_RULE="BREAKEVENS", LONG_PUT_METHOD="WIDTH", LONG_PUT_VALUE=5, LONG_CALL_METHOD="WIDTH",
              LONG_CALL_VALUE=5)


@pytest.mark.parametrize("model", ["live", "open"])
@pytest.mark.parametrize("skew", [0.0, 0.02])
@pytest.mark.parametrize("vix", [12.0, 18.0, 30.0])
@pytest.mark.parametrize("spx", [5000.0, 5012.3, 4981.7, 6040.0])
def test_em_breakevens_match_a_brute_force_over_every_listed_pair(model, skew, vix, spx):
    """The decided reading: the shorts whose breakevens are NEAREST spx -/+ e (either side of it), the put
    and the call chosen independently (a 2-D search, not one symmetric step), at 10:30 under both
    expected-move models, with and without a put skew."""
    from starlark_harness import BlackScholesChain

    code = _code(SHORT_EM_PCT=100, **_BE_IC)
    h = Harness(code, expected_move=model, chain=BlackScholesChain(skew=skew))
    mtc = 330
    e = _em(h, spx, "10:30", vix)
    sold = _sold(h.probe_builder("build_ic", spx=spx, minutes_to_close=mtc, vix=vix))
    ranked = _brute_force(h, spx, mtc, vix, e)
    best = ranked[0][0]
    mine = [r for r in ranked if (r[1], r[2]) == (sold["put"], sold["call"])]
    assert mine and abs(mine[0][0] - best) < 1e-6, (sold, ranked[:3])
    if len(ranked) > 1 and ranked[1][0] - best > 1e-6:   # a unique optimum is the very pair
        assert (sold["put"], sold["call"]) == ranked[0][1:3]


@pytest.mark.parametrize("model", ["live", "open"])
@pytest.mark.parametrize("structure,side", [("pcs", "put"), ("ccs", "call")])
@pytest.mark.parametrize("spx,vix", [(5012.3, 18.0), (6040.0, 30.0)])
def test_em_breakevens_of_a_one_sided_spread_match_a_brute_force(model, structure, side, spx, vix):
    from starlark_harness import BlackScholesChain

    code = _code(structure, SHORT_EM_PCT=100, SHORT_EM_RULE="BREAKEVENS", SPREAD_WIDTH=5)
    h = Harness(code, expected_move=model, chain=BlackScholesChain(skew=0.02))
    e = _em(h, spx, "10:30", vix)
    sold = _sold(h.probe_builder("build_%s" % structure, spx=spx, minutes_to_close=330, vix=vix))
    ranked = _brute_force(h, spx, 330, vix, e, sides=(side,))
    pick = ranked[0][1] if side == "put" else ranked[0][2]
    assert sold == {side: pick}


@pytest.mark.parametrize("model", ["live", "open"])
@pytest.mark.parametrize("spx,mtc,vix,pct", [(6000.0, 330, 16.0, 100), (5003.7, 200, 24.0, 80), (6000.0, 120, 20.0, 150)])
def test_em_breakevens_place_the_breakevens_nearest_the_expected_move(model, spx, mtc, vix, pct):
    code = _code(SHORT_EM_PCT=pct, **_BE_IC)
    h = Harness(code, expected_move=model)
    at = "%02d:%02d" % divmod(16 * 60 - mtc, 60)
    e = _em(h, spx, at, vix) * pct / 100.0
    sold = _sold(h.probe_builder("build_ic", spx=spx, minutes_to_close=mtc, vix=vix))
    gap, sp, sc, credit = _brute_force(h, spx, mtc, vix, e)[0]
    assert sold == {"put": sp, "call": sc}
    # each breakeven lies within a strike step of its target
    assert abs((sp - credit) - (spx - e)) <= 5.0 + 1e-9 and abs((sc + credit) - (spx + e)) <= 5.0 + 1e-9


def test_em_breakevens_search_is_bounded_and_reads_each_quote_once_per_candidate():
    """Each side prices its ladder (the money out to two strikes beyond the target) once before scoring the
    pairs in plain arithmetic; the strikes come from the chain (read once per side), never from
    ctx.find_strike_by_offset, and each kept short brings the wing it was priced with."""
    code = _code(SHORT_EM_PCT=100, **_BE_IC)
    body = code[code.index("def build_ic("):code.index("def _manage(")]
    rungs = code[code.index("def _rungs("):code.index("def build_ic(")]
    assert body.count("_rungs(ctx, ") == 2 and "_wing" not in body
    # per candidate: its quote and its wing's quote, read once each
    assert rungs.count("ctx.option(") == 2 and rungs.count("_ladder(ctx, ") == 1 and rungs.count("_side(ctx, ") == 1
    assert code.count("ctx.option_chain()") == 1   # in _side
    assert "find_strike_by_offset" not in code
    for helper in ("_side", "_ladder", "_rungs"):
        assert code.count("def %s(" % helper) == 1, helper


@pytest.mark.parametrize("params", [
    dict(SHORT_EM_PCT=100, SHORT_EM_RULE="BREAKEVENS"),
    dict(SHORT_PUT_OTM_PCT=1.0, SHORT_CALL_OTM_PCT=1.0),
    dict(SHORT_EM_PCT=100, SHORT_EM_RULE="BREAKEVENS", FOMC_AVOIDANCE_DAYS=7, CPI_AVOIDANCE_DAYS=7),
])
def test_strike_helpers_are_defined_once_across_dual_side_builders(params):
    """Two builders (dual-range sides with their own structures) that both place strikes by OTM % or the
    expected move share one _near (BREAKEVENS: one _side / _ladder / _rungs, and no _near), next to
    the event bitmap too."""
    code = generate_strategy_code("d", dict(signal_type="orb_dual_side", STRUCTURE="pcs", LOWER_STRUCTURE="ccs",
                                            UPPER_STRUCTURE="pcs", SPREAD_WIDTH=10, **params))
    defs = re.findall(r"(?m)^def (\w+)\(", code)
    assert len(defs) == len(set(defs)), sorted(d for d in defs if defs.count(d) > 1)
    breakevens = params.get("SHORT_EM_RULE") == "BREAKEVENS"
    assert "build_pcs" in defs and "build_ccs" in defs and defs.count("_near") == (0 if breakevens else 1)
    assert [defs.count(h) for h in ("_side", "_ladder", "_rungs")] == [1 if breakevens else 0] * 3
    assert len(code.encode("utf-8")) <= 24 * 1024


@pytest.mark.parametrize("spx,e", [(6000.0, 40.0), (6002.3, 37.1), (5001.2, 0.0), (6000.0, 10000.0)])
def test_the_breakevens_ladder_runs_from_the_money_to_two_strikes_beyond_the_target(spx, e):
    h = Harness(_code(SHORT_EM_PCT=100, **_BE_IC))
    chain = h.chain_model
    listed = chain.strikes(spx)
    money = chain.nearest(spx)
    for side, sign in (("put", -1), ("call", 1)):
        got = h.evaluate('[_side(ctx, "{0}")[j].strike for j in _ladder(ctx, _side(ctx, "{0}"), "{0}", {1!r}, {2!r})]'
                         .format(side, spx, e), at="10:30", spx=spx)
        ladder = sorted((k for k in listed if (k - money) * sign >= 0), key=lambda k: (k - money) * sign)
        target = chain.nearest(spx + sign * e)
        if target in ladder:          # else (beyond the listed strikes) the whole side from the money
            ladder = ladder[:ladder.index(target) + 3]
        assert list(got) == ladder, (side, got)


@pytest.mark.parametrize("x,put,call", [(5940.0, 5940, 5940), (5941.2, 5940, 5940), (5942.5, 5940, 5945),
                                        (5943.9, 5945, 5945), (9000.0, None, None), (1000.0, None, None)])
def test_near_is_the_listed_strike_nearest_a_price(x, put, call):
    """``_near``: a tie goes further out of the money; a price outside the listed strikes has none."""
    h = Harness(_code(SHORT_PUT_OTM_PCT=1.0, SHORT_CALL_OTM_PCT=1.0))
    assert h.evaluate('_near(ctx, "put", %r)' % x, at="10:30", spx=6000.0) == put
    assert h.evaluate('_near(ctx, "call", %r)' % x, at="10:30", spx=6000.0) == call


@pytest.mark.parametrize("mode", ["nearest", "outward", "none"])
def test_otm_and_expected_move_strikes_do_not_depend_on_find_strike_by_offset(mode):
    """However the platform rounds ctx.find_strike_by_offset (undocumented), even if it found nothing,
    the OTM %, STRIKES and BREAKEVENS shorts are the same: the generated code scans the chain."""
    for structure, params in (("ic", dict(SHORT_PUT_OTM_PCT=0.71, SHORT_CALL_OTM_PCT=0.71)),
                              ("ic", dict(SHORT_EM_PCT=80)), ("ic", dict(SHORT_EM_PCT=100, **_BE_IC)),
                              ("pcs", dict(SHORT_EM_PCT=100, SHORT_EM_RULE="BREAKEVENS", SPREAD_WIDTH=5))):
        code = _code(structure, **params)
        assert "find_strike_by_offset" not in code
        probe = dict(spx=6001.0, minutes_to_close=330, vix=24.0)
        want = _sold(Harness(code).probe_builder("build_%s" % structure, **probe))
        got = _sold(Harness(code, find_strike_by_offset=mode).probe_builder("build_%s" % structure, **probe))
        assert got == want, (structure, params, mode)


def test_em_strikes_wait_for_the_expected_move():
    flat = [("09:30", 6000.0), ("16:00", 6000.0)]
    code = _code(SHORT_EM_PCT=100)
    early = Harness(code).run([session(DAY, flat, end="10:10")])
    late = Harness(code, expected_move_from="10:00").run([session(DAY, flat, end="10:10")])
    assert early.errors == [] and late.errors == []
    assert [t.opened_at for t in early.trades] == ["09:45:00"]
    assert [t.opened_at for t in late.trades] == ["10:00:00"]


def test_em_settings_in_the_header_are_live():
    code = _code(SHORT_EM_PCT=100)
    assert "SHORT_EM_PCT = 100.0" in code and "SHORT_PUT_DELTA" not in code and "SHORT_CALL_DELTA" not in code
    shape = code.split("# Settings in effect")[0]
    assert 'SHORT_EM_RULE = "STRIKES"' in shape
    h, wide = Harness(code), Harness(_edit(code, "SHORT_EM_PCT", "150.0"))
    a = _sold(h.probe_builder("build_ic", spx=6000.0))
    b = _sold(wide.probe_builder("build_ic", spx=6000.0))
    assert b == _sold(Harness(_code(SHORT_EM_PCT=150)).probe_builder("build_ic", spx=6000.0))
    assert b["put"] < a["put"] and b["call"] > a["call"]


@pytest.mark.parametrize("structure,params,message", [
    ("ic", {"SHORT_EM_PCT": 100, "SHORT_PUT_DELTA": 0.2}, "choose the put strike in two ways"),
    ("ic", {"SHORT_EM_PCT": 100, "SHORT_CALL_OTM_PCT": 1}, "choose the call strike in two ways"),
    ("ic", {"SHORT_EM_PCT": -1}, "SHORT_EM_PCT=-1 must be a percent of the expected move from 0 to 300"),
    ("ic", {"SHORT_EM_PCT": 301}, "SHORT_EM_PCT=301 must be"),
    ("short_straddle", {"SHORT_EM_PCT": 100}, "short_straddle sells none chosen that way"),
    ("put_debit_spread", {"SHORT_EM_PCT": 100}, "put_debit_spread sells none chosen that way"),
    ("long_strangle", {"SHORT_EM_PCT": 100}, "long_strangle sells none chosen that way"),
    ("short_butterfly", {"SHORT_EM_PCT": 100, "WING_WIDTH": 25}, "short_butterfly sells none chosen that way"),
    ("ic", {"SHORT_EM_PCT": 100, "SHORT_EM_RULE": "MIDPOINT"}, "SHORT_EM_RULE='MIDPOINT' must be STRIKES or BREAKEVENS"),
])
def test_em_settings_that_cannot_run_are_refused(structure, params, message):
    problems = _report(structure, **params).problems
    assert any(message in p for p in problems), problems


def test_em_settings_that_are_accepted():
    for structure, params in (("ic", {"SHORT_EM_PCT": 1}), ("ic", {"SHORT_EM_PCT": 300}),
                              ("pcs", {"SHORT_EM_PCT": 100}), ("ccs", {"SHORT_EM_PCT": 100}),
                              ("short_strangle", {"SHORT_EM_PCT": 100, "SHORT_EM_RULE": "breakevens"})):
        report = _report(structure, **params)
        assert report.problems == [] and report.warnings == [], (structure, params, report)
    assert 'SHORT_EM_RULE = "BREAKEVENS"' in _code(SHORT_EM_PCT=100, SHORT_EM_RULE="breakevens")
    report = _report("ic", SHORT_EM_RULE="BREAKEVENS")
    assert report.problems == [] and report.warnings == [
        "SHORT_EM_RULE=BREAKEVENS has no effect without SHORT_EM_PCT (the short strikes are chosen by delta)."]
    assert _report("ic", SHORT_EM_RULE="STRIKES").warnings == []
    # a one-sided credit spread sells its one side at the expected move
    sold = _sold(Harness(_code("pcs", SHORT_EM_PCT=100)).probe_builder("build_pcs", spx=6000.0))
    assert set(sold) == {"put"}
    assert ALL_PARAMS["SHORT_EM_RULE"]["default"] == "STRIKES"
    assert ALL_PARAMS["SHORT_EM_PCT"]["unit"] == "percent"


# ---------------------------------------------------------------------------
# OTM % strikes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("spx,pct,put,call", [(6000.0, 1.0, 5940, 6060), (6000.0, 0.5, 5970, 6030),
                                              (5001.2, 2.0, 4900, 5100), (6001.0, 0.71, 5960, 6045)])
def test_otm_strikes_are_nearest_the_percent_of_spx(spx, pct, put, call):
    # (a VIX of 40 at the open prices the far wings above the minimum tick)
    h = Harness(_code(SHORT_PUT_OTM_PCT=pct, SHORT_CALL_OTM_PCT=pct))
    assert _sold(h.probe_builder("build_ic", spx=spx, minutes_to_close=390, vix=40.0)) == {"put": put, "call": call}


def test_one_side_by_otm_and_the_other_by_delta():
    h = Harness(_code(SHORT_PUT_OTM_PCT=1.0, SHORT_CALL_DELTA=0.2))
    sold = _sold(h.probe_builder("build_ic", spx=6000.0))
    by_delta = _sold(Harness(_code(SHORT_CALL_DELTA=0.2)).probe_builder("build_ic", spx=6000.0))
    assert sold == {"put": 5940, "call": by_delta["call"]}


def test_otm_settings_in_the_header_are_live():
    code = _code("pcs", SHORT_PUT_OTM_PCT=1.0)
    assert "SHORT_PUT_OTM_PCT = 1.0" in code and "SHORT_PUT_DELTA" not in code
    moved = Harness(_edit(code, "SHORT_PUT_OTM_PCT", "2.0")).probe_builder("build_pcs", spx=6000.0,
                                                                            minutes_to_close=390, vix=40.0)
    assert _sold(moved) == {"put": 5880}


@pytest.mark.parametrize("structure,params,message", [
    ("ic", {"SHORT_PUT_OTM_PCT": -0.5}, "SHORT_PUT_OTM_PCT=-0.5 must be a percent of SPX from 0 to 10"),
    ("ic", {"SHORT_CALL_OTM_PCT": 10.01}, "SHORT_CALL_OTM_PCT=10.01 must be"),
    ("pcs", {"SHORT_PUT_OTM_PCT": 1, "SHORT_PUT_DELTA": 0.2}, "choose the put strike in two ways"),
    ("pcs", {"SHORT_CALL_OTM_PCT": 1}, "but only SHORT_CALL_OTM_PCT is set"),
    ("put_debit_spread", {"SHORT_PUT_OTM_PCT": 1}, "put_debit_spread sells none chosen that way"),
    ("short_straddle", {"SHORT_CALL_OTM_PCT": 1}, "short_straddle sells none chosen that way"),
])
def test_otm_settings_that_cannot_run_are_refused(structure, params, message):
    problems = _report(structure, **params).problems
    assert any(message in p for p in problems), problems


@pytest.mark.parametrize("params", [dict(SHORT_PUT_OTM_PCT=0, SHORT_CALL_OTM_PCT=0), dict(SHORT_EM_PCT=0)])
def test_a_zero_distance_sells_the_strike_nearest_spot(params):
    """0 is a real distance (CONTRACT: 0 is a real bound, empty = by delta): both shorts at the strike
    nearest spot, an iron condor with a fly's body."""
    report = _report("ic", **params)
    assert report.problems == [] and report.warnings == [], report
    h = Harness(_code(**params))
    for spx, k in ((6001.0, 6000), (6003.9, 6005)):
        assert _sold(h.probe_builder("build_ic", spx=spx, minutes_to_close=330, vix=20.0)) == {"put": k, "call": k}
    for name in ("SHORT_PUT_OTM_PCT", "SHORT_CALL_OTM_PCT", "SHORT_EM_PCT"):
        assert ALL_PARAMS[name]["min_value"] == 0


def test_otm_no_effect_warnings():
    report = _report("pcs", SHORT_PUT_OTM_PCT=1, SHORT_CALL_OTM_PCT=1)
    assert report.problems == []
    assert report.warnings == ["SHORT_CALL_OTM_PCT=1 has no effect: STRUCTURE pcs chooses only a put strike."]
    report = _report("pcs", SHORT_PUT_OTM_PCT=1, SHORT_CALL_DELTA=0.2)
    assert report.warnings == ["SHORT_CALL_DELTA=0.2 has no effect: STRUCTURE pcs chooses only a put strike."]
    report = _report("pcs", SHORT_CALL_DELTA=0.2, SHORT_PUT_DELTA=0.2)
    assert report.warnings == ["SHORT_CALL_DELTA=0.2 has no effect: STRUCTURE pcs chooses only a put strike by "
                               "delta (SHORT_PUT_DELTA)."]
    # the one-sided refusal names every rule of the traded side
    (text,) = _report("pcs", SHORT_CALL_OTM_PCT=1).problems
    assert "Set SHORT_PUT_DELTA (or SHORT_PUT_OTM_PCT / SHORT_EM_PCT)" in text
    # delta bounds do not apply to a side placed by OTM %
    report = _report("pcs", SHORT_PUT_OTM_PCT=1, SHORT_PUT_DELTA_MIN=0.1)
    assert report.problems == [] and report.warnings == [
        "SHORT_PUT_DELTA_MIN=0.1 has no effect: the put strike is placed by SHORT_PUT_OTM_PCT, not by delta."]
    for name in ("SHORT_PUT_OTM_PCT", "SHORT_CALL_OTM_PCT"):
        spec = ALL_PARAMS[name]
        assert spec["unit"] == "percent" and spec["default"] is None and spec["section"] == "Strike Selection"


# ---------------------------------------------------------------------------
# ITM % stop
# ---------------------------------------------------------------------------


def _path(to: float, step_s: int = 60, end: str = "12:00"):
    # VIX 30 prices the 1.67 % OTM spread with a credit at the 09:45 entry
    return session(DAY, [("09:30", 6000.0), ("09:45", 6000.0), ("10:30", to), ("16:00", to)], vix=30.0,
                   step_s=step_s, end=end)


def _decided(result, trade) -> tuple:
    """``(time, reason)`` the position's exit was decided (its ``exit`` log: the close is then a limit at
    the natural price, filled on the next tick), else how the harness ended it."""
    for e in result.logs("exit"):
        if e["fields"].get("trade") == trade.label:
            return e["time"], e["fields"]["reason"]
    return trade.exit_at, trade.exit_reason


def _itm_run(structure: str, to: float, *, harness=None, step_s: int = 60, end: str = "12:00", **params):
    side = "PUT" if structure in ("pcs", "ic") else "CALL"
    code = _code(structure, **{"SHORT_%s_OTM_PCT" % side: 1.6667, "ITM_STOP_PCT": 2.0, "SPREAD_WIDTH": 25},
                 **params)
    result = Harness(code, **(harness or {})).run([_path(to, step_s, end)])
    assert result.errors == [], result.errors
    (trade,) = result.trades
    return result, trade


@pytest.mark.parametrize("structure,short,stops,holds", [
    ("pcs", ("put", 5900), 5784.31, 5784.32),      # (5900 - S) / S * 100 >= 2  <=>  S <= 5784.3137
    ("ccs", ("call", 6100), 6224.49, 6224.48),     # (S - 6100) / S * 100 >= 2  <=>  S >= 6224.4898
])
def test_the_itm_stop_closes_at_the_percent_of_spx(structure, short, stops, holds):
    result, trade = _itm_run(structure, stops)
    assert any(leg["option_type"] == short[0] and int(leg["strike"]) == short[1] for leg in trade.legs
               if leg["direction"] in ("sell", "short")), trade.legs
    assert _decided(result, trade) == ("10:30:00", "itm_stop")
    result, kept = _itm_run(structure, holds)
    assert _decided(result, kept)[1] != "itm_stop"


def test_the_itm_stop_honours_stop_sensitivity_and_the_stop_window():
    result, trade = _itm_run("pcs", 5784.31, step_s=10, STOP_SENSITIVITY="PATIENT")
    assert _decided(result, trade) == ("10:30:30", "itm_stop")
    result, trade = _itm_run("pcs", 5784.31, EARLIEST_STOP_TIME="11:00")
    assert _decided(result, trade) == ("11:00:00", "itm_stop")
    result, trade = _itm_run("pcs", 5784.31, LATEST_STOP_TIME="10:15")
    assert _decided(result, trade)[1] != "itm_stop"


def test_the_itm_stop_is_a_get_me_out_under_close_short_only():
    result, trade = _itm_run("pcs", 5784.31, CLOSE_SHORT_ONLY=True, end="10:40", harness={"resting_fill": "never"})
    assert [e["time"] for e in result.logs("exit")] == ["10:30:00"]
    assert [(e["time"], e["fields"]["reason"]) for e in result.logs("exit_escalated")] == [("10:32:00", "itm_stop")]
    assert (trade.exit_at, trade.exit_reason) == ("10:32:00", "itm_stop_escalated")


def test_the_itm_stop_setting_is_live_in_the_header():
    code = _code("pcs", SHORT_PUT_OTM_PCT=1.6667, ITM_STOP_PCT=2.0, SPREAD_WIDTH=25)
    assert re.search(r"(?m)^ITM_STOP_PCT = 2(\.0)?$", code)
    result = Harness(_edit(code, "ITM_STOP_PCT", "3.0")).run([_path(5784.31)])
    assert result.errors == [] and _decided(result, result.trades[0])[1] != "itm_stop"


@pytest.mark.parametrize("value", [-0.01, -1, 50.01, "two"])
def test_itm_stop_values_that_cannot_run_are_refused(value):
    problems = _report("pcs", ITM_STOP_PCT=value).problems
    assert any("ITM_STOP_PCT" in p for p in problems), problems


def test_itm_stop_edges_and_no_effect():
    for value in (0.01, 50):
        assert _report("pcs", ITM_STOP_PCT=value).problems == []
    # 0 = off, like the other optional stops (CONTRACT rule 3): accepted, nothing emitted, no stop
    for structure in ("pcs", "put_debit_spread"):
        report = _report(structure, ITM_STOP_PCT=0)
        assert report.problems == [] and report.warnings == [], report
    assert "ITM_STOP_PCT" not in _code("pcs", SHORT_PUT_OTM_PCT=1.6667, ITM_STOP_PCT=0, SPREAD_WIDTH=25)
    assert ALL_PARAMS["ITM_STOP_PCT"]["min_value"] == 0 and "0 or empty = off" in ALL_PARAMS["ITM_STOP_PCT"][
        "description"]
    report = _report("put_debit_spread", ITM_STOP_PCT=2)
    assert report.problems == [] and report.warnings == [
        "ITM_STOP_PCT has no effect on put_debit_spread: the ITM % stop watches the short strikes of credit "
        "structures."]
    assert "_itm_pct" not in _code("put_debit_spread", ITM_STOP_PCT=2)
    # a straddle's short strikes are watched too
    assert _report("short_straddle", ITM_STOP_PCT=1).problems == []
    spec = ALL_PARAMS["ITM_STOP_PCT"]
    assert spec["unit"] == "percent" and spec["default"] is None and spec["group"] == "exit"
    # the stop counts as a monitored stop: the stop window and sensitivity apply to it
    report = _report("pcs", ITM_STOP_PCT=2, STOP_SENSITIVITY="PATIENT", EARLIEST_STOP_TIME="10:00")
    assert report.problems == [] and not [w for w in report.warnings if "no effect" in w], report.warnings
