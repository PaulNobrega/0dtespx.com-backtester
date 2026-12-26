"""Bundled economic calendar and the event blackouts of generated strategies.

Regression ENTRY-14: the bundled FOMC / CPI / NFP lists covered only
2025-2026 (no event avoidance for 2022-06..2024), some dates were market
holidays, and OpEx ignored holiday shifts; a blackout outside the known dates
was silently not applied. Every bundled date is now checked
against the publisher's schedule (sources in
:mod:`backend.signals.economic_calendar`), and outside the covered span a
strategy with an event blackout does not trade.

ENTRY-14 follow-up: a window of N days before an event is not honoured for
the last N days of the data (the next event is not known), instead of trading
through it. The 2027 FOMC / CPI / NFP dates are the publishers' schedules
(the FOMC's revised tentative 2027 schedule of 2026-11-12, the BLS 2027
release schedules), so the FOMC / CPI / NFP coverage is 2022-01-01 ..
2027-12-31, the end of the holiday table (and so of OpEx).
"""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

import pytest

pytest.importorskip("starlark")

from starlark_harness import Harness, session  # noqa: E402

from backend.signals.economic_calendar import (  # noqa: E402
    CANCELLED_RELEASES,
    COVERAGE_END,
    COVERAGE_START,
    KNOWN_CPI,
    KNOWN_FOMC,
    KNOWN_NFP,
    KNOWN_QUAD_WITCHING,
    MARKET_HOLIDAYS,
    build_classifier,
    default_calendar,
    is_market_day,
    monthly_opex,
    opex_day,
)
from backend.starlark_gen import StrategyDefinitionError, generate_strategy_code  # noqa: E402

#: Years of bundled FOMC / CPI / NFP dates.
YEARS = range(2022, 2028)


def _logic(code: str) -> str:
    """Generated code without its timestamp line (two generations may straddle a second)."""
    return "\n".join(ln for ln in code.splitlines() if not ln.startswith("# Generated:"))


def _per_year(dates) -> Counter:
    return Counter(int(d[:4]) for d in dates)


def test_fomc_has_eight_meetings_every_year():
    counts = _per_year(KNOWN_FOMC)
    no_decision = Counter(int(m[:4]) for m in CANCELLED_RELEASES.get("FOMC", ()))
    for year in YEARS:
        assert counts[year] + no_decision[year] == 8, year
    # the 2027-10-26/27 meeting discusses strategy and announces no policy decision
    assert counts[2027] == 7 and "2027-10-27" not in KNOWN_FOMC


@pytest.mark.parametrize("name,dates", [("CPI", KNOWN_CPI), ("NFP", KNOWN_NFP)])
def test_cpi_and_nfp_have_twelve_releases_a_year_except_documented_cancellations(name, dates):
    counts = _per_year(dates)
    cancelled = Counter(int(m[:4]) for m in CANCELLED_RELEASES.get(name, ()))
    for year in YEARS:
        assert counts[year] + cancelled[year] == 12, (name, year)
    # the 2025 federal shutdown: one release fewer, documented, not guessed
    assert counts[2025] == 11 and cancelled[2025] == 1
    # never two releases in one calendar month
    assert max(Counter(d[:7] for d in dates).values()) == 1


def test_every_event_date_is_a_weekday_inside_the_coverage():
    for dates in (KNOWN_FOMC, KNOWN_CPI, KNOWN_NFP):
        for iso in dates:
            assert COVERAGE_START <= iso <= COVERAGE_END, iso
            assert date.fromisoformat(iso).weekday() < 5, iso
    # BLS publishes on Good Friday while the NYSE is closed (published dates,
    # not shifted): those two are the only event days without a session.
    closed = sorted(d for d in KNOWN_FOMC | KNOWN_CPI | KNOWN_NFP if d in MARKET_HOLIDAYS)
    assert closed == ["2023-04-07", "2026-04-03"]
    assert set(closed) <= KNOWN_NFP
    # their blackout still covers the sessions around them
    c = build_classifier("MTWRF", default_calendar(), nfp_before=1, nfp_after=1)
    assert not c.is_allowed("2023-04-06") and not c.is_allowed("2026-04-02")


@pytest.mark.parametrize("iso", ["2022-06-15", "2023-07-26", "2024-11-07", "2025-03-19", "2025-12-10",
                                 "2026-01-28", "2026-12-09", "2027-01-27", "2027-11-17"])
def test_known_fomc_decision_days(iso):
    assert iso in KNOWN_FOMC


