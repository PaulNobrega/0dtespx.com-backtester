"""Economic-event calendar for 0DTE SPX entry avoidance.

WhisperTrades' "Economic Events" entry filter (FOMC, CPI, NFP, Monthly OpEx,
Quad Witching, ...) has no equivalent in the 0dtespx ``ctx`` surface, so the
backtester derives it from the market calendar and injects it into the
generated strategy as precomputed day-off sets.

This module ships:

* :data:`ECONOMIC_EVENTS` — a bundled calendar of US market holidays, triple
  witching (Monthly OpEx) and quad witching days, plus known 2025-2026 FOMC
  meeting dates and CPI/NFP release anchors. Enough to run avoidance filters
  historically without any external feed.
* :class:`EconomicCalendar` — window/avoidance queries over that calendar.
* :class:`TradingDayClassifier` — the deterministic ``is_trading_day`` /
  ``days_before_event`` days the generator emits as literal sets.
* :func:`load_calendar_from_csv` — extend the calendar from a user-supplied CSV
  (columns ``date,event``) so newer event dates can be added without a code
  change.

The window semantics match the WhisperTrades guide: *days before* and *days
after* are calendar days around the event day, and setting both to 0 skips
only the event day itself.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional


# 1 = Monday ... 7 = Sunday (ISO). Kept as a mapping so emitted Starlark can use
# integer weekdays without hard-coding locale-dependent names.
#: Platform weekday numbering: Monday=0 .. Sunday=6 (matching
#: ``PLATFORM_ENTRY_WINDOW["days"]`` and ``ctx.now().weekday()``).
WEEKDAY_ISO = {
    "M": 0,
    "T": 1,
    "W": 2,
    "R": 3,
    "F": 4,
    "S": 5,
    "U": 6,
}

#: OpEx dates are quarterly/third-Friday; stored explicitly below.
KNOWN_QUAD_WITCHING = {
    "2025-03-21", "2025-06-20", "2025-09-19", "2025-12-19",
    "2026-03-20", "2026-06-19", "2026-09-18", "2026-12-18",
    "2027-03-19", "2027-06-18", "2027-09-17", "2027-12-17",
}

#: Known FOMC meeting dates (2025-2026); release day is day 0.
KNOWN_FOMC = {
    "2025-01-29", "2025-03-19", "2025-05-07", "2025-06-18", "2025-07-30",
    "2025-09-17", "2025-10-29", "2025-12-10",
    "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29",
    "2026-09-16", "2026-10-28", "2026-12-09",
}

#: CPI release anchors (approximate, 8:30 ET). Avoidance windows are short.
KNOWN_CPI = {
    "2025-01-15", "2025-02-12", "2025-03-12", "2025-04-10", "2025-05-13",
    "2025-06-11", "2025-07-15", "2025-08-12", "2025-09-11", "2025-10-15",
    "2025-11-13", "2025-12-10",
    "2026-01-15", "2026-02-12", "2026-03-12", "2026-04-10", "2026-05-13",
    "2026-06-11", "2026-07-15", "2026-08-12", "2026-09-11", "2026-10-15",
    "2026-11-12", "2026-12-10",
}

#: NFP (first Friday of the month for the covered range).
KNOWN_NFP = {
    "2025-01-03", "2025-02-07", "2025-03-07", "2025-04-04", "2025-05-02",
    "2025-06-06", "2025-07-04", "2025-08-01", "2025-09-05", "2025-10-03",
    "2025-11-07", "2025-12-05",
    "2026-01-02", "2026-02-06", "2026-03-06", "2026-04-03", "2026-05-01",
    "2026-06-05", "2026-07-03", "2026-08-07", "2026-09-04", "2026-10-02",
    "2026-11-06", "2026-12-04",
}

#: US market holidays (2025-2027) — days the backtester's history has no session.
_MARKET_HOLIDAYS = {
    "2025-01-01", "2025-01-09", "2025-01-20", "2025-02-17", "2025-04-18",
    "2025-05-26", "2025-06-19", "2025-07-04", "2025-09-01", "2025-11-27",
    "2025-12-25",
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
    "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
    "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
}


def _parse_date(value: str) -> date:
    """Parse ``YYYY-MM-DD`` (or an ISO datetime) into a date."""
    text = str(value).strip()
    if not text:
        raise ValueError("empty date")
    if "T" in text:
        text = text.split("T", 1)[0]
    return datetime.strptime(text, "%Y-%m-%d").date()


def third_friday(year: int, month: int) -> date:
    """Return the third Friday of a month (monthly OpEx)."""
    first = date(year, month, 1)
    # weekday(): Monday=0 .. Sunday=6; Friday=4
    offset = (4 - first.weekday()) % 7
    return first + timedelta(days=offset + 14)


def monthly_opex(start_year: int = 2022, end_year: int = 2028) -> set[str]:
    """Third-Friday monthly OpEx dates across a year range."""
    days: set[str] = set()
    for year in range(start_year, end_year + 1):
        for month in range(1, 13):
            days.add(third_friday(year, month).isoformat())
    return days


@dataclass
class EconomicCalendar:
    """Event calendar keyed by ISO date, with optional per-event metadata."""

    events: dict[str, set[str]] = field(default_factory=dict)
    market_holidays: set[str] = field(default_factory=set)
    #: event -> ordered dates (the event day is index 0)
    event_days: dict[str, set[str]] = field(default_factory=dict)

    # -- construction -----------------------------------------------------

    @classmethod
    def bundled(cls) -> "EconomicCalendar":
        """Build the calendar shipped with the backtester."""
        events: dict[str, set[str]] = {
            "FOMC": set(KNOWN_FOMC),
            "CPI": set(KNOWN_CPI),
            "NFP": set(KNOWN_NFP),
            "QUAD_WITCHING": set(KNOWN_QUAD_WITCHING),
            "MONTHLY_OPEX": monthly_opex(2022, 2028),
            "MARKET_HOLIDAY": set(_MARKET_HOLIDAYS),
        }
        cal = cls(events={k: set(v) for k, v in events.items()}, market_holidays=set(_MARKET_HOLIDAYS))
        # Combined views used by the generator.
        cal.event_days = {
            "FOMC": set(KNOWN_FOMC),
            "CPI": set(KNOWN_CPI),
            "NFP": set(KNOWN_NFP),
            "OPEX": events["MONTHLY_OPEX"] | events["QUAD_WITCHING"],
        }
        return cal

    def add_event(self, name: str, day: date | str) -> None:
        """Record that ``day`` is an occurrence of event ``name``."""
        key = day.isoformat() if isinstance(day, date) else str(day)
        self.events.setdefault(name.upper(), set()).add(key)
        self.event_days.setdefault(name.upper(), set()).add(key)

    # -- queries ----------------------------------------------------------

    def is_market_day(self, day: date | str) -> bool:
        """True when the market is open (weekday and not a holiday)."""
        d = day if isinstance(day, date) else _parse_date(day)
        if d.weekday() >= 5:
            return False
        return d.isoformat() not in self.market_holidays

    def days_from_event(self, day: date | str, event: str) -> Optional[int]:
        """Signed calendar-day offset from the nearest occurrence of ``event``.

        Returns 0 on the event day, positive after it, negative before it, or
        ``None`` when the event has no dates in the calendar.
        """
        d = day if isinstance(day, date) else _parse_date(day)
        occurrences = self.event_days.get(event.upper())
        if not occurrences:
            return None
        # nearest occurrence by calendar distance
        best: Optional[int] = None
        for iso in occurrences:
            delta = (d - _parse_date(iso)).days
            if best is None or abs(delta) < abs(best):
                best = delta
        return best

    def avoid_window(
        self,
        day: date | str,
        *,
        before: int,
        after: int,
        event: str,
    ) -> bool:
        """True when ``day`` falls inside the avoidance window for ``event``.

        Mirrors the WhisperTrades semantics: the window is ``before`` calendar
        days prior through ``after`` days after the event day (inclusive); both
        set to 0 skips only the event day.
        """
        d = day if isinstance(day, date) else _parse_date(day)
        if before <= 0 and after <= 0:
            return False
        occurrences = self.event_days.get(event.upper(), set())
        for iso in occurrences:
            event_day = _parse_date(iso)
            start = event_day - timedelta(days=max(before, 0))
            end = event_day + timedelta(days=max(after, 0))
            if start <= d <= end:
                return True
        return False

    def avoidance_days(
        self,
        *,
        event: str,
        before: int,
        after: int,
        start_year: int = 2022,
        end_year: int = 2028,
    ) -> list[str]:
        """Absolute ISO dates that make up an avoidance window (for injection)."""
        if before <= 0 and after <= 0:
            # "skip just the event day"
            if before == 0 and after == 0:
                return sorted(self.event_days.get(event.upper(), set()))
            return []
        out: set[str] = set()
        for iso in self.event_days.get(event.upper(), set()):
            event_day = _parse_date(iso)
            if not (start_year <= event_day.year <= end_year):
                continue
            for offset in range(-max(before, 0), max(after, 0) + 1):
                out.add((event_day + timedelta(days=offset)).isoformat())
        return sorted(out)


# ---------------------------------------------------------------------------
# Generator helpers
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def default_calendar() -> EconomicCalendar:
    """Cached bundled calendar."""
    return EconomicCalendar.bundled()


def load_calendar_from_csv(path: str | Path) -> EconomicCalendar:
    """Merge a user CSV of ``date,event`` rows into a copy of the bundled calendar."""
    cal = EconomicCalendar.bundled()
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            raw_date = (row.get("date") or "").strip()
            raw_event = (row.get("event") or "").strip()
            if not raw_date or not raw_event:
                continue
            cal.add_event(raw_event, raw_date)
    return cal


@dataclass(frozen=True)
class TradingDayClassifier:
    """Deterministic classifier the generator renders into Starlark.

    Carries the weekday mask (``days_of_week``) and the precomputed set of
    "gate off" ISO dates derived from the economic calendar. The generated
    strategy checks ``session_date`` against ``GATE_OFF_DATES`` and the
    weekday mask — no clock arithmetic is needed at runtime.
    """

    weekdays: tuple[int, ...]
    gate_off_dates: tuple[str, ...] = ()
    #: ISO dates that are actual sessions but carry an event whose window the
    #: user chose to avoid. Kept separately from market holidays.
    event_off_dates: tuple[str, ...] = ()

    def is_allowed(self, day: date | str) -> bool:
        d = day if isinstance(day, date) else _parse_date(day)
        # self.weekdays is in platform numbering (Monday=0 .. Sunday=6).
        if d.weekday() not in self.weekdays:
            return False
        iso = d.isoformat()
        if iso in self.gate_off_dates:
            return False
        return True

    def starlark_weekday_list(self) -> str:
        """Render the weekday mask as a Starlark list literal."""
        return "[" + ", ".join(str(w) for w in self.weekdays) + "]"

    def starlark_date_set(self, values: Iterable[str]) -> str:
        """Render a set of ISO dates as a Starlark list literal."""
        return "[" + ", ".join('"%s"' % v for v in sorted(set(values))) + "]"


def build_classifier(
    days_of_week: str = "MTWRF",
    calendar: Optional[EconomicCalendar] = None,
    *,
    fomc_before: int = 0,
    fomc_after: int = 0,
    cpi_before: int = 0,
    cpi_after: int = 0,
    nfp_before: int = 0,
    nfp_after: int = 0,
    opex_off: bool = False,
) -> TradingDayClassifier:
    """Build a classifier from WhisperTrades-style avoidance settings.

    ``days_of_week`` accepts the compact WhisperTrades letters (``MTWRF``) or
    the builder's full-day list. Weekend letters are ignored.
    """
    cal = calendar or default_calendar()

    weekday_letters = [c for c in days_of_week if c.upper() in WEEKDAY_ISO]
    if weekday_letters:
        weekdays = tuple(sorted({WEEKDAY_ISO[c.upper()] for c in weekday_letters}))
    else:
        # Fall back to the builder's long-form day list.
        long_map = {
            "MON": 1, "TUE": 2, "WED": 3, "THU": 4, "FRI": 5, "SAT": 6, "SUN": 7
        }
        parsed = [long_map.get(c) for c in days_of_week if c in long_map]
        weekdays = tuple(sorted({p for p in parsed if p is not None}))
    if not weekdays:
        weekdays = (1, 2, 3, 4, 5)

    event_off: set[str] = set()
    if fomc_before or fomc_after:
        event_off |= set(cal.avoidance_days(event="FOMC", before=fomc_before, after=fomc_after))
    if cpi_before or cpi_after:
        event_off |= set(cal.avoidance_days(event="CPI", before=cpi_before, after=cpi_after))
    if nfp_before or nfp_after:
        event_off |= set(cal.avoidance_days(event="NFP", before=nfp_before, after=nfp_after))
    if opex_off:
        event_off |= set(cal.event_days.get("OPEX", set()))

    # Never mark a non-session day; holidays are handled by the calendar.
    event_off = {d for d in event_off if cal.is_market_day(d)}

    return TradingDayClassifier(
        weekdays=weekdays,
        gate_off_dates=(),
        event_off_dates=tuple(sorted(event_off)),
    )
