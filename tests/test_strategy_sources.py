"""Source fidelity and form of the canonical strategy set.

``samples/strategies_import.json`` is the canonical 0DTE SPX strategy set. Every
entry is derived by hand from the WhisperTrades / specification document it
cites in ``source``; entries that cannot be expressed as a same-day SPX
strategy on the 0dtespx platform are listed under ``excluded`` with a reason.
``samples/*.json`` are generated from it by ``scripts/build_sample_strategies.py``.

What a definition *does* is checked by ``tests/test_strategy_set.py`` (it runs
the generated code in the harness). This module checks that each definition
is the one its source describes and that the files are in canonical form:

* JSON and schema: required fields, no ``starlark_code``, ASCII-only files
  (non-ASCII written as ``\\u`` escapes, so no reader encoding can mojibake a
  name), no mojibake markers, unique ids across every file.
* Form (:func:`lint_definition`): canonical ``backend.param_catalog`` names
  (no aliases, no legacy or platform-unavailable parameters), plain values in
  the catalog's spelling and range, the definition equal to its canonical
  form, the window, STRUCTURE and entry count written out, whole-percent
  exits, settings that are off omitted; and ``validate_definition`` accepts
  it with nothing reported as having no effect.
* Sources: the cited document and heading exist, the quote is inside the
  section, and every value is checked against the source:
  - WhisperTrades IRA tables and bot-settings ``Raw:`` strings: every setting
    is re-derived from the document and compared with the definition (no
    missing, changed or invented values);
  - the specification's starter strategy: compared with the JSON example in
    SPX_Backtester/backtester_prompt.md;
  - entries built from prose / sweep tables (mechanical, 50-strategies,
    improvements docs): compared with the hand-kept ``HAND_BUILT`` fixture,
    whose values are tied to quotes that must be in the cited section, to
    sweep-table rows they must lie inside, or to an explicit reason for a
    chosen value.
  Settings that cannot be expressed must be listed in ``unsupported``.
* Coverage: every same-day unit of the source documents (IRA section,
  bot-settings ``Raw:`` string, mechanical strategy, 0DTE row of the
  50-strategies tables, SPX strategy of the improvements doc) is either kept or
  listed under ``excluded``, and an exclusion's category agrees with its source.
* Samples: identical to a fresh regeneration, parameters equal to the
  canonical entry, sweeps inside the source's (or the specification's) range.
* Bundled market data: daily SMA, IV rank and EMA crossover definitions embed
  bundled data (always on, private backtesting only); exactly those
  definitions carry the licence header, and each says so in its notes.

The mutation tests below (``SELF_TESTS`` / ``FIXTURE_TESTS``) prove that each
audited defect class is caught.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Optional

import pytest

from backend.param_catalog import (
    ALL_PARAMS,
    _PARAM_ALIASES,
    canonicalise_definition,
    definition_warnings,
    normalise_param_value,
    validate_definition,
    validate_param_value,
)

ROOT = Path(__file__).resolve().parents[1]
CANONICAL = ROOT / "samples" / "strategies_import.json"
SAMPLES_DIR = ROOT / "samples"
BUILD_SCRIPT = ROOT / "scripts" / "build_sample_strategies.py"

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
PLATFORM_OPEN = "09:31"
PLATFORM_LAST = "15:59"
#: Defined-risk wing added to WhisperTrades naked shorts (IRA bots' $0.05 convention).
NAKED_WING_PREMIUM = 0.05


@lru_cache(maxsize=1)
def sample_builder():
    """``scripts/build_sample_strategies.py`` as a module (it owns ``SAMPLE_FILES``)."""
    spec = importlib.util.spec_from_file_location("build_sample_strategies", BUILD_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_canonical(path: Path = CANONICAL) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)

    def err(self, where: str, msg: str) -> None:
        self.errors.append(f"{where}: {msg}")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text)).strip()


def _clock(text: str) -> Optional[int]:
    m = re.fullmatch(r"(\d{2}):(\d{2})", str(text))
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        return None
    return h * 60 + mi


def _hhmm(minutes: int) -> str:
    return "%02d:%02d" % divmod(minutes, 60)


def _wt_time(text: str) -> int:
    """'9:45 AM' / '1:35 PM' -> minutes since midnight."""
    m = re.fullmatch(r"(\d{1,2}):(\d{2}) ([AP]M)", text.strip())
    if not m:
        raise ValueError(f"not a WhisperTrades time: {text!r}")
    h, mi, ap = int(m.group(1)), int(m.group(2)), m.group(3)
    if ap == "PM" and h != 12:
        h += 12
    if ap == "AM" and h == 12:
        h = 0
    return h * 60 + mi


def wt_window(earliest: int, latest: int) -> tuple[str, str]:
    """Source inclusive [earliest, latest] -> platform half-open window.

    The one entry-window convention for every source: a source end time
    (WhisperTrades 'Latest Time of Day' / 'Before X', the end of a prose
    'X-Y' range, an orb_fade 'before X' cutoff) is the last minute an entry may
    happen, so the exclusive platform end is one minute later, capped at the
    platform's last bar. ``ctx.between`` is half-open ("docs/reference/platform_starlark_examples.md").
    """
    start = max(earliest, _clock(PLATFORM_OPEN))
    end = min(latest + 1, _clock(PLATFORM_LAST))
    return _hhmm(start), _hhmm(end)


def _num_eq(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(float(a), float(b), rel_tol=0, abs_tol=1e-9)
    return a == b


def _walk(obj: Any, path: str = "") -> Iterable[tuple[str, Any, Any]]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield path, k, v
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk(v, f"{path}[{i}]")


_MOJIBAKE = re.compile("[\u00c2\u00c3\u00ce]|\u00e2\u20ac")


# ---------------------------------------------------------------------------
# Definition form (catalog + contract)
# ---------------------------------------------------------------------------

#: Parameters a canonical definition must not use, with the reason.
FORBIDDEN_PARAMS: dict[str, str] = {
    "USE_TRAILING_STOP": "legacy toggle; write EXIT_METHOD (trailing_profit / trailing_stop)",
    "DIRECTION": "ignored by the generator; STRUCTURE decides the side",
    "DTE": "the platform trades same-day SPX only; multi-day sources belong in 'excluded'",
    "DTE_MIN": "same-day only",
    "DTE_MAX": "same-day only",
    "DTE_MODE": "same-day only",
    "IV_DIFF_MIN": "option IV history is not available on the platform",
    "VIX_RANK_MIN": "deprecated alias of IV_RANK_MIN (the same VIX-proxy rank); write IV_RANK_MIN",
    "VIX_RANK_MAX": "deprecated alias of IV_RANK_MAX (the same VIX-proxy rank); write IV_RANK_MAX",
    "SMA_ENABLED": "a moving average of the session's 1-minute closes, not a WhisperTrades N-day SMA; "
                   "write DAILY_SMA_DAYS / DAILY_SMA_MODE / DAILY_SMA_PCT",
    "SMA_LENGTH": "a 1-minute session SMA; a daily SMA is DAILY_SMA_DAYS",
    "SMA_PRICE_MODE": "a 1-minute session SMA; a daily SMA is DAILY_SMA_MODE",
    "SMA_THRESHOLD_PCT": "a 1-minute session SMA; a daily SMA is DAILY_SMA_PCT",
    "GEX_ENABLED": "GEX is not available on the platform",
    "GEX_MIN": "GEX is not available on the platform",
    "GEX_FROM_CALL_WALL_PCT": "GEX is not available on the platform",
    "GEX_FROM_PUT_WALL_PCT": "GEX is not available on the platform",
    "GEX_FROM_FLIP_PCT": "GEX is not available on the platform",
    "BETA_WEIGHT_ENABLED": "account beta weight is not available on the platform",
    "BETA_WEIGHT_MIN": "account beta weight is not available on the platform",
    "BETA_WEIGHT_MAX": "account beta weight is not available on the platform",
    "MOVE_FROM_TODAY_HIGH": "implemented as a pull-back, not WhisperTrades 'Over X% from today's "
                            "high'; encode that filter as an orb range (ORB-10)",
    "MOVE_FROM_TODAY_LOW": "implemented as a bounce; encode the filter as an orb range (ORB-10)",
    "MOVE_FROM_OPEN_PCT": "legacy one-sided move (folded on import); write MOVE_FROM_OPEN_MIN / "
                          "MOVE_FROM_OPEN_MAX",
    "MOVE_FROM_OPEN": "legacy one-sided move; write MOVE_FROM_OPEN_MIN / MOVE_FROM_OPEN_MAX",
    "MOVE_FROM_PRIOR_CLOSE": "legacy one-sided move; write MOVE_FROM_PRIOR_CLOSE_MIN / "
                             "MOVE_FROM_PRIOR_CLOSE_MAX",
}

#: Every ``unsupported`` line names its limitation class with exactly one of these phrases
#: (the 0dtespx platform has no data / order primitive for it, or this generator does not
#: implement it).
UNSUPPORTED_CLASSES = {
    "platform": "not available on the 0dtespx platform",
    "generator": "not supported by this generator",
}
#: Source settings that are expressible or moot: notes, not ``unsupported`` (G7 not_a_gap).
NOT_A_GAP = ("Contract quantity", "Sequential frequency")
#: Wording of limits the generator has lifted (G1-G4): an ``unsupported`` line or
#: conventions.not_encoded that still says it is stale.
LIFTED = ("MOVE_FROM_", "one-sided", "delta bounds", "max delta", "min delta", "stop time",
          "0.51-delta", "centres on the ATM",
          # bundled market data and the strike / exit rules (conventions.bundled_market_data,
          # strike_rules, itm_stop)
          "IV Rank", "% IV", "-day SMA", "daily SMA", "daily history", "EMA cross", "expected move",
          "OTM Strike Distance", "ITM Stop", "ITM % Stop")


#: Parameters whose percent is a whole number (an absent exit is off).
PERCENT_PARAMS = ("PROFIT_TARGET_PCT", "STOP_LOSS_PCT", "ARM_PCT", "TRAIL_PCT")
#: SPX 0DTE strikes are listed 5 points apart: a WIDTH wing is a whole number of strikes.
SPX_STRIKE_STEP = 5.0
#: A PREMIUM wing is the mid of a cheap far wing, dollars per share (more is a unit slip).
MAX_WING_PREMIUM = 5.0
#: SPREAD_WIDTH_PCT is a percent of spot; above this it is a unit slip (2 = 2 %, ~100 points).
MAX_SPREAD_WIDTH_PCT = 20.0

#: Allowed top-level / entry keys.
CANON_TOP_KEYS = {"schema_version", "description", "conventions", "strategies", "excluded"}
STRATEGY_KEYS_REQUIRED = {"strategy_id", "name", "signal_type", "source", "parameters"}
STRATEGY_KEYS_OPTIONAL = {"unsupported", "notes"}
SAMPLE_KEYS_REQUIRED = STRATEGY_KEYS_REQUIRED | {"derived_from"}
EXCLUDED_KEYS_REQUIRED = {"strategy_id", "name", "source", "category", "reason"}
EXCLUDED_CATEGORIES = {
    "multi_dte",        # the source holds past the session (DTE > 0)
    "external_signal",  # the entry is a TradingView alert whose logic is not in the docs
    "platform_data",    # the defining signal needs data the platform does not provide
    "not_expressible",  # the defining strike/entry rule has no builder or entry model
    "duplicate",        # the same strategy as a kept entry (duplicate_of)
}
#: Settings each single-range model needs written out (a default would hide the source's value).
EXPLICIT_ORB = {
    "orb": ("ORB_FIRST_BAR", "ORB_RANGE_END", "ORB_DIRECTION"),
    "orb_fade": ("ORB_FIRST_BAR", "ORB_RANGE_END", "ORB_DIRECTION", "ORB_FADE_PCT", "ORB_FADE_BEFORE"),
}


def lint_definition(where: str, signal: Any, params: Any, rep: Report) -> None:
    """The canonical file's own form; ``validate_definition`` judges the strategy itself.

    The generator's checks (ranges, legs, windows, exits, dead settings) are
    not repeated here: the definition must pass ``validate_definition`` with
    nothing reported as having no effect.
    """
    if not isinstance(params, dict) or not params:
        rep.err(where, "parameters must be a non-empty object")
        return
    for name, value in params.items():
        if name in _PARAM_ALIASES:
            rep.err(where, f"{name} is an alias; write {_PARAM_ALIASES[name]}")
        elif name not in ALL_PARAMS:
            rep.err(where, f"{name} is not a catalog parameter")
        elif name in FORBIDDEN_PARAMS:
            rep.err(where, f"{name} is not allowed: {FORBIDDEN_PARAMS[name]}")
        elif isinstance(value, dict):
            rep.err(where, f"{name}: canonical values are plain, not wrapped")
        elif normalise_param_value(name, value) != value:
            rep.err(where, f"{name}={value!r}: write the canonical form "
                           f"{normalise_param_value(name, value)!r}")
        elif not validate_param_value(name, value):
            d = ALL_PARAMS[name]
            rep.err(where, f"{name}={value!r} fails the catalog check ({d.get('param_type')} "
                           f"{d.get('min_value')}..{d.get('max_value')} {d.get('options') or ''})")
    canonical = canonicalise_definition(params)
    changed = sorted(k for k in set(canonical) | set(params) if canonical.get(k) != params.get(k))
    if changed:
        rep.err(where, f"not in canonical form: {changed} (write canonicalise_definition's result)")
    days = params.get("DAYS_OF_WEEK")
    if not isinstance(days, list) or not days:
        rep.err(where, f"DAYS_OF_WEEK must be a non-empty list of {WEEKDAYS}, got {days!r}")
    for name in ("ENTRY_TIME_START", "ENTRY_TIME_END"):
        if name not in params:
            rep.err(where, f"{name} is required (written out, end exclusive)")
    if signal != "orb_dual_side" and "MAX_DAILY_TRADES" not in params:
        rep.err(where, "MAX_DAILY_TRADES is required (one entry per day is written as 1)")
    if "STRUCTURE" not in params:
        rep.err(where, "STRUCTURE is required (CONTRACT: no silent default)")
    for name in EXPLICIT_ORB.get(signal, ()):
        if name not in params:
            rep.err(where, f"{signal} needs an explicit {name}")
    for side in ("PUT", "CALL"):
        if f"LONG_{side}_VALUE" in params and f"LONG_{side}_METHOD" not in params:
            rep.err(where, f"LONG_{side}_VALUE needs an explicit LONG_{side}_METHOD")
    for side in ("PUT", "CALL"):
        method, value = params.get(f"LONG_{side}_METHOD"), params.get(f"LONG_{side}_VALUE")
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            continue
        if method == "WIDTH" and value % SPX_STRIKE_STEP:
            rep.err(where, f"LONG_{side}_VALUE={value} points: SPX strikes are {SPX_STRIKE_STEP:g} apart "
                           "(a WIDTH wing is a whole number of strikes)")
        if method == "PREMIUM" and value > MAX_WING_PREMIUM:
            rep.err(where, f"LONG_{side}_VALUE={value}: a PREMIUM wing is the wing's mid in dollars per "
                           f"share (above ${MAX_WING_PREMIUM:g} it is a unit slip)")
    for name in ("WING_WIDTH", "MAX_SPREAD_WIDTH"):
        value = params.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value % SPX_STRIKE_STEP:
            rep.err(where, f"{name}={value} points: SPX strikes are {SPX_STRIKE_STEP:g} apart")
    pct = params.get("SPREAD_WIDTH_PCT")
    if isinstance(pct, (int, float)) and not isinstance(pct, bool) and not 0 < pct <= MAX_SPREAD_WIDTH_PCT:
        rep.err(where, f"SPREAD_WIDTH_PCT={pct} is a percent of spot (2 = 2 %); above "
                       f"{MAX_SPREAD_WIDTH_PCT:g} it is a unit slip")
    for name in PERCENT_PARAMS:
        if isinstance(params.get(name), (int, float)) and params[name] < 5:
            rep.err(where, f"{name}={params[name]} looks like a fraction; percents are whole (50 = 50%), "
                           "and an absent exit is off")
    if params.get("EXIT_METHOD") == "standard":
        rep.err(where, "omit EXIT_METHOD for the standard exit")
    if params.get("CLOSE_SHORT_ONLY") is False:
        rep.err(where, "omit CLOSE_SHORT_ONLY instead of writing false (absent = off)")
    for name in ("PREMIUM_STOP", "PROFIT_TARGET_PCT", "STOP_LOSS_PCT"):
        if isinstance(params.get(name), (int, float)) and params[name] <= 0:
            rep.err(where, f"omit {name} instead of writing {params[name]}")
    flat = {**canonical, "signal_type": signal}
    for problem in validate_definition(flat):
        rep.err(where, f"validate_definition: {problem}")
    for warning in definition_warnings(flat):
        if "no effect" in warning:
            rep.err(where, f"setting without effect: {warning}")


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


class Docs:
    def __init__(self) -> None:
        self._text: dict[str, list[str]] = {}
        self._sections: dict[tuple[str, str], Optional[list[str]]] = {}
        self._headings: dict[str, dict[str, int]] = {}

    def lines(self, doc: str) -> Optional[list[str]]:
        if doc not in self._text:
            path = ROOT / doc
            if not path.is_file():
                return None
            self._text[doc] = path.read_text(encoding="utf-8").splitlines()
        return self._text[doc]

    def section(self, doc: str, heading: str) -> Optional[list[str]]:
        """Lines of the section opened by ``heading`` (up to the next same/higher heading)."""
        key = (doc, _norm(heading))
        if key not in self._sections:
            self._sections[key] = self._find_section(doc, heading)
        found = self._sections[key]
        return list(found) if found is not None else None

    def _find_section(self, doc: str, heading: str) -> Optional[list[str]]:
        lines = self.lines(doc)
        if lines is None:
            return None
        target = _norm(heading)
        level = len(heading) - len(heading.lstrip("#"))
        if level == 0:
            return None
        if doc not in self._headings:  # first line of each heading, by its normalised text
            index: dict[str, int] = {}
            for i, line in enumerate(lines):
                if line.lstrip().startswith("#"):
                    index.setdefault(_norm(line), i)
            self._headings[doc] = index
        i = self._headings[doc].get(target)
        if i is None:
            return None
        out = [lines[i]]
        for nxt in lines[i + 1:]:
            m = re.match(r"^(#+) ", nxt)
            if m and len(m.group(1)) <= level:
                break
            out.append(nxt)
        return out


def check_source(where: str, source: Any, notes: Any, docs: Docs, rep: Report) -> Optional[list[str]]:
    if not isinstance(source, dict) or "doc" not in source or "section" not in source:
        rep.err(where, "source must be {doc, section[, quote]}")
        return None
    if source.get("doc") is None:
        if source.get("traceable") is not False or not notes:
            rep.err(where, "an untraceable source needs traceable=false and notes")
        return None
    doc, heading = source["doc"], source["section"]
    if docs.lines(doc) is None:
        rep.err(where, f"source doc '{doc}' does not exist")
        return None
    section = docs.section(doc, heading)
    if section is None:
        rep.err(where, f"heading {heading!r} not found in {doc}")
        return None
    quote = source.get("quote")
    if quote is not None:
        if len(str(quote).split()) > 25:
            rep.err(where, "source.quote is longer than 25 words")
        if _norm(quote) not in _norm("\n".join(section)):
            rep.err(where, f"quote {quote!r} is not in section {heading!r}")
    return section


# ---------------------------------------------------------------------------
# WhisperTrades IRA tables (whispertrades_ira_bots.md)
# ---------------------------------------------------------------------------

IRA_DOC = "whispertrades_docs/whispertrades_ira_bots.md"
BS_DOC = "whispertrades_docs/whispertrades_bot_settings.md"
MECH_DOC = "whispertrades_docs/10_MECHANICAL_STRATEGIES_FOR_BACKTESTING.md"
FIFTY_DOC = "whispertrades_docs/whispertrades-50-strategies.md"
IMPROVE_DOC = "whispertrades_docs/whispertrades-strategies-and-improvements.md"
SPEC_DOC = "SPX_Backtester/backtester_prompt.md"

#: Settings with no strategy meaning (account, execution, notification).
IRA_IGNORED = {
    "Broker", "Live / Paper", "Status", "Symbol", "Allocation", "Contract Quantity",
    "Entry Speed", "Exit Speed", "Max Concurrent Positions",
    "Restrict Put Spread Width By", "Restrict Call Spread Width By",
    "Put Short Strike Type", "Call Short Strike Type", "Notifications", "Frequency",
    "Move Strike With Conflict", "Short Put Move With Conflict", "Long Put Move With Conflict",
    "Short Call Move With Conflict", "Long Call Move With Conflict", "Center Move With Conflict",
    "Minutes Between Positions", "Min DTE", "Max DTE", "Target DTE",
    "Put Spread Min Width Points", "Call Spread Min Width Points",
}
#: Settings that cannot be expressed: keyword that the entry's ``unsupported`` must mention.
IRA_UNSUPPORTED = {
    "Adjustments": "Adjustment",
}
#: IRA moving-average entry rows ('MA Value 0.01% Above 8-day SMA' = DAILY_SMA_*).
IRA_MA_ROWS = ("MA Value % (Entry)", "MA Value Type (Entry)", "MA Value MA (Entry)")
#: The chain's IV level (IV_MIN / IV_MAX) is the live 0DTE ATM IV (conventions.proxies).
IV_LEVEL_SOURCE = "ATM_0DTE"

#: WhisperTrades sensitivity names -> catalog STOP_SENSITIVITY / TRAIL_SENSITIVITY options.
SENSITIVITY = {"Super Patient": "SUPER_PATIENT", "Patient": "PATIENT", "Normal": "NEUTRAL",
               "Aggressive": "AGGRESSIVE", "Super Aggressive": "SUPER_AGGRESSIVE"}
#: The level a Raw: bot-settings summary leaves unstated (see expected_from_raw).
RAW_DEFAULT_SENSITIVITY = "Normal"
#: Economic events with a blackout window on the platform (AVOID_<EVENT>, <EVENT>_DAYS_BEFORE/_AFTER).
BLACKOUT_EVENTS = {"FOMC": "FOMC", "CPI": "CPI", "NFP": "NFP", "NFP (Jobs Report)": "NFP"}


def _sensitivities(ex: "Expected", monitored: Optional[str], trailing: Optional[str], where: str) -> None:
    """STOP_SENSITIVITY / TRAIL_SENSITIVITY from the source, where the exit they confirm is set.

    A sensitivity without its exit (no Stop Loss % / Delta Stop; no active
    trail) changes nothing and is left out (validation would report it as
    having no effect).
    """
    p = ex.params
    for value, name, active in (
            (monitored, "STOP_SENSITIVITY", "STOP_LOSS_PCT" in p or "SHORT_DELTA_STOP" in p),
            (trailing, "TRAIL_SENSITIVITY", p.get("EXIT_METHOD") == "trailing_stop" or (
                p.get("EXIT_METHOD") == "trailing_profit"
                and not ("PROFIT_TARGET_PCT" in p and p["ARM_PCT"] >= p["PROFIT_TARGET_PCT"])))):
        if value is None or not active:
            continue
        if value not in SENSITIVITY:
            ex.problems.append(f"{where}: sensitivity {value!r} is not a WhisperTrades level")
            continue
        p[name] = SENSITIVITY[value]


def _blackout(ex: "Expected", before: str, after: str, events: str) -> None:
    """'Avoid B days before to A days after FOMC[, GDP ...]' -> AVOID_<EVENT> with its window."""
    for name in [e.strip() for e in events.split(",") if e.strip()]:
        event = BLACKOUT_EVENTS.get(name)
        if event is None:
            ex.unsupported.append(name)
            continue
        ex.params[f"AVOID_{event}"] = True
        ex.params[f"{event}_DAYS_BEFORE"] = int(before)
        ex.params[f"{event}_DAYS_AFTER"] = int(after)


def parse_ira_table(section: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in section[1:]:
        m = re.match(r"^\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*$", line)
        if not m:
            continue
        key, value = m.group(1), m.group(2)
        if key == "Setting" or set(key) <= set("-: "):
            continue
        if value != "":
            out[key] = value
    return out


def _money(text: str) -> float:
    return float(text.replace("$", "").replace(",", ""))


def _pctv(text: str) -> float:
    return float(text.replace("%", ""))


@dataclass
class Expected:
    signal_type: str = "time"
    params: dict[str, Any] = field(default_factory=dict)
    unsupported: list[str] = field(default_factory=list)  # keywords
    dte: int = 0
    problems: list[str] = field(default_factory=list)


def expected_from_ira(table: dict[str, str]) -> Expected:
    ex = Expected()
    p = ex.params
    kind = table.get("Type", "")
    structure = {"Put Credit Spread": "pcs", "Call Credit Spread": "ccs",
                 "Short Iron Condor": "ic"}.get(kind)
    if structure is None:
        ex.problems.append(f"position type '{kind}' has no builder")
        return ex
    p["STRUCTURE"] = structure
    try:
        ex.dte = int(table.get("Target DTE", "0"))
    except ValueError:
        ex.problems.append(f"Target DTE {table.get('Target DTE')!r}")
    p["MAX_DAILY_TRADES"] = int(table.get("Max Entries Per Day", "1"))
    if "Earliest Time of Day" in table and "Latest Time of Day" in table:
        p["ENTRY_TIME_START"], p["ENTRY_TIME_END"] = wt_window(
            _wt_time(table["Earliest Time of Day"]), _wt_time(table["Latest Time of Day"]))
    if table.get("Frequency") == "Weekly" and table.get("Day of Week"):
        days = table["Day of Week"]
    else:
        days = table.get("Days of Week", "All")
    p["DAYS_OF_WEEK"] = list(WEEKDAYS) if days == "All" else [d.strip() for d in days.split(",")]
    widths = set()
    for side, short_key in (("Put", "SHORT_PUT_DELTA"), ("Call", "SHORT_CALL_DELTA")):
        if f"{side} Short Strike Target Delta" in table:
            p[short_key] = float(table[f"{side} Short Strike Target Delta"]) / 100.0
        # whole-number deltas: 'Min Delta 5.0' = SHORT_PUT_DELTA_MIN 0.05 (conventions.delta)
        for bound in ("Min", "Max"):
            if f"{side} Short Strike {bound} Delta" in table:
                p[f"{short_key}_{bound.upper()}"] = float(table[f"{side} Short Strike {bound} Delta"]) / 100.0
        if f"{side} Spread Strike Target Premium" in table:
            p[f"LONG_{side.upper()}_METHOD"] = "PREMIUM"
            p[f"LONG_{side.upper()}_VALUE"] = _money(table[f"{side} Spread Strike Target Premium"])
        if f"{side} Spread Max Width Points" in table:
            widths.add(float(table[f"{side} Spread Max Width Points"]))
        if table.get(f"{side} Spread Min Width Points", "5") != "5":
            ex.problems.append(f"{side} Spread Min Width Points is not the 5-point strike step")
    if len(widths) > 1:
        ex.problems.append(f"put/call max widths differ {sorted(widths)}; one MAX_SPREAD_WIDTH")
    elif widths:
        p["MAX_SPREAD_WIDTH"] = widths.pop()
    if "Min Starting Premium" in table:
        p["PREMIUM_MIN"] = _money(table["Min Starting Premium"])
    if "Max VIX" in table:
        p["VIX_MAX"] = float(table["Max VIX"])
    if "Min VIX" in table:
        p["VIX_MIN"] = float(table["Min VIX"])
    # signed, inclusive bounds of the move from today's open / the prior close (0.00% is a bound)
    for label, name in (("Open", "MOVE_FROM_OPEN"), ("Close", "MOVE_FROM_PRIOR_CLOSE")):
        for bound in ("Min", "Max"):
            if f"{bound} % From {label}" in table:
                p[f"{name}_{bound.upper()}"] = _pctv(table[f"{bound} % From {label}"])
    if "Min % From Today High" in table:
        ex.signal_type = "orb"
        p["ORB_FIRST_BAR"] = _hhmm(max(_wt_time(table.get("% From Today High After", "9:31 AM")),
                                       _clock(PLATFORM_OPEN)))
        p["ORB_RANGE_END"] = _hhmm(_wt_time(table["% From Today High Before"]))
        p["ORB_PADDING_PCT"] = _pctv(table["Min % From Today High"])
        p["ORB_DIRECTION"] = "UP"
    # bundled-data filters (conventions.proxies): an N-day SMA, the IV rank (VIX proxy) and the
    # chain's IV level (the live ATM IV)
    ma = [table.get(k) for k in IRA_MA_ROWS]
    if any(v is not None for v in ma):
        days = re.fullmatch(r"(\d+)-day SMA", ma[2] or "")
        mode = {"Above": "ABOVE", "Below": "BELOW"}.get(ma[1] or "")
        if ma[0] is None or days is None or mode is None:
            ex.problems.append(f"unparsed WhisperTrades MA entry filter {ma!r}")
        else:
            p["DAILY_SMA_DAYS"], p["DAILY_SMA_MODE"] = int(days.group(1)), mode
            p["DAILY_SMA_PCT"] = _pctv(ma[0])
    for bound in ("Min", "Max"):
        if f"{bound} IV Rank" in table:
            p[f"IV_RANK_{bound.upper()}"] = float(table[f"{bound} IV Rank"])
        if f"{bound} IV" in table:
            p[f"IV_{bound.upper()}"] = _pctv(table[f"{bound} IV"])
            p["IV_SOURCE"] = IV_LEVEL_SOURCE
    if "ITM % Stop" in table:  # percent of SPX beyond the short strike (conventions.itm_stop)
        p["ITM_STOP_PCT"] = _pctv(table["ITM % Stop"])
    if "Profit Premium Value" in table:
        p["PREMIUM_STOP"] = _money(table["Profit Premium Value"])
    # monitored-stop window, as written (latest minute inclusive; conventions.stop_window).
    # Every IRA table leaves both empty, and parse_ira_table drops empty values.
    for key, name in (("Earliest Stop Time", "EARLIEST_STOP_TIME"), ("Latest Stop Time", "LATEST_STOP_TIME")):
        if key in table:
            p[name] = _hhmm(_wt_time(table[key]))
    if "Profit Target %" in table:
        p["PROFIT_TARGET_PCT"] = _pctv(table["Profit Target %"])
    if "Stop Loss %" in table:
        p["STOP_LOSS_PCT"] = _pctv(table["Stop Loss %"])
    if "Delta Stop" in table:
        p["SHORT_DELTA_STOP"] = float(table["Delta Stop"]) / 100.0
    if "Trailing Profit % Trigger" in table:
        p["EXIT_METHOD"] = "trailing_profit"
        p["ARM_PCT"] = _pctv(table["Trailing Profit % Trigger"])
        p["TRAIL_PCT"] = _pctv(table["Trailing Profit % Amount"])
    elif "Trailing Profit % Amount" in table:
        p["EXIT_METHOD"] = "trailing_stop"
        p["TRAIL_PCT"] = _pctv(table["Trailing Profit % Amount"])
    if table.get("Close Short Strike Only") == "Yes":
        p["CLOSE_SHORT_ONLY"] = True
    _sensitivities(ex, table.get("Monitored Stop Sensitivity"), table.get("Trailing Stop Sensitivity"),
                   "IRA table")
    avoid_keys = [k for k in table if k.startswith("Avoid ")]
    for key in avoid_keys:
        m = re.fullmatch(r"Avoid entry (\d+) days? before to (\d+) days? after (.+)", table[key])
        if m is None or m.group(3) != key[len("Avoid "):]:
            ex.problems.append(f"unparsed WhisperTrades setting {key!r} = {table[key]!r}")
        else:
            _blackout(ex, m.group(1), m.group(2), m.group(3))
    for key in table:
        if key in IRA_UNSUPPORTED:
            ex.unsupported.append(IRA_UNSUPPORTED[key])
    mapped = {
        "Type", "Max Entries Per Day", "Earliest Time of Day", "Latest Time of Day",
        "Days of Week", "Day of Week", "Put Short Strike Target Delta",
        "Call Short Strike Target Delta", "Put Spread Strike Target Premium",
        "Call Spread Strike Target Premium", "Put Spread Max Width Points",
        "Call Spread Max Width Points", "Min Starting Premium", "Max VIX", "Min VIX",
        "Max % From Open", "Min % From Open", "Max % From Close", "Min % From Close",
        "Put Short Strike Min Delta", "Put Short Strike Max Delta", "Call Short Strike Min Delta",
        "Call Short Strike Max Delta", "Earliest Stop Time", "Latest Stop Time",
        "Min % From Today High", "% From Today High After",
        "% From Today High Before", "Profit Premium Value", "Profit Target %", "Stop Loss %",
        "Delta Stop", "Trailing Profit % Trigger", "Trailing Profit % Amount",
        "Close Short Strike Only", "Monitored Stop Sensitivity", "Trailing Stop Sensitivity", *avoid_keys,
        *IRA_MA_ROWS, "Min IV Rank", "Max IV Rank", "Min IV", "Max IV", "ITM % Stop",
    }
    for key, value in table.items():
        if key in mapped or key in IRA_IGNORED or key in IRA_UNSUPPORTED:
            continue
        if value in ("No",):
            continue
        ex.problems.append(f"unmapped WhisperTrades setting {key!r} = {value!r}")
    return ex


# ---------------------------------------------------------------------------
# WhisperTrades bot-settings Raw strings (whispertrades_bot_settings.md)
# ---------------------------------------------------------------------------

_T = r"(\d{1,2}:\d{2} [AP]M)"
_N = r"(-?\d+(?:\.\d+)?)"
BS_POSITIONS = (
    ("Short Iron Condor", "ic", False), ("Short Iron Butterfly", "short_butterfly", False),
    ("Put Credit Spread", "pcs", False), ("Call Credit Spread", "ccs", False),
    ("Put Debit Spread", "put_debit_spread", False), ("Call Debit Spread", "call_debit_spread", False),
    ("Short Put", "pcs", True), ("Short Call", "ccs", True),
)
BS_UNSUPPORTED = (
    (r"GEX", "GEX"),
)
#: Bundled-data filter phrases of a Raw: string; each one must be parsed (expected_from_raw).
_BS_RANK = re.compile(r"(Under|Over) " + _N + r" IV Rank")
_BS_IV = re.compile(r"(Under|Over) " + _N + r"% IV\b(?! Rank)")
_BS_SMA = re.compile(r"Underlying " + _N + r"% (above|below) (\d+)-day SMA")
#: Positions whose 'X CALL/PUT \u0394' is the body (Center Call/Put Target Delta), not a short strike.
BS_BODY_STRUCTURES = ("short_butterfly", "short_straddle")
#: 'Avoid 1 day before to 0 days after FOMC' (events listed with ', ').
_BS_AVOID = re.compile(r"Avoid (\d+) days? before to (\d+) days? after ((?:FOMC|CPI|NFP \(Jobs Report\)|NFP|"
                       r"GDP|PPI|PCE|FOMC Minutes|ADP Employment)(?:, (?:FOMC|CPI|NFP \(Jobs Report\)|NFP|GDP|"
                       r"PPI|PCE|FOMC Minutes|ADP Employment))*)")


def split_raw(raw: str) -> tuple[str, str, str, str]:
    """Split a Raw: string into (header, fees, entry, exit).

    Bot titles and iron-condor strike lists contain ' / ' themselves
    ('3:00 PM 10\u0394 / 55\u0394 PCS', '-0.45 PUT \u0394 / 0.4 CALL \u0394'), so the
    header ends at the fee block, and the exit is the last segment.
    """
    raw = raw.strip()
    if raw.startswith("/ "):
        raw = raw[2:]
    m = re.match(r"^(?P<header>.*?) / (?P<fees>\$\d+(?:\.\d+)? fee per contract.*?) / "
                 r"(?P<rest>(?:Daily|Weekly|Sequential).*)$", raw)
    if not m:
        return raw, "", "", ""
    rest = m.group("rest")
    if rest.endswith("/"):
        entry, exit_part = rest[:-1].rstrip(), ""
    elif " / " in rest:
        entry, exit_part = rest.rsplit(" / ", 1)
    else:
        entry, exit_part = rest, ""
    return m.group("header"), m.group("fees"), entry, exit_part


def select_raw(section: list[str], quote: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    raws = [ln.split("Raw: `", 1)[1].rstrip().rstrip("`") for ln in section if ln.startswith("Raw: `")]
    if quote is not None:
        raws = [r for r in raws if _norm(quote) in _norm(r)] or [
            r for r in raws if any(_norm(quote) in _norm(ln) for ln in section)][:len(raws)]
    if len(raws) == 1:
        return raws[0], None
    if not raws:
        return None, "no Raw: settings string in the cited section"
    return None, f"{len(raws)} Raw: strings in the cited section; add a quote that selects one"


def expected_from_raw(raw: str) -> Expected:
    ex = Expected()
    p = ex.params
    header, _fees, entry, exit_part = split_raw(raw)
    naked = False
    for label, structure, is_naked in BS_POSITIONS:
        if label in header:
            p["STRUCTURE"] = structure
            naked = is_naked
            break
    else:
        ex.problems.append(f"no position type in {header!r}")
        return ex
    structure = p["STRUCTURE"]
    if naked:
        ex.unsupported.append("naked")
    if "leverage" in header:
        ex.unsupported.append("leverage")
    if "notional withheld" in header:
        ex.unsupported.append("notional")

    m = re.match(r"^(Daily|Weekly|Sequential)(?: \((\d+) max entries per day\))?"
                 r"((?: (?:Monday|Tuesday|Wednesday|Thursday|Friday),?)*)", entry)
    if not m:
        ex.problems.append(f"no frequency in {entry[:40]!r}")
        return ex
    p["MAX_DAILY_TRADES"] = int(m.group(2)) if m.group(2) else 1
    days = [d.strip(" ,") for d in m.group(3).split()] if m.group(3).strip() else list(WEEKDAYS)
    p["DAYS_OF_WEEK"] = days
    at = re.search(r"\bat " + _T, entry)
    after, before = re.search(r"After " + _T, entry), re.search(r"Before " + _T, entry)
    if at:
        p["ENTRY_TIME_START"], p["ENTRY_TIME_END"] = wt_window(_wt_time(at.group(1)),
                                                               _wt_time(at.group(1)))
    elif after and before:
        p["ENTRY_TIME_START"], p["ENTRY_TIME_END"] = wt_window(_wt_time(after.group(1)),
                                                               _wt_time(before.group(1)))
    elif after:  # no latest time: entries until the platform's last bar
        p["ENTRY_TIME_START"], p["ENTRY_TIME_END"] = wt_window(_wt_time(after.group(1)),
                                                               _clock(PLATFORM_LAST))
    elif before:  # no earliest time: from the platform's first bar
        p["ENTRY_TIME_START"], p["ENTRY_TIME_END"] = wt_window(_clock(PLATFORM_OPEN),
                                                               _wt_time(before.group(1)))
    else:
        ex.problems.append("no entry time in the source")
    dte = re.search(r"(\d+) DTE", entry)
    ex.dte = int(dte.group(1)) if dte else -1

    deltas = re.findall(_N + r" (PUT|CALL) Δ(?! loss)", entry)
    for value, side in deltas:
        if structure in BS_BODY_STRUCTURES:  # '0.51 CALL \u0394' centres the body
            p[f"CENTER_{side}_DELTA"] = abs(float(value))
        else:
            p[f"SHORT_{side}_DELTA"] = abs(float(value))
    # '-0.1 PUT \u0394 (5.0 min - 12.0 max)': whole-number delta bounds of that short strike
    for side, lo, hi in re.findall(r"(PUT|CALL) Δ \(" + _N + r" min - " + _N + r" max\)", entry):
        p[f"SHORT_{side}_DELTA_MIN"] = float(lo) / 100.0
        p[f"SHORT_{side}_DELTA_MAX"] = float(hi) / 100.0
    pct_widths = set()
    for side, value in re.findall(r"(Put|Call) spread " + _N + r" wide", entry):
        p[f"LONG_{side.upper()}_METHOD"] = "WIDTH"
        p[f"LONG_{side.upper()}_VALUE"] = float(value)
    for side, value in re.findall(r"(Put|Call) spread " + _N + r"% from (?:PUT|CALL) strike", entry):
        pct_widths.add(float(value))
    for side, value in re.findall(r"(Put|Call) spread \$" + _N + r" target premium", entry):
        p[f"LONG_{side.upper()}_METHOD"] = "PREMIUM"
        p[f"LONG_{side.upper()}_VALUE"] = float(value)
    for side, value in re.findall(r"(Put|Call) spread (\d+) max width", entry):
        p["MAX_SPREAD_WIDTH"] = float(value)
    if re.search(r"(Put|Call) spread " + _N + r" Δ", entry):
        ex.problems.append("delta-picked wing")
    if len(pct_widths) > 1:
        ex.problems.append(f"different % wings {sorted(pct_widths)}")
    elif pct_widths:
        p["SPREAD_WIDTH_PCT"] = pct_widths.pop()
    if naked:
        side = "PUT" if structure == "pcs" else "CALL"
        p[f"LONG_{side}_METHOD"] = "PREMIUM"
        p[f"LONG_{side}_VALUE"] = NAKED_WING_PREMIUM

    vix = re.search(r"Between " + _N + r" and " + _N + r" VIX", entry)
    if vix:
        p["VIX_MIN"], p["VIX_MAX"] = float(vix.group(1)), float(vix.group(2))
    if re.search(r"Under " + _N + r" VIX", entry):
        p["VIX_MAX"] = float(re.search(r"Under " + _N + r" VIX", entry).group(1))
    if re.search(r"Over " + _N + r" VIX", entry):
        p["VIX_MIN"] = float(re.search(r"Over " + _N + r" VIX", entry).group(1))
    prem = re.search(r"Over \$" + _N + r" starting premium", entry)
    if prem:
        p["PREMIUM_MIN"] = float(prem.group(1))
    # signed, inclusive move bounds: 'Over X%' = MIN X, 'Under X%' = MAX X, 'Between A% and B%' = both
    for ref, name in (("open", "MOVE_FROM_OPEN"), ("close", "MOVE_FROM_PRIOR_CLOSE")):
        band = re.search(r"Between " + _N + r"% and " + _N + r"% from " + ref, entry)
        if band:
            p[name + "_MIN"], p[name + "_MAX"] = float(band.group(1)), float(band.group(2))
        for word, v in re.findall(r"(Under|Over) " + _N + r"% from " + ref + r"\b", entry):
            p[name + ("_MAX" if word == "Under" else "_MIN")] = float(v)
    th = re.search(r"Over " + _N + r"% from today's high (?:between " + _T + r" and " + _T
                   + r"|before " + _T + r")", entry)
    if th:
        ex.signal_type = "orb"
        first = th.group(2) or "9:31 AM"
        end = th.group(3) or th.group(4)
        p["ORB_FIRST_BAR"] = _hhmm(max(_wt_time(first), _clock(PLATFORM_OPEN)))
        p["ORB_RANGE_END"] = _hhmm(_wt_time(end))
        p["ORB_PADDING_PCT"] = float(th.group(1))
        p["ORB_DIRECTION"] = "UP"
    # bundled-data filters (conventions.proxies): 'Under 20 IV Rank', 'Under 37.0% IV',
    # 'Underlying 0.20% above 8-day SMA'
    for word, v in _BS_RANK.findall(entry):
        p["IV_RANK_" + ("MAX" if word == "Under" else "MIN")] = float(v)
    for word, v in _BS_IV.findall(entry):
        p["IV_" + ("MAX" if word == "Under" else "MIN")] = float(v)
        p["IV_SOURCE"] = IV_LEVEL_SOURCE
    smas = _BS_SMA.findall(entry)
    if len(smas) > 1:
        ex.problems.append(f"{len(smas)} daily SMA filters; one DAILY_SMA_*")
    elif smas:
        pct, side, days = smas[0]
        p["DAILY_SMA_DAYS"], p["DAILY_SMA_MODE"], p["DAILY_SMA_PCT"] = int(days), side.upper(), float(pct)
    for needle, parsed in ((r"IV Rank", _BS_RANK), (r"% IV\b(?! Rank)", _BS_IV), (r"-day SMA", _BS_SMA)):
        if len(re.findall(needle, entry)) != len(parsed.findall(entry)):
            ex.problems.append(f"a {needle!r} filter is not parsed: {entry!r}")
    for pattern, keyword in BS_UNSUPPORTED:
        if re.search(pattern, entry):
            ex.unsupported.append(keyword)
    for m in _BS_AVOID.finditer(entry):
        _blackout(ex, m.group(1), m.group(2), m.group(3))
    if len(re.findall(r"\bAvoid\b", entry)) != len(_BS_AVOID.findall(entry)):
        ex.problems.append(f"an 'Avoid' event filter is not parsed: {entry!r}")

    prem_stop = re.search(r"\$" + _N + r" premium", exit_part)
    if prem_stop:
        p["PREMIUM_STOP"] = float(prem_stop.group(1))
    dstop = re.search(_N + r" (?:PUT|CALL) Δ loss", exit_part)
    if dstop:
        p["SHORT_DELTA_STOP"] = abs(float(dstop.group(1)))
    sl = re.search(_N + r"% stop loss", exit_part)
    if sl:
        p["STOP_LOSS_PCT"] = float(sl.group(1))
    pt = re.search(_N + r"% profit target", exit_part)
    if pt:
        p["PROFIT_TARGET_PCT"] = float(pt.group(1))
    trail = re.search(r"Trail " + _N + r"% profit after position hits " + _N + r"% profit", exit_part)
    if trail:
        p["EXIT_METHOD"] = "trailing_profit"
        p["TRAIL_PCT"], p["ARM_PCT"] = float(trail.group(1)), float(trail.group(2))
    else:
        trail = re.search(r"Trail " + _N + r"% profit", exit_part)
        if trail:
            p["EXIT_METHOD"] = "trailing_stop"
            p["TRAIL_PCT"] = float(trail.group(1))
    if "Close short strike only" in exit_part:
        p["CLOSE_SHORT_ONLY"] = True
    # The bot-settings summary names a sensitivity only when it is not the
    # WhisperTrades default "Normal": no Raw: string says "Normal ... stop
    # sensitivity" although many IRA tables set Normal, and IRA #48 (Trailing
    # Stop Sensitivity Normal) has a Raw: duplicate that omits the trailing
    # level. An unstated level on a configured stop / trail is therefore Normal.
    levels = "|".join(sorted(SENSITIVITY, key=len, reverse=True))
    monitored = re.search(r"\b(%s) stop sensitivity" % levels, exit_part)
    trailing = re.search(r"\b(%s) trailing stop sensitivity" % levels, exit_part)
    _sensitivities(ex, monitored.group(1) if monitored else RAW_DEFAULT_SENSITIVITY,
                   trailing.group(1) if trailing else RAW_DEFAULT_SENSITIVITY, "Raw: string")
    return ex


#: Keys the doc cross-check owns: a value the source does not give must be absent.
SOURCE_OWNED = (
    "STRUCTURE", "DAYS_OF_WEEK", "ENTRY_TIME_START", "ENTRY_TIME_END", "MAX_DAILY_TRADES",
    "SHORT_PUT_DELTA", "SHORT_CALL_DELTA", "LONG_PUT_METHOD", "LONG_PUT_VALUE",
    "LONG_CALL_METHOD", "LONG_CALL_VALUE", "MAX_SPREAD_WIDTH", "SPREAD_WIDTH_PCT", "PREMIUM_MIN",
    "VIX_MIN", "VIX_MAX", "MOVE_FROM_OPEN_MIN", "MOVE_FROM_OPEN_MAX", "MOVE_FROM_PRIOR_CLOSE_MIN",
    "MOVE_FROM_PRIOR_CLOSE_MAX", "SHORT_PUT_DELTA_MIN", "SHORT_PUT_DELTA_MAX", "SHORT_CALL_DELTA_MIN",
    "SHORT_CALL_DELTA_MAX", "CENTER_CALL_DELTA", "CENTER_PUT_DELTA", "EARLIEST_STOP_TIME",
    "LATEST_STOP_TIME", "ORB_FIRST_BAR", "ORB_RANGE_END",
    "ORB_PADDING_PCT", "ORB_DIRECTION", "PREMIUM_STOP", "PROFIT_TARGET_PCT", "STOP_LOSS_PCT",
    "SHORT_DELTA_STOP", "EXIT_METHOD", "ARM_PCT", "TRAIL_PCT", "CLOSE_SHORT_ONLY",
    "MINUTES_BETWEEN_POSITIONS", "WING_WIDTH", "STOP_SENSITIVITY", "TRAIL_SENSITIVITY", "EXIT_TIME",
    "AVOID_FOMC", "FOMC_DAYS_BEFORE", "FOMC_DAYS_AFTER", "AVOID_CPI", "CPI_DAYS_BEFORE", "CPI_DAYS_AFTER",
    "AVOID_NFP", "NFP_DAYS_BEFORE", "NFP_DAYS_AFTER",
    "DAILY_SMA_DAYS", "DAILY_SMA_MODE", "DAILY_SMA_PCT", "IV_RANK_MIN", "IV_RANK_MAX", "IV_MIN", "IV_MAX",
    "IV_SOURCE", "ITM_STOP_PCT",
)


#: Model knobs a WhisperTrades source has no setting for (tick-level confirmation of the
#: 'today's high' filter); every other parameter must be derived from the source.
SOURCE_FREE = ("ORB_CONFIRMATION_CANDLES", "ORB_CANDLE_MINUTES")


def compare_expected(where: str, entry: dict[str, Any], ex: Expected, rep: Report) -> None:
    for problem in ex.problems:
        rep.err(where, f"source: {problem}")
    if ex.dte != 0:
        rep.err(where, f"source is {ex.dte} DTE; multi-day strategies belong in 'excluded'")
    if entry["signal_type"] != ex.signal_type:
        rep.err(where, f"signal_type '{entry['signal_type']}' but the source implies '{ex.signal_type}'")
    params = entry["parameters"]
    for key in params:
        if key not in SOURCE_OWNED and key not in SOURCE_FREE:
            rep.err(where, f"{key}={params[key]!r} is not derived from the source")
    for key in SOURCE_OWNED:
        want, have = ex.params.get(key), params.get(key)
        if want is None and have is None:
            continue
        if want is None:
            rep.err(where, f"{key}={have!r} is not in the source")
        elif have is None:
            rep.err(where, f"{key} missing; the source gives {want!r}")
        elif not _num_eq(want, have):
            rep.err(where, f"{key}={have!r} but the source gives {want!r}")
    text = " ".join(entry.get("unsupported", [])).lower()
    for keyword in sorted(set(ex.unsupported)):
        if keyword.lower() not in text:
            rep.err(where, f"the source uses an inexpressible setting ('{keyword}') that the "
                           "'unsupported' list does not mention")


# ---------------------------------------------------------------------------
# Hand-built entries (prose and sweep-table sources): the expected-values fixture
# ---------------------------------------------------------------------------


def doc(quote: str) -> tuple[str, str]:
    """The value is stated in ``quote`` (which must be in the cited section)."""
    return ("doc", quote)


def table(row: str, kind: str = "value") -> tuple[str, str, str]:
    """The value lies inside the sweep-table row ``row`` (min/max/step).

    ``kind``: ``value`` (the number itself), ``time`` (HH:MM), ``last_minute``
    (an exclusive ENTRY_TIME_END; the row gives the last entry minute) or
    ``orb_lookback`` (ORB_RANGE_END minutes after the 09:30 open).
    """
    return ("table", row, kind)


def window(quote: str, first: str, last: str) -> tuple[str, str, str, str]:
    """ENTRY_TIME_START/END from a source window (inclusive ``first``..``last``, see wt_window)."""
    return ("window", quote, first, last)


def cutoff(quote: str, last: str) -> tuple[str, str, str]:
    """An exclusive end time (ENTRY_TIME_END, ORB_FADE_BEFORE) from an inclusive 'before X'."""
    return ("cutoff", quote, last)


def rule(reason: str) -> tuple[str, str]:
    """A documented conversion of the source's wording (for example '2x credit' = 100%)."""
    return ("rule", reason)