def test_the_event_dates_end_with_the_published_2027_schedules():
    """The coverage is the bundled dates' real span: 2027 as the publishers schedule it, no 2028."""
    assert COVERAGE_START == "2022-01-01" and COVERAGE_END == "2027-12-31"
    assert not [d for d in KNOWN_FOMC | KNOWN_CPI | KNOWN_NFP if d > COVERAGE_END]
    assert (max(KNOWN_FOMC), max(KNOWN_CPI), max(KNOWN_NFP)) == ("2027-11-17", "2027-12-10", "2027-12-03")
    assert sorted(d for d in KNOWN_FOMC if d >= "2027") == [
        "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28", "2027-09-15", "2027-11-17"]
    assert sorted(d for d in KNOWN_CPI if d >= "2027") == [
        "2027-01-13", "2027-02-11", "2027-03-10", "2027-04-13", "2027-05-12", "2027-06-10",
        "2027-07-14", "2027-08-11", "2027-09-14", "2027-10-14", "2027-11-10", "2027-12-10"]
    assert sorted(d for d in KNOWN_NFP if d >= "2027") == [
        "2027-01-08", "2027-02-05", "2027-03-05", "2027-04-02", "2027-05-07", "2027-06-04",
        "2027-07-02", "2027-08-06", "2027-09-03", "2027-10-08", "2027-11-05", "2027-12-03"]
    assert (min(KNOWN_FOMC), min(KNOWN_CPI), min(KNOWN_NFP)) == ("2022-01-26", "2022-01-12", "2022-01-07")


def test_releases_on_a_holiday_eve_keep_their_published_date():
    assert {"2025-07-03", "2026-07-02"} <= KNOWN_NFP


@pytest.mark.parametrize("year,month,expected", [
    (2022, 4, "2022-04-14"), (2025, 4, "2025-04-17"), (2026, 6, "2026-06-18"), (2027, 6, "2027-06-17"),
    (2025, 3, "2025-03-21"), (2026, 12, "2026-12-18"),
])
def test_opex_is_the_third_friday_or_the_session_before_a_holiday(year, month, expected):
    assert opex_day(year, month).isoformat() == expected


def test_quad_witching_is_the_quarterly_opex():
    assert all(int(d[5:7]) in (3, 6, 9, 12) for d in KNOWN_QUAD_WITCHING)
    assert KNOWN_QUAD_WITCHING <= monthly_opex()
    assert len(monthly_opex(2022, 2027)) == 72


def test_classifier_windows_are_calendar_days_around_the_event_and_market_days_only():
    c = build_classifier("MTWRF", default_calendar(), fomc_before=1, fomc_after=1)
    assert [c.is_allowed(d) for d in ("2025-03-17", "2025-03-18", "2025-03-19", "2025-03-20",
                                      "2025-03-21")] == [True, False, False, False, True]
    assert all(is_market_day(date.fromisoformat(d)) for d in c.event_off_dates)
    # outside the bundled span a blackout cannot be honoured: no trading
    assert not c.is_allowed("2028-03-02") and not c.is_allowed("2021-12-01")
    assert build_classifier("MTWRF").is_allowed("2028-03-02")
    # the FOMC dates end 2027-12-31: a 1-day window is known up to 2027-12-30, and an
    # ordinary 2028 session is outside the coverage (not traded by default)
    assert c.coverage == ("2022-01-02", "2027-12-30")
    assert c.is_allowed("2027-12-29") and not c.is_allowed("2027-12-31") and not c.is_allowed("2028-01-04")
    # 2027 sessions are covered: the 2027-03-17 decision is blacked out, an ordinary day trades
    assert c.is_allowed("2027-03-02") and c.is_allowed("2026-12-31")
    assert [c.is_allowed(d) for d in ("2027-03-15", "2027-03-16", "2027-03-17", "2027-03-18",
                                      "2027-03-19")] == [True, False, False, False, True]


