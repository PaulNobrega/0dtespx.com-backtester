"""The daily RSI filter (DAILY_RSI_PERIOD / _LEVEL / _MODE) on bundled market data.

Entry is allowed only on sessions whose Wilder RSI(period) of the completed
daily SPX closes (up to and including the previous market day) is at or above
(ABOVE) / at or below (BELOW) DAILY_RSI_LEVEL. Nothing in it is live, so the
generated code carries each session's decision (one bit per weekday slot).

* Every covered session's decision, read by the generated code's own decoder
  in starlark-pyo3, equals an independent exact reference (Wilder in
  Fractions from the CSV file, not the module's code) for periods 2, 5, 14,
  30 and 50.
* Harness runs: entries taken and skipped on chosen dates (state per session
  and persisted, order_leg_shape position and request), the boundary at
  LEVEL +/- 0.05 for every period, the per-session log, the licence header, the
  coverage guard (OUTSIDE_MARKET_DATA), validation and its heads-ups, the
  size of the worst combinations, and sweeps through grid / Optuna / genetic.
"""

from __future__ import annotations

import asyncio
import bisect
import csv
import itertools
import json
import math
import re
from datetime import date, timedelta
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

import pytest

pytest.importorskip("starlark")

from starlark_harness import Harness, session  # noqa: E402

import backend.starlark_gen as gen  # noqa: E402
from backend.optimizers.genetic_runner import GeneticOptimizer  # noqa: E402
from backend.optimizers.grid import GridSearchOptimizer, expand_range  # noqa: E402
from backend.optimizers.manager import prepare_values  # noqa: E402
from backend.optimizers.optuna_runner import OptunaOptimizer  # noqa: E402
from backend.optimizers.params import code_fingerprint  # noqa: E402
from backend.optimizers.space import ParamSpace  # noqa: E402
from backend.param_catalog import ALL_PARAMS, analyse_definition, validate_definition  # noqa: E402
from backend.signals import market_data as md  # noqa: E402
from backend.signals.entry import daily_rsi_passes  # noqa: E402
from backend.starlark_gen import StrategyDefinitionError, generate_strategy_code  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "backend" / "signals" / "data"
BASE = {"signal_type": "time", "STRUCTURE": "ic"}
RSI = {"DAILY_RSI_PERIOD": 14, "DAILY_RSI_LEVEL": 50, "DAILY_RSI_MODE": "ABOVE"}
DAY = "2025-03-04"                 # inside the bundled dates
OUTSIDE = "2026-12-28"             # a Monday after them
PERIODS = (2, 5, 14, 30, 50)
FIRST, LAST = md.coverage()        # read once at import (before any test hides the data files)


def _gen(params: dict, sid: str = "r") -> str:
    return generate_strategy_code(sid, dict(BASE, **params))


def _report(params: dict, today: date | None = None):
    return analyse_definition(dict(BASE, **params), today=today or date.fromisoformat(LAST))


def _rsi(period: int, level: float, mode: str = "ABOVE", **more) -> dict:
    return dict(DAILY_RSI_PERIOD=period, DAILY_RSI_LEVEL=level, DAILY_RSI_MODE=mode, **more)


def _flat(day: str, px: float = 5000.0, end: str = "10:00", **kw):
    return session(day, [("09:30", px), ("16:00", px)], end=end, **kw)


def _weekdays(first: str, last: str) -> list[str]:
    out, d, end = [], date.fromisoformat(first), date.fromisoformat(last)
    while d <= end:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


# ---------------------------------------------------------------------------
# the independent reference (exact Wilder RSI from the CSV file)
# ---------------------------------------------------------------------------


@lru_cache(maxsize=None)
def _closes() -> tuple[tuple[str, Fraction], ...]:
    with open(DATA / "spx_daily.csv", newline="", encoding="ascii") as fh:
        return tuple((r["date"], Fraction(r["close"])) for r in csv.DictReader(fh))