def chosen(reason: str) -> tuple[str, str]:
    """The source does not give this value; ``reason`` says why this one is used."""
    return ("chosen", reason)


_ALL_DAYS = list(WEEKDAYS)
_EVERY_DAY = chosen("the source has no day-of-week filter")
_ONE_A_DAY = chosen("the source gives no entry count: one entry per day")
_ONE_STRIKE = chosen("the source gives no wing width: one SPX strike (5 points)")
_STOP_2X = rule("'stop 2x credit' = STOP_LOSS_PCT 100 (improvements doc 3.1: '100% = 2x credit')")
_RANGE_15 = chosen("'From today's high/low' needs a closed reference range: the WhisperTrades "
                   "guide's 15-minute opening range, 09:31 (first platform bar) to 09:45")
_AT_RANGE_CLOSE = chosen("entries start when the opening range closes")
_ONE_BAR = chosen("the source has no confirmation setting: one 1-minute bar beyond the range")
_FLAT_345 = doc("flat 3:45pm")  # the 'flat 3:45pm' timed exit: EXIT_TIME 15:45
_CHAIN_IV = rule("an 'IV' level is the option chain's IV, not the VIX: the live 0DTE ATM IV "
                 "(IV_SOURCE ATM_0DTE, conventions.proxies)")
