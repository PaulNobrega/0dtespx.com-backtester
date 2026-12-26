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
    StrategyDefinitionError,
    calculate_code_hash,
    generate_strategy_code,
)


BASE_PARAMS = {
    "signal_type": "time",
    "STRUCTURE": "pcs",
    "DAYS_OF_WEEK": ["MON", "TUE", "WED", "THU", "FRI"],
    # Deltas are fractions (CONTRACT section 1); a whole delta (25) is rejected.
    "SHORT_PUT_DELTA": 0.25,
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
    def window(**times):
        code = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "pcs", **times})
        return re.search(r'^PLATFORM_ENTRY_WINDOW = \{"start": "([0-9:]+)", "end": "([0-9:]+)"', code, re.M).groups()

    assert window(ENTRY_TIME_START="01:30", ENTRY_TIME_END="03:56") == ("13:30", "15:56")
    assert window(ENTRY_TIME_START="09:45", ENTRY_TIME_END="15:59") == ("09:45", "15:59")  # morning passes through
    assert window(ENTRY_TIME_START="", ENTRY_TIME_END="") == ("09:45", "15:59")  # blank: the model's default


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


_EVERY_EXIT = {
    "PROFIT_TARGET_PCT": 90, "STOP_LOSS_PCT": 200, "SHORT_DELTA_STOP": 0.45,
    "STOP_SENSITIVITY": "SUPER_PATIENT", "CLOSE_SHORT_ONLY": True, "SELL_ABANDONED_LONG": True,
}


#: Every supported entry filter at once (each one the platform can evaluate).
_EVERY_GATE = {
    "EMA_ENABLED": True, "EMA_PRICE_MODE": "EMA_CROSS_UP", "SMA_ENABLED": True,
    "SMA_PRICE_MODE": "SMA_CROSS_UP", "RSI_ENABLED": True, "RSI_MODE": "ABOVE_LEVEL",
    "VIX_MIN": 12, "VIX_MAX": 30, "VIX_LEVEL_GATE": 13, "VOL_MOVE_PCT": 1, "VIX_MOVE_GATE": -1,
    "MOVE_FROM_OPEN_PCT": 0.2, "MOVE_FROM_PRIOR_CLOSE": 0.1, "MOVE_FROM_TODAY_HIGH": -0.3,
    "MOVE_FROM_TODAY_LOW": 0.3, "GAP_GATE": 0.3, "PREMIUM_MIN": 0.5, "PREMIUM_MAX": 5,
    "TIME_STOP_MINUTES": 60, "PREMIUM_STOP": 0.1,
    # the widest blackouts (+/-7 days around every event: the bitmap form)
    "FOMC_AVOIDANCE_DAYS": 7, "CPI_AVOIDANCE_DAYS": 7, "NFP_AVOIDANCE_DAYS": 7, "OPEX_AVOIDANCE_DAYS": 1,
}


@pytest.mark.parametrize("exits", [
    {},
    dict(_EVERY_EXIT, EXIT_METHOD="graduated_tp", GRADUATED_TP="(30,80),(60,60),(90,40),(120,30),(180,20),(390,10)"),
    dict(_EVERY_EXIT, EXIT_METHOD="graduated_sl", GRADUATED_SL="(30,-150),(60,-200),(90,-250),(120,-300),(180,-100),(240,-50)"),
    dict(_EVERY_EXIT, EXIT_METHOD="trailing_profit", ARM_PCT=25, TRAIL_PCT=10),
])
def test_size_limit_holds_for_a_maximal_definition(exits):
    """Five position slots, every gate, a four-wing structure and every exit at once.

    (Rewritten for G3: the previous maximal definition mixed dual-range
    parameters into the orb model and switched on IV rank, GEX and beta
    weight, which the platform cannot evaluate and are now rejected.)
    """
    big = {
        "signal_type": "orb", "STRUCTURE": "short_strangle", "MAX_DAILY_TRADES": 5,
        "ORB_TIME_START": "09:31", "ORB_TIME_END": "10:00", "ORB_HIGH_PCT": 0.1,
        "ORB_CONFIRMATION_CANDLES": 2, "EXIT_METHOD": "graduated_sl",
        "GRADUATED_SL": "(30,-150),(60,-200),(90,-250),(120,-300)", **_EVERY_GATE,
    }
    big.update(exits)
    code = generate_strategy_code("big", big)
    assert len(code.encode("utf-8")) <= 24 * 1024
    assert code.count("ctx.open_trade(") == 5


@pytest.mark.parametrize("exits", [{}, dict(_EVERY_EXIT, EXIT_METHOD="trailing_profit", ARM_PCT=25, TRAIL_PCT=10)])
def test_size_limit_holds_for_a_maximal_dual_range_definition(exits):
    """Both dual-range sides with their own structures, five triggers each, every gate."""
    big = {
        "signal_type": "orb_dual_side", "STRUCTURE": "pcs", "LOWER_STRUCTURE": "ccs",
        "UPPER_STRUCTURE": "pcs", "MAX_LOWER_TRIGGERS": 5, "MAX_UPPER_TRIGGERS": 5,
        "MAX_VALID_TRIGGERS": 6, "LOWER_CONFIRMATION_CANDLES": 2, **_EVERY_GATE,
    }
    big.update(exits)
    code = generate_strategy_code("big_dual", big)
    assert len(code.encode("utf-8")) <= 24 * 1024
    assert code.count("ctx.open_trade(") == 10
    assert code.count("def _wing(") == 1


#: Exit settings that make ``_manage`` longest, per method.
_WIDEST_EXITS = {
    "graduated_tp": dict(_EVERY_EXIT, EXIT_METHOD="graduated_tp",
                         GRADUATED_TP="(30,80),(60,60),(90,40),(120,30),(180,20),(390,10)"),
    "graduated_sl": dict(_EVERY_EXIT, EXIT_METHOD="graduated_sl",
                         GRADUATED_SL="(30,-150),(60,-200),(90,-250),(120,-300),(180,-100),(240,-50)"),
    "trailing_profit": dict(_EVERY_EXIT, EXIT_METHOD="trailing_profit", ARM_PCT=25, TRAIL_PCT=10),
    "trailing_stop": dict(_EVERY_EXIT, EXIT_METHOD="trailing_stop", TRAIL_PCT=10),
}

#: Settings that lengthen the entry side without changing its shape.
_WIDEST_ENTRY = {
    "ORB_DEBUG_LOG": True, "DAYS_OF_WEEK": "TRF", "SPREAD_WIDTH_PCT": 0.1, "MAX_SPREAD_WIDTH": 600.0,
    "SMA_LENGTH": 200, "RSI_PERIOD": 200, "EMA_PRICE_MODE": "EMA_CROSS_DOWN",
    "MOVE_FROM_PRIOR_CLOSE": -10.0, "MOVE_FROM_TODAY_HIGH": -14.51, "VIX_MOVE_GATE": -10.0,
}