@lru_cache(maxsize=None)
def _ref_after(n: int) -> dict[str, Fraction]:
    """``{d: exact RSI(n) of the closes up to and including market day d}``."""
    closes = _closes()
    out: dict[str, Fraction] = {}
    g = l = Fraction(0)
    for k in range(1, len(closes)):
        move = closes[k][1] - closes[k - 1][1]
        gain, loss = max(move, 0), max(-move, 0)
        if k <= n:
            g, l = g + Fraction(gain, n), l + Fraction(loss, n)
        else:
            g, l = (g * (n - 1) + gain) / n, (l * (n - 1) + loss) / n
        if k >= n:
            out[closes[k][0]] = Fraction(100) if l == 0 else 100 - Fraction(100) / (1 + g / l)
    return out


@lru_cache(maxsize=None)
def _dates() -> tuple[str, ...]:
    return tuple(d for d, _ in _closes())


def ref_rsi(n: int, day: str) -> Fraction:
    """The exact RSI(n) a session on ``day`` reads: the closes strictly before ``day``."""
    dates = _dates()
    last_close = dates[bisect.bisect_left(dates, day) - 1]
    return _ref_after(n)[last_close]


def ref_passes(n: int, level: float, mode: str, day: str) -> bool:
    r, lv = ref_rsi(n, day), Fraction(level)
    return r >= lv if mode == "ABOVE" else r <= lv


def _decisions(code: str, days: list[str]) -> list:
    return Harness(code).evaluate("[_md_bit(_DRSI, _DRSI_START, _DRSI_N, _md_slot(d)) for d in %s]"
                                  % json.dumps(days))


