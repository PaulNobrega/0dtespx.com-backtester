"""Refresh (append) or rebuild the bundled SPX / VIX market data.

Used by the app (:mod:`backend.market_data_service`: the Market data panel and
the startup refresh) and by the CLI ``scripts/refresh_market_data.py``. See
``docs/market_data.md`` for sources, terms, tiers and fidelity. A bundle is:

* ``spx_daily.csv`` / ``vix_daily.csv`` (``date,close``): Cboe SPX_History.csv and
  VIX_History.csv closes on NYSE market days from 2020-01-02. One source per
  series; FRED (SP500 / VIXCLS) and Yahoo (^GSPC / ^VIX) are cross-checks only.
* ``spx_ema_seeds.csv`` (``date,tier,bars,ema10..ema100``): the EMA (alpha
  2/(N+1)) of RTH 5-minute SPX closes after each market day's last bar,
  continued across sessions, for N in 10..30 and 40..100 step 5.

:func:`refresh` downloads every source into its own new directory inside the
directory it is given (the caller passes a fresh temporary directory) and
returns the extended file texts; it writes nothing itself. Downloads are only
parsed (csv / json / LZMA records), never executed. Requests use a generic
User-Agent and the OS trust store (a ``truststore.SSLContext`` for the
downloader's own client; TLS elsewhere in the process is left as it is), and
send no personal data. :class:`LocalSource` serves the downloads from files in a
directory instead (tests, offline). :func:`rebuild` rebuilds every file offline
from a raw research download tree.

Seeds for new sessions come from real 5-minute bars (Yahoo ^GSPC 5m, last 60
days; CNBC .SPX 5M as fallback and cross-check), else Yahoo 60-minute bars,
else Dukascopy hourly candles. One last-bar rule in every tier: the session's
last 5-minute bar closes at the official close (spx_daily.csv).
"""

from __future__ import annotations

import csv
import datetime as dt
import glob
import hashlib
import io
import json
import lzma
import struct
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import market_data as md
from .economic_calendar import MARKET_HOLIDAYS

DATA = md.DATA_DIR
FIRST_DAY = "2020-01-02"
#: The seed chain starts cold at the first bar of this day (first Dukascopy month)...
CHAIN_START = "2022-05-02"
#: ...and seed rows are written from the chain's 10th day: the cold start then
#: weighs (99/101)**(78*9) < 1e-6 in the slowest EMA (N=100).
CHAIN_WARMUP_DAYS = 9
#: A 5-minute row is ``exact_5m`` once it ends a run of this many consecutive
#: 5-minute days: the seed inherited from the hourly chain then weighs
#: (99/101)**(78*4) = 0.002 in the slowest EMA (below 0.01 bp for a 5 bp error).
EXACT_WARM_ROWS = 4
PERIODS = md.EMA_FAST_PERIODS + md.EMA_SLOW_PERIODS
SEED_HEADER = ["date", "tier", "bars"] + [f"ema{n}" for n in PERIODS]
BARS_5M, BARS_YAHOO, BARS_DUKA = "5m", "yahoo_60m", "duka_60m"
#: Dukascopy candles are shifted per day so the last RTH hour closes at the
#: official close ("close"), or used as quoted with only the last bar set to
#: the official close ("none"). Chosen by the fidelity study (docs/market_data.md).
DUKA_BASIS = "none"
TOLERANCE_CENTS = 1  # cross-check: report differences above 0.01

#: NYSE 1 pm early closes (day after Thanksgiving, July 3, Christmas Eve when
#: they are sessions); checked against the intraday bars wherever they exist.
HALF_DAYS = frozenset("""
    2022-11-25 2023-07-03 2023-11-24 2024-07-03 2024-11-29 2024-12-24
    2025-07-03 2025-11-28 2025-12-24 2026-11-27 2026-12-24 2027-11-26
""".split())

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) market-data-refresh/1.0"
CBOE_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/{name}_History.csv"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}&cosd={start}"
YAHOO_DAILY_URL = ("https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}"
                   "&period2={p2}&interval=1d&events=history")
YAHOO_INTRA_URL = ("https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC?range={range}"
                   "&interval={interval}&includePrePost=false")
CNBC_URL = ("https://ts-api.cnbc.com/harmony/app/bars/.SPX/5M/{start}000000/{end}000000"
            "/adjusted/EST5EDT.json")
DUKA_URL = "https://datafeed.dukascopy.com/datafeed/USA500IDXUSD/{y}/{m0:02d}/BID_candles_hour_1.bi5"


class RefreshError(RuntimeError):
    """A source is missing or malformed, or the data fails a check."""


class RefreshCancelled(RefreshError):
    """The refresh was asked to stop (app shutdown); nothing was written."""


# ---------------------------------------------------------------------------
# US/Eastern time by rule (no tz database needed): EDT from the second Sunday
# of March 02:00 to the first Sunday of November 02:00, else EST.
# ---------------------------------------------------------------------------

UTC = dt.timezone.utc


def _nth_sunday(year: int, month: int, n: int) -> dt.date:
    d = dt.date(year, month, 1)
    return d + dt.timedelta(days=(6 - d.weekday()) % 7 + 7 * (n - 1))


def et_offset_hours(utc_dt: dt.datetime) -> int:
    y = utc_dt.year
    start = dt.datetime.combine(_nth_sunday(y, 3, 2), dt.time(7, 0), UTC)
    end = dt.datetime.combine(_nth_sunday(y, 11, 1), dt.time(6, 0), UTC)
    return -4 if start <= utc_dt < end else -5


def to_et(ts: float) -> dt.datetime:
    """Unix seconds -> naive US/Eastern datetime."""
    u = dt.datetime.fromtimestamp(ts, UTC)
    return (u + dt.timedelta(hours=et_offset_hours(u))).replace(tzinfo=None)


