"""Clock times and weekdays of a strategy definition (one parser for each).

Every time parameter (ENTRY_TIME_*, ORB_*, LOWER_/UPPER_* windows) and every
DAYS_OF_WEEK value goes through these functions: the catalog canonicalises
and validates with them and the generator reads them, so a value means the
same thing everywhere.

Clock times are US/Eastern session times. Accepted forms:

* ``HH:MM`` / ``H:MM`` 24-hour (``"15:30"``), optionally with ``:00`` seconds;
* 12-hour with a suffix: ``"3:55 PM"``, ``"3:55pm"``, ``"3 PM"``, ``"9:45 a.m."``;
* WhisperTrades' 12-hour form without a suffix for the afternoon hours 1-3
  (``"03:56"`` is 15:56), the only reading of such a time inside the session.

Anything else is rejected (``None``) rather than guessed: ``"08:45"`` is not
a session time (it used to become 20:45), ``"12:00:30"`` is not on a minute,
and a time outside the platform's 09:31-15:59 entry window is out of range.
``09:30`` (the opening bell) is accepted as 09:31, the first minute the
platform allows: the canonical form keeps the time as written (``09:30``),
:func:`parse_clock_time` reads it as 09:31 and :func:`clock_clamp` reports
the move, so validation can warn about it (naming both times).
"""

from __future__ import annotations

import re
from typing import Any, Optional

#: First / last minute of day the platform accepts in PLATFORM_ENTRY_WINDOW.
SESSION_FIRST_MIN = 9 * 60 + 31
SESSION_LAST_MIN = 15 * 60 + 59
_OPEN_BELL_MIN = 9 * 60 + 30

_TIME_RE = re.compile(
    r"^(?P<h>\d{1,2})(?::(?P<m>\d{2})(?::(?P<s>\d{2}))?)?(?:\s*(?P<ampm>[ap])\.?\s*m?\.?)?$"
)


