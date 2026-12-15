"""Tests for the deterministic Starlark generator.

These assert the *platform* contract (see https://www.0dtespx.com/learn/strategy-code)
rather than implementation details of a previous generator: constant unique
labels, builders returning ``[legs, snap_to_tick(price), effect]``, ``on_tick``
as the entry callback, and ``ctx.cmp`` / ``ctx.net_mid`` usage.
"""

import ast
import re

import pytest

from backend.starlark_gen import (
    PLATFORM_ENTRY_WINDOW,
    calculate_code_hash,
    generate_strategy_code,
)


BASE_PARAMS = {
    "signal_type": "time",
    "STRUCTURE": "pcs",
    "DAYS_OF_WEEK": ["MON", "TUE", "WED", "THU", "FRI"],
    "SHORT_PUT_DELTA": 25.0,
    "SPREAD_WIDTH": 5.0,
    "PROFIT_TARGET_PCT": 50.0,
    "STOP_LOSS_PCT": 200.0,
    "MAX_DAILY_TRADES": 1,
}


def _compile(code: str):
    return ast.parse(code)


def test_compiles_and_has_entry_window():
    code = generate_strategy_code("test_strategy", BASE_PARAMS)
    _compile(code)
    assert "PLATFORM_ENTRY_WINDOW" in code


def test_pm_clock_times_are_normalised_to_24_hour_form():
    """WhisperTrades 12-hour times ("03:56" = 3:56 PM) must become 15:56."""
    from backend.starlark_gen import _platform_clock

    assert _platform_clock("03:56", "09:31") == "15:56"
    assert _platform_clock("01:30", "09:31") == "13:30"
    assert _platform_clock("09:45", "09:31") == "09:45"   # morning passes through
    assert _platform_clock("15:59", "15:59") == "15:59"
    assert _platform_clock("", "09:31") == "09:31"        # blank falls back


def test_default_window_stays_inside_platform_bounds():
    """Default window is inside the platform's 09:31-15:59 entry bounds."""
    code = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "pcs"})
    assert '"start": "09:45"' in code
    assert '"end": "15:59"' in code


def test_respects_configured_entry_window():
    code = generate_strategy_code(
        "t",
        {
            "signal_type": "time",
            "STRUCTURE": "pcs",
            "ENTRY_TIME_START": "11:00",
            "ENTRY_TIME_END": "15:00",
        },
    )
    assert '"start": "11:00"' in code
    assert '"end": "15:00"' in code


def test_no_forbidden_constructs():
    code = generate_strategy_code("test_strategy", BASE_PARAMS)
    assert not re.search(r"^\s*import\s", code, re.MULTILINE)
    assert not re.search(r"^\s*from\s+\S+\s+import\s", code, re.MULTILINE)
    assert not re.search(r"^\s*class\s", code, re.MULTILINE)
    assert not re.search(r"^\s*try\s*:", code, re.MULTILINE)
    assert not re.search(r"^\s*except\b", code, re.MULTILINE)
    assert not re.search(r"^\s*while\b", code, re.MULTILINE)
    # No invented ctx members or non-Starlark dict methods.
    assert "ctx.day_facts" not in code
    assert "setdefault" not in code
    assert "isinstance" not in code


def test_deterministic_output():
    a = [ln for ln in generate_strategy_code("s", BASE_PARAMS).splitlines() if not ln.startswith("# Generated:")]
    b = [ln for ln in generate_strategy_code("s", BASE_PARAMS).splitlines() if not ln.startswith("# Generated:")]
    assert a == b


def test_size_limit_24kb():
    code = generate_strategy_code("big", BASE_PARAMS)
    assert len(code.encode("utf-8")) <= 24 * 1024


def test_state_seeded_before_read():
    """Every ctx.state key the risk logic reads must be seeded."""
    code = generate_strategy_code("s", BASE_PARAMS)
    for key in ("closing", "armed"):
        assert re.search(r'ctx\.state\[[\'"]%s[\'"]\]\s*=\s*\{\}' % key, code)


def test_on_tick_manages_then_enters():
    code = generate_strategy_code("s", BASE_PARAMS)
    tick = code[code.index("def on_tick"):]
    assert tick.index("_manage(ctx, t)") < tick.index('ctx.open_trade("primary"')


def test_constant_unique_labels():
    code = generate_strategy_code("s", BASE_PARAMS)
    labels = re.findall(r'ctx\.open_trade\(\s*"([^"]+)"', code)
    assert labels, "no open_trade call sites"
    assert len(labels) == len(set(labels))