_NO_TIME = chosen("the table gives no entry time: from 09:45 to the platform's last bar")

#: Per id: the signal_type and the expected parameters (compared with the entry, all
#: keys, both ways), where each value comes from, and keywords the entry's
#: ``unsupported`` list must mention. ``doc``/``window``/``cutoff`` quotes must be in the cited section (and a
#: ``doc`` number must be written in its quote); ``table`` values must lie inside the
#: sweep-table row on its step grid; ``window``/``cutoff`` times are converted with the
#: one entry-window convention (wt_window).
HAND_BUILT: dict[str, dict[str, Any]] = {
    "pcs_vix_filtered_0dte": {
        "signal_type": "iv",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "15:59",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.2,
            "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5.0, "VIX_MIN": 10.0, "VIX_MAX": 25.0,
            "PROFIT_TARGET_PCT": 25.0, "STOP_LOSS_PCT": 200.0,
        },
        "why": {
            "STRUCTURE": doc("Sell put credit spreads"),
            "VIX_MIN": table("VIX Level (min)"), "VIX_MAX": table("VIX Level (max)"),
            "SHORT_PUT_DELTA": table("Delta (short put)"),
            "PROFIT_TARGET_PCT": table("Profit Target (%)"), "STOP_LOSS_PCT": table("Stop Loss (%)"),
            ("ENTRY_TIME_START", "ENTRY_TIME_END"): chosen(
                "the table gives no entry time: from 09:45 (after the opening range) to the "
                "platform's last bar"),
            ("LONG_PUT_METHOD", "LONG_PUT_VALUE"): _ONE_STRIKE,
            "DAYS_OF_WEEK": _EVERY_DAY, "MAX_DAILY_TRADES": _ONE_A_DAY,
        },
    },
    "orb_short_call_0dte": {
        "signal_type": "orb_fade",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "10:16",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "ccs", "SHORT_CALL_DELTA": 0.25,
            "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 5.0, "ORB_FIRST_BAR": "09:31",
            "ORB_RANGE_END": "09:45", "ORB_FADE_PCT": 0.05, "ORB_FADE_BEFORE": "10:16",
            "ORB_DIRECTION": "UP", "ORB_CONFIRMATION_CANDLES": 1, "ORB_CANDLE_MINUTES": 1,
            "PROFIT_TARGET_PCT": 25.0,
        },
        "why": {
            "STRUCTURE": doc("Enter short calls"),
            ("LONG_CALL_METHOD", "LONG_CALL_VALUE"): chosen(
                "naked short call: the platform forbids naked shorts, so a one-strike (5-point) "
                "call credit spread is used"),
            # selling calls into a break above the range high fades the upside extension
            "ORB_DIRECTION": doc("after price breaks above the high"),
            "ORB_FIRST_BAR": chosen("'the first 15 minutes of trading' start at the platform's "
                                    "first bar, 09:31"),
            "ORB_RANGE_END": table("ORB Lookback Minutes", "orb_lookback"),
            "ORB_FADE_PCT": table("From Today's High (%)"),
            "ENTRY_TIME_START": chosen("entries start when the opening range closes"),
            ("ENTRY_TIME_END", "ORB_FADE_BEFORE"): table("Latest Entry Time (AM)", "last_minute"),
            "SHORT_CALL_DELTA": table("Delta (short call)"),
            "PROFIT_TARGET_PCT": table("Profit Target (%)"),
            ("ORB_CONFIRMATION_CANDLES", "ORB_CANDLE_MINUTES"): _ONE_BAR,
            "DAYS_OF_WEEK": _EVERY_DAY, "MAX_DAILY_TRADES": _ONE_A_DAY,
        },
        "unsupported": ("naked",),
    },
    "ccs_vix_iv_dual_filter": {
        "signal_type": "iv",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "15:59",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "ccs", "SHORT_CALL_DELTA": 0.2,
            "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 5.0, "VIX_MIN": 0.0, "VIX_MAX": 25.0,
            "IV_MAX": 50.0, "IV_SOURCE": "ATM_0DTE",
            "PROFIT_TARGET_PCT": 20.0, "EXIT_METHOD": "trailing_stop", "TRAIL_PCT": 50.0,
        },
        "why": {
            "STRUCTURE": doc("Sell call credit spreads"),
            "VIX_MAX": table("VIX Level (max)"), "SHORT_CALL_DELTA": table("Delta (short call)"),
            "IV_MAX": table("IV (max)"), "IV_SOURCE": _CHAIN_IV,
            "VIX_MIN": rule("the table has a VIX maximum only: VIX_MIN 0 turns off the iv model's "
                            "default floor of 15 (each bound of its 15-35 band applies unless written)"),
            "PROFIT_TARGET_PCT": table("Profit Target (%)"),
            "TRAIL_PCT": table("Trailing Stop Trail Amount (%)"),
            "EXIT_METHOD": rule("a trail amount without a trigger row is the un-armed trailing_stop"),
            ("ENTRY_TIME_START", "ENTRY_TIME_END"): chosen(
                "the table gives no entry time: from 09:45 to the platform's last bar"),
            ("LONG_CALL_METHOD", "LONG_CALL_VALUE"): _ONE_STRIKE,
            "DAYS_OF_WEEK": _EVERY_DAY, "MAX_DAILY_TRADES": _ONE_A_DAY,
        },
    },
    "sequential_theta_harvest": {
        "signal_type": "time",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "14:01",
            "MAX_DAILY_TRADES": 3, "MINUTES_BETWEEN_POSITIONS": 60, "STRUCTURE": "pcs",
            "SHORT_PUT_DELTA": 0.25, "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5.0,
            "PROFIT_TARGET_PCT": 30.0, "EXIT_METHOD": "trailing_profit", "ARM_PCT": 20.0,
            "TRAIL_PCT": 10.0,
        },
        "why": {
            "STRUCTURE": chosen("the source says 'sequential credit spreads': a put credit spread"),
            "ENTRY_TIME_START": table("Earliest Entry Time", "time"),
            "ENTRY_TIME_END": table("Latest Entry Time", "last_minute"),
            "MAX_DAILY_TRADES": table("Max Entries Per Day"),
            "MINUTES_BETWEEN_POSITIONS": table("Minutes Between Positions"),
            "SHORT_PUT_DELTA": table("Delta (short strike)"),
            "PROFIT_TARGET_PCT": table("Profit Target (%)"),
            "ARM_PCT": table("Trailing Stop Trigger Amount (%)"),
            "EXIT_METHOD": rule("a trigger amount is the WhisperTrades trailing profit (arm, then trail)"),
            "TRAIL_PCT": chosen("the table gives no trail amount: 10 (the old 1.0 meant 1%)"),
            ("LONG_PUT_METHOD", "LONG_PUT_VALUE"): _ONE_STRIKE,
            "DAYS_OF_WEEK": _EVERY_DAY,
        },
    },
    "short_strangle_0dte": {
        "signal_type": "time",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "10:01",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "short_straddle", "WING_WIDTH": 50.0,
            "PROFIT_TARGET_PCT": 25.0, "STOP_LOSS_PCT": 100.0, "EXIT_TIME": "15:45",
        },
        "why": {
            "STRUCTURE": doc("ATM straddle, 0 DTE"),
            ("ENTRY_TIME_START", "ENTRY_TIME_END"): window("Enter 9:45\u201310:00am", "9:45", "10:00"),
            "PROFIT_TARGET_PCT": doc("Profit 25%"), "STOP_LOSS_PCT": _STOP_2X,
            "WING_WIDTH": chosen("naked ATM straddle: the platform forbids naked shorts, so 50-point "
                                 "wings (the WING_WIDTH maximum) are added"),
            "DAYS_OF_WEEK": _EVERY_DAY, "MAX_DAILY_TRADES": _ONE_A_DAY, "EXIT_TIME": _FLAT_345,
        },
        "unsupported": ("naked",),
    },
    "orb_up_call_debit": {
        "signal_type": "orb",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "15:45",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "call_debit_spread", "SHORT_CALL_DELTA": 0.5,
            "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 5.0, "ORB_FIRST_BAR": "09:31",
            "ORB_RANGE_END": "09:45", "ORB_PADDING_PCT": 0.3, "ORB_DIRECTION": "UP",
            "ORB_CONFIRMATION_CANDLES": 1, "ORB_CANDLE_MINUTES": 1, "PROFIT_TARGET_PCT": 50.0,
            "STOP_LOSS_PCT": 50.0, "EXIT_TIME": "15:45",
        },
        "why": {
            ("STRUCTURE", "SHORT_CALL_DELTA"): doc("ATM\u219250\u0394 call debit spread, 0 DTE"),
            ("ORB_PADDING_PCT", "ORB_DIRECTION"): doc("\"From today's high\" +0.3%"),
            "ORB_FIRST_BAR": doc("After 9:31am"),
            "ORB_RANGE_END": _RANGE_15, "ENTRY_TIME_START": _AT_RANGE_CLOSE,
            "ENTRY_TIME_END": chosen("entries stop at the 'flat 3:45pm' time"),
            ("PROFIT_TARGET_PCT", "STOP_LOSS_PCT"): doc("Profit 50%; stop 50%"),
            ("LONG_CALL_METHOD", "LONG_CALL_VALUE"): _ONE_STRIKE,
            ("ORB_CONFIRMATION_CANDLES", "ORB_CANDLE_MINUTES"): _ONE_BAR,
            "DAYS_OF_WEEK": _EVERY_DAY, "MAX_DAILY_TRADES": _ONE_A_DAY, "EXIT_TIME": _FLAT_345,
        },
    },
    "orb_down_put_debit": {
        "signal_type": "orb",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "15:45",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "put_debit_spread", "SHORT_PUT_DELTA": 0.5,
            "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5.0, "ORB_FIRST_BAR": "09:31",
            "ORB_RANGE_END": "09:45", "ORB_PADDING_PCT": 0.3, "ORB_DIRECTION": "DOWN",
            "ORB_CONFIRMATION_CANDLES": 1, "ORB_CANDLE_MINUTES": 1, "PROFIT_TARGET_PCT": 50.0,
            "STOP_LOSS_PCT": 50.0, "EXIT_TIME": "15:45",
        },
        "why": {
            ("STRUCTURE", "SHORT_PUT_DELTA"): doc("ATM\u219250\u0394 put debit spread, 0 DTE"),
            ("ORB_PADDING_PCT", "ORB_DIRECTION"): doc("\"From today's low\" \u22120.3%"),
            "ORB_FIRST_BAR": doc("After 9:31am"),
            "ORB_RANGE_END": _RANGE_15, "ENTRY_TIME_START": _AT_RANGE_CLOSE,
            "ENTRY_TIME_END": chosen("entries stop at the 'flat 3:45pm' time"),
            ("PROFIT_TARGET_PCT", "STOP_LOSS_PCT"): doc("Profit 50%; stop 50%"),
            ("LONG_PUT_METHOD", "LONG_PUT_VALUE"): _ONE_STRIKE,
            ("ORB_CONFIRMATION_CANDLES", "ORB_CANDLE_MINUTES"): _ONE_BAR,
            "DAYS_OF_WEEK": _EVERY_DAY, "MAX_DAILY_TRADES": _ONE_A_DAY, "EXIT_TIME": _FLAT_345,
        },
    },
    "orb_fade_credit_spread": {
        "signal_type": "orb_fade",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "10:31",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "ccs", "SHORT_CALL_DELTA": 0.3,
            "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 5.0, "ORB_FIRST_BAR": "09:31",
            "ORB_RANGE_END": "09:45", "ORB_FADE_PCT": 0.5, "ORB_FADE_BEFORE": "10:31",
            "ORB_DIRECTION": "UP", "PROFIT_TARGET_PCT": 50.0, "STOP_LOSS_PCT": 150.0, "EXIT_TIME": "15:45",
        },
        "why": {
            ("STRUCTURE", "SHORT_CALL_DELTA"): doc("30\u0394 call credit spread"),
            "ORB_FADE_PCT": doc("\"From today's high\" +0.5% Before 10:30am"),
            ("ORB_FADE_BEFORE", "ENTRY_TIME_END"): cutoff("+0.5% Before 10:30am", "10:30"),
            "ORB_DIRECTION": chosen("a call credit spread fades the upside extension only"),
            ("ORB_FIRST_BAR", "ORB_RANGE_END"): _RANGE_15, "ENTRY_TIME_START": _AT_RANGE_CLOSE,
            ("PROFIT_TARGET_PCT", "STOP_LOSS_PCT"): doc("Profit 50%; stop 150%"),
            ("LONG_CALL_METHOD", "LONG_CALL_VALUE"): _ONE_STRIKE,
            "DAYS_OF_WEEK": _EVERY_DAY, "MAX_DAILY_TRADES": _ONE_A_DAY, "EXIT_TIME": _FLAT_345,
        },
    },
    "orb_iron_condor": {
        "signal_type": "orb",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "10:01",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "ic", "SHORT_PUT_DELTA": 0.15,
            "SHORT_CALL_DELTA": 0.15, "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5.0,
            "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 5.0, "ORB_FIRST_BAR": "09:31",
            "ORB_RANGE_END": "09:45", "ORB_PADDING_PCT": 0.4, "ORB_DIRECTION": "BOTH",
            "ORB_CONFIRMATION_CANDLES": 1, "ORB_CANDLE_MINUTES": 1, "PROFIT_TARGET_PCT": 40.0,
            "STOP_LOSS_PCT": 100.0, "EXIT_TIME": "15:45",
        },
        "why": {
            ("STRUCTURE", "SHORT_PUT_DELTA", "SHORT_CALL_DELTA"): doc("15\u0394 IC, 0 DTE"),
            ("ORB_PADDING_PCT", "ORB_DIRECTION"): doc("Today's high/low move \u2265 0.4%"),
            "ENTRY_TIME_END": cutoff("move \u2265 0.4% Before 10:00am", "10:00"),
            ("ORB_FIRST_BAR", "ORB_RANGE_END"): _RANGE_15, "ENTRY_TIME_START": _AT_RANGE_CLOSE,
            "PROFIT_TARGET_PCT": doc("Profit 40%"), "STOP_LOSS_PCT": _STOP_2X,
            ("LONG_PUT_METHOD", "LONG_PUT_VALUE", "LONG_CALL_METHOD", "LONG_CALL_VALUE"): _ONE_STRIKE,
            ("ORB_CONFIRMATION_CANDLES", "ORB_CANDLE_MINUTES"): _ONE_BAR,
            "DAYS_OF_WEEK": _EVERY_DAY, "MAX_DAILY_TRADES": _ONE_A_DAY, "EXIT_TIME": _FLAT_345,
        },
    },
    "zero_dte_iron_condor_intraday": {
        "signal_type": "time",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "10:16",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "ic", "SHORT_PUT_DELTA": 0.1,
            "SHORT_CALL_DELTA": 0.1, "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5.0,
            "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 5.0, "PROFIT_TARGET_PCT": 25.0,
            "STOP_LOSS_PCT": 100.0, "EXIT_TIME": "15:45",
        },
        "why": {
            "STRUCTURE": doc("0DTE Iron Condor (intraday)"),
            ("ENTRY_TIME_START", "ENTRY_TIME_END"): window("Enter 9:45\u201310:15am ET", "9:45", "10:15"),
            ("SHORT_PUT_DELTA", "SHORT_CALL_DELTA"): doc("5\u201310\u0394 short strikes, 0 DTE"),
            "PROFIT_TARGET_PCT": doc("Profit 25\u201350%"),
            "STOP_LOSS_PCT": rule("'stop 2\u20133\u00d7 credit': the 2x end, STOP_LOSS_PCT 100 "
                                  "(improvements doc 3.1: '100% = 2x credit')"),
            ("LONG_PUT_METHOD", "LONG_PUT_VALUE", "LONG_CALL_METHOD", "LONG_CALL_VALUE"): _ONE_STRIKE,
            "DAYS_OF_WEEK": _EVERY_DAY, "MAX_DAILY_TRADES": _ONE_A_DAY,
            "EXIT_TIME": doc("flat by 3:45pm (timed exit)"),
        },
    },
    "delta_targeted_ic": {
        "signal_type": "time",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "11:01",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "ic", "SHORT_PUT_DELTA": 0.15,
            "SHORT_CALL_DELTA": 0.15, "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5.0,
            "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 5.0, "VIX_MIN": 12.0, "VIX_MAX": 25.0,
            "PROFIT_TARGET_PCT": 50.0, "STOP_LOSS_PCT": 300.0, "LATEST_STOP_TIME": "15:30",
            "EXIT_TIME": "15:45",
        },
        "why": {
            "STRUCTURE": doc("SPX 0DTE/Short-DTE Iron Condor"),
            ("ENTRY_TIME_START", "ENTRY_TIME_END"): window("between 9:45am\u201311:00am ET", "9:45", "11:00"),
            "DAYS_OF_WEEK": doc("Every trading day"),
            ("SHORT_PUT_DELTA", "SHORT_CALL_DELTA"): doc("15\u0394 short put and 15\u0394 short call"),
            ("VIX_MIN", "VIX_MAX"): doc("VIX between 12\u201325"),
            "PROFIT_TARGET_PCT": doc("Profit target 50% of credit"),
            "STOP_LOSS_PCT": doc("stop loss 300% of credit"),
            "LATEST_STOP_TIME": doc("latest stop time 3:30pm"),
            "EXIT_TIME": doc("timed exit fallback at 3:45pm"),
            ("LONG_PUT_METHOD", "LONG_PUT_VALUE", "LONG_CALL_METHOD", "LONG_CALL_VALUE"): chosen(
                "'secondary spread strike ... with Smart Spread Width': no smart width on the "
                "platform, one SPX strike (5 points)"),
            "MAX_DAILY_TRADES": _ONE_A_DAY,
        },
        "unsupported": ("Smart Spread Width",),
    },
    "pcs_price_vs_sma_pullback": {
        "signal_type": "time",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "15:59",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.3,
            "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5.0, "VIX_MAX": 30.0, "DAILY_SMA_DAYS": 20,
            "DAILY_SMA_MODE": "BELOW", "DAILY_SMA_PCT": 0.5, "PROFIT_TARGET_PCT": 25.0, "ITM_STOP_PCT": 2.0,
        },
        "why": {
            "STRUCTURE": doc("Sell naked puts"),
            ("LONG_PUT_METHOD", "LONG_PUT_VALUE"): chosen(
                "naked short put: the platform forbids naked shorts, so a one-strike (5-point) put "
                "credit spread is used"),
            "DAILY_SMA_MODE": doc("pulls back below a daily SMA"),
            "DAILY_SMA_DAYS": table("SMA Period (daily)"), "DAILY_SMA_PCT": table("Price vs MA (%)"),
            "VIX_MAX": table("VIX Level (max)"), "SHORT_PUT_DELTA": table("Delta (short put)"),
            "PROFIT_TARGET_PCT": table("Profit Target (%)"), "ITM_STOP_PCT": table("ITM Stop (%)"),
            ("ENTRY_TIME_START", "ENTRY_TIME_END"): _NO_TIME,
            "DAYS_OF_WEEK": _EVERY_DAY, "MAX_DAILY_TRADES": _ONE_A_DAY,
        },
        "unsupported": ("naked",),
    },
    "ccs_iv_rank_breakout": {
        "signal_type": "iv",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "15:59",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "short_strangle", "SHORT_PUT_OTM_PCT": 1.0,
            "SHORT_CALL_OTM_PCT": 1.0, "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5.0,
            "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 5.0, "IV_RANK_MIN": 30.0, "IV_RANK_MAX": 90.0,
            "IV_MIN": 15.0, "IV_MAX": 40.0, "IV_SOURCE": "ATM_0DTE", "PROFIT_TARGET_PCT": 50.0,
        },
        "why": {
            "STRUCTURE": doc("Sell strangles"),
            ("SHORT_PUT_OTM_PCT", "SHORT_CALL_OTM_PCT"): table("OTM Strike Distance (%)"),
            ("LONG_PUT_METHOD", "LONG_PUT_VALUE", "LONG_CALL_METHOD", "LONG_CALL_VALUE"): chosen(
                "naked short strangle: the platform forbids naked shorts, so a one-strike (5-point) "
                "wing is bought beyond each short strike"),
            "IV_RANK_MIN": table("IV Rank (min)"), "IV_RANK_MAX": table("IV Rank (max)"),
            "IV_MIN": table("IV (min)"), "IV_MAX": table("IV (max)"), "IV_SOURCE": _CHAIN_IV,
            "PROFIT_TARGET_PCT": table("Profit Target (%)"),
            ("ENTRY_TIME_START", "ENTRY_TIME_END"): _NO_TIME,
            "DAYS_OF_WEEK": _EVERY_DAY, "MAX_DAILY_TRADES": _ONE_A_DAY,
        },
        "unsupported": ("naked",),
    },
    "mech_ema_crossover_straddle": {
        "signal_type": "trend",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "15:59",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "long_straddle", "EMA_CROSS_FAST": 20, "EMA_CROSS_SLOW": 40,
            "EMA_CROSS_THRESHOLD_PCT": 0.05, "EMA_CROSS_DIRECTION": "EITHER", "PROFIT_TARGET_PCT": 100.0,
            "STOP_LOSS_PCT": 50.0,
        },
        "why": {
            "STRUCTURE": doc("Buy straddles"),
            "EMA_CROSS_FAST": table("Fast EMA Period"), "EMA_CROSS_SLOW": table("Slow EMA Period"),
            "EMA_CROSS_THRESHOLD_PCT": table("EMA Crossover Threshold (%)"),
            "EMA_CROSS_DIRECTION": doc("crosses above/below a longer EMA"),
            "ENTRY_TIME_START": table("Entry Time Window Start", "time"),
            "ENTRY_TIME_END": chosen("the table gives no end to the entry window: the platform's last bar"),
            "PROFIT_TARGET_PCT": table("Profit Target (%)"), "STOP_LOSS_PCT": table("Stop Loss (%)"),
            "DAYS_OF_WEEK": _EVERY_DAY, "MAX_DAILY_TRADES": _ONE_A_DAY,
        },
    },
    "zero_dte_breakeven_ic": {
        "signal_type": "time",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "10:30", "ENTRY_TIME_END": "15:45",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "ic", "SHORT_EM_PCT": 100.0, "SHORT_EM_RULE": "BREAKEVENS",
            "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5.0, "LONG_CALL_METHOD": "WIDTH",
            "LONG_CALL_VALUE": 5.0, "PROFIT_TARGET_PCT": 50.0, "STOP_LOSS_PCT": 100.0, "EXIT_TIME": "15:45",
        },
        "why": {
            "STRUCTURE": doc("0DTE Breakeven Iron Condor"),
            ("SHORT_EM_PCT", "SHORT_EM_RULE"): rule(
                "'Strikes placed at expected move (breakevens)': the breakevens at 100% of the live "
                "expected move (SHORT_EM_RULE BREAKEVENS, conventions.strike_rules)"),
            "ENTRY_TIME_START": doc("Enter after 10:30am"),
            ("ENTRY_TIME_END", "EXIT_TIME"): doc("timed exit 3:45pm"),
            "PROFIT_TARGET_PCT": doc("Profit 50%"), "STOP_LOSS_PCT": _STOP_2X,
            ("LONG_PUT_METHOD", "LONG_PUT_VALUE", "LONG_CALL_METHOD", "LONG_CALL_VALUE"): _ONE_STRIKE,
            "DAYS_OF_WEEK": _EVERY_DAY, "MAX_DAILY_TRADES": _ONE_A_DAY,
        },
    },
    "orb_vix_pcs_sweep": {
        "signal_type": "orb",
        "params": {
            "DAYS_OF_WEEK": _ALL_DAYS, "ENTRY_TIME_START": "10:30", "ENTRY_TIME_END": "15:59",
            "MAX_DAILY_TRADES": 1, "STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.2,
            "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5.0, "VIX_MIN": 15.0, "VIX_MAX": 25.0,
            "ORB_FIRST_BAR": "09:31", "ORB_RANGE_END": "10:30", "ORB_PADDING_PCT": 0.1,
            "ORB_DIRECTION": "UP", "ORB_CONFIRMATION_CANDLES": 1, "PROFIT_TARGET_PCT": 25.0,
            "STOP_LOSS_PCT": 200.0,
        },
        "why": {
            ("VIX_MIN", "VIX_MAX", "SHORT_PUT_DELTA", "PROFIT_TARGET_PCT", "STOP_LOSS_PCT",
             "STRUCTURE"): chosen("untraceable demo sweep row: its old values (VIX 15-25, 20 delta "
                                  "put credit spread, PT 25, SL 200)"),
            ("ORB_FIRST_BAR", "ORB_RANGE_END", "ORB_PADDING_PCT", "ORB_CONFIRMATION_CANDLES",
             "ENTRY_TIME_START", "ENTRY_TIME_END"): chosen(
                "the orb entry model's defaults, written explicitly"),
            "ORB_DIRECTION": chosen("a put credit spread is the bullish side"),
            ("LONG_PUT_METHOD", "LONG_PUT_VALUE"): _ONE_STRIKE,
            "DAYS_OF_WEEK": _EVERY_DAY, "MAX_DAILY_TRADES": _ONE_A_DAY,
        },
    },
}