_WIDEST_MODELS = {
    "orb": {"signal_type": "orb", "STRUCTURE": "short_strangle", "MAX_DAILY_TRADES": 5,
            "ORB_RANGE_END": "10:00", "ORB_CONFIRMATION_CANDLES": 2, "ORB_HIGH_PCT": 0.1},
    "orb_fade": {"signal_type": "orb_fade", "STRUCTURE": "short_strangle", "MAX_DAILY_TRADES": 5,
                 "ORB_RANGE_END": "10:00", "ORB_CONFIRMATION_CANDLES": 2, "ORB_HIGH_PCT": 0.1,
                 "ORB_FADE_PCT": 0.2, "ORB_FADE_BEFORE": "12:00", "ORB_FADE_CONFIRMATION_CANDLES": 2},
    "dual_strangle_ic": {"signal_type": "orb_dual_side", "STRUCTURE": "short_strangle",
                         "LOWER_STRUCTURE": "short_strangle", "UPPER_STRUCTURE": "ic"},
    "dual_ic_strangle": {"signal_type": "orb_dual_side", "STRUCTURE": "ic",
                         "LOWER_STRUCTURE": "ic", "UPPER_STRUCTURE": "short_strangle"},
    "dual_debit": {"signal_type": "orb_dual_side", "STRUCTURE": "put_debit_spread",
                   "LOWER_STRUCTURE": "put_debit_spread", "UPPER_STRUCTURE": "call_debit_spread"},
}
_DUAL_WIDEST = {"MAX_LOWER_TRIGGERS": 5, "MAX_UPPER_TRIGGERS": 5, "MAX_VALID_TRIGGERS": 6,
                "LOWER_CONFIRMATION_CANDLES": 2, "UPPER_CONFIRMATION_CANDLES": 10, "LOWER_CANDLE_CLOSE": 30}

#: The widest GRADUATED_SL a debit book accepts (a bought position loses at most -100 %).
_DEBIT_WIDEST_SL = "(30,-95.5),(60,-90.5),(90,-85.5),(120,-80.5),(180,-75.5),(240,-50.5)"


def _debit_ready(big: dict) -> dict:
    """A maximal definition on a debit structure: no short delta to stop on, no wings to abandon,
    and graduated stops within the debit (in place; returns ``big``)."""
    if big["STRUCTURE"].endswith("debit_spread"):
        for name in ("SHORT_DELTA_STOP", "CLOSE_SHORT_ONLY", "SELL_ABANDONED_LONG"):
            big.pop(name)
        if big.get("EXIT_METHOD") == "graduated_sl":
            big["GRADUATED_SL"] = _DEBIT_WIDEST_SL
    return big


@pytest.mark.parametrize("method", sorted(_WIDEST_EXITS))
@pytest.mark.parametrize("model", sorted(_WIDEST_MODELS))
def test_every_maximal_combination_fits_under_any_strategy_id(model, method):
    """Review (size limit): five maximal dual-side definitions with ORB_DEBUG_LOG exceeded 24 KB,
    and whether a definition fitted depended on the strategy id embedded in the header.

    Every gate, every exit, the debug log, mixed four-leg structures on the
    two dual sides, and a production-length (UUID) or very long id: all fit,
    and validation (which generates under a short placeholder id) agrees.
    """
    import uuid

    from backend.param_catalog import validate_definition

    big = {**_EVERY_GATE, **_WIDEST_MODELS[model], **_WIDEST_EXITS[method], **_WIDEST_ENTRY}
    if big["signal_type"] == "orb_dual_side":
        big.update(_DUAL_WIDEST)
    _debit_ready(big)
    assert validate_definition(big) == []
    for strategy_id in ("v", str(uuid.uuid4()), "batch_42_trial_00017_" + "x" * 180):
        code = generate_strategy_code(strategy_id, big)
        # leaves room for future growth
        assert len(code.encode("utf-8")) <= 24 * 1024 - 256, (strategy_id, len(code.encode("utf-8")))


def test_every_maximal_combination_keeps_a_kilobyte_of_headroom():
    """Fidelity review (24 KB cap): the largest dual-side definitions came within 134 bytes of the
    limit. The shared _wing carries only the wing methods in use and dual sides with the same legs
    share one builder, so with the CLOSE_SHORT_ONLY escalation on top every maximal combination
    (widest header id) left a kilobyte. The SELL_ABANDONED_LONG wing sale now waits for the wings'
    bids (it never rests away from the market, docs/platform_notes.md 5.7), 144 bytes more,
    leaving 907 bytes. Exits decided at the bid/ask read the shorts and their deltas in one pass
    (_natural, docs/platform_notes.md 5.7): the largest combination kept 1,020 bytes; spelling out
    the closing legs' actions (section 5.4) adds 44, leaving 976, held here at 768."""
    for model in sorted(_WIDEST_MODELS):
        for method in sorted(_WIDEST_EXITS):
            big = {**_EVERY_GATE, **_WIDEST_MODELS[model], **_WIDEST_EXITS[method], **_WIDEST_ENTRY}
            if big["signal_type"] == "orb_dual_side":
                big.update(_DUAL_WIDEST)
            _debit_ready(big)
            size = len(generate_strategy_code("y" * 64, big).encode("utf-8"))
            assert size <= 24 * 1024 - 768, (model, method, size)


def test_the_size_check_does_not_depend_on_the_strategy_id(monkeypatch):
    """A definition right at the limit is accepted (or refused) under every id alike."""
    import uuid

    import backend.starlark_gen as gen
    from backend.param_catalog import validate_definition

    big = {**_EVERY_GATE, **_WIDEST_MODELS["dual_strangle_ic"], **_WIDEST_EXITS["graduated_tp"],
           **_WIDEST_ENTRY, **_DUAL_WIDEST}
    short = generate_strategy_code("v", big)
    budget = len(short.encode("utf-8")) - len("v") + gen._HEADER_ID_MAX  # the widest header
    ids = ("v", "validation", str(uuid.uuid4()), "y" * 64, "z" * 300)
    monkeypatch.setattr(gen, "MAX_CODE_BYTES", budget)
    for strategy_id in ids:
        generate_strategy_code(strategy_id, big)
    assert validate_definition(big) == []
    monkeypatch.setattr(gen, "MAX_CODE_BYTES", budget - 1)
    for strategy_id in ids:
        with pytest.raises(ValueError, match="24KB"):
            generate_strategy_code(strategy_id, big)
    assert any("24KB" in p for p in validate_definition(big))