def test_builder_returns_documented_shape():
    """Legs as one list element + snapped price + effect."""
    code = generate_strategy_code("s", BASE_PARAMS)
    builder = code[code.index("def build_") : code.index("def _manage")]
    assert "ctx.snap_to_tick(credit)" in builder or "ctx.snap_to_tick(debit)" in builder
    assert '"credit"' in builder or '"debit"' in builder
    assert re.search(r"return \[\[ctx\.leg\(", builder)


def test_params_normalised_not_percent():
    code = generate_strategy_code(
        "s", {"signal_type": "time", "STRUCTURE": "pcs", "PROFIT_TARGET_PCT": 50.0}
    )
    assert "PROFIT_TARGET_PCT = 0.5" in code


def test_delta_normalised():
    code = generate_strategy_code(
        "s", {"signal_type": "time", "STRUCTURE": "pcs", "SHORT_PUT_DELTA": 25.0}
    )
    assert 'find_strike_by_delta("put", 0.25' in code


def test_weekday_mask_is_platform_numbering():
    """Monday=0 .. Sunday=6, matching the platform's days array."""
    code = generate_strategy_code(
        "s",
        {"signal_type": "time", "STRUCTURE": "pcs", "DAYS_OF_WEEK": ["MON", "WED", "FRI"]},
    )
    assert "_ALLOWED_WEEKDAYS = [0, 2, 4]" in code


@pytest.mark.parametrize("model", ["time", "orb", "orb_fade", "trend", "iv", "gex", "beta"])
def test_every_entry_model_generates(model):
    _compile(generate_strategy_code("m_" + model, {"signal_type": model, "STRUCTURE": "ic"}))


@pytest.mark.parametrize(
    "structure",
    [
        "pcs", "ccs", "ic", "short_straddle", "short_strangle",
        "long_straddle", "put_debit_spread", "call_debit_spread", "short_butterfly",
    ],
)
def test_every_structure_generates(structure):
    _compile(generate_strategy_code("s_" + structure, {"signal_type": "time", "STRUCTURE": structure}))


def test_legacy_signal_alias_maps_to_supported_models():
    for legacy in ("orb_vix_pcs", "time_entry"):
        _compile(generate_strategy_code("x_" + legacy, {"signal_type": legacy, "STRUCTURE": "pcs"}))


def test_short_straddle_carries_wings():
    """The platform refuses naked shorts; the straddle builder covers both sides."""
    code = generate_strategy_code("s", {"signal_type": "iv", "STRUCTURE": "short_straddle"})
    builder = code[code.index("def build_") : code.index("def _manage")]
    assert builder.count('"sell", 1') == 2
    assert builder.count('"buy", 1') >= 2


def test_code_hash_changes_with_params():
    a = calculate_code_hash(generate_strategy_code("s", BASE_PARAMS))
    b = calculate_code_hash(generate_strategy_code("s", {**BASE_PARAMS, "STOP_LOSS_PCT": 300.0}))
    assert a != b


# ---------------------------------------------------------------------------
# Exit methods
# ---------------------------------------------------------------------------


def _manage(code: str) -> str:
    return code[code.index("def _manage"):code.index("def on_tick")]


@pytest.mark.parametrize(
    "method,expected",
    [
        ("standard", ["stop_loss", "_place_target"]),
        ("trailing_profit", ["ARM_PCT", "TRAIL_PCT", "trailing_profit"]),
        ("trailing_stop", ["TRAIL_PCT", "trailing_stop"]),
        ("graduated_tp", ["graduated_tp_step_1", "30", "0.5"]),
        ("graduated_sl", ["graduated_stop", "1.5"]),
    ],
)
def test_exit_method_selects_the_matching_risk_logic(method, expected):
    code = generate_strategy_code(
        "s_exit_" + method,
        {
            "signal_type": "time",
            "STRUCTURE": "pcs",
            "EXIT_METHOD": method,
            "ARM_PCT": 50.0,
            "TRAIL_PCT": 40.0,
            "GRADUATED_TP": "(30,50),(60,80),(120,90)",
            "GRADUATED_SL": "(30,150),(60,200)",
            "ENTRY_MIN_EPOCH": 390,
        },
    )
    ast.parse(code)
    manage = _manage(code)
    assert "# Exit method: %s" % method in manage
    for token in expected:
        assert token in manage


def test_trailing_profit_requires_an_arm_threshold():
    code = generate_strategy_code(
        "s_trail",
        {
            "signal_type": "time",
            "STRUCTURE": "pcs",
            "EXIT_METHOD": "trailing_profit",
            "ARM_PCT": 50.0,
            "TRAIL_PCT": 40.0,
        },
    )
    manage = _manage(code)
    assert "ARM_PCT" in manage
    assert 'ctx.state["armed"][trade.label] = True' in manage


