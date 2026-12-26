"""Entry filters, entry times and weekdays of generated strategies.

Regressions covered:

* ENTRY-5 (and ORB-8) -- IV rank, GEX and beta weight read ``ctx.state`` keys
  nothing ever wrote (the strategy never entered, silently). GEX, beta weight
  and the IV difference are not available on the 0dtespx platform and are
  rejected with that reason; IV rank now reads the bundled VIX proxy
  (tests/test_strategy_bundled.py).
* ENTRY-10 -- GAP_GATE compared the move from today's open with a percent
  turned into a fraction; it is the opening gap versus the previous close, in
  percent.
* ENTRY-15 -- MOVE_FROM_OPEN_PCT was divided by 100 twice and then compared
  with a percent (0.5 meant 0.005 %).
* ENTRY-13 / ENTRY-22 / ENTRY-26 -- the SMA averaged the ticks of one minute,
  the EMA was per tick (both depended on the tick cadence) and the RSI was not
  Wilder's. They now use completed 1-minute closes (EMA seeded with the SMA
  of its first closes, Wilder smoothing) and are reset every session.
* ENTRY-18 -- entry times were parsed leniently ("3:55 PM" became 09:31,
  "08:45" became 20:45, inverted or out-of-session windows passed); now
  strict, with WhisperTrades 12-hour forms accepted and anything else
  rejected.
* ENTRY-19 -- filters that were never read (PREMIUM_MIN/MAX, VIX_LEVEL_GATE,
  VIX_MOVE_GATE, MOVE_FROM_PRIOR_CLOSE, negative MOVE_FROM_* values) now work.
* ENT-V-M3 / OPT-4 -- DAYS_OF_WEEK decoded "Friday" as Friday + Thursday,
  "THU" as Tuesday and the "TTF" sweep value as Tuesday twice; every input
  form now decodes as written and every catalog sweep value is checked.
  Rework: a compact letter run that names a day twice ("MTWTF", the US
  abbreviation with T for Thursday, or the legacy "TTF") still decoded as
  Mon/Tue/Wed/Fri resp. Tue/Fri, dropping Thursday silently; it is refused
  as ambiguous, pointing at R = Thursday.
* ORB-10 -- MOVE_FROM_TODAY_HIGH / LOW follow WhisperTrades: negative "under
  X % from today's high" (a pullback), positive "over X % from today's low";
  the impossible opposite signs are rejected with a pointer to the orb model.
"""

from __future__ import annotations

import pytest

pytest.importorskip("starlark")

from starlark_harness import Harness, session  # noqa: E402

from backend.param_catalog import (  # noqa: E402
    ALL_PARAMS,
    definition_warnings,
    validate_definition,
    validate_param_value,
)
from backend.signals.schedule import parse_clock_time, parse_days_of_week  # noqa: E402
from backend.starlark_gen import StrategyDefinitionError, generate_strategy_code  # noqa: E402

DAY = "2025-03-04"
FLAT = [("09:30", 5000), ("16:00", 5000)]


def _code(**params) -> str:
    return generate_strategy_code("t_gate", {"signal_type": "time", "STRUCTURE": "ic", **params})


def _first_open(code: str, path=FLAT, *, harness=None, **session_kw):
    result = Harness(code, **(harness or {})).run([session(DAY, path, **session_kw)])
    assert result.errors == [], result.errors
    return result.trades[0].opened_at if result.trades else None


# ---------------------------------------------------------------------------
# platform-unavailable features
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("params", [
    {"IV_DIFF_MIN": 5},
    {"GEX_ENABLED": True}, {"GEX_ENABLED": True, "GEX_MIN": 1},
    {"BETA_WEIGHT_ENABLED": True}, {"signal_type": "gex"}, {"signal_type": "beta"},
])
def test_iv_difference_gex_and_beta_are_rejected_as_unavailable(params):
    # IV rank is supported through the bundled VIX proxy (tests/test_strategy_bundled.py)
    with pytest.raises(StrategyDefinitionError, match="not available on the 0dtespx platform"):
        _code(**params)
    assert any("not available on the 0dtespx platform" in p
               for p in validate_definition({"signal_type": "time", "STRUCTURE": "ic", **params}))


