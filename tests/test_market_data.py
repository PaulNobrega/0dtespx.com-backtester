"""Bundled SPX / VIX market data: loaders, derived series, encoders and Starlark decoders.

Every derived value is checked against an independent recomputation from the
CSV files (read here with the csv module, not through the module's loader),
and every encoded stream is decoded by the emitted Starlark source in
starlark-pyo3 for every date it covers. The rebuild/refresh checks use the
original research downloads when they are on this machine and skip otherwise.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import lzma
import struct
import subprocess
import sys
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path

import pytest

from backend.signals import market_data as md
from backend.signals.economic_calendar import MARKET_HOLIDAYS

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "backend" / "signals" / "data"
RAW = Path("C:/Programming/tester/.audit/market_data/raw")
TRUTH_5M = Path("C:/Programming/tester/.audit/market_data/intraday/spx_5m_truth.csv")
PERIODS = md.EMA_FAST_PERIODS + md.EMA_SLOW_PERIODS


def _csv(name):
    with open(DATA / name, newline="", encoding="ascii") as fh:
        return list(csv.DictReader(fh))


@pytest.fixture(scope="module")
def raw_daily():
    spx = [(r["date"], Fraction(r["close"])) for r in _csv("spx_daily.csv")]
    vix = [(r["date"], Fraction(r["close"])) for r in _csv("vix_daily.csv")]
    return spx, vix


@pytest.fixture(scope="module")
def raw_seeds():
    return _csv("spx_ema_seeds.csv")


def _load_script():
    spec = importlib.util.spec_from_file_location("refresh_market_data", ROOT / "scripts" / "refresh_market_data.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def mr():
    """The refresh logic (backend.signals.market_refresh, used by the app and the CLI)."""
    from backend.signals import market_refresh

    return market_refresh


@pytest.fixture(scope="module")
def cli():
    """The command line wrapper scripts/refresh_market_data.py."""
    return _load_script()


# ---------------------------------------------------------------------------
# Starlark helpers
# ---------------------------------------------------------------------------

def _starlark(program: str, expr: str):
    sl = pytest.importorskip("starlark")
    glb = sl.Globals.standard()
    mod = sl.Module()
    sl.eval(mod, sl.parse("md.star", program, sl.Dialect.standard()), glb)
    return sl.eval(mod, sl.parse("q.star", expr), glb)


def _program(*constants: str) -> str:
    parts = [md.STARLARK_DAY_NUMBER, md.STARLARK_BASE, md.STARLARK_B91, md.STARLARK_SLOT,
             md.STARLARK_FIXED, md.STARLARK_PRIOR_SUM, md.STARLARK_RUN, md.STARLARK_BIT, md.STARLARK_TIER_NAMES]
    return "\n\n\n".join(parts + list(constants)) + "\n"


def _weekdays(first: str, last: str) -> list[str]:
    out, d, end = [], date.fromisoformat(first), date.fromisoformat(last)
    while d <= end:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _all_days(first: str, last: str) -> list[str]:
    out, d, end = [], date.fromisoformat(first), date.fromisoformat(last)
    while d <= end:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


# ---------------------------------------------------------------------------
# Files and loaders
# ---------------------------------------------------------------------------

def test_daily_files_one_row_per_market_day(raw_daily):
    spx, vix = raw_daily
    days = [d for d, _ in spx]
    assert days == [d for d, _ in vix], "SPX and VIX share one market-day calendar"
    assert days[0] == "2020-01-02"
    assert days == sorted(set(days))
    for iso in days:
        assert date.fromisoformat(iso).weekday() < 5
        assert iso not in MARKET_HOLIDAYS
    # every NYSE weekday 2022-2026 up to the last close is present (holidays and the
    # 2025-01-09 closure excluded); VIX prints on equity holidays are dropped
    expect = [d for d in _weekdays("2022-01-03", days[-1]) if d not in MARKET_HOLIDAYS]
    assert [d for d in days if d >= "2022-01-03"] == expect
    assert "2025-01-09" not in days and "2022-05-30" not in days and "2026-12-06" not in days


def test_known_closes(raw_daily):
    spx, vix = dict(raw_daily[0]), dict(raw_daily[1])
    assert spx["2022-06-16"] == Fraction("3666.77") and vix["2022-06-16"] == Fraction("32.95")
    assert spx["2026-12-21"] == Fraction("7349.16")
    assert vix["2026-02-06"] == Fraction("17.76")      # Cboe, not Yahoo's truncated 20.37
    assert spx["2021-08-11"] == Fraction("4447.70")    # Cboe = FRED, not Yahoo's 4442.41


def test_loaders_match_files(raw_daily):
    spx, vix = raw_daily
    assert md.spx_closes() == tuple((d, float(v)) for d, v in spx)
    assert md.vix_closes() == tuple((d, float(v)) for d, v in vix)
    assert md.market_days() == tuple(d for d, _ in spx)


def test_import_reads_nothing():
    code = ("import backend.signals.market_data as m; import backend.signals.market_refresh; "
            "import backend.market_data_service; print(m.loaded_bundle(), m.runtime_dir())")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["None", "None"]


def test_bad_files_raise(tmp_path, monkeypatch):
    monkeypatch.setattr(md, "DATA_DIR", tmp_path)
    md.clear_cache()
    try:
        with pytest.raises(md.MarketDataError, match="missing"):
            md.spx_closes()
        (tmp_path / "spx_daily.csv").write_text("date,close\n2024-01-02,4742.83\n2024-01-01,4700.00\n")
        (tmp_path / "vix_daily.csv").write_text("date,close\n2024-01-02,13.20\n")
        md.clear_cache()
        with pytest.raises(md.MarketDataError, match="not a market day|ascend"):
            md.spx_closes()
        (tmp_path / "spx_daily.csv").write_text("date,close\n2024-01-02,4742.8\n")
        md.clear_cache()
        with pytest.raises(md.MarketDataError, match="d.dd"):
            md.spx_closes()
        (tmp_path / "spx_daily.csv").write_text("date,close\n2024-01-02,4742.83\n")
        (tmp_path / "spx_ema_seeds.csv").write_text("date,tier\n2024-01-02,exact_5m\n")
        md.clear_cache()
        with pytest.raises(md.MarketDataError, match="header"):
            md.ema_seed(10, 40)
    finally:
        monkeypatch.undo()
        md.clear_cache()


def test_results_are_copies():
    a = md.sma_series(10)
    a.clear()
    assert md.sma_series(10)
    b = md.ema_seed(10, 40)
    b.clear()
    assert md.ema_seed(10, 40)


# ---------------------------------------------------------------------------
# Coverage and derived series
# ---------------------------------------------------------------------------

def test_coverage():
    first, last = md.coverage()
    days = md.market_days()
    assert last == md.next_market_day(days[-1])
    assert last not in days and last > days[-1]
    assert first <= "2022-06-16", "every platform session (from 2022-06-16) is covered"
    assert first == min(md.ema_seed(10, 40))
    assert first >= days[252]
    # every covered session has every series
    for iso in (first, "2022-06-16", "2025-01-10", last):
        assert iso in md.sma_series(200) and iso in md.vix_rank_bounds(252) and iso in md.ema_seed(30, 100)


def test_next_market_day():
    assert md.next_market_day("2025-01-08") == "2025-01-10"     # 2025-01-09 closure
    assert md.next_market_day("2026-12-24") == "2026-12-28"     # Christmas, weekend
    assert md.next_market_day("2026-12-21") == "2026-12-22"
    assert md.next_market_day("2024-05-24") == "2024-05-28"     # Memorial Day


@pytest.mark.parametrize("n", [1, 2, 5, 8, 10, 20, 50, 100, 200])
def test_sma_series_matches_independent_mean(raw_daily, n):
    spx = raw_daily[0]
    got = md.sma_series(n)
    want = {}
    for i in range(n, len(spx) + 1):
        iso = spx[i][0] if i < len(spx) else md.next_market_day(spx[-1][0])
        want[iso] = sum(v for _, v in spx[i - n:i]) / n
    assert list(got) == list(want)
    for iso, v in want.items():
        assert got[iso] == pytest.approx(float(v), abs=1e-9)


def test_sma_uses_market_days_not_platform_sessions():
    # 2022-06-21 follows a holiday (06-20) and a day the platform lacks (06-17):
    # its SMA(2) is the mean of the 06-16 and 06-17 closes.
    closes = dict(md.spx_closes())
    assert md.sma_series(2)["2022-06-21"] == pytest.approx((closes["2022-06-16"] + closes["2022-06-17"]) / 2)


@pytest.mark.parametrize("window", [2, 20, 252])
def test_vix_rank_bounds_match_independent_window(raw_daily, window):
    vix = raw_daily[1]
    got = md.vix_rank_bounds(window)
    for i in range(window, len(vix) + 1):
        iso = vix[i][0] if i < len(vix) else md.next_market_day(vix[-1][0])
        w = [v for _, v in vix[i - window:i]]
        assert got[iso] == (float(min(w)), float(max(w)))
    assert len(got) == len(vix) - window + 1


def test_vix_rank_bounds_known_values():
    lo, hi = md.vix_rank_bounds(252)["2022-06-16"]
    assert lo < 32.95 < hi and hi >= 36.45  # 2022-03-07 close inside the prior year
    assert all(hi > lo for lo, hi in md.vix_rank_bounds(252).values())


def _wilder_reference(closes, n):
    """Exact Wilder RSI(n) from ``[(iso, Fraction close)]``: ``{session: Fraction}`` (session = day after).

    Written from the definition, not the module: the first averages are the plain means of the first n
    gains / losses, then avg = (avg * (n - 1) + x) / n; RSI = 100 - 100 / (1 + gain / loss), 100 at loss 0.
    A session's RSI uses the closes up to and including the previous market day.
    """
    out = {}
    gains = [max(b - a, 0) for (_, a), (_, b) in zip(closes, closes[1:])]
    losses = [max(a - b, 0) for (_, a), (_, b) in zip(closes, closes[1:])]
    g = l = None
    for k in range(n, len(gains) + 1):           # changes gains[:k] are known: closes[:k + 1]
        if k == n:
            g, l = sum(gains[:n], Fraction(0)) / n, sum(losses[:n], Fraction(0)) / n
        else:
            g, l = (g * (n - 1) + gains[k - 1]) / n, (l * (n - 1) + losses[k - 1]) / n
        session = closes[k + 1][0] if k + 1 < len(closes) else md.next_market_day(closes[-1][0])
        out[session] = Fraction(100) if l == 0 else 100 - Fraction(100) / (1 + g / l)
    return out


@pytest.mark.parametrize("n", [2, 5, 14, 30, 50])
def test_rsi_series_matches_an_exact_wilder_reference(raw_daily, n):
    """Every session's RSI (every covered market day, every platform session among them) to 1e-9."""
    want = _wilder_reference(raw_daily[0], n)
    got = md.rsi_series(n)
    assert list(got) == list(want)
    first, last = md.coverage()
    covered = [iso for iso in want if first <= iso <= last]
    assert covered[0] == first and covered[-1] == last and "2022-06-16" in covered
    for iso, v in want.items():
        assert got[iso] == pytest.approx(float(v), abs=1e-9), iso
    # every covered value is strictly inside 0 .. 100 (the averages keep every earlier rise and fall)
    assert all(0 < got[iso] < 100 for iso in covered)


