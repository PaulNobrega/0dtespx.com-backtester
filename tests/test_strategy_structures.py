"""Behavioural tests of every structure builder, run in the mock-ctx harness.

Each generated builder is executed against a Black-Scholes chain with 5-point
strikes and tick-snapped mids (tests/starlark_harness.py). The tests assert
leg geometry (sides, strike order, wings measured from the strike they
protect), a positive credit or debit, tick snapping, ``None`` safety, the wing
precedence, and that a full session actually opens the trade.

Regressions covered: ORB-1 / ENTRY-2 / EXIT-OOD-1 (inverted debit spreads),
ENTRY-6 (strangle wings from spot), ENTRY-7 / OPT-17 (width parameters
ignored), ENTRY-8 (sub-point widths and the 25-point backfill), ENTRY-16
(DELTA wing on the money side), ENTRY-17 / B-19 (builders crash on thin data).
"""

from __future__ import annotations

import pytest

pytest.importorskip("starlark")

from starlark_harness import BlackScholesChain, Harness, flat_session, session  # noqa: E402

from backend.param_catalog import definition_warnings, validate_definition  # noqa: E402
from backend.signals.entrymodels import STRUCTURES  # noqa: E402
from backend.starlark_gen import StrategyDefinitionError, generate_strategy_code  # noqa: E402

SPX = 5000.0
ALL_STRUCTURES = sorted(STRUCTURES)


def _code(structure: str, **params) -> str:
    definition = {"signal_type": "time", "STRUCTURE": structure, **params}
    return generate_strategy_code("t_" + structure, definition)


def _probe(structure: str, harness_kw=None, probe_kw=None, **params):
    code = _code(structure, **params)
    return Harness(code, **(harness_kw or {})).probe_builder("build_" + structure, **(probe_kw or {}))


def _legs(probe, action, side):
    return [k for a, s, k, _ in probe.legs if a == action and s == side]


# ---------------------------------------------------------------------------
# geometry of every structure
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("structure", ALL_STRUCTURES)
def test_every_structure_prices_a_valid_order(structure):
    """Correct effect, positive snapped price matching the legs, no contract problems."""
    probe = _probe(structure)
    assert probe.error is None
    assert not probe.returned_none, structure
    assert probe.problems == []
    spec = STRUCTURES[structure]
    assert probe.effect == spec.effect
    assert probe.price > 0
    # The legs' own mids agree with the effect: credits net a credit, debits pay.
    if spec.effect == "credit":
        assert probe.net_mid > 0
    else:
        assert probe.net_mid < 0
    assert abs(probe.price - abs(probe.net_mid)) < 0.10 + 1e-9


@pytest.mark.parametrize("structure", ALL_STRUCTURES)
def test_every_structure_opens_a_trade_in_a_session(structure):
    result = Harness(_code(structure)).run([flat_session("2025-03-04", SPX)])
    assert result.errors == []
    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.label == "primary"
    assert trade.effect == STRUCTURES[structure].effect
    assert trade.fill_price and trade.fill_price > 0


def test_credit_verticals_sell_the_delta_strike_and_buy_the_wing_beyond():
    pcs = _probe("pcs", SHORT_PUT_DELTA=0.20)
    (short_put,) = _legs(pcs, "sell", "put")
    (long_put,) = _legs(pcs, "buy", "put")
    assert long_put < short_put < SPX
    assert short_put - long_put == 5

    ccs = _probe("ccs", SHORT_CALL_DELTA=0.20)
    (short_call,) = _legs(ccs, "sell", "call")
    (long_call,) = _legs(ccs, "buy", "call")
    assert SPX < short_call < long_call
    assert long_call - short_call == 5


@pytest.mark.parametrize("structure,side", [("put_debit_spread", "put"), ("call_debit_spread", "call")])
def test_debit_spreads_buy_the_delta_strike_and_sell_further_otm(structure, side):
    """Regression ORB-1 / ENTRY-2 / EXIT-OOD-1: the legs were inverted, so the
    debit was always negative and no debit spread ever opened."""
    key = "SHORT_%s_DELTA" % side.upper()
    probe = _probe(structure, **{key: 0.30, "SPREAD_WIDTH": 10})
    (bought,) = _legs(probe, "buy", side)
    (sold,) = _legs(probe, "sell", side)
    if side == "put":
        assert sold < bought < SPX
        assert bought - sold == 10
    else:
        assert SPX < bought < sold
        assert sold - bought == 10
    assert probe.effect == "debit"
    assert probe.price > 0 and probe.net_mid < 0
    # The bought strike is the delta-selected one (nearer the money).
    code = _code(structure, **{key: 0.30})
    assert "%s = 0.3\n" % key in code
    assert 'long_%s = ctx.find_strike_by_delta("%s", %s)' % (side, side, key) in code


def test_iron_condor_has_one_wing_beyond_each_short():
    probe = _probe("ic", SHORT_PUT_DELTA=0.15, SHORT_CALL_DELTA=0.15)
    (sp,) = _legs(probe, "sell", "put")
    (lp,) = _legs(probe, "buy", "put")
    (sc,) = _legs(probe, "sell", "call")
    (lc,) = _legs(probe, "buy", "call")
    assert lp < sp < SPX < sc < lc