def test_neutral_values_of_unavailable_features_are_accepted():
    code = _code(IV_RANK_MIN=0, IV_RANK_MAX=100, IV_DIFF_MIN=0, GEX_ENABLED=False, BETA_WEIGHT_ENABLED=False)
    assert "iv_rank" not in code and "gex" not in code and "beta" not in code
    # an IV rank band of 0 to 100 never binds: it needs no bundled market data
    assert "IV_RANK" not in code and "_md_load" not in code
    # a sub-parameter of a switched-off feature has no effect (reported, not rejected)
    assert validate_definition({"signal_type": "time", "STRUCTURE": "ic", "GEX_MIN": 3}) == []
    problems = definition_warnings({"signal_type": "time", "STRUCTURE": "ic", "GEX_MIN": 3})
    assert any("GEX_MIN=3 has no effect (GEX_ENABLED is off)" in p for p in problems)


@pytest.mark.parametrize("params", [{"MOVE_FROM_PRIOR_HIGH": 0.5}, {"MOVE_FROM_CLOSE": 0.5},
                                    {"CIC_ENABLED": True}, {"DTE": 1}, {"FREQUENCY": "WEEKLY"},
                                    {"SAME_DAY_REENTRY": True}, {"MAX_WEEKLY_TRADES": 2}])
def test_other_inexpressible_settings_are_rejected(params):
    with pytest.raises(StrategyDefinitionError):
        _code(**params)


# ---------------------------------------------------------------------------
# gap and moves (percent units)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("prev_close,params,trades", [
    (4950, {"GAP_GATE": 0.5}, True),                      # +1.01 % gap, any direction
    (4950, {"GAP_GATE": 2.0}, False),
    (4950, {"GAP_GATE": 0.5, "GAP_DIR": "up"}, True),
    (4950, {"GAP_GATE": 0.5, "GAP_DIR": "down"}, False),
    (5050, {"GAP_GATE": 0.5, "GAP_DIR": "down"}, True),   # -0.99 % gap
    (5050, {"GAP_GATE": -0.5}, True),                     # negative = gap down of at least 0.5 %
    (4950, {"GAP_GATE": -0.5}, False),
    (5050, {"GAP_GATE": 0.5}, True),
    (5010, {"GAP_GATE": 0.5}, False),                     # -0.2 %
    (4990, {"GAP_DIR": "up"}, True),                      # any gap up
    (5010, {"GAP_DIR": "up"}, False),
])
def test_gap_is_measured_against_the_previous_close_in_percent(prev_close, params, trades):
    """The path is flat at the open price all day: the old move-from-open
    measure was 0 here, so no gap filter could ever pass."""
    opened = _first_open(_code(**params), FLAT, prev_close=prev_close)
    assert (opened is not None) == trades
    if trades:
        assert opened == "09:45:00"


def test_gap_up_with_a_negative_threshold_is_contradictory():
    with pytest.raises(StrategyDefinitionError, match="contradicts GAP_DIR=up"):
        _code(GAP_GATE=-0.5, GAP_DIR="up")


RISE = [("09:30", 5000), ("10:30", 5030), ("16:00", 5030)]   # +0.1 % every 10 minutes
FALL = [("09:30", 5000), ("10:30", 4970), ("16:00", 4970)]


@pytest.mark.parametrize("name", ["MOVE_FROM_OPEN_PCT", "MOVE_FROM_OPEN"])
def test_move_from_open_is_a_signed_percent(name):
    # +0.5 % = 5025 at 10:20
    assert _first_open(_code(**{name: 0.5}), RISE) == "10:20:00"
    assert _first_open(_code(**{name: 0.5}), FALL) is None
    assert _first_open(_code(**{name: -0.5}), FALL) == "10:20:00"
    # 0.5 means 0.5 %, not 0.005 %: a 0.1 % drift never passes
    assert _first_open(_code(**{name: 0.5}), [("09:30", 5000), ("16:00", 5005)]) is None


def test_the_two_move_from_open_spellings_must_agree():
    with pytest.raises(StrategyDefinitionError, match="same filter"):
        _code(MOVE_FROM_OPEN=0.5, MOVE_FROM_OPEN_PCT=0.3)


def test_move_from_prior_close():
    assert _first_open(_code(MOVE_FROM_PRIOR_CLOSE=1.0), FLAT, prev_close=4940) == "09:45:00"
    assert _first_open(_code(MOVE_FROM_PRIOR_CLOSE=1.0), FLAT, prev_close=4990) is None
    assert _first_open(_code(MOVE_FROM_PRIOR_CLOSE=-1.0), FLAT, prev_close=5060) == "09:45:00"


# ---------------------------------------------------------------------------
# G1: WhisperTrades Min / Max % From Open and % From Close (the prior close)
# ---------------------------------------------------------------------------

_EARLY = {"ENTRY_TIME_START": "09:31", "ENTRY_TIME_END": "09:37"}