def today_et() -> str:
    now = dt.datetime.now(UTC)
    return (now + dt.timedelta(hours=et_offset_hours(now))).date().isoformat()


#: A market day counts as completed from this US/Eastern time, when the
#: evening sources (Cboe history files, Yahoo / CNBC bars) have published it.
DAY_COMPLETE_ET = dt.time(18, 0)


def now_et(now: Optional[dt.datetime] = None) -> dt.datetime:
    """``now`` (aware, default: the current time) as a naive US/Eastern datetime."""
    u = (now or dt.datetime.now(UTC)).astimezone(UTC)
    return (u + dt.timedelta(hours=et_offset_hours(u))).replace(tzinfo=None)


def latest_completed_market_day(now: Optional[dt.datetime] = None) -> str:
    """The latest NYSE market day completed at ``now`` (aware; default: the current time).

    Today counts from :data:`DAY_COMPLETE_ET` (18:00 US/Eastern) when it is a
    market day; before that, and on weekends and holidays, it is the previous
    market day. Raises :class:`~backend.signals.market_data.MarketDataError`
    outside the holiday lists (``economic_calendar.HOLIDAYS_END``).
    """
    et = now_et(now)
    day = et.date()
    if not (et.time() >= DAY_COMPLETE_ET and md.is_market_day(day.isoformat())):
        day -= dt.timedelta(days=1)
        while not md.is_market_day(day.isoformat()):
            day -= dt.timedelta(days=1)
    return day.isoformat()


def days_behind(last_close: str, now: Optional[dt.datetime] = None) -> int:
    """Market days after ``last_close`` up to and including :func:`latest_completed_market_day`.

    0 when the data is current. Raises
    :class:`~backend.signals.market_data.MarketDataError` outside the holiday lists.
    """
    latest = latest_completed_market_day(now)
    if latest <= last_close:
        return 0
    first = (dt.date.fromisoformat(last_close) + dt.timedelta(days=1)).isoformat()
    return len(md.expected_market_days(first, latest))


# ---------------------------------------------------------------------------
# Parsers (text / records only)
# ---------------------------------------------------------------------------

Bar = tuple  # (et datetime, open, high, low, close)


def _cents(text: str) -> int:
    return int(round(float(text) * 100))


def _mdy(text: str) -> str:
    m, d, y = text.strip().split("/")
    return dt.date(int(y), int(m), int(d)).isoformat()


