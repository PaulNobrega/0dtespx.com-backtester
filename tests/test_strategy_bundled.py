"""Filters that read the bundled market data (backend.signals.market_data).

* Daily SMA (DAILY_SMA_DAYS / _MODE / _PCT): the mean of the N completed
  market-day closes before the session against the live SPX, inclusive.
* Daily RSI (DAILY_RSI_*): the missing-file checks here; the filter itself in
  tests/test_strategy_daily_rsi.py.
* IV rank (IV_RANK_MIN / _MAX): the VIX proxy ``(vix - low) / (high - low) * 100``
  over the 252 market-day closes before the session, inclusive.
* IV level (IV_MIN / IV_MAX with IV_SOURCE VIX | ATM_0DTE).
* EMA crossover (EMA_CROSS_*): EMAs of 5-minute closes continued from the
  bundled seeds; a fresh crossover on the last completed bar arms the entry.
* Coverage (OUTSIDE_MARKET_DATA), the stale-data heads-up, bundled data
  always on (no setting) and the licence header.
* The decoders are emitted once next to the event bitmap; an unencodable
  value fails generation clearly.

Every boundary is run on both sides through the Starlark harness.
"""

from __future__ import annotations

import math
import re
from datetime import date, timedelta
from pathlib import Path

import pytest

pytest.importorskip("starlark")

from starlark_harness import Harness, atm_iv_reference, session  # noqa: E402

import backend.starlark_gen as gen  # noqa: E402
from backend import config  # noqa: E402
from backend.param_catalog import (  # noqa: E402
    ALL_PARAMS,
    MARKET_DATA_STALE_DAYS,
    analyse_definition,
    canonicalise_definition,
    validate_definition,
)
from backend.signals import entry as entry_mod  # noqa: E402
from backend.signals import market_data as md  # noqa: E402
from backend.starlark_gen import StrategyDefinitionError, generate_strategy_code  # noqa: E402

DAY = "2025-03-04"            # a Tuesday inside the bundled dates (yahoo_60m seed tier)
NEXT = "2025-03-05"
BASE = {"signal_type": "time", "STRUCTURE": "ic"}
SMA = {"DAILY_SMA_DAYS": 8, "DAILY_SMA_MODE": "ABOVE"}
EMA = {"EMA_CROSS_FAST": 20, "EMA_CROSS_SLOW": 40}
RSI = {"DAILY_RSI_PERIOD": 14, "DAILY_RSI_LEVEL": 50, "DAILY_RSI_MODE": "ABOVE"}


def _gen(params: dict, sid: str = "b") -> str:
    return generate_strategy_code(sid, dict(BASE, **params))


#: The last bundled session, read once at import (before any test hides the data files).
LAST_BUNDLED = date.fromisoformat(md.coverage()[1])


def _report(params: dict, today: date | None = None):
    # Pinned to the last bundled session unless a test passes its own date, so the
    # result does not depend on the day the suite runs (the stale-data heads-up
    # appears MARKET_DATA_STALE_DAYS after coverage ends).
    if today is None:
        today = LAST_BUNDLED
    return analyse_definition(dict(BASE, **params), today=today)


def _flat(px: float, *, day: str = DAY, vix=16.0, end: str = "09:50", **kw):
    return session(day, [("09:30", px), ("16:00", px)], vix=vix, end=end, **kw)


def _opens(code: str, sessions, **harness) -> list:
    result = Harness(code, **harness).run(sessions if isinstance(sessions, list) else [sessions])
    assert result.errors == [], result.errors
    return result.trades


def _cents_up(x: float) -> float:
    return math.ceil(round(x * 100, 6)) / 100.0


def _cents_down(x: float) -> float:
    return math.floor(round(x * 100, 6)) / 100.0


# ---------------------------------------------------------------------------
# always on (no setting) and the licence header
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("params", [SMA, {"IV_RANK_MAX": 50}, EMA, RSI])
def test_a_filter_on_bundled_data_generates_without_any_setting(params):
    """Bundled market data is always on: no setting to switch it on, no refusal."""
    assert validate_definition(dict(BASE, **params)) == []
    code = generate_strategy_code("b", dict(BASE, **params))
    assert "_md_load(ctx)" in code and code.splitlines().count(md.BUNDLED_DATA_HEADER) == 1
    assert "BUNDLED_MARKET_DATA" not in code
    assert not hasattr(entry_mod, "bundled_market_data") and not hasattr(entry_mod, "bundled_market_data_enabled")
    assert "bundled_market_data" not in config.Settings.model_fields


def test_an_old_env_with_the_removed_setting_is_ignored(tmp_path, monkeypatch):
    """An .env (or environment) that still sets BUNDLED_MARKET_DATA starts and validates as before."""
    (tmp_path / ".env").write_text("BUNDLED_MARKET_DATA=false\nUSE_MOCK=true\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BUNDLED_MARKET_DATA", "false")
    monkeypatch.setattr(config, "_settings", None)
    settings = config.get_settings()
    assert settings.use_mock is True and not hasattr(settings, "bundled_market_data")
    assert validate_definition(dict(BASE, **SMA)) == []
    env = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
    assert "BUNDLED_MARKET_DATA" not in env
    assert "\nMARKET_DATA_DIR=\n" in env and "\nMARKET_DATA_AUTO_REFRESH=true\n" in env
    # A copied .env.example keeps the market data next to the database wherever DATABASE_PATH points.
    monkeypatch.delenv("MARKET_DATA_DIR", raising=False)
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "elsewhere" / "backtester.db"))
    copied = config.Settings(_env_file=Path(__file__).resolve().parents[1] / ".env.example")
    assert copied.market_data_path == tmp_path / "elsewhere" / "market_data"


def test_definitions_without_bundled_filters_carry_no_bundled_data():
    code = generate_strategy_code("b", dict(BASE, VIX_MAX=30, IV_MAX=25, IV_RANK_MIN=0, IV_RANK_MAX=100))
    assert md.BUNDLED_DATA_HEADER not in code and "_md_load" not in code and "_MD_FROM" not in code