def _at(spx: float, open_: float = 5000.0):
    """Open at ``open_`` (09:30), then ``spx`` from 09:31 all day."""
    return [("09:30", open_), ("09:31", spx), ("16:00", spx)]


@pytest.mark.parametrize("bounds,spx,opens", [
    # a move exactly at a bound passes; just outside it does not
    ({"MOVE_FROM_OPEN_MAX": -0.2}, 4990.0, True), ({"MOVE_FROM_OPEN_MAX": -0.2}, 4990.5, False),
    ({"MOVE_FROM_OPEN_MIN": 0.3}, 5015.0, True), ({"MOVE_FROM_OPEN_MIN": 0.3}, 5014.5, False),
    # a band: both edges in, just beyond either out, the middle in
    ({"MOVE_FROM_OPEN_MIN": -2.0, "MOVE_FROM_OPEN_MAX": 2.0}, 4900.0, True),
    ({"MOVE_FROM_OPEN_MIN": -2.0, "MOVE_FROM_OPEN_MAX": 2.0}, 5100.0, True),
    ({"MOVE_FROM_OPEN_MIN": -2.0, "MOVE_FROM_OPEN_MAX": 2.0}, 4899.5, False),
    ({"MOVE_FROM_OPEN_MIN": -2.0, "MOVE_FROM_OPEN_MAX": 2.0}, 5100.5, False),
    ({"MOVE_FROM_OPEN_MIN": -2.0, "MOVE_FROM_OPEN_MAX": 2.0}, 5000.0, True),
    # MIN == MAX is a legal (exact) band
    ({"MOVE_FROM_OPEN_MIN": 0.2, "MOVE_FROM_OPEN_MAX": 0.2}, 5010.0, True),
    ({"MOVE_FROM_OPEN_MIN": 0.2, "MOVE_FROM_OPEN_MAX": 0.2}, 5010.5, False),
])
def test_move_from_open_bounds_are_inclusive(bounds, spx, opens):
    opened = _first_open(_code(**_EARLY, **bounds), _at(spx))
    assert (opened == "09:31:00") if opens else (opened is None)


@pytest.mark.parametrize("bounds,spx,opens", [
    # 0.00 % is a real bound: at or below the prior close (the legacy 0 = off could not say it)
    ({"MOVE_FROM_PRIOR_CLOSE_MAX": 0.0}, 5000.0, True), ({"MOVE_FROM_PRIOR_CLOSE_MAX": 0.0}, 4990.0, True),
    ({"MOVE_FROM_PRIOR_CLOSE_MAX": 0.0}, 5000.5, False),
    ({"MOVE_FROM_PRIOR_CLOSE_MIN": -1.0}, 4950.0, True), ({"MOVE_FROM_PRIOR_CLOSE_MIN": -1.0}, 4949.5, False),
    ({"MOVE_FROM_PRIOR_CLOSE_MIN": 0.0}, 5000.0, True), ({"MOVE_FROM_PRIOR_CLOSE_MIN": 0.0}, 4999.5, False),
])
def test_move_from_prior_close_bounds_are_inclusive_and_zero_is_a_bound(bounds, spx, opens):
    # the open differs from the prior close so the two references cannot be confused
    opened = _first_open(_code(**_EARLY, **bounds), _at(spx, open_=5020.0), prev_close=5000.0)
    assert (opened == "09:31:00") if opens else (opened is None)


def test_a_prior_close_bound_without_a_prior_close_never_enters():
    code = _code(**_EARLY, MOVE_FROM_PRIOR_CLOSE_MAX=0.0)
    assert _first_open(code, _at(4990.0), no_prev_close=True) is None
    assert _first_open(code, _at(4990.0)) == "09:31:00"   # control: the same day with a prior close


def test_the_move_band_is_checked_on_every_tick():
    path = [("09:30", 5000), ("09:31", 4880), ("09:33", 4880), ("09:34", 4950), ("16:00", 4950)]
    code = _code(**_EARLY, MOVE_FROM_OPEN_MIN=-2.0, MOVE_FROM_OPEN_MAX=2.0)
    assert _first_open(code, path) == "09:34:00"