def test_a_pre_event_window_is_not_honoured_past_the_last_known_event():
    """A 7-day window before an event reaches 7 days past the data: those sessions are skipped.

    (The first January 2028 NFP release is not bundled; 2027-12-31 may be inside its window.)
    """
    c = build_classifier("MTWRF", default_calendar(), nfp_before=7, nfp_after=7)
    assert c.coverage == ("2022-01-08", "2027-12-24")
    assert c.is_allowed("2027-12-22") and not c.is_allowed("2027-12-28") and not c.is_allowed("2027-12-31")
    # the window around 2027-12-03 is applied as usual
    assert not c.is_allowed("2027-11-29") and not c.is_allowed("2027-12-10")
    # the turn of 2026/2027 is inside the coverage: the 2027-01-08 window starts 2027-01-01
    assert c.is_allowed("2026-12-31") and not c.is_allowed("2027-01-04")
    trade = build_classifier("MTWRF", default_calendar(), nfp_before=7, nfp_after=7, trade_outside_coverage=True)
    assert trade.is_allowed("2027-12-31")
    code = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "ic", "NFP_AVOIDANCE_DAYS": 7})
    h = Harness(code)
    for iso in ("2027-12-22", "2027-12-23", "2027-12-28", "2027-12-31", "2027-11-29", "2027-12-10",
                "2026-12-31", "2027-01-04"):
        assert h.evaluate("_day_allowed(ctx)", date=iso) == c.is_allowed(iso), iso


def test_generated_blackout_skips_the_event_window():
    code = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "ic", "FOMC_AVOIDANCE_DAYS": 1})
    days = ["2025-03-17", "2025-03-18", "2025-03-19", "2025-03-20", "2025-03-21"]
    result = Harness(code).run([session(d, 5000.0, end="10:00") for d in days])
    assert result.errors == []
    assert sorted({t.date for t in result.trades}) == ["2025-03-17", "2025-03-21"]


def test_generated_blackout_refuses_sessions_outside_the_calendar():
    blackout = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "ic", "CPI_AVOIDANCE_DAYS": 1})
    plain = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "ic"})
    later = [session("2028-03-02", 5000.0, end="10:00")]
    assert Harness(blackout).run(later).trades == []
    assert len(Harness(plain).run(later).trades) == 1


def test_a_session_outside_the_calendar_is_logged_once_and_the_policy_is_explicit():
    """Rework: the coverage guard skipped every later session silently."""
    base = {"signal_type": "time", "STRUCTURE": "ic", "FOMC_AVOIDANCE_DAYS": 1}
    days = [session("2028-01-04", 5000.0, end="10:00"), session("2028-01-05", 5000.0, end="10:00"),
            session("2025-03-17", 5000.0, end="10:00")]
    for variant in ({}, {"state_mode": "persist", "call_session_start": False}):
        skip = Harness(generate_strategy_code("t", base), **variant).run(days)
        assert skip.errors == []
        assert [t.date for t in skip.trades] == ["2025-03-17"]
        gaps = skip.logs("event_calendar_gap")
        assert [(e["date"], e["fields"]["action"]) for e in gaps] == [("2028-01-04", "skip_session"),
                                                                       ("2028-01-05", "skip_session")]
        # 1 day before an event: known up to the day before the data ends
        assert gaps[0]["fields"]["covered_to"] == "2027-12-30"
        trade = Harness(generate_strategy_code("t", dict(base, OUTSIDE_EVENT_CALENDAR="trade")), **variant).run(days)
        assert trade.errors == []
        assert [t.date for t in trade.trades] == ["2028-01-04", "2028-01-05", "2025-03-17"]
        assert [e["fields"]["action"] for e in trade.logs("event_calendar_gap")] == ["trade", "trade"]
    # inside the coverage the blackout still applies under either policy
    fomc = [session("2025-03-19", 5000.0, end="10:00")]
    assert Harness(generate_strategy_code("t", dict(base, OUTSIDE_EVENT_CALENDAR="TRADE"))).run(fomc).trades == []
    c = build_classifier("MTWRF", default_calendar(), fomc_before=1, fomc_after=1, trade_outside_coverage=True)
    assert c.is_allowed("2028-03-02") and not c.is_allowed("2025-03-19")


def test_wide_blackouts_use_the_compact_form_and_match_the_classifier():
    params = {"signal_type": "time", "STRUCTURE": "ic", "FOMC_AVOIDANCE_DAYS": 7, "CPI_AVOIDANCE_DAYS": 7,
              "NFP_AVOIDANCE_DAYS": 7, "OPEX_AVOIDANCE_DAYS": 1}
    code = generate_strategy_code("t", params)
    assert "_OFF_MAP = " in code and len(code.encode("utf-8")) <= 24 * 1024
    # the compact form: one octal digit per three weekdays (six years in ~520 bytes)
    bitmap = code[code.index('_OFF_MAP = "') + 12:]
    bitmap = bitmap[:bitmap.index('"')]
    assert set(bitmap) <= set("01234567") and len(bitmap) < 600
    c = build_classifier("MTWRF", default_calendar(), fomc_before=7, fomc_after=7, cpi_before=7, cpi_after=7,
                         nfp_before=7, nfp_after=7, opex_off=True)
    h = Harness(code)
    day = date(2022, 1, 3)
    checked = 0
    while day <= date(2028, 1, 14):
        if is_market_day(day):
            iso = day.isoformat()
            assert h.evaluate("_day_allowed(ctx)", date=iso) == c.is_allowed(iso), iso
            checked += 1
        day += timedelta(days=1)
    assert checked > 1200