def parse_sweep_table(section: list[str]) -> dict[str, tuple[str, str, str]]:
    """``| Parameter | Min | Max | Step |`` rows of a sweep-table section."""
    out: dict[str, tuple[str, str, str]] = {}
    for line in section:
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 4 or cells[0] in ("Parameter", "") or set(cells[0]) <= set("-: "):
            continue
        out[cells[0]] = (cells[1], cells[2], cells[3])
    return out


def _table_number(text: str) -> float:
    text = text.strip()
    if re.fullmatch(r"\d{1,2}:\d{2}", text):
        h, mi = text.split(":")
        return int(h) * 60 + int(mi)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(?: min)?", text)
    if not m:
        raise ValueError(f"not a table number: {text!r}")
    return float(m.group(1))


def _table_row(row: tuple[str, str, str]) -> tuple[float, float, float]:
    """(min, max, step) of a sweep-table row; a '-' max / step is one value ('30.0 | - | -')."""
    lo = _table_number(row[0])
    hi = lo if row[1].strip() == "-" else _table_number(row[1])
    step = 0.0 if row[2].strip() == "-" else _table_number(row[2])
    return lo, hi, step


def _table_value(param: str, value: Any, kind: str) -> float:
    if kind == "value":
        return float(value)
    minutes = _clock(value)
    if minutes is None:
        raise ValueError(f"{param}={value!r} is not HH:MM")
    if kind == "time":
        return minutes
    if kind == "last_minute":
        return minutes - 1
    if kind == "orb_lookback":
        return minutes - (9 * 60 + 30)
    raise ValueError(f"unknown table kind {kind!r}")


def _hm(text: str) -> int:
    """'9:45' / '09:45' -> minutes since midnight (source times are 12-hour without AM/PM)."""
    h, mi = (int(x) for x in text.split(":"))
    if h < 8:  # 1:30 written without PM
        h += 12
    return h * 60 + mi


def _value_in_quote(value: Any, quote: str) -> bool:
    """Is a numeric value written in the quote (as a number, delta or clock time)?"""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return True
    if isinstance(value, str):
        m = _clock(value)
        if m is None:
            return True  # enums / structures: the quote documents them, no number to match
        h, mi = divmod(m, 60)
        return f"{h}:{mi:02d}" in quote or (h > 12 and f"{h - 12}:{mi:02d}" in quote)
    numbers = {float(n) for n in re.findall(r"\d+(?:\.\d+)?", quote)}
    return any(math.isclose(float(value), n, abs_tol=1e-9) or
               math.isclose(float(value) * 100, n, abs_tol=1e-9) for n in numbers)


def check_hand_built(where: str, entry: dict[str, Any], fixture: dict[str, Any],
                     section: Optional[list[str]], rep: Report) -> None:
    """Compare a prose/sweep-table entry with its HAND_BUILT fixture, and the fixture with the doc."""
    params, want = entry["parameters"], fixture["params"]
    if entry.get("signal_type") != fixture.get("signal_type"):
        rep.err(where, f"signal_type {entry.get('signal_type')!r} but the HAND_BUILT fixture gives "
                       f"{fixture.get('signal_type')!r}")
    for key in sorted(set(params) | set(want)):
        if key not in want:
            rep.err(where, f"{key}={params[key]!r} is not in the HAND_BUILT fixture (not derived "
                           "from the source)")
        elif key not in params:
            rep.err(where, f"{key} missing; the HAND_BUILT fixture gives {want[key]!r}")
        elif not _num_eq(params[key], want[key]):
            rep.err(where, f"{key}={params[key]!r} but the HAND_BUILT fixture gives {want[key]!r}")
    explained: dict[str, Any] = {}
    for keys, why in fixture["why"].items():
        for key in (keys if isinstance(keys, tuple) else (keys,)):
            if key in explained:
                rep.err(where, f"HAND_BUILT explains {key} twice")
            explained[key] = why
    for key in want:
        if key not in explained:
            rep.err(where, f"HAND_BUILT gives {key} without saying where it comes from")
    text = _norm("\n".join(section)) if section is not None else None
    rows = parse_sweep_table(section) if section is not None else {}
    for key, why in explained.items():
        if key not in want:
            rep.err(where, f"HAND_BUILT explains {key}, which is not a parameter")
            continue
        kind, value = why[0], want[key]
        if kind in ("doc", "window", "cutoff"):
            if text is None:
                rep.err(where, f"{key}: a {kind} reason needs a traceable source")
                continue
            if _norm(why[1]) not in text:
                rep.err(where, f"{key}: quote {why[1]!r} is not in the cited section")
        if kind == "doc":
            if not _value_in_quote(value, why[1]):
                rep.err(where, f"{key}={value!r} is not written in its quote {why[1]!r}")
        elif kind == "window":
            start, end = wt_window(_hm(why[2]), _hm(why[3]))
            if key == "ENTRY_TIME_START" and value != start:
                rep.err(where, f"{key}={value!r}: the window {why[2]}-{why[3]} starts at {start}")
            if key == "ENTRY_TIME_END" and value != end:
                rep.err(where, f"{key}={value!r}: the window {why[2]}-{why[3]} ends at {end} "
                               "(exclusive, one entry-window convention)")
            if key not in ("ENTRY_TIME_START", "ENTRY_TIME_END"):
                rep.err(where, f"{key}: a window reason is for ENTRY_TIME_START/END")
        elif kind == "cutoff":
            end = wt_window(_clock(PLATFORM_OPEN), _hm(why[2]))[1]
            if value != end:
                rep.err(where, f"{key}={value!r}: 'before {why[2]}' (inclusive) ends at {end}")
        elif kind == "table":
            row = rows.get(why[1])
            if row is None:
                rep.err(where, f"{key}: sweep-table row {why[1]!r} is not in the cited section")
                continue
            lo, hi, step = _table_row(row)
            v = _table_value(key, value, why[2])
            k = (v - lo) / step if step else 0.0
            if not (lo - 1e-9 <= v <= hi + 1e-9) or not math.isclose(k, round(k), abs_tol=1e-6):
                rep.err(where, f"{key}={value!r} is outside the {why[1]!r} row {row}")
        elif kind in ("rule", "chosen"):
            if not str(why[1]).strip():
                rep.err(where, f"{key}: a {kind} reason must say why")
        else:
            rep.err(where, f"{key}: unknown reason kind {kind!r}")
    text_u = " ".join(entry.get("unsupported", [])).lower()
    for keyword in fixture.get("unsupported", ()):
        if keyword.lower() not in text_u:
            rep.err(where, f"the source's inexpressible '{keyword}' is not in 'unsupported'")


def sweep_table_bounds(docs: "Docs", entry: dict[str, Any]) -> dict[str, tuple[float, float]]:
    """``{param: (lo, hi)}`` for the parameters a HAND_BUILT entry takes from a sweep table."""
    fixture = HAND_BUILT.get(entry.get("strategy_id"))
    source = entry.get("source") or {}
    if fixture is None or not source.get("doc"):
        return {}
    rows = parse_sweep_table(docs.section(source["doc"], source["section"]) or [])
    out: dict[str, tuple[float, float]] = {}
    for keys, why in fixture["why"].items():
        for key in (keys if isinstance(keys, tuple) else (keys,)):
            if why[0] == "table" and why[2] == "value" and why[1] in rows:
                lo, hi, _ = _table_row(rows[why[1]])
                out[key] = (lo, hi)
    return out


# ---------------------------------------------------------------------------
# The specification's starter strategy (SPX_Backtester/backtester_prompt.md)
# ---------------------------------------------------------------------------

SPEC_SECTION = "### Starter Schema Example: `samples/orb_vix_pcs_single.json`"
_SPEC_DAY_LETTERS = {"M": "Monday", "T": "Tuesday", "W": "Wednesday", "R": "Thursday", "F": "Friday"}


def spec_strategies(docs: "Docs") -> dict[str, dict[str, Any]]:
    """Strategies of the JSON example in the specification (``{id: strategy}``)."""
    section = docs.section(SPEC_DOC, SPEC_SECTION) or []
    text = "\n".join(section)
    start = text.find("```json")
    if start < 0:
        return {}
    # the example's closing fence is missing in the document: decode the first JSON value
    try:
        payload, _ = json.JSONDecoder().raw_decode(text[start + len("```json"):].lstrip())
    except json.JSONDecodeError:
        return {}
    return {s["id"]: s for s in payload.get("strategies", []) if isinstance(s, dict) and "id" in s}