def test_move_bounds_validation():
    base = {"signal_type": "time", "STRUCTURE": "ic"}
    (problem,) = validate_definition(dict(base, MOVE_FROM_OPEN_MIN=0.5, MOVE_FROM_OPEN_MAX=0.2))
    assert problem == "MOVE_FROM_OPEN_MIN=0.5 is above MOVE_FROM_OPEN_MAX=0.2: no move can pass."
    with pytest.raises(StrategyDefinitionError, match="no move can pass"):
        _code(MOVE_FROM_PRIOR_CLOSE_MIN=0.1, MOVE_FROM_PRIOR_CLOSE_MAX=0.0)
    assert validate_definition(dict(base, MOVE_FROM_OPEN_MIN=0.2, MOVE_FROM_OPEN_MAX=0.2)) == []
    assert validate_definition(dict(base, MOVE_FROM_PRIOR_CLOSE_MAX=0.0)) == []
    # the bounds are live module constants, only the ones that are set
    code = _code(MOVE_FROM_OPEN_MAX=-0.2)
    assert "MOVE_FROM_OPEN_MAX = -0.2\n" in code and "ctx.cmp(mo, MOVE_FROM_OPEN_MAX) > 0" in code
    assert "MOVE_FROM_OPEN_MIN" not in code and "prev_spx_close" not in code
    for name in ("MOVE_FROM_OPEN_MIN", "MOVE_FROM_OPEN_MAX", "MOVE_FROM_PRIOR_CLOSE_MIN", "MOVE_FROM_PRIOR_CLOSE_MAX"):
        spec = ALL_PARAMS[name]
        assert spec["default"] is None and spec["unit"] == "percent" and spec["section"] == "Entry Filters"
        assert (spec["min_value"], spec["max_value"], spec["step"]) == (-10.0, 10.0, 0.05)
        assert (spec["sweep_min"], spec["sweep_max"], spec["sweep_step"]) == (-1.0, 1.0, 0.25)
    for name in ("MOVE_FROM_OPEN", "MOVE_FROM_OPEN_PCT", "MOVE_FROM_PRIOR_CLOSE"):
        assert ALL_PARAMS[name].get("deprecated") is True and "sweep_min" not in ALL_PARAMS[name]


@pytest.mark.parametrize("legacy,folded", [
    ({"MOVE_FROM_OPEN_PCT": -0.2}, {"MOVE_FROM_OPEN_MAX": -0.2}),
    ({"MOVE_FROM_OPEN": 0.3}, {"MOVE_FROM_OPEN_MIN": 0.3}),
    ({"MOVE_FROM_PRIOR_CLOSE": 0}, {}),
    ({"MOVE_FROM_PRIOR_CLOSE": -1.0}, {"MOVE_FROM_PRIOR_CLOSE_MAX": -1.0}),
    ({"MOVE_FROM_PRIOR_CLOSE": 0.5}, {"MOVE_FROM_PRIOR_CLOSE_MIN": 0.5}),
    # agreeing names fold silently
    ({"MOVE_FROM_OPEN_PCT": -0.2, "MOVE_FROM_OPEN_MAX": -0.2}, {"MOVE_FROM_OPEN_MAX": -0.2}),
    ({"MOVE_FROM_OPEN": 0.3, "MOVE_FROM_OPEN_PCT": 0.3}, {"MOVE_FROM_OPEN_MIN": 0.3}),
])
def test_legacy_move_names_fold_into_the_bounds(legacy, folded):
    from backend.param_catalog import canonicalise_definition

    assert canonicalise_definition(legacy) == folded


@pytest.mark.parametrize("params", [
    {"MOVE_FROM_OPEN_PCT": -0.2, "MOVE_FROM_OPEN_MAX": -0.3},   # another value for the same bound
    {"MOVE_FROM_OPEN_PCT": -0.2, "MOVE_FROM_OPEN_MIN": -1.0},   # the other bound is set too
    {"MOVE_FROM_PRIOR_CLOSE": 0.5, "MOVE_FROM_PRIOR_CLOSE_MIN": 0.4},
])
def test_a_legacy_move_name_that_conflicts_with_the_bounds_is_fatal(params):
    from backend.param_catalog import canonicalise_definition

    legacy = next(n for n in params if n in ("MOVE_FROM_OPEN_PCT", "MOVE_FROM_PRIOR_CLOSE"))
    assert legacy in canonicalise_definition(params)   # kept, not silently dropped
    problems = validate_definition({"signal_type": "time", "STRUCTURE": "ic", **params})
    assert any(all(n in p for n in params) and "conflicts" in p for p in problems), problems
    with pytest.raises(StrategyDefinitionError, match="conflicts"):
        _code(**params)