def test_rsi_uses_completed_closes_up_to_the_previous_market_day(raw_daily):
    """No lookahead: a session's RSI is what the closes before it give, whatever its own close is."""
    spx = raw_daily[0]
    days = [d for d, _ in spx]
    # 2022-06-21 follows the 06-20 holiday and 06-17, a day the platform lacks: market days, not sessions
    for n, iso in ((2, "2025-03-05"), (14, "2022-06-21"), (50, "2024-08-05")):
        i = days.index(iso)
        known = _wilder_reference(spx[:i], n)          # the closes up to the previous market day only
        assert max(known) == iso
        assert md.rsi_series(n)[iso] == pytest.approx(float(known[iso]), abs=1e-9)
    assert md.rsi_series(2)["2022-06-21"] != md.rsi_series(2)["2022-06-17"]
    # the first RSI(n) session is the one after n changes (n + 1 closes)
    assert min(md.rsi_series(2)) == days[3] and min(md.rsi_series(50)) == days[51]


def test_rsi_warm_up_from_the_first_close_is_converged_on_every_platform_session(raw_daily):
    """Starting Wilder's averages half a year later moves RSI(50) by under 0.001 on platform sessions."""
    spx = raw_daily[0]
    start = [d for d, _ in spx].index("2020-07-01")
    for n, bound in ((14, 1e-9), (30, 1e-6), (50, 1e-3)):
        late = _wilder_reference(spx[start:], n)
        full = md.rsi_series(n)
        diff = max(abs(full[iso] - float(v)) for iso, v in late.items() if iso >= "2022-06-16")
        assert diff < bound, (n, diff)


