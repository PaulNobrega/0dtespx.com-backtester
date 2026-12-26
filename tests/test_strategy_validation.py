"""Validation reports fatal problems and no-effect warnings separately.

Regressions covered (rework round 1 of lane gen):

* EXIT-11 / EXIT-16 -- ``validate_exit_method`` returned "no effect"
  notices (e.g. "STOP_LOSS_PCT=200 can never trigger on a debit structure")
  in the same list as fatal problems. The backend rejects on any message and
  the builder seeds the catalog-default STOP_LOSS_PCT=200, so every
  UI-built debit strategy was refused. Fatal problems and warnings are now
  separate (``validate_*`` vs ``definition_warnings``).
* ORB-4 / ENTRY-1 / EXIT-OOD-2 -- structure contradictions (only the other
  side's short delta, a DIRECTION naming the other side) were reported only
  by ``validate_definition``; generation traded a catalog-default strategy
  nobody configured. Generation now refuses them, and ``validate_definition``
  accepts exactly what generation accepts.
* Legacy ``LONG_PUT_DELTA`` / ``LONG_CALL_DELTA`` lost their DELTA meaning on
  an import path that renames names one at a time.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pytest

from backend.param_catalog import (
    ALL_PARAMS,
    analyse_definition,
    calendar_warnings,
    canonicalise_definition,
    definition_warnings,
    get_catalog_for_builder,
    normalise_param_name,
    normalise_param_value,
    validate_definition,
    validate_exit_method,
    validate_param_value,
)
from backend.signals.entrymodels import ENTRY_MODELS, STRUCTURES
from backend.starlark_gen import StrategyDefinitionError, generate_strategy_code

DEBIT = sorted(k for k, s in STRUCTURES.items() if s.effect == "debit")
MODELS = sorted(k for k, m in ENTRY_MODELS.items() if m.available)


def _backend_canonical(params: dict) -> dict:
    """The import path of backend/main.py ``canonicalise_params``: one name at a time."""
    out = {}
    for name, value in params.items():
        if isinstance(value, dict) and "value" in value:
            value = value["value"]
        if value is None:
            continue
        canonical = normalise_param_name(str(name))
        out[canonical] = normalise_param_value(canonical, value)
    return out


def _builder_defaults(structure: str, model: str) -> dict:
    """A new strategy as the builder seeds it: catalog defaults of the exit group plus the legs."""
    definitions = get_catalog_for_builder()["definitions"]
    p = {"signal_type": model, "STRUCTURE": structure}
    for name, d in definitions.items():
        if d["group"] == "exit" and not d["deprecated"] and d["default"] not in (None, "", [], {}):
            p[name] = d["default"]
    p.update(ENTRY_MODELS[model].defaults)
    if model == "orb_dual_side":
        p.update({"LOWER_STRUCTURE": structure if STRUCTURES[structure].bias != "bullish" else None,
                  "UPPER_STRUCTURE": structure if STRUCTURES[structure].bias != "bearish" else None})
        p = {k: v for k, v in p.items() if v is not None}
        p["ENABLE_LOWER"] = "LOWER_STRUCTURE" in p
        p["ENABLE_UPPER"] = "UPPER_STRUCTURE" in p
    if model == "orb":
        p.pop("ORB_DIRECTION", None)
    return p


def _raises(params: dict) -> bool:
    try:
        generate_strategy_code("t", params)
    except ValueError:  # StrategyDefinitionError, or the 24 KB limit
        return True
    return False


# ---------------------------------------------------------------------------
# fatal problems vs warnings
# ---------------------------------------------------------------------------


def test_catalog_default_stop_on_a_debit_structure_is_a_warning_not_a_problem():
    assert ALL_PARAMS["STOP_LOSS_PCT"]["default"] == 200.0
    params = {"signal_type": "time", "STRUCTURE": "put_debit_spread", "SHORT_PUT_DELTA": 0.4,
              "SPREAD_WIDTH": 10, "PROFIT_TARGET_PCT": 25, "STOP_LOSS_PCT": 200}
    assert validate_exit_method(params) == []
    assert validate_definition(params) == []
    report = analyse_definition(params)
    assert report.problems == []
    assert any("STOP_LOSS_PCT=200 can never trigger" in w for w in report.warnings)
    code = generate_strategy_code("t", params)
    assert "STOP_LOSS_FRAC" not in code  # the dead stop is left out


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("structure", DEBIT)
def test_builder_default_debit_strategies_pass_the_backend_validation_path(structure, model):
    """Every UI-built debit strategy (catalog-default exits) under every entry model."""
    params = _builder_defaults(structure, model)
    flat = _backend_canonical(params)
    assert validate_exit_method(flat) == [], (structure, model)
    assert validate_definition(flat) == [], (structure, model)
    generate_strategy_code("t", flat)


def test_warnings_never_contain_a_fatal_problem_and_vice_versa():
    params = {"signal_type": "time", "STRUCTURE": "pcs", "ARM_PCT": 25, "TRAIL_PCT": 10,
              "SPREAD_WIDTH": 10, "LONG_PUT_VALUE": 15, "STOP_SENSITIVITY": "PATIENT", "RSI_PERIOD": 7}
    report = analyse_definition(params)
    assert report.problems == []
    assert len(report.warnings) >= 4
    assert not set(report.problems) & set(report.warnings)
    assert definition_warnings(params) == report.warnings


# ---------------------------------------------------------------------------
# structure contradictions are refused by generation too
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("params,message", [
    ({"STRUCTURE": "pcs", "SHORT_CALL_DELTA": 0.25, "SPREAD_WIDTH": 10}, "only SHORT_CALL_DELTA is set"),
    ({"STRUCTURE": "ccs", "SHORT_PUT_DELTA": 0.25}, "only SHORT_PUT_DELTA is set"),
    ({"STRUCTURE": "pcs", "DIRECTION": "call"}, "DIRECTION=call contradicts STRUCTURE pcs"),
    ({"STRUCTURE": "ic", "DIRECTION": "put"}, "DIRECTION=put contradicts STRUCTURE ic"),
    ({"STRUCTURE": "call_debit_spread", "DIRECTION": "both"}, "contradicts STRUCTURE call_debit_spread"),
])
def test_structure_contradictions_are_refused_by_generation(params, message):
    definition = {"signal_type": "time", **params}
    with pytest.raises(StrategyDefinitionError, match=re.escape(message)):
        generate_strategy_code("t", definition)
    assert any(message in p for p in validate_definition(definition))
    # also when only the backend's exit validation ran first (the merge path)
    assert validate_exit_method(_backend_canonical(definition)) == []
    with pytest.raises(StrategyDefinitionError):
        generate_strategy_code("t", _backend_canonical(definition))


def test_dual_side_contradiction_is_refused_by_generation():
    definition = {"signal_type": "orb_dual_side", "STRUCTURE": "pcs", "UPPER_STRUCTURE": "pcs",
                  "ENABLE_LOWER": False, "SHORT_CALL_DELTA": 0.2}
    with pytest.raises(StrategyDefinitionError, match="only SHORT_CALL_DELTA is set"):
        generate_strategy_code("t", definition)


def _corpus() -> list[dict]:
    rows = []
    for path in (*sorted(Path("samples").glob("*.json")),):
        if not path.exists():
            continue

        def walk(obj):
            if isinstance(obj, dict):
                if isinstance(obj.get("parameters"), dict):
                    p = {k: (v.get("value") if isinstance(v, dict) and "value" in v else v)
                         for k, v in obj["parameters"].items()}
                    if obj.get("signal_type") and "signal_type" not in p:
                        p["signal_type"] = obj["signal_type"]
                    rows.append(p)
                for v in obj.values():
                    walk(v)
            elif isinstance(obj, list):
                for v in obj:
                    walk(v)

        walk(json.loads(path.read_text(encoding="utf-8")))
    crafted = [
        {"signal_type": "time", "STRUCTURE": "pcs", "MAX_DAILY_TRADES": 7},
        {"signal_type": "time", "STRUCTURE": "pcs", "SHORT_PUT_DELTA": 1.5},
        {"signal_type": "time", "STRUCTURE": "pcs", "FOMC_AVOIDANCE_DAYS": 1.5},
        {"signal_type": "time", "STRUCTURE": "pcs", "MINUTES_BETWEEN_POSITIONS": -3, "MAX_DAILY_TRADES": 2},
        {"signal_type": "time", "STRUCTURE": "pcs", "OUTSIDE_EVENT_CALENDAR": "sometimes"},
        {"signal_type": "time", "STRUCTURE": "put_debit_spread", "STOP_LOSS_PCT": 200},
        {"signal_type": "time", "STRUCTURE": "pcs", "STOP_LOSS_PCT": 5},
        {"signal_type": "orb", "STRUCTURE": "ccs", "ORB_DIRECTION": "UP"},
        {"signal_type": "time"},
    ]
    return rows + crafted


def test_validation_accepts_exactly_what_generation_accepts():
    corpus = _corpus()
    assert len(corpus) >= 9
    for params in corpus:
        problems = validate_definition(params)
        assert bool(problems) == _raises(params), (params, problems)


# ---------------------------------------------------------------------------
# legacy LONG_<SIDE>_DELTA keeps its DELTA meaning on every path
# ---------------------------------------------------------------------------


def test_legacy_wing_delta_survives_per_name_canonicalisation():
    raw = {"signal_type": "time", "STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.3, "LONG_PUT_DELTA": 0.1}
    flat = _backend_canonical(raw)
    assert flat["LONG_PUT_DELTA"] == 0.1 and "LONG_PUT_VALUE" not in flat
    # the backend's per-parameter checks know the name
    assert "LONG_PUT_DELTA" in ALL_PARAMS and ALL_PARAMS["LONG_PUT_DELTA"]["unit"] == "delta"
    assert ALL_PARAMS["LONG_PUT_DELTA"]["deprecated"] is True
    assert validate_param_value("LONG_PUT_DELTA", 0.1)
    assert validate_exit_method(flat) == [] and validate_definition(flat) == []
    for params in (raw, flat):
        code = generate_strategy_code("t", params)
        assert '_wing(ctx, "put", short_put, "DELTA", LONG_PUT_VALUE, None)' in code
        assert "\nLONG_PUT_VALUE = 0.1\n" in code
    assert canonicalise_definition(raw) == canonicalise_definition(
        {"signal_type": "time", "STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.3,
         "LONG_PUT_VALUE": 0.1, "LONG_PUT_METHOD": "DELTA"})


def test_legacy_wing_delta_that_disagrees_with_the_wing_settings_is_refused():
    for extra in ({"LONG_CALL_VALUE": 10}, {"LONG_CALL_METHOD": "WIDTH"},
                  {"LONG_CALL_VALUE": 0.05, "LONG_CALL_METHOD": "DELTA"}):
        definition = {"signal_type": "time", "STRUCTURE": "ccs", "LONG_CALL_DELTA": 0.1, **extra}
        assert any("LONG_CALL_DELTA" in p and "conflicts" in p for p in validate_definition(definition)), extra
        with pytest.raises(StrategyDefinitionError, match="LONG_CALL_DELTA"):
            generate_strategy_code("t", definition)
    same = {"signal_type": "time", "STRUCTURE": "ccs", "LONG_CALL_DELTA": 0.1, "LONG_CALL_VALUE": 0.1,
            "LONG_CALL_METHOD": "DELTA"}
    assert validate_definition(same) == []


# ---------------------------------------------------------------------------
# event calendar coverage heads-up
# ---------------------------------------------------------------------------


def test_calendar_warning_when_the_bundled_dates_end_soon():
    p = {"signal_type": "time", "STRUCTURE": "ic", "FOMC_AVOIDANCE_DAYS": 1}
    # the event dates end 2027-12-31 (the 2027 schedules of the Fed and the
    # BLS; no 2028 date is bundled); a 1-day window after/before them is known
    # up to 2027-12-30 (the next event is not bundled)
    soon = calendar_warnings(p, today=date(2027, 12, 20))
    assert len(soon) == 1 and "2027-12-30" in soon[0] and "which end in 10 days" in soon[0]
    assert "Later sessions are skipped" in soon[0]
    assert "Sessions Outside the Event Calendar (OUTSIDE_EVENT_CALENDAR) is set to Skip session" in soon[0]
    later = calendar_warnings(dict(p, OUTSIDE_EVENT_CALENDAR="TRADE"), today=date(2028, 2, 1))
    assert "which ended 33 days ago" in later[0] and "Later sessions trade without the blackout" in later[0]
    assert "(OUTSIDE_EVENT_CALENDAR) is set to Trade" in later[0]
    # user-facing text: no raw option tokens, log event names or source paths
    for text in soon + later:
        assert "SKIP_SESSION" not in text and "=TRADE" not in text and "event_calendar_gap" not in text
        assert "backend/" not in text and ".py" not in text
    assert calendar_warnings(p, today=date(2026, 12, 23)) == [] and calendar_warnings(p, today=date(2027, 6, 1)) == []
    week = calendar_warnings(dict(p, NFP_AVOIDANCE_DAYS=7), today=date(2027, 12, 20))
    assert "2027-12-24" in week[0] and "FOMC/NFP" in week[0]
    assert calendar_warnings({"signal_type": "time", "STRUCTURE": "ic"}, today=date(2027, 12, 21)) == []
    # OpEx alone is computed from the holiday table (bundled to 2027-12-31)
    assert calendar_warnings({"OPEX_AVOIDANCE_DAYS": 1}, today=date(2026, 12, 21)) == []
    # a warning, never a fatal problem
    report = analyse_definition(p, today=date(2027, 12, 20))
    assert report.problems == [] and soon[0] in report.warnings


def test_a_pinned_calendar_day_dates_the_heads_up(monkeypatch):
    """Tests only: CALENDAR_WARNING_TODAY dates the heads-up when the caller gives no ``today`` (the e2e
    mock servers pin it, so their heads-up does not depend on the real date); a given ``today`` wins."""
    from backend.param_catalog import CALENDAR_TODAY_ENV

    assert CALENDAR_TODAY_ENV == "CALENDAR_WARNING_TODAY"
    p = {"signal_type": "time", "STRUCTURE": "ic", "AVOID_FOMC": True}
    monkeypatch.setenv(CALENDAR_TODAY_ENV, "2027-12-23")
    pinned = calendar_warnings(p)
    assert pinned == calendar_warnings(p, today=date(2027, 12, 23))
    assert len(pinned) == 1 and "(2022-01-01 to 2027-12-31), which end in 8 days" in pinned[0], pinned
    assert pinned[0] in definition_warnings(p) and pinned[0] in analyse_definition(p).warnings
    assert calendar_warnings(p, today=date(2026, 12, 23)) == []
    # unset or empty: the current date
    for value in (None, " "):
        if value is None:
            monkeypatch.delenv(CALENDAR_TODAY_ENV)
        else:
            monkeypatch.setenv(CALENDAR_TODAY_ENV, value)
        assert calendar_warnings(p) == calendar_warnings(p, today=date.today())
    monkeypatch.setenv(CALENDAR_TODAY_ENV, "23.12.2027")
    with pytest.raises(ValueError, match=r"CALENDAR_WARNING_TODAY='23\.12\.2027' is not an ISO date"):
        calendar_warnings(p)


def test_outside_event_calendar_values_are_checked():
    bad = {"signal_type": "time", "STRUCTURE": "ic", "FOMC_AVOIDANCE_DAYS": 1, "OUTSIDE_EVENT_CALENDAR": "maybe"}
    assert any("OUTSIDE_EVENT_CALENDAR" in p for p in validate_definition(bad))
    with pytest.raises(StrategyDefinitionError, match="OUTSIDE_EVENT_CALENDAR"):
        generate_strategy_code("t", bad)
    assert validate_param_value("OUTSIDE_EVENT_CALENDAR", "trade")
    lone = {"signal_type": "time", "STRUCTURE": "ic", "OUTSIDE_EVENT_CALENDAR": "TRADE"}
    assert validate_definition(lone) == []
    assert any("OUTSIDE_EVENT_CALENDAR has no effect" in w for w in definition_warnings(lone))
    # the default spelled out is harmless
    assert definition_warnings({"signal_type": "time", "STRUCTURE": "ic",
                                "OUTSIDE_EVENT_CALENDAR": "SKIP_SESSION"}) == []


#: A clock time the platform moves: (parameter, as written, extra definition settings).
_CLAMPED = [
    ("EARLIEST_STOP_TIME", "09:30", {"STOP_LOSS_PCT": 200}),
    ("LATEST_STOP_TIME", "9:30 AM", {"STOP_LOSS_PCT": 200}),
    ("ENTRY_TIME_START", "09:30", {}),
    ("ENTRY_TIME_START", "9:30am", {}),
]


@pytest.mark.parametrize("name,written,extra", _CLAMPED)
def test_a_clamped_clock_time_is_a_warning_naming_both_times(name, written, extra):
    """Fidelity review nit: 09:30 (the opening bell) was silently read as 09:31. It is still read
    as 09:31 (the same code as 09:31), but every validation now says so, naming the parameter, the
    time given and the time used; the canonical form keeps the time as written (HH:MM) so the
    warning survives storing the definition."""
    p = {"signal_type": "time", "STRUCTURE": "pcs", "ENTRY_TIME_END": "14:00", **extra, name: written}
    assert canonicalise_definition(p)[name] == "09:30"
    assert validate_definition(p) == []
    wanted = ("%s=09:30 is clamped to 09:31: 09:30 (the opening bell) is before 09:31, the first minute the "
              "platform allows, so the strategy uses 09:31. Enter 09:31 to make that explicit." % name)
    assert wanted in definition_warnings(p)
    assert wanted in definition_warnings(canonicalise_definition(p))  # a stored (canonical) row too
    strip = lambda code: re.sub(r"(?m)^# Generated:.*\n", "", code)  # noqa: E731
    assert strip(generate_strategy_code("t", p)) == strip(generate_strategy_code("t", dict(p, **{name: "09:31"})))


@pytest.mark.parametrize("name,extra", [(n, x) for n, _, x in _CLAMPED[:3]])
def test_a_clock_time_on_either_side_of_the_clamp(name, extra):
    """09:31 is used as written (no clamp warning) and 09:29 is not a session time (fatal)."""
    p = {"signal_type": "time", "STRUCTURE": "pcs", "ENTRY_TIME_END": "14:00", **extra}
    assert not any("is clamped" in w for w in definition_warnings(dict(p, **{name: "09:31"})))
    assert canonicalise_definition(dict(p, **{name: "09:31"}))[name] == "09:31"
    assert any(name in m and "not a session time" in m for m in validate_definition(dict(p, **{name: "09:29"})))


def test_an_exit_time_at_the_open_bell_is_refused_and_the_clamp_is_named():
    p = {"signal_type": "time", "STRUCTURE": "pcs", "EXIT_TIME": "09:30"}
    report = analyse_definition(p)
    assert any("EXIT_TIME=09:30 (read as 09:31) is the first session minute" in m for m in report.problems)
    assert any(w.startswith("EXIT_TIME=09:30 is clamped to 09:31") for w in report.warnings)
    # the minute itself, as written, needs no "read as"
    report = analyse_definition(dict(p, EXIT_TIME="09:31"))
    assert any(m.startswith("EXIT_TIME=09:31 is the first session minute") for m in report.problems)
    assert not any("read as" in m or "clamped" in m for m in report.problems + report.warnings)


def test_messages_about_a_clamped_stop_time_name_the_time_as_written():
    """Fidelity review (cosmetic): next to the clamp warning, EARLIEST_STOP_TIME=09:30 also got
    "EARLIEST_STOP_TIME=09:31 has no effect", naming a time the user never entered. Every message
    about a stop-window time now names it as written, plus the minute read when the bell moved it;
    09:31 as written is named as is."""
    base = {"signal_type": "time", "STRUCTURE": "pcs", "ENTRY_TIME_END": "14:00", "STOP_LOSS_PCT": 200}
    warnings = definition_warnings(dict(base, EARLIEST_STOP_TIME="09:30"))
    assert ("EARLIEST_STOP_TIME=09:30 (read as 09:31) has no effect: the monitored stops are checked from the "
            "first session minute anyway.") in warnings
    assert not any(w.startswith("EARLIEST_STOP_TIME=09:31") for w in warnings)
    assert any(w.startswith("EARLIEST_STOP_TIME=09:30 is clamped to 09:31") for w in warnings)
    warnings = definition_warnings(dict(base, EARLIEST_STOP_TIME="09:31"))
    assert ("EARLIEST_STOP_TIME=09:31 has no effect: the monitored stops are checked from the first session "
            "minute anyway.") in warnings
    assert not any("read as" in w or "clamped" in w for w in warnings)
    # without a stop to gate, and a window that can never be checked
    warnings = definition_warnings({"signal_type": "time", "STRUCTURE": "pcs", "EARLIEST_STOP_TIME": "9:30 AM"})
    assert any(w.startswith("EARLIEST_STOP_TIME=09:30 (read as 09:31) has no effect: no monitored loss stop")
               for w in warnings)
    problems = validate_definition(dict(base, EARLIEST_STOP_TIME="10:00", LATEST_STOP_TIME="09:30"))
    assert any(m.startswith("EARLIEST_STOP_TIME=10:00 is after LATEST_STOP_TIME=09:30 (read as 09:31)")
               for m in problems)
    # the generated code is the same either way (the minute read)
    strip = lambda code: re.sub(r"(?m)^# Generated:.*\n", "", code)  # noqa: E731
    p930 = dict(base, EARLIEST_STOP_TIME="09:30", LATEST_STOP_TIME="13:00")
    assert strip(generate_strategy_code("t", p930)) == strip(generate_strategy_code("t", dict(
        p930, EARLIEST_STOP_TIME="09:31")))


def test_a_clamped_stop_time_shows_the_minute_used_in_the_code_header():
    p = {"signal_type": "time", "STRUCTURE": "pcs", "STOP_LOSS_PCT": 200, "LATEST_STOP_TIME": "09:30"}
    code = generate_strategy_code("t", p)
    assert 'LATEST_STOP_TIME = "09:31"\n' in code and '"09:30"' not in code