@pytest.mark.parametrize("legacy,new", [
    ({"MOVE_FROM_OPEN_PCT": -0.2}, {"MOVE_FROM_OPEN_MAX": -0.2}),
    ({"MOVE_FROM_OPEN_PCT": 0.3}, {"MOVE_FROM_OPEN_MIN": 0.3}),
    ({"MOVE_FROM_PRIOR_CLOSE": -1.0}, {"MOVE_FROM_PRIOR_CLOSE_MAX": -1.0}),
])
def test_a_legacy_row_and_its_re_encoding_trade_identically(legacy, new):
    """Entering, blocked and at-the-bound sessions give the same trades (no behaviour change)."""
    bound = next(iter(new.values()))
    days = [_at(5000.0 * (1 + bound / 100.0)), _at(5000.0 * (1 + 2 * bound / 100.0)), _at(5000.0 * (1 - bound / 100.0))]
    for path in days:
        kw = {"prev_close": 5000.0}
        a = _first_open(_code(**_EARLY, **legacy), [(t, p if t != "09:30" else 5000.0) for t, p in path], **kw)
        b = _first_open(_code(**_EARLY, **new), [(t, p if t != "09:30" else 5000.0) for t, p in path], **kw)
        assert a == b


def test_an_optimizer_sweep_point_with_a_legacy_name_gets_the_bound():
    """Sweep points are merged into the base and go through generate_strategy_code, which folds."""
    base = {"signal_type": "time", "STRUCTURE": "ic"}
    code = generate_strategy_code("sweep", {**base, "MOVE_FROM_OPEN_PCT": 0.25})
    assert "MOVE_FROM_OPEN_MIN = 0.25\n" in code and "ctx.cmp(mo, MOVE_FROM_OPEN_MIN) < 0" in code


def test_move_from_close_stays_rejected_and_points_at_the_prior_close_bounds():
    problems = validate_definition({"signal_type": "time", "STRUCTURE": "ic", "MOVE_FROM_CLOSE": 0.5})
    assert any("MOVE_FROM_PRIOR_CLOSE_MIN" in p and "MOVE_FROM_PRIOR_CLOSE_MAX" in p
               and "previous session's close" in p for p in problems), problems


PULLBACK = [("09:30", 5000), ("10:00", 5050), ("11:00", 5020), ("16:00", 5020)]


def test_move_from_today_high_is_a_pullback_from_the_session_high():
    # high 5050 at 10:00; -0.3 % = 5034.85, reached at ~10:31
    opened = _first_open(_code(MOVE_FROM_TODAY_HIGH=-0.3), PULLBACK)
    assert opened is not None and "10:30:00" <= opened <= "10:32:00"
    assert _first_open(_code(MOVE_FROM_TODAY_HIGH=-0.3), RISE) is None
    with pytest.raises(StrategyDefinitionError, match="MOVE_FROM_TODAY_HIGH=0.3 asks for SPX"):
        _code(MOVE_FROM_TODAY_HIGH=0.3)


def test_move_from_today_low_is_a_bounce_from_the_session_low():
    bounce = [("09:30", 5000), ("10:00", 4950), ("11:00", 4980), ("16:00", 4980)]
    opened = _first_open(_code(MOVE_FROM_TODAY_LOW=0.3), bounce)
    assert opened is not None and "10:29:00" <= opened <= "10:31:00"
    assert _first_open(_code(MOVE_FROM_TODAY_LOW=0.3), FALL) is None
    with pytest.raises(StrategyDefinitionError, match="MOVE_FROM_TODAY_LOW=-0.3 asks for SPX"):
        _code(MOVE_FROM_TODAY_LOW=-0.3)


# ---------------------------------------------------------------------------
# VIX
# ---------------------------------------------------------------------------

VIX_PATH = [("09:30", 14), ("11:00", 20), ("16:00", 20)]


def test_vix_band_level_and_moves():
    assert _first_open(_code(VIX_MIN=16), FLAT, vix=VIX_PATH) == "10:00:00"   # 14 -> 20 over 90 min
    assert _first_open(_code(VIX_MAX=15), FLAT, vix=VIX_PATH) == "09:45:00"
    assert _first_open(_code(VIX_MAX=14.5), FLAT, vix=[("09:30", 15), ("16:00", 15)]) is None
    assert _first_open(_code(VIX_LEVEL_GATE=18), FLAT, vix=VIX_PATH) == "10:30:00"
    # VOL_MOVE_PCT: |VIX - open| / open >= 20 % (14 -> 16.8 at 10:12)
    assert _first_open(_code(VOL_MOVE_PCT=20), FLAT, vix=VIX_PATH) == "10:12:00"
    # VIX_MOVE_GATE: signed points from the VIX open
    assert _first_open(_code(VIX_MOVE_GATE=3), FLAT, vix=VIX_PATH) == "10:15:00"
    assert _first_open(_code(VIX_MOVE_GATE=-1), FLAT, vix=VIX_PATH) is None
    with pytest.raises(StrategyDefinitionError, match="VIX_MIN=30 must be below VIX_MAX=20"):
        _code(VIX_MIN=30, VIX_MAX=20)


