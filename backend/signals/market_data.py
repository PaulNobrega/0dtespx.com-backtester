"""Bundled SPX / VIX daily closes and SPX 5-minute EMA seeds for generated code.

The platform keeps no daily history and ``ctx.state`` does not carry over
between sessions, so definitions that need prior market data (a daily SMA, a
VIX rank, warm 5-minute EMAs at the open) get that data *bundled* into the
generated Starlark. This module is the single source the generator reads.
It is pure Python, deterministic, and does no I/O at import: the bundle is
read on first use and cached.

The bundled raw index levels are for private backtesting only; see
``docs/market_data.md`` for sources, terms and the refresh procedure.

Shipped and runtime bundles
---------------------------
A *bundle* is the three files below. The **shipped** bundle in ``data/`` is
tracked in git and never written at runtime. The app refreshes the data into
a **runtime** directory (:func:`set_runtime_dir`): complete bundles under
``bundles/<name>/`` that are never modified once written, and a pointer file
``current.json`` naming the live one (:func:`publish_bundle` replaces it in
one ``os.replace``). The loader resolves the pointer once and reads one
directory, so a reader sees the old bundle or the new one, never a mix. It
uses the runtime bundle when it loads, passes every check and is at least as
new as the shipped one, else the shipped bundle (a newer shipped bundle after
an update wins over an older runtime one). :func:`clear_cache` forgets the
loaded bundle and everything derived from it.

Files (``backend/signals/data/``, one authoritative source per series)
-----------------------------------------------------------------------
``spx_daily.csv``  ``date,close``: Cboe ``SPX_History.csv`` closes, one row per
    NYSE market day from 2020-01-02 (cross-checked against FRED SP500 and Yahoo).
``vix_daily.csv``  ``date,close``: Cboe ``VIX_History.csv`` closes on the same
    market days (VIX prints on equity holidays are dropped; cross-checked
    against FRED VIXCLS and Yahoo).
``spx_ema_seeds.csv``  ``date,tier,bars,ema10..ema30,ema40..ema100``: per market day,
    the EMA of RTH 5-minute SPX closes after that day's last bar, alpha
    ``2/(N+1)``, continued across sessions. One last-bar rule in every tier: the
    last bar of the session (15:55-16:00, or 12:55-13:00 on a half day) closes at
    the official close from ``spx_daily.csv``. ``tier`` says which bars produced it
    (``exact_5m`` real 5-minute bars; ``yahoo_60m`` Yahoo 60-minute OHLC path;
    ``duka_60m`` Dukascopy hourly OHLC path).

Python API (used by the generator and validation)
-------------------------------------------------
* :func:`coverage` -> ``(first, last)`` sessions every series covers.
* :func:`active_bundle` -> the :class:`Bundle` in use; :func:`load_bundle`
  reads and checks one bundle directory (no caching).
* :func:`spx_closes`, :func:`vix_closes` -> ordered ``(iso, value)`` tuples.
* :func:`sma_series` -> ``{iso: mean of the N completed closes before iso}``.
* :func:`rsi_series` -> ``{iso: Wilder RSI(N) of the completed closes before iso}``.
* :func:`vix_rank_bounds` -> ``{iso: (low, high)}`` of the ``window`` closes before iso.
* :func:`ema_seed` -> ``{iso: (fast, slow, tier)}``: the EMAs at the *start* of
  session ``iso`` (after the previous market day's last bar).
* :func:`weekday_values` -> such a series on every weekday (a holiday reads the
  next market day's value: no close falls between them).
* Encoders :func:`encode_fixed` / :func:`encode_runs` / :func:`encode_bits` and
  the Starlark decoder sources ``STARLARK_*`` the generator emits next to the
  encoded strings.

Weekday slots
-------------
Every encoded stream is indexed by *weekday slot*: ``k = _day_number(iso) -
SLOT_BASE`` (``SLOT_BASE`` is a Monday), ``slot = k // 7 * 5 + k % 7``.
Weekends have no slot; a weekday that is not a market day carries the holiday
marker in a fixed-width stream and the previous run's value in a run-length
stream. ``_day_number`` is the same function the event-calendar bitmap uses
(:data:`STARLARK_DAY_NUMBER` is byte-identical to it), so a program that has
both emits it once.
"""

from __future__ import annotations

import csv
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Mapping, Optional

from .economic_calendar import HOLIDAYS_END, MARKET_HOLIDAYS

__all__ = [
    "BUNDLED_DATA_HEADER", "BUNDLE_FILES", "B91_ALPHABET", "BITS_PER_CHAR", "BitStream", "Bundle",
    "DATA_DIR", "EMA_FAST_PERIODS", "EMA_SLOW_PERIODS", "FixedStream", "MarketDataEncodingError",
    "MarketDataError", "RSI_MAX_PERIOD", "RSI_MIN_PERIOD", "RUNTIME_BUNDLES", "RUNTIME_POINTER",
    "RunStream", "SEED_TIERS", "SLOT_BASE", "SPX_OFFSET_CENTS", "STARLARK_B91", "STARLARK_BASE",
    "STARLARK_BIT", "STARLARK_DAY_NUMBER", "STARLARK_FIXED", "STARLARK_PRIOR_SUM", "STARLARK_RUN",
    "STARLARK_SLOT", "STARLARK_TIER_NAMES", "TIER_CODES", "TIER_FIDELITY", "active_bundle",
    "bundle_coverage", "clear_cache", "coverage", "day_number", "ema_seed", "encode_bits", "encode_fixed",
    "encode_runs", "expected_market_days", "fixed_capacity", "is_market_day", "load_bundle",
    "loaded_bundle", "market_days", "next_market_day", "plain_error", "publish_bundle", "rsi_series",
    "run_capacity", "runtime_bundle_dir", "runtime_dir", "runtime_note", "set_runtime_dir", "sma_series",
    "spx_closes", "vix_closes", "vix_rank_bounds", "weekday_slot", "weekday_values"
]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: The shipped bundle (tracked in git; read-only at runtime).
DATA_DIR = Path(__file__).with_name("data")
SPX_CSV = "spx_daily.csv"
VIX_CSV = "vix_daily.csv"
SEEDS_CSV = "spx_ema_seeds.csv"
#: The files of one bundle.
BUNDLE_FILES = (SPX_CSV, VIX_CSV, SEEDS_CSV)
#: Runtime directory layout: the pointer file naming the live bundle, and the
#: subdirectory holding the complete bundles (:func:`publish_bundle`).
RUNTIME_POINTER = "current.json"
RUNTIME_BUNDLES = "bundles"