# ---------------------------------------------------------------------------
# decisions on every covered session
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("period", PERIODS)
def test_every_covered_session_decides_as_the_exact_reference(period):
    covered = _weekdays(FIRST, LAST)
    values = sorted(ref_rsi(period, d) for d in covered)
    median = float(values[len(values) // 2])
    for mode, level in (("ABOVE", 50.0), ("BELOW", 50.0), ("ABOVE", round(median, 2)),
                        ("BELOW", round(median, 2))):
        code = _gen(_rsi(period, level, mode))
        got = _decisions(code, covered)
        want = [int(ref_passes(period, level, mode, d)) for d in covered]
        assert got == want, (mode, level, [d for d, a, b in zip(covered, got, want) if a != b][:5])
        assert 0 < sum(want) < len(want)
    # nothing outside the bundled dates
    assert _decisions(code, ["2022-05-13", md.next_market_day(LAST), OUTSIDE]) == [None, None, None]


def test_the_session_state_and_log_follow_the_decision():
    code = _gen(RSI)
    for day in (FIRST, "2022-06-16", "2022-06-21", DAY, "2024-08-05", LAST):
        want = ref_passes(14, 50.0, "ABOVE", day)
        state = Harness(code).evaluate('[_md_load(ctx), ctx.state["md_rsi"], ctx.state["md_ok"]][1:]', date=day)
        assert state == [want, True], day


# ---------------------------------------------------------------------------
# harness: entries taken and skipped
# ---------------------------------------------------------------------------


def _chosen(period: int = 14, level: float = 50.0, mode: str = "ABOVE") -> list[str]:
    """Covered sessions on both sides of the level, including the edges of the bundled dates."""
    picks = ["2022-06-16", "2022-06-21", "2024-08-05", DAY, "2026-12-21", LAST]
    ok = [d for d in _weekdays("2023-01-02", "2023-03-31") if md.is_market_day(d)
          and ref_passes(period, level, mode, d)][:2]
    no = [d for d in _weekdays("2023-01-02", "2023-03-31") if md.is_market_day(d)
          and not ref_passes(period, level, mode, d)][:2]
    return sorted(set(picks + ok + no))


@pytest.mark.parametrize("state_mode,leg_shape", [("session", "position"), ("persist", "position"),
                                                  ("session", "request")])
def test_entries_are_taken_exactly_on_the_sessions_that_pass(state_mode, leg_shape):
    code = _gen(dict(RSI, PROFIT_TARGET_PCT=50, STOP_LOSS_PCT=200))
    days = _chosen()
    result = Harness(code, state_mode=state_mode, order_leg_shape=leg_shape).run([_flat(d) for d in days])
    assert result.errors == [], result.errors
    want = [d for d in days if ref_passes(14, 50.0, "ABOVE", d)]
    assert 0 < len(want) < len(days)
    assert [(t.date, t.opened_at) for t in result.trades] == [(d, "09:45:00") for d in want]
    logs = result.logs("daily_rsi")
    assert [(e["date"], e["fields"]["passed"]) for e in logs] == [(d, str(d in want)) for d in days]
    assert {e["fields"]["rule"] for e in logs} == {"RSI(14) >= 50"}
    assert result.logs("market_data_gap") == []


@pytest.mark.parametrize("period", PERIODS)
def test_the_level_boundary_is_exact_at_plus_minus_0_05(period):
    r = float(ref_rsi(period, DAY))
    for mode, level, enters in (("ABOVE", r - 0.05, True), ("ABOVE", r + 0.05, False),
                                ("BELOW", r + 0.05, True), ("BELOW", r - 0.05, False)):
        code = _gen(_rsi(period, round(level, 6), mode))
        result = Harness(code).run([_flat(DAY)])
        assert result.errors == []
        assert bool(result.trades) is enters, (period, mode, level, r)
        (log,) = result.logs("daily_rsi")
        assert log["fields"]["passed"] == str(enters)


def test_the_bits_carry_full_precision_and_the_rule_is_inclusive():
    """Bundled decisions, not rounded RSI values: a level a millionth away still decides correctly."""
    r = float(ref_rsi(14, DAY))
    assert _decisions(_gen(_rsi(14, r - 1e-6)), [DAY]) == [1]
    assert _decisions(_gen(_rsi(14, r + 1e-6)), [DAY]) == [0]
    # the rule in the log and comments is the exact level the bits were decided at
    level = round(r - 1e-6, 9)
    (log,) = Harness(_gen(_rsi(14, level))).run([_flat(DAY)]).logs("daily_rsi")
    assert log["fields"]["rule"] == "RSI(14) >= %r" % level
    assert daily_rsi_passes(30.0, 30.0, "ABOVE") and daily_rsi_passes(30.0, 30.0, "BELOW")
    assert not daily_rsi_passes(29.99, 30.0, "ABOVE") and not daily_rsi_passes(30.01, 30.0, "BELOW")


def test_the_decision_is_fixed_for_the_session_whatever_spx_does():
    code = _gen(_rsi(14, 50.0, "BELOW"))
    day = next(d for d in _chosen() if ref_passes(14, 50.0, "BELOW", d))
    crash = session(day, [("09:30", 5000.0), ("09:40", 4700.0), ("16:00", 4700.0)], end="10:00")
    result = Harness(code).run([crash])
    assert result.errors == [] and [t.opened_at for t in result.trades] == ["09:45:00"]


# ---------------------------------------------------------------------------
# always on, the header and the coverage guard
# ---------------------------------------------------------------------------


def test_the_daily_rsi_generates_without_any_setting():
    assert validate_definition(dict(BASE, **RSI)) == []
    assert validate_definition(dict(BASE, **RSI, DAILY_SMA_DAYS=8, DAILY_SMA_MODE="ABOVE", IV_RANK_MIN=10)) == []
    code = generate_strategy_code("r", dict(BASE, **RSI))
    assert code.splitlines().count(md.BUNDLED_DATA_HEADER) == 1
    assert code.index(md.BUNDLED_DATA_HEADER) < code.index("PLATFORM_ENTRY_WINDOW")


def test_a_session_outside_the_bundled_dates_is_skipped_and_logged_once():
    code = _gen(RSI)
    result = Harness(code).run([_flat(OUTSIDE)])
    assert result.errors == [] and result.trades == [] and result.logs("daily_rsi") == []
    (gap,) = result.logs("market_data_gap")
    assert gap["fields"] == {"day": OUTSIDE, "covered_from": FIRST, "covered_to": LAST, "action": "skip_session"}


def test_trade_outside_the_bundled_dates_drops_only_the_daily_rsi():
    day = next(d for d in _chosen() if not ref_passes(14, 50.0, "ABOVE", d))
    code = _gen(dict(RSI, OUTSIDE_MARKET_DATA="TRADE"))
    assert "(None: outside the bundled dates)" in code
    result = Harness(code).run([_flat(OUTSIDE), _flat(day)])
    assert result.errors == []
    assert [(t.date, t.opened_at) for t in result.trades] == [(OUTSIDE, "09:45:00")]
    (gap,) = result.logs("market_data_gap")
    assert gap["fields"]["action"] == "trade" and gap["date"] == OUTSIDE
    assert [e["date"] for e in result.logs("daily_rsi")] == [day]


# ---------------------------------------------------------------------------
# validation and heads-ups
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("params,message", [
    (_rsi(1, 50), "DAILY_RSI_PERIOD=1 must be a whole number of market days from 2 to 50"),
    (_rsi(51, 50), "DAILY_RSI_PERIOD=51 must be a whole number of market days from 2 to 50"),
    (_rsi(14.5, 50), "DAILY_RSI_PERIOD=14.5 must be a whole number"),
    (_rsi(14, -0.1), "DAILY_RSI_LEVEL=-0.1 must be an RSI level from 0 to 100"),
    (_rsi(14, 100.5), "DAILY_RSI_LEVEL=100.5 must be an RSI level from 0 to 100"),
    (_rsi(14, 50, "SIDEWAYS"), "DAILY_RSI_MODE='SIDEWAYS' must be ABOVE or BELOW"),
    ({"DAILY_RSI_PERIOD": 14, "DAILY_RSI_LEVEL": 50}, "DAILY_RSI_PERIOD=14 needs DAILY_RSI_MODE: ABOVE"),
    ({"DAILY_RSI_PERIOD": 14, "DAILY_RSI_MODE": "ABOVE"}, "DAILY_RSI_PERIOD=14 needs DAILY_RSI_LEVEL"),
    (_rsi(14, 100, "ABOVE"), "DAILY_RSI_LEVEL=100 with DAILY_RSI_MODE=ABOVE can never pass"),
    (_rsi(14, 0, "BELOW"), "DAILY_RSI_LEVEL=0 with DAILY_RSI_MODE=BELOW can never pass"),
])
def test_daily_rsi_settings_that_cannot_run_are_refused(params, message):
    problems = _report(params).problems
    assert any(message in p for p in problems), problems
    with pytest.raises(StrategyDefinitionError):
        _gen(params)


def test_the_never_passing_levels_hold_on_every_covered_session():
    """ABOVE 100 / BELOW 0 are refused as never passing: no covered session reaches 0 or 100."""
    for period in range(md.RSI_MIN_PERIOD, md.RSI_MAX_PERIOD + 1):
        values = [v for d, v in md.rsi_series(period).items() if FIRST <= d <= LAST]
        assert 0 < min(values) and max(values) < 100, period


def test_daily_rsi_edges_that_are_accepted():
    for params in (_rsi(2, 0.5), _rsi(50, 50, "below"), _rsi(14, 30.25, "Above")):
        report = _report(params)
        assert report.problems == [], (params, report.problems)
    # case-insensitive input, canonical output; the level and mode are code shape (the decisions hold them)
    code = _gen(_rsi(14, 45.5, "below"))
    shape, live = code.split("# Settings in effect", 1)
    assert 'DAILY_RSI_MODE = "BELOW"' in shape and "DAILY_RSI_LEVEL = 45.5" in shape
    assert "DAILY_RSI" not in live.split("\n\n\n", 1)[0]
    assert "# Daily RSI(14) of the market-day closes before the session (DAILY_RSI_PERIOD)" in shape
    # LEVEL / MODE without PERIOD: the filter is off, reported as no effect (not refused)
    report = _report({"DAILY_RSI_LEVEL": 30, "DAILY_RSI_MODE": "BELOW"})
    assert report.problems == [] and report.warnings == [
        "DAILY_RSI_LEVEL, DAILY_RSI_MODE have no effect without DAILY_RSI_PERIOD (the daily RSI filter is off)."]
    assert "_md_load" not in _gen({"DAILY_RSI_LEVEL": 30, "DAILY_RSI_MODE": "BELOW"})


@pytest.mark.parametrize("params,why", [
    (_rsi(14, 0, "ABOVE"), "no effect at 0 with DAILY_RSI_MODE=ABOVE: the daily RSI is never below 0"),
    (_rsi(14, 100, "BELOW"), "no effect at 100 with DAILY_RSI_MODE=BELOW: the daily RSI is never above 100"),
])
def test_a_level_every_session_passes_has_no_effect(params, why):
    report = _report(params)
    assert report.problems == []
    assert any(w.startswith("DAILY_RSI_LEVEL has no effect") and why in w for w in report.warnings), report.warnings
    # the filter is dropped: nothing is bundled
    code = generate_strategy_code("r", dict(BASE, **params))
    assert "_md_load" not in code and md.BUNDLED_DATA_HEADER not in code


def _cents(value: float, up: bool) -> str:
    """``value`` rounded up / down to 2 decimals (the heads-ups' rounding away from the level)."""
    return "%.2f" % ((math.ceil if up else math.floor)(round(value * 100, 6)) / 100)


def _extremes(period: int = 14) -> tuple[float, float]:
    values = [v for d, v in md.rsi_series(period).items() if FIRST <= d <= LAST]
    return min(values), max(values)


def test_data_dependent_heads_ups_never_binds_and_never_passes():
    lowest, highest = _extremes()
    (w,) = [w for w in _report(_rsi(14, 20)).warnings if "never binds" in w]
    assert w == ("Daily RSI Level (DAILY_RSI_LEVEL) 20 with Daily RSI Relationship (DAILY_RSI_MODE) Above never "
                 "binds: in every bundled session (%s to %s) the daily RSI(14) is at or above 20 (lowest %s)."
                 % (FIRST, LAST, _cents(lowest, up=False)))
    (w,) = [w for w in _report(_rsi(14, 90)).warnings if "passes no bundled session" in w]
    assert ("the daily RSI(14) is at most %s there, so the strategy does not enter on them."
            % _cents(highest, up=True)) in w
    (w,) = [w for w in _report(_rsi(14, 10, "BELOW")).warnings if "passes no bundled session" in w]
    assert "at least %s" % _cents(lowest, up=False) in w
    assert not [w for w in _report(RSI).warnings if "binds" in w or "passes no" in w]
    for w in _report(_rsi(14, 90)).warnings + _report(_rsi(14, 20)).warnings:
        assert "no effect" not in w
    # heads-ups are not problems: the definitions generate
    _gen(_rsi(14, 90))


def _quoted(text: str, before: str) -> float:
    return float(re.search(re.escape(before) + r" ([0-9.]+)", text).group(1))


@pytest.mark.parametrize("which, mode, offset, phrase", [
    # a level a hair inside the extreme: every session passes (never binds)
    ("low", "ABOVE", -0.001, "lowest"), ("high", "BELOW", +0.001, "highest"),
    # a level a hair beyond it: no session passes
    ("high", "ABOVE", +0.001, "at most"), ("low", "BELOW", -0.001, "at least"),
    ("high", "ABOVE", +0.0004, "at most"), ("low", "BELOW", -0.0004, "at least"),
])
def test_an_extreme_next_to_the_level_never_contradicts_the_rule(which, mode, offset, phrase):
    """The printed extreme stays on its side of a level within 0.005 of it (82.1844 next to 82.185)."""
    lowest, highest = _extremes()
    extreme = lowest if which == "low" else highest
    level = float("%.4f" % (extreme + offset))
    report = _report(_rsi(14, level, mode))
    (w,) = [w for w in report.warnings if "never binds" in w or "passes no bundled session" in w]
    shown = _quoted(w, phrase)
    if phrase == "lowest":
        assert level <= shown <= extreme
    elif phrase == "highest":
        assert extreme <= shown <= level
    elif phrase == "at most":
        assert extreme <= shown < level
    else:
        assert level < shown <= extreme


def test_the_stale_data_heads_up_names_the_daily_rsi():
    late = date.fromisoformat(LAST) + timedelta(days=30)
    (w,) = [w for w in _report(dict(RSI, OUTSIDE_MARKET_DATA="TRADE"), today=late).warnings
            if "bundled market data" in w]
    assert "Later sessions trade without the daily RSI filter (DAILY_RSI_PERIOD)" in w
    report = _report({"OUTSIDE_MARKET_DATA": "TRADE"})
    (w,) = [w for w in report.warnings if "OUTSIDE_MARKET_DATA" in w]
    assert "DAILY_RSI_PERIOD" in w and "no effect" in w


def test_the_trend_model_takes_the_daily_rsi_as_its_gate():
    trend = generate_strategy_code("r", {"signal_type": "trend", "STRUCTURE": "ic", **RSI})
    assert "EMA_LENGTH" not in trend and "_DRSI" in trend
    report = _report({"signal_type": "trend", **_rsi(14, 0, "ABOVE")})
    assert any("needs an active" in p for p in report.problems), report.problems


def test_the_catalog_entries():
    period, level, mode = (ALL_PARAMS[n] for n in ("DAILY_RSI_PERIOD", "DAILY_RSI_LEVEL", "DAILY_RSI_MODE"))
    assert (period["param_type"], period["default"], period["min_value"], period["max_value"]) == (
        "number", None, 2, 50)
    assert (level["param_type"], level["default"], level["min_value"], level["max_value"]) == (
        "number", None, 0.0, 100.0)
    assert (mode["param_type"], mode["default"], mode["options"]) == ("select", None, ["ABOVE", "BELOW"])
    assert (period["unit"], level["unit"]) == ("count", "points")
    for d in (period, level, mode):
        assert d["section"] == "Entry Filters" and d["support"] == "strategy" and d["category"] == "non_whispertrades"
    assert "bundled market data" in period["description"] and "BUNDLED_MARKET_DATA" not in period["description"]
    assert "Daily RSI" in ALL_PARAMS["OUTSIDE_MARKET_DATA"]["description"]


# ---------------------------------------------------------------------------
# size
# ---------------------------------------------------------------------------

SMA200 = {"DAILY_SMA_DAYS": 200, "DAILY_SMA_MODE": "ABOVE"}
IVR = {"IV_RANK_MIN": 10, "IV_RANK_MAX": 90}
EMA = {"EMA_CROSS_FAST": 20, "EMA_CROSS_SLOW": 40}
HEAVY = {"FOMC_AVOIDANCE_DAYS": 1, "CPI_AVOIDANCE_DAYS": 1, "NFP_AVOIDANCE_DAYS": 1, "PROFIT_TARGET_PCT": 50,
         "STOP_LOSS_PCT": 200, "EXIT_METHOD": "trailing_stop", "TRAIL_PCT": 20, "MAX_DAILY_TRADES": 3}


def _size(params: dict):
    try:
        return len(_gen(params, sid="y" * 64).encode("utf-8"))
    except ValueError as exc:
        return str(exc)


def test_the_size_does_not_depend_on_the_period_level_or_mode():
    sizes = {_size(_rsi(p, lv, m)) for p, lv, m in ((2, 0.5, "ABOVE"), (50, 99.5, "BELOW"), (14, 50, "ABOVE"))}
    # (one bit per weekday slot whatever the settings: only the digits written in comments, the log rule and
    # the shape constants differ)
    assert max(sizes) - min(sizes) <= 16, sizes
    # next to another bundled filter the daily RSI adds about 1 KB
    alone = _size(SMA200)
    assert 900 < _size(dict(SMA200, **RSI)) - alone < 1200


@pytest.mark.parametrize("others,fits", [
    ({}, True), (SMA200, True), (IVR, True), (EMA, True), (dict(SMA200, **IVR), True), (dict(EMA, **IVR), True),
    (dict(SMA200, **IVR, **HEAVY), True), (dict(EMA, **SMA200), False), (dict(EMA, **SMA200, **IVR), False),
    (dict(EMA, **IVR, **HEAVY), False),
])
def test_the_worst_combinations_fit_or_are_refused_with_the_size_breakdown(others, fits):
    got = _size(dict(others, **RSI))
    if fits:
        assert isinstance(got, int) and got <= gen.MAX_CODE_BYTES, got
        return
    assert isinstance(got, str), got
    assert got.startswith("Generated code exceeds the 24KB limit (") and "bytes over" in got, got
    assert "the daily RSI decisions (DAILY_RSI_PERIOD) about 0.2 KB" in got, got
    assert got.endswith("Turn off one of these filters, or another feature, to fit."), got


def test_every_decoder_is_emitted_once_with_every_bundled_filter(monkeypatch):
    monkeypatch.setattr(gen, "MAX_CODE_BYTES", 10 ** 6)
    code = _gen(dict(RSI, **SMA200, **IVR, **EMA, FOMC_AVOIDANCE_DAYS=7, CPI_AVOIDANCE_DAYS=7,
                     NFP_AVOIDANCE_DAYS=7, OPEX_AVOIDANCE_DAYS=1))
    defs = re.findall(r"(?m)^def (\w+)\(", code)
    assert len(defs) == len(set(defs))
    for name in ("_day_number", "_b91", "_md_slot", "_md_bit", "_md_load"):
        assert defs.count(name) == 1, name
    for constant in ("_DRSI", "_DRSI_START", "_DRSI_N", "_A91"):
        assert len(re.findall(r"(?m)^%s = " % constant, code)) == 1, constant
    result = Harness(code).run([_flat(DAY)])
    assert result.errors == []


# ---------------------------------------------------------------------------
# sweeps (grid, Optuna, genetic): the catalog ranges are valid candidates
# ---------------------------------------------------------------------------


def _space() -> ParamSpace:
    values = {}
    for name in ("DAILY_RSI_PERIOD", "DAILY_RSI_LEVEL"):
        d = ALL_PARAMS[name]
        raw = expand_range(name, {"min": d["sweep_min"], "max": d["sweep_max"], "increment": d["sweep_step"]})
        values[name], rejected = prepare_values(name, raw)
        assert rejected == [] and len(values[name]) > 1, name
    values["DAILY_RSI_MODE"], rejected = prepare_values("DAILY_RSI_MODE", ["above", "BELOW"])
    assert rejected == [] and values["DAILY_RSI_MODE"] == ["ABOVE", "BELOW"]
    # out of range sweep values are refused by the catalog check
    assert prepare_values("DAILY_RSI_PERIOD", [1, 51])[1] == [1, 51]
    assert prepare_values("DAILY_RSI_LEVEL", [-1, 101])[1] == [-1, 101]
    return ParamSpace(values)


@pytest.mark.parametrize("optimizer,budget", [
    (lambda: GridSearchOptimizer(seed=1), 10), (lambda: OptunaOptimizer(seed=1), 8),
    (lambda: GeneticOptimizer(seed=1, population_size=4, generations=2), 8),
])
def test_the_daily_rsi_is_sweepable(optimizer, budget):
    space = _space()
    seen: dict[str, tuple] = {}

    async def evaluate(params, meta):
        p = dict(BASE, **params)
        assert validate_definition(p) == [], params
        code = generate_strategy_code("sweep", p)
        seen[code_fingerprint(code)] = tuple(sorted(params.items()))
        covered = _weekdays(FIRST, LAST)
        return [float(sum(_decisions(code, covered)))]

    rows = asyncio.run(optimizer().optimize(space, [{"metric": "total_pnl", "direction": "maximize"}],
                                            budget, evaluate))
    assert rows and all(r.get("params") for r in rows)
    # every distinct candidate is distinct code
    assert len(seen) == len({tuple(sorted(r["params"].items())) for r in rows})


def test_every_sweep_combination_of_the_catalog_ranges_is_valid():
    space = _space()
    names = space.names
    for combo in itertools.product(*(space.values[n] for n in names)):
        p = dict(BASE, **dict(zip(names, combo)))
        report = analyse_definition(p, today=date.fromisoformat(LAST))
        assert report.problems == [], (combo, report.problems)