def test_short_strangle_wings_are_measured_from_the_short_strikes():
    """Regression ENTRY-6: wings were offsets from spot, so they could land
    inside the shorts (negative credit or a degenerate order)."""
    probe = _probe("short_strangle", SHORT_PUT_DELTA=0.10, SHORT_CALL_DELTA=0.10, STRANGLE_LONG_VALUE=15)
    (sp,) = _legs(probe, "sell", "put")
    (lp,) = _legs(probe, "buy", "put")
    (sc,) = _legs(probe, "sell", "call")
    (lc,) = _legs(probe, "buy", "call")
    assert lp < sp < SPX < sc < lc
    assert sp - lp == 15
    assert lc - sc == 15
    # The old spot-based wings (spot -/+ 15) sat inside these 10-delta shorts.
    assert sp < SPX - 15 and sc > SPX + 15


@pytest.mark.parametrize("structure", ["short_straddle", "short_butterfly"])
def test_short_atm_structures_are_winged_iron_flies(structure):
    probe = _probe(structure, WING_WIDTH=20)
    assert sorted(_legs(probe, "sell", "put") + _legs(probe, "sell", "call")) == [5000, 5000]
    assert _legs(probe, "buy", "put") == [4980]
    assert _legs(probe, "buy", "call") == [5020]


def test_long_structures_buy_both_sides():
    straddle = _probe("long_straddle")
    assert _legs(straddle, "buy", "put") == [5000] and _legs(straddle, "buy", "call") == [5000]
    assert not _legs(straddle, "sell", "put") and not _legs(straddle, "sell", "call")
    strangle = _probe("long_strangle", SHORT_PUT_DELTA=0.25, SHORT_CALL_DELTA=0.25)
    (lp,) = _legs(strangle, "buy", "put")
    (lc,) = _legs(strangle, "buy", "call")
    assert lp < SPX < lc


@pytest.mark.parametrize("structure", ALL_STRUCTURES)
def test_prices_are_snapped_when_mids_are_not(structure):
    """Unsnapped quotes still produce a tick-valid limit (0.05 / 0.10)."""
    probe = _probe(structure, harness_kw={"chain": BlackScholesChain(snap_mids=False)})
    assert probe.problems == []
    assert not probe.returned_none


def test_position_size_sets_every_leg_quantity():
    probe = _probe("ic", POSITION_SIZE=3)
    assert {q for _, _, _, q in probe.legs} == {3}


# ---------------------------------------------------------------------------
# wing precedence and resolution
# ---------------------------------------------------------------------------


def _put_width(**params) -> int:
    probe = _probe("pcs", **params)
    (sp,) = _legs(probe, "sell", "put")
    (lp,) = _legs(probe, "buy", "put")
    return sp - lp


@pytest.mark.parametrize("width", [5, 10, 15, 25])
def test_spread_width_drives_the_wing(width):
    """Regression ENTRY-7 / OPT-17: SPREAD_WIDTH was overridden by the
    materialised LONG_PUT_VALUE=5, so every sweep value backtested 5 wide."""
    assert _put_width(SPREAD_WIDTH=width) == width


def test_wing_precedence_for_verticals():
    # Per-leg value beats everything.
    assert _put_width(SPREAD_WIDTH=10, LONG_PUT_VALUE=15) == 15
    # SPREAD_WIDTH_PCT (percent of spot) beats SPREAD_WIDTH: 0.3 % of 5000 = 15.
    assert _put_width(SPREAD_WIDTH=10, SPREAD_WIDTH_PCT=0.3) == 15
    # SPREAD_WIDTH beats WING_WIDTH; WING_WIDTH alone is used.
    assert _put_width(SPREAD_WIDTH=10, WING_WIDTH=20) == 10
    assert _put_width(WING_WIDTH=20) == 20
    # Nothing set: the SPREAD_WIDTH catalog default (5 points).
    assert _put_width() == 5


def test_wing_precedence_for_condors_and_strangles():
    ic = _probe("ic", WING_WIDTH=20, SPREAD_WIDTH=10, LONG_CALL_VALUE=10)
    (sp,), (lp,) = _legs(ic, "sell", "put"), _legs(ic, "buy", "put")
    (sc,), (lc,) = _legs(ic, "sell", "call"), _legs(ic, "buy", "call")
    assert sp - lp == 20          # WING_WIDTH beats SPREAD_WIDTH for condors
    assert lc - sc == 10          # the per-leg call value wins on its side

    strangle = _probe("short_strangle", WING_WIDTH=20)
    (sp,), (lp,) = _legs(strangle, "sell", "put"), _legs(strangle, "buy", "put")
    assert sp - lp == 20
    default = _probe("short_strangle")
    (sp,), (lp,) = _legs(default, "sell", "put"), _legs(default, "buy", "put")
    assert sp - lp == 25          # STRANGLE_LONG_VALUE catalog default


def test_width_resolves_to_the_nearest_listed_strike_beyond_the_short():
    """No 25-point backfill (ENTRY-8): the nearest listed strike strictly
    beyond the short, ties to the narrower wing."""
    assert _put_width(SPREAD_WIDTH=3) == 5
    assert _put_width(SPREAD_WIDTH=12) == 10
    assert _put_width(SPREAD_WIDTH=12.5) == 10      # tie -> narrower


