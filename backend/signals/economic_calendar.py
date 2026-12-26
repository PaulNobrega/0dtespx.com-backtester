"""Economic-event calendar for 0DTE SPX entry avoidance.

WhisperTrades' "Economic Events" entry filter (FOMC, CPI, NFP, Monthly OpEx,
Quad Witching ...) has no equivalent in the 0dtespx ``ctx`` surface, so the
generator renders the blackout dates into the strategy as a literal list.

Bundled dates (``COVERAGE_START`` .. ``COVERAGE_END``, which spans every
0dtespx backtest session, 2022-06-16 onwards, and the sessions of 2027 as
the data grows). Every date below was checked against the publisher's own
schedule; a date that could not be confirmed is left out, never guessed.

* FOMC -- the policy-decision day (second day) of each scheduled meeting,
  from the Federal Reserve Board's "Meeting calendars and information"
  (https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm and
  https://www.federalreserve.gov/monetarypolicy/fomc_historical_year.htm,
  retrieved 2026-12-21; page last updated 2026-12-09). The 2025-08-22
  notation vote is not a meeting. 2027 is that page's tentative schedule
  (retrieved 2026-12-23) as revised by the press release of 2026-11-12
  (https://www.federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm;
  November 16-17 replaces the December 7-8 meeting of the 2025-09-05
  schedule): the Committee "will announce its policy decision as usual on
  the second day of each meeting, except the October 26-27 meeting", which
  is "dedicated to the discussion of broad monetary policy strategy issues",
  so 2027 has seven decision days (see ``CANCELLED_RELEASES``). "Each
  meeting date is tentative until confirmed at the meeting immediately
  preceding it."
* CPI -- release dates of the Consumer Price Index news release, from the
  BLS release archive https://www.bls.gov/bls/news-release/cpi.htm and the
  2026 schedule https://www.bls.gov/schedule/news_release/cpi.htm (read
  from the Internet Archive copies of 2026-11-27 / 2026-12-13 / 2026-12-20;
  bls.gov refused automated clients then). The October 2025
  CPI was never published (federal shutdown): September 2025 CPI came out
  2025-10-24 and November's on 2025-12-18, so 2025 has 11 releases. 2027
  (the December 2026 to November 2027 CPI) is the same schedule page, read
  from bls.gov on 2026-12-23 and matching the "Schedule of Selected
  Releases 2027" https://www.bls.gov/schedule/2027/home.htm (last modified
  2026-11-09).
* NFP -- release dates of "The Employment Situation", from
  https://www.bls.gov/bls/news-release/empsit.htm (Internet Archive copy of
  2026-12-20). No separate October 2025
  report was published: September's came out 2025-11-20 and the combined
  October/November report 2025-12-16, so 2025 has 11 releases. Releases that
  fell on a market holiday's eve are the published dates (2025-07-03,
  2026-07-02), not the first Friday. 2027 (the December 2026 to November
  2027 reports) is the schedule https://www.bls.gov/schedule/news_release/empsit.htm,
  read on 2026-12-23 and matching the 2027 schedule above.
* FOMC / CPI / NFP end with 2027: the publishers list no 2028 date yet
  (except the FOMC meeting of January 25-26, 2028), so a 2028 session is
  outside the coverage (handled as below). The 2027 dates are scheduled,
  not yet held: a date the publisher moves (as in the 2025 shutdown) needs
  an update here.
* Market holidays 2022-2027 -- NYSE holiday calendar
  (https://www.nyse.com/markets/hours-calendars, Internet Archive copies of
  2022-06-01, 2025-03-05 and 2026-01-01), plus the 2025-01-09 closure for the
  national day of mourning for President Carter (ICE press release "The New
  York Stock Exchange to Close Markets on January 9 ..."; the holiday table
  does not list one-off closures). Listing it only keeps that day out of the
  blackout list, which is harmless either way.
* Monthly OpEx -- computed: the third Friday of each month, or the business
  day before it when that Friday is a market holiday (2022-04-14, 2025-04-17,
  2026-06-18, 2027-06-17). Quad witching is the March/June/September/
  December OpEx.

Outside the coverage a blackout cannot be honoured. While an event blackout
is on, the generator emits a guard for such sessions (see
:func:`event_coverage`): by default the session is skipped (fail closed,
``OUTSIDE_EVENT_CALENDAR=SKIP_SESSION``) or, with ``TRADE``, it trades
without the blackout; either way the strategy logs ``event_calendar_gap``
once per session, and validation warns while the coverage ends within
``param_catalog.CALENDAR_WARNING_DAYS`` days. A blackout of N days before an
event cannot be honoured for the last N days of the data (the next event is
not bundled yet), so the covered span shrinks by the window
(:func:`event_coverage`). :func:`load_calendar_from_csv` adds dates (columns
``date,event``) for callers that need more.

The window semantics match the WhisperTrades guide: *days before* and *days
after* are calendar days around the event day; only market sessions are ever
listed. A definition sets a window per event (:func:`blackout_windows`) in the
WhisperTrades form -- ``AVOID_FOMC`` with ``FOMC_DAYS_BEFORE`` /
``FOMC_DAYS_AFTER`` ("Avoid 1 day before to 0 days after FOMC"; 0 / 0 is the
event day only) -- or with the symmetric shorthand ``FOMC_AVOIDANCE_DAYS=N``
(N days before to N days after, 0 = off); the same for CPI and NFP.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Optional

from .schedule import parse_days_of_week

#: First and last day the bundled FOMC / CPI / NFP dates cover.
COVERAGE_START = "2022-01-01"
COVERAGE_END = "2027-12-31"
#: Last day of the bundled market holidays (and so of computable OpEx days).
HOLIDAYS_END = "2027-12-31"


def _dates(text: str) -> frozenset[str]:
    return frozenset(text.split())


#: FOMC policy-decision days (federalreserve.gov, see module docstring).
KNOWN_FOMC = _dates("""
    2022-01-26 2022-03-16 2022-05-04 2022-06-15 2022-07-27 2022-09-21 2022-11-02 2022-12-14
    2023-02-01 2023-03-22 2023-05-03 2023-06-14 2023-07-26 2023-09-20 2023-11-01 2023-12-13
    2024-01-31 2024-03-20 2024-05-01 2024-06-12 2024-07-31 2024-09-18 2024-11-07 2024-12-18
    2025-01-29 2025-03-19 2025-05-07 2025-06-18 2025-07-30 2025-09-17 2025-10-29 2025-12-10
    2026-01-28 2026-03-18 2026-04-29 2026-06-17 2026-07-29 2026-09-16 2026-10-28 2026-12-09
    2027-01-27 2027-03-17 2027-04-28 2027-06-09 2027-07-28 2027-09-15 2027-11-17
