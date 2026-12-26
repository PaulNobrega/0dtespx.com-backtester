"""Declared parameter units and the single percent conversion (CONTRACT section 1).

Regressions covered: EXIT-7 / ORB-11 / CLEAN-2 (magnitude-dependent percent
rescaling: 0.99 meant 0.99 % but 1.0 meant 0.01 %; 1000 % stops became 10 %),
ORB-M2 / ENTRY-21 (SHORT_CALL_DELTA default 0.022).
"""

from __future__ import annotations

import re

import pytest

from backend.param_catalog import (
    ALL_PARAMS,
    PARAM_UNITS,
    canonicalise_definition,
    get_catalog_for_builder,
    normalise_param_value,
    percent_to_fraction,
    validate_param_value,
)
from backend.signals.entrymodels import ENTRY_MODELS
from backend.starlark_gen import generate_strategy_code, normalise_params

CONTRACT_UNITS = {"percent", "delta", "points", "usd", "minutes", "time", "count", "bool",
                  "enum", "list", "text"}


def test_every_catalog_parameter_declares_a_unit():
    assert set(PARAM_UNITS) >= CONTRACT_UNITS
    for name, definition in ALL_PARAMS.items():
        assert definition.get("unit") in PARAM_UNITS, name
        if definition["param_type"] == "boolean":
            assert definition["unit"] == "bool", name
        if definition["param_type"] == "select":
            assert definition["unit"] == "enum", name
        if name.endswith("_PCT") and definition["param_type"] == "number":
            assert definition["unit"] == "percent", name
        if name.endswith("_DELTA") and definition["param_type"] == "number":
            assert definition["unit"] == "delta", name


def test_builder_catalog_exposes_units_and_method_dependent_units():
    defs = get_catalog_for_builder()["definitions"]
    assert all("unit" in d for d in defs.values())
    assert defs["STOP_LOSS_PCT"]["unit"] == "percent"
    assert defs["SPREAD_WIDTH"]["unit"] == "points"
    wing = defs["LONG_PUT_VALUE"]
    assert wing["unit_method_param"] == "LONG_PUT_METHOD"
    assert wing["units_by_method"] == {"WIDTH": "points", "PREMIUM": "usd", "DELTA": "delta"}
    assert defs["STRUCTURE"]["required"] is True
    assert defs["STRUCTURE"]["default"] is None


@pytest.mark.parametrize("value,expected", [(50, 0.5), (0.5, 0.005), (1.0, 0.01), (0.99, 0.0099),
                                            (1000, 10.0), (0, 0.0)])
def test_percent_to_fraction_is_exactly_v_over_100(value, expected):
    assert percent_to_fraction(value) == pytest.approx(expected)


@pytest.mark.parametrize("name", ["STOP_LOSS_PCT", "PROFIT_TARGET_PCT", "ARM_PCT", "TRAIL_PCT",
                                  "ORB_HIGH_PCT", "LOWER_PADDING_PCT", "SPREAD_WIDTH_PCT"])
@pytest.mark.parametrize("value", [0.5, 0.99, 1.0, 9.99, 10.0, 1000.0])
def test_canonicalisation_never_rescales_numbers(name, value):
    assert normalise_param_value(name, value) == value
    assert canonicalise_definition({name: value})[name] == value
    assert normalise_params({name: value})[name] == value


@pytest.mark.parametrize("name,text,number", [
    ("SHORT_PUT_DELTA", "0.25", 0.25), ("STOP_LOSS_PCT", "200", 200.0), ("PROFIT_TARGET_PCT", " 50 ", 50.0),
    ("MAX_DAILY_TRADES", "2", 2.0), ("LONG_PUT_VALUE", "5", 5.0), ("MOVE_FROM_OPEN_MAX", "-0.2", -0.2),
    ("MOVE_FROM_PRIOR_CLOSE_MAX", "0", 0.0),
])
def test_numeric_strings_of_number_parameters_are_parsed_never_rescaled(name, text, number):
    """Residual CONTRACT-5: '0.25' / '200' were left as strings, so the per-name check refused
    what validate_definition and generation accept."""
    value = normalise_param_value(name, text)
    assert value == number and isinstance(value, float)
    assert validate_param_value(name, value)
    assert canonicalise_definition({name: text})[name] == number


def test_a_legacy_move_string_is_parsed_then_folded_into_its_bound():
    """The legacy one-sided MOVE_FROM_OPEN_PCT "-0.2" is -0.2 % (never rescaled), a maximum."""
    assert canonicalise_definition({"MOVE_FROM_OPEN_PCT": "-0.2"}) == {"MOVE_FROM_OPEN_MAX": -0.2}
    assert canonicalise_definition({"MOVE_FROM_OPEN": "0.3"}) == {"MOVE_FROM_OPEN_MIN": 0.3}


@pytest.mark.parametrize("name,value", [("SHORT_PUT_DELTA", "quarter"), ("STOP_LOSS_PCT", "nan"),
                                        ("STOP_LOSS_PCT", "200%"), ("STRUCTURE", "5"), ("ENTRY_TIME_START", "10")])
def test_other_strings_are_left_for_validation(name, value):
    if name in ("STRUCTURE", "ENTRY_TIME_START"):
        assert normalise_param_value(name, value) != 5.0 and normalise_param_value(name, value) != 10.0
    else:
        assert normalise_param_value(name, value) == value
        assert not validate_param_value(name, value)