def test_small_blackouts_stay_a_readable_list_and_match_the_classifier():
    code = generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "ic", "OPEX_AVOIDANCE_DAYS": 1,
                                        "DAYS_OF_WEEK": "MWF"})
    assert '"2025-04-17"' in code and "_OFF_MAP" not in code
    c = build_classifier("MWF", default_calendar(), opex_off=True)
    h = Harness(code)
    for iso in ("2025-04-16", "2025-04-17", "2025-04-18", "2025-04-21", "2025-05-16", "2025-05-15", "2027-06-17"):
        assert h.evaluate("_day_allowed(ctx)", date=iso) == c.is_allowed(iso), iso


@pytest.mark.parametrize("value", [-1, 1.5, "x", True])
def test_avoidance_windows_must_be_whole_days(value):
    with pytest.raises(StrategyDefinitionError, match="FOMC_AVOIDANCE_DAYS"):
        generate_strategy_code("t", {"signal_type": "time", "STRUCTURE": "ic", "FOMC_AVOIDANCE_DAYS": value})


# ---------------------------------------------------------------------------
# WhisperTrades "Avoid B days before to A days after <event>": AVOID_<EVENT>
# with <EVENT>_DAYS_BEFORE / <EVENT>_DAYS_AFTER (0 / 0 = the event day only)
# ---------------------------------------------------------------------------

_IC = {"signal_type": "time", "STRUCTURE": "ic"}


def _traded(code: str, days: list[str]) -> list[str]:
    result = Harness(code).run([session(d, 5000.0, end="10:00") for d in days])
    assert result.errors == []
    return sorted({t.date for t in result.trades})


def _market_days(first: date, last: date):
    day = first
    while day <= last:
        if is_market_day(day):
            yield day.isoformat()
        day += timedelta(days=1)


def test_avoid_fomc_with_no_days_blacks_out_the_decision_day_only():
    """'Avoid 0 days before to 0 days after FOMC' (rework: was not encodable; 0 meant off)."""
    code = generate_strategy_code("t", dict(_IC, AVOID_FOMC=True, FOMC_DAYS_BEFORE=0, FOMC_DAYS_AFTER=0))
    assert _traded(code, ["2025-03-18", "2025-03-19", "2025-03-20"]) == ["2025-03-18", "2025-03-20"]
    # every bundled decision day, and only those, is off
    h = Harness(code)
    for iso in _market_days(date(2022, 1, 3), date(2027, 12, 31)):
        assert h.evaluate("_day_allowed(ctx)", date=iso) == (iso not in KNOWN_FOMC), iso
    # the switch alone is the same 0 / 0 window (the "# Generated:" clock line aside:
    # the loop above can take longer than a second)
    assert _logic(generate_strategy_code("t", dict(_IC, AVOID_FOMC=True))) == _logic(code)
    c = build_classifier("MTWRF", default_calendar(), events={"FOMC": (0, 0)})
    assert c.coverage == ("2022-01-01", "2027-12-31") and set(c.event_off_dates) == set(KNOWN_FOMC)


def test_asymmetric_windows_are_days_before_and_after_the_event():
    """The bot-settings 'Avoid 1 day before to 0 days after FOMC ... 2 days before to 0 days after NFP'."""
    params = dict(_IC, AVOID_CPI=True, CPI_DAYS_BEFORE=1, CPI_DAYS_AFTER=0,
                  AVOID_NFP=True, NFP_DAYS_BEFORE=2, NFP_DAYS_AFTER=0)
    code = generate_strategy_code("t", params)
    # CPI 2025-03-12 (Wednesday): the day before and the day; NFP 2025-03-07 (Friday): two days before and the day
    week = ["2025-03-04", "2025-03-05", "2025-03-06", "2025-03-07", "2025-03-10", "2025-03-11", "2025-03-12",
            "2025-03-13"]
    assert _traded(code, week) == ["2025-03-04", "2025-03-10", "2025-03-13"]
    # independent of the classifier: calendar days before the event, none after
    off = set()
    for event, before in ((KNOWN_CPI, 1), (KNOWN_NFP, 2)):
        for iso in event:
            d = date.fromisoformat(iso)
            off.update((d - timedelta(days=k)).isoformat() for k in range(before + 1))
    c = build_classifier("MTWRF", default_calendar(), events={"CPI": (1, 0), "NFP": (2, 0)})
    h = Harness(code)
    first, last = (date.fromisoformat(x) for x in c.coverage)
    for iso in _market_days(first, last):
        assert h.evaluate("_day_allowed(ctx)", date=iso) == (iso not in off) == c.is_allowed(iso), iso