""")

#: CPI news-release days (bls.gov, see module docstring).
KNOWN_CPI = _dates("""
    2022-01-12 2022-02-10 2022-03-10 2022-04-12 2022-05-11 2022-06-10
    2022-07-13 2022-08-10 2022-09-13 2022-10-13 2022-11-10 2022-12-13
    2023-01-12 2023-02-14 2023-03-14 2023-04-12 2023-05-10 2023-06-13
    2023-07-12 2023-08-10 2023-09-13 2023-10-12 2023-11-14 2023-12-12
    2024-01-11 2024-02-13 2024-03-12 2024-04-10 2024-05-15 2024-06-12
    2024-07-11 2024-08-14 2024-09-11 2024-10-10 2024-11-13 2024-12-11
    2025-01-15 2025-02-12 2025-03-12 2025-04-10 2025-05-13 2025-06-11
    2025-07-15 2025-08-12 2025-09-11 2025-10-24 2025-12-18
    2026-01-13 2026-02-13 2026-03-11 2026-04-10 2026-05-12 2026-06-10
    2026-07-14 2026-08-12 2026-09-11 2026-10-14 2026-11-10 2026-12-10
    2027-01-13 2027-02-11 2027-03-10 2027-04-13 2027-05-12 2027-06-10
    2027-07-14 2027-08-11 2027-09-14 2027-10-14 2027-11-10 2027-12-10