def test_the_licence_header_is_written_once_and_only_with_bundled_data():
    header = "# Bundled market data: SPX (c) S&P Dow Jones Indices, VIX (c) Cboe - private backtesting only."
    assert md.BUNDLED_DATA_HEADER == header
    for params in (SMA, {"IV_RANK_MAX": 50}, EMA, dict(SMA, IV_RANK_MIN=5, FOMC_AVOIDANCE_DAYS=3)):
        code = _gen(params)
        assert code.splitlines().count(header) == 1, params
        assert code.index(header) < code.index("PLATFORM_ENTRY_WINDOW")
    assert header not in _gen({"VIX_MAX": 30})


# ---------------------------------------------------------------------------
# daily SMA
# ---------------------------------------------------------------------------


def _decoded(code: str, expr: str, day: str = DAY):
    return Harness(code).evaluate("[_md_load(ctx), %s][1]" % expr, date=day)


@pytest.mark.parametrize("days", [2, 8, 20, 200])
def test_the_daily_sma_decodes_to_the_bundled_mean(days):
    code = _gen(dict(SMA, DAILY_SMA_DAYS=days))
    sma = md.sma_series(days)
    first, last = md.coverage()
    for day in (first, "2023-03-14", DAY, "2025-12-24", last):
        assert _decoded(code, 'ctx.state["md_sma"]', day) == pytest.approx(sma[day], abs=1e-9), day


@pytest.mark.parametrize("mode,pct", [("ABOVE", None), ("ABOVE", 0.5), ("BELOW", None), ("BELOW", 0.5)])
def test_the_daily_sma_bound_is_inclusive(mode, pct):
    sma = md.sma_series(8)[DAY]
    params = dict(SMA, DAILY_SMA_MODE=mode)
    if pct is not None:
        params["DAILY_SMA_PCT"] = pct
    code = _gen(params)
    p = (pct or 0.0) / 100.0
    if mode == "ABOVE":
        at, out = _cents_up(sma * (1 + p)), None
        out = at - 0.01
    else:
        at = _cents_down(sma * (1 - p))
        out = at + 0.01
    assert _opens(code, _flat(at)) and _opens(code, _flat(at))[0].opened_at == "09:45:00"
    assert _opens(code, _flat(round(out, 2))) == []


def test_the_daily_sma_reads_only_completed_closes_before_the_session():
    """The SMA of the session is the same at the open and late in the day, whatever SPX does."""
    code = _gen(SMA)
    sma = md.sma_series(8)
    assert _decoded(code, 'ctx.state["md_sma"]', NEXT) == pytest.approx(sma[NEXT])
    closes = dict(md.spx_closes())
    days = md.market_days()
    i = days.index(NEXT)
    assert sma[NEXT] == pytest.approx(sum(closes[d] for d in days[i - 8:i]) / 8)
    # a rally into the threshold during the session enters when it crosses, not before
    px = _cents_up(sma[DAY])
    trades = _opens(code, session(DAY, [("09:30", px - 20), ("10:30", px - 20), ("10:50", px), ("16:00", px)],
                                  end="11:00"))
    assert trades and trades[0].opened_at >= "10:49:00"


@pytest.mark.parametrize("params,message", [
    ({"DAILY_SMA_DAYS": 1, "DAILY_SMA_MODE": "ABOVE"}, "DAILY_SMA_DAYS=1 must be a whole number"),
    ({"DAILY_SMA_DAYS": 201, "DAILY_SMA_MODE": "ABOVE"}, "DAILY_SMA_DAYS=201 must be a whole number"),
    ({"DAILY_SMA_DAYS": 2.5, "DAILY_SMA_MODE": "ABOVE"}, "DAILY_SMA_DAYS=2.5 must be a whole number"),
    ({"DAILY_SMA_DAYS": 8}, "DAILY_SMA_DAYS=8 needs DAILY_SMA_MODE"),
    ({"DAILY_SMA_DAYS": 8, "DAILY_SMA_MODE": "SIDEWAYS"}, "DAILY_SMA_MODE"),
    ({"DAILY_SMA_DAYS": 8, "DAILY_SMA_MODE": "ABOVE", "DAILY_SMA_PCT": -0.1}, "DAILY_SMA_PCT=-0.1 must be"),
])
def test_daily_sma_settings_that_cannot_run_are_refused(params, message):
    problems = _report(params).problems
    assert any(message in p for p in problems), problems


def test_daily_sma_edges_that_are_accepted():
    for params in ({"DAILY_SMA_DAYS": 2, "DAILY_SMA_MODE": "ABOVE"}, {"DAILY_SMA_DAYS": 200, "DAILY_SMA_MODE": "below"},
                   {"DAILY_SMA_DAYS": 8, "DAILY_SMA_MODE": "ABOVE", "DAILY_SMA_PCT": 0}):
        report = _report(params)
        assert report.problems == [] and report.warnings == [], (params, report)
    # lower case is accepted and written canonically
    assert 'DAILY_SMA_MODE = "BELOW"' in _gen({"DAILY_SMA_DAYS": 8, "DAILY_SMA_MODE": "below"})
    # MODE / PCT without DAYS: the filter is off, reported as no effect (not refused)
    report = _report({"DAILY_SMA_MODE": "ABOVE", "DAILY_SMA_PCT": 0.5})
    assert report.problems == []
    assert any("DAILY_SMA_MODE" in w and "no effect" in w for w in report.warnings), report.warnings
    assert any("DAILY_SMA_PCT" in w and "no effect" in w for w in report.warnings), report.warnings
    assert "_md_load" not in _gen({"DAILY_SMA_MODE": "ABOVE"})


# ---------------------------------------------------------------------------
# IV rank (VIX proxy)
# ---------------------------------------------------------------------------


def test_the_iv_rank_bounds_decode_to_the_bundled_low_and_high():
    code = _gen({"IV_RANK_MAX": 50})
    bounds = md.vix_rank_bounds(252)
    first, last = md.coverage()
    for day in (first, "2022-10-13", "2024-08-05", DAY, last):
        lo, hi = bounds[day]
        assert tuple(_decoded(code, '(ctx.state["md_lo"], ctx.state["md_hi"])', day)) == (
            pytest.approx(lo, abs=1e-9), pytest.approx(hi, abs=1e-9)), day


