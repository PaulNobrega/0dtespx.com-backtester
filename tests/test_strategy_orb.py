"""Opening-range entry models (orb, orb_fade, orb_dual_side) on the mock platform.

Regressions covered:

* ORB-2 -- the dual-side gate never required a trigger (it entered at 09:45
  every day). A side now opens a position only on its confirmation count of
  candle closes beyond its level, and its state is reset every session.
* ORB-3 -- dual-side FIRST_BAR was used as the range start (an inverted
  ``ctx.between("10:05", "10:00")`` for the known-good settings) and trigger
  caps of 0 became 1. The range is 09:31..RANGE_END, FIRST_BAR is the first
  judged candle close, 0 = unlimited.
* ORB-5 -- the traded direction ignored the structure (a pcs sold into a
  breakdown, a ccs into a downside fade). It follows the structure's bias
  (lower/upside fade -> bearish, upper/downside fade -> bullish); a
  contradicting ORB_DIRECTION is rejected.
* ORB-6 -- fades were measured from the opposite boundary and fired while the
  range was still forming.
* ORB-7 -- "confirmation candles" counted 1-second ticks (a 4-second poke was a
  breakout) and the candle-size parameters were ignored.
* ORB-12 / ORB-M1 -- catalog and entry-model defaults disagreed (ORB_RANGE_END
  09:45 vs 10:30; the dual model lost both sides), so import and UI rows
  differed. The model's own defaults now apply and the catalog agrees.
* ORB-13 / ORB-21 -- ignored ORB parameters (ORB_ENABLED, ORB_TIME_START,
  ORB_HIGH_PCT in one branch, confirmation on fades) and dead emission; every
  ORB parameter now changes the code or is reported as having no effect.
* ORB-14 -- invalid or inverted windows generated never-trading code; they
  are rejected with the reason.
* ORB-19 -- confirmations were skipped (not reset) on ticks where a VIX gate
  returned first; tracking now runs before any gate.
* ORB-18 / ORB-DESIGN-1 -- no ``ctx.between`` anywhere and identical results
  under every undocumented platform behaviour (state persistence, session
  start, strike lookup, inverted-between handling, 1 s / 60 s ticks).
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
from backend.signals.entrymodels import ENTRY_MODELS, STRUCTURES  # noqa: E402
from backend.starlark_gen import StrategyDefinitionError, generate_strategy_code  # noqa: E402

DAY = "2025-03-04"

#: Range 09:31-10:30 tops out near 5004, then a clean break higher.
UP = [("09:30", 5000), ("10:30", 5004), ("10:45", 5030), ("16:00", 5030)]
#: The mirror image: a clean break lower.
DOWN = [("09:30", 5000), ("10:30", 4996), ("10:45", 4970), ("16:00", 4970)]
#: Range 4990-5010, then the day stays inside it.
INSIDE = [("09:30", 5000), ("10:00", 5010), ("10:30", 4990), ("12:00", 5005), ("14:00", 4995),
          ("16:00", 5000)]

#: Every undocumented platform behaviour the generated code must not depend on.
VARIANTS = [
    {},
    {"state_mode": "persist", "call_session_start": False},
    {"state_mode": "persist", "call_session_start": True},
    {"between_mode": "raise"},
    {"find_strike_at": "exact"},
    {"find_strike_at": "outward"},
]


def _code(**params) -> str:
    return generate_strategy_code("t_orb", params)


def _run(code: str, path, *, harness=None, **session_kw):
    result = Harness(code, **(harness or {})).run([session(DAY, path, **session_kw)])
    assert result.errors == [], result.errors
    assert result.misuse == [], result.misuse
    return result


def _opens(result) -> list[tuple[str, str]]:
    return [(t.label, t.opened_at) for t in result.trades]


def _sides(trade) -> set[str]:
    return {leg[1] for leg in trade.leg_tuples}


# ---------------------------------------------------------------------------
# single opening range: breakout follows the structure's bias
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("variant", VARIANTS)
def test_up_breakout_opens_a_bullish_structure_on_the_first_candle_close_beyond(variant):
    result = _run(_code(signal_type="orb", STRUCTURE="pcs"), UP, harness=variant)
    # range high ~5004 (to 10:29), padding 0.1 %: the 10:30-10:34 candle closes
    # at ~5010.9 > 5009.0, so the signal exists from 10:35.
    assert _opens(result) == [("primary", "10:35:00")]
    assert result.states[DAY]["orb_high"] == pytest.approx(5003.93, abs=0.01)


@pytest.mark.parametrize("variant", VARIANTS)
def test_down_breakdown_opens_a_bearish_structure(variant):
    result = _run(_code(signal_type="orb", STRUCTURE="ccs"), DOWN, harness=variant)
    assert _opens(result) == [("primary", "10:35:00")]
    assert _sides(result.trades[0]) == {"call"}


def test_breakouts_against_the_structure_are_not_traded():
    assert _run(_code(signal_type="orb", STRUCTURE="pcs"), DOWN).trades == []
    assert _run(_code(signal_type="orb", STRUCTURE="ccs"), UP).trades == []
    assert _run(_code(signal_type="orb", STRUCTURE="call_debit_spread"), DOWN).trades == []
    assert _run(_code(signal_type="orb", STRUCTURE="put_debit_spread"), UP).trades == []


@pytest.mark.parametrize("structure", ["ic", "short_strangle", "long_straddle"])
def test_neutral_structures_trade_either_break(structure):
    for path in (UP, DOWN):
        assert _opens(_run(_code(signal_type="orb", STRUCTURE=structure), path)) == [("primary", "10:35:00")]


@pytest.mark.parametrize("structure", ["pcs", "ccs", "ic"])
def test_inside_day_never_enters(structure):
    assert _run(_code(signal_type="orb", STRUCTURE=structure), INSIDE).trades == []
    assert _run(_code(signal_type="orb_fade", STRUCTURE=structure), INSIDE).trades == []


def test_one_second_ticks_give_the_same_entries():
    code = _code(signal_type="orb", STRUCTURE="pcs")
    fine = _run(code, UP, step_s=1, end="11:30")
    coarse = _run(code, UP, end="11:30")
    assert _opens(fine) == _opens(coarse) == [("primary", "10:35:00")]


def test_a_four_second_poke_above_the_range_is_not_a_breakout():
    """Regression ORB-3: confirmation counted ticks, not candle closes."""
    code = _code(signal_type="orb", STRUCTURE="pcs", ORB_CONFIRMATION_CANDLES=1)
    poke = [("09:30", 5000), ("10:40:10", 5000), ("10:40:12", 5030), ("10:40:14", 5000), ("16:00", 5000)]
    assert _run(code, poke, step_s=1, end="11:00").trades == []
    held = [("09:30", 5000), ("10:40:10", 5000), ("10:40:12", 5030), ("16:00", 5030)]
    assert _opens(_run(code, held, step_s=1, end="11:00")) == [("primary", "10:45:00")]


def test_confirmation_counts_consecutive_candle_closes_and_resets_inside():
    """Two closes beyond are required; a close back inside resets the count."""
    reset = [("09:30", 5000), ("10:30", 4999.5), ("10:34", 4995), ("10:35", 4999.5), ("10:39", 5001),
             ("10:40", 5000), ("10:44", 4995), ("10:45", 5000), ("10:49", 5001), ("16:00", 5001)]
    two = _code(signal_type="orb", STRUCTURE="ccs", ORB_CONFIRMATION_CANDLES=2, ORB_PADDING_PCT=0)
    assert _run(two, reset).trades == []
    one = _code(signal_type="orb", STRUCTURE="ccs", ORB_CONFIRMATION_CANDLES=1, ORB_PADDING_PCT=0)
    assert _opens(_run(one, reset)) == [("primary", "10:35:00")]
    held = [("09:30", 5000), ("10:30", 4999.5), ("10:34", 4995), ("16:00", 4990)]
    assert _opens(_run(two, held)) == [("primary", "10:40:00")]


def test_candle_size_sets_when_a_break_is_judged():
    code = _code(signal_type="orb", STRUCTURE="pcs", ORB_CANDLE_MINUTES=15, ORB_PADDING_PCT=0)
    # 15-minute candles from 10:30: the first close is 10:44 (~5028)
    assert _opens(_run(code, UP)) == [("primary", "10:45:00")]


def test_range_ignores_ticks_after_its_end_and_tracking_survives_failing_gates():
    """ORB-18: the range is built from 09:31 whatever the gates say (here VIX
    is below VIX_MIN until 10:01) and is frozen at ORB_RANGE_END."""
    path = [("09:30", 5000), ("09:40", 5020), ("10:00", 5000), ("10:30", 5004), ("10:45", 5030),
            ("16:00", 5030)]
    vix = [("09:30", 10), ("10:00", 10), ("10:01", 20), ("16:00", 20)]
    code = _code(signal_type="orb", STRUCTURE="pcs", VIX_MIN=15)
    for variant in VARIANTS:
        result = _run(code, path, harness=variant, vix=vix)
        assert result.states[DAY]["orb_high"] == pytest.approx(5020.0)
        # 5020 * 1.001 = 5025.02: first close beyond is 10:44 (~5028.3)
        assert _opens(result) == [("primary", "10:45:00")]
    assert "ctx.between" not in code


def test_entry_window_bounds_the_signal():
    code = _code(signal_type="orb", STRUCTURE="pcs", ENTRY_TIME_START="11:00")
    assert _opens(_run(code, UP)) == [("primary", "11:00:00")]  # signal holds, entry waits
    # 0.2 % padding: the first close beyond (10:39, ~5019.6 > 5013.9) gives a 10:40 signal
    code = _code(signal_type="orb", STRUCTURE="pcs", ORB_PADDING_PCT=0.2, ENTRY_TIME_END="10:40")
    assert _run(code, UP).trades == []                          # end is exclusive
    code = _code(signal_type="orb", STRUCTURE="pcs", ORB_PADDING_PCT=0.2, ENTRY_TIME_END="10:41")
    assert _opens(_run(code, UP)) == [("primary", "10:40:00")]


# ---------------------------------------------------------------------------
# fades
# ---------------------------------------------------------------------------


def test_fade_of_an_up_extension_opens_a_bearish_structure():
    result = _run(_code(signal_type="orb_fade", STRUCTURE="ccs"), UP)
    # 0.4 % above the range high (5003.93 * 1.004 = 5023.95): the 10:40-10:44 candle
    assert _opens(result) == [("primary", "10:45:00")]
    assert _sides(result.trades[0]) == {"call"}


def test_fade_of_a_down_extension_opens_a_bullish_structure():
    result = _run(_code(signal_type="orb_fade", STRUCTURE="pcs"), DOWN)
    assert _opens(result) == [("primary", "10:45:00")]
    assert _run(_code(signal_type="orb_fade", STRUCTURE="pcs"), UP).trades == []


def test_fade_is_measured_from_the_broken_boundary():
    """Regression ORB-8: (spx - low) / low faded a 0.04 % poke over a wide range."""
    wide = [("09:30", 5000), ("09:45", 5020), ("10:00", 4980), ("10:29", 5000), ("10:30", 5000),
            ("10:50", 5022), ("16:00", 5022)]
    assert _run(_code(signal_type="orb_fade", STRUCTURE="ccs"), wide).trades == []


def test_fade_waits_for_the_completed_range_and_stops_at_fade_before():
    """Regression ORB-10: a spike inside the range was faded at once."""
    spike = [("09:30", 5000), ("09:50", 5040), ("10:10", 5000), ("16:00", 5000)]
    assert _run(_code(signal_type="orb_fade", STRUCTURE="ccs"), spike).trades == []
    late = _code(signal_type="orb_fade", STRUCTURE="ccs", ORB_FADE_BEFORE="10:40")
    assert _run(late, UP).trades == []


# ---------------------------------------------------------------------------
# dual-range ORB
# ---------------------------------------------------------------------------

#: Breakdown below the 09:31-10:30 low, then a breakout above the high.
DUAL = [("09:30", 5000), ("10:30", 4999), ("10:45", 4985), ("11:15", 4999), ("12:00", 5020),
        ("16:00", 5020)]


def _dual(**params) -> str:
    base = {"signal_type": "orb_dual_side", "STRUCTURE": "pcs", "LOWER_STRUCTURE": "ccs"}
    base.update(params)
    return generate_strategy_code("t_dual", base)


@pytest.mark.parametrize("variant", VARIANTS)
def test_dual_side_opens_each_side_with_its_own_structure(variant):
    result = _run(_dual(), DUAL, harness=variant)
    assert _opens(result) == [("lower", "10:35:00"), ("upper", "11:20:00")]
    lower, upper = result.trades
    assert _sides(lower) == {"call"} and lower.effect == "credit"    # ccs on the breakdown
    assert _sides(upper) == {"put"} and upper.effect == "credit"     # pcs on the breakout


def test_dual_side_one_second_ticks_match():
    code = _dual()
    assert _opens(_run(code, DUAL, step_s=1, end="12:00")) == _opens(_run(code, DUAL, end="12:00"))


REPEAT = [("09:30", 5000), ("10:30", 4999), ("10:40", 4990), ("11:00", 5005), ("11:20", 4990),
          ("11:40", 5005), ("12:00", 4990), ("16:00", 4990)]


@pytest.mark.parametrize("cap,expected", [(1, ["lower"]), (2, ["lower", "lower_2"]),
                                          (0, ["lower", "lower_2", "lower_3"])])
def test_dual_side_trigger_caps_zero_is_unlimited(cap, expected):
    code = _dual(STRUCTURE="ccs", ENABLE_UPPER=False, MAX_LOWER_TRIGGERS=cap, MAX_VALID_TRIGGERS=0)
    assert [t.label for t in _run(code, REPEAT).trades] == expected


def test_dual_side_combined_cap():
    code = _dual(MAX_LOWER_TRIGGERS=3, MAX_UPPER_TRIGGERS=3, MAX_VALID_TRIGGERS=1)
    assert [t.label for t in _run(code, DUAL).trades] == ["lower"]


def test_dual_side_first_bar_delays_the_first_judged_close():
    code = _dual(ENABLE_UPPER=False, STRUCTURE="ccs", LOWER_FIRST_BAR="10:45")
    # closes at 10:35 / 10:40 are not judged; 10:45 (close of 10:40-10:44) is
    assert _opens(_run(code, DUAL)) == [("lower", "10:45:00")]


#: The ORB-3 shape (the specification's LOWER_RANGE_END 10:00 / LOWER_FIRST_BAR 10:05): the
#: range low is 4990 (09:45); a dip to 4980 at 10:02 falls between the range end and the
#: first judged close; the 10:05 and 10:10 closes (4985, 4986) are below the range low.
RANGE_THEN_GAP = [("09:30", 5000), ("09:45", 4990), ("09:59", 5000), ("10:02", 4980), ("10:04", 4985),
                  ("10:09", 4986), ("10:15", 5000), ("16:00", 5000)]


@pytest.mark.parametrize("variant", VARIANTS)
def test_dual_side_range_runs_from_0931_to_range_end_and_first_bar_only_delays_judging(variant):
    """Regression ORB-3: the lower range was the inverted window ctx.between("10:05", "10:00").

    The range is 09:31 .. LOWER_RANGE_END (the 10:02 dip is not part of it, or the closes
    at 4985/4986 would not be beyond it); LOWER_FIRST_BAR 10:05 is the first judged close.
    """
    spec = dict(ENABLE_UPPER=False, STRUCTURE="ccs", LOWER_RANGE_END="10:00", LOWER_FIRST_BAR="10:05",
                LOWER_CANDLE_CLOSE=5, LOWER_PADDING_PCT=0.01, LOWER_CONFIRMATION_CANDLES=2)
    assert validate_definition({"signal_type": "orb_dual_side", **spec}) == []
    assert _opens(_run(_dual(**spec), RANGE_THEN_GAP, harness=variant)) == [("lower", "10:10:00")]
    # a later first judged close moves the entry, never the range: from 10:10 the two
    # closes 10:10 (4986) and 10:15 (5000) are not both below 4990
    assert _run(_dual(**dict(spec, LOWER_FIRST_BAR="10:10")), RANGE_THEN_GAP, harness=variant).trades == []
    # a range ending at 10:05 would take in the 4980 dip: no breakdown
    assert _run(_dual(**dict(spec, LOWER_RANGE_END="10:05", LOWER_FIRST_BAR="10:05")), RANGE_THEN_GAP,
                harness=variant).trades == []


def test_dual_side_streak_resets_on_a_close_inside():
    reset = [("09:30", 5000), ("10:30", 4999.5), ("10:34", 4995), ("10:35", 4999.5), ("10:39", 5001),
             ("10:40", 5000), ("10:44", 4995), ("10:45", 5000), ("10:49", 5001), ("16:00", 5001)]
    two = _dual(STRUCTURE="ccs", ENABLE_UPPER=False, LOWER_CONFIRMATION_CANDLES=2)
    assert _run(two, reset).trades == []
    one = _dual(STRUCTURE="ccs", ENABLE_UPPER=False, LOWER_CONFIRMATION_CANDLES=1, MAX_LOWER_TRIGGERS=2)
    assert _opens(_run(one, reset)) == [("lower", "10:35:00"), ("lower_2", "10:45:00")]


def test_dual_side_state_resets_between_sessions():
    code = _dual()
    days = [session("2025-03-04", DUAL), session("2025-03-05", [(t, p - 100) for t, p in DUAL])]
    a = Harness(code, state_mode="persist", call_session_start=False).run(days)
    b = Harness(code).run(days)
    assert a.errors == [] and b.errors == []
    assert [(t.date, t.label, t.opened_at) for t in a.trades] == [(t.date, t.label, t.opened_at) for t in b.trades]
    assert len(a.on("2025-03-05")) == 2


# ---------------------------------------------------------------------------
# validation: directions, windows, defaults
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("model,structure,direction", [
    ("orb", "ccs", "UP"), ("orb", "pcs", "DOWN"), ("orb", "call_debit_spread", "DOWN"),
    ("orb_fade", "ccs", "DOWN"), ("orb_fade", "pcs", "UP"),
])
def test_direction_contradicting_the_structure_is_rejected(model, structure, direction):
    params = {"signal_type": model, "STRUCTURE": structure, "ORB_DIRECTION": direction}
    with pytest.raises(StrategyDefinitionError, match="contradicts STRUCTURE"):
        generate_strategy_code("t", params)
    assert any("contradicts STRUCTURE" in p for p in validate_definition(params))


def test_direction_restricts_a_neutral_structure_and_both_is_reported_on_a_directional_one():
    code = _code(signal_type="orb", STRUCTURE="ic", ORB_DIRECTION="UP")
    assert _run(code, DOWN).trades == []
    assert _opens(_run(code, UP)) == [("primary", "10:35:00")]
    both = {"signal_type": "orb", "STRUCTURE": "pcs", "ORB_DIRECTION": "BOTH"}
    assert validate_definition(both) == []          # a heads-up, not an error
    assert any("only up breakouts are traded" in p for p in definition_warnings(both))


@pytest.mark.parametrize("params,message", [
    ({"ORB_FIRST_BAR": "10:30", "ORB_RANGE_END": "10:00"}, "opening range is empty"),
    ({"ORB_RANGE_END": "16:30"}, "is not a session time"),
    ({"ORB_RANGE_END": "10.30"}, "is not a session time"),
    ({"ENTRY_TIME_START": "14:00", "ENTRY_TIME_END": "13:00"}, "must be before ENTRY_TIME_END"),
    ({"ORB_RANGE_END": "15:56"}, "can never enter"),
    ({"ORB_TIME_END": "10:00", "ORB_RANGE_END": "10:30"}, "are the same setting and disagree"),
    ({"ORB_CANDLE_MINUTES": 0}, "ORB_CANDLE_MINUTES"),
    ({"ORB_CONFIRMATION_CANDLES": 0}, "ORB_CONFIRMATION_CANDLES"),
])
def test_invalid_orb_windows_and_settings_are_rejected(params, message):
    definition = {"signal_type": "orb", "STRUCTURE": "pcs", **params}
    with pytest.raises(StrategyDefinitionError, match=message):
        generate_strategy_code("t", definition)
    assert any(message in p for p in validate_definition(definition))


@pytest.mark.parametrize("params,message", [
    ({"ORB_FADE_BEFORE": "10:15"}, "must be after the range end"),
    ({"ORB_FADE_PCT": 0}, "ORB_FADE_PCT must be > 0"),
])
def test_invalid_fade_settings_are_rejected(params, message):
    with pytest.raises(StrategyDefinitionError, match=message):
        generate_strategy_code("t", {"signal_type": "orb_fade", "STRUCTURE": "ccs", **params})


@pytest.mark.parametrize("variant", VARIANTS)
def test_dual_side_counter_trend_structures_are_traded_as_written(variant):
    """The specification's starter strategy (orb_vix_pcs_v1) sells a put credit
    spread on the breakdown *and* the breakout, and the known-good platform
    example builds pcs, ccs or ic on either side: a side structure against its
    break is traded as written and reported, not refused."""
    spec = {"signal_type": "orb_dual_side", "STRUCTURE": "pcs"}
    assert validate_definition(spec) == []
    warnings = definition_warnings(spec)
    assert any("Lower side: bullish structure pcs is opened on a breakdown" in w and "counter-trend" in w
               for w in warnings), warnings
    result = _run(generate_strategy_code("t", spec), DUAL, harness=variant)
    assert _opens(result) == [("lower", "10:35:00"), ("upper", "11:20:00")]
    assert all(_sides(t) == {"put"} and t.effect == "credit" for t in result.trades)   # pcs on both
    flipped = {"signal_type": "orb_dual_side", "STRUCTURE": "ccs", "UPPER_STRUCTURE": "ccs"}
    assert any("Upper side: bearish structure ccs is opened on a breakout" in w for w in definition_warnings(flipped))
    result = _run(generate_strategy_code("t", flipped), DUAL, harness=variant)
    assert [(_sides(t), t.label) for t in result.trades] == [({"call"}, "lower"), ({"call"}, "upper")]


@pytest.mark.parametrize("params,message", [
    ({"LOWER_RANGE_END": "09:31"}, "leaves an empty range"),
    ({"ENABLE_LOWER": False, "ENABLE_UPPER": False}, "needs ENABLE_LOWER and/or ENABLE_UPPER"),
    ({"LOWER_STRUCTURE": "put_debit_spread"}, "both be credit or both debit"),
    ({"MAX_LOWER_TRIGGERS": 6}, "MAX_LOWER_TRIGGERS"),
])
def test_invalid_dual_side_settings_are_rejected(params, message):
    definition = {"signal_type": "orb_dual_side", "STRUCTURE": "pcs", "LOWER_STRUCTURE": "ccs", **params}
    with pytest.raises(StrategyDefinitionError, match=message):
        generate_strategy_code("t", definition)


def test_dual_side_settings_without_effect_are_reported():
    definition = {"signal_type": "orb_dual_side", "STRUCTURE": "pcs", "LOWER_STRUCTURE": "ccs",
                  "MAX_DAILY_TRADES": 2, "LOWER_FIRST_BAR": "09:45"}
    assert validate_definition(definition) == []
    problems = definition_warnings(definition)
    assert any("MAX_DAILY_TRADES has no effect on orb_dual_side" in p for p in problems)
    assert any("LOWER_FIRST_BAR=09:45 has no effect" in p for p in problems)


def test_orb_settings_on_another_model_are_reported_as_without_effect():
    definition = {"signal_type": "time", "STRUCTURE": "pcs", "ORB_RANGE_END": "10:00", "ENABLE_LOWER": True}
    assert validate_definition(definition) == []
    problems = definition_warnings(definition)
    assert any("no effect on the time entry model" in p and "ORB_RANGE_END" in p for p in problems)


def test_alias_spellings_mean_the_same_range():
    a = _code(signal_type="orb", STRUCTURE="pcs", ORB_TIME_START="09:31", ORB_TIME_END="10:00", ORB_HIGH_PCT=0.2)
    b = _code(signal_type="orb", STRUCTURE="pcs", ORB_FIRST_BAR="09:31", ORB_RANGE_END="10:00", ORB_PADDING_PCT=0.2)
    strip = lambda c: [ln for ln in c.splitlines() if not ln.startswith("# Generated:")]  # noqa: E731
    assert strip(a) == strip(b)


def test_model_defaults_agree_with_the_catalog_and_validate():
    """ORB-M1: ORB_RANGE_END was 10:00 in the model and 10:30 in the catalog.

    A model's own signal settings agree with the catalog; only the entry
    window and a gate model's default gate are model-specific values."""
    for model in ENTRY_MODELS.values():
        for name, value in model.defaults.items():
            assert validate_param_value(name, value), (model.key, name, value)
            if name in model.gate_defaults or name in ("ENTRY_TIME_START", "ENTRY_TIME_END"):
                continue
            assert ALL_PARAMS[name]["default"] == value, (model.key, name)
    assert ENTRY_MODELS["orb"].defaults["ORB_RANGE_END"] == ALL_PARAMS["ORB_RANGE_END"]["default"] == "10:30"