def expected_from_spec(spec: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, dict]]:
    """(signal_type, parameters, sweeps) of a specification strategy, in canonical form.

    The mapping: DAYS_OF_WEEK letters -> weekday names; ``platform_entry_window``
    -> ENTRY_TIME_START/END; legacy USE_TRAILING_STOP=true -> EXIT_METHOD
    trailing_profit (CONTRACT rule 4); ``null`` values (gates switched off) are
    left out; STRUCTURE comes from the name (no silent default, CONTRACT rule 2).
    Every other parameter is copied verbatim (nothing is added: the example has
    no MAX_DAILY_TRADES, its dual-side positions are capped by the trigger
    counts).
    """
    params: dict[str, Any] = {}
    sweeps: dict[str, dict] = {}
    for name, wrapped in spec.get("parameters", {}).items():
        value = wrapped.get("value")
        sweep = wrapped.get("sweep") or {}
        if sweep.get("enabled"):
            sweeps[name] = sweep
        if value is None:
            continue
        if name == "DAYS_OF_WEEK":
            value = [_SPEC_DAY_LETTERS[c] for c in str(value)]
        if name == "USE_TRAILING_STOP":
            if value:
                params["EXIT_METHOD"] = "trailing_profit"
            continue
        params[name] = value
    window_ = spec.get("platform_entry_window") or {}
    if window_:
        params["ENTRY_TIME_START"], params["ENTRY_TIME_END"] = window_["start"], window_["end"]
    for label, structure in (("Put Credit Spread", "pcs"), ("Call Credit Spread", "ccs"),
                             ("Iron Condor", "ic")):
        if label in spec.get("name", ""):
            params["STRUCTURE"] = structure
            break
    return spec.get("signal_type", ""), params, sweeps


def check_spec_entry(where: str, entry: dict[str, Any], spec: dict[str, Any], rep: Report) -> None:
    signal, want, _ = expected_from_spec(spec)
    if entry["signal_type"] != signal:
        rep.err(where, f"signal_type '{entry['signal_type']}' but the specification gives '{signal}'")
    if entry.get("name") != spec.get("name"):
        rep.err(where, f"name {entry.get('name')!r} but the specification gives {spec.get('name')!r}")
    params = entry["parameters"]
    for key in sorted(set(params) | set(want)):
        if key not in want:
            rep.err(where, f"{key}={params[key]!r} is not in the specification")
        elif key not in params:
            rep.err(where, f"{key} missing; the specification gives {want[key]!r}")
        elif not _num_eq(params[key], want[key]):
            rep.err(where, f"{key}={params[key]!r} but the specification gives {want[key]!r}")


def check_spec_sweeps(where: str, entry: dict[str, Any], spec: dict[str, Any], rep: Report) -> None:
    """A sample of the spec strategy sweeps only what the spec sweeps, inside its bounds."""
    _, _, sweeps = expected_from_spec(spec)
    for name, wrapped in entry["parameters"].items():
        sweep = wrapped.get("sweep")
        if not sweep:
            continue
        ref = sweeps.get(name)
        if ref is None:
            rep.err(where, f"{name}: the specification does not sweep it")
            continue
        lo = min(ref["values"]) if "values" in ref else ref["min"]
        hi = max(ref["values"]) if "values" in ref else ref["max"]
        points = sweep_points(sweep)
        if min(points) < lo - 1e-9 or max(points) > hi + 1e-9:
            rep.err(where, f"{name}: sweep {points} leaves the specification's range {lo}..{hi}")


# ---------------------------------------------------------------------------
# Source units and coverage
# ---------------------------------------------------------------------------

#: A 0-DTE marker in a 50-strategies table row ("0 DTE", "0DTE", "0-2 DTE").
_ZERO_DTE = re.compile("\\b0 ?DTE\\b|\\b0[\u2013-]\\d+ DTE\\b")


def _fifty_row(text: Optional[str]) -> Optional[int]:
    m = re.match(r"^\|\s*(\d+)\s*\|", str(text or ""))
    return int(m.group(1)) if m else None


def source_units(docs: "Docs") -> dict[tuple[str, str], str]:
    """Every same-day unit of the source documents -> a readable label.

    IRA sections, bot-settings ``Raw:`` strings, mechanical strategies, the
    0DTE rows of the 50-strategies tables, the SPX strategies of the
    improvements doc (backtester_prompt.md: '[0dte variants only]', '[SPX 0DTE
    only]') and the specification's starter strategies.
    """
    units: dict[tuple[str, str], str] = {}
    for line in docs.lines(IRA_DOC) or []:
        if line.startswith("### "):
            units[(IRA_DOC, _norm(line))] = "IRA " + line[4:]
    heading = ""
    for line in docs.lines(BS_DOC) or []:
        if line.startswith("#"):
            heading = line.lstrip("# ")
        if line.startswith("Raw: `"):
            raw = line.split("Raw: `", 1)[1].rstrip().rstrip("`")
            units[(BS_DOC, raw)] = "bot settings " + heading
    for line in docs.lines(MECH_DOC) or []:
        if line.startswith("## Strategy "):
            units[(MECH_DOC, _norm(line))] = "mechanical " + line[3:]
    for line in docs.lines(FIFTY_DOC) or []:
        row = _fifty_row(line)
        if row is not None and _ZERO_DTE.search(line):
            units[(FIFTY_DOC, str(row))] = f"50-strategies row #{row}"
    for line in docs.lines(IMPROVE_DOC) or []:
        if line.startswith("### Strategy "):
            section = docs.section(IMPROVE_DOC, line) or []
            if any(ln.startswith("- **Instrument:**") and "SPX" in ln for ln in section):
                units[(IMPROVE_DOC, _norm(line))] = "improvements " + line[4:]
    for sid in spec_strategies(docs):
        units[(SPEC_DOC, sid)] = f"specification strategy {sid}"
    return units


def unit_of(entry: dict[str, Any], docs: "Docs") -> Optional[tuple[str, str]]:
    """The source unit an entry (kept or excluded) stands for, or None."""
    source = entry.get("source") or {}
    doc_, heading, quote = source.get("doc"), source.get("section"), source.get("quote")
    if doc_ is None or heading is None:
        return None
    if doc_ == BS_DOC:
        raw, _ = select_raw(docs.section(doc_, heading) or [], quote)
        return (doc_, raw) if raw is not None else None
    if doc_ == FIFTY_DOC:
        row = _fifty_row(quote)
        return (doc_, str(row)) if row is not None else None
    if doc_ == SPEC_DOC:
        m = re.search(r'"id":\s*"([^"]+)"', str(quote or ""))
        return (doc_, m.group(1)) if m else None
    return (doc_, _norm(heading))


def _mech_min_dte(section: list[str]) -> Optional[float]:
    row = parse_sweep_table(section).get("DTE")
    return _table_number(row[0]) if row else None


#: IRA settings that a platform-data exclusion can rest on.
#: (an IV rank, IV level or N-day SMA is encoded, from bundled market data or the chain).
IRA_PLATFORM_SETTINGS = ("Min Total GEX", "Max Total GEX", "Min GEX Call Wall", "Max GEX Call Wall",
                         "Min GEX Put Wall", "Max GEX Put Wall", "Min GEX Flip Level", "Max GEX Flip Level",
                         "Min SPX Beta Weight", "Max SPX Beta Weight", "IV Diff %")
#: bot-settings ``unsupported`` keywords (expected_from_raw) that are platform data.
BS_PLATFORM_KEYWORDS = ("GEX",)


def check_exclusion_source(where: str, entry: dict[str, Any], section: list[str],
                           kept_by_id: dict[str, Any], docs: "Docs", rep: Report) -> None:
    """The category (and the facts its reason states) agree with the source."""
    category, doc_ = entry["category"], entry["source"]["doc"]
    heading = entry["source"]["section"]
    reason = str(entry.get("reason", ""))
    expected: Optional[Expected] = None
    if doc_ == IRA_DOC:
        table_ = parse_ira_table(section)
        dte = int(table_.get("Target DTE", "0") or 0)
        tv = "[TV]" in heading
        if category == "multi_dte" and dte == 0:
            rep.err(where, "category multi_dte but the source is 0 DTE")
        if category == "external_signal" and not tv:
            rep.err(where, "category external_signal but the source is not a [TV] bot")
        if tv and dte == 0 and category != "external_signal":
            rep.err(where, f"a same-day [TV] bot is external_signal, not {category}")
        if dte > 0 and category not in ("multi_dte", "external_signal"):
            rep.err(where, f"the source is {dte} DTE: category multi_dte, not {category}")
        if category == "platform_data" and not any(k in table_ for k in IRA_PLATFORM_SETTINGS):
            rep.err(where, "category platform_data but the source has no platform-only setting")
        if category == "not_expressible" and not expected_from_ira(table_).problems:
            rep.err(where, "category not_expressible but the source maps to a builder")
        facts = (("Frequency", r"Frequency (\w+)", table_.get("Frequency")),
                 ("Max Entries Per Day", r"up to (\d+) entries", table_.get("Max Entries Per Day")),
                 ("Target DTE", r"Target DTE (\d+)", table_.get("Target DTE")))
        for label, pattern, actual in facts:
            for said in re.findall(pattern, reason):
                if said != actual:
                    rep.err(where, f"the reason says {label} {said} but the source has {actual}")
        if category == "duplicate":
            expected = expected_from_ira(table_)
    elif doc_ == BS_DOC:
        raw, _ = select_raw(section, entry["source"].get("quote"))
        if raw is not None:
            ex = expected_from_raw(raw)
            if category == "multi_dte" and ex.dte == 0:
                rep.err(where, "category multi_dte but the source is 0 DTE")
            if ex.dte != 0 and category != "multi_dte":
                rep.err(where, f"the source is {ex.dte} DTE: category multi_dte, not {category}")
            if category == "external_signal":
                rep.err(where, "category external_signal but bot-settings bots have no external signal")
            if category == "platform_data" and not any(
                    k.lower() in " ".join(ex.unsupported).lower() for k in BS_PLATFORM_KEYWORDS):
                rep.err(where, "category platform_data but the source has no platform-only setting")
            if category == "duplicate":
                expected = ex
    elif doc_ == FIFTY_DOC:
        row = _fifty_row(entry["source"].get("quote"))
        line = next((ln for ln in docs.lines(doc_) or [] if _fifty_row(ln) == row), "")
        if row is None:
            rep.err(where, "a 50-strategies source needs a quote that starts with its row '| N |'")
        elif category == "multi_dte" and _ZERO_DTE.search(line):
            rep.err(where, f"category multi_dte but row #{row} is a 0DTE row")
    elif doc_ == MECH_DOC and category == "multi_dte":
        low = _mech_min_dte(section)
        if low is not None and low == 0:
            rep.err(where, "category multi_dte but the source's DTE range includes 0")
    if category == "duplicate":
        owner = kept_by_id.get(entry.get("duplicate_of"))
        if owner is None:
            return
        if expected is not None:
            if not entry_matches(owner, expected):
                rep.err(where, f"duplicate_of '{owner['strategy_id']}' but the source's values "
                               "differ from that strategy's")
        elif unit_of(owner, docs) != unit_of(entry, docs):
            rep.err(where, "duplicate_of a strategy with a different source")


def entry_matches(entry: dict[str, Any], ex: Expected) -> bool:
    """Does a kept entry carry exactly the values derived from a source?"""
    if ex.problems or ex.dte != 0 or entry["signal_type"] != ex.signal_type:
        return False
    params = entry["parameters"]
    return all(_num_eq(ex.params.get(k), params.get(k)) for k in SOURCE_OWNED)


# ---------------------------------------------------------------------------
# File checks
# ---------------------------------------------------------------------------


def check_file_bytes(path: Path, rep: Report) -> Optional[Any]:
    try:
        where = path.relative_to(ROOT).as_posix()
    except ValueError:
        where = path.name
    try:
        raw = path.read_bytes()
    except OSError as exc:
        rep.err(where, f"cannot read: {exc}")
        return None
    try:
        raw.decode("ascii")
    except UnicodeDecodeError:
        rep.err(where, "file is not ASCII; write non-ASCII as \\u escapes (ensure_ascii=True)")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        rep.err(where, f"invalid JSON: {exc}")
        return None
    for path_, key, value in _walk(data):
        if key == "starlark_code":
            rep.err(where, f"{path_}: stale embedded starlark_code (the importer regenerates code)")
        if isinstance(value, str) and _MOJIBAKE.search(value):
            rep.err(where, f"{path_}.{key}: mojibake {value!r}")
    return data


def _quote_text(doc_: str, section: list[str], quote: Optional[str], docs: Docs) -> list[str]:
    """The text a HAND_BUILT quote must be in: a 50-strategies row, else the whole section."""
    if doc_ == FIFTY_DOC:
        row = _fifty_row(quote)
        return [ln for ln in docs.lines(doc_) or [] if row is not None and _fifty_row(ln) == row]
    return section


def check_unsupported_line(where: str, line: str, rep: Report) -> None:
    """One ``unsupported`` line: a real limit, of exactly one class, not one the generator lifted."""
    classes = [c for c, phrase in UNSUPPORTED_CLASSES.items() if phrase in line]
    if len(classes) != 1:
        rep.err(where, f"unsupported line {line[:60]!r} must say exactly one of "
                       f"{sorted(UNSUPPORTED_CLASSES.values())} (found {classes or 'none'})")
    for start in NOT_A_GAP:
        if line.startswith(start):
            rep.err(where, f"unsupported line {line[:60]!r} is expressible or moot (not_a_gap): "
                           "say it in notes")
    for word in LIFTED:
        if word.lower() in line.lower():
            rep.err(where, f"unsupported line {line[:60]!r} mentions {word!r}, which the generator "
                           "now encodes")


def check_canonical(data: Any, docs: Docs, rep: Report) -> None:
    where0 = "strategies_import.json"
    if not isinstance(data, dict) or not isinstance(data.get("strategies"), list):
        rep.err(where0, "top level must be an object with a 'strategies' list")
        return
    extra = set(data) - CANON_TOP_KEYS
    if extra:
        rep.err(where0, f"unknown top-level keys {sorted(extra)}")
    conventions = data.get("conventions", {})
    if not isinstance(conventions, dict) or not all(isinstance(v, str) for v in conventions.values()):
        rep.err(where0, "conventions must be an object of strings")
    else:
        for word in LIFTED:
            if word.lower() in conventions.get("not_encoded", "").lower():
                rep.err(where0, f"conventions.not_encoded says {word!r} is not encoded, but the "
                                "generator encodes it")
    ids: dict[str, str] = {}
    kept_units: dict[tuple[str, str], str] = {}
    specs = spec_strategies(docs)
    units = source_units(docs)
    for i, entry in enumerate(data["strategies"]):
        sid = entry.get("strategy_id", f"#{i}") if isinstance(entry, dict) else f"#{i}"
        where = f"{where0}:{sid}"
        if not isinstance(entry, dict):
            rep.err(where, "entry must be an object")
            continue
        missing = STRATEGY_KEYS_REQUIRED - set(entry)
        unknown = set(entry) - STRATEGY_KEYS_REQUIRED - STRATEGY_KEYS_OPTIONAL
        if missing or unknown:
            rep.err(where, f"missing {sorted(missing)} / unknown {sorted(unknown)} keys")
            continue
        if not re.fullmatch(r"[a-z0-9_]+", sid):
            rep.err(where, "strategy_id must be lower_snake_case")
        if sid in ids:
            rep.err(where, f"duplicate strategy_id (also {ids[sid]})")
        ids[sid] = where
        unsupported = entry.get("unsupported", [])
        if not isinstance(unsupported, list) or not all(isinstance(u, str) and u for u in unsupported):
            rep.err(where, "unsupported must be a list of non-empty strings")
        else:
            for line in unsupported:
                check_unsupported_line(where, line, rep)
        lint_definition(where, entry["signal_type"], entry["parameters"], rep)
        section = check_source(where, entry["source"], entry.get("notes"), docs, rep)
        source = entry["source"] if isinstance(entry["source"], dict) else {}
        doc_, quote = source.get("doc"), source.get("quote")
        if section is None and doc_ is not None:
            continue  # the citation itself is broken (reported by check_source)
        unit = unit_of(entry, docs)
        if unit is not None:
            if unit in kept_units:
                rep.err(where, f"the same source as {kept_units[unit]}: keep one definition per "
                               "source variant and list the other under excluded (duplicate)")
            kept_units.setdefault(unit, where)
            if unit not in units:
                rep.err(where, f"the source is not a same-day unit of {doc_} (multi-day or not "
                               "SPX): list it under excluded")
        if sid in HAND_BUILT:
            if doc_ in (IRA_DOC, BS_DOC, SPEC_DOC):
                rep.err(where, "HAND_BUILT is for prose / sweep-table sources; this source is "
                               "compared setting by setting")
            check_hand_built(where, entry, HAND_BUILT[sid],
                             _quote_text(doc_, section, quote, docs) if doc_ else None, rep)
        elif doc_ == IRA_DOC:
            if "[TV]" in source["section"]:
                rep.err(where, "a [TV] bot's entry is an external TradingView alert: list it under "
                               "excluded (external_signal)")
            compare_expected(where, entry, expected_from_ira(parse_ira_table(section)), rep)
        elif doc_ == BS_DOC:
            raw, problem = select_raw(section, quote)
            if raw is None:
                rep.err(where, f"source: {problem}")
            else:
                compare_expected(where, entry, expected_from_raw(raw), rep)
        elif doc_ == SPEC_DOC:
            spec = specs.get(unit[1]) if unit is not None else None
            if spec is None:
                rep.err(where, "the quote must name a strategy of the specification's JSON example "
                               "('\"id\": \"...\",')")
            else:
                check_spec_entry(where, entry, spec, rep)
        else:
            rep.err(where, "no value check for this source: add a HAND_BUILT fixture entry")

    kept_by_id = {s["strategy_id"]: s for s in data["strategies"]
                  if isinstance(s, dict) and "strategy_id" in s}
    for sid in HAND_BUILT:
        if sid not in kept_by_id:
            rep.err(f"{where0}:{sid}", "HAND_BUILT strategy is missing from the set (removing a kept "
                                        "strategy needs an 'excluded' entry and a fixture update)")
    covered = dict(kept_units)
    for i, entry in enumerate(data.get("excluded", [])):
        sid = entry.get("strategy_id", f"#{i}") if isinstance(entry, dict) else f"#{i}"
        where = f"{where0}:excluded:{sid}"
        if not isinstance(entry, dict):
            rep.err(where, "entry must be an object")
            continue
        missing = EXCLUDED_KEYS_REQUIRED - set(entry)
        unknown = set(entry) - EXCLUDED_KEYS_REQUIRED - {"duplicate_of"}
        if missing or unknown:
            rep.err(where, f"missing {sorted(missing)} / unknown {sorted(unknown)} keys")
            continue
        if sid in ids:
            rep.err(where, f"duplicate strategy_id (also {ids[sid]})")
        ids[sid] = where
        category = entry["category"]
        if category not in EXCLUDED_CATEGORIES:
            rep.err(where, f"category must be one of {sorted(EXCLUDED_CATEGORIES)}")
        if not str(entry["reason"]).strip():
            rep.err(where, "reason is empty")
        if category == "duplicate":
            if entry.get("duplicate_of") not in kept_by_id:
                rep.err(where, f"duplicate_of '{entry.get('duplicate_of')}' is not a kept strategy")
        elif "duplicate_of" in entry:
            rep.err(where, "duplicate_of is only for category 'duplicate'")
        section = check_source(where, entry["source"], entry.get("reason"), docs, rep)
        if section is None:
            continue
        unit = unit_of(entry, docs)
        if unit is not None:
            if category != "duplicate" and unit in kept_units:
                rep.err(where, f"the source is kept as {kept_units[unit]} and excluded as {category}")
            covered.setdefault(unit, where)
        check_exclusion_source(where, entry, section, kept_by_id, docs, rep)

    for unit, label in units.items():
        if unit not in covered:
            rep.err(where0, f"{label} is neither kept nor excluded (every source strategy must "
                            "be in the set or listed under 'excluded' with a reason)")


def sweep_points(sweep: dict[str, Any]) -> list[Any]:
    """The values a sample sweep gives (``values``, or ``min``..``max`` by ``step``)."""
    if "values" in sweep:
        return list(sweep["values"])
    lo, hi, step = float(sweep["min"]), float(sweep["max"]), float(sweep["step"])
    n = int(math.floor((hi - lo) / step + 1e-9))
    return [round(lo + i * step, 10) for i in range(n + 1)]


def check_samples(canonical: Any, rep: Report, seen_ids: dict[str, str],
                  docs: Optional[Docs] = None) -> list[dict]:
    """Samples equal a fresh regeneration; sweeps are valid. Returns flattened sample entries."""
    try:
        expected = sample_builder().build_samples(canonical)
    except KeyError as exc:
        rep.err("SAMPLE_FILES", str(exc))
        return []
    flattened: list[dict] = []
    by_id = {s["strategy_id"]: s for s in canonical["strategies"]}
    for filename, payload in expected.items():
        path = SAMPLES_DIR / filename
        where0 = f"samples/{filename}"
        on_disk = check_file_bytes(path, rep)
        if on_disk is None:
            continue
        # Line endings are git's business (core.autocrlf may check files out as CRLF).
        stored = path.read_bytes().replace(b"\r\n", b"\n")
        if on_disk != payload or stored != sample_builder().dumps(payload).encode("ascii"):
            rep.err(where0, "out of date; run scripts/build_sample_strategies.py")
        flattened += check_sample_entries(where0, on_disk, by_id, rep, seen_ids, docs)
    return flattened