#: Header line every generated program that embeds bundled data carries.
BUNDLED_DATA_HEADER = (
    "# Bundled market data: SPX (c) S&P Dow Jones Indices, VIX (c) Cboe"
    " - private backtesting only."
)

#: EMA periods (5-minute bars) with bundled seeds.
EMA_FAST_PERIODS = (10, 15, 20, 25, 30)
EMA_SLOW_PERIODS = tuple(range(40, 101, 5))

#: Daily RSI periods the generator accepts (DAILY_RSI_PERIOD). Wilder's averages
#: start at the first bundled close (2020-01-02); at the first platform session
#: (2022-06-16) the starting averages weigh (49/50)^568 = 1e-5 in RSI(50) and
#: far less in shorter periods (docs/market_data.md, "Daily RSI").
RSI_MIN_PERIOD = 2
RSI_MAX_PERIOD = 50

#: Seed tiers, best first. ``TIER_CODES`` is the integer the run-length tier
#: stream stores; ``STARLARK_TIER_NAMES`` maps it back in generated code.
SEED_TIERS = ("exact_5m", "yahoo_60m", "duka_60m")
TIER_CODES = {name: i for i, name in enumerate(SEED_TIERS)}
#: The ``bars`` column: which bars a seed row's day was built from.
SEED_BARS = ("5m", "yahoo_60m", "duka_60m")

#: Measured fidelity per seed tier (docs/market_data.md has the full tables).
#: For definition notes. Measured against the exact seeds (real SPX 5-minute
#: bars, sessions 2026-04-21 to 2026-12-21) under the decided semantics (fresh
#: crossover, either direction). These are GRID AVERAGES (every fast / slow
#: pair, threshold 0.01-0.10 %, window start 09:45-11:00, a session where
#: neither seed set enters counting as a match); one definition's own figures
#: are in data/validation/seed_tier_fidelity.json -> "definitions".
TIER_FIDELITY = {
    "exact_5m": "exact_5m (sessions from 2026-04-21): seeds from real SPX 5-minute bars "
                "(Yahoo / CNBC); the reference the other tiers are measured against, exact up "
                "to how the platform builds its own 5-minute bars.",
    "yahoo_60m": "yahoo_60m (sessions 2024-01-26 to 2026-04-20): seeds from Yahoo ^GSPC "
                 "60-minute OHLC paths; measured over 170 sessions: same entry bar 88.7%, "
                 "within 5 min 96.4% (a grid average over every fast / slow pair, threshold "
                 "0.01-0.10% and window start 09:45-11:00, a session where neither enters "
                 "counting as a match; 70.1% / 91.9% of the cases where the exact seeds enter), "
                 "against the exact seeds of 2026-04-21 to 2026-12-21; seed error median "
                 "1.1 bp fast / 0.9 bp slow.",
    "duka_60m": "duka_60m (sessions before 2024-01-26, and 2026-02-02 / 2026-02-03): seeds "
                "from Dukascopy USA500 hourly OHLC paths; measured over 156 sessions: same "
                "entry bar 85.6%, within 5 min 95.1% (the same grid average; 62.6% / 89.5% of "
                "the cases where the exact seeds enter), against the exact seeds of 2026-04-21 "
                "to 2026-12-01; seed error median 2.0 bp fast / 1.2 bp slow.",
}

# Base-91 alphabet: printable ASCII 0x23..0x7E without backslash, so encoded
# text sits in a double-quoted Starlark literal with no escaping.
B91_ALPHABET = "".join(chr(c) for c in range(0x23, 0x7F) if chr(c) != "\\")
_B = 91
_B91_INDEX = {ch: i for i, ch in enumerate(B91_ALPHABET)}

#: Default offset of fixed-width SPX cents streams: value 0 is 2000.00.
SPX_OFFSET_CENTS = 200000

#: NYSE full-day closures before ``economic_calendar.MARKET_HOLIDAYS`` begins
#: (2022); the bundled closes start 2020-01-02. With MARKET_HOLIDAYS this is the
#: market calendar the bundled days must match exactly (see ``_daily``).
EARLY_MARKET_HOLIDAYS = frozenset("""
    2020-01-01 2020-01-20 2020-02-17 2020-04-10 2020-05-25 2020-07-03 2020-09-07
    2020-11-26 2020-12-25
    2021-01-01 2021-01-18 2021-02-15 2021-04-02 2021-05-31 2021-07-05 2021-09-06
    2021-11-25 2021-12-24
""".split())
#: First day the holiday lists above cover.
CALENDAR_START = "2020-01-01"


class MarketDataError(ValueError):
    """Bundled data is missing, malformed, or a request is outside it."""


class MarketDataEncodingError(MarketDataError):
    """A value or run cannot be represented in the requested encoding.

    ``user`` is the plain-language form for users (no encoder internals) when
    the error is a value outside the encoding's capacity, else ``None``.
    """

    def __init__(self, message: str, user: Optional[str] = None):
        super().__init__(message)
        self.user = user


# ---------------------------------------------------------------------------
# Calendar arithmetic (mirrors the emitted Starlark exactly)
# ---------------------------------------------------------------------------

def day_number(day: date | str) -> int:
    """Days from a fixed epoch; the same arithmetic as ``_day_number``."""
    if isinstance(day, str):
        day = date.fromisoformat(day)
    y, m = (day.year - 1, day.month + 12) if day.month < 3 else (day.year, day.month)
    return 365 * y + y // 4 - y // 100 + y // 400 + (153 * (m - 3) + 2) // 5 + day.day


#: ``_day_number`` of Monday 2019-12-30, slot 0 of every stream.
SLOT_BASE = day_number(date(2019, 12, 30))


def weekday_slot(day: date | str, base: int = SLOT_BASE) -> int:
    """Weekday slot of ``day`` counted from the Monday ``base``; weekends raise."""
    k = day_number(day) - base
    if k < 0 or k % 7 > 4:
        raise MarketDataError(f"{day}: not a weekday on or after the slot base")
    return k // 7 * 5 + k % 7


def _iso(day: date) -> str:
    return day.isoformat()


def _weekdays(first: str, last: str):
    d = date.fromisoformat(first)
    end = date.fromisoformat(last)
    while d <= end:
        if d.weekday() < 5:
            yield _iso(d)
        d += timedelta(days=1)