def test_iv_model_trades_its_default_gate_or_refuses_an_explicitly_open_one():
    """ENTRY-23: a bare iv row gets the model's VIX band (the builder seeds the same),
    each bound unless written; one whose VIX gate is off is refused instead of
    trading as a fixed-time entry."""
    assert validate_definition({"signal_type": "iv", "STRUCTURE": "ic"}) == []
    bare = generate_strategy_code("t", {"signal_type": "iv", "STRUCTURE": "ic"})
    assert "VIX_MIN = 15.0" in bare and "VIX_MAX = 35.0" in bare
    assert _first_open(bare, FLAT, vix=VIX_PATH) == "09:45:00"                 # VIX 14.07 at 09:45 < 15
    assert _first_open(bare, FLAT, vix=[("09:30", 14), ("16:00", 14)]) is None
    assert any("needs an active VIX gate" in p
               for p in validate_definition({"signal_type": "iv", "STRUCTURE": "ic", "VIX_MIN": 0, "VIX_MAX": 100}))
    # VIX_MAX=100 opens only the cap: the default floor stays
    uncapped = generate_strategy_code("t", {"signal_type": "iv", "STRUCTURE": "ic", "VIX_MAX": 100})
    assert "VIX_MIN = 15.0" in uncapped and "VIX_MAX" not in uncapped
    code = generate_strategy_code("t", {"signal_type": "iv", "STRUCTURE": "ic", "VIX_MIN": 16})
    assert "VIX_MIN = 16.0" in code and "VIX_MAX = 35.0" in code  # the other bound keeps its default
    assert _first_open(code, FLAT, vix=VIX_PATH) == "10:00:00"


# ---------------------------------------------------------------------------
# moving averages and RSI on completed 1-minute closes
# ---------------------------------------------------------------------------

WAVE = [("09:30", 5000), ("10:00", 5012), ("10:20", 4995), ("10:50", 5020), ("11:30", 4990),
        ("12:30", 5015), ("14:00", 4998), ("16:00", 5006)]


def _minute_closes(s) -> list[float]:
    """Last price of every completed minute (the last minute is still open at the end)."""
    closes: dict[int, float] = {}
    for t in s.ticks:
        if t.spx is not None:
            closes[t.sec // 60] = t.spx
    keys = sorted(closes)
    return [closes[k] for k in keys[:-1]]


def _ema(closes, n):
    e = sum(closes[:n]) / n
    for c in closes[n:]:
        e = e + 2.0 / (n + 1.0) * (c - e)
    return e


def _wilder_rsi(closes, n):
    ch = [b - a for a, b in zip(closes, closes[1:])]
    ag = sum(max(c, 0) for c in ch[:n]) / n
    al = sum(max(-c, 0) for c in ch[:n]) / n
    for c in ch[n:]:
        ag = (ag * (n - 1) + max(c, 0)) / n
        al = (al * (n - 1) + max(-c, 0)) / n
    return 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)


@pytest.mark.parametrize("step_s", [60, 1])
def test_indicators_match_reference_values_from_minute_closes(step_s):
    code = _code(EMA_ENABLED=True, EMA_LENGTH=21, EMA_PRICE_MODE="PRICE_ABOVE_EMA", SMA_ENABLED=True,
                 SMA_LENGTH=10, SMA_PRICE_MODE="PRICE_BELOW_SMA", RSI_ENABLED=True, RSI_PERIOD=14,
                 RSI_MODE="ABOVE_LEVEL", RSI_LEVEL=99)
    s = session(DAY, WAVE, step_s=step_s, end="12:00" if step_s == 1 else "16:00")
    result = Harness(code).run([s])
    assert result.errors == []
    closes = _minute_closes(s)
    state = result.states[DAY]
    assert state["ema"] == pytest.approx(_ema(closes, 21), abs=1e-6)
    assert state["sma"] == pytest.approx(sum(closes[-10:]) / 10, abs=1e-6)
    assert state["rsi"] == pytest.approx(_wilder_rsi(closes, 14), abs=1e-6)