def test_the_symmetric_avoidance_days_equal_the_same_window_both_ways():
    symmetric = generate_strategy_code("t", dict(_IC, FOMC_AVOIDANCE_DAYS=2))
    window = generate_strategy_code("t", dict(_IC, AVOID_FOMC=True, FOMC_DAYS_BEFORE=2, FOMC_DAYS_AFTER=2))
    a, b = Harness(symmetric), Harness(window)
    for iso in _market_days(date(2025, 1, 2), date(2025, 12, 31)):
        assert a.evaluate("_day_allowed(ctx)", date=iso) == b.evaluate("_day_allowed(ctx)", date=iso), iso


def test_two_blackouts_on_one_event_and_bad_windows_are_refused():
    with pytest.raises(StrategyDefinitionError, match="two FOMC blackouts"):
        generate_strategy_code("t", dict(_IC, AVOID_FOMC=True, FOMC_AVOIDANCE_DAYS=1))
    for value in (-1, 1.5, "x", True, 8):
        with pytest.raises(StrategyDefinitionError, match="CPI_DAYS_AFTER"):
            generate_strategy_code("t", dict(_IC, AVOID_CPI=True, CPI_DAYS_AFTER=value))
    with pytest.raises(StrategyDefinitionError, match="OPEX_AVOIDANCE_DAYS"):
        generate_strategy_code("t", dict(_IC, OPEX_AVOIDANCE_DAYS=2))


def test_a_window_without_its_switch_has_no_effect_and_the_heads_up_follows_the_switch():
    from backend.param_catalog import analyse_definition, calendar_warnings

    for params in (dict(_IC, FOMC_DAYS_BEFORE=1), dict(_IC, AVOID_FOMC=False, FOMC_DAYS_AFTER=2)):
        report = analyse_definition(params, today=date(2026, 6, 1))
        assert report.problems == []
        assert any(w.startswith("FOMC_DAYS_") and "has no effect without AVOID_FOMC=true" in w
                   for w in report.warnings), report.warnings
        assert calendar_warnings(params, today=date(2027, 12, 20)) == []
    soon = calendar_warnings(dict(_IC, AVOID_FOMC=True), today=date(2027, 12, 20))
    assert len(soon) == 1 and "The FOMC blackout" in soon[0] and "2027-12-31" in soon[0]
    nfp = calendar_warnings(dict(_IC, AVOID_NFP=True, NFP_DAYS_BEFORE=2), today=date(2027, 12, 20))
    assert "2027-12-29" in nfp[0]
    # a year before the end of the bundled dates: no heads-up
    assert calendar_warnings(dict(_IC, AVOID_FOMC=True), today=date(2026, 12, 23)) == []


# ---------------------------------------------------------------------------
# G8: a blackout that never falls on an allowed weekday (a heads-up, not "no effect")
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("days,params,warned", [
    (["Monday"], {"AVOID_FOMC": True, "FOMC_DAYS_BEFORE": 1, "FOMC_DAYS_AFTER": 0}, True),
    (["Tuesday"], {"AVOID_FOMC": True, "FOMC_DAYS_BEFORE": 1, "FOMC_DAYS_AFTER": 0}, False),
    ("MTWRF", {"AVOID_FOMC": True}, False),
    (["Monday"], {"AVOID_CPI": True}, True),                         # CPI is never on a Monday
    (["Monday"], {"AVOID_CPI": True, "CPI_DAYS_BEFORE": 1}, False),  # the Monday before a Tuesday CPI
    (["Monday"], {"AVOID_NFP": True, "NFP_DAYS_AFTER": 1}, True),    # the day after a Friday is a Saturday
    (["Monday"], {"AVOID_NFP": True, "NFP_DAYS_AFTER": 3}, False),
    (["Monday"], {"OPEX_AVOIDANCE_DAYS": 1}, True),
    (["Friday"], {"OPEX_AVOIDANCE_DAYS": 1}, False),
])
def test_a_blackout_missing_every_allowed_weekday_is_a_heads_up(days, params, warned):
    from backend.param_catalog import definition_warnings, validate_definition

    definition = {"signal_type": "time", "STRUCTURE": "pcs", "DAYS_OF_WEEK": days, **params}
    assert validate_definition(definition) == []
    heads_up = [w for w in definition_warnings(definition) if "never falls on an allowed weekday" in w]
    assert bool(heads_up) == warned, heads_up
    for w in heads_up:
        assert "no effect" not in w
        # user-facing text: the setting's label with its key, no raw token or value spelling
        assert "Sessions Outside the Event Calendar (OUTSIDE_EVENT_CALENDAR)" in w
        assert "OUTSIDE_EVENT_CALENDAR=" not in w and "event_calendar_gap" not in w and ".py" not in w