def test_weekday_values_give_a_holiday_the_next_market_days_value():
    first, last = md.coverage()
    r = md.rsi_series(14)
    w = md.weekday_values(r, first, last)
    assert list(w) == _weekdays(first, last)
    assert w["2022-07-04"] == r["2022-07-05"]              # Independence Day reads the same closes
    assert w["2025-01-09"] == r["2025-01-10"]              # the 2025-01-09 closure
    assert w["2026-12-21"] == r["2026-12-21"] and w[last] == r[last]
    with pytest.raises(md.MarketDataError, match="2026-12-23"):
        md.weekday_values(r, "2026-12-21", "2026-12-23")    # a market day with no value
    with pytest.raises(md.MarketDataError, match="market day 2025-03-04 has no value"):
        md.weekday_values({k: v for k, v in r.items() if k != "2025-03-04"}, "2025-03-03", "2025-03-05")


def test_series_argument_checks():
    for bad in (0, -1, 1.5, True, 10 ** 6):
        with pytest.raises(md.MarketDataError):
            md.sma_series(bad)
    with pytest.raises(md.MarketDataError, match="no bundled seed"):
        md.ema_seed(10.0, 40)
    for bad in (1, 0, "252", 10 ** 6):
        with pytest.raises(md.MarketDataError):
            md.vix_rank_bounds(bad)
    for bad in (0, -1, 2.5, True, "14", len(md.market_days())):
        with pytest.raises(md.MarketDataError):
            md.rsi_series(bad)
    with pytest.raises(md.MarketDataError, match="no bundled seed"):
        md.ema_seed(12, 40)
    with pytest.raises(md.MarketDataError, match="no bundled seed"):
        md.ema_seed(10, 105)


# ---------------------------------------------------------------------------
# EMA seeds
# ---------------------------------------------------------------------------

def test_seed_file_shape(raw_seeds):
    assert list(raw_seeds[0]) == ["date", "tier", "bars"] + [f"ema{n}" for n in PERIODS]
    days = md.market_days()
    dates = [r["date"] for r in raw_seeds]
    assert dates == [d for d in days if dates[0] <= d <= days[-1]], "one row per market day, no gaps"
    assert dates[-1] == days[-1]
    closes = dict(md.spx_closes())
    for r in raw_seeds:
        assert r["tier"] in md.SEED_TIERS and r["bars"] in md.SEED_BARS
        for n in PERIODS:
            v = float(r[f"ema{n}"])
            assert abs(v / closes[r["date"]] - 1) < 0.05, (r["date"], n)


def test_ema_seed_is_previous_rows_values(raw_seeds):
    for fast, slow in ((10, 40), (30, 100), (25, 55)):
        got = md.ema_seed(fast, slow)
        assert len(got) == len(raw_seeds)
        for r in raw_seeds:
            nxt = md.next_market_day(r["date"])
            assert got[nxt] == (float(r[f"ema{fast}"]), float(r[f"ema{slow}"]), r["tier"])


def test_tiers_follow_the_rule(raw_seeds, mr):
    # an independent statement of the tier rule: hourly rows carry their own source;
    # a 5-minute row is exact once it ends 4 consecutive 5-minute days, else it
    # inherits the tier of the last hourly row before it.
    run, last_hourly = 0, "duka_60m"
    for r in raw_seeds:
        if r["bars"] == "5m":
            run += 1
            assert r["tier"] == ("exact_5m" if run >= 4 else last_hourly), r["date"]
        else:
            run, last_hourly = 0, r["bars"]
            assert r["tier"] == r["bars"], r["date"]
    tiers = {iso: t for iso, (_, _, t) in md.ema_seed(10, 40).items()}
    assert tiers["2024-01-25"] == "duka_60m" and tiers["2024-01-26"] == "yahoo_60m"
    assert tiers["2026-04-20"] == "yahoo_60m" and tiers["2026-04-21"] == "exact_5m"
    assert all(t == "exact_5m" for iso, t in tiers.items() if iso >= "2026-04-21")
    assert all(t == "duka_60m" for iso, t in tiers.items() if iso < "2024-01-26")
    assert set(md.TIER_FIDELITY) == set(md.SEED_TIERS)