def test_every_structure_has_a_bias_and_both_orb_models_generate_for_it():
    for key, spec in STRUCTURES.items():
        assert spec.bias in ("bullish", "bearish", "neutral")
        for model in ("orb", "orb_fade"):
            code = generate_strategy_code("t", {"signal_type": model, "STRUCTURE": key})
            assert "_orb_close" in code


def test_every_orb_setting_reaches_the_code_or_is_reported():
    """ORB-13: ORB_ENABLED, ORB_TIME_START and confirmation on fades were ignored."""
    off = {"signal_type": "orb", "STRUCTURE": "pcs", "ORB_ENABLED": False, "ORB_RANGE_END": "10:00"}
    assert "_orb_close" not in generate_strategy_code("t", off)
    assert validate_definition(off) == []
    problems = definition_warnings(off)
    assert any("ORB_ENABLED=false" in p for p in problems)
    assert any("ORB_RANGE_END has no effect while ORB_ENABLED is false" in p for p in problems)
    assert "m >= 600 and m < 630" in _code(signal_type="orb", STRUCTURE="pcs", ORB_TIME_START="10:00")
    fade = _code(signal_type="orb_fade", STRUCTURE="ccs", ORB_CONFIRMATION_CANDLES=2)
    assert "if up >= 2:" in fade
    problems = definition_warnings({"signal_type": "orb_fade", "STRUCTURE": "ccs", "ORB_PADDING_PCT": 0.2})
    assert any("ORB_PADDING_PCT has no effect on the orb_fade entry model" in p for p in problems)