def test_header_strategy_id_is_one_bounded_line():
    """The id is a comment: a newline in it must not end the comment, and its width is capped."""
    from backend.starlark_gen import _HEADER_ID_MAX, get_timestamp

    code = generate_strategy_code('evil"\nPLATFORM_ENTRY_WINDOW = 1\n#', BASE_PARAMS)
    lines = code.splitlines()
    assert lines[1].startswith("# Strategy ID: evil_")
    assert sum(ln.startswith("PLATFORM_ENTRY_WINDOW") for ln in lines) == 1
    long_a = generate_strategy_code("a" * 100 + "1", BASE_PARAMS).splitlines()[1]
    long_b = generate_strategy_code("a" * 100 + "2", BASE_PARAMS).splitlines()[1]
    assert long_a != long_b  # truncated ids stay distinct (hash suffix)
    assert len(long_a) == len("# Strategy ID: ") + _HEADER_ID_MAX
    uid = "3f2b8c1e-9a4d-4e7b-8c2f-1d5e6a7b8c9d"
    assert "# Strategy ID: %s" % uid in generate_strategy_code(uid, BASE_PARAMS)
    # fixed-width timestamp (isoformat() drops the microseconds when they are 0)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", get_timestamp())


@pytest.mark.parametrize("extra", [
    {},
    {"EXIT_METHOD": "trailing_profit", "ARM_PCT": 25.0, "TRAIL_PCT": 10.0, "STOP_SENSITIVITY": "PATIENT"},
    {"CLOSE_SHORT_ONLY": True, "SELL_ABANDONED_LONG": True, "SHORT_DELTA_STOP": 0.4},
])
def test_state_seeded_before_read(extra):
    """Every ctx.state key the code reads is seeded by the session reset.

    (The old per-label ``armed`` dict is gone: the trail is armed when the
    peak reaches ARM_PCT, computed from ``peak`` alone.)
    """
    code = generate_strategy_code("s", {**BASE_PARAMS, **extra})
    reset = code[code.index("def _reset_session"):code.index("def _ensure_session")]
    # (the reset writes through the alias `s = ctx.state`)
    assert "    s = ctx.state\n" in reset
    for key in ("closing", "exiting", "peak", "breach", "entries"):
        assert re.search(r's\[[\'"]%s[\'"]\]\s*=\s*\{\}' % key, reset)
    for key in set(re.findall(r'ctx\.state\["(\w+)"\]', code)):
        assert 's["%s"] = ' % key in reset, key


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


def test_percent_params_keep_their_unit_and_convert_once():
    """Percent values are whole percents end to end; the fraction is v / 100.

    Previously the module constant itself was rescaled (``PROFIT_TARGET_PCT =
    0.5``) by a magnitude rule that also turned 1.0 into 0.01 (EXIT-7); the
    constant now keeps the catalog unit and the risk logic converts once,
    reading the module constant (G9: no local fraction shadows it).
    """
    code = generate_strategy_code(
        "s", {"signal_type": "time", "STRUCTURE": "pcs", "PROFIT_TARGET_PCT": 50.0}
    )
    assert "PROFIT_TARGET_PCT = 50.0\n" in code
    assert "ctx.cmp(fraction, PROFIT_TARGET_PCT / 100.0) >= 0" in _manage(code)
    assert "PROFIT_TARGET_FRAC" not in code


