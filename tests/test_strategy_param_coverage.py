"""Every catalog parameter either changes the generated strategy or says why not.

Regressions ENTRY-19 / ORB-13: optimizer sweeps ran over parameters the
generator never read (IV rank, GEX, beta weight, DTE, frequency, weekly /
monthly caps, ORB_CANDLE_CLOSE, TREND_DIRECTION ...), so every point of the
sweep produced identical code and identical results. Now each parameter is
one of:

* ``support == "strategy"``: some valid value changes the generated logic
  (or a module constant the logic reads), in the context where it applies;
* ``support == "informational"``: kept for display, documented as such;
* ``support == "unsupported"``: any non-neutral value is rejected with the
  reason, so a sweep over it fails loudly instead of running inertly.

Deprecated legacy names are folded into their replacements on import.
"""

from __future__ import annotations

import re

import pytest

from backend.param_catalog import ALL_PARAMS, UNSUPPORTED_FEATURES, canonicalise_definition
from backend.signals.entrymodels import ENTRY_MODELS
from backend.starlark_gen import StrategyDefinitionError, generate_strategy_code

#: Where a parameter applies: base definition plus the switches it needs.
_BASE = {"signal_type": "time", "STRUCTURE": "ic"}
_CONTEXT: dict[str, dict] = {
    "MINUTES_BETWEEN_POSITIONS": {"MAX_DAILY_TRADES": 2},
    "EMA_LENGTH": {"EMA_ENABLED": True, "EMA_PRICE_MODE": "PRICE_ABOVE_EMA"},
    "EMA_PRICE_MODE": {"EMA_ENABLED": True},
    "EMA_THRESHOLD_PCT": {"EMA_ENABLED": True, "EMA_PRICE_MODE": "PRICE_ABOVE_EMA"},
    "EMA_ENABLED": {"EMA_PRICE_MODE": "PRICE_ABOVE_EMA"},
    "SMA_LENGTH": {"SMA_ENABLED": True, "SMA_PRICE_MODE": "PRICE_ABOVE_SMA"},
    "SMA_PRICE_MODE": {"SMA_ENABLED": True},
    "SMA_THRESHOLD_PCT": {"SMA_ENABLED": True, "SMA_PRICE_MODE": "PRICE_ABOVE_SMA"},
    "SMA_ENABLED": {"SMA_PRICE_MODE": "PRICE_ABOVE_SMA"},
    "RSI_ENABLED": {"RSI_MODE": "ABOVE_LEVEL"},
    "RSI_PERIOD": {"RSI_ENABLED": True, "RSI_MODE": "ABOVE_LEVEL"},
    "RSI_LEVEL": {"RSI_ENABLED": True, "RSI_MODE": "ABOVE_LEVEL"},
    "RSI_MODE": {"RSI_ENABLED": True},
    "SHORT_CALL_DELTA": {"STRUCTURE": "ccs"},
    "SHORT_PUT_DELTA": {"STRUCTURE": "pcs"},
    "LONG_PUT_METHOD": {"STRUCTURE": "pcs", "LONG_PUT_METHOD": "DELTA", "LONG_PUT_VALUE": 0.05},
    "LONG_PUT_VALUE": {"STRUCTURE": "pcs"},
    "LONG_CALL_METHOD": {"STRUCTURE": "ccs", "LONG_CALL_METHOD": "DELTA", "LONG_CALL_VALUE": 0.05},
    "LONG_CALL_VALUE": {"STRUCTURE": "ccs"},
    "SPREAD_WIDTH": {"STRUCTURE": "pcs"},
    "SPREAD_WIDTH_PCT": {"STRUCTURE": "pcs"},
    "MAX_SPREAD_WIDTH": {"STRUCTURE": "pcs", "LONG_PUT_METHOD": "PREMIUM", "LONG_PUT_VALUE": 0.05},
    "WING_WIDTH": {"STRUCTURE": "short_straddle"},
    "STRANGLE_LONG_METHOD": {"STRUCTURE": "short_strangle", "STRANGLE_LONG_VALUE": 25},
    "STRANGLE_LONG_VALUE": {"STRUCTURE": "short_strangle"},
    "STOP_SENSITIVITY": {"STOP_LOSS_PCT": 200},
    "ARM_PCT": {"EXIT_METHOD": "trailing_profit", "TRAIL_PCT": 10, "PROFIT_TARGET_PCT": 90, "ARM_PCT": 20},
    "TRAIL_PCT": {"EXIT_METHOD": "trailing_stop", "TRAIL_PCT": 10},
    "GRADUATED_TP": {"EXIT_METHOD": "graduated_tp", "GRADUATED_TP": "(30,80),(60,40)"},
    "GRADUATED_SL": {"EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(30,-150),(60,-100)"},
    "EXIT_METHOD": {"ARM_PCT": 20, "TRAIL_PCT": 10, "PROFIT_TARGET_PCT": 90},
    "SELL_ABANDONED_LONG": {"CLOSE_SHORT_ONLY": True, "STRUCTURE": "pcs"},
    "CLOSE_SHORT_ONLY": {"STRUCTURE": "pcs"},
    "PREMIUM_MAX": {},
    "LOWER_STRUCTURE": {"STRUCTURE": "pcs", "LOWER_STRUCTURE": "ccs"},
    "UPPER_STRUCTURE": {"STRUCTURE": "pcs", "LOWER_STRUCTURE": "ccs"},
    "OUTSIDE_EVENT_CALENDAR": {"FOMC_AVOIDANCE_DAYS": 1},
    "TRAIL_SENSITIVITY": {"EXIT_METHOD": "trailing_stop", "TRAIL_PCT": 10},
    # G2-G4: the bounds act on a delta-sold short, the centre on a fly body, the stop times on a stop
    "SHORT_PUT_DELTA_MIN": {"STRUCTURE": "pcs"},
    "SHORT_PUT_DELTA_MAX": {"STRUCTURE": "pcs"},
    "SHORT_CALL_DELTA_MIN": {"STRUCTURE": "ccs"},
    "SHORT_CALL_DELTA_MAX": {"STRUCTURE": "ccs"},
    "CENTER_CALL_DELTA": {"STRUCTURE": "short_butterfly", "WING_WIDTH": 25},
    "CENTER_PUT_DELTA": {"STRUCTURE": "short_butterfly", "WING_WIDTH": 25},
    "EARLIEST_STOP_TIME": {"STOP_LOSS_PCT": 200},
    "LATEST_STOP_TIME": {"STOP_LOSS_PCT": 200},
    **{"%s_DAYS_%s" % (event, side): {"AVOID_%s" % event: True}
       for event in ("FOMC", "CPI", "NFP") for side in ("BEFORE", "AFTER")},
    # bundled market data: the daily SMA, the IV level source, the EMA crossover, the coverage policy
    "DAILY_SMA_MODE": {"DAILY_SMA_DAYS": 8, "DAILY_SMA_MODE": "ABOVE"},
    "DAILY_SMA_PCT": {"DAILY_SMA_DAYS": 8, "DAILY_SMA_MODE": "ABOVE"},
    "DAILY_SMA_DAYS": {"DAILY_SMA_MODE": "ABOVE"},
    "OUTSIDE_MARKET_DATA": {"DAILY_SMA_DAYS": 8, "DAILY_SMA_MODE": "ABOVE"},
    "DAILY_RSI_PERIOD": {"DAILY_RSI_MODE": "ABOVE", "DAILY_RSI_LEVEL": 50},
    "DAILY_RSI_LEVEL": {"DAILY_RSI_PERIOD": 14, "DAILY_RSI_MODE": "ABOVE", "DAILY_RSI_LEVEL": 50},
    "DAILY_RSI_MODE": {"DAILY_RSI_PERIOD": 14, "DAILY_RSI_MODE": "ABOVE", "DAILY_RSI_LEVEL": 50},
    "IV_SOURCE": {"IV_MAX": 30},
    **{name: {"EMA_CROSS_FAST": 20, "EMA_CROSS_SLOW": 40}
       for name in ("EMA_CROSS_FAST", "EMA_CROSS_SLOW", "EMA_CROSS_THRESHOLD_PCT", "EMA_CROSS_DIRECTION")},
    # expected-move / OTM% strikes and the ITM stop
    "SHORT_EM_RULE": {"SHORT_EM_PCT": 100},
    "SHORT_PUT_OTM_PCT": {"STRUCTURE": "pcs"},
    "SHORT_CALL_OTM_PCT": {"STRUCTURE": "ccs"},
    "ITM_STOP_PCT": {"STRUCTURE": "pcs"},
}