def test_dead_signal_modules_are_gone():
    """ENTRY-25 / CLEAN-4: filters.py, orb_signal.py, registry.py, base.py and
    PARAM_SPECS duplicated (and diverged from) the live generator."""
    import importlib.util

    import backend.signals as signals
    import backend.signals.entrymodels as entrymodels

    for name in ("filters", "orb_signal", "registry", "base"):
        assert importlib.util.find_spec("backend.signals." + name) is None, name
    assert not hasattr(entrymodels, "PARAM_SPECS")
    assert "entry" in signals.__doc__ and "filters" not in signals.__doc__


def test_dual_side_structures_are_validated_like_the_main_structure():
    base = {"signal_type": "orb_dual_side", "STRUCTURE": "pcs", "LOWER_STRUCTURE": "ccs"}
    # the call settings are used by the lower side's ccs: not "no effect"
    assert validate_definition(dict(base, SHORT_CALL_DELTA=0.15, LONG_CALL_VALUE=10)) == []
    assert any("0.2-point call wing" in p for p in validate_definition(dict(base, LONG_CALL_VALUE=0.2)))
    with pytest.raises(StrategyDefinitionError, match="0.2-point call wing"):
        generate_strategy_code("t", dict(base, LONG_CALL_VALUE=0.2))
    code = generate_strategy_code("t", dict(base, SHORT_CALL_DELTA=0.15))
    assert "SHORT_CALL_DELTA = 0.15\n" in code and "SHORT_PUT_DELTA = 0.2\n" in code
    assert 'find_strike_by_delta("call", SHORT_CALL_DELTA)' in code
    assert 'find_strike_by_delta("put", SHORT_PUT_DELTA)' in code