def is_market_day(iso: str) -> bool:
    """Whether ``iso`` is an NYSE market day (a weekday that is no known full-day closure).

    Raises :class:`MarketDataError` outside the holiday lists
    (:data:`CALENDAR_START` .. ``economic_calendar.HOLIDAYS_END``).
    """
    if not CALENDAR_START <= iso <= HOLIDAYS_END:
        raise MarketDataError(f"{iso}: no NYSE holiday calendar outside {CALENDAR_START}..{HOLIDAYS_END}")
    return (date.fromisoformat(iso).weekday() < 5 and iso not in MARKET_HOLIDAYS
            and iso not in EARLY_MARKET_HOLIDAYS)


def expected_market_days(first: str, last: str) -> list[str]:
    """Every NYSE market day from ``first`` to ``last`` (inclusive), by the holiday lists."""
    return [iso for iso in _weekdays(first, last) if is_market_day(iso)]


# ---------------------------------------------------------------------------
# Bundles: loading, the shipped / runtime choice, publishing
# ---------------------------------------------------------------------------

class Bundle:
    """One loaded and checked bundle (the three files of one directory).

    Immutable once loaded. Everything derived from it (coverage, SMA, RSI, VIX
    bounds, seed pairs) is memoised on the bundle itself (:meth:`memo`), so a
    caller that holds a bundle never mixes its values with another one's.
    ``source`` is ``"shipped"`` (``DATA_DIR``) or ``"runtime"`` (a refreshed
    bundle under :func:`runtime_dir`); ``name`` is the runtime bundle's
    directory name, ``"shipped"`` for the shipped one.
    """

    def __init__(self, path: Path, source: str, days: tuple[str, ...], spx: tuple[int, ...],
                 vix: tuple[int, ...], seed_days: tuple[str, ...], seed_tiers: tuple[str, ...],
                 seed_cols: dict[int, tuple[int, ...]]):
        self.path = Path(path)
        self.source = source
        self.name = self.path.name if source == "runtime" else "shipped"
        self.days, self.spx, self.vix = days, spx, vix
        self.seed_days, self.seed_tiers, self.seed_cols = seed_days, seed_tiers, seed_cols
        self.index = {d: i for i, d in enumerate(days)}
        self._memo: dict[tuple, object] = {}
        self._lock = threading.Lock()

    @property
    def last_close(self) -> str:
        """The last market day with a close (and a seed row, for a bundle a refresh wrote)."""
        return self.days[-1]

    def memo(self, key: tuple, compute):
        """``compute()`` once per bundle and ``key`` (exceptions are not memoised)."""
        try:
            return self._memo[key]
        except KeyError:
            pass
        value = compute()
        with self._lock:
            return self._memo.setdefault(key, value)

    def __repr__(self) -> str:
        return f"Bundle({self.source}, {self.name}, {self.days[0]}..{self.days[-1]})"


def _read_daily(directory: Path, name: str) -> tuple[tuple[str, int], ...]:
    path = Path(directory) / name
    if not path.is_file():
        raise MarketDataError(f"bundled market data file missing: {path}")
    rows: list[tuple[str, int]] = []
    with path.open(encoding="ascii", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if header != ["date", "close"]:
            raise MarketDataError(f"{name}: header must be 'date,close', got {header}")
        prev = ""
        for line, rec in enumerate(reader, start=2):
            if len(rec) != 2:
                raise MarketDataError(f"{name}:{line}: expected 2 fields")
            iso, text = rec
            try:
                day = date.fromisoformat(iso)
            except ValueError:
                raise MarketDataError(f"{name}:{line}: {iso!r} is not a date") from None
            if iso <= prev:
                raise MarketDataError(f"{name}:{line}: dates must ascend ({iso} after {prev})")
            if day.weekday() > 4 or iso in MARKET_HOLIDAYS or iso in EARLY_MARKET_HOLIDAYS:
                raise MarketDataError(f"{name}:{line}: {iso} is not a market day")
            whole, _, frac = text.partition(".")
            if not whole.isdigit() or len(frac) != 2 or not frac.isdigit():
                raise MarketDataError(f"{name}:{line}: close {text!r} is not d.dd")
            cents = int(whole) * 100 + int(frac)
            if cents <= 0:
                raise MarketDataError(f"{name}:{line}: close must be positive")
            rows.append((iso, cents))
            prev = iso
    if not rows:
        raise MarketDataError(f"{name}: no rows")
    return tuple(rows)


def _read_closes(directory: Path) -> tuple[tuple[str, ...], tuple[int, ...], tuple[int, ...]]:
    spx = _read_daily(directory, SPX_CSV)
    vix = _read_daily(directory, VIX_CSV)
    days = tuple(d for d, _ in spx)
    if days != tuple(d for d, _ in vix):
        raise MarketDataError("spx_daily.csv and vix_daily.csv must list the same market days")
    # Every market day from the first row to the last, none missing: a gap would
    # shift every SMA / VIX window and the seed chain silently (and be encoded
    # as a holiday).
    have = set(days)
    missing = [iso for iso in expected_market_days(days[0], days[-1]) if iso not in have]
    if missing:
        more = f" and {len(missing) - 1} more" if len(missing) > 1 else ""
        raise MarketDataError(f"{SPX_CSV}: market day {missing[0]}{more} missing between "
                              f"{days[0]} and {days[-1]} (the bundled closes must list every market day)")
    return days, tuple(c for _, c in spx), tuple(c for _, c in vix)


def _read_seeds(directory: Path, all_days: tuple[str, ...]
                ) -> tuple[tuple[str, ...], tuple[str, ...], dict[int, tuple[int, ...]]]:
    """``(days, tiers, {period: values in 1e-4 points})`` from spx_ema_seeds.csv."""
    path = Path(directory) / SEEDS_CSV
    if not path.is_file():
        raise MarketDataError(f"bundled market data file missing: {path}")
    periods = EMA_FAST_PERIODS + EMA_SLOW_PERIODS
    want = ["date", "tier", "bars"] + [f"ema{n}" for n in periods]
    market = set(all_days)
    days: list[str] = []
    tiers: list[str] = []
    cols: dict[int, list[int]] = {n: [] for n in periods}
    with path.open(encoding="ascii", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if header != want:
            raise MarketDataError(f"{SEEDS_CSV}: header must be {','.join(want)}")
        prev = ""
        for line, rec in enumerate(reader, start=2):
            if len(rec) != len(want):
                raise MarketDataError(f"{SEEDS_CSV}:{line}: expected {len(want)} fields")
            iso, tier = rec[0], rec[1]
            if iso <= prev or iso not in market:
                raise MarketDataError(f"{SEEDS_CSV}:{line}: {iso} out of order or not a bundled market day")
            if tier not in TIER_CODES:
                raise MarketDataError(f"{SEEDS_CSV}:{line}: unknown tier {tier!r}")
            if rec[2] not in SEED_BARS:
                raise MarketDataError(f"{SEEDS_CSV}:{line}: unknown bars {rec[2]!r}")
            days.append(iso)
            tiers.append(tier)
            try:
                for n, text in zip(periods, rec[3:]):
                    value = float(text)
                    if not 0 < value < 1e6:
                        raise ValueError(text)
                    cols[n].append(round(value * 10000))
            except ValueError:
                raise MarketDataError(f"{SEEDS_CSV}:{line}: an EMA value is not a positive number") from None
            prev = iso
    if not days:
        raise MarketDataError(f"{SEEDS_CSV}: no rows")
    # one row per market day from the first row on (the chain runs over every session)
    i = all_days.index(days[0])
    if tuple(days) != all_days[i:i + len(days)]:
        gap = next(d for d, e in zip(all_days[i:], days) if d != e)
        raise MarketDataError(f"{SEEDS_CSV}: market day {gap} has no seed row (rows must run over every "
                              "market day from the first row on)")
    return tuple(days), tuple(tiers), {n: tuple(v) for n, v in cols.items()}


def load_bundle(directory: Path, source: str = "runtime") -> Bundle:
    """Read and check the bundle in ``directory`` (no caching).

    Every check of the loader applies (header, ascending market days, d.dd
    closes, SPX and VIX on the same days with no market day missing, one seed
    row per market day from the first). Raises :class:`MarketDataError`.
    """
    days, spx, vix = _read_closes(Path(directory))
    seed_days, tiers, cols = _read_seeds(Path(directory), days)
    return Bundle(Path(directory), source, days, spx, vix, seed_days, tiers, cols)


# -- the runtime directory (refreshed bundles) ------------------------------

_STATE = threading.RLock()
_runtime_root: Optional[Path] = None
_active: Optional[Bundle] = None
#: Why the runtime bundle is not the active one (``None``: it is, or there is none).
_runtime_note: Optional[str] = None
_BUNDLE_NAME = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,99}$")


def set_runtime_dir(path: Optional[Path]) -> None:
    """Use ``path`` as the runtime directory (``None``: shipped data only); clears the cache when it changes."""
    global _runtime_root
    new = Path(path) if path is not None else None
    with _STATE:
        if new != _runtime_root:
            _runtime_root = new
            clear_cache()


def runtime_dir() -> Optional[Path]:
    """The runtime directory set by :func:`set_runtime_dir` (``None``: shipped data only)."""
    return _runtime_root


def _read_text_retry(path: Path) -> str:
    # os.replace of the pointer by a refresh and a read can meet on Windows (sharing violation)
    for attempt in range(20):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)
    raise AssertionError("unreachable")