def test_delta_is_a_fraction_and_whole_deltas_are_rejected():
    """Deltas are 0-1 fractions; 25 is no longer silently read as 0.25."""
    code = generate_strategy_code(
        "s", {"signal_type": "time", "STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.25}
    )
    assert "SHORT_PUT_DELTA = 0.25\n" in code
    assert 'find_strike_by_delta("put", SHORT_PUT_DELTA)' in code
    with pytest.raises(StrategyDefinitionError, match="SHORT_PUT_DELTA"):
        generate_strategy_code("s", {"signal_type": "time", "STRUCTURE": "pcs", "SHORT_PUT_DELTA": 25.0})


def test_weekday_mask_is_platform_numbering():
    """Monday=0 .. Sunday=6, matching the platform's days array."""
    code = generate_strategy_code(
        "s",
        {"signal_type": "time", "STRUCTURE": "pcs", "DAYS_OF_WEEK": ["MON", "WED", "FRI"]},
    )
    assert "_ALLOWED_WEEKDAYS = [0, 2, 4]" in code


@pytest.mark.parametrize("model", ["time", "orb", "orb_fade", "orb_dual_side", "trend", "iv"])
def test_every_entry_model_generates(model):
    _compile(generate_strategy_code("m_" + model, {"signal_type": model, "STRUCTURE": "ic"}))


@pytest.mark.parametrize("model", ["gex", "beta"])
def test_unavailable_entry_models_are_rejected(model):
    """Regression ENTRY-13/14: gex and beta read state nothing ever wrote (no entry, ever)."""
    with pytest.raises(StrategyDefinitionError, match="not available on the 0dtespx platform"):
        generate_strategy_code("m_" + model, {"signal_type": model, "STRUCTURE": "ic"})


@pytest.mark.parametrize(
    "structure",
    [
        "pcs", "ccs", "ic", "short_straddle", "short_strangle",
        "long_straddle", "long_strangle", "put_debit_spread", "call_debit_spread", "short_butterfly",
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
    assert "POSITION_SIZE = 1\n" in code
    assert builder.count('"sell", POSITION_SIZE') == 2
    assert builder.count('"buy", POSITION_SIZE') >= 2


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
        ("standard", ['"stop_loss"', 'why = "profit_target"']),
        ("trailing_profit", ["ARM_PCT / 100.0", "TRAIL_PCT / 100.0", '"trailing_profit"',
                             '"stop_loss"', 'why = "profit_target"']),
        ("trailing_stop", ["TRAIL_PCT / 100.0", '"trailing_stop"', '"stop_loss"', 'why = "profit_target"']),
        ("graduated_tp", ['"graduated_tp"', "[[120.0, 0.2], [60.0, 0.3], [30.0, 0.4]]", '"stop_loss"',
                          "if ctx.cmp(mins, step[0]) <= 0:"]),
        ("graduated_sl", ['"graduated_stop"', "[[60.0, -1.0], [30.0, -1.5]]",
                          "stop = -STOP_LOSS_PCT / 100.0", 'kind = "graduated_stop"',
                          "if fraction != None and ctx.cmp(fraction, stop) <= 0:"]),
    ],
)
def test_exit_method_selects_the_matching_risk_logic(method, expected):
    """Each method adds its own exit; the fixed target and stop stay active.

    (Previously trailing methods dropped STOP_LOSS_PCT and the target, EXIT-3;
    the parameters of the other methods are simply not used.)
    """
    code = generate_strategy_code(
        "s_exit_" + method,
        {
            "signal_type": "time",
            "STRUCTURE": "pcs",
            "PROFIT_TARGET_PCT": 50.0,
            "STOP_LOSS_PCT": 200.0,
            "EXIT_METHOD": method,
            "ARM_PCT": 25.0,
            "TRAIL_PCT": 10.0,
            "GRADUATED_TP": "(30,40),(60,30),(120,20)",
            "GRADUATED_SL": "(30,-150),(60,-100)",
        },
    )
    ast.parse(code)
    manage = _manage(code)
    assert "# Exit method: %s" % method in manage
    for token in expected:
        assert token in manage
    if method in ("trailing_profit", "trailing_stop"):
        assert "TRAIL_PCT = 10.0\n" in code
    if method == "trailing_profit":
        assert "ARM_PCT = 25.0\n" in code


def test_trailing_profit_requires_an_arm_threshold():
    """The trail fires only once the peak profit reached ARM_PCT; without ARM it is refused."""
    code = generate_strategy_code(
        "s_trail",
        {
            "signal_type": "time",
            "STRUCTURE": "pcs",
            "EXIT_METHOD": "trailing_profit",
            "ARM_PCT": 25.0,
            "TRAIL_PCT": 10.0,
        },
    )
    manage = _manage(code)
    assert "ARM_PCT = 25.0\n" in code
    assert ("ctx.cmp(peak, ARM_PCT / 100.0) >= 0 and ctx.cmp(fraction, peak - TRAIL_PCT / 100.0) <= 0"
            in manage)
    with pytest.raises(StrategyDefinitionError, match="ARM_PCT"):
        generate_strategy_code("s_trail", {"signal_type": "time", "STRUCTURE": "pcs",
                                           "EXIT_METHOD": "trailing_profit", "TRAIL_PCT": 10.0})


def test_legacy_use_trailing_stop_toggle_selects_trailing_profit():
    """CONTRACT section 4: USE_TRAILING_STOP=true means EXIT_METHOD=trailing_profit
    (the WhisperTrades trail, with ARM). It used to select the un-gated
    trailing_stop (EXIT-3)."""
    code = generate_strategy_code(
        "s_legacy",
        {"signal_type": "time", "STRUCTURE": "pcs", "USE_TRAILING_STOP": True, "ARM_PCT": 25.0,
         "TRAIL_PCT": 10.0},
    )
    assert "# Exit method: trailing_profit" in _manage(code)
    assert "USE_TRAILING_STOP" not in code


def test_graduated_schedule_counts_minutes_from_the_entry_fill():
    """Steps count minutes since the recorded entry fill (CONTRACT section 4).

    The old ENTRY_MIN_EPOCH expression ``390 - (hour*60+minute) - mtc`` was a
    constant (EXIT-4); ENTRY_MIN_EPOCH is now ignored and never emitted.
    """
    code = generate_strategy_code(
        "s_grad",
        {
            "signal_type": "time",
            "STRUCTURE": "pcs",
            "EXIT_METHOD": "graduated_tp",
            "GRADUATED_TP": "(30,50),(60,40),(120,25)",
            "ENTRY_MIN_EPOCH": 390,
        },
    )
    assert "ENTRY_MIN_EPOCH" not in code
    assert '"entry_sec": _sec(ctx)' in code
    manage = _manage(code)
    assert 'mins = (_sec(ctx) - entry["entry_sec"]) / 60.0' in manage
    # latest minute first: the last step assigned is the smallest minute >= mins (no break)
    assert "for step in [[120.0, 0.25], [60.0, 0.4], [30.0, 0.5]]:" in manage
    assert "if ctx.cmp(mins, step[0]) <= 0:" in manage and "break" not in manage


def test_a_rising_graduated_tp_is_a_target_per_window():
    """Each step is its own window (from the previous step's minute through its own), so a later
    step may ask for more profit; it used to be refused as "must relax over time" (EXIT-15)."""
    code = generate_strategy_code("s_grad", {"signal_type": "time", "STRUCTURE": "pcs",
                                             "EXIT_METHOD": "graduated_tp",
                                             "GRADUATED_TP": "(30,50),(60,80),(120,90)"})
    assert 'GRADUATED_TP = "(30,50),(60,80),(120,90)"' in code
    assert "for step in [[120.0, 0.9], [60.0, 0.8], [30.0, 0.5]]:" in _manage(code)


def test_graduated_sl_steps_are_negative_fractions_compared_directly():
    """A loss step is stored as a negative fraction and compared as it is (no sign flip), on credit and
    debit books alike; without STOP_LOSS_PCT nothing stops after the last step. The cost is the natural
    one (``_natural``: None on a tick the position cannot be priced, which checks no price)."""
    for structure, fraction in (("pcs", "(prem - cost) / prem"), ("put_debit_spread", "(-cost - prem) / prem")):
        code = generate_strategy_code("s_sl", {"signal_type": "time", "STRUCTURE": structure,
                                               "EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(60,-30),(30,-50)"})
        manage = _manage(code)
        assert "cost = n[0]\n    fraction = None if cost == None else %s\n" % fraction in manage
        assert "for step in [[60.0, -0.3], [30.0, -0.5]]:" in manage
        assert "if stop != None and fraction != None and ctx.cmp(fraction, stop) <= 0:" in manage
        assert "-stop" not in manage and "STOP_LOSS_PCT" not in manage


def test_graduated_tp_without_a_schedule_is_refused():
    """It used to generate a silent no-op exit; now the definition is rejected."""
    with pytest.raises(StrategyDefinitionError, match="GRADUATED_TP"):
        generate_strategy_code("s_empty", {"signal_type": "time", "STRUCTURE": "pcs",
                                           "EXIT_METHOD": "graduated_tp"})


def test_omitted_entry_params_take_the_catalog_default_but_exits_stay_off():
    """Entry parameters still fall back to the catalog; exit/risk ones never do.

    CONTRACT section 3 (ENTRY-11 / EXIT-6): a definition without exits has
    none. The materialised 200 % stop, 25 % target, 0.50 delta stop and
    CLOSE_SHORT_ONLY used to be injected into every strategy.
    """
    code = generate_strategy_code("s_defaults", {"signal_type": "time", "STRUCTURE": "pcs"})
    assert "SHORT_PUT_DELTA = 0.2" in code
    assert 'STRUCTURE = "pcs"' in code
    for name in ("STOP_LOSS", "PROFIT_TARGET", "SHORT_DELTA_STOP", "CLOSE_SHORT_ONLY", "TIME_STOP",
                 "PREMIUM_STOP", "STOP_SENSITIVITY", "FEE_PER_CONTRACT", "SLIPPAGE"):
        assert name not in code, name
    assert "_place_target" not in code and "close_trade" not in code


def test_profit_target_zero_holds_to_expiry():
    """WhisperTrades has no mandatory target: 0 disables it."""
    code = generate_strategy_code(
        "s_hold",
        {"signal_type": "time", "STRUCTURE": "pcs", "PROFIT_TARGET_PCT": 0, "STOP_LOSS_PCT": 200.0},
    )
    manage = _manage(code)
    assert "PROFIT_TARGET_FRAC" not in manage
    assert "PROFIT_TARGET_PCT" not in manage and '"profit_target"' not in manage
    assert '"stop_loss"' in manage


@pytest.mark.parametrize(
    "structure,key,anchor",
    [
        ("pcs", "LONG_PUT_VALUE", "short_put"),
        ("ccs", "LONG_CALL_VALUE", "short_call"),
        # Debit spreads buy the delta strike and sell the wing beyond it.
        ("put_debit_spread", "LONG_PUT_VALUE", "long_put"),
        ("call_debit_spread", "LONG_CALL_VALUE", "long_call"),
    ],
)
@pytest.mark.parametrize("method,value", [("WIDTH", 5.0), ("PREMIUM", 0.05), ("DELTA", 0.05)])
def test_spread_wing_width_supports_points_premium_and_delta(structure, key, anchor, method, value):
    """PCS/CCS/PDS/CDS wings can be sized in points, premium or delta.

    The wing is found by the emitted ``_wing`` chain scan (strictly beyond the
    anchor strike, capped by MAX_SPREAD_WIDTH), not by the undocumented
    ``find_strike_at``; behaviour is covered in tests/test_strategy_structures.py.
    """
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
    builder = code[code.index("def build_"):code.index("def _manage")]
    # the wing reads its value and the cap from the header (G9: the header is what the code reads)
    call = '_wing(ctx, "%s", %s, "%s", %s, MAX_SPREAD_WIDTH)' % (side.lower(), anchor, method, key)
    assert call in builder, builder
    assert "\n%s = %r\n" % (key, value) in code and "\nMAX_SPREAD_WIDTH = 600.0\n" in code
    assert "find_strike_at" not in code


def test_spread_wing_is_measured_outward_from_the_short_strike():
    """A put wing is searched below the short put, a call wing above the short call."""
    put = generate_strategy_code(
        "s_put",
        {"signal_type": "time", "STRUCTURE": "pcs", "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5.0},
    )
    call = generate_strategy_code(
        "s_call",
        {"signal_type": "time", "STRUCTURE": "ccs", "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 5.0},
    )
    assert 'long_put = _wing(ctx, "put", short_put, "WIDTH", LONG_PUT_VALUE, None)' in put
    assert 'long_call = _wing(ctx, "call", short_call, "WIDTH", LONG_CALL_VALUE, None)' in call
    assert "\nLONG_PUT_VALUE = 5.0\n" in put and "\nLONG_CALL_VALUE = 5.0\n" in call
    # _wing only accepts strikes strictly beyond the anchor on the OTM side.
    assert 'dist = anchor - o.strike if side == "put" else o.strike - anchor' in put
    assert "if ctx.cmp(dist, 0.0) <= 0:" in put


def test_sub_point_long_wing_is_rejected_not_backfilled():
    """A 0.4-point "width" is a premium or delta entered under the wrong method.

    Replaces the old test that enshrined a silent 25-point backfill whose result
    depended on undocumented ``find_strike_at`` rounding (ENTRY-8): the
    definition is now rejected with a message naming the fix.
    """
    with pytest.raises(StrategyDefinitionError, match="PREMIUM or DELTA"):
        generate_strategy_code(
            "s_tiny_wing",
            {
                "signal_type": "time",
                "STRUCTURE": "pcs",
                "SHORT_PUT_DELTA": 0.10,
                "LONG_PUT_VALUE": 0.4,
                "LONG_PUT_METHOD": "WIDTH",
            },
        )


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
    assert "m >= 571 and m < 660" in code        # range 09:31 <= now < 11:00
    assert 'ctx.state["orb_sig"] == None' in code


def test_minimal_orb_definition_uses_the_model_defaults():
    """Without ORB settings the model's own defaults apply (09:31-10:30, 5-minute
    candles, 0.1 % padding, one confirmation); every name is defined before use.

    Regression: without ORB_RANGE_END the gate read `over`, which was never
    defined, and the platform rejected the source with `undefined: over`.
    """
    minimal = generate_strategy_code("s_orb_min", {"signal_type": "orb", "STRUCTURE": "pcs"})
    assert "m >= 571 and m < 630" in minimal
    assert '_candle(ctx, "orb", 5, 630, spx, m)' in minimal
    assert "ctx.cmp(c, hi * 1.001) > 0" in minimal
    assert "lo * " not in minimal              # pcs is bullish: upside breaks only


def test_orb_signal_is_judged_after_the_range_until_the_entry_end():
    """A breakout may only be acted on after the range closes, and no window
    is left to ``ctx.between`` (whose inverted-window behaviour is unknown).

    Regression: the gate spanned range-start..range-end (09:31..10:30), so
    every session returned before the breakout could fire.
    """
    code = generate_strategy_code(
        "s_orb_gate",
        {"signal_type": "orb", "STRUCTURE": "pcs", "ORB_RANGE_END": "10:30",
         "ENTRY_TIME_END": "15:59"},
    )
    assert "ctx.between" not in code
    assert '_candle(ctx, "orb", 5, 630, spx, m)' in code   # candles start at the range end
    assert "if _min(ctx) >= 959:" in code                   # entries stop at 15:59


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
            "LOWER_STRUCTURE": "ccs",
            "LOWER_RANGE_END": "10:30",
            "UPPER_RANGE_END": "10:30",
            "MAX_VALID_TRIGGERS": 2,
        },
    )
    _compile(code)
    assert 'ctx.state["lower_low"]' in code and 'ctx.state["upper_high"]' in code
    assert 'ctx.open_trade("lower", build_ccs)' in code
    assert 'ctx.open_trade("upper", build_pcs)' in code


def test_invalid_signal_type_is_rejected_not_traded_as_fixed_time():
    """An unregistered model key is an error (it used to degrade silently to a
    fixed-time entry, so a typo traded every day at 09:45)."""
    with pytest.raises(StrategyDefinitionError, match="Unknown entry model"):
        generate_strategy_code(
            "s_unknown_model",
            {"signal_type": "not_a_real_model", "STRUCTURE": "pcs", "ENABLE_LOWER": True},
        )

def test_entry_fill_is_recorded_per_label():
    """The entry record (premium and fill time) is kept per label.

    Replaces the old ``rec["entry_min"] = ENTRY_MIN_EPOCH - ...`` stamp, which
    was keyed by the bare label in ctx.state and never read. The record is
    ``ctx.state["entries"][label]`` with the fill's second of day (minutes
    since entry count from it). The unread minutes-to-close stamp
    (``entry_mtc``) is gone: the minutes to the close are read only by the
    exits' last-minute test (``_late``, its fallback when ctx.session_close()
    has no ``.hour``).
    """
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
    assert '{"premium": trade.entry_fill_price, "entry_sec": _sec(ctx)}' in code
    from backend.engine_parts import late_helper

    assert "entry_mtc" not in code and "minutes_to_close" not in code.replace(late_helper(), "")
    assert '(_sec(ctx) - entry["entry_sec"]) / 60.0' in _manage(code)
    filled = code[code.index("def on_order_filled"):]
    assert "_entry_record(ctx, t)" in filled
    assert "entry = _entry_record(ctx, trade)" in _manage(code)


# ---------------------------------------------------------------------------
# G9: the 'Settings in effect' header is the single source the code reads
# ---------------------------------------------------------------------------

import json  # noqa: E402
from pathlib import Path  # noqa: E402

from backend.starlark_gen import MAX_CODE_BYTES  # noqa: E402

_LIVE_HEADER = "# Settings in effect (catalog units): edit to change."
_SHAPE_HEADER = "# Code shape (not read by it): regenerate to change."
_ID_64 = "x" * 64   # the size check counts the id as if it were 64 characters


def _canonical_definitions() -> list[tuple[str, dict]]:
    path = Path(__file__).resolve().parents[1] / "samples" / "strategies_import.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    return [(s["strategy_id"], {"signal_type": s["signal_type"], **s["parameters"]}) for s in data["strategies"]]


_CANONICAL = _canonical_definitions()


def _header(code: str, title: str) -> dict[str, str]:
    """``{NAME: value literal}`` of one header block (up to the blank line ending it)."""
    lines = code.splitlines()
    out: dict[str, str] = {}
    for line in lines[lines.index(title) + 1:]:
        if not line.strip():
            break
        m = re.match(r"^([A-Z_][A-Z0-9_]*) = (.+)$", line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def _is_number(literal: str) -> bool:
    try:
        value = ast.literal_eval(literal)
    except (ValueError, SyntaxError):
        return False
    return isinstance(value, (int, float)) and not isinstance(value, bool)


#: Definitions with the bundled-data filters, the IV level, the expected-move / OTM % strikes and the
#: ITM % stop, so the header checks cover their settings too (each fits the size limit).
_RULE_DEFINITIONS = {
    "bundled/sma_ivr_atm": {
        "signal_type": "time", "STRUCTURE": "ic", "DAILY_SMA_DAYS": 200, "DAILY_SMA_MODE": "BELOW",
        "DAILY_SMA_PCT": 0.5, "IV_RANK_MIN": 10, "IV_RANK_MAX": 90, "IV_SOURCE": "ATM_0DTE", "IV_MIN": 10,
        "IV_MAX": 40, "OUTSIDE_MARKET_DATA": "TRADE", "ITM_STOP_PCT": 2.0, "PROFIT_TARGET_PCT": 50,
        "STOP_LOSS_PCT": 200, "STOP_SENSITIVITY": "PATIENT"},
    "bundled/ema_em": {
        "signal_type": "trend", "STRUCTURE": "ic", "EMA_CROSS_FAST": 20, "EMA_CROSS_SLOW": 40,
        "EMA_CROSS_THRESHOLD_PCT": 0.05, "EMA_CROSS_DIRECTION": "ABOVE", "SHORT_EM_PCT": 100,
        "SHORT_EM_RULE": "BREAKEVENS", "ITM_STOP_PCT": 1.5, "VIX_MAX": 30},
    "otm/pcs": {
        "signal_type": "time", "STRUCTURE": "pcs", "SHORT_PUT_OTM_PCT": 1.0, "ITM_STOP_PCT": 2.0,
        "CLOSE_SHORT_ONLY": True, "STOP_LOSS_PCT": 200, "IV_MAX": 25},
    "otm_delta/ic": {
        "signal_type": "time", "STRUCTURE": "ic", "SHORT_CALL_OTM_PCT": 0.8, "SHORT_PUT_DELTA": 0.15,
        "SHORT_PUT_DELTA_MAX": 0.2, "ITM_STOP_PCT": 2.0},
}


def _g9_codes() -> list[tuple[str, str]]:
    """Every canonical definition, plus the widest combinations (every gate, exit and helper)."""

    # The canonical set holds definitions that embed bundled market data (always on).
    codes = [(sid, generate_strategy_code(sid, p)) for sid, p in _CANONICAL]
    codes += [(sid, generate_strategy_code("y" * 64, p)) for sid, p in sorted(_RULE_DEFINITIONS.items())]
    for model in sorted(_WIDEST_MODELS):
        for method in sorted(_WIDEST_EXITS):
            big = {**_EVERY_GATE, **_WIDEST_MODELS[model], **_WIDEST_EXITS[method], **_WIDEST_ENTRY}
            if big["signal_type"] == "orb_dual_side":
                big.update(_DUAL_WIDEST)
            _debit_ready(big)
            codes.append(("%s/%s" % (model, method), generate_strategy_code("v", big)))
    return codes


_G9_CODES = _g9_codes()


def test_no_function_rebinds_a_header_constant():
    """A header name assigned inside a def would shadow the edited value (G9: 'SHORT_DELTA_STOP = 0.6' locals)."""
    for sid, code in _G9_CODES:
        names = set(_header(code, _LIVE_HEADER)) | set(_header(code, _SHAPE_HEADER))
        assert names, sid
        for node in ast.walk(ast.parse(code)):
            if not isinstance(node, ast.FunctionDef):
                continue
            for inner in ast.walk(node):
                targets = []
                if isinstance(inner, ast.Assign):
                    targets = inner.targets
                elif isinstance(inner, (ast.AugAssign, ast.For)):
                    targets = [inner.target]
                for target in targets:
                    for leaf in ast.walk(target):
                        if isinstance(leaf, ast.Name):
                            assert leaf.id not in names, (sid, node.name, leaf.id)
                for arg in (inner.args.args if isinstance(inner, ast.FunctionDef) else []):
                    assert arg.arg not in names, (sid, node.name, arg.arg)


_SPELLED_ACTION = re.compile(r"^(buy|sell) to (open|close)$")
_EXIT_CALLS = ("take_profit_order", "stop_loss_order")


def _spelled(node) -> bool:
    if isinstance(node, ast.IfExp):
        return _spelled(node.body) and _spelled(node.orelse)
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and bool(_SPELLED_ACTION.match(node.value))


def _leg_action_problems(code: str) -> list[str]:
    """The platform's rule for ``ctx.leg`` actions (Validate, 2026-12-24, docs/platform_notes.md 5.4).

    A bare "buy"/"sell" means "to open" inside a builder passed to ``ctx.open_trade`` and
    "to close" inside a take-profit / stop-loss order; anywhere else the leg cannot be told apart
    and the code is refused, unless the action is spelled out ("buy to close") or the helper
    building the leg is used only by a builder or inside the exit call.

    Conservative: it also flags bare legs built in the function that makes the exit call and
    passed to it through a local (the reference template does this and passes), so a flag means
    "not shown to be placeable", not "refused". The generated code passes it as it is.
    """
    tree = ast.parse(code)
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    builders = set()
    users: dict[str, set] = {name: set() for name in funcs}  # helper -> top-level defs referencing it
    in_exit_call: set[int] = set()
    for name, fn in funcs.items():
        for node in ast.walk(fn):
            if isinstance(node, ast.Name) and node.id in funcs and node.id != name:
                users[node.id].add(name)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "open_trade" and len(node.args) > 1 and isinstance(node.args[1], ast.Name):
                    builders.add(node.args[1].id)
                if node.func.attr in _EXIT_CALLS:
                    for arg in node.args + [k.value for k in node.keywords]:
                        in_exit_call.update(id(inner) for inner in ast.walk(arg))
    inside_defs = {id(inner) for fn in funcs.values() for inner in ast.walk(fn)}
    for node in ast.walk(tree):  # module-level references count as a use outside any builder
        if isinstance(node, ast.Name) and node.id in users and id(node) not in inside_defs:
            users[node.id].add(None)
    allowed = set(builders)
    grew = True
    while grew:
        grew = False
        for name, refs in users.items():
            if name not in allowed and refs and refs <= allowed:
                allowed.add(name)
                grew = True
    problems = []
    for name, fn in funcs.items():
        for node in ast.walk(fn):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "leg"):
                continue
            action = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "action"), None)
            if action is not None and _spelled(action):
                continue
            if name in allowed or id(node) in in_exit_call:
                continue
            problems.append("line %d in %s: ctx.leg action %s is neither spelled out nor in a builder / exit call"
                            % (node.lineno, name, ast.unparse(action) if action is not None else "missing"))
    return problems