@pytest.mark.parametrize("variant", VARIANTS)
def test_dual_side_never_enters_on_an_inside_day(variant):
    """ORB-2: the dual-side model entered at the first in-window tick every day."""
    inside = [("09:30", 5000), ("10:00", 5010), ("10:15", 4990), ("10:30", 5000), ("16:00", 5000)]
    assert _run(_dual(), inside, harness=variant).trades == []
    assert _run(_dual(), FLAT_DAY, harness=variant).trades == []


FLAT_DAY = [("09:30", 5000), ("16:00", 5000)]


# ---------------------------------------------------------------------------
# ORB_DEBUG_LOG (ORB-18 / ORB-DESIGN-1: the offline-feasible diagnostics)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("params", [
    {"signal_type": "orb", "STRUCTURE": "pcs"},
    {"signal_type": "orb_fade", "STRUCTURE": "ccs"},
])
def test_orb_debug_log_reports_the_range_and_every_judged_candle(params):
    plain = _code(**params)
    debug = _code(**params, ORB_DEBUG_LOG=True)
    assert 'ctx.log("orb_' not in plain and "dbg_range" not in plain
    assert ALL_PARAMS["ORB_DEBUG_LOG"]["default"] is False
    for variant in VARIANTS:
        a, b = _run(plain, UP, harness=variant), _run(debug, UP, harness=variant)
        # diagnostics only: the same trades either way
        assert _opens(a) == _opens(b) and [t.exit_at for t in a.trades] == [t.exit_at for t in b.trades]
        assert a.logs("orb_range") == [] and a.logs("orb_candle") == []
        (rng,) = b.logs("orb_range")
        assert rng["time"] == "10:30:00"
        assert float(rng["fields"]["high"]) >= float(rng["fields"]["low"])
        candles = b.logs("orb_candle")
        # 5-minute candles judged from 10:35 (the 10:30 candle closes then) to 15:55 (the last
        # one closing inside the session)
        assert candles[0]["time"] == "10:35:00" and candles[-1]["time"] == "15:55:00"
        assert len(candles) == ((15 * 60 + 55) - (10 * 60 + 35)) // 5 + 1
        assert {"close", "high", "low", "up_count", "down_count", "signal"} <= set(candles[0]["fields"])