def check_sample_entries(where0: str, payload: dict[str, Any], by_id: dict[str, Any],
                         rep: Report, seen_ids: dict[str, str],
                         docs: Optional[Docs] = None) -> list[dict]:
    flattened: list[dict] = []
    specs = spec_strategies(docs) if docs is not None else {}
    for entry in payload.get("strategies", []):
        sid = entry.get("strategy_id")
        where = f"{where0}:{sid}"
        missing = SAMPLE_KEYS_REQUIRED - set(entry)
        if missing:
            rep.err(where, f"missing keys {sorted(missing)}")
            continue
        if sid in seen_ids:
            rep.err(where, f"strategy_id collides with {seen_ids[sid]} (CLEAN-11)")
        seen_ids[sid] = where
        canon = by_id.get(entry["derived_from"])
        if canon is None:
            rep.err(where, f"derived_from '{entry['derived_from']}' is not canonical")
            continue
        plain = {k: v["value"] for k, v in entry["parameters"].items()}
        if plain != canon["parameters"]:
            rep.err(where, "parameters differ from the canonical definition")
        bounds = sweep_table_bounds(docs, canon) if docs is not None else {}
        for name, wrapped in entry["parameters"].items():
            sweep = wrapped.get("sweep")
            if not sweep:
                continue
            if not sweep.get("enabled"):
                rep.err(where, f"{name}: write a sweep only when it is enabled")
            if "values" not in sweep and not ({"min", "max", "step"} <= set(sweep)):
                rep.err(where, f"{name}: sweep needs values or min/max/step")
                continue
            if "values" not in sweep and (sweep["step"] <= 0 or sweep["min"] > sweep["max"]):
                rep.err(where, f"{name}: bad sweep range {sweep}")
                continue
            points = sweep_points(sweep)
            base = plain[name]
            if "values" not in sweep and not (sweep["min"] <= base <= sweep["max"]):
                rep.err(where, f"{name}: value {base} is outside its sweep {sweep}")
            if name in bounds:
                lo, hi = bounds[name]
                if min(points) < lo - 1e-9 or max(points) > hi + 1e-9:
                    rep.err(where, f"{name}: sweep {points} leaves the source's range {lo:g}..{hi:g}")
        spec = specs.get(entry["derived_from"])
        if spec is not None:
            check_spec_sweeps(where, entry, spec, rep)
        flattened.append(entry)
    return flattened


# ---------------------------------------------------------------------------
# Mutation tests: every audited defect class must be caught by the checks
# ---------------------------------------------------------------------------


def _strategy(data: dict[str, Any], sid: str) -> dict[str, Any]:
    return next(s for s in data["strategies"] if s["strategy_id"] == sid)


def _set(sid: str, **changes: Any):
    def mutate(data: dict[str, Any]) -> None:
        _strategy(data, sid)["parameters"].update(changes)
    return mutate


def _drop(sid: str, *names: str):
    def mutate(data: dict[str, Any]) -> None:
        for name in names:
            _strategy(data, sid)["parameters"].pop(name)
    return mutate


def _field(sid: str, key: str, value: Any):
    def mutate(data: dict[str, Any]) -> None:
        _strategy(data, sid)[key] = value
    return mutate


def _add_copy(sid: str, new_id: str, **source: Any):
    def mutate(data: dict[str, Any]) -> None:
        entry = copy.deepcopy(_strategy(data, sid))
        entry["strategy_id"] = new_id
        entry["source"].update(source)
        data["strategies"].append(entry)
    return mutate


def _remove(data: dict[str, Any], sid: str) -> None:
    data["strategies"] = [s for s in data["strategies"] if s["strategy_id"] != sid]


def _moved_to_excluded(sid: str, category: str):
    """A kept strategy listed under 'excluded' instead, with ``category``."""
    def mutate(data: dict[str, Any]) -> None:
        entry = _strategy(data, sid)
        _remove(data, sid)
        data["excluded"].append({"strategy_id": sid, "name": entry["name"], "source": entry["source"],
                                 "category": category, "reason": "probe"})
    return mutate


def _excluded_set(sid: str, **changes: Any):
    def mutate(data: dict[str, Any]) -> None:
        next(e for e in data["excluded"] if e["strategy_id"] == sid).update(changes)
    return mutate


#: (finding id, what the old file did, mutation of the canonical data, expected error text)
SELF_TESTS: tuple[tuple[str, str, Any, str], ...] = (
    ("ORB-16", "IRA #48 ORB range ended at 10:30",
     _set("orb_pcs_30_60", ORB_RANGE_END="10:30"), "ORB_RANGE_END='10:30' but the source"),
    ("ORB-16", "IRA #48 default 0.1% padding",
     _set("orb_pcs_30_60", ORB_PADDING_PCT=0.1), "ORB_PADDING_PCT=0.1 but the source"),
    ("ORB-16", "50D/35w call debit spread imported as a put credit spread",
     _set("lib_0dte_call_orb_high", STRUCTURE="pcs"), "STRUCTURE='pcs' but the source"),
    ("ORB-16", "50D/35w call debit spread 5 wide",
     _set("lib_0dte_call_orb_high", LONG_CALL_VALUE=5.0), "LONG_CALL_VALUE=5.0 but the source"),
    ("ORB-16", "IRA #49 (no ORB setting) imported as an orb strategy",
     _field("orb_ccs_30_60", "signal_type", "orb"), "signal_type 'orb' but the source"),
    ("ORB-16", "-0.2% from open written as a fraction",
     _set("ccs_25_60_open", MOVE_FROM_OPEN_MAX=-0.002), "MOVE_FROM_OPEN_MAX=-0.002 but the source"),
    ("ORB-16", "orb entry window written to open before the range closes",
     _set("orb_iron_condor", ENTRY_TIME_START="09:40"), "ENTRY_TIME_START='09:40' but the HAND_BUILT"),
    ("ENTRY-9", "75% stop imported as 50%",
     _set("pcs_25_55_1200", STOP_LOSS_PCT=50.0), "STOP_LOSS_PCT=50.0 but the source"),
    ("ENTRY-9", "IRA delta stop dropped",
     _drop("pcs_25_55_1200", "SHORT_DELTA_STOP"), "SHORT_DELTA_STOP missing"),
    ("ENTRY-9", "IRA #31 iron condor imported as a put credit spread",
     _set("ic_0355", STRUCTURE="pcs"), "STRUCTURE='pcs' but the source"),
    ("ENTRY-9", "IRA #49 Max VIX 20 imported as 25",
     _set("orb_ccs_30_60", VIX_MAX=25.0), "VIX_MAX=25.0 but the source"),
    ("ENTRY-9", "'2.2D' imported as 0.22 delta",
     _set("lib_1130_0dte_call", SHORT_CALL_DELTA=0.22), "SHORT_CALL_DELTA=0.22 but the source"),
    ("ENTRY-9", "'1800%' imported as STOP_LOSS_PCT 18",
     _set("lib_1130_0dte_call", STOP_LOSS_PCT=18.0), "STOP_LOSS_PCT=18.0 but the source"),
    ("ENTRY-9", "invented GAP_GATE on a WhisperTrades bot",
     _set("pcs_25_55_0930", GAP_GATE=0.5), "GAP_GATE=0.5 is not derived from the source"),
    ("ENTRY-9", "1DTE bot kept as a same-day strategy",
     _add_copy("pcs_25_55_1200", "probe_1dte", section="### 1. IRA PCS - 15/60\u0394 1DTE"),
     "source is 1 DTE"),
    ("ENTRY-9", "dead DTE parameter",
     _set("pcs_vix_filtered_0dte", DTE=0), "DTE is not allowed"),
    ("ORB-16", "an ORB iron condor imported as a fixed-time strategy",
     _field("orb_iron_condor", "signal_type", "time"), "signal_type 'time' but the HAND_BUILT fixture"),
    ("ENTRY-23", "a VIX-band strategy imported as a fixed-time strategy",
     _field("pcs_vix_filtered_0dte", "signal_type", "time"), "signal_type 'time' but the HAND_BUILT fixture"),
    ("FORM", "call delta written on a put credit spread",
     _set("pcs_vix_filtered_0dte", SHORT_CALL_DELTA=0.2), "SHORT_CALL_DELTA=0.2 has no effect"),
    ("FORM", "short delta written on an ATM butterfly",
     _set("lib_dadley_flytrap", SHORT_PUT_DELTA=0.25), "SHORT_PUT_DELTA=0.25 has no effect"),
    ("FORM", "a WIDTH wing between strikes",
     _set("pcs_vix_filtered_0dte", LONG_PUT_VALUE=7.0), "SPX strikes are 5 apart"),
    ("FORM", "a PREMIUM wing in cents",
     _set("pcs_25_55_1200", LONG_PUT_VALUE=7.0), "a PREMIUM wing is the wing's mid"),
    ("FORM", "SPREAD_WIDTH_PCT written as a whole-number width",
     _set("whisper_benchmark_1100_pcs", SPREAD_WIDTH_PCT=30.0), "SPREAD_WIDTH_PCT=30.0 is a percent"),
    ("FORM", "a cap between strikes",
     _set("pcs_25_55_1200", MAX_SPREAD_WIDTH=302), "MAX_SPREAD_WIDTH=302 points"),
    ("ENT-V-M1", "'Profit Premium Value $0.05' imported as a 5% target",
     _set("pcs_30_60_0355", PROFIT_TARGET_PCT=5.0), "PROFIT_TARGET_PCT=5.0 is not in the source"),
    ("ENT-V-M1", "'2.2D' put imported as 0.22 delta",
     _set("lib_230_0dte_put", SHORT_PUT_DELTA=0.22), "SHORT_PUT_DELTA=0.22 but the source"),
    ("ENT-V-M1", "'2000%' stop imported as 20%",
     _set("lib_230_0dte_put", STOP_LOSS_PCT=20.0), "STOP_LOSS_PCT=20.0 but the source"),
    ("ENT-V-M2", "IRA #16 imported with an invented orb model",
     _field("ccs_25_60_open", "signal_type", "orb"), "signal_type 'orb' but the source"),
    ("ENT-V-M2", "IRA #16 window dropped",
     _drop("ccs_25_60_open", "ENTRY_TIME_START"), "ENTRY_TIME_START missing"),
    ("EXIT-9", "Profit Premium Value dropped",
     _drop("pcs_25_55_0930", "PREMIUM_STOP"), "PREMIUM_STOP missing"),
    ("EXIT-9", "'-0.55 PUT delta loss' imported as a 5.0 stop loss",
     _set("whisper_time_30pm_10d55_pcs", STOP_LOSS_PCT=5.0), "STOP_LOSS_PCT=5.0 is not in the source"),
    ("EXIT-9", "trail 40 after 50 imported as the un-gated trailing stop",
     _set("pcs_25_55_0930", EXIT_METHOD="trailing_stop"), "EXIT_METHOD='trailing_stop' but"),
    ("EXIT-9", "Close Short Strike Only dropped",
     _drop("pcs_25_55_1200", "CLOSE_SHORT_ONLY"), "CLOSE_SHORT_ONLY missing"),
    ("EXIT-9", "legacy USE_TRAILING_STOP toggle",
     _set("sequential_theta_harvest", USE_TRAILING_STOP=True), "USE_TRAILING_STOP is not allowed"),
    ("CLN-M1", "delta stop '55' stored as a 0.55-point wing",
     _set("pcs_25_55_0930", LONG_PUT_METHOD="WIDTH", LONG_PUT_VALUE=0.55),
     "LONG_PUT_METHOD='WIDTH' but the source"),
    ("CLN-M1", "sub-strike point wing",
     _set("pcs_vix_filtered_0dte", LONG_PUT_VALUE=0.55), "is a 0.55-point put wing"),
    ("CLN-M1", "25/55 family PT 75 invented",
     _set("pcs_25_55_0930", PROFIT_TARGET_PCT=75.0), "PROFIT_TARGET_PCT=75.0 is not in the source"),
    ("CLN-M2", "fraction-unit profit target (1.0 meaning 100%)",
     _set("orb_up_call_debit", PROFIT_TARGET_PCT=1.0), "looks like a fraction"),
    ("CLN-M2", "fraction-unit stop (10 meaning 1000%)",
     _set("lib_130_0dte_put", STOP_LOSS_PCT=14.0), "STOP_LOSS_PCT=14.0 but the source"),
    ("CLN-DESIGN-1", "inexpressible source setting silently dropped",
     _field("pcs_trend_chaser", "unsupported", []), "('Adjustment') that the 'unsupported' list does not"),
    ("CLN-DESIGN-1", "citation that does not exist",
     _add_copy("pcs_vix_filtered_0dte", "probe_bad_cite", section="## Strategy 99: Nothing"),
     "not found in"),
    ("CLEAN-2", "PROFIT_TARGET_PCT 1.0 on a debit spread",
     _set("orb_down_put_debit", PROFIT_TARGET_PCT=1.0), "looks like a fraction"),
    ("CLEAN-2", "TRAIL_PCT 1.0",
     _set("sequential_theta_harvest", TRAIL_PCT=1.0), "looks like a fraction"),
    ("ORB-4", "missing STRUCTURE",
     _drop("orb_iron_condor", "STRUCTURE"), "STRUCTURE is required"),
    ("ORB-14", "inverted opening range",
     _set("orb_iron_condor", ORB_FIRST_BAR="09:50"), "The opening range is empty"),
    ("EXIT-3", "trailing arm at or above the profit target (the trail never starts)",
     _set("orb_vix_pcs_v1", ARM_PCT=100.0), "the trail never starts"),
    ("ENTRY-23", "an orb short call encoded against its break (signal_type orb, ORB_DIRECTION UP, ccs)",
     _field("orb_short_call_0dte", "signal_type", "orb"), "contradicts"),
    ("RECONCILE", "an invented MAX_DAILY_TRADES on the specification's dual-side strategy",
     _set("orb_vix_pcs_v1", MAX_DAILY_TRADES=2), "MAX_DAILY_TRADES=2 is not in the specification"),
    ("STYLE", "the standard exit written out", _set("orb_iron_condor", EXIT_METHOD="standard"),
     "omit EXIT_METHOD"),
    ("STYLE", "an alias instead of the canonical name", _set("orb_iron_condor", TRAIL_ARM_PCT=25.0),
     "TRAIL_ARM_PCT is an alias"),
    ("STYLE", "a select value in a non-canonical spelling", _set("orb_iron_condor", ORB_DIRECTION="both"),
     "write the canonical form 'BOTH'"),
    ("STYLE", "a cooldown that changes nothing (one position a day)",
     _set("orb_iron_condor", MINUTES_BETWEEN_POSITIONS=30), "setting without effect"),
    ("CLEAN-11", "duplicate strategy_id (the second definition would overwrite the first on import)",
     _add_copy("orb_iron_condor", "orb_iron_condor"), "duplicate strategy_id"),
    # --- CLN-DESIGN-1: value checks for prose / sweep-table / specification entries ------
    ("CLN-DESIGN-1", "orb_iron_condor ORB padding 0.4 -> 0.04",
     _set("orb_iron_condor", ORB_PADDING_PCT=0.04), "ORB_PADDING_PCT=0.04 but the HAND_BUILT"),
    ("CLN-DESIGN-1", "orb_iron_condor stop 100 -> 50",
     _set("orb_iron_condor", STOP_LOSS_PCT=50.0), "STOP_LOSS_PCT=50.0 but the HAND_BUILT"),
    ("CLN-DESIGN-1", "short_strangle_0dte target 25 -> 75",
     _set("short_strangle_0dte", PROFIT_TARGET_PCT=75.0), "PROFIT_TARGET_PCT=75.0 but the HAND_BUILT"),
    ("CLN-DESIGN-1", "pcs_vix_filtered_0dte stop 200 -> 2000",
     _set("pcs_vix_filtered_0dte", STOP_LOSS_PCT=2000.0), "STOP_LOSS_PCT=2000.0 but the HAND_BUILT"),
    ("CLN-DESIGN-1", "delta_targeted_ic short put 0.15 -> 0.3",
     _set("delta_targeted_ic", SHORT_PUT_DELTA=0.3), "SHORT_PUT_DELTA=0.3 but the HAND_BUILT"),
    ("CLN-DESIGN-1", "orb_up_call_debit direction UP -> DOWN",
     _set("orb_up_call_debit", ORB_DIRECTION="DOWN"), "ORB_DIRECTION='DOWN' but the HAND_BUILT"),
    ("CLN-DESIGN-1", "orb_short_call_0dte fade extension 0.05 -> 0.5",
     _set("orb_short_call_0dte", ORB_FADE_PCT=0.5), "ORB_FADE_PCT=0.5 but the HAND_BUILT"),
    ("CLN-DESIGN-1", "invented parameter on a hand-built entry",
     _set("sequential_theta_harvest", PREMIUM_MIN=0.5), "PREMIUM_MIN=0.5 is not in the HAND_BUILT"),
    ("CLN-DESIGN-1", "hand-built entry's inexpressible Smart Spread Width dropped from 'unsupported'",
     _field("delta_targeted_ic", "unsupported", []), "'Smart Spread Width' is not in 'unsupported'"),
    ("RECONCILE", "the 'flat 3:45pm' timed exit dropped (EXIT_TIME)",
     _drop("orb_up_call_debit", "EXIT_TIME"), "EXIT_TIME missing; the HAND_BUILT fixture gives '15:45'"),
    ("RECONCILE", "the 'flat by 3:45pm' exit moved to 15:30",
     _set("zero_dte_iron_condor_intraday", EXIT_TIME="15:30"), "EXIT_TIME='15:30' but the HAND_BUILT"),
    ("RECONCILE", "IRA 'Monitored Stop Sensitivity: Aggressive' dropped",
     _drop("ccs_25_60_open", "STOP_SENSITIVITY"), "STOP_SENSITIVITY missing; the source gives 'AGGRESSIVE'"),
    ("RECONCILE", "IRA 'Trailing Stop Sensitivity' changed",
     _set("ccs_25_60_open", TRAIL_SENSITIVITY="PATIENT"), "TRAIL_SENSITIVITY='PATIENT' but the source"),
    ("RECONCILE", "bot-settings 'Aggressive stop sensitivity' dropped",
     _drop("whisper_benchmark_1400_pcs", "STOP_SENSITIVITY"), "STOP_SENSITIVITY missing"),
    ("RECONCILE", "IRA 'Avoid 0 days before to 0 days after FOMC' dropped",
     _drop("orb_pcs_30_60", "AVOID_FOMC"), "AVOID_FOMC missing; the source gives True"),
    ("RECONCILE", "'Avoid 1 day before to 0 days after FOMC' made symmetric",
     _set("whisper_monday_vix_filter_pcs", FOMC_DAYS_AFTER=1), "FOMC_DAYS_AFTER=1 but the source gives 0"),
    ("RECONCILE", "an FOMC blackout invented on a bot without one",
     _set("ccs_25_60_open", AVOID_FOMC=True), "AVOID_FOMC=True is not in the source"),
    ("CLN-DESIGN-1", "orb_vix_pcs_v1 VIX_MIN 12 -> 14 (specification JSON)",
     _set("orb_vix_pcs_v1", VIX_MIN=14.0), "VIX_MIN=14.0 but the specification gives 12.0"),
    ("CLN-DESIGN-1", "orb_vix_pcs_v1 delta stop dropped",
     _drop("orb_vix_pcs_v1", "SHORT_DELTA_STOP"), "SHORT_DELTA_STOP missing; the specification"),
    ("CLN-DESIGN-1", "prose-sourced entry without a fixture",
     _add_copy("delta_targeted_ic", "probe_no_fixture"), "no value check for this source"),
    # --- coverage and exclusion categories ----------------------------------------------
    ("CLN-DESIGN-1", "0DTE IRA bot removed from the set",
     lambda d: _remove(d, "pcs_25_55_0245"), "IRA 23. IRA PCS 02:45 & 03:00"),
    ("CLN-DESIGN-1", "hand-built strategy removed from the set",
     lambda d: _remove(d, "orb_fade_credit_spread"), "HAND_BUILT strategy is missing from the set"),
    ("CLN-DESIGN-1", "bot-settings strategy removed from the set",
     lambda d: _remove(d, "whisper_benchmark_1100_pcs"), "Variant 4: 11:00 AM 18"),
    ("CLN-DESIGN-1", "specification strategy removed from the set",
     lambda d: _remove(d, "orb_vix_pcs_v1"), "specification strategy orb_vix_pcs_v1 is neither"),
    ("CLN-DESIGN-1", "excluded [TV] bot recategorised as platform_data",
     _excluded_set("pcs_mod_buy", category="platform_data"),
     "a same-day [TV] bot is external_signal, not platform_data"),
    ("CLN-DESIGN-1", "1 DTE bot-settings bot excluded as platform_data",
     _excluded_set("lib_25_5_1dte_pcs", category="platform_data"), "the source is 1 DTE"),
    ("CLN-DESIGN-1", "duplicate_of a strategy with different values",
     _excluded_set("whisper_orb_pcs_35d_orig", duplicate_of="whisper_orb_pcs_35d_1100"),
     "the source's values differ"),
    ("CLN-DESIGN-1", "0DTE 50-strategies row excluded as multi_dte",
     _moved_to_excluded("zero_dte_breakeven_ic", category="multi_dte"), "row #4 is a 0DTE row"),
    ("BUNDLED", "the recovered 50-strategies row #4 removed from the set",
     lambda d: _remove(d, "zero_dte_breakeven_ic"), "50-strategies row #4 is neither kept nor excluded"),
    ("BUNDLED", "the recovered EMA crossover straddle removed from the set",
     lambda d: _remove(d, "mech_ema_crossover_straddle"), "EMA Crossover Long Straddle is neither"),
    ("CLN-DESIGN-1", "a [TV] bot kept as a strategy",
     _add_copy("pcs_25_55_0930", "probe_tv", section="### 41. [TV] IRA 30/60 PCS for Momentum Buy"),
     "external TradingView alert"),
    ("ENTRY-9", "IRA #15 (standalone 0DTE PCS) neither kept nor excluded",
     lambda d: _remove(d, "pcs_30_60_am_reversal"), "IRA 15. IRA 30/60 PCS for AM CCS reversal"),
    ("ENTRY-9", "[TV] ORB bot #42 reason says 'Frequency Sequential' (the source is Daily)",
     _excluded_set("ccs_orb_sell", reason="TradingView alert (Frequency Sequential, up to 5 entries)."),
     "the reason says Frequency Sequential but the source has Daily"),
    ("ENTRY-9", "bot-settings section 28 (expressible 0DTE call) dropped",
     lambda d: _remove(d, "lib_130_0dte_call"), "28. 1:30 0DTE Call 2.2D/1400%"),
    # --- G1: signed, inclusive move bounds ------------------------------------------------
    ("G1", "the legacy one-sided MOVE_FROM_OPEN_PCT written in the set",
     _set("whisper_call_debit_1000_up03", MOVE_FROM_OPEN_PCT=0.3), "MOVE_FROM_OPEN_PCT is not allowed"),
    ("G1", "IRA #3 'Max % From Close 0.00%' dropped (0 is a bound, not off)",
     _drop("pcs_10_40_mf_am", "MOVE_FROM_PRIOR_CLOSE_MAX"),
     "MOVE_FROM_PRIOR_CLOSE_MAX missing; the source gives 0.0"),
    ("G1", "'Under -0.20% from open' written as a minimum",
     _set("whisper_monday_vix_filter_pcs", MOVE_FROM_OPEN_MIN=-0.2),
     "MOVE_FROM_OPEN_MIN=-0.2 is not in the source"),
    ("G1", "'Between -2.00% and 2.00% from open' made one-sided",
     _drop("lib_dadley_flytrap", "MOVE_FROM_OPEN_MIN"), "MOVE_FROM_OPEN_MIN missing; the source gives -2.0"),
    ("G1", "IRA #49 '-0.20%' from open read as the prior close",
     _set("orb_ccs_30_60", MOVE_FROM_PRIOR_CLOSE_MAX=-0.2),
     "MOVE_FROM_PRIOR_CLOSE_MAX=-0.2 is not in the source"),
    # --- G2: short-strike delta bounds ------------------------------------------------------
    ("G2", "IRA #3 'Put Short Strike Max Delta 11' dropped",
     _drop("pcs_10_40_mf_am", "SHORT_PUT_DELTA_MAX"), "SHORT_PUT_DELTA_MAX missing; the source gives 0.11"),
    ("G2", "IRA whole-number delta bound not divided by 100",
     _set("pcs_30_60_0355", SHORT_PUT_DELTA_MAX=45.0), "SHORT_PUT_DELTA_MAX=45.0 but the source gives 0.45"),
    ("G2", "IRA #16 call bounds put on the put side",
     _set("ccs_25_60_open", SHORT_PUT_DELTA_MIN=0.1), "SHORT_PUT_DELTA_MIN=0.1 is not in the source"),
    ("G2", "Raw '(5.0 min - 12.0 max)' minimum dropped",
     _drop("whisper_monday_pcs", "SHORT_PUT_DELTA_MIN"), "SHORT_PUT_DELTA_MIN missing; the source gives 0.05"),
    ("G2", "a delta bound invented on a bot without one",
     _set("pcs_25_55_1200", SHORT_PUT_DELTA_MAX=0.3), "SHORT_PUT_DELTA_MAX=0.3 is not in the source"),
    # --- G3: monitored-stop window -------------------------------------------------------------
    ("G3", "'latest stop time 3:30pm' dropped",
     _drop("delta_targeted_ic", "LATEST_STOP_TIME"), "LATEST_STOP_TIME missing; the HAND_BUILT fixture gives '15:30'"),
    ("G3", "'latest stop time 3:30pm' written +1 minute like an entry end",
     _set("delta_targeted_ic", LATEST_STOP_TIME="15:31"), "LATEST_STOP_TIME='15:31' but the HAND_BUILT"),
    ("G3", "a stop time invented on an IRA bot (its Earliest Stop Time is empty)",
     _set("pcs_10_40_mf_am", EARLIEST_STOP_TIME="10:00"), "EARLIEST_STOP_TIME='10:00' is not in the source"),
    # --- G4: body delta ---------------------------------------------------------------------------
    ("G4", "Dadley '0.51 CALL \u0394' body dropped (ATM body)",
     _drop("lib_dadley_flytrap", "CENTER_CALL_DELTA"), "CENTER_CALL_DELTA missing; the source gives 0.51"),
    ("G4", "Dadley body written as a put-side centre",
     _set("lib_dadley_flytrap", CENTER_PUT_DELTA=0.49), "CENTER_PUT_DELTA=0.49 is not in the source"),
    # --- G7: limitation classes ------------------------------------------------------------------
    ("G7", "an unsupported line that names no limitation class",
     _field("delta_targeted_ic", "unsupported", ["Smart Spread Width (a fixed 5-point wing is used)"]),
     "must say exactly one of"),
    ("G7", "an unsupported line that names both classes",
     _field("delta_targeted_ic", "unsupported", [
         "Smart Spread Width: not supported by this generator and not available on the 0dtespx platform"]),
     "found ['platform', 'generator']"),
    ("G7", "the moot contract quantity listed as unsupported",
     _field("whisper_monday_pcs", "unsupported", [
         "Contract quantity 2 (1 is used): not supported by this generator"]), "is expressible or moot"),
    ("G7", "the moot sequential cooldown listed as unsupported",
     _field("lib_230_0dte_put", "unsupported", [
         "Naked Short Put: not available on the 0dtespx platform (no naked shorts)",
         "Sequential frequency with a 1-minute cooldown: not supported by this generator"]),
     "is expressible or moot"),
    ("G7", "a lifted limit (delta bounds) still listed as unsupported",
     _field("pcs_30_60_am_reversal", "unsupported", [
         "Short put delta bounds 25-32: not supported by this generator"]), "which the generator now encodes"),
    ("G7", "a lifted limit (the 0.51-delta body) still listed as unsupported",
     _field("lib_dadley_flytrap", "unsupported", [
         "Body at the 0.51-delta call: not supported by this generator"]), "which the generator now encodes"),
    ("G7", "a lifted limit (the IV rank) still listed as unsupported",
     _field("lib_dadley_flytrap", "unsupported", [
         "'Under 30 IV Rank': not available on the 0dtespx platform"]), "mentions 'IV Rank', which the generator"),
    ("G7", "a lifted limit (the daily SMA) still listed as unsupported",
     _field("lib_130_0dte_call", "unsupported", [
         "'Underlying 0.01% above 10-day SMA': not available on the 0dtespx platform (no daily history)"]),
     "mentions '-day SMA', which the generator"),
    ("G7", "a lifted limit (OTM strike distance) still listed as unsupported",
     _field("ccs_vix_iv_dual_filter", "unsupported", [
         "OTM Strike Distance (%): not supported by this generator"]), "mentions 'OTM Strike Distance'"),
    ("G7", "conventions.not_encoded still lists the stop-time window",
     lambda d: d["conventions"].update(not_encoded=d["conventions"]["not_encoded"]
                                       + " Stop-time windows (Earliest / Latest Stop Time) are not encoded."),
     "conventions.not_encoded says 'stop time'"),
    ("G7", "conventions.not_encoded still lists the delta bounds",
     lambda d: d["conventions"].update(not_encoded="WhisperTrades min/max short-strike delta bounds."),
     "conventions.not_encoded says 'delta bounds'"),
    # --- bundled market data (daily SMA, IV rank, IV level) and the new strike / exit rules ----
    ("BUNDLED", "IRA #48 'MA Value 0.01% Above 8-day SMA' dropped",
     _drop("orb_pcs_30_60", "DAILY_SMA_DAYS", "DAILY_SMA_MODE", "DAILY_SMA_PCT"),
     "DAILY_SMA_DAYS missing; the source gives 8"),
    ("BUNDLED", "an 8-day SMA written as 10 days",
     _set("whisper_orb_pcs_35d_1100", DAILY_SMA_DAYS=10), "DAILY_SMA_DAYS=10 but the source gives 8"),
    ("BUNDLED", "'0.01% above 10-day SMA' written as a fraction",
     _set("lib_130_0dte_call", DAILY_SMA_PCT=0.0001), "DAILY_SMA_PCT=0.0001 but the source gives 0.01"),
    ("BUNDLED", "'above 8-day SMA' written as below",
     _set("whisper_iron_condor_narrow_135pm", DAILY_SMA_MODE="BELOW"),
     "DAILY_SMA_MODE='BELOW' but the source gives 'ABOVE'"),
    ("BUNDLED", "an SMA invented on a bot without one",
     _set("lib_dadley_flytrap", DAILY_SMA_DAYS=8, DAILY_SMA_MODE="ABOVE", DAILY_SMA_PCT=0.01),
     "DAILY_SMA_DAYS=8 is not in the source"),
    ("BUNDLED", "the daily SMA written as the 1-minute session SMA",
     _set("lib_130_0dte_call", SMA_ENABLED=True, SMA_LENGTH=10), "SMA_ENABLED is not allowed"),
    ("BUNDLED", "IRA #49 'Max IV Rank 20' imported as 30",
     _set("orb_ccs_30_60", IV_RANK_MAX=30.0), "IV_RANK_MAX=30.0 but the source gives 20.0"),
    ("BUNDLED", "IRA #49 'Max IV Rank' dropped",
     _drop("orb_ccs_30_60", "IV_RANK_MAX"), "IV_RANK_MAX missing; the source gives 20.0"),
    ("BUNDLED", "'Under 20 IV Rank' written as a minimum",
     _set("whisper_monday_vix_filter_pcs", IV_RANK_MIN=20.0), "IV_RANK_MIN=20.0 is not in the source"),
    ("BUNDLED", "the IV rank under its deprecated VIX_RANK name",
     _set("lib_dadley_flytrap", VIX_RANK_MAX=30.0), "VIX_RANK_MAX is not allowed"),
    ("BUNDLED", "'Under 37.0% IV' read as the VIX",
     _set("whisper_iron_condor_narrow_135pm", IV_SOURCE="VIX"), "IV_SOURCE='VIX' but the source gives 'ATM_0DTE'"),
    ("BUNDLED", "'Under 37.0% IV' dropped",
     _drop("whisper_iron_condor_narrow_135pm", "IV_MAX", "IV_SOURCE"), "IV_MAX missing; the source gives 37.0"),
    ("BUNDLED", "the dual filter's 'IV (max)' dropped",
     _drop("ccs_vix_iv_dual_filter", "IV_MAX", "IV_SOURCE"), "IV_MAX missing; the HAND_BUILT fixture gives 50.0"),
    ("BUNDLED", "the dual filter's 'IV (max)' read as the VIX",
     _set("ccs_vix_iv_dual_filter", IV_SOURCE="VIX"), "IV_SOURCE='VIX' but the HAND_BUILT fixture"),
    ("BUNDLED", "the SMA pullback written as above the SMA",
     _set("pcs_price_vs_sma_pullback", DAILY_SMA_MODE="ABOVE"), "DAILY_SMA_MODE='ABOVE' but the HAND_BUILT"),
    ("BUNDLED", "'ITM Stop (%)' 2 written as a fraction",
     _set("pcs_price_vs_sma_pullback", ITM_STOP_PCT=0.02), "ITM_STOP_PCT=0.02 but the HAND_BUILT"),
    ("BUNDLED", "the strangle's IV rank floor dropped",
     _drop("ccs_iv_rank_breakout", "IV_RANK_MIN"), "IV_RANK_MIN missing; the HAND_BUILT fixture gives 30.0"),
    ("BUNDLED", "the strangle's call strike moved to 1.5% OTM",
     _set("ccs_iv_rank_breakout", SHORT_CALL_OTM_PCT=1.5), "SHORT_CALL_OTM_PCT=1.5 but the HAND_BUILT"),
    ("BUNDLED", "the strangle sold by delta instead of its OTM distance",
     _set("ccs_iv_rank_breakout", SHORT_PUT_DELTA=0.2), "SHORT_PUT_DELTA=0.2 is not in the HAND_BUILT"),
    ("BUNDLED", "EMA(20) written as EMA(25)",
     _set("mech_ema_crossover_straddle", EMA_CROSS_FAST=25), "EMA_CROSS_FAST=25 but the HAND_BUILT"),
    ("BUNDLED", "the either-way crossover made one-sided",
     _set("mech_ema_crossover_straddle", EMA_CROSS_DIRECTION="ABOVE"),
     "EMA_CROSS_DIRECTION='ABOVE' but the HAND_BUILT"),
    ("BUNDLED", "the EMA crossover settings dropped",
     _drop("mech_ema_crossover_straddle", "EMA_CROSS_FAST", "EMA_CROSS_SLOW", "EMA_CROSS_THRESHOLD_PCT",
           "EMA_CROSS_DIRECTION"), "EMA_CROSS_FAST missing; the HAND_BUILT fixture gives 20"),
    ("BUNDLED", "'breakevens at the expected move' read as the short strikes",
     _set("zero_dte_breakeven_ic", SHORT_EM_RULE="STRIKES"), "SHORT_EM_RULE='STRIKES' but the HAND_BUILT"),
    ("BUNDLED", "the expected move written as a fraction",
     _set("zero_dte_breakeven_ic", SHORT_EM_PCT=1.0), "SHORT_EM_PCT=1.0 but the HAND_BUILT"),
    # --- one entry-window convention ------------------------------------------------------
    ("NIT", "'Before 10:00am' written exclusive (10:00) while WhisperTrades 'Before' is +1",
     _set("orb_iron_condor", ENTRY_TIME_END="10:00"), "ENTRY_TIME_END='10:00' but the HAND_BUILT"),
)