def test_the_iv_rank_window_is_the_252_closes_before_the_session():
    days = md.market_days()
    closes = dict(md.vix_closes())
    i = days.index(DAY)
    window = [closes[d] for d in days[i - 252:i]]
    assert md.vix_rank_bounds(252)[DAY] == (pytest.approx(min(window)), pytest.approx(max(window)))


@pytest.mark.parametrize("name", ["IV_RANK_MAX", "IV_RANK_MIN"])
def test_the_iv_rank_bounds_are_inclusive(name):
    lo, hi = md.vix_rank_bounds(252)[DAY]
    level = round(lo + (hi - lo) * 0.30, 4)
    code = _gen({name: 30})
    assert _opens(code, _flat(5000, vix=level))
    outside = level + 0.01 if name == "IV_RANK_MAX" else level - 0.01
    assert _opens(code, _flat(5000, vix=round(outside, 4))) == []
    inside = level - 0.01 if name == "IV_RANK_MAX" else level + 0.01
    assert _opens(code, _flat(5000, vix=round(inside, 4)))


@pytest.mark.parametrize("params,message", [
    ({"IV_RANK_MIN": 60, "IV_RANK_MAX": 40}, "IV_RANK_MIN=60 is above IV_RANK_MAX=40"),
    ({"IV_RANK_MAX": 101}, "IV_RANK_MAX=101 must be an IV rank from 0 to 100"),
    ({"IV_RANK_MIN": -1}, "IV_RANK_MIN=-1 must be an IV rank from 0 to 100"),
    ({"IV_RANK_MIN": 20, "VIX_RANK_MIN": 30}, "VIX_RANK_MIN"),
])
def test_iv_rank_settings_that_cannot_run_are_refused(params, message):
    problems = _report(params).problems
    assert any(message in p for p in problems), problems


def test_iv_rank_edges_and_legacy_names():
    # MIN = MAX is one rank; 0 / 100 never bind (no effect, no bundled data needed)
    assert _report({"IV_RANK_MIN": 40, "IV_RANK_MAX": 40}).problems == []
    for params, name in (({"IV_RANK_MIN": 0}, "IV_RANK_MIN"), ({"IV_RANK_MAX": 100}, "IV_RANK_MAX")):
        report = _report(params)
        assert report.problems == [] and any(name in w and "no effect" in w for w in report.warnings)
        # the reason is the 0-100 reading of the rank, not a claim that the raw ratio stays inside it
        (w,) = [w for w in report.warnings if name in w]
        assert "0-100 scale" in w and "never below 0" not in w and "never above 100" not in w, w
        assert "_md_load" not in _gen(params)
    # the legacy VIX_RANK_* names fold into IV_RANK_* (and agree silently)
    assert canonicalise_definition({"VIX_RANK_MIN": 20})["IV_RANK_MIN"] == 20
    assert "VIX_RANK_MAX" not in canonicalise_definition({"VIX_RANK_MAX": 50, "IV_RANK_MAX": 50})
    assert _gen({"VIX_RANK_MAX": 50}) == _gen({"IV_RANK_MAX": 50})
    for name in ("VIX_RANK_MIN", "VIX_RANK_MAX"):
        assert ALL_PARAMS[name].get("deprecated") is True and ALL_PARAMS[name]["default"] is None
    for name in ("IV_RANK_MIN", "IV_RANK_MAX"):
        assert ALL_PARAMS[name]["default"] is None and ALL_PARAMS[name].get("support") == "strategy"


def test_the_iv_model_drops_its_default_vix_band_for_an_iv_gate():
    default = generate_strategy_code("b", {"signal_type": "iv", "STRUCTURE": "ic"})
    ranked = generate_strategy_code("b", {"signal_type": "iv", "STRUCTURE": "ic", "IV_RANK_MAX": 40})
    level = generate_strategy_code("b", {"signal_type": "iv", "STRUCTURE": "ic", "IV_MAX": 40})
    assert "VIX_MIN = 15.0" in default and "VIX_MAX = 35.0" in default
    for code in (ranked, level):
        assert "VIX_MIN" not in code and "VIX_MAX" not in code
    assert "IV_RANK_MAX = 40.0" in ranked and "IV_MAX = 40.0" in level


def test_a_vix_bound_inside_the_rank_band_is_a_heads_up_not_no_effect():
    bounds = [v for d, v in md.vix_rank_bounds(252).items() if md.coverage()[0] <= d <= md.coverage()[1]]
    cap = max(lo + (hi - lo) * 0.5 for lo, hi in bounds)
    loose = _report({"IV_RANK_MAX": 50, "VIX_MAX": math.ceil(cap) + 1})
    assert loose.problems == []
    (w,) = [w for w in loose.warnings if "never binds" in w]
    assert w.startswith("VIX Level Maximum (VIX_MAX) %d never binds next to IV Rank Maximum (IV_RANK_MAX) 50"
                        % (math.ceil(cap) + 1)) and "at or below %.2f" % cap in w
    assert "no effect" not in w
    tight = _report({"IV_RANK_MAX": 50, "VIX_MAX": math.floor(cap) - 1})
    assert not [w for w in tight.warnings if "never binds" in w]


# ---------------------------------------------------------------------------
# IV level (IV_SOURCE)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name,inside,outside", [("IV_MAX", 40.0, 40.01), ("IV_MIN", 15.0, 14.99)])
def test_the_iv_level_from_the_vix_is_inclusive(name, inside, outside):
    code = _gen({name: 40 if name == "IV_MAX" else 15})
    assert _opens(code, _flat(5000, vix=inside))
    assert _opens(code, _flat(5000, vix=outside)) == []