def _written_minute(value: Any) -> Optional[int]:
    """Minute of day a clock time names as written (no session clamp or range), or ``None``."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    match = _TIME_RE.match(text)
    if match is None:
        return None
    hour = int(match.group("h"))
    minute = int(match.group("m") or 0)
    if match.group("m") is None and match.group("ampm") is None:
        return None  # a bare number is not a time
    if match.group("s") not in (None, "00"):
        return None  # the platform window is minute-granular
    if minute > 59:
        return None
    ampm = match.group("ampm")
    if ampm is not None:
        if not 1 <= hour <= 12:
            return None
        if ampm == "p" and hour != 12:
            hour += 12
        elif ampm == "a" and hour == 12:
            hour = 0
    elif 1 <= hour <= 3:
        # WhisperTrades writes afternoon times without AM/PM ("03:56" = 3:56 PM);
        # 1-3 o'clock in the morning is never a session time.
        hour += 12
    if hour > 23:
        return None
    return hour * 60 + minute


def parse_clock_time(value: Any) -> Optional[int]:
    """Minute of day (ET) of a session clock time, or ``None`` when invalid.

    See the module docstring for the accepted forms. The result is always
    within 09:31-15:59 (``SESSION_FIRST_MIN`` .. ``SESSION_LAST_MIN``):
    09:30 is read as 09:31 (see :func:`clock_clamp`).
    """
    total = _written_minute(value)
    if total is None:
        return None
    if total == _OPEN_BELL_MIN:
        return SESSION_FIRST_MIN
    if not SESSION_FIRST_MIN <= total <= SESSION_LAST_MIN:
        return None
    return total


def clock_clamp(value: Any) -> Optional[tuple[int, int]]:
    """``(minute written, minute used)`` when a session time is read as another minute, else ``None``.

    The one such case is the opening bell: 09:30 is read as 09:31, the first
    minute the platform allows.
    """
    used = parse_clock_time(value)
    written = _written_minute(value)
    if used is None or written is None or used == written:
        return None
    return written, used


def format_clock(minute_of_day: int) -> str:
    """``HH:MM`` for a minute of day."""
    return "%02d:%02d" % (minute_of_day // 60, minute_of_day % 60)


def canonical_clock_time(value: Any) -> Any:
    """``HH:MM`` of a valid session time as written; any other value unchanged (validation reports it).

    ``"9:30 AM"`` becomes ``"09:30"``, not ``"09:31"``: the time is read as
    09:31 (:func:`parse_clock_time`), and keeping what was written lets every
    validation of the stored definition warn that it was moved
    (:func:`clock_clamp`) instead of the move happening silently.
    """
    minute = parse_clock_time(value)
    return value if minute is None else format_clock(_written_minute(value))


#: Platform weekday numbering, Monday=0 .. Sunday=6 (PLATFORM_ENTRY_WINDOW "days").
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

#: Whole-word day tokens: full names, 3-letter and common 4/5-letter
#: abbreviations, and the 2-letter forms (MO TU WE TH FR SA SU).
_DAY_TOKENS: dict[str, int] = {}
for _i, _name in enumerate(WEEKDAY_NAMES):
    _DAY_TOKENS[_name.upper()] = _i
    _DAY_TOKENS[_name[:3].upper()] = _i
    _DAY_TOKENS[_name[:2].upper()] = _i
_DAY_TOKENS.update({"TUES": 1, "WEDS": 2, "THUR": 3, "THURS": 3})

#: WhisperTrades compact letters (R = Thursday, U = Sunday): "MTWRF", "MWF", "TRF".
_DAY_LETTERS = {"M": 0, "T": 1, "W": 2, "R": 3, "F": 4, "S": 5, "U": 6}

_DAY_SPLIT = re.compile(r"[\s,;/|+]+")


def days_of_week_report(value: Any) -> tuple[Optional[list[int]], Optional[str]]:
    """``(sorted unique platform weekday numbers, None)`` or ``(None, why it is invalid)``.

    Accepts a list or a string of tokens separated by spaces, commas, ``;``,
    ``/``, ``|`` or ``+``. Each token is a day name or abbreviation
    (``"Thursday"``, ``"THU"``, ``"Thurs"``, ``"TH"``), matched as a whole
    word first, or else a run of WhisperTrades letters (``"MTWRF"``,
    ``"TRF"``). A token that is neither (``"XYZ"``, ``"Fridays"``) makes the
    whole value invalid instead of being letter-scanned ("Friday" used to
    decode as Friday + Thursday from its F and R).

    A letter that names a day the value already names is refused as
    ambiguous: in "MTWTF" (the US abbreviation) or "TTF" the second T is
    meant as Thursday, but the WhisperTrades letter T is Tuesday (R is
    Thursday), so silently de-duplicating would drop Thursday.
    """
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        return None, "not a list of weekdays"
    named: list[int] = []
    lettered: list[str] = []
    seen_token = False
    for item in items:
        if not isinstance(item, str):
            return None, "not a list of weekdays"
        for token in _DAY_SPLIT.split(item.strip()):
            if not token:
                continue
            seen_token = True
            key = token.upper().rstrip(".")
            if key in _DAY_TOKENS:
                named.append(_DAY_TOKENS[key])
            elif key and all(c in _DAY_LETTERS for c in key):
                lettered.extend(key)
            else:
                return None, "%r is not a day name or a run of WhisperTrades day letters" % (token,)
    if not seen_token:
        return None, "no weekday given"
    for letter in sorted(set(lettered), key=lettered.index):
        day = _DAY_LETTERS[letter]
        if lettered.count(letter) > 1 or day in named:
            return None, (
                "ambiguous: the day letter %s stands for %s and appears twice (WhisperTrades letters "
                "are M T W R F, R = Thursday: write \"MTWRF\", or use day names such as \"Tue, Thu\")"
                % (letter, WEEKDAY_NAMES[day])
            )
    return sorted(set(named) | {_DAY_LETTERS[c] for c in lettered}), None


def parse_days_of_week(value: Any) -> Optional[list[int]]:
    """Sorted unique platform weekday numbers of a DAYS_OF_WEEK value, or ``None``.

    ``None`` for any value :func:`days_of_week_report` refuses (unknown
    tokens, ambiguous repeated day letters such as "MTWTF" / "TTF").
    """
    return days_of_week_report(value)[0]


def canonical_days_of_week(value: Any) -> Any:
    """Sorted unique full day names for a valid value; any other value unchanged."""
    days = parse_days_of_week(value)
    return value if days is None else [WEEKDAY_NAMES[d] for d in days]


__all__ = [
    "SESSION_FIRST_MIN",
    "SESSION_LAST_MIN",
    "WEEKDAY_NAMES",
    "canonical_clock_time",
    "canonical_days_of_week",
    "clock_clamp",
    "days_of_week_report",
    "format_clock",
    "parse_clock_time",
    "parse_days_of_week",
]