def _csv_rows(path: Path) -> list[dict]:
    text = Path(path).read_text(encoding="utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def read_cboe(path: Path, column: str) -> dict[str, int]:
    """Cboe ``*_History.csv`` -> ``{iso: cents}`` of ``column`` (SPX or CLOSE)."""
    rows = _csv_rows(path)
    if not rows or "DATE" not in rows[0] or column not in rows[0]:
        raise RefreshError(f"{path}: not a Cboe history file with DATE,{column}")
    return {_mdy(r["DATE"]): _cents(r[column]) for r in rows if r[column].strip()}


def read_fred(path: Path) -> dict[str, int]:
    """FRED ``fredgraph.csv`` -> ``{iso: cents}`` (blank / '.' holidays skipped)."""
    rows = _csv_rows(path)
    if not rows:
        raise RefreshError(f"{path}: empty FRED file")
    date_col, value_col = list(rows[0].keys())[:2]
    out = {}
    for r in rows:
        v = (r[value_col] or "").strip()
        if v and v != ".":
            out[dt.date.fromisoformat(r[date_col].strip()).isoformat()] = _cents(v)
    return out


def read_yahoo(path: Path) -> list[Bar]:
    """Yahoo chart JSON -> bars ``(et, o, h, l, c)`` with a close."""
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    try:
        r = d["chart"]["result"][0]
        q = r["indicators"]["quote"][0]
        ts = r.get("timestamp") or []
    except (KeyError, IndexError, TypeError) as exc:
        raise RefreshError(f"{path}: not a Yahoo chart result") from exc
    out = []
    for i, t in enumerate(ts):
        c = q["close"][i]
        if c is None:
            continue
        o, h, lo = q["open"][i], q["high"][i], q["low"][i]
        out.append((to_et(t), float(o), float(h), float(lo), float(c)))
    return out


def read_yahoo_daily(path: Path) -> dict[str, tuple[float, float, float, float]]:
    """Yahoo daily chart -> ``{iso: (o, h, l, c)}`` keyed by the exchange date."""
    out = {}
    for t, o, h, lo, c in read_yahoo(path):
        out[t.date().isoformat()] = (o, h, lo, c)
    return out


def read_cnbc(path: Path) -> list[Bar]:
    """CNBC harmony bars JSON (EST5EDT wall time) -> bars; error bodies give []."""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError:
        return []
    out = []
    for b in ((d.get("barData") or {}).get("priceBars") or []) if isinstance(d, dict) else []:
        t = dt.datetime.strptime(b["tradeTime"], "%Y%m%d%H%M%S")
        out.append((t, float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"])))
    return out


def read_duka_hours(path: Path, year: int, month: int) -> dict[str, dict[int, tuple]]:
    """Dukascopy monthly hourly BID candles -> ``{iso: {et_hour: (o, h, l, c)}}``.

    24-byte big-endian records: uint32 seconds from the month start (UTC),
    uint32 open, close, low, high (price x 1000), float32 volume.
    """
    raw = Path(path).read_bytes()
    if not raw or raw[:1] != b"\x5d":  # not an LZMA-alone stream (error page / not published)
        return {}
    data = lzma.decompress(raw, format=lzma.FORMAT_ALONE)
    base = dt.datetime(year, month, 1, tzinfo=UTC)
    out: dict[str, dict[int, tuple]] = {}
    for i in range(len(data) // 24):
        sec, o, c, lo, hi, _v = struct.unpack_from(">IIIIIf", data, 24 * i)
        u = base + dt.timedelta(seconds=sec)
        et = (u + dt.timedelta(hours=et_offset_hours(u))).replace(tzinfo=None)
        out.setdefault(et.date().isoformat(), {})[et.hour] = (o / 1000, hi / 1000, lo / 1000, c / 1000)
    return out


# ---------------------------------------------------------------------------
# Daily closes: calendar and cross-checks
# ---------------------------------------------------------------------------

@dataclass
class DailySources:
    cboe_spx: dict[str, int]
    cboe_vix: dict[str, int]
    fred_spx: dict[str, int] = field(default_factory=dict)
    fred_vix: dict[str, int] = field(default_factory=dict)
    yahoo_spx: dict[str, tuple] = field(default_factory=dict)
    yahoo_vix: dict[str, tuple] = field(default_factory=dict)


def market_calendar(src: DailySources, first: str, last: str) -> list[str]:
    """Cboe SPX weekday rows confirmed by FRED or Yahoo, minus known NYSE holidays."""
    out = []
    for iso in sorted(src.cboe_spx):
        if not first <= iso <= last:
            continue
        if dt.date.fromisoformat(iso).weekday() > 4 or iso in MARKET_HOLIDAYS \
                or iso in md.EARLY_MARKET_HOLIDAYS:
            continue
        if iso in src.fred_spx or iso in src.yahoo_spx:
            out.append(iso)
    return out


def _expected_days(first: str, last: str) -> list[str]:
    """The NYSE market days first..last by the holiday lists (RefreshError past their end)."""
    if first > last:
        return []
    try:
        return md.expected_market_days(first, last)
    except md.MarketDataError as exc:
        raise RefreshError(f"{exc}: extend economic_calendar.MARKET_HOLIDAYS first") from None


def check_calendar(days: list[str], first: str, last: str) -> None:
    """Refuse a confirmed calendar that is not exactly the NYSE market days first..last."""
    expected = _expected_days(first, last)
    have = set(days)
    missing = [d for d in expected if d not in have]
    extra = sorted(have - set(expected))
    if missing or extra:
        raise RefreshError(
            "the confirmed Cboe calendar is not the NYSE market calendar: "
            + "; ".join(t for t in (
                f"no confirmed Cboe SPX close on market day(s) {missing[:5]}" if missing else "",
                f"closes on day(s) the holiday list calls closed {extra[:5]} (a holiday list error?)"
                if extra else "") if t))


def extension_days(src: DailySources, first: str, last: str) -> tuple[list[str], Optional[str], Optional[str]]:
    """``(days, stopped_at, reason)``: the market days first..last to append, in order.

    Every NYSE market day of the range is expected (the holiday lists, never the
    sources, say which days are market days). The extension takes them in
    order while each has a Cboe SPX close confirmed by FRED or Yahoo and a Cboe
    VIX close, and stops at the first that has not: a later day is never
    appended past a gap (that would shift every SMA / VIX window and the seed
    chain). A confirmed close on a day the holiday lists call closed is refused.
    """
    expected = _expected_days(first, last)
    have = set(market_calendar(src, first, last))
    extra = sorted(iso for iso in src.cboe_spx if first <= iso <= last and iso not in set(expected)
                   and dt.date.fromisoformat(iso).weekday() < 5 and (iso in src.fred_spx or iso in src.yahoo_spx))
    if extra:
        raise RefreshError(f"closes on day(s) the holiday list calls closed {extra[:5]} (a holiday list error?)")
    days: list[str] = []
    for iso in expected:
        if iso not in have:
            why = ("no Cboe SPX close" if iso not in src.cboe_spx
                   else "Cboe SPX close not confirmed by FRED or Yahoo")
            return days, iso, why
        if iso not in src.cboe_vix:
            return days, iso, "no Cboe VIX close"
        days.append(iso)
    return days, None, None


def cross_check(days: Iterable[str], primary: dict[str, int],
                others: dict[str, dict[str, int]]) -> list[tuple[str, int, dict[str, int]]]:
    """``(iso, primary cents, {source: cents})`` wherever a source differs by > 0.01."""
    bad = []
    for iso in days:
        diff = {name: v[iso] for name, v in others.items()
                if iso in v and abs(v[iso] - primary[iso]) > TOLERANCE_CENTS}
        if diff:
            bad.append((iso, primary[iso], diff))
    return bad


def _yahoo_close_cents(series: dict[str, tuple]) -> dict[str, int]:
    return {k: int(round(v[3] * 100)) for k, v in series.items()}


def daily_report(days: list[str], src: DailySources, *, present_only: bool = False) -> dict[str, list]:
    """FRED / Yahoo disagreements with Cboe on ``days`` per series.

    A day without a Cboe VIX close is an error (the rebuild needs every one),
    unless ``present_only``: then each series is compared on the days Cboe
    still lists (a refresh reports the others as revisions).
    """
    if present_only:
        spx_days = [d for d in days if d in src.cboe_spx]
        vix_days = [d for d in days if d in src.cboe_vix]
    else:
        missing_vix = [d for d in days if d not in src.cboe_vix]
        if missing_vix:
            raise RefreshError(f"Cboe VIX has no close on market days {missing_vix[:5]}...")
        spx_days = vix_days = days
    return {
        "spx": cross_check(spx_days, src.cboe_spx, {"fred": src.fred_spx,
                                                     "yahoo": _yahoo_close_cents(src.yahoo_spx)}),
        "vix": cross_check(vix_days, src.cboe_vix, {"fred": src.fred_vix,
                                                     "yahoo": _yahoo_close_cents(src.yahoo_vix)}),
    }


# ---------------------------------------------------------------------------
# 5-minute closes per session (one last-bar rule: the last bar = official close)
# ---------------------------------------------------------------------------

def n_bars(iso: str) -> int:
    return 42 if iso in HALF_DAYS else 78


def _interp_path(waypoints: list[float], m: int) -> list[float]:
    """Constant-speed path through ``waypoints``, sampled at m equal steps (start excluded)."""
    legs = [abs(b - a) for a, b in zip(waypoints, waypoints[1:])]
    total = sum(legs)
    if total <= 0:
        return [waypoints[-1]] * m
    cum = [0.0]
    for x in legs:
        cum.append(cum[-1] + x / total)
    out = []
    j = 0
    for k in range(1, m + 1):
        t = k / m
        while j < len(legs) - 1 and t > cum[j + 1]:
            j += 1
        span = cum[j + 1] - cum[j]
        f = 0.0 if span <= 0 else (t - cum[j]) / span
        out.append(waypoints[j] + f * (waypoints[j + 1] - waypoints[j]))
    out[-1] = waypoints[-1]
    return out


def ohlc_path(o: float, h: float, lo: float, c: float, m: int) -> list[float]:
    """O->L->H->C when the close sits in the upper half of the range, else O->H->L->C."""
    pos = 0.5 if h <= lo else (c - lo) / (h - lo)
    return _interp_path([o, lo, h, c] if pos >= 0.5 else [o, h, lo, c], m)


def rth_5m(bars: Iterable[Bar], iso: str) -> Optional[list[float]]:
    """The session's RTH 5-minute closes (bar starts 09:30 .. last), or None if incomplete."""
    want = n_bars(iso)
    last = dt.time(12, 55) if iso in HALF_DAYS else dt.time(15, 55)
    by_t = {}
    for t, _o, _h, _lo, c in bars:
        if t.date().isoformat() == iso and dt.time(9, 30) <= t.time() <= last and t.minute % 5 == 0:
            by_t[t] = c
    if len(by_t) != want:
        return None
    return [by_t[t] for t in sorted(by_t)]


def closes_from_5m(bars: Iterable[Bar], iso: str, official: float) -> Optional[list[float]]:
    out = rth_5m(bars, iso)
    if out is None:
        return None
    out[-1] = official
    return out


def closes_from_yahoo_60m(bars: Iterable[Bar], iso: str, official: float) -> Optional[list[float]]:
    """Hourly bars aligned to 09:30 -> 5-minute OHLC path; the last hour ends at the official close.

    The session needs every hourly bar 09:30 .. 15:30 (12:30 on a half day).
    Yahoo stamps a half day's last bar (12:30-13:00) 13:00; it is read as the
    12:30 bar. A 16:00 closing-print bar is ignored.
    """
    n = n_bars(iso)
    half = iso in HALF_DAYS
    by_start: dict[dt.time, Bar] = {}
    for b in bars:
        if b[0].date().isoformat() != iso:
            continue
        t = b[0].time()
        if half and t == dt.time(13, 0):
            t = dt.time(12, 30)
        if dt.time(9, 30) <= t < (dt.time(13, 0) if half else dt.time(16, 0)):
            if t in by_start:
                return None
            by_start[t] = b
    want = [dt.time(h, 30) for h in range(9, 13 if half else 16)]
    if sorted(by_start) != want:
        return None
    out: list[float] = []
    for j, t in enumerate(want):
        _, o, h, lo, c = by_start[t]
        if j + 1 == len(want):
            c = official
            h, lo = max(h, c), min(lo, c)
        out.extend(ohlc_path(o, h, lo, c, (12 if j + 1 < len(want) else n - 12 * j)))
    return out if len(out) == n else None


def closes_from_duka(hours: dict[int, tuple], iso: str, day_open: float,
                     official: float) -> Optional[list[float]]:
    """Dukascopy UTC-hour candles (ET 09:00, 10:00, ...) -> 5-minute OHLC path.

    09:30-10:00 is a line from the SPX open to the 09:00 candle's close; full
    hours 10:00.. follow each candle's OHLC path. With ``DUKA_BASIS == "close"``
    every candle is shifted by (official close - last RTH candle close).
    """
    n = n_bars(iso)
    last_h = 9 + (n - 6) // 12
    if not all(h in hours for h in range(9, last_h + 1)):
        return None
    basis = official - hours[last_h][3] if DUKA_BASIS == "close" else 0.0
    out = _interp_path([day_open, hours[9][3] + basis], 6)
    for hh in range(10, last_h + 1):
        o, h, lo, c = (x + basis for x in hours[hh])
        out.extend(ohlc_path(o, h, lo, c, 12))
    out[-1] = official
    return out if len(out) == n else None


@dataclass
class IntradaySources:
    bars_5m: dict[str, list[list[Bar]]] = field(default_factory=dict)  # iso -> [bars per source, best first]
    yahoo_60m: dict[str, list[Bar]] = field(default_factory=dict)
    duka: dict[str, dict[int, tuple]] = field(default_factory=dict)
    yahoo_daily: dict[str, tuple] = field(default_factory=dict)

    def add_5m(self, bars: Iterable[Bar], rank: int) -> None:
        per: dict[str, list[Bar]] = {}
        for b in bars:
            per.setdefault(b[0].date().isoformat(), []).append(b)
        for iso, day in per.items():
            slots = self.bars_5m.setdefault(iso, [[], []])
            slots[rank].extend(day)

    def add_duka(self, hours: dict[str, dict[int, tuple]]) -> None:
        # A month file holds UTC hours, so a month's last ET evening sits in the next file.
        for iso, by_hour in hours.items():
            self.duka.setdefault(iso, {}).update(by_hour)

    def add_60m(self, bars: Iterable[Bar]) -> None:
        for b in bars:
            self.yahoo_60m.setdefault(b[0].date().isoformat(), []).append(b)


def session_closes(src: IntradaySources, iso: str, official: float,
                   allow: tuple[str, ...] = (BARS_5M, BARS_YAHOO, BARS_DUKA)
                   ) -> Optional[tuple[str, list[float]]]:
    """``(bars_kind, closes)`` from the best source with a complete session."""
    if BARS_5M in allow:
        for bars in src.bars_5m.get(iso, []):
            out = closes_from_5m(bars, iso, official)
            if out is not None:
                return BARS_5M, out
    if BARS_YAHOO in allow and iso in src.yahoo_60m:
        out = closes_from_yahoo_60m(src.yahoo_60m[iso], iso, official)
        if out is not None:
            return BARS_YAHOO, out
    if BARS_DUKA in allow and iso in src.duka and iso in src.yahoo_daily:
        out = closes_from_duka(src.duka[iso], iso, src.yahoo_daily[iso][0], official)
        if out is not None:
            return BARS_DUKA, out
    return None


def _session_shape(times: list[dt.time], step_min: int) -> Optional[bool]:
    """True for a complete half-day grid, False for a complete full day, None otherwise."""
    rth = sorted({t for t in times if dt.time(9, 30) <= t < dt.time(16, 0) and t.minute % 5 == 0})
    full = 390 // step_min + (1 if 390 % step_min else 0)
    half = 210 // step_min + (1 if 210 % step_min else 0)
    if len(rth) == full:
        return False
    if len(rth) == half and rth[-1] < dt.time(13, 0):
        return True
    return None


def check_half_days(src: IntradaySources, days: Iterable[str]) -> list[str]:
    """Sessions whose complete intraday bars disagree with HALF_DAYS."""
    bad = []
    for iso in days:
        shapes = [_session_shape([b[0].time() for b in bars], 5) for bars in src.bars_5m.get(iso, [])]
        shapes.append(_session_shape([b[0].time() for b in src.yahoo_60m.get(iso, [])], 60))
        if any(s is not None and s != (iso in HALF_DAYS) for s in shapes):
            bad.append(iso)
    return bad


# ---------------------------------------------------------------------------
# EMA seed chain
# ---------------------------------------------------------------------------

@dataclass
class SeedRow:
    date: str
    tier: str
    bars: str
    ema: dict[int, float]


def chain(days: list[str], closes: dict[str, tuple[str, list[float]]],
          state: Optional[dict[int, float]] = None) -> list[tuple[str, str, dict[int, float]]]:
    """Continue the EMAs over each day's closes; ``(iso, bars, state after the last bar)``."""
    alpha = {n: 2.0 / (n + 1.0) for n in PERIODS}
    ema = dict(state) if state else None
    out = []
    for iso in days:
        kind, xs = closes[iso]
        if ema is None:
            ema = {n: xs[0] for n in PERIODS}
        for x in xs:
            for n in PERIODS:
                ema[n] += alpha[n] * (x - ema[n])
        out.append((iso, kind, dict(ema)))
    return out


def assign_tiers(kinds: Iterable[str], run: int = 0,
                 last_hourly: Optional[str] = None) -> list[str]:
    """Tier per row: hourly rows are their source; 5-minute rows are ``exact_5m``
    once they end EXACT_WARM_ROWS consecutive 5-minute days, else the tier of the
    hourly chain they inherit from."""
    out = []
    for kind in kinds:
        if kind == BARS_5M:
            run += 1
            out.append("exact_5m" if run >= EXACT_WARM_ROWS else (last_hourly or BARS_DUKA))
        else:
            run = 0
            last_hourly = kind
            out.append(kind)
    return out


def tail_state(rows: list[SeedRow]) -> tuple[int, Optional[str]]:
    """``(consecutive 5m rows at the end, last hourly tier)`` of existing rows."""
    run = 0
    for r in reversed(rows):
        if r.bars != BARS_5M:
            return run, r.bars
        run += 1
    return run, None


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def read_daily_csv(path: Path) -> dict[str, int]:
    return {r["date"]: _cents(r["close"]) for r in _csv_rows(path)}


def read_seed_csv(path: Path) -> list[SeedRow]:
    rows = []
    for r in _csv_rows(path):
        rows.append(SeedRow(r["date"], r["tier"], r["bars"], {n: float(r[f"ema{n}"]) for n in PERIODS}))
    return rows


def daily_text(days: list[str], cents: dict[str, int]) -> str:
    lines = ["date,close"] + [f"{d},{cents[d] // 100}.{cents[d] % 100:02d}" for d in days]
    return "\n".join(lines) + "\n"


def seed_text(rows: list[SeedRow]) -> str:
    lines = [",".join(SEED_HEADER)]
    for r in rows:
        lines.append(",".join([r.date, r.tier, r.bars] + [f"{r.ema[n]:.4f}" for n in PERIODS]))
    return "\n".join(lines) + "\n"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def write_outputs(texts: dict[str, str], data_dir: Optional[Path] = None) -> None:
    for name, text in texts.items():
        with open((data_dir or DATA) / name, "w", encoding="ascii", newline="\n") as fh:
            fh.write(text)


# ---------------------------------------------------------------------------
# Offline rebuild from a raw download tree
# ---------------------------------------------------------------------------

def _latest(root: Path, pattern: str) -> Path:
    hits = sorted(glob.glob(str(root / pattern)))
    if not hits:
        raise RefreshError(f"no file matches {root / pattern}")
    return Path(hits[-1])


def load_raw_tree(root: Path) -> tuple[DailySources, IntradaySources]:
    daily = DailySources(
        cboe_spx=read_cboe(_latest(root, "cboe/SPX_History_*/SPX_History.csv"), "SPX"),
        cboe_vix=read_cboe(_latest(root, "cboe/VIX_History_*/VIX_History.csv"), "CLOSE"),
        fred_spx=read_fred(_latest(root, "fred/SP500_*/SP500.csv")),
        fred_vix=read_fred(_latest(root, "fred/VIXCLS_*/VIXCLS.csv")),
        yahoo_spx=read_yahoo_daily(_latest(root, "yahoo/GSPC_2*/GSPC.json")),
        yahoo_vix=read_yahoo_daily(_latest(root, "yahoo/VIX_2*/VIX.json")),
    )
    intra = IntradaySources(yahoo_daily=daily.yahoo_spx)
    for f in sorted(glob.glob(str(root / "yahoo_intraday/GSPC_5m_60d_*/*.json"))):
        intra.add_5m(read_yahoo(Path(f)), 0)
    cnbc = sorted(glob.glob(str(root / "cnbc_series/SPX_5M_*/*.json")))
    cnbc += sorted(glob.glob(str(root / "cnbc/SPX_5M_2026????_*/*.json")))
    for f in cnbc:
        intra.add_5m(read_cnbc(Path(f)), 1)
    intra.add_60m(read_yahoo(_latest(root, "yahoo_intraday/GSPC_60m_730d_*/*.json")))
    for f in sorted(glob.glob(str(root / "dukascopy_hour/USA500IDXUSD_??????_BIDh1_*/*.bi5"))):
        ym = Path(f).parent.name.split("_")[1]
        intra.add_duka(read_duka_hours(Path(f), int(ym[:4]), int(ym[4:])))
    return daily, intra


def build_seed_rows(days: list[str], spx: dict[str, int], intra: IntradaySources,
                    allow: tuple[str, ...] = (BARS_5M, BARS_YAHOO, BARS_DUKA),
                    warmup: int = CHAIN_WARMUP_DAYS) -> list[SeedRow]:
    """Seed rows from CHAIN_START (cold) through ``days[-1]``."""
    chain_days = [d for d in days if d >= CHAIN_START]
    closes = {}
    for iso in chain_days:
        got = session_closes(intra, iso, spx[iso] / 100, allow)
        if got is None:
            raise RefreshError(f"no complete intraday session for {iso}")
        closes[iso] = got
    states = chain(chain_days, closes)
    tiers = assign_tiers(k for _, k, _ in states)
    rows = [SeedRow(iso, tier, kind, ema) for (iso, kind, ema), tier in zip(states, tiers)]
    return rows[warmup:]


def rebuild(root: Path, cutoff: Optional[str]) -> tuple[dict[str, str], dict]:
    daily, intra = load_raw_tree(root)
    last = cutoff or max(daily.cboe_spx)
    days = market_calendar(daily, FIRST_DAY, last)
    check_calendar(days, FIRST_DAY, last)
    report = daily_report(days, daily)
    half = check_half_days(intra, [d for d in days if d >= CHAIN_START])
    if half:
        raise RefreshError(f"intraday bars disagree with HALF_DAYS on {half}")
    rows = build_seed_rows(days, daily.cboe_spx, intra)
    texts = {
        md.SPX_CSV: daily_text(days, daily.cboe_spx),
        md.VIX_CSV: daily_text(days, daily.cboe_vix),
        md.SEEDS_CSV: seed_text(rows),
    }
    summary = {"market_days": len(days), "first": days[0], "last": days[-1],
               "seed_rows": len(rows), "seed_first": rows[0].date, "seed_last": rows[-1].date,
               "tiers": _tier_counts(rows), "mismatches": report,
               "bars_cross_check": cross_check_5m(intra)}
    return texts, summary


def _tier_counts(rows: list[SeedRow]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in rows:
        t = out.setdefault(r.tier, {"rows": 0, "first": r.date, "last": r.date})
        t["rows"] += 1
        t["last"] = r.date
    return out


def cross_check_5m(intra: IntradaySources) -> dict:
    """Close differences between the two 5-minute sources where both are complete."""
    diffs = []
    for iso, (first, second) in sorted(intra.bars_5m.items()):
        if not first or not second:
            continue
        a, b = rth_5m(first, iso), rth_5m(second, iso)
        if a and b:
            diffs.extend(abs(x - y) for x, y in zip(a, b))
    if not diffs:
        return {"bars": 0}
    diffs.sort()
    return {"bars": len(diffs), "median_abs": diffs[len(diffs) // 2],
            "over_0.01": sum(1 for x in diffs if x > 0.01), "max_abs": diffs[-1]}


# ---------------------------------------------------------------------------
# Network refresh
# ---------------------------------------------------------------------------

class Downloader:
    """Each download goes to its own new directory under ``root``; bodies are saved, never run.

    ``cancel`` (a :class:`threading.Event`, optional) cuts the retry waits short;
    :func:`refresh` stops between downloads once it is set.
    """

    def __init__(self, root: Path):
        import ssl  # noqa: PLC0415 (only needed for a network refresh)

        import httpx  # noqa: PLC0415
        import truststore  # noqa: PLC0415

        self.root = root
        self.log: list[dict] = []
        self.cancel: Optional[threading.Event] = None
        # The OS trust store for this client only: in the app (a long-running server)
        # truststore.inject_into_ssl() would change TLS for every later client.
        self.client = httpx.Client(headers={"User-Agent": UA, "Accept": "*/*"}, follow_redirects=True,
                                   timeout=60.0, verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT))

    def get(self, name: str, url: str, ext: str, retries: int = 3) -> Optional[Path]:
        out_dir = self.root / name
        out_dir.mkdir(parents=True, exist_ok=False)
        path = out_dir / f"{name}.{ext}"
        status, body, err = None, b"", None
        for attempt in range(retries + 1):
            try:
                r = self.client.get(url)
                status, body, err = r.status_code, r.content, None
            except Exception as exc:  # network error: record and retry
                status, body, err = None, b"", repr(exc)
            if status is not None and status < 500 or attempt == retries:
                break
            if self.cancel is not None:
                if self.cancel.wait(2.0 * (attempt + 1)):
                    break
            else:
                time.sleep(2.0 * (attempt + 1))
        path.write_bytes(body)
        self.log.append({"name": name, "url": url, "status": status, "bytes": len(body),
                         "sha256": hashlib.sha256(body).hexdigest(), "error": err,
                         "retrieved_utc": dt.datetime.now(UTC).isoformat(timespec="seconds")})
        return path if status == 200 and body else None

    def close(self) -> None:
        self.client.close()


class LocalSource:
    """A :class:`Downloader` stand-in that serves files from a directory (tests, offline use).

    ``get(name, url, ext)`` copies ``<source>/<name>.<ext>`` into a new directory
    ``<root>/<name>`` as :class:`Downloader` saves a body; a missing or empty
    file is a failed download (``None``). The files are read when requested,
    so a test can change them between refreshes. A file
    ``<source>/_delay_seconds`` holding a number makes every download take that
    long (to watch a running refresh). Names: ``cboe_spx.csv``,
    ``cboe_vix.csv``, ``fred_spx.csv``, ``fred_vix.csv``, ``yahoo_spx.json``,
    ``yahoo_vix.json``, ``yahoo_5m.json``, ``yahoo_60m.json``,
    ``cnbc_5m_<YYYY-MM-DD>.json``, ``duka_<YYYY-MM>.bi5``.
    """

    DELAY_FILE = "_delay_seconds"

    def __init__(self, root: Path, source: Path):
        self.root = Path(root)
        self.source = Path(source)
        self.log: list[dict] = []
        self.cancel: Optional[threading.Event] = None

    @classmethod
    def factory(cls, source: Path) -> Callable[[Path], "LocalSource"]:
        """A ``downloader`` argument for :func:`refresh` that serves ``source``."""
        return lambda root: cls(root, source)

    def _delay(self) -> float:
        try:
            return max(0.0, min(600.0, float((self.source / self.DELAY_FILE).read_text(encoding="ascii"))))
        except (OSError, ValueError):
            return 0.0

    def get(self, name: str, url: str, ext: str, retries: int = 3) -> Optional[Path]:
        delay = self._delay()
        if delay:
            if self.cancel is not None:
                self.cancel.wait(delay)
            else:
                time.sleep(delay)
        out_dir = self.root / name
        out_dir.mkdir(parents=True, exist_ok=False)
        path = out_dir / f"{name}.{ext}"
        src = self.source / f"{name}.{ext}"
        body = src.read_bytes() if src.is_file() else b""
        path.write_bytes(body)
        self.log.append({"name": name, "url": url, "status": 200 if body else 404, "bytes": len(body),
                         "sha256": hashlib.sha256(body).hexdigest(), "error": None,
                         "retrieved_utc": dt.datetime.now(UTC).isoformat(timespec="seconds")})
        return path if body else None

    def close(self) -> None:
        pass


def _epoch(iso: str) -> int:
    return int(dt.datetime.combine(dt.date.fromisoformat(iso), dt.time(), UTC).timestamp())


def refresh(raw_root: Path, data_dir: Optional[Path] = None, today: Optional[str] = None,
            downloader: Optional[Callable[[Path], "Downloader"]] = None, *,
            through: Optional[str] = None, cancel: Optional[threading.Event] = None,
            on_stage: Optional[Callable[[str], None]] = None) -> tuple[dict[str, str], dict]:
    """Download the newest data and return the CSVs of ``data_dir`` extended (append only).

    The NYSE market days after the last bundled close up to and including
    ``through`` (default: :func:`latest_completed_market_day`; with ``today``
    given, the day before it) are added in order while each has a Cboe SPX
    close confirmed by FRED or Yahoo, a Cboe VIX close and a complete intraday
    session; the first one without stops the extension (``stopped_at`` /
    ``stopped_because``), so no later day is ever appended past a gap
    (:func:`extension_days`). The holiday lists say which days are market
    days. Existing rows are never rewritten: a Cboe revision is reported
    instead. Nothing is written: the caller writes the returned texts.
    ``cancel`` stops the refresh between downloads (:class:`RefreshCancelled`);
    ``on_stage`` is told ``"downloading"`` and then ``"building"``.
    """
    data_dir = data_dir or DATA
    spx_old = read_daily_csv(data_dir / md.SPX_CSV)
    vix_old = read_daily_csv(data_dir / md.VIX_CSV)
    seeds_old = read_seed_csv(data_dir / md.SEEDS_CSV)
    last = max(spx_old)
    if seeds_old[-1].date != last or sorted(spx_old) != sorted(vix_old):
        raise RefreshError("bundled closes and seeds are out of step; rebuild with --rebuild-from")
    start = (dt.date.fromisoformat(last) - dt.timedelta(days=45)).isoformat()
    if through is None:
        if today is not None:
            through = (dt.date.fromisoformat(today) - dt.timedelta(days=1)).isoformat()
        else:
            try:
                through = latest_completed_market_day()
            except md.MarketDataError as exc:
                raise RefreshError(f"{exc}: extend economic_calendar.MARKET_HOLIDAYS first") from None
    today = today or (dt.date.fromisoformat(through) + dt.timedelta(days=1)).isoformat()
    if on_stage:
        on_stage("downloading")
    dl = (downloader or Downloader)(raw_root)
    if cancel is not None and hasattr(dl, "cancel"):
        dl.cancel = cancel

    def fetch(name: str, url: str, ext: str) -> Optional[Path]:
        if cancel is not None and cancel.is_set():
            raise RefreshCancelled("the refresh was stopped")
        return dl.get(name, url, ext)

    try:
        need = {
            "cboe_spx": (CBOE_URL.format(name="SPX"), "csv"),
            "cboe_vix": (CBOE_URL.format(name="VIX"), "csv"),
            "fred_spx": (FRED_URL.format(series="SP500", start=start), "csv"),
            "fred_vix": (FRED_URL.format(series="VIXCLS", start=start), "csv"),
            "yahoo_spx": (YAHOO_DAILY_URL.format(sym="%5EGSPC", p1=_epoch(start), p2=_epoch(today) + 86400), "json"),
            "yahoo_vix": (YAHOO_DAILY_URL.format(sym="%5EVIX", p1=_epoch(start), p2=_epoch(today) + 86400), "json"),
            "yahoo_5m": (YAHOO_INTRA_URL.format(range="60d", interval="5m"), "json"),
            # 60-minute bars reach back 730 days (the research download), the tier after the 5-minute bars
            "yahoo_60m": (YAHOO_INTRA_URL.format(range="730d", interval="60m"), "json"),
        }
        got = {k: fetch(k, url, ext) for k, (url, ext) in need.items()}
        for k in ("cboe_spx", "cboe_vix"):
            if got[k] is None:
                raise RefreshError(f"download failed: {k} ({need[k][0]})")
        daily = DailySources(
            cboe_spx=read_cboe(got["cboe_spx"], "SPX"), cboe_vix=read_cboe(got["cboe_vix"], "CLOSE"),
            fred_spx=read_fred(got["fred_spx"]) if got["fred_spx"] else {},
            fred_vix=read_fred(got["fred_vix"]) if got["fred_vix"] else {},
            yahoo_spx=read_yahoo_daily(got["yahoo_spx"]) if got["yahoo_spx"] else {},
            yahoo_vix=read_yahoo_daily(got["yahoo_vix"]) if got["yahoo_vix"] else {},
        )
        recent = [d for d in sorted(spx_old) if d >= start]
        revised = {
            "spx": [(d, spx_old[d], daily.cboe_spx.get(d)) for d in recent if daily.cboe_spx.get(d) != spx_old[d]],
            "vix": [(d, vix_old[d], daily.cboe_vix.get(d)) for d in recent if daily.cboe_vix.get(d) != vix_old[d]],
        }
        # every market day after the last bundled close, in order; the first one a source
        # lacks (Cboe's VIX file can lag its SPX file) stops the extension
        new_days, stopped, why = extension_days(
            daily, (dt.date.fromisoformat(last) + dt.timedelta(days=1)).isoformat(), through)
        # an old row Cboe no longer lists is a revision (above), not a cross-check failure
        report = daily_report(recent + new_days, daily, present_only=True)
        intra = IntradaySources(yahoo_daily=daily.yahoo_spx)
        if got["yahoo_5m"]:
            intra.add_5m(read_yahoo(got["yahoo_5m"]), 0)
        if got["yahoo_60m"]:
            intra.add_60m(read_yahoo(got["yahoo_60m"]))
        for iso in new_days:
            nxt = (dt.date.fromisoformat(iso) + dt.timedelta(days=1)).strftime("%Y%m%d")
            p = fetch(f"cnbc_5m_{iso}", CNBC_URL.format(start=iso.replace("-", ""), end=nxt), "json")
            if p:
                intra.add_5m(read_cnbc(p), 1)
        missing = [d for d in new_days if session_closes(intra, d, daily.cboe_spx[d] / 100,
                                                         (BARS_5M, BARS_YAHOO)) is None]
        for ym in sorted({d[:7] for d in missing}):
            y, m = int(ym[:4]), int(ym[5:])
            p = fetch(f"duka_{ym}", DUKA_URL.format(y=y, m0=m - 1), "bi5")
            if p:
                intra.add_duka(read_duka_hours(p, y, m))
    finally:
        dl.close()
    if on_stage:
        on_stage("building")
    half = check_half_days(intra, new_days)
    if half:
        raise RefreshError(f"intraday bars disagree with HALF_DAYS on {half}")
    added, closes = [], {}
    for iso in new_days:
        got_closes = session_closes(intra, iso, daily.cboe_spx[iso] / 100)
        if got_closes is None:
            stopped, why = iso, "no complete intraday session (5-minute, Yahoo 60-minute or Dukascopy)"
            break
        closes[iso] = got_closes
        added.append(iso)
    run, last_hourly = tail_state(seeds_old)
    states = chain(added, closes, seeds_old[-1].ema)
    tiers = assign_tiers((k for _, k, _ in states), run, last_hourly)
    rows = seeds_old + [SeedRow(iso, t, k, e) for (iso, k, e), t in zip(states, tiers)]
    days = sorted(spx_old) + added
    spx = dict(spx_old, **{d: daily.cboe_spx[d] for d in added})
    vix = dict(vix_old, **{d: daily.cboe_vix[d] for d in added})
    texts = {md.SPX_CSV: daily_text(days, spx), md.VIX_CSV: daily_text(days, vix),
             md.SEEDS_CSV: seed_text(rows)}
    summary = {"previous_last": last, "through": through, "new_sessions": added, "stopped_at": stopped,
               "stopped_because": why, "new_tiers": dict(zip(added, tiers)), "revised_existing_rows": revised,
               "mismatches": report, "bars_cross_check": cross_check_5m(intra),
               "downloads": dl.log}
    return texts, summary