def test_leg_action_checker_flags_the_refused_form():
    """The form Validate refused (bare actions in a helper whose legs are also used outside the exit call)."""
    refused = (
        "def _natural(ctx, trade):\n"
        "    legs = []\n"
        "    for p in trade.legs:\n"
        "        s = p.direction == \"short\"\n"
        "        legs.append(ctx.leg(p.instrument, \"buy\" if s else \"sell\", p.quantity))\n"
        "    return legs\n"
        "def build_pcs(ctx):\n"
        "    o = ctx.option(5000, \"put\")\n"
        "    return [[ctx.leg(o, \"sell\", 1)], 1.0, \"credit\"]\n"
        "def on_tick(ctx):\n"
        "    ctx.open_trade(\"primary\", build_pcs)\n"
        "    for t in ctx.trades():\n"
        "        n = _natural(ctx, t)\n"
        "        ctx.take_profit_order(t, n, 0.05, \"debit\")\n"
    )
    problems = _leg_action_problems(refused)
    assert len(problems) == 1 and "_natural" in problems[0], problems
    spelled = refused.replace('"buy" if s else "sell"', '"buy to close" if s else "sell to close"')
    assert _leg_action_problems(spelled) == []
    inline = refused.replace("ctx.take_profit_order(t, n, 0.05", "ctx.take_profit_order(t, [ctx.leg(o, \"buy\", 1) for o in n], 0.05")
    assert _leg_action_problems(inline) == ["line 5 in _natural: ctx.leg action 'buy' if s else 'sell' is neither "
                                            "spelled out nor in a builder / exit call"]