#: Values to try first for parameters whose interesting values are not generic.
_CANDIDATES: dict[str, list] = {
    "DAYS_OF_WEEK": ["MWF"],
    "ENTRY_TIME_START": ["10:00"],
    "ENTRY_TIME_END": ["15:00"],
    "EXIT_TIME": ["15:00"],
    "ORB_FIRST_BAR": ["09:45"],
    "ORB_RANGE_END": ["10:00"],
    "ORB_TIME_START": ["09:45"],
    "ORB_TIME_END": ["10:00"],
    "ORB_FADE_BEFORE": ["11:30"],
    "LOWER_RANGE_END": ["10:00"],
    "UPPER_RANGE_END": ["10:00"],
    "LOWER_FIRST_BAR": ["10:45"],
    "UPPER_FIRST_BAR": ["10:45"],
    "GRADUATED_TP": ["(30,90),(60,40)"],
    "GRADUATED_SL": ["(30,-200),(60,-100)"],
    "ARM_PCT": [30.0],
    "TRAIL_PCT": [20.0],
    "LONG_PUT_METHOD": ["PREMIUM"],
    # WIDTH and DELTA values never overlap: the method is switched with a value of its unit
    "STRANGLE_LONG_METHOD": [{"STRANGLE_LONG_METHOD": "DELTA", "STRANGLE_LONG_VALUE": 0.05}],
    "LONG_CALL_METHOD": ["PREMIUM"],
    "MOVE_FROM_TODAY_HIGH": [-0.3],
    "VIX_MOVE_GATE": [2.0],
    "GAP_GATE": [0.5],
    "LOWER_STRUCTURE": ["ic"],
    "UPPER_STRUCTURE": ["ic"],
    "SHORT_DELTA_STOP": [0.6],
    "MAX_SPREAD_WIDTH": [10.0],
    "LONG_PUT_VALUE": [10.0],
    "LONG_CALL_VALUE": [10.0],
    "PREMIUM_MIN": [0.5],
    "PREMIUM_MAX": [5.0],
    "MOVE_FROM_OPEN_MIN": [0.3],
    "MOVE_FROM_OPEN_MAX": [-0.2],
    "MOVE_FROM_PRIOR_CLOSE_MIN": [-1.0],
    "MOVE_FROM_PRIOR_CLOSE_MAX": [0.0],
    "SHORT_PUT_DELTA_MIN": [0.1],
    "SHORT_PUT_DELTA_MAX": [0.3],
    "SHORT_CALL_DELTA_MIN": [0.1],
    "SHORT_CALL_DELTA_MAX": [0.3],
    "CENTER_CALL_DELTA": [0.51],
    "CENTER_PUT_DELTA": [0.49],
    "EARLIEST_STOP_TIME": ["10:00"],
    "LATEST_STOP_TIME": ["15:30"],
    # the EMA periods are limited to the bundled seed periods
    "EMA_CROSS_FAST": [10],
    "EMA_CROSS_SLOW": [45],
}