def test_orb_debug_log_on_the_dual_range_model():
    params = {"signal_type": "orb_dual_side", "STRUCTURE": "ic", "LOWER_STRUCTURE": "ccs",
              "UPPER_STRUCTURE": "pcs"}
    plain, debug = _code(**params), _code(**params, ORB_DEBUG_LOG=True)
    a, b = _run(plain, UP), _run(debug, UP)
    assert _opens(a) == _opens(b) == [("upper", "10:35:00")]
    assert a.logs() == [] or not any(e["event"].startswith("orb_") for e in a.logs())
    assert sorted(e["fields"]["side"] for e in b.logs("orb_range")) == ["lower", "upper"]
    upper = [e for e in b.logs("orb_candle") if e["fields"]["side"] == "upper"]
    assert upper[0]["time"] == "10:35:00" and upper[0]["fields"]["count"] == "1"
    assert {"close", "level", "padded", "count", "armed"} <= set(upper[0]["fields"])


def test_orb_debug_log_is_reported_as_without_effect_elsewhere():
    from backend.param_catalog import definition_warnings

    on_time = {"signal_type": "time", "STRUCTURE": "pcs", "ORB_DEBUG_LOG": True}
    assert validate_definition(on_time) == []
    assert any("ORB_DEBUG_LOG" in w and "no effect" in w for w in definition_warnings(on_time))
    # a seeded "off" is harmless anywhere
    assert definition_warnings({"signal_type": "time", "STRUCTURE": "pcs", "ORB_DEBUG_LOG": False}) == []
    assert 'ctx.log("orb_' not in _code(**on_time)