def test_every_leg_action_is_one_the_platform_can_tell_apart():
    """Validate refused 78 of 81 strategies when _natural built closing legs with bare "buy"/"sell"."""
    for sid, code in _G9_CODES:
        assert _leg_action_problems(code) == [], sid


def test_every_numeric_setting_in_effect_is_read_by_the_code():
    """Each numeric constant of the live block is used somewhere besides its own definition line."""
    for sid, code in _G9_CODES:
        live = _header(code, _LIVE_HEADER)
        assert "POSITION_SIZE" in live, sid
        for name, literal in live.items():
            if not _is_number(literal):
                continue
            rest = code.replace("\n%s = %s\n" % (name, literal), "\n", 1)
            assert re.search(r"\b%s\b" % name, rest), (sid, name)


def test_the_shape_block_holds_no_number_the_code_reads():
    """The shape block is what decides the emitted code; editing it there would be inert."""
    for sid, code in _G9_CODES:
        for name, literal in _header(code, _SHAPE_HEADER).items():
            if name == "MAX_TRADES":   # the slot count is spelled out as labels; regenerate to change
                continue
            assert not _is_number(literal), (sid, name, literal)


def _program_tokens(code: str) -> list:
    """The tokens of ``code`` without its comments and blank lines, an indent's width aside."""
    import io
    import tokenize

    return [(t.type, "" if t.type == tokenize.INDENT else t.string)
            for t in tokenize.generate_tokens(io.StringIO(code).readline)
            if t.type not in (tokenize.COMMENT, tokenize.NL)]