def test_iv_and_vix_bounds_under_the_vix_source_merge_into_one_band():
    report = _report({"IV_MAX": 30, "VIX_MAX": 25})
    assert report.problems == [] and any(w.startswith("IV_MAX has no effect") for w in report.warnings)
    code = _gen({"IV_MAX": 30, "VIX_MAX": 25})
    assert "VIX_MAX = 25.0" in code and "IV_MAX" not in code
    report = _report({"IV_MAX": 20, "VIX_MAX": 25})
    assert any(w.startswith("VIX_MAX has no effect") for w in report.warnings)
    code = _gen({"IV_MAX": 20, "VIX_MAX": 25})
    assert "IV_MAX = 20.0" in code and "VIX_MAX" not in code
    report = _report({"IV_MIN": 14, "VIX_MIN": 12})
    assert any(w.startswith("VIX_MIN has no effect") for w in report.warnings)
    assert any("band from 30 to 20 is empty" in p for p in _report({"IV_MIN": 30, "VIX_MAX": 20}).problems)
    # under ATM_0DTE they are different quantities: both apply
    code = _gen({"IV_MAX": 30, "VIX_MAX": 25, "IV_SOURCE": "ATM_0DTE"})
    assert "VIX_MAX = 25.0" in code and "IV_MAX = 30.0" in code and "_atm_iv(ctx)" in code


@pytest.mark.parametrize("params,message", [
    ({"IV_MAX": 0}, "IV_MAX=0 can never pass"),
    ({"IV_MIN": 20, "IV_MAX": 20}, "IV_MIN=20 must be below IV_MAX=20"),
    ({"IV_MIN": -1}, "IV_MIN=-1 must be an annualised IV percent"),
    ({"IV_MAX": 20, "IV_SOURCE": "SKEW"}, "IV_SOURCE"),
])
def test_iv_level_settings_that_cannot_run_are_refused(params, message):
    problems = _report(params).problems
    assert any(message in p for p in problems), problems


def test_iv_level_no_effect_cases():
    report = _report({"IV_MIN": 0})
    assert report.problems == [] and any("IV_MIN" in w and "no effect" in w for w in report.warnings)
    report = _report({"IV_SOURCE": "ATM_0DTE"})
    assert report.problems == [] and any("IV_SOURCE" in w and "no effect" in w for w in report.warnings)
    assert _report({"IV_SOURCE": "VIX"}).warnings == []
    assert 'IV_SOURCE = "ATM_0DTE"' in _gen({"IV_MIN": 10, "IV_SOURCE": "atm_0dte"})
    # the IV level reads no bundled data
    code = generate_strategy_code("b", dict(BASE, IV_MIN=10, IV_SOURCE="ATM_0DTE"))
    assert md.BUNDLED_DATA_HEADER not in code and "_md_load" not in code


def _py_atm_iv(h: Harness, spx: float, at: str, vix: float) -> float:
    """The Black-Scholes IV of the chain's ATM straddle at ``at`` (calendar time to 16:00)."""
    sec = int(at[:2]) * 3600 + int(at[3:5]) * 60 + (int(at[6:8]) if len(at) > 5 else 0)
    mtc = (16 * 3600 - sec) // 60
    k = h.chain_model.nearest(spx)
    c = h.chain_model.quote(spx, mtc, vix, k, "call")["mid"]
    p = h.chain_model.quote(spx, mtc, vix, k, "put")["mid"]
    return atm_iv_reference(spx, k, c + p, (16 * 3600 - sec) / 60.0)


@pytest.mark.parametrize("spx,at,vix", [(6000.0, "10:00", 16.0), (6002.4, "13:30", 22.0), (5000.0, "15:58", 12.0)])
def test_the_atm_iv_is_the_black_scholes_iv_of_the_straddle(spx, at, vix):
    h = Harness(_gen({"IV_MIN": 10, "IV_SOURCE": "ATM_0DTE"}))
    assert h.evaluate("_atm_iv(ctx)", at=at, spx=spx, vix=vix) == pytest.approx(_py_atm_iv(h, spx, at, vix),
                                                                                abs=1e-6)
    # under a minute to the close there is no reading
    assert h.evaluate("_atm_iv(ctx)", at="15:59:30", spx=spx, vix=vix) is None
    assert h.evaluate("_atm_iv(ctx)", at="15:59:00", spx=spx, vix=vix) is not None


def test_the_atm_iv_bound_is_inclusive():
    probe = Harness(_gen({"IV_MIN": 10, "IV_SOURCE": "ATM_0DTE"}))
    iv = _py_atm_iv(probe, 6000.0, "09:45", 16.0)
    for name, inside, outside in (("IV_MIN", iv - 0.01, iv + 0.01), ("IV_MAX", iv + 0.01, iv - 0.01)):
        one = dict(start="09:45", end="09:46")
        assert _opens(_gen({name: round(inside, 2), "IV_SOURCE": "ATM_0DTE"}), _flat(6000.0, **one)), name
        assert _opens(_gen({name: round(outside, 2), "IV_SOURCE": "ATM_0DTE"}), _flat(6000.0, **one)) == [], name


def test_iv_level_and_iv_rank_both_apply():
    lo, hi = md.vix_rank_bounds(252)[DAY]
    level = round(lo + (hi - lo) * 0.30, 4)       # IV rank 30
    code = _gen({"IV_RANK_MAX": 30, "IV_MAX": level - 0.5})
    assert _opens(code, _flat(5000, vix=level)) == []           # rank passes, level does not
    assert _opens(code, _flat(5000, vix=level - 0.5))           # both pass
    code = _gen({"IV_RANK_MAX": 29, "IV_MAX": level + 5})
    assert _opens(code, _flat(5000, vix=level)) == []           # level passes, rank does not


# ---------------------------------------------------------------------------
# EMA crossover
# ---------------------------------------------------------------------------


def _ema_model(seeds, ticks, fast: int, slow: int, thr: float, window: tuple[int, int], direction: str):
    """Reference model: (bar-close minutes that arm an entry, final fast EMA, final slow EMA)."""
    f, w = seeds if seeds is not None else (None, None)
    st = None if f is None else (1 if f >= w else -1)
    arms, prev, last = [], None, None
    for minute, spx in ticks:
        b = minute // 5
        if prev is not None and b != prev and prev * 5 >= 570:
            c = last
            if f is None:
                f = w = c
            else:
                f += 2.0 / (fast + 1) * (c - f)
                w += 2.0 / (slow + 1) * (c - w)
            g = (f - w) / w * 100.0
            ns = st
            if g - thr > 1e-9:
                ns = 1
            elif -g - thr > 1e-9:
                ns = -1
            want = {"ABOVE": 1, "BELOW": -1}.get(direction)
            if ns != st and st is not None and window[0] <= b * 5 < window[1] and want in (None, ns):
                arms.append(b * 5)
            st = ns
        prev, last = b, spx
    return arms, f, w