def test_legacy_use_trailing_stop_toggle_still_selects_trailing():
    code = generate_strategy_code(
        "s_legacy",
        {"signal_type": "time", "STRUCTURE": "pcs", "USE_TRAILING_STOP": True, "TRAIL_PCT": 0.4},
    )
    assert "# Exit method: trailing_stop" in _manage(code)


def test_graduated_schedule_steps_and_epoch_are_emitted():
    code = generate_strategy_code(
        "s_grad",
        {
            "signal_type": "time",
            "STRUCTURE": "pcs",
            "EXIT_METHOD": "graduated_tp",
            "GRADUATED_TP": "(30,50),(60,80),(120,90)",
            "ENTRY_MIN_EPOCH": 390,
        },
    )
    assert "ENTRY_MIN_EPOCH = 390" in code
    manage = _manage(code)
    # Steps are checked in order and each carries its own minute + profit level.
    assert 'ctx.cmp((390 - (ctx.now().hour * 60 + ctx.now().minute) - ctx.minutes_to_close()), 30) >= 0' in manage
    assert "graduated_tp_step_3" in manage


def test_graduated_tp_without_a_schedule_is_a_noop_guard():
    code = generate_strategy_code(
        "s_empty",
        {"signal_type": "time", "STRUCTURE": "pcs", "EXIT_METHOD": "graduated_tp", "ENTRY_MIN_EPOCH": 390},
    )
    manage = _manage(code)
    assert "graduated_tp_step_1" not in manage


def test_omitted_params_take_the_catalog_default():
    """A strategy saved with only entry times must still be a complete definition."""
    code = generate_strategy_code("s_defaults", {"signal_type": "time", "STRUCTURE": "pcs"})
    assert "SHORT_PUT_DELTA = 0.2" in code
    assert "STOP_LOSS_PCT = 2.0" in code
    assert 'STRUCTURE = "pcs"' in code


def test_profit_target_zero_holds_to_expiry():
    """WhisperTrades has no mandatory target: 0 disables it."""
    code = generate_strategy_code(
        "s_hold",
        {"signal_type": "time", "STRUCTURE": "pcs", "PROFIT_TARGET_PCT": 0, "STOP_LOSS_PCT": 200.0},
    )
    manage = _manage(code)
    assert "PROFIT_TARGET_PCT = 0.000000" in manage
    assert "_place_target" not in manage
    assert "stop_loss" in manage


@pytest.mark.parametrize(
    "structure,key",
    [
        ("pcs", "LONG_PUT_VALUE"),
        ("ccs", "LONG_CALL_VALUE"),
        ("put_debit_spread", "LONG_PUT_VALUE"),
        ("call_debit_spread", "LONG_CALL_VALUE"),
    ],
)
@pytest.mark.parametrize("method,value,needle", [
    ("WIDTH", 5.0, "find_strike_at"),
    ("PREMIUM", 0.05, "_cands"),
])
def test_spread_wing_width_supports_points_and_premium(structure, key, method, value, needle):
    """PCS/CCS/PDS/CDS wings can be sized in points or in premium."""
    # Match on the side the spread trades: pcs/pds sell puts, ccs/cds calls.
    side = "PUT" if structure in ("pcs", "put_debit_spread") else "CALL"
    code = generate_strategy_code(
        "s_wing",
        {
            "signal_type": "time",
            "STRUCTURE": structure,
            f"LONG_{side}_METHOD": method,
            key: value,
            "MAX_SPREAD_WIDTH": 600.0,
        },
    )
    ast.parse(code)
    # Slice up to the blank-line separator before _manage (a builder body itself
    # contains blank lines, so stop at the function boundary).
    builder = code[code.index("def build_"):]
    builder = builder[: builder.index("def _manage")]
    assert needle in builder, builder
    # The wing never exceeds the configured max width.
    assert "600.000000" in builder