def test_indicators_do_not_depend_on_the_tick_cadence():
    """1-second ticks and one tick per minute (taken at :59, so both see the
    same minute closes) give the same cross in the same minute."""
    code = _code(EMA_ENABLED=True, EMA_LENGTH=5, EMA_PRICE_MODE="EMA_CROSS_UP")
    fine = Harness(code).run([session(DAY, WAVE, step_s=1, end="11:00")])
    coarse = Harness(code).run([session(DAY, WAVE, step_s=60, start="09:30:59", end="11:00")])
    assert fine.errors == [] and coarse.errors == []
    assert fine.trades and len(fine.trades) == len(coarse.trades) == 1
    # the cross after the 10:20 low: acted on at the next minute's first tick
    assert fine.trades[0].opened_at[:5] == coarse.trades[0].opened_at[:5]


@pytest.mark.parametrize("mode,first", [("PRICE_ABOVE_SMA", True), ("PRICE_BELOW_SMA", False)])
def test_price_versus_sma(mode, first):
    up = [("09:30", 5000), ("16:00", 5060)]
    opened = _first_open(_code(SMA_ENABLED=True, SMA_LENGTH=10, SMA_PRICE_MODE=mode), up)
    assert (opened is not None) == first


def test_ma_settings_without_a_mode_are_reported():
    problems = definition_warnings({"signal_type": "trend", "STRUCTURE": "ic", "EMA_ENABLED": True,
                                    "EMA_PRICE_MODE": "NONE"})
    assert any("EMA_PRICE_MODE=NONE has no effect" in p for p in problems)
    problems = definition_warnings({"signal_type": "time", "STRUCTURE": "ic", "RSI_PERIOD": 7})
    assert any("RSI_PERIOD has no effect: RSI_ENABLED is false" in p for p in problems)


# ---------------------------------------------------------------------------
# premium bounds
# ---------------------------------------------------------------------------


def test_premium_min_and_max_bound_the_priced_order():
    base = Harness(_code()).probe_builder("build_ic")
    assert not base.returned_none and base.price > 0
    low = Harness(_code(PREMIUM_MIN=base.price + 0.05)).probe_builder("build_ic")
    assert low.returned_none
    high = Harness(_code(PREMIUM_MAX=base.price - 0.05)).probe_builder("build_ic")
    assert high.returned_none
    inside = Harness(_code(PREMIUM_MIN=base.price - 0.05, PREMIUM_MAX=base.price + 0.05)).probe_builder("build_ic")
    assert inside.price == base.price
    with pytest.raises(StrategyDefinitionError, match="PREMIUM_MIN=2 must be below PREMIUM_MAX=1"):
        _code(PREMIUM_MIN=2, PREMIUM_MAX=1)


# ---------------------------------------------------------------------------
# entry times and weekdays
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text,minute", [
    ("09:45", 585), ("9:45", 585), ("10:00:00", 600), ("3:55 PM", 955), ("3:55pm", 955),
    ("10:15 a.m.", 615), ("03:56", 956), ("01:30", 810), ("12:00", 720), ("09:30", 571),
])
def test_entry_times_accept_24_hour_and_whispertrades_forms(text, minute):
    assert parse_clock_time(text) == minute
    assert validate_param_value("ENTRY_TIME_START", text)


@pytest.mark.parametrize("text", ["12.00", "8:45", "08:45", "16:00", "16:30", "4:30 PM", "12:00:30", "1200",
                                  "", "noon", "25:00", "10:60"])
def test_invalid_entry_times_are_rejected(text):
    assert parse_clock_time(text) is None
    assert not validate_param_value("ENTRY_TIME_START", text)
    with pytest.raises(StrategyDefinitionError):
        _code(ENTRY_TIME_START=text) if text else _code(ENTRY_TIME_START="x")


def test_twelve_hour_window_reaches_the_platform_in_24_hour_form():
    code = _code(ENTRY_TIME_START="10:00 AM", ENTRY_TIME_END="3:30 PM")
    assert 'PLATFORM_ENTRY_WINDOW = {"start": "10:00", "end": "15:30"}' in code


@pytest.mark.parametrize("value,days", [
    (["Monday", "Wednesday", "Friday"], [0, 2, 4]), (["MON", "WED", "FRI"], [0, 2, 4]),
    ("MON,WED,FRI", [0, 2, 4]), ("Mon Wed Fri", [0, 2, 4]), ("MWF", [0, 2, 4]),
    ("TRF", [1, 3, 4]), ("Friday", [4]), ("Thursday", [3]), ("THU", [3]), ("TU TH", [1, 3]),
    ("Thurs", [3]), ("TU", [1]), ("MTWRF", [0, 1, 2, 3, 4]), (["Tuesday"], [1]),
])
def test_days_of_week_decode_as_written(value, days):
    """Regression ENTRY-26: "Friday" was letter-scanned into Friday + Thursday."""
    assert parse_days_of_week(value) == days
    code = _code(DAYS_OF_WEEK=value)
    assert "_ALLOWED_WEEKDAYS = [%s]" % ", ".join(str(d) for d in days) in code