def runtime_bundle_dir(root: Optional[Path] = None) -> Optional[Path]:
    """The directory the runtime pointer names (``None`` without a runtime directory or pointer).

    Raises :class:`MarketDataError` for a pointer that cannot be read or names
    no valid bundle directory.
    """
    root = Path(root) if root is not None else _runtime_root
    if root is None:
        return None
    pointer = root / RUNTIME_POINTER
    if not pointer.is_file():
        return None
    try:
        name = json.loads(_read_text_retry(pointer)).get("bundle")
    except (OSError, ValueError, AttributeError) as exc:
        raise MarketDataError(f"{RUNTIME_POINTER} cannot be read ({type(exc).__name__})") from None
    if not isinstance(name, str) or not _BUNDLE_NAME.match(name) or name.startswith("."):
        raise MarketDataError(f"{RUNTIME_POINTER} names no bundle")
    path = root / RUNTIME_BUNDLES / name
    if not path.is_dir():
        raise MarketDataError(f"{RUNTIME_POINTER} names bundle {name}, which does not exist")
    return path


def _at_least_as_new(runtime: Bundle, shipped: Bundle) -> bool:
    return runtime.days[-1] >= shipped.days[-1] and runtime.seed_days[-1] >= shipped.seed_days[-1]


def _select() -> tuple[Bundle, Optional[str]]:
    """``(bundle to use, note)``: the runtime bundle when it loads, passes every check and is
    at least as new as the shipped one, else the shipped one (``note`` says why not)."""
    shipped: Optional[Bundle] = None
    shipped_error: Optional[MarketDataError] = None
    try:
        shipped = load_bundle(DATA_DIR, "shipped")
    except MarketDataError as exc:
        shipped_error = exc
    runtime: Optional[Bundle] = None
    note: Optional[str] = None
    try:
        path = runtime_bundle_dir()
        if path is not None:
            runtime = load_bundle(path, "runtime")
            if shipped is not None:
                bundle_coverage(runtime)  # a bundle too short to cover a session is no candidate
    except (MarketDataError, OSError) as exc:
        note = f"the refreshed market data could not be read ({plain_error(exc)}); the shipped data is used"
        runtime = None
    if runtime is not None and shipped is not None and not _at_least_as_new(runtime, shipped):
        note = (f"the shipped market data (through {shipped.days[-1]}) is newer than the refreshed data "
                f"(through {runtime.days[-1]}) and is used")
        runtime = None
    if runtime is not None:
        return runtime, None
    if shipped is None:
        raise shipped_error  # type: ignore[misc]
    return shipped, note


def active_bundle() -> Bundle:
    """The bundle every reader uses (loaded on first use, then kept until :func:`clear_cache`)."""
    global _active, _runtime_note
    bundle = _active
    if bundle is not None:
        return bundle
    with _STATE:
        if _active is None:
            _active, _runtime_note = _select()
        return _active


def loaded_bundle() -> Optional[Bundle]:
    """The active bundle if it is loaded (``None`` before first use or after :func:`clear_cache`)."""
    return _active


def runtime_note() -> Optional[str]:
    """Why the runtime bundle is not used (``None`` when it is, when there is none, or before loading)."""
    return _runtime_note