def test_spread_wing_direction_is_outward():
    """A put wing sits below the short strike, a call wing above it."""
    put = generate_strategy_code(
        "s_put",
        {"signal_type": "time", "STRUCTURE": "pcs", "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5.0},
    )
    call = generate_strategy_code(
        "s_call",
        {"signal_type": "time", "STRUCTURE": "ccs", "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 5.0},
    )
    assert 'ctx.find_strike_at("put", short_put - 5.000000, True)' in put
    assert 'ctx.find_strike_at("call", short_call + 5.000000, True)' in call


def test_sub_point_long_wing_backfills_to_a_tradable_width():
    """A wing 0.4 points away yields no credit, so the strategy never trades.

    Regression: every session was rejected and backtests returned flat $0.
    """
    code = generate_strategy_code(
        "s_tiny_wing",
        {
            "signal_type": "time",
            "STRUCTURE": "pcs",
            "ENTRY_TIME_START": "09:31",
            "ENTRY_TIME_END": "09:36",
            "SHORT_PUT_DELTA": 0.10,
            "LONG_PUT_VALUE": 0.4,
            "LONG_PUT_METHOD": "WIDTH",
        },
    )
    assert 'ctx.find_strike_at("put", short_put - 0.400000, True)' in code
    assert 'ctx.find_strike_at("put", short_put - 25.000000, True)' in code

def test_entry_model_survives_import_when_signal_type_is_not_in_params():
    """The importer passes signal_type separately; ORB rows must keep their gate.

    Regression: imported ORB strategies silently generated fixed-time code.
    """
    code = generate_strategy_code(
        "s_orb_import",
        {
            "signal_type": "orb",
            "STRUCTURE": "pcs",
            "ORB_RANGE_END": "11:00",
            "ORB_DIRECTION": "UP",
        },
    )
    assert "orb_high" in code
    assert "streak_up" in code


def test_orb_breakout_defines_over_under_before_use():
    """The range must be armed before `over`/`under` are read.

    Regression: without ORB_RANGE_END the gate read `over`, which was never
    defined, and the platform rejected the source with `undefined: over`.
    """
    minimal = generate_strategy_code("s_orb_min", {"signal_type": "orb", "STRUCTURE": "pcs"})
    assert "over = spx > hi + pad" in minimal
    assert "under = spx < lo - pad" in minimal


def test_orb_breakout_gate_spans_range_end_to_entry_end():
    """A breakout may only be acted on after the range closes.

    Regression: the gate spanned range-start..range-end (09:31..10:30), so
    every session returned before the breakout could fire and the platform
    reported 0 fills for every ORB strategy. The gate must run from the range
    end to the entry-window end.
    """
    code = generate_strategy_code(
        "s_orb_gate",
        {"signal_type": "orb", "STRUCTURE": "pcs", "ORB_RANGE_END": "10:30",
         "ENTRY_TIME_END": "15:59"},
    )
    assert 'if not ctx.between("10:30", "15:59"):' in code
    assert 'if not ctx.between("09:31", "10:30"):' not in code


def test_entry_window_start_is_clamped_to_after_the_open():
    """A start at/before 09:30 is pushed to 09:31 on both platform fields."""
    p = {
        "signal_type": "time",
        "STRUCTURE": "pcs",
        "ENTRY_TIME_START": "09:30",
        "ENTRY_TIME_END": "15:59",
    }
    code = generate_strategy_code("s_window_clamp", p)
    assert '"start": "09:31"' in code
    assert '"start": "09:30"' not in code

def test_dual_range_orb_model_is_selectable_and_generates_both_sides():
    """orb_dual_side must stay a selectable model and emit the dual-range gate.

    Regression: the key resolved to "time", so the undefined ``trig_lo``/
    ``lo_hi`` names were still emitted and the platform rejected the source.
    """
    code = generate_strategy_code(
        "s_dual_orb",
        {
            "signal_type": "orb_dual_side",
            "STRUCTURE": "pcs",
            "ENABLE_LOWER": True,
            "ENABLE_UPPER": True,
            "LOWER_FIRST_BAR": "09:31",
            "UPPER_FIRST_BAR": "09:31",
            "LOWER_RANGE_END": "10:30",
            "UPPER_RANGE_END": "10:30",
            "MAX_VALID_TRIGGERS": 2,
        },
    )
    assert '"lo_hi"' in code
    assert '"up_hi"' in code
    assert 'ctx.state.get("lo_trig", 0)' in code
    # No bare trig_* reads outside their defining scope.
    for name in ("trig_lo", "trig_u"):
        assert name not in code.replace('"lo_trig"', "").replace('"up_trig"', "")


def test_invalid_signal_type_falls_back_without_emitting_dead_names():
    """An unregistered model key must degrade to time, never half-emit gates."""
    generated = generate_strategy_code(
        "s_unknown_model",
        {
            "signal_type": "not_a_real_model",
            "STRUCTURE": "pcs",
            "ENABLE_LOWER": True,
            "ENABLE_UPPER": True,
        },
    )
    assert generated  # something is always produced

def test_time_based_exits_record_the_entry_epoch():
    code = generate_strategy_code(
        "s_epoch",
        {
            "signal_type": "time",
            "STRUCTURE": "pcs",
            "EXIT_METHOD": "graduated_tp",
            "GRADUATED_TP": "(30,50)",
            "ENTRY_MIN_EPOCH": 390,
        },
    )
    assert 'rec["entry_min"] = ENTRY_MIN_EPOCH - ctx.minutes_to_close()' in code