def test_the_compact_form_is_the_same_program_in_fewer_bytes():
    """``compact_code`` (the form code with the pair window takes over the size limit) leaves out only what is
    not part of a Starlark program, inside the functions: comment lines, the comment ending a line, blank
    lines, and half of each indent (2 spaces a level). Over every canonical strategy and every widest
    combination: the same tokens (comments and blank lines left out, an indent's width aside) and the same
    syntax tree, every top-level line kept in order (the header blocks the Code view explains, the settings,
    the data tables) with the note added to the header, no comment left inside a function, and a second pass
    changes nothing."""
    import io
    import tokenize

    from backend.starlark_gen import COMPACT_NOTE, compact_code

    compacted = 0
    for sid, code in _G9_CODES:
        if COMPACT_NOTE in code:   # generated in compact form (bundled/ema_em: over the limit with comments)
            assert compact_code(code) == code, sid
            compacted += 1
            continue
        small = compact_code(code)
        assert _program_tokens(small) == _program_tokens(code), sid
        assert ast.dump(ast.parse(small)) == ast.dump(ast.parse(code)), sid
        assert len(small.encode("utf-8")) < len(code.encode("utf-8")) - 1000, sid
        top = [ln for ln in code.split("\n") if ln and not ln[0].isspace()]
        assert [ln for ln in small.split("\n") if ln and not ln[0].isspace() and ln != COMPACT_NOTE] == top, sid
        lines = small.split("\n")
        assert lines[lines.index("# DO NOT EDIT MANUALLY") + 1] == COMPACT_NOTE and small.count(COMPACT_NOTE) == 1
        assert _header(small, _LIVE_HEADER) == _header(code, _LIVE_HEADER)
        inside = set()
        for node in ast.parse(small).body:
            if isinstance(node, ast.FunctionDef):
                body = lines[node.lineno:node.end_lineno]
                assert all(ln.strip() for ln in body), (sid, node.name)
                assert min(len(ln) - len(ln.lstrip(" ")) for ln in body) == 2, (sid, node.name)
                inside.update(range(node.lineno + 1, node.end_lineno + 1))
        comments = [t.start[0] for t in tokenize.generate_tokens(io.StringIO(small).readline)
                    if t.type == tokenize.COMMENT]
        assert comments and not inside.intersection(comments), sid
        assert compact_code(small) == small, sid
    assert compacted <= 1 and len(_G9_CODES) - compacted > 80