@pytest.mark.parametrize("value", ["Fridays", "XYZ", "", [], ["Funday"], "Saturday", ["SUN"]])
def test_invalid_or_weekend_days_are_rejected(value):
    with pytest.raises(StrategyDefinitionError, match="DAYS_OF_WEEK"):
        _code(DAYS_OF_WEEK=value)
    assert not validate_param_value("DAYS_OF_WEEK", value)


@pytest.mark.parametrize("value", ["MTWTF", "TTF", "TT", "M T W T F", "MTWTF,", ["M", "T", "W", "T", "F"],
                                   "Tue, T", "MWFM"])
def test_ambiguous_repeated_day_letters_are_refused(value):
    """Review ENT-V-M3/OPT-4 residual: "MTWTF" became Mon/Tue/Wed/Fri, "TTF" Tue/Fri, silently."""
    from backend.param_catalog import normalise_param_value

    assert parse_days_of_week(value) is None
    assert not validate_param_value("DAYS_OF_WEEK", value)
    assert normalise_param_value("DAYS_OF_WEEK", value) == value  # left for validation to report
    problems = validate_definition({"signal_type": "time", "STRUCTURE": "ic", "DAYS_OF_WEEK": value})
    assert len(problems) == 1 and "DAYS_OF_WEEK" in problems[0], problems
    assert "ambiguous" in problems[0] and "R = Thursday" in problems[0] and "MTWRF" in problems[0]
    with pytest.raises(StrategyDefinitionError, match="R = Thursday"):
        _code(DAYS_OF_WEEK=value)


def test_unambiguous_letters_and_names_still_decode():
    """Repeated whole day names are harmless; letters alone follow WhisperTrades (R = Thursday)."""
    assert parse_days_of_week(["Monday", "Monday", "Thu"]) == [0, 3]
    assert parse_days_of_week("MTWRF") == [0, 1, 2, 3, 4]
    assert parse_days_of_week("T") == [1] and parse_days_of_week("R") == [3]
    assert validate_definition({"signal_type": "time", "STRUCTURE": "ic", "DAYS_OF_WEEK": "MTWRF"}) == []


def test_weekday_mask_reaches_the_platform_window_and_the_day_filter():
    code = _code(DAYS_OF_WEEK="TRF")
    assert '"days": [1, 3, 4]' in code
    monday = Harness(code).run([session("2025-03-03", FLAT)])
    tuesday = Harness(code).run([session("2025-03-04", FLAT)])
    assert monday.trades == [] and len(tuesday.trades) == 1


def test_every_catalog_sweep_value_is_valid_and_generates():
    """Every swept value of every entry setting is one the generator accepts."""
    for name, definition in ALL_PARAMS.items():
        if definition.get("group") != "entry" or definition.get("support") != "strategy":
            continue
        for value in definition.get("sweep_values") or []:
            assert validate_param_value(name, value), (name, value)
    for value in ALL_PARAMS["DAYS_OF_WEEK"]["sweep_values"]:
        assert parse_days_of_week(value), value
        _code(DAYS_OF_WEEK=value)
    for name in ("ENTRY_TIME_START", "ENTRY_TIME_END", "ORB_RANGE_END", "ORB_FIRST_BAR", "ORB_FADE_BEFORE",
                 "LOWER_RANGE_END", "UPPER_RANGE_END"):
        for value in ALL_PARAMS[name].get("sweep_values") or []:
            assert parse_clock_time(value) is not None, (name, value)


def test_days_of_week_sweep_values_normalise_to_distinct_weekday_sets():
    """OPT-4: THU hashed like TUE and TTF meant Tuesday twice, so sweep points collided."""
    from backend.param_catalog import normalise_param_value

    values = ALL_PARAMS["DAYS_OF_WEEK"]["sweep_values"]
    decoded = [tuple(normalise_param_value("DAYS_OF_WEEK", v)) for v in values]
    assert len(set(decoded)) == len(values)
    assert dict(zip(values, decoded))["THU"] == ("Thursday",)
    assert dict(zip(values, decoded))["TRF"] == ("Tuesday", "Thursday", "Friday")
    assert "TTF" not in values