def test_whole_deltas_are_not_guessed():
    """25 is not silently 0.25: it stays 25 and fails the 0-1 range check."""
    assert canonicalise_definition({"SHORT_PUT_DELTA": 25})["SHORT_PUT_DELTA"] == 25
    assert not validate_param_value("SHORT_PUT_DELTA", 25)
    assert validate_param_value("SHORT_PUT_DELTA", 0.25)


def _emitted(code: str, pattern: str) -> float:
    match = re.search(pattern, code)
    assert match, pattern
    return float(match.group(1))


@pytest.mark.parametrize("values", [[0.5, 0.99, 1.0, 1.5, 2.0]])
def test_orb_extension_and_padding_scale_monotonically(values):
    """Regression ORB-11: values >= 1 were divided by 100 twice."""
    ext, pad = [], []
    for v in values:
        code = generate_strategy_code("t", {"signal_type": "orb", "STRUCTURE": "pcs", "ORB_TIME_START": "09:31",
                                            "ORB_TIME_END": "10:00", "ORB_HIGH_PCT": v})
        ext.append(_emitted(code, r"ctx\.cmp\(c, hi \* ([0-9.]+)\) > 0") - 1.0)
        code = generate_strategy_code("t", {"signal_type": "orb_dual_side", "STRUCTURE": "ccs", "ENABLE_LOWER": True,
                                            "ENABLE_UPPER": False, "LOWER_RANGE_END": "10:00",
                                            "LOWER_PADDING_PCT": v})
        pad.append(1.0 - _emitted(code, r'ctx\.cmp\(c, ctx\.state\["lower_low"\] \* ([0-9.]+)\) < 0'))
    assert ext == pytest.approx([v / 100 for v in values])
    assert pad == pytest.approx([v / 100 for v in values])


def test_stop_and_target_scale_monotonically():
    """Regression EXIT-7 / CLEAN-2: SL 9.99 meant 999 % but SL 10 meant 10 %;
    PT 1.0 meant 1 % next to PT 0.99 meaning 99 %. One rule now: v / 100."""
    stops, targets = [], []
    for v in (9.99, 10.0, 200.0, 1000.0, 2000.0):
        code = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "pcs", "STOP_LOSS_PCT": v})
        # the header keeps the catalog value; the code converts it once (v / 100)
        stops.append(_emitted(code, r"\nSTOP_LOSS_PCT = ([0-9.]+)\n") / 100.0)
        assert "ctx.cmp(fraction, -STOP_LOSS_PCT / 100.0) <= 0" in code
    for v in (0.99, 1.0, 50.0, 100.0):
        code = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "call_debit_spread",
                                            "PROFIT_TARGET_PCT": v})
        targets.append(_emitted(code, r"\nPROFIT_TARGET_PCT = ([0-9.]+)\n") / 100.0)
        assert "ctx.cmp(fraction, PROFIT_TARGET_PCT / 100.0) >= 0" in code
    assert stops == pytest.approx([0.0999, 0.1, 2.0, 10.0, 20.0])
    assert targets == pytest.approx([0.0099, 0.01, 0.5, 1.0])


def test_short_call_delta_default_is_a_sane_twenty_delta():
    """Regression ORB-M2 / ENTRY-21: the catalog default was 0.022 (2-delta)."""
    assert ALL_PARAMS["SHORT_CALL_DELTA"]["default"] == pytest.approx(0.20)
    assert ALL_PARAMS["SHORT_PUT_DELTA"]["default"] == pytest.approx(0.20)
    code = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "ccs"})
    assert "SHORT_CALL_DELTA = 0.2\n" in code and 'ctx.find_strike_by_delta("call", SHORT_CALL_DELTA)' in code
    code = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "ic"})
    assert "SHORT_PUT_DELTA = 0.2\n" in code and "SHORT_CALL_DELTA = 0.2\n" in code
    assert 'find_strike_by_delta("put", SHORT_PUT_DELTA)' in code
    assert 'find_strike_by_delta("call", SHORT_CALL_DELTA)' in code


def test_enums_are_case_insensitive_and_canonical():
    assert normalise_param_value("TREND_DIRECTION", "BOTH") == "both"
    assert normalise_param_value("LONG_PUT_METHOD", "premium") == "PREMIUM"
    assert normalise_param_value("STRUCTURE", "Iron_Condor") == "ic"
    assert normalise_param_value("STRUCTURE", "PCS") == "pcs"
    assert validate_param_value("TREND_DIRECTION", "Up")
    assert validate_param_value("STRUCTURE", "IRON_BUTTERFLY")
    assert not validate_param_value("STRUCTURE", "naked_put")
    for model in ENTRY_MODELS.values():
        for name, value in model.defaults.items():
            definition = ALL_PARAMS.get(name)
            if definition and definition["param_type"] == "select":
                assert value in definition["options"], (model.key, name, value)


def test_legacy_long_delta_alias_implies_the_delta_method():
    p = canonicalise_definition({"STRUCTURE": "pcs", "LONG_PUT_DELTA": 0.05})
    assert p["LONG_PUT_VALUE"] == 0.05 and p["LONG_PUT_METHOD"] == "DELTA"
    p = canonicalise_definition({"STRUCTURE": "pcs", "LONG_PUT_DELTA": 0.05, "LONG_PUT_METHOD": "PREMIUM"})
    assert p["LONG_PUT_METHOD"] == "PREMIUM"