def test_the_compact_form_of_a_small_program_and_of_code_it_cannot_vouch_for():
    """What ``compact_code`` keeps and drops, line by line; code it cannot show to be the same program (a
    string over lines inside a function, code that does not parse) comes back as it is."""
    from backend.starlark_gen import COMPACT_NOTE, compact_code

    code = ("# DO NOT EDIT MANUALLY\nX = 1  # kept: top level\n\n\ndef f(ctx):\n    # gone\n"
            "    if X == 1:  # cut\n        return \"#\"\n\n    return [\n        X,\n    ]\n")
    assert compact_code(code) == ("# DO NOT EDIT MANUALLY\n%s\nX = 1  # kept: top level\n\n\ndef f(ctx):\n"
                                  "  if X == 1:\n    return \"#\"\n  return [\n    X,\n  ]\n" % COMPACT_NOTE)
    for odd in ('def f():\n    x = """a\n    b"""\n    return x\n', "def f(:\n"):
        assert compact_code(odd) == odd


def test_every_canonical_script_fits_the_platform_size_limit():

    for sid, p in _CANONICAL:
        size = len(generate_strategy_code(_ID_64, p).encode("utf-8"))
        assert size <= MAX_CODE_BYTES, (sid, size)


def _edit(code: str, name: str, value: str) -> str:
    pattern = r"(?m)^%s = .*$" % name
    assert len(re.findall(pattern, code)) == 1, name
    return re.sub(pattern, "%s = %s" % (name, value), code)


def _definition(sid: str, **changes) -> dict:
    return {**dict(_CANONICAL)[sid], **changes}


def test_editing_short_call_delta_in_the_header_moves_the_sold_call():
    """ccs_25_60_open: SHORT_CALL_DELTA 0.25 -> 0.30 (and its MAX bound 0.26 -> 0.32, which must
    contain the target) sells the strike the regenerated 0.30 definition sells."""
    pytest.importorskip("starlark")
    from starlark_harness import Harness

    def sold(code):
        h = Harness(code)
        probe = h.probe_builder("build_ccs", minutes_to_close=330)
        assert probe.error is None and not probe.returned_none and probe.problems == [], probe
        (strike,) = [k for a, t, k, _ in probe.legs if a == "sell" and t == "call"]
        return strike, h.chain_model.quote(5000.0, 330, 16.0, strike, "call")["delta"]

    code = generate_strategy_code("ccs_25_60_open", _definition("ccs_25_60_open"))
    edited = _edit(_edit(code, "SHORT_CALL_DELTA", "0.3"), "SHORT_CALL_DELTA_MAX", "0.32")
    regenerated = generate_strategy_code("ccs_25_60_open", _definition(
        "ccs_25_60_open", SHORT_CALL_DELTA=0.30, SHORT_CALL_DELTA_MAX=0.32))
    before, after = sold(code), sold(edited)
    assert after == sold(regenerated)
    assert after[0] < before[0]                       # a higher-delta call sits nearer the money
    assert abs(after[1] - 0.30) < abs(before[1] - 0.30)
    # the bound is live too: MAX back at 0.26 keeps the sold call at or under 0.26 delta
    capped = sold(_edit(code, "SHORT_CALL_DELTA", "0.3"))
    assert capped[1] <= 0.26 + 1e-9 < after[1]


def test_editing_position_size_in_the_header_sizes_every_leg():
    pytest.importorskip("starlark")
    from starlark_harness import Harness

    code = generate_strategy_code("ccs_25_60_open", _definition("ccs_25_60_open"))
    legs = Harness(_edit(code, "POSITION_SIZE", "2")).probe_builder("build_ccs").legs
    assert legs and {q for _, _, _, q in legs} == {2}
    assert {q for _, _, _, q in Harness(code).probe_builder("build_ccs").legs} == {1}
    regenerated = generate_strategy_code("ccs_25_60_open", _definition("ccs_25_60_open", POSITION_SIZE=2))
    assert Harness(regenerated).probe_builder("build_ccs").legs == legs


def test_editing_stop_loss_pct_in_the_header_moves_the_stop():
    """STOP_LOSS_PCT 200 -> 300: the stop fires when the cost reaches 4x the credit, not 3x (the natural
    cost: the short bought at its ask, the wing sold at its bid, 0.10 above the mids here)."""
    pytest.importorskip("starlark")
    import math

    from starlark_harness import Harness, ScriptedChain, session

    definition = {"signal_type": "time", "STRUCTURE": "pcs", "ENTRY_TIME_START": "09:45",
                  "ENTRY_TIME_END": "15:00", "STOP_LOSS_PCT": 200}
    code = generate_strategy_code("g9_stop", definition)
    probe = Harness(code).probe_builder("build_pcs", minutes_to_close=375)
    (short,) = [(k, t) for a, t, k, _ in probe.legs if a == "sell"]
    (wing,) = [(k, t) for a, t, k, _ in probe.legs if a == "buy"]
    credit, wing_mid = 2.0, 0.5
    # the cost to close at the mids grows 0.21 a minute from the 2.00 credit, the natural one is 0.10
    # above it: 3x (6.00) at minute 19 (18.6), 4x (8.00) at minute 29 (28.1)
    mids = {wing: wing_mid,
            short: lambda k: credit + 0.21 * math.floor(k + 1e-9) + wing_mid}

    def stop_at(text):
        chain = ScriptedChain(mids=mids, t0="09:45")
        result = Harness(text, chain=chain).run([session("2025-03-04", 5000.0, end="11:00")])
        assert result.errors == [], result.errors[:3]
        (decided,) = result.logs("exit")
        return decided["time"], decided["fields"]["reason"]

    assert stop_at(code) == ("10:04:00", "stop_loss")
    edited = _edit(code, "STOP_LOSS_PCT", "300")
    assert stop_at(edited) == ("10:14:00", "stop_loss")
    assert stop_at(generate_strategy_code("g9_stop", {**definition, "STOP_LOSS_PCT": 300})) == ("10:14:00", "stop_loss")