def test_exact_seeds_recompute_from_real_bars(raw_seeds):
    """Exact rows: the EMA recurrence over the real 5-minute closes (last bar = official
    close), continued from the previous row, gives the row (independent arithmetic)."""
    if not TRUTH_5M.is_file():
        pytest.skip("research 5-minute bars not on this machine")
    bars = {}
    with open(TRUTH_5M, newline="") as fh:
        for r in csv.DictReader(fh):
            bars.setdefault(r["date"], []).append(float(r["close"]))
    closes = dict(md.spx_closes())
    rows = {r["date"]: r for r in raw_seeds}
    order = [r["date"] for r in raw_seeds]
    checked = 0
    for prev, iso in zip(order, order[1:]):
        if rows[iso]["bars"] != "5m" or iso not in bars:
            continue
        xs = bars[iso][:]
        xs[-1] = closes[iso]
        for n in PERIODS:
            e = float(rows[prev][f"ema{n}"])
            a = 2 / (n + 1)
            for x in xs:
                e += a * (x - e)
            assert e == pytest.approx(float(rows[iso][f"ema{n}"]), abs=2e-4), (iso, n)
        checked += 1
    assert checked >= 170


# ---------------------------------------------------------------------------
# Encoders: Python round trip, Starlark decoders, caps
# ---------------------------------------------------------------------------

def test_day_number_and_slot_match_starlark():
    days = _all_days("2019-12-30", "2027-12-31")
    program = _program()
    got = _starlark(program, "[[_day_number(d), _md_slot(d)] for d in %s]" % json.dumps(days))
    for iso, (dn, slot) in zip(days, got):
        assert dn == md.day_number(iso)
        if date.fromisoformat(iso).weekday() < 5:
            assert slot == md.weekday_slot(iso)
        else:
            assert slot == -1
    assert md.weekday_slot("2019-12-30") == 0 and md.weekday_slot("2020-01-06") == 5


def test_day_number_source_matches_the_event_bitmap_helper():
    src = (ROOT / "backend" / "starlark_gen.py").read_text(encoding="utf-8")
    start = src.find("def _day_number(iso):")
    if start < 0:  # the generator emits market_data's copy
        assert "STARLARK_DAY_NUMBER" in src
        return
    end = src.index("+ d", start) + 3
    assert src[start:end] == md.STARLARK_DAY_NUMBER


def test_spx_close_stream_round_trip_every_date():
    closes = dict(md.spx_closes())
    days = md.market_days()
    st = md.encode_fixed(closes, label="SPX close")
    assert st.first == days[0] and st.last == days[-1]
    assert len(st.text) == 3 * len(_weekdays(days[0], days[-1]))
    every = _all_days("2019-12-28", "2027-01-08")
    for iso in every:
        assert st.value_at(iso) == closes.get(iso)
    got = _starlark(_program(st.starlark("_SPX")),
                    "[_md_fixed(_SPX, _SPX_START, _md_slot(d), 3, %d) for d in %s]"
                    % (md.SPX_OFFSET_CENTS, json.dumps(every)))
    for iso, v in zip(every, got):
        want = closes.get(iso)
        assert v == (None if want is None else round(want * 100)), iso


@pytest.mark.parametrize("n", [2, 5, 8, 10, 20, 50, 200])
def test_starlark_prior_sum_equals_python_sma(raw_daily, n):
    spx = raw_daily[0]
    first, last = md.coverage()
    sessions = [iso for iso in md.sma_series(n) if first <= iso <= last]
    lead = md.market_days()[md.market_days().index(sessions[0]) - n]
    st = md.encode_fixed(dict(md.spx_closes()), first=lead, last=spx[-1][0], label="SPX close")
    got = _starlark(_program(st.starlark("_SPX")),
                    "[_md_prior_sum(_SPX, _SPX_START, _md_slot(d), 3, %d, %d) for d in %s]"
                    % (md.SPX_OFFSET_CENTS, n, json.dumps(sessions)))
    cents = {d: int(v * 100) for d, v in spx}
    days = [d for d, _ in spx]
    for iso, tot in zip(sessions, got):
        i = days.index(iso) if iso in cents else len(days)
        assert tot == sum(cents[d] for d in days[i - n:i]), iso
        assert tot / (100.0 * n) == pytest.approx(md.sma_series(n)[iso], abs=1e-9)
    # one session too early for the stream, and a slot past its end + 1: no value
    too_early = md.market_days()[md.market_days().index(sessions[0]) - 1]
    tail = md.next_market_day(last)
    got = _starlark(_program(st.starlark("_SPX")),
                    "[_md_prior_sum(_SPX, _SPX_START, _md_slot(d), 3, %d, %d) for d in %s]"
                    % (md.SPX_OFFSET_CENTS, n, json.dumps([too_early, tail])))
    assert got == [None, None]


def test_vix_rank_run_streams_round_trip_every_date():
    first, last = md.coverage()
    bounds = {k: v for k, v in md.vix_rank_bounds(252).items() if first <= k <= last}
    lo = md.encode_runs({k: v[0] for k, v in bounds.items()}, label="VIX low")
    hi = md.encode_runs({k: v[1] for k, v in bounds.items()}, label="VIX high")
    assert lo.runs < 120 and hi.runs < 120
    every = _weekdays(first, last)
    prog = _program(lo.starlark("_VLO"), hi.starlark("_VHI"))
    got = _starlark(prog, "[[_md_run(_VLO, _VLO_START, _md_slot(d), 2, 2, 0), "
                          "_md_run(_VHI, _VHI_START, _md_slot(d), 2, 2, 0)] for d in %s]" % json.dumps(every))
    prev = None
    for iso, (a, b) in zip(every, got):
        want = bounds.get(iso, prev)   # a holiday continues the previous run
        assert (a, b) == (round(want[0] * 100), round(want[1] * 100)), iso
        assert (lo.value_at(iso), hi.value_at(iso)) == want
        prev = want
    before = md.market_days()[md.market_days().index(first) - 1]
    after = md.next_market_day(last)
    assert _starlark(prog, "[_md_run(_VLO, _VLO_START, _md_slot(d), 2, 2, 0) for d in %s]"
                     % json.dumps([before, after])) == [None, None]