def _seeds(code: str, day: str = DAY):
    return tuple(_decoded(code, '(ctx.state["xf"], ctx.state["xs"])', day))


def _hhmm(minute: int) -> str:
    return "%02d:%02d:00" % (minute // 60, minute % 60)


UP = [("09:30", 5856.0), ("11:00", 5960.0), ("16:00", 5960.0)]
UP_DOWN = [("09:30", 5856.0), ("11:00", 5960.0), ("12:00", 5960.0), ("13:30", 5800.0), ("16:00", 5800.0)]


def test_the_ema_seeds_decode_to_the_bundled_values():
    code = _gen(EMA)
    seeds = md.ema_seed(20, 40)
    for day in (md.coverage()[0], "2023-03-14", DAY, md.coverage()[1]):
        f, w = _seeds(code, day)
        assert f == pytest.approx(seeds[day][0], abs=0.005) and w == pytest.approx(seeds[day][1], abs=0.005)


@pytest.mark.parametrize("direction,path,thr", [
    ("EITHER", UP, 0.0), ("ABOVE", UP, 0.0), ("BELOW", UP, 0.0),
    ("EITHER", UP_DOWN, 0.0), ("BELOW", UP_DOWN, 0.0), ("ABOVE", UP_DOWN, 0.05), ("BELOW", UP_DOWN, 0.05),
    ("EITHER", UP_DOWN, 0.5),
])
def test_ema_crossover_entries_match_the_reference_model(direction, path, thr):
    params = dict(EMA, EMA_CROSS_DIRECTION=direction, EMA_CROSS_THRESHOLD_PCT=thr)
    code = _gen(params)
    s = session(DAY, path)
    arms, f, w = _ema_model(_seeds(code), [(t.sec // 60, t.spx) for t in s.ticks], 20, 40, thr, (585, 959),
                            direction)
    result = Harness(code).run([s])
    assert result.errors == []
    assert [t.opened_at for t in result.trades] == [_hhmm(m) for m in arms[:1]], (arms, result.trades)
    assert result.states[DAY]["xf"] == pytest.approx(f, abs=1e-6)
    assert result.states[DAY]["xs"] == pytest.approx(w, abs=1e-6)
    # the reference saw what each direction expects
    if path is UP and direction in ("EITHER", "ABOVE"):
        assert arms
    if direction == "BELOW" and path is UP:
        assert arms == []
    if thr == 0.5:
        assert arms == []            # the EMAs never part by half a percent on this path


def test_the_threshold_delays_the_crossover():
    s = session(DAY, UP)
    ticks = [(t.sec // 60, t.spx) for t in s.ticks]
    seeds = _seeds(_gen(EMA))
    plain = _ema_model(seeds, ticks, 20, 40, 0.0, (585, 959), "EITHER")[0]
    banded = _ema_model(seeds, ticks, 20, 40, 0.05, (585, 959), "EITHER")[0]
    assert plain and banded and banded[0] > plain[0]


def test_a_crossover_before_the_window_does_not_enter():
    s = session(DAY, UP)
    seeds = _seeds(_gen(EMA))
    (bar,) = _ema_model(seeds, [(t.sec // 60, t.spx) for t in s.ticks], 20, 40, 0.0, (0, 2000), "EITHER")[0][:1]
    # the window opening on the crossing bar's close enters there; a minute later it never does
    at = _gen(dict(EMA, ENTRY_TIME_START=_hhmm(bar)[:5]))
    later = _gen(dict(EMA, ENTRY_TIME_START=_hhmm(bar + 1)[:5]))
    assert [t.opened_at for t in _opens(at, [s])] == [_hhmm(bar)]
    assert _opens(later, [s]) == []


def test_the_crossover_arms_the_entry_until_the_next_bar_closes():
    """The last completed bar crossed: a builder that cannot price for 4 minutes still enters, for 5 never."""
    code = _gen(EMA)
    s = session(DAY, UP)
    (bar,) = _ema_model(_seeds(code), [(t.sec // 60, t.spx) for t in s.ticks], 20, 40, 0.0, (585, 959),
                        "EITHER")[0][:1]
    dark4 = [_hhmm(bar + i)[:5] for i in range(4)]
    dark5 = [_hhmm(bar + i)[:5] for i in range(5)]
    assert [t.opened_at for t in _opens(code, [session(DAY, UP, no_chain=dark4)])] == [_hhmm(bar + 4)]
    assert _opens(code, [session(DAY, UP, no_chain=dark5)]) == []


@pytest.mark.parametrize("tick_s", [60, 1])
def test_one_crossover_opens_one_position(tick_s):
    """A crossover arms one entry: a position that closes within the bar does not let the same crossover
    open the next slot (MAX_DAILY_TRADES 3, a 1-minute time stop); a later crossover opens the next one."""
    code = _gen(dict(EMA, MAX_DAILY_TRADES=3, TIME_STOP_MINUTES=1))
    for path in (UP, UP_DOWN):
        s = session(DAY, path, step_s=tick_s)
        arms = _ema_model(_seeds(code), [(t.sec // 60, t.spx) for t in s.ticks], 20, 40, 0.0, (585, 959),
                          "EITHER")[0]
        trades = _opens(code, [s])
        assert [t.opened_at[:5] for t in trades] == [_hhmm(m)[:5] for m in arms], (path, arms, trades)
        assert [t.label for t in trades] == ["primary", "primary_2", "primary_3"][:len(arms)]
    assert len(arms) == 2                                    # UP_DOWN crosses up, then down


def test_the_seed_tier_is_logged_once_per_session_and_seeds_restart_each_session():
    code = _gen(EMA)
    for mode in ("session", "persist"):
        result = Harness(code, state_mode=mode).run([session(DAY, UP), session(NEXT, UP_DOWN)])
        assert result.errors == []
        logs = result.logs("ema_seed")
        assert [(e["date"], e["fields"]["tier"]) for e in logs] == [
            (DAY, md.ema_seed(20, 40)[DAY][2]), (NEXT, md.ema_seed(20, 40)[NEXT][2])], mode
        assert float(logs[1]["fields"]["fast"]) == pytest.approx(md.ema_seed(20, 40)[NEXT][0], abs=0.005)
        # the second session continues from its own seed, not from the first session's EMAs
        s = session(NEXT, UP_DOWN)
        arms, f, _ = _ema_model(_seeds(code, NEXT), [(t.sec // 60, t.spx) for t in s.ticks], 20, 40, 0.0,
                                (585, 959), "EITHER")
        assert [t.opened_at for t in result.on(NEXT)] == [_hhmm(m) for m in arms[:1]], mode
        assert result.states[NEXT]["xf"] == pytest.approx(f, abs=1e-6)


@pytest.mark.parametrize("params,message", [
    ({"EMA_CROSS_FAST": 20}, "needs both periods, EMA_CROSS_FAST and EMA_CROSS_SLOW (only EMA_CROSS_FAST"),
    ({"EMA_CROSS_SLOW": 40}, "(only EMA_CROSS_SLOW is set)"),
    ({"EMA_CROSS_FAST": 30, "EMA_CROSS_SLOW": 30}, "must be a whole number of 5-minute bars: 40 to 100"),
    ({"EMA_CROSS_FAST": 12, "EMA_CROSS_SLOW": 40}, "the bundled EMA seeds have fast periods 10, 15, 20, 25 or 30"),
    ({"EMA_CROSS_FAST": 20, "EMA_CROSS_SLOW": 42}, "slow periods 40 to 100 in steps of 5"),
    ({"EMA_CROSS_FAST": 5, "EMA_CROSS_SLOW": 40}, "EMA_CROSS_FAST=5 must be a whole number of 5-minute bars"),
    ({"EMA_CROSS_FAST": 35, "EMA_CROSS_SLOW": 40}, "EMA_CROSS_FAST=35 must be"),
    ({"EMA_CROSS_FAST": 20, "EMA_CROSS_SLOW": 105}, "EMA_CROSS_SLOW=105 must be"),
    ({"EMA_CROSS_FAST": 20, "EMA_CROSS_SLOW": 40, "EMA_CROSS_THRESHOLD_PCT": -0.01}, "EMA_CROSS_THRESHOLD_PCT"),
    ({"EMA_CROSS_FAST": 20, "EMA_CROSS_SLOW": 40, "EMA_CROSS_DIRECTION": "UP"}, "EMA_CROSS_DIRECTION"),
    ({"EMA_CROSS_FAST": 20, "EMA_CROSS_SLOW": 40, "ENTRY_TIME_START": "15:56", "ENTRY_TIME_END": "15:59"},
     "holds no 5-minute bar close"),
])
def test_ema_crossover_settings_that_cannot_run_are_refused(params, message):
    problems = _report(params).problems
    assert any(message in p for p in problems), problems


def test_ema_crossover_edges_that_are_accepted():
    for params in (dict(EMA_CROSS_FAST=10, EMA_CROSS_SLOW=100), dict(EMA_CROSS_FAST=30, EMA_CROSS_SLOW=40),
                   dict(EMA, EMA_CROSS_THRESHOLD_PCT=0), dict(EMA, EMA_CROSS_DIRECTION="below"),
                   dict(EMA, ENTRY_TIME_START="15:54", ENTRY_TIME_END="15:59")):
        report = _report(params)
        assert report.problems == [], (params, report.problems)
    assert 'EMA_CROSS_DIRECTION = "BELOW"' in _gen(dict(EMA, EMA_CROSS_DIRECTION="below"))
    # the legacy spellings are aliases
    assert canonicalise_definition({"EMA_CROSS_TYPE": "ABOVE", "EMA_CROSS_PCT": 0.1}) == {
        "EMA_CROSS_DIRECTION": "ABOVE", "EMA_CROSS_THRESHOLD_PCT": 0.1}
    # THRESHOLD / DIRECTION without the periods: no effect; their defaults spelled out are harmless
    report = _report({"EMA_CROSS_THRESHOLD_PCT": 0.1, "EMA_CROSS_DIRECTION": "ABOVE"})
    assert report.problems == [] and report.warnings == [
        "EMA_CROSS_THRESHOLD_PCT, EMA_CROSS_DIRECTION have no effect without EMA_CROSS_FAST / EMA_CROSS_SLOW "
        "(the EMA crossover is off)."]
    assert _report({"EMA_CROSS_THRESHOLD_PCT": 0.0, "EMA_CROSS_DIRECTION": "EITHER"}).warnings == []
    # the trend model drops its default minute EMA for the crossover
    trend = generate_strategy_code("b", {"signal_type": "trend", "STRUCTURE": "ic", **EMA})
    assert "EMA_LENGTH" not in trend and "_xbar(ctx" in trend


def test_the_catalog_offers_only_the_bundled_ema_periods():
    fast, slow = ALL_PARAMS["EMA_CROSS_FAST"], ALL_PARAMS["EMA_CROSS_SLOW"]
    assert (fast["min_value"], fast["max_value"], fast["step"]) == (10, 30, 5)
    assert (slow["min_value"], slow["max_value"], slow["step"]) == (40, 100, 5)
    assert md.EMA_FAST_PERIODS == (10, 15, 20, 25, 30) and md.EMA_SLOW_PERIODS == tuple(range(40, 101, 5))


# ---------------------------------------------------------------------------
# coverage: OUTSIDE_MARKET_DATA and the stale-data heads-up
# ---------------------------------------------------------------------------

OUTSIDE = "2026-12-28"      # a Monday after the bundled dates


def test_a_session_outside_the_bundled_dates_is_skipped_and_logged_once():
    assert OUTSIDE > md.coverage()[1]
    code = _gen(SMA)
    result = Harness(code).run([_flat(5000, day=OUTSIDE, end="10:30")])
    assert result.errors == [] and result.trades == []
    (gap,) = result.logs("market_data_gap")
    assert gap["fields"] == {"day": OUTSIDE, "covered_from": md.coverage()[0], "covered_to": md.coverage()[1],
                             "action": "skip_session"}
    # the last bundled session still trades (at an SPX above its SMA)
    last = md.coverage()[1]
    px = _cents_up(md.sma_series(8)[last])
    assert _opens(code, _flat(px, day=last))


def test_trade_outside_the_bundled_dates_drops_only_the_bundled_filters():
    code = _gen(dict(SMA, IV_RANK_MAX=1, OUTSIDE_MARKET_DATA="TRADE"))
    result = Harness(code).run([_flat(5000, day=OUTSIDE, end="10:30")])
    assert result.errors == [] and [t.opened_at for t in result.trades] == ["09:45:00"]
    (gap,) = result.logs("market_data_gap")
    assert gap["fields"]["action"] == "trade"
    # inside the dates the same filters still refuse (IV rank 1 at VIX 16 on DAY)
    assert _opens(code, _flat(5000)) == []


def test_trade_outside_the_bundled_dates_starts_the_emas_cold():
    code = _gen(dict(EMA, OUTSIDE_MARKET_DATA="TRADE"))
    s = session(OUTSIDE, UP_DOWN)
    result = Harness(code).run([s])
    assert result.errors == []
    (seed,) = result.logs("ema_seed")
    assert seed["fields"]["tier"] == "none"
    arms, f, w = _ema_model(None, [(t.sec // 60, t.spx) for t in s.ticks], 20, 40, 0.0, (585, 959), "EITHER")
    assert arms and [t.opened_at for t in result.trades] == [_hhmm(arms[0])]
    assert result.states[OUTSIDE]["xf"] == pytest.approx(f, abs=1e-6)
    # SKIP_SESSION (the default) enters nothing there
    assert _opens(_gen(EMA), [s]) == []


def test_outside_market_data_values():
    assert any("OUTSIDE_MARKET_DATA" in p for p in _report(dict(SMA, OUTSIDE_MARKET_DATA="IGNORE")).problems)
    report = _report({"OUTSIDE_MARKET_DATA": "TRADE"})
    assert report.problems == [] and any("OUTSIDE_MARKET_DATA" in w and "no effect" in w for w in report.warnings)
    assert _report({"OUTSIDE_MARKET_DATA": "SKIP_SESSION"}).warnings == []
    assert 'OUTSIDE_MARKET_DATA = "TRADE"' in _gen(dict(SMA, OUTSIDE_MARKET_DATA="trade"))


def test_the_stale_data_heads_up_shows_only_after_a_week():
    last = date.fromisoformat(md.coverage()[1])
    assert MARKET_DATA_STALE_DAYS == 7
    fresh = _report(SMA, today=last + timedelta(days=7))
    assert fresh.problems == [] and not [w for w in fresh.warnings if "bundled market data" in w]
    (stale,) = [w for w in _report(SMA, today=last + timedelta(days=8)).warnings if "bundled market data" in w]
    assert stale == (
        "The bundled market data (daily SPX / VIX closes and EMA seeds) covers sessions %s to %s, which ended "
        "8 days ago. Later sessions are skipped, as Sessions Outside the Market Data (OUTSIDE_MARKET_DATA) is "
        "set to Skip session; each such session is noted once in the strategy log. To add the later sessions, "
        "refresh the market data (Refresh in the Market data panel)." % md.coverage())
    (trade,) = [w for w in _report(dict(SMA, EMA_CROSS_FAST=20, EMA_CROSS_SLOW=40, OUTSIDE_MARKET_DATA="TRADE"),
                                   today=last + timedelta(days=30)).warnings if "bundled market data" in w]
    assert ("Later sessions trade without the daily SMA filter (DAILY_SMA_DAYS) and the EMA crossover "
            "(EMA_CROSS_FAST / EMA_CROSS_SLOW), as Sessions Outside the Market Data (OUTSIDE_MARKET_DATA) is "
            "set to Trade") in trade
    for text in (stale, trade):
        for token in ("SKIP_SESSION", "=TRADE", "market_data_gap", ".py", "backend/", "BUNDLED_MARKET_DATA"):
            assert token not in text, (token, text)
    # definitions without bundled filters never get it
    assert not [w for w in _report({"VIX_MAX": 30}, today=last + timedelta(days=99)).warnings
                if "bundled market data" in w]


# ---------------------------------------------------------------------------
# decoders once, size, encoding caps
# ---------------------------------------------------------------------------


def _defs(code: str) -> list[str]:
    return re.findall(r"(?m)^def (\w+)\(", code)


def test_every_decoder_is_emitted_once_next_to_the_event_bitmap(monkeypatch):
    monkeypatch.setattr(gen, "MAX_CODE_BYTES", 10 ** 6)   # the structure, not the size, is under test
    everything = dict(SMA, IV_RANK_MIN=10, IV_RANK_MAX=90, IV_MIN=10, IV_SOURCE="ATM_0DTE", **EMA,
                      FOMC_AVOIDANCE_DAYS=7, CPI_AVOIDANCE_DAYS=7, NFP_AVOIDANCE_DAYS=7, OPEX_AVOIDANCE_DAYS=1,
                      EMA_ENABLED=True, EMA_PRICE_MODE="EMA_CROSS_UP")
    code = _gen(everything)
    defs = _defs(code)
    assert len(defs) == len(set(defs)), sorted(d for d in defs if defs.count(d) > 1)
    for name in ("_day_number", "_b91", "_md_slot", "_md_fixed", "_md_run", "_md_prior_sum", "_md_load",
                 "_xbar", "_atm_iv", "_candle"):
        assert defs.count(name) == 1, name
    for constant in ("_A91", "_MD_BASE", "_MD_FROM", "_MD_TO", "_SPX", "_VLO", "_VHI", "_XF", "_XS", "_XT"):
        assert len(re.findall(r"(?m)^%s = " % constant, code)) == 1, constant
    assert len(re.findall(r"(?m)^_OFF_MAP = ", code)) == 1   # the event bitmap shares _day_number
    result = Harness(code).run([session(DAY, UP)])
    assert result.errors == []


@pytest.mark.parametrize("params", [SMA, dict(SMA, DAILY_SMA_DAYS=200), {"IV_RANK_MAX": 50}, EMA,
                                    dict(SMA, IV_RANK_MIN=10, IV_RANK_MAX=90, DAILY_SMA_DAYS=200),
                                    dict(EMA, FOMC_AVOIDANCE_DAYS=1, PROFIT_TARGET_PCT=50, STOP_LOSS_PCT=200)])
def test_single_bundled_filters_fit_the_size_limit(params):
    size = len(_gen(params, sid="y" * 64).encode("utf-8"))
    assert size <= gen.MAX_CODE_BYTES, size


def test_a_value_the_encoding_cannot_hold_fails_generation_clearly(monkeypatch):
    closes = md.spx_closes()
    monkeypatch.setattr(md, "spx_closes", lambda: closes[:-1] + ((closes[-1][0], 9999.0),))
    with pytest.raises(StrategyDefinitionError) as err:
        _gen(SMA)
    text = str(err.value)
    last = closes[-1][0]
    assert text == ("The bundled market data cannot be embedded in this strategy: a bundled value is outside "
                    "what the generated code's encoding can hold (SPX close %s: 9999.00 is outside "
                    "2000.00..9535.69). The backtester's encoder needs an update (a wider encoding); refreshing "
                    "the data does not help." % last), text
    # not a read problem: no restore / refresh advice, no encoder internals, said once
    for wrong in ("could not be read", "Restore", "base-91", "offset", "needs an update."):
        assert wrong not in text, wrong
    assert [p for p in validate_definition(dict(BASE, **SMA))
            if p.startswith("The bundled market data cannot be embedded")] == [text]
    # a filter that reads another series is unaffected
    assert "_VLO" in _gen({"IV_RANK_MAX": 50})


def test_every_sample_definition_fits_the_size_limit():
    import json

    root = Path(__file__).resolve().parents[1] / "samples"
    sizes = []
    for path in sorted(root.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for s in data.get("strategies", []) if isinstance(data, dict) else []:
            params = {"signal_type": s.get("signal_type"), **s.get("parameters", {})}
            size = len(generate_strategy_code("y" * 64, params).encode("utf-8"))
            sizes.append((size, path.name, s.get("strategy_id")))
    assert sizes
    assert max(sizes)[0] <= gen.MAX_CODE_BYTES, max(sizes)


def test_iv_rank_bounds_inside_0_100_decide_as_on_the_0_100_scale():
    """A live VIX outside its 252-close range: the unclamped rank decides any bound inside 0-100 as the
    0-100 reading does (below the low = 0: blocked by any minimum, passed by any maximum; mirrored above)."""
    first, _ = md.coverage()
    lo, hi = md.vix_rank_bounds(252)[DAY]
    for params, vix, opens in (({"IV_RANK_MIN": 0.5}, lo - 1.0, False), ({"IV_RANK_MAX": 99.5}, lo - 1.0, True),
                               ({"IV_RANK_MAX": 99.5}, hi + 1.0, False), ({"IV_RANK_MIN": 0.5}, hi + 1.0, True)):
        code = _gen(dict(params, VIX_MIN=None, VIX_MAX=None))
        assert bool(_opens(code, _flat(5000.0, vix=vix))) is opens, (params, vix)


@pytest.fixture
def no_bundled_files(tmp_path, monkeypatch):
    """The bundled data directory of a checkout without the data files."""
    monkeypatch.setattr(md, "DATA_DIR", tmp_path)
    md.clear_cache()
    yield tmp_path
    monkeypatch.undo()
    md.clear_cache()


@pytest.mark.parametrize("params", [SMA, {"IV_RANK_MAX": 50}, EMA, RSI])
def test_missing_bundled_files_are_a_validation_problem_without_paths(no_bundled_files, params):
    """Opted in but the data files are missing: validation reports a problem (never raises), generation
    refuses clearly; neither shows a file path."""
    report = _report(params)
    assert report.problems, report
    (problem,) = [p for p in report.problems if "bundled market data could not be read" in p]
    assert "cannot run" in problem and "spx_daily.csv" in problem, problem
    assert str(no_bundled_files) not in problem and "\\" not in problem and "/" not in problem.split("(", 2)[-1], problem
    assert report.warnings == [] or all("could not be read" not in w for w in report.warnings)
    with pytest.raises(StrategyDefinitionError) as err:
        _gen(params)
    assert str(no_bundled_files) not in str(err.value)
    # a definition without bundled filters is unaffected
    assert _report({"IV_MAX": 30}).problems == []


def test_a_size_refusal_names_the_bundled_blocks():
    big = dict(EMA, IV_RANK_MAX=50, DAILY_SMA_DAYS=200, DAILY_SMA_MODE="ABOVE", FOMC_AVOIDANCE_DAYS=1,
               CPI_AVOIDANCE_DAYS=1, NFP_AVOIDANCE_DAYS=1, PROFIT_TARGET_PCT=50, STOP_LOSS_PCT=200,
               EXIT_METHOD="trailing_stop", TRAIL_PCT=20, MAX_DAILY_TRADES=3)
    with pytest.raises(ValueError) as err:
        _gen(big, sid="y" * 64)
    text = str(err.value)
    assert text.startswith("Generated code exceeds the 24KB limit (") and "bytes over" in text, text
    for block in ("the EMA crossover seeds (EMA_CROSS_FAST / EMA_CROSS_SLOW) about 7.",
                  "the SPX closes of the daily SMA (DAILY_SMA_DAYS) about 4.",
                  "the VIX 252-day lows / highs of the IV rank (IV_RANK_MIN / IV_RANK_MAX) about 0.4 KB"):
        assert block in text, (block, text)
    # the heaviest block first
    assert text.index("EMA crossover seeds") < text.index("daily SMA") < text.index("IV rank")