@pytest.mark.parametrize("mode", ["nearest", "exact", "outward"])
def test_unlisted_wing_strike_gives_the_next_listed_one_whatever_find_strike_at_does(mode):
    """The old code's outcome depended on undocumented find_strike_at rounding;
    the wing is now found by a chain scan and is the same under every mode."""
    short = 4985

    def listed(strike, option_type, spx):
        return not (option_type == "put" and strike in (short - 5, short - 10))

    chain = BlackScholesChain(listed=listed)
    probe = _probe("pcs", harness_kw={"chain": chain, "find_strike_at": mode}, SHORT_PUT_DELTA=0.20)
    assert _legs(probe, "sell", "put") == [short]
    assert _legs(probe, "buy", "put") == [short - 15]


def test_delta_wing_stays_on_the_otm_side_of_the_short():
    """Regression ENTRY-16: the DELTA finder searched both sides of the short."""
    probe = _probe("pcs", SHORT_PUT_DELTA=0.20, LONG_PUT_METHOD="DELTA", LONG_PUT_VALUE=0.10)
    (sp,), (lp,) = _legs(probe, "sell", "put"), _legs(probe, "buy", "put")
    assert lp < sp
    # A target the far side can never reach still yields a strike beyond the short.
    probe = _probe("pcs", SHORT_PUT_DELTA=0.20, LONG_PUT_METHOD="DELTA", LONG_PUT_VALUE=0.19)
    (sp,), (lp,) = _legs(probe, "sell", "put"), _legs(probe, "buy", "put")
    assert lp < sp and probe.price > 0