#: The fixture itself is tied to the documents: (finding, what, sid, fixture+data change, error).
FIXTURE_TESTS: tuple[tuple[str, str, str, dict[str, Any], str], ...] = (
    ("CLN-DESIGN-1", "fixture value not written in its quote", "delta_targeted_ic",
     {"STOP_LOSS_PCT": 200.0}, "is not written in its quote 'stop loss 300% of credit'"),
    ("CLN-DESIGN-1", "fixture value outside its sweep-table row", "pcs_vix_filtered_0dte",
     {"STOP_LOSS_PCT": 2000.0}, "is outside the 'Stop Loss (%)' row"),
    ("CLN-DESIGN-1", "fixture value off its sweep-table step grid", "sequential_theta_harvest",
     {"MINUTES_BETWEEN_POSITIONS": 50}, "is outside the 'Minutes Between Positions' row"),
    ("NIT", "fixture window not following the entry-window convention", "delta_targeted_ic",
     {"ENTRY_TIME_END": "11:00"}, "ends at 11:01"),
    ("NIT", "fixture cutoff not following the entry-window convention", "orb_fade_credit_spread",
     {"ORB_FADE_BEFORE": "10:30"}, "'before 10:30' (inclusive) ends at 10:31"),
    ("BUNDLED", "fixture SMA period off its sweep-table step grid", "pcs_price_vs_sma_pullback",
     {"DAILY_SMA_DAYS": 25}, "is outside the 'SMA Period (daily)' row"),
    ("BUNDLED", "fixture value beside a one-value ('30.0 | - | -') row", "pcs_price_vs_sma_pullback",
     {"VIX_MAX": 35.0}, "is outside the 'VIX Level (max)' row"),
    ("BUNDLED", "fixture IV rank outside its sweep-table row", "ccs_iv_rank_breakout",
     {"IV_RANK_MAX": 95.0}, "is outside the 'IV Rank (max)' row"),
    ("BUNDLED", "fixture EMA window start off its 15-minute grid", "mech_ema_crossover_straddle",
     {"ENTRY_TIME_START": "09:50"}, "is outside the 'Entry Time Window Start' row"),
    ("BUNDLED", "fixture expected-move entry time not written in its quote", "zero_dte_breakeven_ic",
     {"ENTRY_TIME_START": "10:00"}, "is not written in its quote 'Enter after 10:30am'"),
)


#: Contract-era code for pcs_25_55_0930's definition (the shape the gen lane emits).


def _file_probe(mutate) -> Report:
    data = load_canonical()
    mutate(data)
    rep = Report()
    with tempfile.TemporaryDirectory(prefix="strategy_selftest_") as tmp:
        path = Path(tmp) / "strategies_import.json"
        path.write_bytes(json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"))
        check_file_bytes(path, rep)
    return rep


def source_report() -> Report:
    """Every check of this module over the canonical file and the samples."""
    rep = Report()
    docs = Docs()
    canonical = check_file_bytes(CANONICAL, rep)
    if canonical is None:
        return rep
    check_canonical(canonical, docs, rep)
    seen = {s.get("strategy_id"): "strategies_import.json"
            for s in canonical.get("strategies", []) + canonical.get("excluded", []) if isinstance(s, dict)}
    samples = check_samples(canonical, rep, seen, docs)
    rep.info.append(f"canonical set: {len(canonical.get('strategies', []))} strategies, "
                    f"{len(canonical.get('excluded', []))} excluded; samples: {len(samples)} entries")
    return rep


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def docs() -> Docs:
    return Docs()


def _canonical_errors(data: dict[str, Any], docs: Docs) -> list[str]:
    rep = Report()
    check_canonical(data, docs, rep)
    return rep.errors


def test_the_canonical_set_and_the_samples_match_their_sources():
    assert source_report().errors == []


@pytest.mark.parametrize("finding,what,mutate,wanted", SELF_TESTS,
                         ids=["%s:%s" % (t[0], t[1][:60]) for t in SELF_TESTS])
def test_each_audited_defect_is_caught(finding, what, mutate, wanted, docs):
    data = load_canonical()
    mutate(data)
    errors = _canonical_errors(data, docs)
    assert any(wanted in e for e in errors), (finding, what, wanted, errors[:3])


@pytest.mark.parametrize("finding,what,sid,changes,wanted", FIXTURE_TESTS,
                         ids=["%s:%s" % (t[0], t[1][:60]) for t in FIXTURE_TESTS])
def test_the_fixture_is_held_to_its_documents(finding, what, sid, changes, wanted, docs, monkeypatch):
    """The fixture and the entry changed together: the documents still catch it."""
    fixture = copy.deepcopy(HAND_BUILT)
    fixture[sid]["params"].update(changes)
    monkeypatch.setitem(globals(), "HAND_BUILT", fixture)
    data = load_canonical()
    _strategy(data, sid)["parameters"].update(changes)
    errors = _canonical_errors(data, docs)
    assert any(wanted in e for e in errors), (finding, what, wanted, errors[:3])


def _add_code(data: dict[str, Any]) -> None:
    data["strategies"][0]["starlark_code"] = "def on_tick(ctx):\n    pass\n"


def _mojibake(data: dict[str, Any]) -> None:
    _strategy(data, "whisper_orb_pcs_35d_no_trail")["name"] = "Whisper ORB PCS 35\u00ce\u201d No Trail"


@pytest.mark.parametrize("finding,mutate,wanted", [
    ("ENTRY-20/CLEAN-8", _add_code, "stale embedded starlark_code"),
    ("UI-25", _mojibake, "mojibake"),
    ("UI-25", _mojibake, "not ASCII"),  # bytes a cp1252 reader would mangle
])
def test_file_level_defects_are_caught(finding, mutate, wanted):
    errors = _file_probe(mutate).errors
    assert any(wanted in e for e in errors), (finding, errors[:3])


def _sample_errors(filename: str, sid: str, sweeps: dict[str, dict], docs: Docs,
                   seen: Optional[dict[str, str]] = None, rename: bool = False) -> list[str]:
    canonical = load_canonical()
    by_id = {s["strategy_id"]: s for s in canonical["strategies"]}
    payload = copy.deepcopy(sample_builder().build_samples(canonical)[filename])
    entry = next(s for s in payload["strategies"] if s["derived_from"] == sid)
    if rename:
        entry["strategy_id"] = entry["derived_from"]
    for name, sweep in sweeps.items():
        entry["parameters"][name]["sweep"] = {"enabled": True, **sweep}
    rep = Report()
    check_sample_entries(f"samples/{filename}", payload, by_id, rep, dict(seen or {}), docs)
    return rep.errors


def test_sample_defects_are_caught(docs):
    canonical_ids = {s["strategy_id"]: "strategies_import.json" for s in load_canonical()["strategies"]}
    # CLEAN-11: a sample reusing a canonical id would overwrite it on import
    assert any("collides" in e for e in _sample_errors("multi_strategy_sweep.json", "pcs_10_40_mf_am", {},
                                                       docs, seen=canonical_ids, rename=True))
    # a sweep leaving the source's sweep-table range
    assert any("leaves the source's range 50..200" in e for e in _sample_errors(
        "multi_strategy_sweep.json", "pcs_vix_filtered_0dte",
        {"STOP_LOSS_PCT": {"min": 100.0, "max": 300.0, "step": 100.0}}, docs))
    # a sweep of the specification strategy leaving the specification's range
    assert any("leaves the specification's range" in e for e in _sample_errors(
        "orb_vix_pcs_single.json", "orb_vix_pcs_v1", {"VIX_MIN": {"min": 8.0, "max": 16.0, "step": 2.0}}, docs))
    # and the specification's own sweeps are accepted as written
    assert _sample_errors("orb_vix_pcs_single.json", "orb_vix_pcs_v1",
                          {"PROFIT_TARGET_PCT": {"values": [50.0, 75.0, 100.0]}}, docs) == []


def test_a_stale_sample_is_reported(monkeypatch):
    builder = sample_builder()
    real = builder.build_samples

    def changed(canonical):
        out = real(canonical)
        out["orb_vix_pcs_single.json"]["description"] += " (changed)"
        return out

    monkeypatch.setattr(builder, "build_samples", changed)
    rep = Report()
    check_samples(load_canonical(), rep, {}, None)
    assert rep.errors == ["samples/orb_vix_pcs_single.json: out of date; run scripts/build_sample_strategies.py"]


def test_the_check_scratch_storage_is_removed_and_the_environment_restored(tmp_path, monkeypatch):
    """``--check`` runs against a throw-away database; nothing of it may outlive the run."""
    from backend import config, database

    builder = sample_builder()
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "outer.db"))
    monkeypatch.delenv("SECRET_KEY_FILE", raising=False)
    parent = tmp_path / "scratch"
    parent.mkdir()
    with builder.scratch_storage(parent) as scratch:
        assert scratch.parent == parent and scratch.is_dir()
        assert os.environ["USE_MOCK"] == "true"
        assert Path(os.environ["DATABASE_PATH"]).parent == scratch
        assert Path(os.environ["SECRET_KEY_FILE"]).parent == scratch
        database.get_database()  # opens a file inside the scratch directory
        assert any(scratch.iterdir())
    assert list(parent.iterdir()) == []
    assert database._db is None and config._settings is None
    assert os.environ["DATABASE_PATH"] == str(tmp_path / "outer.db")
    assert "SECRET_KEY_FILE" not in os.environ

    errors, info = builder.run_check(behaviour=False, scratch_parent=parent)
    assert list(parent.iterdir()) == []
    assert errors == source_report().errors