def test_several_blackouts_missing_every_allowed_weekday_share_one_heads_up():
    from backend.param_catalog import definition_warnings

    definition = {"signal_type": "time", "STRUCTURE": "pcs", "DAYS_OF_WEEK": ["Monday"], "AVOID_CPI": True,
                  "OPEX_AVOIDANCE_DAYS": 1, "AVOID_FOMC": True, "FOMC_DAYS_BEFORE": 1, "FOMC_DAYS_AFTER": 0}
    heads_up = [w for w in definition_warnings(definition) if "never fall" in w]
    assert len(heads_up) == 1, heads_up
    (w,) = heads_up
    assert w.startswith("These event blackouts never fall on an allowed weekday (Monday)")
    for part in ("Avoid FOMC (AVOID_FOMC), 1 day before / 0 after (2022-01-01 to 2027-12-30)",
                 "Avoid CPI (AVOID_CPI), the event day only", "OpEx Blackout Days (OPEX_AVOIDANCE_DAYS)"):
        assert part in w, w
    assert w.count("Sessions Outside the Event Calendar (OUTSIDE_EVENT_CALENDAR)") == 1


def test_the_fomc_monday_heads_up_text_and_unchanged_code():
    from backend.param_catalog import definition_warnings

    definition = {"signal_type": "time", "STRUCTURE": "pcs", "DAYS_OF_WEEK": ["Monday"], "AVOID_FOMC": True,
                  "FOMC_DAYS_BEFORE": 1, "FOMC_DAYS_AFTER": 0}
    assert ("Avoid FOMC (AVOID_FOMC), 1 day before / 0 after, never falls on an allowed weekday (Monday) in "
            "the bundled event dates (2022-01-01 to 2027-12-30), so it blocks no session there. Outside those "
            "dates Sessions Outside the Event Calendar (OUTSIDE_EVENT_CALENDAR) still decides whether a session "
            "trades.") in definition_warnings(definition)
    # the generator is unchanged: the FOMC sessions are listed (none is a Monday) and the
    # coverage guard still applies outside the bundled dates
    import re

    code = generate_strategy_code("t", definition)
    off = re.search(r"_EVENT_OFF_DATES = \[(.*)\]", code).group(1)
    listed = re.findall(r'"(\d{4}-\d{2}-\d{2})"', off)
    assert listed and not any(date.fromisoformat(d).weekday() == 0 for d in listed)
    assert '"2027-12-30"' in code and "event_calendar_gap" in code


def test_the_canonical_monday_fomc_strategy_gets_the_heads_up_and_no_no_effect_warning():
    """G8: whisper_monday_vix_filter_pcs keeps the source's FOMC blackout; validation says it never bites."""
    import json
    from pathlib import Path

    from backend.param_catalog import definition_warnings

    canonical = json.loads((Path(__file__).resolve().parents[1] / "samples" / "strategies_import.json")
                           .read_text(encoding="utf-8"))
    entry = next(s for s in canonical["strategies"] if s["strategy_id"] == "whisper_monday_vix_filter_pcs")
    definition = {"signal_type": entry["signal_type"], **entry["parameters"]}
    assert entry["parameters"]["DAYS_OF_WEEK"] == ["Monday"] and entry["parameters"]["AVOID_FOMC"] is True
    warnings = definition_warnings(definition)
    assert [w for w in warnings if "never falls on an allowed weekday" in w and w.startswith("Avoid FOMC (AVOID_FOMC)")]
    assert not [w for w in warnings if "no effect" in w], warnings
    assert "never covers a Monday" in entry["notes"] and "heads-up" in entry["notes"]