@pytest.mark.parametrize("fast,slow", [(10, 40), (30, 100), (15, 65)])
def test_seed_streams_round_trip_every_session(fast, slow):
    seeds = md.ema_seed(fast, slow)
    first, last = md.coverage()
    f = md.encode_fixed({k: v[0] for k, v in seeds.items()}, first=first, last=last, label="EMA fast")
    s = md.encode_fixed({k: v[1] for k, v in seeds.items()}, first=first, last=last, label="EMA slow")
    t = md.encode_runs({k: md.TIER_CODES[v[2]] for k, v in seeds.items()}, first=first, last=last,
                       value_width=1, scale=1, label="seed tier")
    every = _weekdays(first, last)
    prog = _program(f.starlark("_EF"), s.starlark("_ES"), t.starlark("_ET"))
    got = _starlark(prog, "[[_md_fixed(_EF, _EF_START, _md_slot(d), 3, %d), "
                          "_md_fixed(_ES, _ES_START, _md_slot(d), 3, %d), "
                          "_MD_TIERS[_md_run(_ET, _ET_START, _md_slot(d), 1, 2, 0)]] for d in %s]"
                    % (md.SPX_OFFSET_CENTS, md.SPX_OFFSET_CENTS, json.dumps(every)))
    for iso, (a, b, tier) in zip(every, got):
        if iso in seeds:
            assert (a, b) == (round(seeds[iso][0] * 100), round(seeds[iso][1] * 100)), iso
            assert tier == seeds[iso][2]
            assert abs(a / 100 - seeds[iso][0]) <= 0.005 + 1e-9   # half a cent
        else:
            assert (a, b) == (None, None), iso


def test_encoding_is_deterministic():
    closes = dict(md.spx_closes())
    assert md.encode_fixed(closes) == md.encode_fixed(dict(reversed(list(closes.items()))))
    b = md.vix_rank_bounds(252)
    assert md.encode_runs({k: v[0] for k, v in b.items()}) == md.encode_runs({k: v[0] for k, v in b.items()})


def test_fixed_caps_raise_clearly():
    lo, hi = md.fixed_capacity(3, md.SPX_OFFSET_CENTS)
    assert (lo, hi) == (2000.00, 9535.69)
    ok = md.encode_fixed({"2026-12-21": 9535.69, "2026-12-22": 2000.00})
    assert ok.value_at("2026-12-21") == 9535.69 and ok.value_at("2026-12-22") == 2000.00
    with pytest.raises(md.MarketDataEncodingError, match=r"2026-12-21: 9535\.7 cannot be encoded.*2000\.00\.\.9535\.69"):
        md.encode_fixed({"2026-12-21": 9535.70}, label="SPX close")
    with pytest.raises(md.MarketDataEncodingError, match="1999.99 cannot be encoded"):
        md.encode_fixed({"2026-12-21": 1999.99})
    with pytest.raises(md.MarketDataEncodingError, match="not finite"):
        md.encode_fixed({"2026-12-21": float("nan")})
    with pytest.raises(md.MarketDataEncodingError, match="not a number"):
        md.encode_fixed({"2026-12-21": None})
    with pytest.raises(md.MarketDataEncodingError, match="market day 2026-12-17 has no value"):
        md.encode_fixed({"2026-12-16": 7000.0, "2026-12-18": 7000.0})
    with pytest.raises(md.MarketDataEncodingError, match="width"):
        md.encode_fixed({"2026-12-21": 7000.0}, width=0)
    wide = md.encode_fixed({"2026-12-21": 12345.67}, width=4)
    assert wide.value_at("2026-12-21") == 12345.67


def test_run_caps_raise_clearly():
    assert md.run_capacity(2, 0) == (0.0, 82.80)
    with pytest.raises(md.MarketDataEncodingError, match=r"82\.81 cannot be encoded.*0\.00\.\.82\.80"):
        md.encode_runs({"2026-12-21": 82.81}, label="VIX high")
    assert md.encode_runs({"2026-12-21": 82.80}).value_at("2026-12-21") == 82.80
    assert md.encode_runs({"2026-12-21": 82.81}, value_width=3).value_at("2026-12-21") == 82.81
    with pytest.raises(md.MarketDataEncodingError, match="cannot be encoded"):
        md.encode_runs({"2026-12-21": -0.01})
    with pytest.raises(md.MarketDataEncodingError, match="must be a weekday with a value"):
        md.encode_runs({"2026-12-21": 1.0}, first="2026-12-18")