""")

#: Employment Situation (NFP) release days (bls.gov, see module docstring).
KNOWN_NFP = _dates("""
    2022-01-07 2022-02-04 2022-03-04 2022-04-01 2022-05-06 2022-06-03
    2022-07-08 2022-08-05 2022-09-02 2022-10-07 2022-11-04 2022-12-02
    2023-01-06 2023-02-03 2023-03-10 2023-04-07 2023-05-05 2023-06-02
    2023-07-07 2023-08-04 2023-09-01 2023-10-06 2023-11-03 2023-12-08
    2024-01-05 2024-02-02 2024-03-08 2024-04-05 2024-05-03 2024-06-07
    2024-07-05 2024-08-02 2024-09-06 2024-10-04 2024-11-01 2024-12-06
    2025-01-10 2025-02-07 2025-03-07 2025-04-04 2025-05-02 2025-06-06
    2025-07-03 2025-08-01 2025-09-05 2025-11-20 2025-12-16
    2026-01-09 2026-02-11 2026-03-06 2026-04-03 2026-05-08 2026-06-05
    2026-07-02 2026-08-07 2026-09-04 2026-10-02 2026-11-06 2026-12-04
    2027-01-08 2027-02-05 2027-03-05 2027-04-02 2027-05-07 2027-06-04
    2027-07-02 2027-08-06 2027-09-03 2027-10-08 2027-11-05 2027-12-03
""")

#: Releases that did not happen, or by the publisher's schedule will not
#: (documented so a coverage check can tell a cancelled release from a
#: missing date).
CANCELLED_RELEASES = {
    "CPI": ("2025-10",),  # October 2025 CPI not published (shutdown)
    "NFP": ("2025-10",),  # October 2025 Employment Situation folded into November's
    "FOMC": ("2027-10",),  # the 2027-10-26/27 meeting announces no policy decision
}

#: NYSE full-day closures (see module docstring). 2022-01-01 fell on a
#: Saturday and was not observed.
MARKET_HOLIDAYS = _dates("""
    2022-01-17 2022-02-21 2022-04-15 2022-05-30 2022-06-20 2022-07-04 2022-09-05
    2022-11-24 2022-12-26
    2023-01-02 2023-01-16 2023-02-20 2023-04-07 2023-05-29 2023-06-19 2023-07-04
    2023-09-04 2023-11-23 2023-12-25
    2024-01-01 2024-01-15 2024-02-19 2024-03-29 2024-05-27 2024-06-19 2024-07-04
    2024-09-02 2024-11-28 2024-12-25
    2025-01-01 2025-01-09 2025-01-20 2025-02-17 2025-04-18 2025-05-26 2025-06-19
    2025-07-04 2025-09-01 2025-11-27 2025-12-25
    2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25 2026-06-19 2026-07-03
    2026-09-07 2026-11-26 2026-12-25
    2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 2027-06-18 2027-07-05
    2027-09-06 2027-11-25 2027-12-24