def test_delta_wing_at_or_above_the_short_delta_is_rejected():
    definition = {"STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.15, "LONG_PUT_METHOD": "DELTA", "LONG_PUT_VALUE": 0.60}
    problems = validate_definition(definition)
    assert any("DELTA wing must be further out of the money" in p for p in problems), problems
    with pytest.raises(StrategyDefinitionError, match="DELTA wing"):
        generate_strategy_code("t", {"signal_type": "time", **definition})


def test_premium_wing_picks_the_mid_nearest_the_target_beyond_the_short():
    probe = _probe("pcs", SHORT_PUT_DELTA=0.25, LONG_PUT_METHOD="PREMIUM", LONG_PUT_VALUE=0.30)
    (sp,), (lp,) = _legs(probe, "sell", "put"), _legs(probe, "buy", "put")
    assert lp < sp
    chain = BlackScholesChain()
    mids = {k: chain.quote(SPX, 330, 16.0, k, "put")["mid"] for k in range(sp - 100, sp, 5)}
    best = min(mids, key=lambda k: (abs(mids[k] - 0.30), sp - k))
    assert lp == best


def test_max_spread_width_caps_premium_and_delta_wings():
    probe = _probe("pcs", SHORT_PUT_DELTA=0.25, LONG_PUT_METHOD="PREMIUM", LONG_PUT_VALUE=0.05,
                   MAX_SPREAD_WIDTH=10)
    (sp,), (lp,) = _legs(probe, "sell", "put"), _legs(probe, "buy", "put")
    assert 0 < sp - lp <= 10
    problems = validate_definition({"STRUCTURE": "pcs", "SPREAD_WIDTH": 50, "MAX_SPREAD_WIDTH": 20})
    assert any("exceeds MAX_SPREAD_WIDTH" in p for p in problems)


def test_sub_point_width_is_rejected_with_a_fix_hint():
    problems = validate_definition({"STRUCTURE": "pcs", "LONG_PUT_VALUE": 0.55})
    assert any("PREMIUM or DELTA" in p for p in problems), problems


def test_superseded_wing_parameter_is_reported():
    """A set-but-ignored width would make a sweep over it inert (OPT-17).

    It is a warning (the code is the same without it), never a fatal problem.
    """
    superseded = {"STRUCTURE": "pcs", "SPREAD_WIDTH": 10, "LONG_PUT_VALUE": 15}
    assert validate_definition(superseded) == []
    problems = definition_warnings(superseded)
    assert any(p.startswith("SPREAD_WIDTH=10 has no effect") for p in problems), problems
    # Equal widths are harmless; wings on a side the structure lacks are not.
    assert definition_warnings({"STRUCTURE": "pcs", "SPREAD_WIDTH": 5, "LONG_PUT_VALUE": 5}) == []
    problems = definition_warnings({"STRUCTURE": "pcs", "LONG_CALL_VALUE": 10})
    assert any("has no call wing" in p for p in problems), problems


# ---------------------------------------------------------------------------
# None safety
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("structure", ALL_STRUCTURES)
def test_builders_return_none_without_a_chain(structure):
    """Regression ENTRY-17 / B-19: builders raised on thin data."""
    probe = _probe(structure, probe_kw={"chain_ok": False})
    assert probe.error is None
    assert probe.returned_none


@pytest.mark.parametrize("structure", ALL_STRUCTURES)
def test_builders_return_none_when_wings_or_quotes_are_missing(structure):
    """A chain that lists only strikes near the money: wings may be missing."""
    chain = BlackScholesChain(listed=lambda k, t, spx: abs(k - spx) <= 15)
    probe = _probe(structure, harness_kw={"chain": chain})
    assert probe.error is None
    assert probe.returned_none or probe.problems == []


@pytest.mark.parametrize("structure", ALL_STRUCTURES)
def test_sessions_with_data_gaps_run_without_errors(structure):
    """Ticks without a chain or an SPX print never raise; the trade opens later."""
    gaps = ["09:%02d" % m for m in range(45, 50)]
    s = session("2025-03-04", [("09:30", SPX), ("16:00", SPX + 10)], no_chain=gaps, no_spx=["09:50"])
    result = Harness(_code(structure)).run([s])
    assert result.errors == []
    assert len(result.trades) == 1
    assert result.trades[0].opened_at >= "09:51"


# ---------------------------------------------------------------------------
# G2: short-strike Min / Max Delta (WhisperTrades Put / Call Short Strike Min / Max Delta)
# ---------------------------------------------------------------------------

from starlark_harness import ScriptedChain  # noqa: E402

_PUT_STRIKES = range(4700, 5305, 5)


def _put_deltas(overrides: dict) -> dict:
    """Scripted |delta| of every listed put: far from 0.05-0.11 except the ``overrides``."""
    out = {}
    for k in _PUT_STRIKES:
        if k >= 4960:
            d = min(0.14 + 0.01 * (k - 4960) / 5, 0.99)
        else:
            d = max(0.04 - 0.0005 * (4925 - k) / 5, 0.001) if k <= 4925 else 0.12
        out[(k, "put")] = -d
    out.update({(k, "put"): -abs(v) for k, v in overrides.items()})
    return out


_BOUNDED_PCS = {"SHORT_PUT_DELTA": 0.10, "LONG_PUT_METHOD": "PREMIUM", "LONG_PUT_VALUE": 0.10}
_BOUNDS = {"SHORT_PUT_DELTA_MIN": 0.05, "SHORT_PUT_DELTA_MAX": 0.11}
_VIX = 60.0   # rich enough mids that a 0.10 premium wing exists beyond every short tried here


def _sold_put(deltas: dict, bounded: bool = True, harness_kw=None, **params):
    chain = ScriptedChain(deltas=_put_deltas(deltas), t0="09:31")
    definition = dict(_BOUNDED_PCS, **(_BOUNDS if bounded else {}))
    definition.update(params)
    probe = _probe("pcs", harness_kw={"chain": chain, **(harness_kw or {})}, probe_kw={"vix": _VIX},
                   **definition)
    assert probe.error is None, probe.error
    if probe.returned_none:
        return None
    assert probe.problems == []
    (sold,) = _legs(probe, "sell", "put")
    return sold


def test_delta_bounds_sell_the_in_bounds_strike_nearest_the_target():
    deltas = {4955: 0.13, 4950: 0.115, 4945: 0.098, 4940: 0.08, 4935: 0.06, 4930: 0.045}
    assert _sold_put(deltas) == 4945
    assert _sold_put(deltas, bounded=False) == 4945   # slack bounds: the same strike as without them


def test_delta_bounds_skip_a_nearest_strike_above_the_max():
    deltas = {4950: 0.112, 4945: 0.086}   # 4950 is nearer the 0.10 target but above MAX 0.11
    assert _sold_put(deltas) == 4945
    assert _sold_put(deltas, bounded=False) == 4950


def test_the_max_delta_bound_is_inclusive():
    assert _sold_put({4950: 0.11, 4945: 0.07}) == 4950
    assert _sold_put({4950: 0.1101, 4945: 0.07}) == 4945


def test_the_min_delta_bound_is_inclusive_and_nothing_inside_means_no_order():
    above = {4955: 0.13, 4950: 0.12, 4945: 0.115, 4940: 0.112, 4935: 0.111}
    assert _sold_put({**above, 4930: 0.05}) == 4930
    assert _sold_put({**above, 4930: 0.0499}) is None


def test_with_nothing_in_bounds_the_entry_waits_for_a_strike_to_move_inside():
    above = {4955: 0.13, 4950: 0.12, 4945: 0.115, 4940: 0.112, 4935: 0.111}
    deltas = _put_deltas(above)
    deltas[(4930, "put")] = lambda k: -0.0499 if k < 2 else -0.05
    code = _code("pcs", ENTRY_TIME_START="09:31", ENTRY_TIME_END="09:37", **_BOUNDED_PCS, **_BOUNDS)
    result = Harness(code, chain=ScriptedChain(deltas=deltas, t0="09:31")).run(
        [flat_session("2025-03-04", SPX, vix=_VIX)])
    assert result.errors == []
    (trade,) = result.trades
    assert trade.opened_at == "09:33:00"
    assert [l for l in trade.legs if l["direction"] == "short"][0]["strike"] == 4930
    assert [e for e in result.events if e["kind"] == "open" and e["time"] < "09:33:00"] == []


class _NoChainAt(Harness):
    """ctx.option_chain() is None at the given seconds while find_strike_by_delta still answers."""

    def __init__(self, code, dark, **kw):
        self.dark = set(dark)
        super().__init__(code, **kw)

    def py_chain(self):
        if self._tick is not None and self._tick.sec in self.dark:
            return None
        return super().py_chain()


def test_a_missing_chain_while_the_target_strike_is_out_of_bounds_is_no_order_not_an_error():
    deltas = _put_deltas({4950: 0.112, 4945: 0.086})
    code = _code("pcs", ENTRY_TIME_START="09:31", ENTRY_TIME_END="09:37", **_BOUNDED_PCS, **_BOUNDS)
    dark = [9 * 3600 + 31 * 60, 9 * 3600 + 32 * 60]
    result = _NoChainAt(code, dark, chain=ScriptedChain(deltas=deltas, t0="09:31")).run(
        [flat_session("2025-03-04", SPX, vix=_VIX)])
    assert result.errors == []
    (trade,) = result.trades
    assert trade.opened_at == "09:33:00"
    assert [l for l in trade.legs if l["direction"] == "short"][0]["strike"] == 4945


def _sold_put_near_the_money(overrides: dict, **params):
    """Scripted |delta| 0.80 at and above 4990, 0.05 below 4980 (none near 0.30-0.46) plus ``overrides``."""
    deltas = {(k, "put"): -(0.80 if k >= 4990 else 0.05) for k in _PUT_STRIKES}
    deltas.update({(k, "put"): -v for k, v in overrides.items()})
    definition = {"LONG_PUT_METHOD": "PREMIUM", "LONG_PUT_VALUE": 0.50, **params}
    probe = _probe("pcs", harness_kw={"chain": ScriptedChain(deltas=deltas)}, probe_kw={"vix": _VIX}, **definition)
    assert probe.error is None and not probe.returned_none and probe.problems == [], probe
    (sold,) = _legs(probe, "sell", "put")
    return sold


def test_a_max_only_bound():
    # slack: the target strike is inside, the same trade as without a bound
    slack = {4985: 0.30, 4980: 0.25}
    assert _sold_put_near_the_money(slack, SHORT_PUT_DELTA=0.30) == 4985
    assert _sold_put_near_the_money(slack, SHORT_PUT_DELTA=0.30, SHORT_PUT_DELTA_MAX=0.45) == 4985
    # binding: the strike nearest the 0.44 target is 0.46 (above MAX 0.45); the next one, 0.40, is sold
    binding = {4985: 0.46, 4980: 0.40}
    assert _sold_put_near_the_money(binding, SHORT_PUT_DELTA=0.44) == 4985
    assert _sold_put_near_the_money(binding, SHORT_PUT_DELTA=0.44, SHORT_PUT_DELTA_MAX=0.45) == 4980


def test_ic_with_call_bounds_only_keeps_the_put_side_unchanged():
    calls = {(k, "call"): (0.30 if k < 5050 else 0.02) for k in range(4700, 5305, 5)}
    calls.update({(5050, "call"): 0.112, (5055, "call"): 0.086})
    params = {"SHORT_PUT_DELTA": 0.10, "SHORT_CALL_DELTA": 0.10, "WING_WIDTH": 10}
    plain = _probe("ic", harness_kw={"chain": ScriptedChain(deltas=calls)}, probe_kw={"vix": _VIX}, **params)
    bounded = _probe("ic", harness_kw={"chain": ScriptedChain(deltas=calls)}, probe_kw={"vix": _VIX},
                     SHORT_CALL_DELTA_MAX=0.11, **params)
    assert _legs(plain, "sell", "put") == _legs(bounded, "sell", "put")
    assert _legs(plain, "sell", "call") == [5050] and _legs(bounded, "sell", "call") == [5055]
    code = _code("ic", SHORT_CALL_DELTA_MAX=0.11, **params)
    assert 'short_put = ctx.find_strike_by_delta("put", SHORT_PUT_DELTA)' in code
    assert 'short_call = _bounded_strike(ctx, "call", SHORT_CALL_DELTA, 0.0, SHORT_CALL_DELTA_MAX)' in code
    assert "SHORT_CALL_DELTA_MAX = 0.11\n" in code and "SHORT_CALL_DELTA_MIN" not in code


def test_the_bounded_strike_helper_is_a_pure_builder_read():
    probe = _sold_put({4950: 0.112, 4945: 0.086}, harness_kw={"strict_builders": True})
    assert probe == 4945


@pytest.mark.parametrize("params,needle", [
    ({"SHORT_PUT_DELTA": 0.10, "SHORT_PUT_DELTA_MIN": 0.12}, "SHORT_PUT_DELTA_MIN=0.12 is above the target"),
    ({"SHORT_PUT_DELTA": 0.10, "SHORT_PUT_DELTA_MAX": 0.09}, "SHORT_PUT_DELTA_MAX=0.09 is below the target"),
    ({"SHORT_PUT_DELTA_MIN": 0.2, "SHORT_PUT_DELTA_MAX": 0.1}, "is above SHORT_PUT_DELTA_MAX=0.1"),
    # no target set: the catalog default 0.20 must be inside the bounds
    ({"SHORT_PUT_DELTA_MAX": 0.15}, "the target SHORT_PUT_DELTA=0.2 (the catalog default)"),
    ({"SHORT_PUT_DELTA": 0.30, "SHORT_PUT_DELTA_MAX": 0.45, "SHORT_DELTA_STOP": 0.45}, "SHORT_DELTA_STOP=0.45"),
    ({"SHORT_PUT_DELTA": 0.10, "SHORT_PUT_DELTA_MIN": 0.05, "LONG_PUT_METHOD": "DELTA", "LONG_PUT_VALUE": 0.06},
     "LONG_PUT_VALUE=0.06"),
    ({"SHORT_PUT_DELTA_MAX": 1.5}, "SHORT_PUT_DELTA_MAX=1.5 is not a delta fraction"),
])
def test_delta_bounds_that_cannot_hold_are_fatal(params, needle):
    problems = validate_definition({"signal_type": "time", "STRUCTURE": "pcs", **params})
    assert any(needle in p for p in problems), problems
    with pytest.raises(StrategyDefinitionError):
        _code("pcs", **params)


@pytest.mark.parametrize("params", [
    {"SHORT_PUT_DELTA": 0.30, "SHORT_PUT_DELTA_MAX": 0.45, "SHORT_DELTA_STOP": 0.46},
    {"SHORT_PUT_DELTA": 0.10, "SHORT_PUT_DELTA_MIN": 0.05, "LONG_PUT_METHOD": "DELTA", "LONG_PUT_VALUE": 0.04},
    {"SHORT_PUT_DELTA": 0.10, "SHORT_PUT_DELTA_MIN": 0.10, "SHORT_PUT_DELTA_MAX": 0.10},
    {"SHORT_PUT_DELTA_MIN": 0.20},
])
def test_delta_bounds_that_hold_are_valid(params):
    assert validate_definition({"signal_type": "time", "STRUCTURE": "pcs", **params}) == []


def _without_timestamp(code: str) -> list[str]:
    return [ln for ln in code.splitlines() if not ln.startswith("# Generated:")]


@pytest.mark.parametrize("structure,params,name", [
    ("pcs", {"SHORT_CALL_DELTA_MAX": 0.3}, "SHORT_CALL_DELTA_MAX"),
    ("put_debit_spread", {"SHORT_PUT_DELTA_MIN": 0.1}, "SHORT_PUT_DELTA_MIN"),
    ("long_strangle", {"SHORT_CALL_DELTA_MIN": 0.1}, "SHORT_CALL_DELTA_MIN"),
    ("short_butterfly", {"SHORT_PUT_DELTA_MAX": 0.3}, "SHORT_PUT_DELTA_MAX"),
])
def test_a_delta_bound_on_a_strike_not_sold_by_delta_has_no_effect(structure, params, name):
    definition = {"signal_type": "time", "STRUCTURE": structure, **params}
    assert validate_definition(definition) == []
    assert any(w.startswith(name) and "no effect" in w for w in definition_warnings(definition))
    assert _without_timestamp(_code(structure, **params)) == _without_timestamp(_code(structure))


# ---------------------------------------------------------------------------
# G4: fly body by delta (WhisperTrades Center Call / Put Target Delta)
# ---------------------------------------------------------------------------


def _fly(structure: str, deltas: dict, spx: float = 5002.6, **params):
    chain = ScriptedChain(deltas=deltas)
    probe = _probe(structure, harness_kw={"chain": chain}, probe_kw={"spx": spx}, **params)
    assert probe.error is None and not probe.returned_none and probe.problems == [], probe
    return probe


def test_center_call_delta_puts_the_butterfly_body_at_that_call_delta():
    deltas = {(4995, "call"): 0.56, (5000, "call"): 0.512, (5005, "call"): 0.47}
    probe = _fly("short_butterfly", deltas, SPREAD_WIDTH_PCT=2, CENTER_CALL_DELTA=0.51)
    assert _legs(probe, "sell", "call") == [5000] and _legs(probe, "sell", "put") == [5000]
    (wing_put,), (wing_call,) = _legs(probe, "buy", "put"), _legs(probe, "buy", "call")
    assert abs((5000 - wing_put) - 100) <= 5 and abs((wing_call - 5000) - 100) <= 5   # 2 % from the body
    plain = _fly("short_butterfly", deltas, SPREAD_WIDTH_PCT=2)
    assert _legs(plain, "sell", "call") == [5005] and _legs(plain, "sell", "put") == [5005]


def test_center_put_delta_puts_the_body_at_that_put_delta():
    deltas = {(5000, "put"): -0.488, (5005, "put"): -0.53}
    probe = _fly("short_butterfly", deltas, SPREAD_WIDTH_PCT=2, CENTER_PUT_DELTA=0.49)
    assert _legs(probe, "sell", "call") == [5000] and _legs(probe, "sell", "put") == [5000]


def test_center_delta_straddle_wings_are_measured_from_the_body():
    deltas = {(4995, "call"): 0.56, (5000, "call"): 0.512, (5005, "call"): 0.47}
    probe = _fly("short_straddle", deltas, WING_WIDTH=25, CENTER_CALL_DELTA=0.51)
    assert _legs(probe, "sell", "call") == [5000] and _legs(probe, "sell", "put") == [5000]
    assert _legs(probe, "buy", "put") == [4975] and _legs(probe, "buy", "call") == [5025]


def test_a_center_delta_body_without_a_chain_waits_for_the_next_tick():
    code = _code("short_butterfly", WING_WIDTH=25, CENTER_CALL_DELTA=0.51, ENTRY_TIME_START="12:03",
                 ENTRY_TIME_END="12:10")
    s = session("2025-03-04", [("09:30", SPX), ("16:00", SPX)], no_chain=["12:03"])
    result = Harness(code).run([s])
    assert result.errors == []
    (trade,) = result.trades
    assert trade.opened_at == "12:04:00"
    assert 'body = ctx.find_strike_by_delta("call", CENTER_CALL_DELTA)' in code
    assert "CENTER_CALL_DELTA = 0.51\n" in code


def test_no_center_delta_keeps_the_atm_body():
    for structure in ("short_butterfly", "short_straddle"):
        code = _code(structure, WING_WIDTH=25)
        builder = code[code.index("def build_" + structure):code.index("def _manage")]
        assert "body = ctx.atm_strike()" in builder and "CENTER_" not in code


@pytest.mark.parametrize("params,needle", [
    ({"CENTER_CALL_DELTA": 0.51, "CENTER_PUT_DELTA": 0.49}, "are both set"),
    ({"CENTER_CALL_DELTA": 0.3, "SHORT_DELTA_STOP": 0.6}, "SHORT_DELTA_STOP=0.6"),    # the put side is ~0.7
    ({"CENTER_CALL_DELTA": 0.51, "SHORT_DELTA_STOP": 0.51}, "SHORT_DELTA_STOP=0.51"),
    ({"CENTER_CALL_DELTA": 0.3, "LONG_CALL_METHOD": "DELTA", "LONG_CALL_VALUE": 0.35}, "LONG_CALL_VALUE=0.35"),
    ({"CENTER_CALL_DELTA": 0.3, "LONG_PUT_METHOD": "DELTA", "LONG_PUT_VALUE": 0.75}, "LONG_PUT_VALUE=0.75"),
])
def test_center_delta_validation(params, needle):
    definition = {"signal_type": "time", "STRUCTURE": "short_butterfly", "WING_WIDTH": 25, **params}
    assert any(needle in p for p in validate_definition(definition)), validate_definition(definition)


def test_center_delta_that_holds_is_valid_and_off_fly_it_has_no_effect():
    fly = {"signal_type": "time", "STRUCTURE": "short_butterfly", "WING_WIDTH": 25}
    assert validate_definition(dict(fly, CENTER_CALL_DELTA=0.51, SHORT_DELTA_STOP=0.6)) == []
    assert validate_definition(dict(fly, CENTER_CALL_DELTA=0.3, LONG_PUT_METHOD="DELTA", LONG_PUT_VALUE=0.65)) == []
    ic = {"signal_type": "time", "STRUCTURE": "ic"}
    assert validate_definition(dict(ic, CENTER_CALL_DELTA=0.51)) == []
    assert any(w.startswith("CENTER_CALL_DELTA") and "no effect" in w
               for w in definition_warnings(dict(ic, CENTER_CALL_DELTA=0.51)))
    assert _without_timestamp(_code("ic", CENTER_CALL_DELTA=0.51)) == _without_timestamp(_code("ic"))


# ---------------------------------------------------------------------------
# Shared helpers emitted for what the strategy uses (fidelity review: 24 KB headroom)
# ---------------------------------------------------------------------------


def _helper(code: str, name: str) -> str:
    start = code.index("def %s(" % name)
    end = code.find("\ndef ", start + 1)
    return code[start:] if end < 0 else code[start:end + 1]


def test_the_bounded_strike_helper_seeds_its_best_before_the_loop():
    """Fidelity nit: bg / bd were first bound inside the loop (only short-circuiting kept the
    first comparison from reading them)."""
    helper = _helper(_code("pcs", SHORT_PUT_DELTA=0.10, SHORT_PUT_DELTA_MAX=0.11), "_bounded_strike")
    assert helper.index("    best, bg, bd = None, 0.0, 0.0\n") < helper.index("    for o in chain:")
    assert "_bounded_strike" not in _code("pcs", SHORT_PUT_DELTA=0.10)  # only with a bound set


_WING_CASES = [
    ("pcs", {}, ["WIDTH"]),
    ("pcs", {"LONG_PUT_METHOD": "DELTA", "LONG_PUT_VALUE": 0.05}, ["DELTA"]),
    ("pcs", {"LONG_PUT_METHOD": "PREMIUM", "LONG_PUT_VALUE": 0.40}, ["PREMIUM"]),
    ("ic", {"SPREAD_WIDTH_PCT": 0.2}, ["WIDTH"]),
    ("ic", {"LONG_PUT_METHOD": "DELTA", "LONG_PUT_VALUE": 0.05, "WING_WIDTH": 10}, ["WIDTH", "DELTA"]),
    ("ic", {"LONG_PUT_METHOD": "PREMIUM", "LONG_PUT_VALUE": 0.40, "LONG_CALL_METHOD": "DELTA",
            "LONG_CALL_VALUE": 0.05}, ["DELTA", "PREMIUM"]),
]


@pytest.mark.parametrize("structure,params,methods", _WING_CASES)
def test_the_wing_helper_carries_only_the_methods_in_use_and_finds_the_same_wings(structure, params, methods):
    """The shared _wing carries the gap code of the wing methods the strategy uses only (one
    method: no dispatch at all). Put back the helper with every method and the builder still
    returns the same legs and price, at several spots and times."""
    from backend.engine_parts import WING_HELPER

    code = _code(structure, **params)
    helper = _helper(code, "_wing")
    assert ("o.delta" in helper) == ("DELTA" in methods) and ("o.mid" in helper) == ("PREMIUM" in methods)
    assert ('method ==' in helper) == (len(methods) > 1)
    full = code.replace(helper, WING_HELPER)
    assert full != code and len(full) > len(code)
    for spx, mtc in ((5000.0, 330), (4987.5, 200), (5012.0, 60)):
        kw = {"spx": spx, "minutes_to_close": mtc, "vix": 30.0}
        a = Harness(code).probe_builder("build_" + structure, **kw)
        b = Harness(full).probe_builder("build_" + structure, **kw)
        assert not a.returned_none and a.problems == []
        assert (a.legs, a.price, a.effect) == (b.legs, b.price, b.effect)


def test_structures_without_wings_emit_no_wing_helper():
    assert "def _wing(" not in _code("long_straddle")


@pytest.mark.parametrize("structure,params,methods", _WING_CASES)
def test_a_standalone_builder_carries_the_same_helpers_as_the_script(structure, params, methods):
    """emit_builder on its own (with_helpers left on) prepends the _wing the script would carry,
    and _bounded_strike only with a delta bound; with_helpers=False is the bare builder."""
    from backend.engine_parts import emit_builder

    code = _code(structure, **params)
    alone = emit_builder(structure, params, 1)
    assert _helper(alone, "_wing") == _helper(code, "_wing")
    assert "_bounded_strike" not in alone
    bare = emit_builder(structure, params, 1, with_helpers=False)
    assert bare.startswith("def build_%s(ctx):" % structure) and "def _wing(" not in bare
    assert alone.endswith(bare)
    bounded = dict(params, SHORT_PUT_DELTA=0.10, SHORT_PUT_DELTA_MAX=0.11)
    assert "def _bounded_strike(" in emit_builder(structure, bounded, 1)
    assert "def _bounded_strike(" not in emit_builder(structure, bounded, 1, with_helpers=False)


_SHARED = {"signal_type": "orb_dual_side", "STRUCTURE": "short_strangle", "LOWER_STRUCTURE": "short_strangle",
           "UPPER_STRUCTURE": "ic", "WING_WIDTH": 10, "LOWER_RANGE_END": "10:30", "UPPER_RANGE_END": "10:30"}


def test_dual_sides_with_the_same_legs_share_one_builder():
    """A winged short_strangle and an ic on the same settings build the same legs at the same
    price: the code carries one builder and both sides' positions open with it (as one builder
    already backs every label of a side), which the fidelity review's largest dual-side
    definitions needed to fit the 24 KB limit."""
    code = generate_strategy_code("t_shared", _SHARED)
    assert code.count("def build_") == 1 and "build_ic" not in code
    assert "# build_short_strangle also opens the ic positions (the same legs and price).\n" in code
    assert 'ctx.open_trade("upper", build_short_strangle)' in code
    assert 'ctx.open_trade("lower", build_short_strangle)' in code
    # the shared builder is exactly what the ic's own builder returns
    alone = generate_strategy_code("t_ic", {"signal_type": "time", "STRUCTURE": "ic", "WING_WIDTH": 10})
    for spx, mtc in ((5000.0, 330), (5021.0, 120)):
        a = Harness(code).probe_builder("build_short_strangle", spx=spx, minutes_to_close=mtc)
        b = Harness(alone).probe_builder("build_ic", spx=spx, minutes_to_close=mtc)
        assert not a.returned_none and (a.legs, a.price, a.effect) == (b.legs, b.price, b.effect)
    # breakdown at 10:40 (lower), breakout at 11:30 (upper): each side opens its position
    path = [("09:30", 5000), ("10:30", 5005), ("10:50", 4985), ("11:20", 4990), ("11:40", 5025), ("16:00", 5025)]
    result = Harness(code).run([session("2025-03-04", path)])
    assert result.errors == [] and [t.label for t in result.trades] == ["lower", "upper"]
    for t in result.trades:
        assert sorted((a, s) for a, s, _, _ in t.leg_tuples) == [("buy", "call"), ("buy", "put"),
                                                                 ("sell", "call"), ("sell", "put")]


def test_dual_sides_with_different_legs_keep_their_own_builders():
    code = generate_strategy_code("t_two", dict(_SHARED, UPPER_STRUCTURE="ic", WING_WIDTH=None,
                                                STRANGLE_LONG_VALUE=15, SPREAD_WIDTH=5))
    assert "def build_short_strangle(" in code and "def build_ic(" in code and "also opens" not in code