def _model_for(name: str) -> str:
    for key, model in ENTRY_MODELS.items():
        if model.available and name in model.params:
            return key
    if name in ("ORB_FADE_PCT", "ORB_FADE_BEFORE"):
        return "orb_fade"
    return "time"


def _context(name: str) -> dict:
    model = _model_for(name)
    base = dict(_BASE, signal_type=model)
    if model == "orb_dual_side":
        base["STRUCTURE"] = "ic"
    base.update(_CONTEXT.get(name, {}))
    return base


def _logic(code: str) -> tuple[list[str], dict[str, str]]:
    """(code lines without comments / module constants, module constants read by the code)."""
    lines, constants = [], {}
    for line in code.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = re.match(r"^([A-Z_][A-Z0-9_]*) = (.*)$", line)
        if m:
            constants[m.group(1)] = m.group(2)
            continue
        lines.append(line)
    body = "\n".join(lines)
    # PLATFORM_ENTRY_WINDOW is read by the platform itself
    used = {k: v for k, v in constants.items()
            if k == "PLATFORM_ENTRY_WINDOW" or re.search(r"\b%s\b" % k, body)}
    return lines, used


def _candidates(name: str, definition: dict, current) -> list:
    out = list(_CANDIDATES.get(name, []))
    kind = definition["param_type"]
    if kind == "boolean":
        out.append(not bool(current))
    elif kind == "select":
        out += [o for o in definition.get("options", []) if o != current]
    elif kind == "number":
        lo, hi = definition.get("min_value"), definition.get("max_value")
        default = definition.get("default")
        for v in (default * 2 if isinstance(default, (int, float)) and default else None,
                  lo, hi, (lo + hi) / 2 if lo is not None and hi is not None else None, 1, 2, 0.5):
            if v is not None and v != current:
                out.append(int(v) if isinstance(default, int) and float(v).is_integer() else v)
    return out