""")
#: Kept for callers of the previous module surface.
_MARKET_HOLIDAYS = MARKET_HOLIDAYS

#: Platform weekday numbering: Monday=0 .. Sunday=6.
WEEKDAY_ISO = {"M": 0, "T": 1, "W": 2, "R": 3, "F": 4, "S": 5, "U": 6}

_OPEX_YEARS = range(2022, 2028)


def _parse_date(value: str) -> date:
    """Parse ``YYYY-MM-DD`` (or an ISO datetime) into a date."""
    text = str(value).strip()
    if not text:
        raise ValueError("empty date")
    if "T" in text:
        text = text.split("T", 1)[0]
    return datetime.strptime(text, "%Y-%m-%d").date()


def third_friday(year: int, month: int) -> date:
    """The third Friday of a month."""
    first = date(year, month, 1)
    offset = (4 - first.weekday()) % 7  # weekday(): Monday=0 .. Friday=4
    return first + timedelta(days=offset + 14)


def is_market_day(day: date) -> bool:
    """Weekday that is not a bundled market holiday."""
    return day.weekday() < 5 and day.isoformat() not in MARKET_HOLIDAYS


def opex_day(year: int, month: int) -> date:
    """Monthly options expiration: the third Friday, or the session before it on a holiday."""
    day = third_friday(year, month)
    while not is_market_day(day):
        day -= timedelta(days=1)
    return day


def monthly_opex(start_year: int = 2022, end_year: int = 2027) -> set[str]:
    """Monthly OpEx days (holiday-shifted) across a year range (holidays are bundled to 2027)."""
    return {opex_day(y, m).isoformat() for y in range(start_year, end_year + 1) for m in range(1, 13)}


def quad_witching(start_year: int = 2022, end_year: int = 2027) -> set[str]:
    """March / June / September / December OpEx days."""
    return {opex_day(y, m).isoformat() for y in range(start_year, end_year + 1) for m in (3, 6, 9, 12)}


KNOWN_QUAD_WITCHING = frozenset(quad_witching())

#: Event -> (first, last) day its bundled dates cover.
_EVENT_COVERAGE = {
    "FOMC": (COVERAGE_START, COVERAGE_END),
    "CPI": (COVERAGE_START, COVERAGE_END),
    "NFP": (COVERAGE_START, COVERAGE_END),
    "OPEX": (COVERAGE_START, HOLIDAYS_END),
}


def event_coverage(events: Iterable[str],
                   windows: Optional[dict[str, tuple[int, int]]] = None) -> Optional[tuple[str, str]]:
    """The span of session dates whose blackout is fully known for every one of ``events``.

    ``None`` when no event is given. ``windows`` maps an event to its
    ``(days before, days after)`` window: a session ``d`` is inside a window
    of an event on day ``x`` when ``x - before <= d <= x + after``, so ``d``
    can only be classified when every event day in ``d - after .. d + before``
    is bundled; the span shrinks by those margins (a 7-day pre-event window
    cannot be honoured for the last 7 days of the data).
    """
    spans = []
    for event in events:
        key = event.upper()
        if key not in _EVENT_COVERAGE:
            continue
        first, last = _EVENT_COVERAGE[key]
        before, after = (windows or {}).get(key, (0, 0))
        spans.append(((_parse_date(first) + timedelta(days=max(after, 0))).isoformat(),
                      (_parse_date(last) - timedelta(days=max(before, 0))).isoformat()))
    if not spans:
        return None
    return max(s for s, _ in spans), min(e for _, e in spans)


@dataclass
class EconomicCalendar:
    """Event calendar keyed by ISO date."""

    events: dict[str, set[str]] = field(default_factory=dict)
    market_holidays: set[str] = field(default_factory=set)
    #: event -> dates (FOMC, CPI, NFP, OPEX)
    event_days: dict[str, set[str]] = field(default_factory=dict)

    @classmethod
    def bundled(cls) -> "EconomicCalendar":
        """The calendar shipped with the backtester (see the module docstring)."""
        opex = monthly_opex()
        events: dict[str, set[str]] = {
            "FOMC": set(KNOWN_FOMC),
            "CPI": set(KNOWN_CPI),
            "NFP": set(KNOWN_NFP),
            "QUAD_WITCHING": set(KNOWN_QUAD_WITCHING),
            "MONTHLY_OPEX": set(opex),
            "MARKET_HOLIDAY": set(MARKET_HOLIDAYS),
        }
        cal = cls(events=events, market_holidays=set(MARKET_HOLIDAYS))
        cal.event_days = {
            "FOMC": set(KNOWN_FOMC),
            "CPI": set(KNOWN_CPI),
            "NFP": set(KNOWN_NFP),
            "OPEX": set(opex),
        }
        return cal

    def add_event(self, name: str, day: date | str) -> None:
        """Record that ``day`` is an occurrence of event ``name``."""
        key = day.isoformat() if isinstance(day, date) else _parse_date(day).isoformat()
        self.events.setdefault(name.upper(), set()).add(key)
        self.event_days.setdefault(name.upper(), set()).add(key)

    def is_market_day(self, day: date | str) -> bool:
        """True when the market is open (weekday and not a holiday)."""
        d = day if isinstance(day, date) else _parse_date(day)
        return d.weekday() < 5 and d.isoformat() not in self.market_holidays

    def days_from_event(self, day: date | str, event: str) -> Optional[int]:
        """Signed calendar-day offset from the nearest occurrence of ``event`` (None if none)."""
        d = day if isinstance(day, date) else _parse_date(day)
        occurrences = self.event_days.get(event.upper())
        if not occurrences:
            return None
        best: Optional[int] = None
        for iso in occurrences:
            delta = (d - _parse_date(iso)).days
            if best is None or abs(delta) < abs(best):
                best = delta
        return best

    def avoid_window(self, day: date | str, *, before: int, after: int, event: str) -> bool:
        """True when ``day`` is within ``before`` days before .. ``after`` days after an ``event`` day."""
        d = day if isinstance(day, date) else _parse_date(day)
        for iso in self.event_days.get(event.upper(), set()):
            event_day = _parse_date(iso)
            if event_day - timedelta(days=max(before, 0)) <= d <= event_day + timedelta(days=max(after, 0)):
                return True
        return False

    def avoidance_days(self, *, event: str, before: int, after: int) -> list[str]:
        """ISO dates making up the avoidance windows of ``event`` (event days included)."""
        out: set[str] = set()
        for iso in self.event_days.get(event.upper(), set()):
            event_day = _parse_date(iso)
            for offset in range(-max(before, 0), max(after, 0) + 1):
                out.add((event_day + timedelta(days=offset)).isoformat())
        return sorted(out)


@lru_cache(maxsize=1)
def default_calendar() -> EconomicCalendar:
    """Cached bundled calendar."""
    return EconomicCalendar.bundled()


def load_calendar_from_csv(path: str | Path) -> EconomicCalendar:
    """The bundled calendar plus the ``date,event`` rows of a CSV file."""
    cal = EconomicCalendar.bundled()
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            raw_date = (row.get("date") or "").strip()
            raw_event = (row.get("event") or "").strip()
            if raw_date and raw_event:
                cal.add_event(raw_event, raw_date)
    return cal


#: Events a definition can black out with a days-before / days-after window.
BLACKOUT_EVENTS = ("FOMC", "CPI", "NFP")

#: Longest window, in calendar days, on either side of an event.
MAX_BLACKOUT_DAYS = 7


def _flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1", "on")
    return False


def _days(p: dict, name: str, fatal: list[str]) -> int:
    """A whole number of days 0..MAX_BLACKOUT_DAYS (absent = 0); a bad value is reported."""
    raw = p.get(name)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return 0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = float("nan")
    if isinstance(raw, bool) or not value == value or value < 0 or value != int(value) \
            or value > MAX_BLACKOUT_DAYS:
        fatal.append("%s=%r must be a whole number of days from 0 to %d." % (name, raw, MAX_BLACKOUT_DAYS))
        return 0
    return int(value)


def blackout_windows(p: dict) -> tuple[dict[str, tuple[int, int]], bool, list[str], list[str]]:
    """``(windows, opex, fatal, dead)``: the event blackouts a definition sets.

    ``windows`` maps each blacked-out event (FOMC / CPI / NFP) to its
    ``(days before, days after)`` window: ``AVOID_<EVENT>=true`` with
    ``<EVENT>_DAYS_BEFORE`` / ``<EVENT>_DAYS_AFTER`` (WhisperTrades "Avoid B
    days before to A days after"; 0 / 0 is the event day only), or the
    symmetric ``<EVENT>_AVOIDANCE_DAYS=N`` (N before and after, 0 = off).
    Both forms on one event are fatal (which one was meant is unknown);
    before/after days without the switch have no effect. ``opex`` is the
    OpEx blackout (``OPEX_AVOIDANCE_DAYS`` 1). The one reader used by the
    generator, validation and the calendar heads-up.
    """
    windows: dict[str, tuple[int, int]] = {}
    fatal: list[str] = []
    dead: list[str] = []
    for event in BLACKOUT_EVENTS:
        symmetric = _days(p, "%s_AVOIDANCE_DAYS" % event, fatal)
        before = _days(p, "%s_DAYS_BEFORE" % event, fatal)
        after = _days(p, "%s_DAYS_AFTER" % event, fatal)
        if _flag(p.get("AVOID_%s" % event)):
            if symmetric:
                fatal.append("AVOID_%s and %s_AVOIDANCE_DAYS=%d are two %s blackouts: set the window with "
                             "%s_DAYS_BEFORE / %s_DAYS_AFTER, or use %s_AVOIDANCE_DAYS alone (N days before "
                             "to N days after)." % (event, event, symmetric, event, event, event, event))
            windows[event] = (before, after)
            continue
        if before or after:
            names = [n for n, v in (("%s_DAYS_BEFORE" % event, before), ("%s_DAYS_AFTER" % event, after)) if v]
            dead.append("%s %s no effect without AVOID_%s=true (the %s blackout switch)."
                        % (", ".join(names), "has" if len(names) == 1 else "have", event, event))
        if symmetric:
            windows[event] = (symmetric, symmetric)
    opex_raw = p.get("OPEX_AVOIDANCE_DAYS")
    opex = False
    if opex_raw is not None and not (isinstance(opex_raw, str) and not opex_raw.strip()):
        try:
            value = float(opex_raw)
        except (TypeError, ValueError):
            value = float("nan")
        if isinstance(opex_raw, bool) or value not in (0.0, 1.0):
            fatal.append("OPEX_AVOIDANCE_DAYS=%r must be 0 (off) or 1 (no entry on monthly OpEx days)."
                         % (opex_raw,))
        else:
            opex = value == 1.0
    return windows, opex, fatal, dead


_WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def blackout_weekday_report(p: dict, days: Optional[Iterable[int]] = None,
                            calendar: Optional[EconomicCalendar] = None) -> list[str]:
    """A heads-up for event blackouts that never fall on an allowed weekday.

    Event windows are calendar days around the event day, so with a
    restricted DAYS_OF_WEEK a window can miss every allowed session (a
    Monday-only bot with "1 day before to 0 after FOMC": FOMC decisions are
    on Tuesdays to Thursdays). For each blackout of :func:`blackout_windows`
    the market sessions of its windows inside the bundled coverage are
    checked against ``days`` (platform numbering, Monday=0; default: the
    definition's DAYS_OF_WEEK). The blackout is not inert -- outside the
    bundled dates OUTSIDE_EVENT_CALENDAR still decides whether a session
    trades -- so this is a heads-up, never a "no effect" warning, and
    generation is unchanged. Every such blackout is named in one message
    (the setting by its catalog label, the key in parentheses). An
    unreadable setting returns nothing (validation reports it).
    """
    from ..param_catalog import setting_text

    windows, opex, fatal, _ = blackout_windows(p)
    if fatal or not (windows or opex):
        return []
    if days is None:
        days = parse_days_of_week(p.get("DAYS_OF_WEEK", "MTWRF"))
        if days is None:
            return []
    allowed = sorted(set(days))
    cal = calendar or default_calendar()
    missing: list[str] = []
    events: list[tuple[str, tuple[int, int]]] = list(windows.items()) + ([("OPEX", (0, 0))] if opex else [])
    for event, (before, after) in events:
        if event == "OPEX":
            dates: Iterable[str] = cal.event_days.get("OPEX", set())
            span = event_coverage(["OPEX"])
            setting = "%s, the monthly OpEx days" % setting_text("OPEX_AVOIDANCE_DAYS")
        else:
            dates = cal.avoidance_days(event=event, before=before, after=after)
            span = event_coverage([event], {event: (before, after)})
            window = ("the event day only" if before == after == 0 else
                      "%d day%s before / %d after" % (before, "" if before == 1 else "s", after))
            if _flag(p.get("AVOID_%s" % event)):
                setting = "%s, %s" % (setting_text("AVOID_%s" % event), window)
            else:
                setting = "%s = %d" % (setting_text("%s_AVOIDANCE_DAYS" % event), before)
        if span is None:
            continue
        hits = [d for d in dates if cal.is_market_day(d) and span[0] <= d <= span[1]
                and _parse_date(d).weekday() in allowed]
        if not hits:
            missing.append((setting, span))
    if not missing:
        return []
    weekdays = ", ".join(_WEEKDAY_NAMES[d] for d in allowed)
    guard = ("Outside those dates %s still decides whether a session trades."
             % setting_text("OUTSIDE_EVENT_CALENDAR"))
    if len(missing) == 1:
        setting, span = missing[0]
        return ["%s, never falls on an allowed weekday (%s) in the bundled event dates (%s to %s), so it blocks "
                "no session there. %s" % (setting, weekdays, span[0], span[1], guard)]
    return ["These event blackouts never fall on an allowed weekday (%s) in the bundled event dates, so they "
            "block no session there: %s. %s" % (
                weekdays, "; ".join("%s (%s to %s)" % (setting, span[0], span[1]) for setting, span in missing),
                guard)]


@dataclass(frozen=True)
class TradingDayClassifier:
    """What the generator renders into Starlark for the day filter.

    ``weekdays`` is in platform numbering (Monday=0); ``event_off_dates`` are
    the market sessions inside an avoidance window; ``coverage`` is the span
    of dates the enabled blackouts are known for (None when none is enabled).
    """

    weekdays: tuple[int, ...]
    gate_off_dates: tuple[str, ...] = ()
    event_off_dates: tuple[str, ...] = ()
    coverage: Optional[tuple[str, str]] = None
    #: a session outside ``coverage`` trades (without the blackout) instead of being skipped
    trade_outside_coverage: bool = False

    def covers(self, day: date | str) -> bool:
        """``day`` is inside the span the enabled blackouts are known for (or none is enabled)."""
        iso = (day if isinstance(day, date) else _parse_date(day)).isoformat()
        return self.coverage is None or self.coverage[0] <= iso <= self.coverage[1]

    def is_allowed(self, day: date | str) -> bool:
        d = day if isinstance(day, date) else _parse_date(day)
        iso = d.isoformat()
        if d.weekday() not in self.weekdays or iso in self.gate_off_dates or iso in self.event_off_dates:
            return False
        if not self.covers(d) and not self.trade_outside_coverage:
            return False
        return True

    def starlark_weekday_list(self) -> str:
        """The weekday mask as a Starlark list literal."""
        return "[" + ", ".join(str(w) for w in self.weekdays) + "]"

    def starlark_date_set(self, values: Iterable[str]) -> str:
        """A set of ISO dates as a Starlark list literal."""
        return "[" + ", ".join('"%s"' % v for v in sorted(set(values))) + "]"


def build_classifier(
    days_of_week: Any = "MTWRF",
    calendar: Optional[EconomicCalendar] = None,
    *,
    fomc_before: int = 0,
    fomc_after: int = 0,
    cpi_before: int = 0,
    cpi_after: int = 0,
    nfp_before: int = 0,
    nfp_after: int = 0,
    opex_off: bool = False,
    trade_outside_coverage: bool = False,
    events: Optional[dict[str, tuple[int, int]]] = None,
) -> TradingDayClassifier:
    """Build a classifier from WhisperTrades-style avoidance settings.

    ``events`` maps an event (FOMC / CPI / NFP) to its ``(days before, days
    after)`` window; an event listed there is blacked out even with a
    ``(0, 0)`` window (the event day itself, WhisperTrades "Avoid 0 days
    before to 0 days after"). The ``*_before`` / ``*_after`` keywords are
    the older form, on when either is non-zero.

    ``days_of_week`` is anything :func:`backend.signals.schedule.parse_days_of_week`
    accepts (``"MTWRF"``, ``["Monday", "Friday"]``, ``"MON,WED"`` ...); an
    invalid value raises ``ValueError`` instead of being guessed at.
    ``trade_outside_coverage`` lets sessions outside the bundled event dates
    trade without the blackout (default: they are skipped).
    """
    cal = calendar or default_calendar()
    weekdays = parse_days_of_week(days_of_week)
    if weekdays is None:
        raise ValueError("DAYS_OF_WEEK %r is not a list of weekdays" % (days_of_week,))

    event_off: set[str] = set()
    enabled: list[str] = []
    windows: dict[str, tuple[int, int]] = {}
    chosen = {k.upper(): (int(v[0]), int(v[1])) for k, v in (events or {}).items()}
    for event, before, after in (("FOMC", fomc_before, fomc_after), ("CPI", cpi_before, cpi_after),
                                 ("NFP", nfp_before, nfp_after)):
        on = event in chosen
        if on:
            before, after = chosen[event]
        if on or before or after:
            enabled.append(event)
            windows[event] = (before, after)
            event_off |= set(cal.avoidance_days(event=event, before=before, after=after))
    if opex_off:
        enabled.append("OPEX")
        event_off |= set(cal.event_days.get("OPEX", set()))

    # Only market sessions are listed (holidays never trade anyway).
    event_off = {d for d in event_off if cal.is_market_day(d)}
    coverage = event_coverage(enabled, windows)
    if coverage is not None:
        event_off = {d for d in event_off if coverage[0] <= d <= coverage[1]}
    return TradingDayClassifier(
        weekdays=tuple(weekdays),
        event_off_dates=tuple(sorted(event_off)),
        coverage=coverage,
        trade_outside_coverage=bool(trade_outside_coverage),
    )