def clear_cache() -> None:
    """Forget the loaded bundle and everything derived from it (the next reader loads again)."""
    global _active, _runtime_note
    with _STATE:
        _active = None
        _runtime_note = None


def plain_error(exc: BaseException) -> str:
    """An error as short text with file names instead of paths."""
    text = re.sub(r"(?:[A-Za-z]:)?(?:[\\/][^\\/\s:]+)*[\\/]([^\\/\s:]+)", r"\1", str(exc)).strip().rstrip(".")
    return text or type(exc).__name__


def _replace_retry(src: Path, dst: Path) -> None:
    # a reader holding dst open blocks os.replace on Windows for a moment
    for attempt in range(40):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 39:
                raise
            time.sleep(0.05)


def publish_bundle(root: Path, name: str) -> Bundle:
    """Make ``root/bundles/<name>`` the live runtime bundle and return it.

    The bundle is loaded and checked first; the pointer file is then replaced
    in one ``os.replace``, so a reader resolves the old bundle or the new one,
    never a mix (bundle directories are never modified once complete). The
    loaded bundle becomes the active one (a refresh never runs behind a
    newer shipped bundle: it starts from the active one). Raises
    :class:`MarketDataError` when the bundle fails a check (nothing changes).
    """
    global _active, _runtime_note
    root = Path(root)
    if not _BUNDLE_NAME.match(name) or name.startswith("."):
        raise MarketDataError(f"not a bundle name: {name!r}")
    bundle = load_bundle(root / RUNTIME_BUNDLES / name, "runtime")
    bundle_coverage(bundle)
    tmp = root / f".{RUNTIME_POINTER}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps({"bundle": name, "last_close": bundle.days[-1]}) + "\n", encoding="utf-8")
    with _STATE:
        _replace_retry(tmp, root / RUNTIME_POINTER)
        if _runtime_root is not None and Path(_runtime_root) == root:
            _active, _runtime_note = bundle, None
        else:
            clear_cache()
    return bundle


# -- readers (all through one bundle per call) -------------------------------

def market_days() -> tuple[str, ...]:
    """Every bundled NYSE market day (ISO), ascending."""
    return active_bundle().days


def next_market_day(iso: str) -> str:
    """The first NYSE market day after ``iso`` (bundled days, then the holiday list)."""
    return _next_market_day(active_bundle(), iso)


def _next_market_day(b: Bundle, iso: str) -> str:
    days = b.days
    day = date.fromisoformat(iso) + timedelta(days=1)
    while True:
        s = _iso(day)
        if s <= days[-1]:
            if s in b.index:
                return s
        elif day.weekday() < 5 and s not in MARKET_HOLIDAYS:
            if s > HOLIDAYS_END:
                raise MarketDataError(f"no holiday calendar after {HOLIDAYS_END}")
            return s
        day += timedelta(days=1)


def _after_last(b: Bundle) -> str:
    return _next_market_day(b, b.days[-1])


def coverage() -> tuple[str, str]:
    """``(first, last)``: the session range every series of the active bundle covers.

    ``first`` is the first market day with an EMA seed for every period, at
    least 252 prior VIX closes, at least 200 prior SPX closes and a daily
    RSI(50) (the largest windows the generator accepts). ``last`` is the market day after the last
    bundled close: a session on that day already has every completed prior
    close and the seed after the previous day's last bar, and nothing later is
    covered.
    """
    return bundle_coverage(active_bundle())


def bundle_coverage(b: Bundle) -> tuple[str, str]:
    """:func:`coverage` of one bundle (:class:`MarketDataError` when it covers no session)."""
    return b.memo(("coverage",), lambda: _coverage(b))


def _coverage(b: Bundle) -> tuple[str, str]:
    days = b.days
    need = max(200, 252, RSI_MAX_PERIOD + 1)
    if len(days) <= need:
        raise MarketDataError(f"{SPX_CSV}: {len(days)} closes, the bundled series need more than {need}")
    first_seed_session = _next_market_day(b, b.seed_days[0])
    first = max(days[200], days[252], days[RSI_MAX_PERIOD + 1], first_seed_session)
    last = _after_last(b)
    if b.seed_days[-1] != days[-1]:
        last = _next_market_day(b, b.seed_days[-1])
    return first, last


def spx_closes() -> tuple[tuple[str, float], ...]:
    """Every bundled SPX close as ``(iso, close)``, ascending."""
    b = active_bundle()
    return tuple((d, c / 100) for d, c in zip(b.days, b.spx))


def vix_closes() -> tuple[tuple[str, float], ...]:
    """Every bundled VIX close as ``(iso, close)``, ascending."""
    b = active_bundle()
    return tuple((d, c / 100) for d, c in zip(b.days, b.vix))


def _sessions_with_prior(b: Bundle, count: int):
    """``(session_iso, index_of_first_unseen_close)`` for sessions with ``count`` prior closes."""
    days = b.days
    for i in range(count, len(days)):
        yield days[i], i
    yield _after_last(b), len(days)