def _generate(params: dict):
    try:
        return generate_strategy_code("cov", params)
    except (StrategyDefinitionError, ValueError):
        return None


STRATEGY_PARAMS = sorted(n for n, d in ALL_PARAMS.items()
                         if d.get("support") == "strategy" and not d.get("deprecated"))


@pytest.mark.parametrize("name", STRATEGY_PARAMS)
def test_every_strategy_parameter_changes_the_generated_code(name):
    definition = ALL_PARAMS[name]
    if name == "STRUCTURE":
        a, b = _generate(dict(_BASE, STRUCTURE="pcs")), _generate(dict(_BASE, STRUCTURE="ccs"))
        assert _logic(a) != _logic(b)
        return
    base = _context(name)
    reference = _generate(base)
    assert reference is not None, (name, base)
    current = canonicalise_definition(base).get(name)
    if current is None:
        current = ENTRY_MODELS[base["signal_type"]].defaults.get(name, definition.get("default"))
    tried = []
    for value in _candidates(name, definition, current):
        change = value if isinstance(value, dict) else {name: value}
        code = _generate(dict(base, **change))
        tried.append(value)
        if code is not None and _logic(code) != _logic(reference):
            return
    pytest.fail("%s: no valid value changes the generated code in %s (tried %r)" % (name, base, tried))


@pytest.mark.parametrize("name", sorted(n for n, d in ALL_PARAMS.items() if d.get("support") == "unsupported"))
def test_unsupported_parameters_are_rejected_unless_neutral(name):
    definition = ALL_PARAMS[name]
    assert definition.get("support_note"), name
    feature = next(f for f, spec in UNSUPPORTED_FEATURES.items() if name in spec["params"])
    spec = UNSUPPORTED_FEATURES[feature]
    switch = spec.get("switch")
    neutral = definition.get("neutral") or [None]
    reference = generate_strategy_code("cov", _BASE)
    for value in neutral:
        if value is not None:
            assert _logic(generate_strategy_code("cov", dict(_BASE, **{name: value}))) == _logic(reference)
    if definition["param_type"] == "boolean":
        active = True
    elif definition["param_type"] == "select":
        active = next(o for o in definition["options"] if o not in neutral)
    else:
        active = definition.get("max_value") or 1
        if active in neutral:
            active = definition.get("min_value")
    params = dict(_BASE, **{name: active})
    if switch and switch != name:
        params[switch] = True
    with pytest.raises(StrategyDefinitionError):
        generate_strategy_code("cov", params)


def test_informational_parameters_are_documented_and_never_change_the_logic():
    reference = generate_strategy_code("cov", _BASE)
    informational = [n for n, d in ALL_PARAMS.items() if d.get("support") == "informational"]
    assert set(informational) >= {"DIRECTION", "FEE_PER_CONTRACT", "SLIPPAGE_ENTRY_PCT", "DTE_MAX"}
    for name in informational:
        definition = ALL_PARAMS[name]
        assert definition.get("support_note"), name
        if name == "DIRECTION":
            value = "both"   # matches the ic structure (a contradicting one is reported)
        elif definition["param_type"] == "number":
            value = definition.get("max_value") or 1
        else:
            continue
        code = generate_strategy_code("cov", dict(_BASE, **{name: value}))
        assert _logic(code) == _logic(reference), name


def test_every_parameter_has_a_support_class():
    for name, definition in ALL_PARAMS.items():
        assert definition.get("support") in ("strategy", "informational", "unsupported"), name