# ---------------------------------------------------------------------------
# G1-G4 / G6 / G7: the source mappings of the lifted limits, and the limitation classes
# ---------------------------------------------------------------------------


def _ira(**rows: str) -> dict[str, str]:
    """A minimal IRA put-credit-spread table plus ``rows`` (keys with spaces as written)."""
    return {"Type": "Put Credit Spread", "Put Short Strike Target Delta": "10.0", **rows}


@pytest.mark.parametrize("rows,want", [
    ({"Max % From Close": "0.00%"}, {"MOVE_FROM_PRIOR_CLOSE_MAX": 0.0}),
    ({"Min % From Close": "-1.00%"}, {"MOVE_FROM_PRIOR_CLOSE_MIN": -1.0}),
    ({"Max % From Open": "-0.20%"}, {"MOVE_FROM_OPEN_MAX": -0.2}),
    ({"Max % From Open": "1.00%"}, {"MOVE_FROM_OPEN_MAX": 1.0}),      # the old mapping: unsupported
    ({"Min % From Open": "0.30%"}, {"MOVE_FROM_OPEN_MIN": 0.3}),
    ({"Min % From Open": "-0.50%"}, {"MOVE_FROM_OPEN_MIN": -0.5}),    # the old mapping: unsupported
    ({"Min % From Open": "0.00%", "Max % From Open": "0.00%"},
     {"MOVE_FROM_OPEN_MIN": 0.0, "MOVE_FROM_OPEN_MAX": 0.0}),
    ({"Put Short Strike Min Delta": "5.0", "Put Short Strike Max Delta": "11.0"},
     {"SHORT_PUT_DELTA_MIN": 0.05, "SHORT_PUT_DELTA_MAX": 0.11}),
    ({"Put Short Strike Max Delta": "45.0"}, {"SHORT_PUT_DELTA_MAX": 0.45}),
    ({"Earliest Stop Time": "10:00 AM", "Latest Stop Time": "3:30 PM"},
     {"EARLIEST_STOP_TIME": "10:00", "LATEST_STOP_TIME": "15:30"}),
])
def test_ira_move_delta_and_stop_time_settings_map_to_their_parameters(rows, want):
    """G1-G3: any sign and 0.00% is a bound; whole deltas / 100; stop times as written."""
    ex = expected_from_ira(_ira(**rows))
    assert ex.problems == [] and ex.unsupported == []
    lifted = {"MOVE_FROM_OPEN_MIN", "MOVE_FROM_OPEN_MAX", "MOVE_FROM_PRIOR_CLOSE_MIN", "MOVE_FROM_PRIOR_CLOSE_MAX",
              "SHORT_PUT_DELTA_MIN", "SHORT_PUT_DELTA_MAX", "SHORT_CALL_DELTA_MIN", "SHORT_CALL_DELTA_MAX",
              "EARLIEST_STOP_TIME", "LATEST_STOP_TIME"}
    assert {k: v for k, v in ex.params.items() if k in lifted} == want


def test_ira_empty_stop_times_stay_absent(docs):
    """G3: every IRA table carries Earliest/Latest Stop Time rows, all empty: nothing is set."""
    section_heads = [ln for ln in docs.lines(IRA_DOC) if ln.startswith("### ")]
    seen = 0
    for heading in section_heads:
        section = docs.section(IRA_DOC, heading)
        rows = [ln for ln in section if ln.startswith(("| Earliest Stop Time |", "| Latest Stop Time |"))]
        if not rows:
            continue
        seen += 1
        assert all(ln.replace(" ", "").endswith("||") for ln in rows), (heading, rows)
        table_ = parse_ira_table(section)
        assert "Earliest Stop Time" not in table_ and "Latest Stop Time" not in table_
        params = expected_from_ira(table_).params
        assert "EARLIEST_STOP_TIME" not in params and "LATEST_STOP_TIME" not in params
    assert seen == 49


def _raw_with(docs: Docs, needle: str) -> str:
    raws = [ln.split("Raw: `", 1)[1].rstrip().rstrip("`") for ln in docs.lines(BS_DOC)
            if ln.startswith("Raw: `") and needle in ln]
    assert raws, needle
    return raws[0]


@pytest.mark.parametrize("needle,want", [
    ("Between -2.00% and 2.00% from open", {"MOVE_FROM_OPEN_MIN": -2.0, "MOVE_FROM_OPEN_MAX": 2.0,
                                             "CENTER_CALL_DELTA": 0.51}),
    ("Under -0.20% from open", {"MOVE_FROM_OPEN_MAX": -0.2}),
    ("Over 0.30% from open", {"MOVE_FROM_OPEN_MIN": 0.3}),
    ("Over -1.00% from close", {"MOVE_FROM_PRIOR_CLOSE_MIN": -1.0}),
    ("Under 0.50% from close", {"MOVE_FROM_PRIOR_CLOSE_MAX": 0.5}),
    ("Monday SPXW Put Credit Spread", {"SHORT_PUT_DELTA_MIN": 0.05, "SHORT_PUT_DELTA_MAX": 0.12}),
])
def test_raw_move_bands_delta_bounds_and_body_deltas_map_to_their_parameters(docs, needle, want):
    """G1/G2/G4 on bot-settings Raw: strings: no 'from open/close', 'delta bounds' or 'body' keyword left."""
    ex = expected_from_raw(_raw_with(docs, needle))
    for name, value in want.items():
        assert _num_eq(ex.params.get(name), value), (name, ex.params.get(name))
    assert not {"from open", "from close", "delta bounds", "body"} & set(ex.unsupported)
    if "CENTER_CALL_DELTA" in want:  # a butterfly's delta is the body, never a short strike
        assert "SHORT_CALL_DELTA" not in ex.params and "SHORT_PUT_DELTA" not in ex.params


def test_the_trend_chaser_second_position_is_one_generator_limitation(docs):
    """G6: IRA #19/#20 'Enter Second Position' stays out, worded as a generator limitation."""
    data = load_canonical()
    for sid in ("pcs_trend_chaser", "ccs_trend_chaser"):
        entry = _strategy(data, sid)
        table_ = parse_ira_table(docs.section(IRA_DOC, entry["source"]["section"]))
        assert table_["Adjustments"] == "Enter Second Position, 9:35 AM to 3:00 PM, 0 DTE, All, 50% Min Profit"
        assert expected_from_ira(table_).unsupported == ["Adjustment"]
        lines = [u for u in entry.get("unsupported", []) if "Adjustment" in u]
        assert len(lines) == 1 and entry["unsupported"] == lines
        assert lines[0].startswith("Adjustment '%s': %s." % (table_["Adjustments"],
                                                               UNSUPPORTED_CLASSES["generator"]))
        assert "only the first position is traded" in lines[0]
        assert entry["parameters"]["MAX_DAILY_TRADES"] == 1


@pytest.mark.parametrize("sid,move", [("pcs_trend_chaser", 60.0), ("ccs_trend_chaser", -60.0)])
def test_the_trend_chasers_trade_only_the_first_position(sid, move):
    """G6: past the source's second-position trigger (50% profit inside 9:35-15:00) nothing else opens."""
    pytest.importorskip("starlark")
    from starlark_harness import Harness, session

    from backend.starlark_gen import generate_strategy_code

    entry = _strategy(load_canonical(), sid)
    code = generate_strategy_code(sid, {**entry["parameters"], "signal_type": entry["signal_type"]})
    assert code.count("ctx.open_trade(") == 1
    run = Harness(code).run([session(day, [("09:30", 5000.0), ("09:33", 5000.0), ("10:00", 5000.0 + move),
                                           ("16:00", 5000.0 + move)]) for day in ("2025-03-04", "2025-03-05")])
    assert run.errors == []
    for day in ("2025-03-04", "2025-03-05"):
        opens = [e for e in run.events if e["kind"] == "open" and e["date"] == day]
        target = [e for e in run.events if e["kind"] == "log" and e["date"] == day and e.get("event") == "exit"
                  and e["fields"]["reason"] == "profit_target"]
        # the 85% target (beyond the 50% trigger) is reached inside the second position's window
        assert len(opens) == 1 and opens[0]["time"] == "09:31:00" and len(target) == 1
        assert "09:35:00" <= target[0]["time"] <= "15:00:00"


def test_every_unsupported_line_names_exactly_one_limitation_class():
    """G7: canonical and sample lines alike are 'platform' or 'generator', never both or neither."""
    canonical = load_canonical()
    entries = list(canonical["strategies"])
    for payload in sample_builder().build_samples(canonical).values():
        entries += payload["strategies"]
    counted = {"platform": 0, "generator": 0}
    for entry in entries:
        for line in entry.get("unsupported", []):
            classes = [c for c, phrase in UNSUPPORTED_CLASSES.items() if phrase in line]
            assert len(classes) == 1, (entry["strategy_id"], line)
            counted[classes[0]] += 1
            assert not any(word.lower() in line.lower() for word in LIFTED), (entry["strategy_id"], line)
            assert not line.startswith(NOT_A_GAP), (entry["strategy_id"], line)
    assert counted["platform"] and counted["generator"]
    not_encoded = canonical["conventions"]["not_encoded"]
    assert "delta bounds" not in not_encoded and "Stop Time" not in not_encoded
    assert not_encoded == ("Entry/exit speed, fees/slippage and leverage / notional sizing are not encoded; "
                           "contract quantity is normalised to 1 (POSITION_SIZE) so results compare per contract.")


#: Excluded before the bundled market data and the strike rules, now kept.
RECOVERED = ("pcs_price_vs_sma_pullback", "ccs_iv_rank_breakout", "mech_ema_crossover_straddle",
             "zero_dte_breakeven_ic")
#: The only same-day sources still excluded for their data: GEX and the account beta weight.
PLATFORM_DATA_EXCLUSIONS = {"beta_weight_put_debit", "gex_short_straddle", "gex_regime_iron_fly",
                            "lib_0dte_call_orb_high_gex", "gex_regime_premium_selling"}


def test_no_excluded_entry_rests_on_a_lifted_limit():
    """G7: nothing excluded became encodable; the recovered strategies are kept, GEX / beta stay out."""
    data = load_canonical()
    excluded = {e["strategy_id"]: e for e in data["excluded"]}
    kept = {s["strategy_id"]: s for s in data["strategies"]}
    assert set(RECOVERED) <= set(kept) and not set(RECOVERED) & set(excluded)
    assert kept["ccs_iv_rank_breakout"]["name"] == "0DTE IV-Rank Short Strangle (defined risk)"
    assert {sid for sid, e in excluded.items() if e["category"] == "platform_data"} == PLATFORM_DATA_EXCLUSIONS
    for sid in PLATFORM_DATA_EXCLUSIONS:
        assert re.search(r"GEX|beta weight", excluded[sid]["reason"]), sid
    stale = ("one-sided", "delta bounds", "stop time", "no daily history", "no historical bars",
             "IV Rank, which", "no expected-move", "does not provide IV")
    for e in excluded.values():
        assert not any(word.lower() in e["reason"].lower() for word in stale), (e["strategy_id"], e["reason"])


#: Parameters whose definition embeds bundled market data.
BUNDLED_PARAMS = ("DAILY_SMA_DAYS", "IV_RANK_MIN", "IV_RANK_MAX", "EMA_CROSS_FAST")


def test_exactly_the_bundled_definitions_embed_bundled_data():
    """Bundled market data is always on: exactly the definitions that read it carry the header, by name."""
    from backend.signals.market_data import BUNDLED_DATA_HEADER
    from backend.starlark_gen import generate_strategy_code

    data = load_canonical()
    bundled = [s["strategy_id"] for s in data["strategies"] if set(BUNDLED_PARAMS) & set(s["parameters"])]
    assert len(bundled) == 16
    for entry in data["strategies"]:
        code = generate_strategy_code(entry["strategy_id"], {"signal_type": entry["signal_type"],
                                                             **entry["parameters"]})
        assert (BUNDLED_DATA_HEADER in code) == (entry["strategy_id"] in bundled), entry["strategy_id"]
        if entry["strategy_id"] in bundled:  # each says so in its notes
            assert "Embeds bundled market data (private backtesting only)" in entry["notes"], entry["strategy_id"]
        elif {"IV_MAX", "IV_MIN", "SHORT_EM_PCT"} & set(entry["parameters"]):
            assert "No bundled market data" in entry["notes"], entry["strategy_id"]
    files = [load_canonical()] + [json.loads(p.read_text(encoding="utf-8"))
                                  for p in sorted(SAMPLES_DIR.glob("**/*.json"))]
    for blob in files:
        assert "BUNDLED_MARKET_DATA" not in json.dumps(blob) and "opt-in" not in json.dumps(blob)
    text = data["conventions"]["bundled_market_data"]
    assert BUNDLED_DATA_HEADER in text and "private backtesting only" in text


def test_the_ema_crossover_notes_state_the_measured_seed_fidelity():
    """Each seed tier, its sessions and its measured entry-bar agreement are in the EMA definition's notes."""
    from backend.signals.market_data import TIER_FIDELITY

    emas = [s for s in load_canonical()["strategies"] if "EMA_CROSS_FAST" in s["parameters"]]
    assert [s["strategy_id"] for s in emas] == ["mech_ema_crossover_straddle"]
    notes = emas[0]["notes"]
    assert "ema_seed" in notes
    for tier, text in TIER_FIDELITY.items():
        assert tier in notes, tier
        for day in re.findall(r"\d{4}-\d{2}-\d{2}", text.split(":")[0]):
            assert day in notes, (tier, day)
        m = re.search(r"measured over (\d+) sessions: same entry bar ([\d.]+%), within 5 min ([\d.]+%)", text)
        if tier == "exact_5m":
            assert m is None and "the reference" in notes
            # the exact tier is exact against vendor bars; the platform's own bar build is not measured
            assert "the platform's own 5-minute bar build from ctx.spx() is unverified" in notes
            continue
        assert m, tier
        assert f"{m.group(1)} sessions" in notes and m.group(2) in notes and m.group(3) in notes, (tier, m.groups())
    # ... and the definition's own measured figures (not only the grid average), from the study output
    params = emas[0]["parameters"]
    study = json.loads((ROOT / "backend" / "signals" / "data" / "validation" / "seed_tier_fidelity.json")
                       .read_text(encoding="utf-8"))["definitions"][emas[0]["strategy_id"]]
    settings = study["settings"]
    assert (settings["fast"], settings["slow"], settings["threshold_pct"]) == (
        params["EMA_CROSS_FAST"], params["EMA_CROSS_SLOW"], params["EMA_CROSS_THRESHOLD_PCT"])
    assert settings["window"] == [params["ENTRY_TIME_START"], params["ENTRY_TIME_END"]]
    assert "%s to %s" % (study["yahoo_60m"]["first"], study["yahoo_60m"]["last"]) in notes
    for tier in ("yahoo_60m", "duka_60m"):
        t = study[tier]
        assert "%d sessions" % t["sessions"] in notes and "%d " % t["true_entries"] in notes, tier
        for key in ("same_bar_pct", "within_5min_pct", "same_bar_given_true_entry_pct",
                    "within_5min_given_true_entry_pct"):
            assert "%.1f%%" % t[key] in notes, (tier, key, t[key])


@pytest.mark.parametrize("rows,want", [
    ({"MA Value % (Entry)": "0.01%", "MA Value Type (Entry)": "Above", "MA Value MA (Entry)": "8-day SMA"},
     {"DAILY_SMA_DAYS": 8, "DAILY_SMA_MODE": "ABOVE", "DAILY_SMA_PCT": 0.01}),
    ({"MA Value % (Entry)": "0.50%", "MA Value Type (Entry)": "Below", "MA Value MA (Entry)": "20-day SMA"},
     {"DAILY_SMA_DAYS": 20, "DAILY_SMA_MODE": "BELOW", "DAILY_SMA_PCT": 0.5}),
    ({"Max IV Rank": "20"}, {"IV_RANK_MAX": 20.0}),
    ({"Min IV Rank": "30", "Max IV Rank": "90"}, {"IV_RANK_MIN": 30.0, "IV_RANK_MAX": 90.0}),
    ({"Max IV": "37.00%"}, {"IV_MAX": 37.0, "IV_SOURCE": "ATM_0DTE"}),
    ({"Min IV": "15"}, {"IV_MIN": 15.0, "IV_SOURCE": "ATM_0DTE"}),
    ({"ITM % Stop": "2.00%"}, {"ITM_STOP_PCT": 2.0}),
])
def test_ira_bundled_data_and_itm_settings_map_to_their_parameters(rows, want):
    """The IRA MA / IV rank / IV level / ITM rows are parameters now, not 'unsupported' keywords."""
    ex = expected_from_ira(_ira(**rows))
    assert ex.problems == [] and ex.unsupported == []
    names = {"DAILY_SMA_DAYS", "DAILY_SMA_MODE", "DAILY_SMA_PCT", "IV_RANK_MIN", "IV_RANK_MAX", "IV_MIN",
             "IV_MAX", "IV_SOURCE", "ITM_STOP_PCT"}
    assert {k: v for k, v in ex.params.items() if k in names} == want


@pytest.mark.parametrize("rows", [
    {"MA Value % (Entry)": "0.01%", "MA Value Type (Entry)": "Above", "MA Value MA (Entry)": "8-day EMA"},
    {"MA Value % (Entry)": "0.01%", "MA Value MA (Entry)": "8-day SMA"},
    {"MA Value Type (Entry)": "Crosses", "MA Value % (Entry)": "0.01%", "MA Value MA (Entry)": "8-day SMA"},
])
def test_an_unparsed_ira_ma_filter_is_a_problem(rows):
    assert any("MA entry filter" in p for p in expected_from_ira(_ira(**rows)).problems)


@pytest.mark.parametrize("needle,want", [
    ("Under 37.0% IV Underlying 0.20% above 8-day SMA",
     {"DAILY_SMA_DAYS": 8, "DAILY_SMA_MODE": "ABOVE", "DAILY_SMA_PCT": 0.2, "IV_MAX": 37.0, "IV_SOURCE": "ATM_0DTE"}),
    ("Underlying 0.20% below 21-day SMA",
     {"DAILY_SMA_DAYS": 21, "DAILY_SMA_MODE": "BELOW", "DAILY_SMA_PCT": 0.2, "IV_MAX": 30.0, "IV_SOURCE": "ATM_0DTE"}),
    ("Under 20 IV Rank Under -0.20% from open", {"IV_RANK_MAX": 20.0, "VIX_MAX": 20.0}),
    ("Under 30 IV Rank", {"IV_RANK_MAX": 30.0, "VIX_MIN": 14.0, "VIX_MAX": 35.0}),
    ("above 10-day SMA", {"DAILY_SMA_DAYS": 10, "DAILY_SMA_MODE": "ABOVE", "DAILY_SMA_PCT": 0.01}),
])
def test_raw_bundled_data_filters_map_to_their_parameters(docs, needle, want):
    """Bot-settings 'N IV Rank' / 'N% IV' / 'X% above N-day SMA' are parameters; GEX stays unsupported."""
    ex = expected_from_raw(_raw_with(docs, needle))
    # (the 21-day SMA bot is a 1 DTE exclusion whose wing is delta-picked: that problem is not the filters')
    assert not [p for p in ex.problems if "is not parsed" in p or "SMA filters" in p], ex.problems
    assert not {"SMA", "IV", "IV Rank"} & set(ex.unsupported), ex.unsupported
    for name, value in want.items():
        assert _num_eq(ex.params.get(name), value), (name, ex.params.get(name))
    gex = expected_from_raw(_raw_with(docs, "Under 501,000,000 total GEX"))
    assert gex.unsupported == ["GEX"] and gex.params["DAILY_SMA_DAYS"] == 5


@pytest.mark.parametrize("old,new", [
    ("Under 20 IV Rank", "Under twenty IV Rank"),
    ("Under 37.0% IV", "Below 37.0% IV"),
    ("Underlying 0.20% above 8-day SMA", "Underlying 0.20% near 8-day SMA"),
])
def test_an_unparsed_raw_filter_is_a_problem(docs, old, new):
    raw = _raw_with(docs, old).replace(old, new)
    assert any("is not parsed" in p for p in expected_from_raw(raw).problems), raw