def test_long_runs_split_and_decode():
    days = _weekdays("2024-01-01", "2024-12-31")
    st = md.encode_runs({d: 12.34 for d in days}, length_width=1)
    assert st.runs == -(-len(days) // 90)
    got = _starlark(_program(st.starlark("_R")), "[_md_run(_R, _R_START, _md_slot(d), 2, 1, 0) for d in %s]"
                    % json.dumps(days))
    assert got == [1234] * len(days)


def _rsi_bits(n=14, level=50.0):
    first, last = md.coverage()
    w = md.weekday_values(md.rsi_series(n), first, last)
    return md.encode_bits({k: v >= level for k, v in w.items()}, first=first, last=last, label="RSI"), w


@pytest.mark.parametrize("n,level", [(2, 50.0), (14, 30.0), (50, 66.0)])
def test_bit_stream_round_trip_every_date(n, level):
    """The Starlark decoder in starlark-pyo3 on every covered weekday (and the days around them)."""
    st, w = _rsi_bits(n, level)
    first, last = md.coverage()
    assert st.first == first and st.last == last and st.count == len(w) == len(_weekdays(first, last))
    assert len(st.text) == -(-st.count // md.BITS_PER_CHAR)
    every = _all_days("2022-05-02", "2027-01-08")
    got = _starlark(_program(st.starlark("_DRSI")),
                    "[_md_bit(_DRSI, _DRSI_START, _DRSI_N, _md_slot(d)) for d in %s]" % json.dumps(every))
    for iso, bit in zip(every, got):
        want = w.get(iso)
        assert bit == (None if want is None else int(want >= level)), iso
        assert st.value_at(iso) == (None if want is None else want >= level), iso
    assert sum(got[i] or 0 for i in range(len(got))) == sum(1 for v in w.values() if v >= level)


def test_bit_stream_needs_a_decision_on_every_weekday():
    assert md.encode_bits({"2026-12-21": True, "2026-12-22": False}).text == md.B91_ALPHABET[1]
    assert md.encode_bits({"2026-12-18": False, "2026-12-21": True}).count == 2     # the weekend has no slot
    with pytest.raises(md.MarketDataEncodingError, match="weekday 2026-12-17 has no decision"):
        md.encode_bits({"2026-12-16": True, "2026-12-18": True})
    with pytest.raises(md.MarketDataEncodingError, match="has no decision"):
        md.encode_bits({"2026-12-21": 1})
    with pytest.raises(md.MarketDataEncodingError, match="not a weekday"):
        md.encode_bits({"2026-12-20": True, "2026-12-21": True})
    six = md.encode_bits({d: True for d in _weekdays("2026-11-02", "2026-11-09")})
    assert six.count == 6 and six.text == md.B91_ALPHABET[63]       # 6 bits fill one character
    assert md.encode_bits({d: True for d in _weekdays("2026-11-02", "2026-11-10")}).text == (
        md.B91_ALPHABET[63] + md.B91_ALPHABET[1])


def test_encoded_text_needs_no_escaping():
    assert len(md.B91_ALPHABET) == 91 and len(set(md.B91_ALPHABET)) == 91
    assert '"' not in md.B91_ALPHABET and "\\" not in md.B91_ALPHABET
    assert all(0x23 <= ord(c) <= 0x7E for c in md.B91_ALPHABET)


def test_constants():
    assert md.BUNDLED_DATA_HEADER == ("# Bundled market data: SPX (c) S&P Dow Jones Indices, VIX (c) Cboe"
                                      " - private backtesting only.")
    assert not hasattr(md, "OPT_IN_MESSAGE")   # bundled data is always on (no opt-in setting)
    assert md.EMA_FAST_PERIODS == (10, 15, 20, 25, 30)
    assert md.EMA_SLOW_PERIODS == tuple(range(40, 101, 5))
    assert (md.RSI_MIN_PERIOD, md.RSI_MAX_PERIOD, md.BITS_PER_CHAR) == (2, 50, 6)


# ---------------------------------------------------------------------------
# The refresh mr (pure parts, and the offline rebuild / refresh)
# ---------------------------------------------------------------------------

def test_ohlc_path_and_interp(mr):
    up = mr.ohlc_path(100.0, 110.0, 95.0, 108.0, 12)   # close high in range: O->L->H->C
    assert len(up) == 12 and up[-1] == 108.0 and min(up) == pytest.approx(95.0, abs=2) and max(up) <= 110.0
    assert mr._interp_path([5.0, 5.0], 4) == [5.0] * 4
    assert mr._interp_path([0.0, 10.0], 5) == pytest.approx([2, 4, 6, 8, 10])


def _bar(iso, hhmm, o, h, lo, c):
    from datetime import datetime
    return (datetime.fromisoformat(f"{iso}T{hhmm}"), o, h, lo, c)


def test_yahoo_hourly_session(mr):
    iso = "2025-03-04"
    bars = [_bar(iso, f"{h:02d}:30", 100, 101, 99, 100.5) for h in range(9, 16)]
    out = mr.closes_from_yahoo_60m(bars, iso, 102.0)
    assert len(out) == 78 and out[-1] == 102.0
    assert mr.closes_from_yahoo_60m(bars[:-1], iso, 102.0) is None           # missing last hour
    assert mr.closes_from_yahoo_60m(bars + [_bar(iso, "16:00", 1, 1, 1, 1)], iso, 102.0) == out
    half = "2026-11-27"
    hb = [_bar(half, f"{h:02d}:30", 100, 101, 99, 100.5) for h in range(9, 12)] + [_bar(half, "13:00", 100, 101, 99, 100.2)]
    out = mr.closes_from_yahoo_60m(hb, half, 100.3)
    assert len(out) == 42 and out[-1] == 100.3


def test_duka_session(mr):
    iso = "2025-03-04"
    hours = {h: (100.0, 101.0, 99.0, 100.5) for h in range(0, 24)}
    out = mr.closes_from_duka(hours, iso, 99.5, 103.0)
    assert len(out) == 78 and out[-1] == 103.0
    del hours[12]
    assert mr.closes_from_duka(hours, iso, 99.5, 103.0) is None


def test_read_duka_hours(tmp_path, mr):
    recs = b"".join(struct.pack(">IIIIIf", sec, 5000000, 5001000, 4999000, 5002000, 1.0)
                    for sec in (0, 13 * 3600 + 86400 * 2))
    path = tmp_path / "c.bi5"
    path.write_bytes(lzma.compress(recs, format=lzma.FORMAT_ALONE))
    got = mr.read_duka_hours(path, 2025, 3)
    assert got["2025-02-28"][19] == (5000.0, 5002.0, 4999.0, 5001.0)   # 00:00 UTC = 19:00 EST
    assert got["2025-03-03"][8] == (5000.0, 5002.0, 4999.0, 5001.0)
    (tmp_path / "e.bi5").write_bytes(b"<html>404</html>")
    assert mr.read_duka_hours(tmp_path / "e.bi5", 2025, 3) == {}


def test_et_conversion(mr):
    from datetime import datetime, timezone
    assert mr.to_et(datetime(2026, 7, 1, 13, 30, tzinfo=timezone.utc).timestamp()).hour == 9
    assert mr.to_et(datetime(2026, 12, 1, 14, 30, tzinfo=timezone.utc).timestamp()).hour == 9


def test_tier_assignment(mr):
    kinds = ["duka_60m", "yahoo_60m", "5m", "5m", "5m", "5m", "5m", "yahoo_60m", "5m"]
    assert mr.assign_tiers(kinds) == ["duka_60m", "yahoo_60m", "yahoo_60m", "yahoo_60m", "yahoo_60m",
                                          "exact_5m", "exact_5m", "yahoo_60m", "yahoo_60m"]
    assert mr.assign_tiers(["5m"], run=3, last_hourly="yahoo_60m") == ["exact_5m"]


def test_cross_check_and_calendar(mr):
    src = mr.DailySources(cboe_spx={"2026-12-18": 730133, "2026-12-19": 730133, "2026-12-21": 734916},
                              cboe_vix={}, fred_spx={"2026-12-18": 730135},
                              yahoo_spx={"2026-12-21": (0, 0, 0, 7349.16)})
    assert mr.market_calendar(src, "2026-12-01", "2026-12-31") == ["2026-12-18", "2026-12-21"]
    assert mr.cross_check(["2026-12-18"], src.cboe_spx, {"fred": src.fred_spx}) == [
        ("2026-12-18", 730133, {"fred": 730135})]


#: Last market day of the research downloads (RAW): the bundle as first built.
SNAPSHOT_LAST = "2026-12-21"


def _bundled_through(name, last=SNAPSHOT_LAST):
    """A bundled file's text cut after ``last``: a later refresh only appends, so this part never changes."""
    lines = (DATA / name).read_text(encoding="ascii").splitlines(keepends=True)
    return "".join([lines[0]] + [ln for ln in lines[1:] if ln[:10] <= last])


def test_rebuild_reproduces_bundled_files(mr):
    if not (RAW / "cboe").is_dir():
        pytest.skip("research downloads not on this machine")
    texts, summary = mr.rebuild(RAW, SNAPSHOT_LAST)
    for name, text in texts.items():
        assert _bundled_through(name) == text, name
    assert summary["mismatches"]["spx"][-1][0] == "2021-08-11"   # nothing in the platform range


def _truncated_bundle(tmp_path, cut):
    for name in ("spx_daily.csv", "vix_daily.csv", "spx_ema_seeds.csv"):
        (tmp_path / name).write_text(_bundled_through(name, cut), encoding="ascii", newline="")


def _local_downloader(overrides=None):
    """A Downloader stand-in that serves the research downloads (no network)."""
    def latest(pattern):
        return Path(sorted(RAW.glob(pattern))[-1])

    files = {
        "cboe_spx": latest("cboe/SPX_History_*/SPX_History.csv"),
        "cboe_vix": latest("cboe/VIX_History_*/VIX_History.csv"),
        "fred_spx": latest("fred/SP500_*/SP500.csv"), "fred_vix": latest("fred/VIXCLS_*/VIXCLS.csv"),
        "yahoo_spx": latest("yahoo/GSPC_2*/GSPC.json"), "yahoo_vix": latest("yahoo/VIX_2*/VIX.json"),
        "yahoo_5m": latest("yahoo_intraday/GSPC_5m_60d_*/*.json"),
        "yahoo_60m": latest("yahoo_intraday/GSPC_60m_730d_*/*.json"),
    }
    files.update(overrides or {})

    class Fake:
        def __init__(self, root):
            self.log = []

        def get(self, name, url, ext, retries=3):
            assert url.startswith("https://")
            self.log.append({"name": name, "url": url, "status": 200, "bytes": 0, "sha256": ""})
            if name.startswith("cnbc_5m_"):
                hits = sorted(RAW.glob("cnbc_series/SPX_5M_%s_2*/*.json" % name[8:].replace("-", "")))
                return Path(hits[-1]) if hits else None
            return files.get(name)

        def close(self):
            pass

    return Fake


def test_refresh_extends_from_local_downloads(tmp_path, mr):
    """A refresh from a truncated bundle, fed the research downloads, appends the same rows."""
    if not (RAW / "cboe").is_dir():
        pytest.skip("research downloads not on this machine")
    _truncated_bundle(tmp_path, "2026-12-14")
    texts, summary = mr.refresh(tmp_path / "raw", data_dir=tmp_path, today="2026-12-22",
                                    downloader=_local_downloader())
    assert summary["new_sessions"] == ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"]
    assert summary["stopped_at"] is None
    assert summary["revised_existing_rows"] == {"spx": [], "vix": []}
    assert texts["spx_daily.csv"] == _bundled_through("spx_daily.csv")
    assert texts["vix_daily.csv"] == _bundled_through("vix_daily.csv")
    new = list(csv.DictReader(texts["spx_ema_seeds.csv"].splitlines()))
    old = {r["date"]: r for r in _csv("spx_ema_seeds.csv") if r["date"] <= SNAPSHOT_LAST}
    assert [r["date"] for r in new] == list(old)
    for r in new[-5:]:
        assert r["tier"] == old[r["date"]]["tier"] == "exact_5m"
        for n in PERIODS:
            assert float(r[f"ema{n}"]) == pytest.approx(float(old[r["date"]][f"ema{n}"]), abs=1e-3)


def test_refresh_stops_where_a_source_lags(tmp_path, mr):
    """Cboe's VIX file one day behind its SPX file: the refresh stops before that day."""
    if not (RAW / "cboe").is_dir():
        pytest.skip("research downloads not on this machine")
    _truncated_bundle(tmp_path, "2026-12-14")
    vix = sorted(RAW.glob("cboe/VIX_History_*/VIX_History.csv"))[-1].read_text(encoding="utf-8")
    lagging = tmp_path / "VIX_History.csv"
    lagging.write_text("".join(ln for ln in vix.splitlines(keepends=True) if not ln.startswith("12/21/2026")))
    texts, summary = mr.refresh(tmp_path / "raw", data_dir=tmp_path, today="2026-12-22",
                                    downloader=_local_downloader({"cboe_vix": lagging}))
    assert summary["new_sessions"][-1] == "2026-12-18" and summary["stopped_at"] == "2026-12-21"
    assert texts["spx_daily.csv"].splitlines()[-1].startswith("2026-12-18,")
    assert texts["spx_ema_seeds.csv"].splitlines()[-1].startswith("2026-12-18,")


@pytest.mark.parametrize("lack", ["confirmation", "cboe_spx"])
def test_refresh_stops_at_a_mid_range_gap(tmp_path, mr, monkeypatch, lack):
    """A market day in the middle of the new range that no source confirms (FRED and Yahoo lack it), or that
    Cboe has no SPX row for, stops the extension there: the later days are not appended past the gap."""
    if not (RAW / "cboe").is_dir():
        pytest.skip("research downloads not on this machine")
    gap = "2026-12-01"

    def without(fn):
        return lambda *a, **k: {d: v for d, v in fn(*a, **k).items() if d != gap}

    if lack == "confirmation":
        monkeypatch.setattr(mr, "read_fred", without(mr.read_fred))
        monkeypatch.setattr(mr, "read_yahoo_daily", without(mr.read_yahoo_daily))
    else:
        read_cboe = mr.read_cboe
        monkeypatch.setattr(mr, "read_cboe", lambda path, col: (
            without(read_cboe)(path, col) if col == "SPX" else read_cboe(path, col)))
    _truncated_bundle(tmp_path, "2026-11-20")
    texts, summary = mr.refresh(tmp_path / "raw", data_dir=tmp_path, today="2026-12-22",
                                    downloader=_local_downloader())
    assert summary["new_sessions"] == ["2026-11-23", "2026-11-24", "2026-11-25", "2026-11-27", "2026-11-30"]
    assert summary["stopped_at"] == gap
    assert summary["stopped_because"] == ("Cboe SPX close not confirmed by FRED or Yahoo" if lack == "confirmation"
                                          else "no Cboe SPX close")
    for name in ("spx_daily.csv", "vix_daily.csv", "spx_ema_seeds.csv"):
        assert texts[name] == _bundled_through(name, "2026-11-30"), name


def test_extension_days_follow_the_market_calendar(mr):
    src = mr.DailySources(cboe_spx={"2026-12-17": 1, "2026-12-18": 1, "2026-12-21": 1, "2026-12-25": 1},
                              cboe_vix={"2026-12-17": 1, "2026-12-21": 1},
                              fred_spx={"2026-12-17": 1, "2026-12-18": 1, "2026-12-21": 1})
    # 2026-12-18 has no VIX close: stop there, never append 2026-12-21 past it
    assert mr.extension_days(src, "2026-12-17", "2026-12-21") == (["2026-12-17"], "2026-12-18",
                                                                       "no Cboe VIX close")
    assert mr.extension_days(src, "2026-12-22", "2026-12-21") == ([], None, None)
    # a confirmed close on a day the holiday list calls closed: refuse
    src.fred_spx["2026-12-25"] = 1
    with pytest.raises(mr.RefreshError, match="holiday list"):
        mr.extension_days(src, "2026-12-24", "2026-12-28")
    with pytest.raises(mr.RefreshError, match="MARKET_HOLIDAYS"):
        mr.extension_days(src, "2027-12-30", "2028-01-03")
    with pytest.raises(mr.RefreshError, match=r"no confirmed Cboe SPX close on market day\(s\) \['2026-12-18'\]"):
        mr.check_calendar(["2026-12-17", "2026-12-21"], "2026-12-17", "2026-12-21")


def test_a_gap_in_the_bundled_calendar_is_refused(tmp_path, monkeypatch):
    """A bundle missing a market day mid-range fails to load (no silently shifted SMA / VIX windows)."""
    for name in ("spx_daily.csv", "vix_daily.csv", "spx_ema_seeds.csv"):
        text = (DATA / name).read_text(encoding="ascii")
        (tmp_path / name).write_text("".join(ln for ln in text.splitlines(keepends=True)
                                             if not ln.startswith("2026-12-01,")), encoding="ascii", newline="")
    monkeypatch.setattr(md, "DATA_DIR", tmp_path)
    md.clear_cache()
    try:
        with pytest.raises(md.MarketDataError, match="market day 2026-12-01 missing"):
            md.coverage()
        # the seeds alone with a gap
        for name in ("spx_daily.csv", "vix_daily.csv"):
            (tmp_path / name).write_text((DATA / name).read_text(encoding="ascii"), encoding="ascii", newline="")
        md.clear_cache()
        with pytest.raises(md.MarketDataError, match="market day 2026-12-01 has no seed row"):
            md.ema_seed(20, 40)
    finally:
        monkeypatch.undo()
        md.clear_cache()


def test_market_calendar_helpers():
    assert md.expected_market_days("2020-12-23", "2020-12-29") == ["2020-12-23", "2020-12-24", "2020-12-28",
                                                                   "2020-12-29"]
    assert md.is_market_day("2025-01-08") and not md.is_market_day("2025-01-09")
    assert not md.is_market_day("2021-04-02") and not md.is_market_day("2026-12-26")
    with pytest.raises(md.MarketDataError, match="no NYSE holiday calendar"):
        md.is_market_day("2019-12-31")
    with pytest.raises(md.MarketDataError, match="no NYSE holiday calendar"):
        md.expected_market_days("2027-12-30", "2028-01-04")


def test_cli_dry_run_writes_nothing(cli, capsys):
    if not (RAW / "cboe").is_dir():
        pytest.skip("research downloads not on this machine")
    before = {p.name: p.read_bytes() for p in DATA.glob("*.csv")}
    assert cli.main(["--rebuild-from", str(RAW), "--cutoff", "2026-12-21", "--dry-run"]) == 0
    assert {p.name: p.read_bytes() for p in DATA.glob("*.csv")} == before
    out = capsys.readouterr().out
    assert "would write spx_ema_seeds.csv" in out and "SPX cross-check" in out
    assert cli.main(["--rebuild-from", str(RAW / "missing")]) == 1