def _check_count(b: Bundle, value, label: str, low: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < low:
        raise MarketDataError(f"{label} must be an integer >= {low}, got {value!r}")
    if value > len(b.days):
        raise MarketDataError(f"{label} {value} exceeds the {len(b.days)} bundled closes")


def sma_series(n: int) -> dict[str, float]:
    """``{iso: mean of the n completed SPX closes before market day iso}``.

    Keys are every bundled market day with at least ``n`` earlier closes, plus
    the market day after the last close. Market days, not platform sessions:
    the platform lacks some market days, the SMA does not.
    """
    b = active_bundle()
    _check_count(b, n, "SMA length", 1)
    return dict(b.memo(("sma", n), lambda: _sma(b, n)))


def _sma(b: Bundle, n: int) -> tuple[tuple[str, float], ...]:
    spx = b.spx
    out: list[tuple[str, float]] = []
    total = sum(spx[:n])
    for iso, i in _sessions_with_prior(b, n):
        if i > n:
            total += spx[i - 1] - spx[i - 1 - n]
        out.append((iso, total / (n * 100)))
    return tuple(out)


def rsi_series(n: int) -> dict[str, float]:
    """``{iso: Wilder's RSI(n) of the completed SPX closes before market day iso}``.

    The changes are close-to-close moves of consecutive bundled market days
    (cents). The first averages are the simple means of the gains and of the
    losses of the first ``n`` changes (2020-01-03 .. ); every later change
    updates them as ``avg = (avg * (n - 1) + x) / n``. RSI = ``100 - 100 / (1 +
    avg_gain / avg_loss)``, 100 while ``avg_loss`` is 0. A session's value uses
    the closes up to and including the previous market day (today's close is
    unknown at entry). Keys: every market day with at least ``n + 1`` earlier
    closes, plus the market day after the last close (market days, not
    platform sessions, as :func:`sma_series`).
    """
    b = active_bundle()
    _check_count(b, n, "RSI period", 1)
    if n + 1 > len(b.days):
        raise MarketDataError(f"RSI period {n} needs {n + 1} bundled closes, there are {len(b.days)}")
    return dict(b.memo(("rsi", n), lambda: _rsi(b, n)))


def _rsi(b: Bundle, n: int) -> tuple[tuple[str, float], ...]:
    spx = b.spx
    out: list[tuple[str, float]] = []
    gain = loss = 0.0
    for iso, i in _sessions_with_prior(b, n + 1):
        # the closes before session i are spx[:i]; their last change is spx[i - 1] - spx[i - 2]
        if i == n + 1:
            moves = [spx[k] - spx[k - 1] for k in range(1, n + 1)]
            gain = sum(m for m in moves if m > 0) / n
            loss = sum(-m for m in moves if m < 0) / n
        else:
            m = spx[i - 1] - spx[i - 2]
            gain = (gain * (n - 1) + (m if m > 0 else 0)) / n
            loss = (loss * (n - 1) + (-m if m < 0 else 0)) / n
        out.append((iso, 100.0 if loss == 0 else 100.0 - 100.0 / (1.0 + gain / loss)))
    return tuple(out)


def weekday_values(series: Mapping[str, object], first: str, last: str) -> dict[str, object]:
    """``{weekday: value}`` for every weekday from ``first`` to ``last`` of a prior-close series.

    ``series`` is keyed by market days with values that depend only on the
    closes before the day (:func:`sma_series`, :func:`rsi_series`,
    :func:`vix_rank_bounds`). A weekday that is no market day (a holiday)
    gets the next market day's value: no close falls between the two, so its
    completed closes are the same. A market day without a value raises.
    """
    b = active_bundle()
    out: dict[str, object] = {}
    pending: list[str] = []
    for iso in _weekdays(first, last):
        if iso in series:
            for h in pending:
                out[h] = series[iso]
            pending = []
            out[iso] = series[iso]
        elif _is_holiday(b, iso):
            pending.append(iso)
        else:
            raise MarketDataError(f"market day {iso} has no value in the series")
    if pending:
        tail = _next_market_day(b, pending[-1])
        if tail not in series:
            raise MarketDataError(f"holiday {pending[0]}: the next market day {tail} has no value in the series")
        for h in pending:
            out[h] = series[tail]
    return out


def _is_holiday(b: Bundle, iso: str) -> bool:
    """A weekday that is no market day (bundled days, then the holiday lists)."""
    if iso <= b.days[-1]:
        return iso not in b.index
    try:
        return not is_market_day(iso)
    except MarketDataError:  # beyond the holiday lists: not known to be a holiday
        return False


def vix_rank_bounds(window: int = 252) -> dict[str, tuple[float, float]]:
    """``{iso: (low, high)}`` of the ``window`` VIX closes before market day iso.

    Same keys rule as :func:`sma_series`. Closes only (intraday VIX lows carry
    bad prints), market days only (VIX prints on equity holidays are dropped).
    """
    b = active_bundle()
    _check_count(b, window, "VIX rank window", 2)
    return dict(b.memo(("rank", window), lambda: _rank_bounds(b, window)))


def _rank_bounds(b: Bundle, window: int) -> tuple[tuple[str, tuple[float, float]], ...]:
    vix = b.vix
    out = []
    for iso, i in _sessions_with_prior(b, window):
        w = vix[i - window:i]
        out.append((iso, (min(w) / 100, max(w) / 100)))
    return tuple(out)


def ema_seed(fast: int, slow: int) -> dict[str, tuple[float, float, str]]:
    """``{iso: (fast_ema, slow_ema, tier)}`` at the start of session ``iso``.

    The values are the EMAs after the previous market day's last 5-minute bar
    (alpha ``2/(N+1)``, RTH closes only, continued across sessions), so the
    in-session EMA continues from them over the session's own 5-minute closes.
    Keys are the market days after each bundled seed row, which ends with the
    market day after the last close.
    """
    for label, value, allowed in (("fast", fast, EMA_FAST_PERIODS), ("slow", slow, EMA_SLOW_PERIODS)):
        if not isinstance(value, int) or isinstance(value, bool) or value not in allowed:
            raise MarketDataError(
                f"EMA {label} period {value!r} has no bundled seed (allowed: "
                f"{', '.join(str(v) for v in allowed)})")
    b = active_bundle()
    return dict(b.memo(("seed", fast, slow), lambda: _seed_pair(b, fast, slow)))


def _seed_pair(b: Bundle, fast: int, slow: int) -> tuple[tuple[str, tuple[float, float, str]], ...]:
    f, s = b.seed_cols[fast], b.seed_cols[slow]
    return tuple((_next_market_day(b, iso), (f[i] / 10000, s[i] / 10000, b.seed_tiers[i]))
                 for i, iso in enumerate(b.seed_days))


# ---------------------------------------------------------------------------
# Encoders
# ---------------------------------------------------------------------------

def fixed_capacity(width: int, offset: int, scale: int = 100) -> tuple[float, float]:
    """``(lowest, highest)`` value a fixed-width stream can hold (the top code is the holiday marker)."""
    return offset / scale, (_B ** width - 2 + offset) / scale


def run_capacity(value_width: int, offset: int, scale: int = 100) -> tuple[float, float]:
    """``(lowest, highest)`` value a run-length stream can hold."""
    return offset / scale, (_B ** value_width - 1 + offset) / scale


def _digits(v: int, width: int) -> str:
    out = []
    for _ in range(width):
        out.append(B91_ALPHABET[v % _B])
        v //= _B
    return "".join(reversed(out))


def _undigits(s: str, i: int, w: int) -> int:
    v = 0
    for ch in s[i:i + w]:
        v = v * _B + _B91_INDEX[ch]
    return v


def _check_width(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 6:
        raise MarketDataEncodingError(f"{name} must be an integer 1..6, got {value!r}")


def _scaled(label: str, iso: str, value, scale: int) -> int:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MarketDataEncodingError(f"{label} {iso}: {value!r} is not a number")
    if value != value or value in (float("inf"), float("-inf")):
        raise MarketDataEncodingError(f"{label} {iso}: {value!r} is not finite")
    return round(value * scale)


def _range(values: Mapping[str, object], first: Optional[str], last: Optional[str], label: str):
    if not values:
        raise MarketDataEncodingError(f"{label}: nothing to encode")
    keys = sorted(values)
    first = first or keys[0]
    last = last or keys[-1]
    if first > last:
        raise MarketDataEncodingError(f"{label}: first {first} is after last {last}")
    return first, last


@dataclass(frozen=True)
class FixedStream:
    """Fixed-width base-91 values, one per weekday slot from ``start``.

    Slot ``start + j`` is ``text[j*width:(j+1)*width]``; all-``~`` is the holiday
    marker (no value). Stored integer = ``round(value * scale) - offset``.
    """

    start: int
    width: int
    offset: int
    scale: int
    text: str
    first: str
    last: str
    base: int = SLOT_BASE

    def value_at(self, iso: str) -> Optional[float]:
        """Python-side decode (the Starlark decoder is :data:`STARLARK_FIXED`)."""
        try:
            j = weekday_slot(iso, self.base) - self.start
        except MarketDataError:
            return None
        w = self.width
        if j < 0 or (j + 1) * w > len(self.text):
            return None
        chunk = self.text[j * w:(j + 1) * w]
        if chunk == "~" * w:
            return None
        return (_undigits(chunk, 0, w) + self.offset) / self.scale

    def starlark(self, name: str) -> str:
        """``{name}_START = <slot>`` and ``{name} = "<text>"`` for generated code."""
        return f'{name}_START = {self.start}\n{name} = "{self.text}"'


@dataclass(frozen=True)
class RunStream:
    """Run-length step series over weekday slots from ``start``.

    Each run is ``value_width`` digits of ``round(value * scale) - offset`` then
    ``length_width`` digits of its length in weekday slots. A weekday without a
    value (a holiday) continues the previous run.
    """

    start: int
    value_width: int
    length_width: int
    offset: int
    scale: int
    text: str
    runs: int
    first: str
    last: str
    base: int = SLOT_BASE

    def value_at(self, iso: str) -> Optional[float]:
        """Python-side decode (the Starlark decoder is :data:`STARLARK_RUN`)."""
        try:
            slot = weekday_slot(iso, self.base)
        except MarketDataError:
            return None
        if slot < self.start:
            return None
        at = self.start
        step = self.value_width + self.length_width
        for i in range(0, len(self.text), step):
            at += _undigits(self.text, i + self.value_width, self.length_width)
            if slot < at:
                return (_undigits(self.text, i, self.value_width) + self.offset) / self.scale
        return None

    def starlark(self, name: str) -> str:
        """``{name}_START = <slot>`` and ``{name} = "<text>"`` for generated code."""
        return f'{name}_START = {self.start}\n{name} = "{self.text}"'


#: Bits per character of a :class:`BitStream` (alphabet indices 0..63).
BITS_PER_CHAR = 6


@dataclass(frozen=True)
class BitStream:
    """One bit per weekday slot from ``start``, :data:`BITS_PER_CHAR` per base-91 character.

    Slot ``start + j`` (``0 <= j < count``) is bit ``j % 6`` (value 1, 2, 4 ..
    32) of character ``j // 6``, read as its index in :data:`B91_ALPHABET`
    (0..63). Slots outside ``count`` are not bundled.
    """

    start: int
    count: int
    text: str
    first: str
    last: str
    base: int = SLOT_BASE

    def value_at(self, iso: str) -> Optional[bool]:
        """Python-side decode (the Starlark decoder is :data:`STARLARK_BIT`)."""
        try:
            j = weekday_slot(iso, self.base) - self.start
        except MarketDataError:
            return None
        if not 0 <= j < self.count:
            return None
        return bool(_B91_INDEX[self.text[j // BITS_PER_CHAR]] >> (j % BITS_PER_CHAR) & 1)

    def starlark(self, name: str) -> str:
        """``{name}_START``, ``{name}_N`` (slots) and ``{name} = "<text>"`` for generated code."""
        return f'{name}_START = {self.start}\n{name}_N = {self.count}\n{name} = "{self.text}"'


def encode_bits(values: Mapping[str, bool], *, first: Optional[str] = None,
                last: Optional[str] = None, label: str = "value") -> BitStream:
    """Encode ``{iso: bool}`` as one bit per weekday slot, 6 bits per character.

    Every weekday from ``first`` to ``last`` (default: the first and last key)
    must have a ``bool`` (a holiday too: :func:`weekday_values` gives it the
    next market day's); a weekday without one raises
    :class:`MarketDataEncodingError`, so a gap is never encoded as a decision.
    """
    first, last = _range(values, first, last, label)
    if date.fromisoformat(first).weekday() > 4:
        raise MarketDataEncodingError(f"{label}: first {first} is not a weekday")
    bits: list[int] = []
    for iso in _weekdays(first, last):
        value = values.get(iso)
        if not isinstance(value, bool):
            raise MarketDataEncodingError(f"{label}: weekday {iso} has no decision ({value!r})")
        bits.append(1 if value else 0)
    chars = []
    for i in range(0, len(bits), BITS_PER_CHAR):
        chars.append(B91_ALPHABET[sum(b << k for k, b in enumerate(bits[i:i + BITS_PER_CHAR]))])
    return BitStream(weekday_slot(first), len(bits), "".join(chars), first, last)


def encode_fixed(values: Mapping[str, float], *, first: Optional[str] = None,
                 last: Optional[str] = None, width: int = 3,
                 offset: int = SPX_OFFSET_CENTS, scale: int = 100,
                 label: str = "value") -> FixedStream:
    """Encode ``{iso: value}`` as fixed-width base-91 integers per weekday slot.

    Every weekday from ``first`` to ``last`` (default: the first and last key)
    gets ``width`` digits; a weekday with no value gets the holiday marker.
    A bundled market day inside the range with no value is an error (a gap is
    never silently encoded as a holiday). A value outside
    :func:`fixed_capacity` raises :class:`MarketDataEncodingError` naming the
    date, the value and the capacity.
    """
    _check_width("width", width)
    first, last = _range(values, first, last, label)
    if date.fromisoformat(first).weekday() > 4:
        raise MarketDataEncodingError(f"{label}: first {first} is not a weekday")
    marker = _B ** width - 1
    lo, hi = fixed_capacity(width, offset, scale)
    known = active_bundle().index
    parts: list[str] = []
    for iso in _weekdays(first, last):
        if iso in values:
            v = _scaled(label, iso, values[iso], scale) - offset
            if not 0 <= v < marker:
                raise MarketDataEncodingError(
                    f"{label} {iso}: {values[iso]} cannot be encoded: {width} base-91 "
                    f"digits with offset {offset} hold {lo:.2f}..{hi:.2f}",
                    user=f"{label} {iso}: {values[iso]:.2f} is outside {lo:.2f}..{hi:.2f}")
            parts.append(_digits(v, width))
        elif iso in known:
            raise MarketDataEncodingError(f"{label}: market day {iso} has no value")
        else:
            parts.append("~" * width)
    return FixedStream(weekday_slot(first), width, offset, scale, "".join(parts), first, last)


def encode_runs(values: Mapping[str, float], *, first: Optional[str] = None,
                last: Optional[str] = None, value_width: int = 2,
                length_width: int = 2, offset: int = 0, scale: int = 100,
                label: str = "value") -> RunStream:
    """Encode a step series ``{iso: value}`` as base-91 (value, length) runs.

    Weekdays from ``first`` to ``last`` without a value continue the previous
    run; ``first`` must have a value. A run longer than ``91**length_width - 1``
    slots is split. A value outside :func:`run_capacity` raises
    :class:`MarketDataEncodingError`.
    """
    _check_width("value_width", value_width)
    _check_width("length_width", length_width)
    first, last = _range(values, first, last, label)
    if first not in values or date.fromisoformat(first).weekday() > 4:
        raise MarketDataEncodingError(f"{label}: first {first} must be a weekday with a value")
    vmax = _B ** value_width - 1
    nmax = _B ** length_width - 1
    lo, hi = run_capacity(value_width, offset, scale)
    runs: list[list[int]] = []
    for iso in _weekdays(first, last):
        if iso in values:
            v = _scaled(label, iso, values[iso], scale) - offset
            if not 0 <= v <= vmax:
                raise MarketDataEncodingError(
                    f"{label} {iso}: {values[iso]} cannot be encoded: {value_width} base-91 "
                    f"digits with offset {offset} hold {lo:.2f}..{hi:.2f}",
                    user=f"{label} {iso}: {values[iso]:.2f} is outside {lo:.2f}..{hi:.2f}")
        else:
            v = runs[-1][0]
        if runs and runs[-1][0] == v and runs[-1][1] < nmax:
            runs[-1][1] += 1
        else:
            runs.append([v, 1])
    text = "".join(_digits(v, value_width) + _digits(n, length_width) for v, n in runs)
    return RunStream(weekday_slot(first), value_width, length_width, offset, scale,
                     text, len(runs), first, last)


# ---------------------------------------------------------------------------
# Starlark decoder sources (emit each once per program)
# ---------------------------------------------------------------------------

#: Byte-identical to the ``_day_number`` the event-calendar bitmap emits.
STARLARK_DAY_NUMBER = '''\
def _day_number(iso):
    y = int(iso[0:4])
    m = int(iso[5:7])
    d = int(iso[8:10])
    if m < 3:
        y -= 1
        m += 12
    return 365 * y + y // 4 - y // 100 + y // 400 + (153 * (m - 3) + 2) // 5 + d'''

#: Slot base constant (needed by ``_md_slot``).
STARLARK_BASE = f"_MD_BASE = {SLOT_BASE}"

#: The alphabet and the digit decoder.
STARLARK_B91 = f'''\
_A91 = "{B91_ALPHABET}"


def _b91(s, i, w):
    # Base-91 digits s[i:i+w] (alphabet _A91) as an integer.
    v = 0
    for j in range(i, i + w):
        v = v * 91 + _A91.find(s[j])
    return v'''

#: Weekday slot of a session date (needs ``_day_number`` and ``_MD_BASE``).
STARLARK_SLOT = '''\
def _md_slot(iso):
    # Weekday slot of `iso` from the Monday _MD_BASE (-1: weekend or before it).
    k = _day_number(iso) - _MD_BASE
    if k < 0 or k % 7 > 4:
        return -1
    return k // 7 * 5 + k % 7'''

#: Value at a slot of a fixed-width stream, as the stored integer + offset.
STARLARK_FIXED = '''\
def _md_fixed(s, start, slot, w, off):
    # Integer at weekday `slot` of a fixed-width stream (None: holiday or not bundled).
    j = slot - start
    if slot < 0 or j < 0 or (j + 1) * w > len(s):
        return None
    if s[j * w:j * w + w] == "~" * w:
        return None
    return _b91(s, j * w, w) + off'''

#: Sum of the ``n`` values before a slot of a fixed-width stream.
STARLARK_PRIOR_SUM = '''\
def _md_prior_sum(s, start, slot, w, off, n):
    # Sum of the n values before weekday `slot`, skipping holidays (None: fewer bundled).
    j = slot - start - 1
    if slot < 0 or j * w >= len(s):
        return None
    tot = 0
    got = 0
    for i in range(j, -1, -1):
        if got == n:
            break
        if s[i * w:i * w + w] != "~" * w:
            tot += _b91(s, i * w, w) + off
            got += 1
    if got < n:
        return None
    return tot'''

#: Value of the run covering a slot of a run-length stream, as integer + offset.
STARLARK_RUN = '''\
def _md_run(s, start, slot, vw, lw, off):
    # Value of the run covering weekday `slot` (None: not bundled).
    if slot < start:
        return None
    at = start
    for i in range(0, len(s), vw + lw):
        at += _b91(s, i + vw, lw)
        if slot < at:
            return _b91(s, i, vw) + off
    return None'''

#: Bit of a slot of a bit stream (6 bits per character; no bitwise operators).
STARLARK_BIT = '''\
def _md_bit(s, start, n, slot):
    # Bit of weekday `slot` of n slots, 6 per character (None: not bundled).
    j = slot - start
    if slot < 0 or j < 0 or j >= n:
        return None
    return (_A91.find(s[j // 6]) // [1, 2, 4, 8, 16, 32][j % 6]) % 2'''

#: Tier names indexed by the run-length tier stream's integer.
STARLARK_TIER_NAMES = "_MD_TIERS = [" + ", ".join(f'"{t}"' for t in SEED_TIERS) + "]"
