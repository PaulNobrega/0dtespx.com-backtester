"""The ATM IV entry gate (IV_SOURCE ATM_0DTE): when it reads the chain, and what it computes.

Live evidence (docs/platform_notes.md, section 7): the canonical strategies whose entry gate read
the 0DTE chain from ``on_tick`` (``_atm_iv``) at the session's first ticks, before their entry
window, made almost no entries over about 1,050 sessions: ``ccs_iv_rank_breakout`` 0,
``whisper_iron_condor_narrow_135pm`` 0 and ``ccs_vix_iv_dual_filter`` 32. The dual filter's VIX_MAX
gate (25) comes before the read: it traded on 13 of the 24 sessions whose VIX closed above 25 the
day before and at or below 25 that day (the gate kept the read from running at the opening), and
on 19 of the other 1,026 (one-sided Fisher p = 2.6e-15). Without the IV gate, earlier live runs
of the dual filter and the iron condor traded on 960 and 876 sessions. The suspected cause: a
chain read before the 0DTE chain has quotes fails, and the platform ends the strategy for the
session.

* When: the chain is read only inside ENTRY_TIME_START..ENTRY_TIME_END (the plan's window; the
  platform window is unchanged), never before 09:31, after every cheaper gate and only while a
  position can still open, while exits keep running all session.
  :class:`starlark_harness.OpeningHarness` models the opening (first tick 09:31, chain reads that
  fail for the first ticks, a callback error that ends the session) and records every chain read.
* The no-chain sentinel is ``ctx.option_chain() == None`` (documented; every builder checks it,
  these strategies' own included), not ``ctx.expected_move()``, which no strategy that traded live
  has called: the IV must not depend on it.
* What: the IV on WhisperTrades' convention: the Black-Scholes implied volatility of the ATM
  straddle with the real spot and strike, the actual (calendar) time to the close, solved to
  convergence (:func:`starlark_harness.atm_iv_reference` solves it independently). A missing chain,
  strike or quote is no IV: no entry that tick, never an error.
* The scale: on real quotes that IV reads about 2 to 2.3 x the VIX;
  :class:`starlark_harness.IntradayVolChain` prices the chain that way (2.2 x), so the canonical
  thresholds are tested where they bind.
"""

from __future__ import annotations

import dataclasses
import json
import math
from pathlib import Path

import pytest

pytest.importorskip("starlark")

from starlark_harness import (  # noqa: E402
    BlackScholesChain, Harness, IntradayVolChain, OpeningHarness, ScriptedChain, atm_iv_reference, session,
)

import test_strategy_set as S  # noqa: E402
from backend.signals import market_data as md  # noqa: E402
from backend.signals import entry as entry_mod  # noqa: E402
from backend.signals.entry import analyse_entry  # noqa: E402
from backend.signals.entrymodels import canonical_structure  # noqa: E402
from backend.signals.schedule import SESSION_FIRST_MIN, format_clock  # noqa: E402
from backend import starlark_gen as gen  # noqa: E402
from backend.starlark_gen import generate_strategy_code  # noqa: E402

CANONICAL = Path(__file__).resolve().parents[1] / "samples" / "strategies_import.json"

#: The canonical strategies whose entry gate reads the ATM IV (IV_SOURCE ATM_0DTE).
IV_STRATEGIES = ("ccs_iv_rank_breakout", "ccs_vix_iv_dual_filter", "whisper_iron_condor_narrow_135pm")


def _entries() -> dict:
    return {s["strategy_id"]: s for s in json.loads(CANONICAL.read_text(encoding="utf-8"))["strategies"]}


def _flat(sid: str) -> dict:
    e = _entries()[sid]
    return S.import_definition(e["signal_type"], e["parameters"])


def _code(sid: str, **override) -> str:
    return generate_strategy_code(sid, dict(_flat(sid), **override))


def _window(flat: dict) -> tuple[int, int]:
    plan, fatal, _ = analyse_entry(flat, canonical_structure(flat.get("STRUCTURE")))
    assert plan is not None and not fatal, fatal
    return plan.window


def _sec(hhmmss: str) -> int:
    h, m, s = (int(x) for x in (hhmmss.split(":") + ["0"])[:3])
    return h * 3600 + m * 60 + s


# ---------------------------------------------------------------------------
# sessions where each canonical IV strategy's gates hold on the realistic chain
# ---------------------------------------------------------------------------

#: (date, SPX, VIX) per strategy, the VIX flat all day, on IntradayVolChain (ATM IV about 2.2 x the VIX):
#: the dual filter at VIX 16 (IV about 35, under IV_MAX 50; VIX under VIX_MAX 25); the IV rank breakout on
#: 2024-05-22 (252-close VIX range 11.86-21.71) at VIX 15.31 (rank 35, inside 30-90; IV about 34, inside
#: 15-40); the 13:35 condor at VIX 16 (IV about 35, under IV_MAX 37), SPX 0.5 % above its 8-day SMA.
def _good_day(sid: str) -> tuple[str, float, float]:
    if sid == "ccs_iv_rank_breakout":
        day = "2024-05-22"
        lo, hi = md.vix_rank_bounds(252)[day]
        return day, 5300.0, round(lo + 0.35 * (hi - lo), 2)
    if sid == "whisper_iron_condor_narrow_135pm":
        day = "2025-03-04"
        return day, round(md.sma_series(8)[day] * 1.005, 2), 16.0
    return "2025-03-04", 5000.0, 16.0


def _good_session(sid: str, **kw):
    day, spx, vix = _good_day(sid)
    return session(day, [("09:30", spx), ("16:00", spx + 5.0)], vix=vix, **kw)


def test_the_good_sessions_trade_on_the_plain_harness():
    """Scenario design: on the harness without the opening model each session above opens its strategy's
    position on the first minute of its entry window (so a missing entry below is the opening's doing)."""
    for sid in IV_STRATEGIES:
        start, _ = _window(_flat(sid))
        result = Harness(_code(sid), chain=IntradayVolChain()).run([_good_session(sid)])
        assert result.errors == [], (sid, result.errors[:1])
        assert [t.opened_at for t in result.trades] == [format_clock(start) + ":00"], (sid, result.trades)


# ---------------------------------------------------------------------------
# the unquoted opening
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sid", IV_STRATEGIES)
@pytest.mark.parametrize("unquoted", ["raise", "none", "no_mid"])
def test_the_canonical_iv_strategies_trade_under_the_unquoted_opening(sid, unquoted):
    """First tick 09:31, no quotes for the first 10 minutes (chain reads fail, or return nothing / no
    prices), a callback error ending the session: each strategy still opens its position on the first
    minute of its entry window, with no error (its code read no chain before then)."""
    start, _ = _window(_flat(sid))
    h = OpeningHarness(_code(sid), chain=IntradayVolChain(), unquoted_ticks=10, unquoted=unquoted)
    result = h.run([_good_session(sid)])
    assert result.errors == [] and h.ended == {}, (sid, result.errors[:1])
    assert [t.opened_at for t in result.trades] == [format_clock(start) + ":00"], (sid, result.trades)


def test_the_dual_filter_trades_under_the_unquoted_opening_at_1_second_ticks():
    """The platform's 1 s cadence: the first 30 ticks (09:31:00-09:31:29) without quotes."""
    sid = "ccs_vix_iv_dual_filter"
    h = OpeningHarness(_code(sid), chain=IntradayVolChain(), unquoted_ticks=30)
    result = h.run([_good_session(sid, step_s=1, end="09:47")])
    assert result.errors == [] and h.ended == {}, result.errors[:1]
    assert [t.opened_at for t in result.trades] == ["09:45:00"], result.trades


@pytest.mark.parametrize("unquoted", ["raise", "none", "no_mid"])
def test_quotes_missing_into_the_window_mean_no_entry_until_they_come(unquoted):
    """No quotes until 10:30 (an hour into the dual filter's window): no IV, so no entry and no error on any
    of those ticks; the entry comes on the first quoted tick (10:31)."""
    sid = "ccs_vix_iv_dual_filter"
    h = OpeningHarness(_code(sid), chain=IntradayVolChain(), unquoted_ticks=60, unquoted=unquoted)
    result = h.run([_good_session(sid)])
    assert result.errors == [] and h.ended == {}, result.errors[:1]
    assert [t.opened_at for t in result.trades] == ["10:31:00"], result.trades
    # it kept trying: one IV read a minute from 09:45 (the sentinel first), none of them an error, and
    # none once the position is open
    reads = [r.time for r in h.tick_reads() if r.call == "option_chain"]
    assert reads[:2] == ["09:45:00", "09:46:00"] and reads[-1] == "10:31:00" and len(reads) == 47


# ---------------------------------------------------------------------------
# no chain read before the entry window, or before 09:31
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sid", IV_STRATEGIES)
def test_no_chain_read_before_the_entry_window(sid):
    """From the session's first tick (09:30:00, 1 s ticks), ``on_tick`` reads the chain first at
    ENTRY_TIME_START (the builders read it only when the platform window lets them open)."""
    start, end = _window(_flat(sid))
    first = format_clock(start) + ":00"
    h = OpeningHarness(_code(sid), chain=IntradayVolChain(), first_tick=None)
    day = _good_session(sid, step_s=1, end=format_clock(start + 2))
    result = h.run([dataclasses.replace(day, ticks=[t for t in day.ticks
                                                    if t.sec < 9 * 3600 + 35 * 60 or t.sec >= start * 60 - 60])])
    assert result.errors == [] and result.trades, (sid, result.errors[:1])
    assert h.tick_reads(before=first) == [], (sid, h.tick_reads(before=first)[:3])
    assert h.tick_reads()[0].time == first, h.tick_reads()[:1]
    # ... and none after the window either (the end check): a session from ENTRY_TIME_END on
    late = OpeningHarness(_code(sid), chain=IntradayVolChain(), first_tick=None)
    late.run([_good_session(sid, start=format_clock(end), end=format_clock(min(end + 1, 16 * 60)))])
    assert late.tick_reads() == [], (sid, late.tick_reads()[:3])


@pytest.mark.parametrize("params,first", [
    ({"signal_type": "time", "STRUCTURE": "pcs", "ENTRY_TIME_START": "09:31", "IV_MAX": 50,
      "IV_SOURCE": "ATM_0DTE"}, "09:31:00"),
    ({"signal_type": "time", "STRUCTURE": "pcs", "ENTRY_TIME_START": "09:30", "IV_MAX": 50,
      "IV_SOURCE": "ATM_0DTE"}, "09:31:00"),
    # a session-tracking entry (its platform window opens at 09:31) with a 09:31 start
    ({"signal_type": "time", "STRUCTURE": "pcs", "ENTRY_TIME_START": "09:31", "IV_MAX": 50,
      "IV_SOURCE": "ATM_0DTE", "MOVE_FROM_TODAY_LOW": 0.0001}, "09:31:00"),
])
def test_the_chain_is_never_read_before_0931(params, first):
    """An entry window that opens at 09:31 (or 09:30, read as 09:31) reads the chain from 09:31:00 on, never in
    the opening minute's ticks (09:30:00-09:30:59, 1 s ticks)."""
    code = generate_strategy_code("t", params)
    h = OpeningHarness(code, chain=IntradayVolChain(), first_tick=None)
    result = h.run([session("2025-03-04", [("09:30", 5000.0), ("09:30:30", 4990.0), ("09:40", 5004.0)],
                            vix=16.0, step_s=1, end="09:33")])
    assert result.errors == [], result.errors[:1]
    assert h.tick_reads(before=first) == [] and h.tick_reads()[0].time == first, h.tick_reads()[:2]


def _first_trading_scenario(sid: str):
    flat = _flat(sid)
    every = S.scenarios(S.read_definition(sid, flat))
    return next(sc for sc in every if sc.default_market and not sc.no_trades)


@pytest.mark.parametrize("sid", sorted(_entries()))
def test_no_canonical_strategy_reads_the_chain_in_on_tick_before_its_entry_window(sid):
    """Library-wide: every canonical strategy, on its first ``test_strategy_set`` session that trades
    (the gates hold; from 09:30:00), makes no chain read in ``on_tick`` outside a builder before its
    entry window (ENTRY_TIME_START as the plan resolves it) or before 09:31."""
    flat = _flat(sid)
    start, _ = _window(flat)
    day = _first_trading_scenario(sid).build()
    day = dataclasses.replace(day, ticks=[t for t in day.ticks if t.sec <= start * 60 + 120])
    h = OpeningHarness(generate_strategy_code(sid, flat), first_tick=None, error_ends_session=False)
    result = h.run([day])
    assert result.errors == [], (sid, result.errors[:1])
    cut = format_clock(max(start, SESSION_FIRST_MIN)) + ":00"
    assert h.tick_reads(before=cut) == [], (sid, cut, h.tick_reads(before=cut)[:3])


# ---------------------------------------------------------------------------
# the no-chain sentinel: ctx.option_chain(), not ctx.expected_move()
# ---------------------------------------------------------------------------

#: An entry window that opens at 09:31: the first tick (the owner's 09:31) is inside it, so the clock
#: checks never stop the read and the sentinel is the only protection.
WINDOW_0931 = {"signal_type": "time", "STRUCTURE": "pcs", "ENTRY_TIME_START": "09:31", "IV_MAX": 50,
               "IV_SOURCE": "ATM_0DTE"}


@pytest.mark.parametrize("sid", IV_STRATEGIES)
def test_the_iv_does_not_depend_on_expected_move(sid):
    """``ctx.expected_move()`` ``None`` all session (no strategy that traded live has called it, so a
    sentinel on it is unproven): each canonical IV strategy still opens its position at its window start."""
    start, _ = _window(_flat(sid))
    result = Harness(_code(sid), chain=IntradayVolChain(), expected_move_from="16:00").run([_good_session(sid)])
    assert result.errors == [], (sid, result.errors[:1])
    assert [t.opened_at for t in result.trades] == [format_clock(start) + ":00"], (sid, result.trades)


@pytest.mark.parametrize("unquoted", ["raise", "none", "no_mid"])
def test_a_0931_window_trades_when_only_option_chain_says_there_is_no_chain(unquoted):
    """First tick 09:31, no quotes for 10 ticks, only ``ctx.option_chain()`` returning ``None`` meanwhile
    (``ctx.expected_move()`` keeps its value): a window opening at 09:31 reads the IV from the first tick on
    without an error, and enters on the first quoted tick (09:41)."""
    code = generate_strategy_code("t", WINDOW_0931)
    h = OpeningHarness(code, chain=IntradayVolChain(), unquoted_ticks=10, unquoted=unquoted,
                       sentinels=("option_chain",))
    result = h.run([_good_session("ccs_vix_iv_dual_filter")])
    assert result.errors == [] and h.ended == {}, result.errors[:1]
    assert [t.opened_at for t in result.trades] == ["09:41:00"], result.trades
    assert [r.time for r in h.tick_reads() if r.call == "option_chain"][:2] == ["09:31:00", "09:32:00"]


@pytest.mark.parametrize("sid", IV_STRATEGIES)
def test_the_canonical_windows_do_not_rely_on_the_sentinel(sid):
    """No sentinel holds (``ctx.option_chain()`` has a value while the strike and quote calls fail) for the
    first 10 ticks from 09:31: the canonical windows (09:45 and later) open after them, so each strategy
    still opens its position at its window start, with no error."""
    start, _ = _window(_flat(sid))
    h = OpeningHarness(_code(sid), chain=IntradayVolChain(), unquoted_ticks=10, sentinels=())
    result = h.run([_good_session(sid)])
    assert result.errors == [] and h.ended == {}, (sid, result.errors[:1])
    assert [t.opened_at for t in result.trades] == [format_clock(start) + ":00"], (sid, result.trades)


def test_the_residual_a_0931_window_relies_on_the_sentinel():
    """The documented residual (docs/platform_notes.md, section 5.5): if the chain reads fail at 09:31 while
    ``ctx.option_chain()`` still has a value, a window that opens at 09:31 reads into them, and on a platform
    where an error ends the session it loses that session. A window from 09:45 does not."""
    code = generate_strategy_code("t", WINDOW_0931)
    h = OpeningHarness(code, chain=IntradayVolChain(), unquoted_ticks=10, sentinels=())
    result = h.run([_good_session("ccs_vix_iv_dual_filter")])
    assert result.trades == [] and h.ended == {"2025-03-04": "09:31:00"}, (result.trades, h.ended)
    later = generate_strategy_code("t", dict(WINDOW_0931, ENTRY_TIME_START="09:45"))
    h = OpeningHarness(later, chain=IntradayVolChain(), unquoted_ticks=10, sentinels=())
    result = h.run([_good_session("ccs_vix_iv_dual_filter")])
    assert result.errors == [] and [t.opened_at for t in result.trades] == ["09:45:00"], result.trades


@pytest.mark.parametrize("state_mode", ["session", "persist"])
def test_the_chain_list_is_read_until_the_sessions_first_chain(state_mode):
    """``ctx.option_chain()`` builds the whole chain: the IV reads it on every tick until the session's first
    tick with a chain, then no more that session (the strike and quote checks stay on every read). On two
    sessions whose IV stays above IV_MAX all day, ``ctx.state`` kept or not: one call a session, at 09:45,
    while the IV is read on every tick of the window."""
    sid = "ccs_vix_iv_dual_filter"
    h = OpeningHarness(_code(sid), chain=IntradayVolChain(), state_mode=state_mode)
    days = [session(d, [("09:30", 5000.0), ("16:00", 5005.0)], vix=24.0) for d in ("2025-03-04", "2025-03-05")]
    result = h.run(days)
    assert result.errors == [] and result.trades == [], (result.errors[:1], result.trades)
    chains = [(r.date, r.time) for r in h.tick_reads() if r.call == "option_chain"]
    assert chains == [("2025-03-04", "09:45:00"), ("2025-03-05", "09:45:00")], chains
    strikes = [r for r in h.tick_reads() if r.call == "atm_strike"]
    assert len(strikes) == 2 * (959 - 585), len(strikes)


# ---------------------------------------------------------------------------
# the IV read comes last, and only while a position can still open
# ---------------------------------------------------------------------------


def _iv_reads(h) -> list[str]:
    """Times of the IV reads ``on_tick`` made outside a builder (the exits read no strike or chain)."""
    return [r.time for r in h.tick_reads() if r.call in ("option_chain", "atm_strike")]


@pytest.mark.parametrize("sid", ["ccs_iv_rank_breakout", "whisper_iron_condor_narrow_135pm"])
def test_a_failing_cheaper_gate_comes_before_the_iv_read(sid):
    """A day the IV rank (10, under IV_RANK_MIN 30) or the daily SMA (SPX 1 % under it) fails, while the IV
    would pass: no entry, and no chain read in ``on_tick`` all session."""
    day, spx, vix = _good_day(sid)
    if sid == "ccs_iv_rank_breakout":
        lo, hi = md.vix_rank_bounds(252)[day]
        vix = round(lo + 0.10 * (hi - lo), 2)
    else:
        spx = round(md.sma_series(8)[day] * 0.99, 2)
    h = OpeningHarness(_code(sid), chain=IntradayVolChain())
    result = h.run([session(day, [("09:30", spx), ("16:00", spx + 5.0)], vix=vix)])
    assert result.errors == [] and result.trades == [], (sid, result.errors[:1], result.trades)
    assert _iv_reads(h) == [], (sid, _iv_reads(h)[:3])


@pytest.mark.parametrize("sid", IV_STRATEGIES)
def test_no_iv_read_once_the_days_position_has_opened(sid):
    """MAX_DAILY_TRADES 1: the IV is read on the entry tick only; from then on ``on_tick`` manages the
    position and returns before the chain (no IV read beside the open position, ~1,500 steps a tick less)."""
    start, _ = _window(_flat(sid))
    h = OpeningHarness(_code(sid), chain=IntradayVolChain())
    result = h.run([_good_session(sid)])
    assert result.errors == [] and len(result.trades) == 1, (sid, result.errors[:1])
    assert _iv_reads(h) == [format_clock(start) + ":00"] * 2, (sid, _iv_reads(h)[:4])


def test_the_room_check_never_stops_a_later_slot():
    """MAX_DAILY_TRADES 3 with quick profit targets: the IV gate (IV_MAX 200, never binding) opens exactly
    the positions the same definition without it opens, one after another; the check counts the day's
    positions against the slots, so it returns only once all three have opened."""
    sid = "ccs_vix_iv_dual_filter"
    p = dict(_flat(sid), MAX_DAILY_TRADES=3, MINUTES_BETWEEN_POSITIONS=1, PROFIT_TARGET_PCT=5, IV_MAX=200)
    with_iv = generate_strategy_code(sid, p)
    without = generate_strategy_code(sid, {k: v for k, v in p.items() if k not in ("IV_MAX", "IV_SOURCE")})
    assert "    if nt >= 3:  # the day's positions have opened" in with_iv
    day = session("2025-03-04", [("09:30", 5000.0), ("16:00", 4950.0)], vix=16.0)
    key = lambda r: [(t.opened_at, t.exit_at, t.exit_reason) for t in r.trades]
    h = OpeningHarness(with_iv, chain=IntradayVolChain())
    a = h.run([day])
    b = Harness(without, chain=IntradayVolChain()).run([day])
    assert a.errors == [] and b.errors == [] and len(b.trades) == 3 and key(a) == key(b), (key(a), key(b))
    last = b.trades[-1].opened_at
    assert _iv_reads(h) and max(_iv_reads(h)) == last, (_iv_reads(h)[-3:], last)


def test_a_dual_range_plan_counts_its_sides_caps():
    """A dual-range ORB with the ATM IV: the room check counts both sides' positions (one each by default)."""
    p = {"signal_type": "orb_dual_side", "STRUCTURE": "pcs", "LOWER_RANGE_END": "09:40", "LOWER_FIRST_BAR": "09:41",
         "UPPER_RANGE_END": "09:40", "UPPER_FIRST_BAR": "09:41", "ENTRY_TIME_START": "09:31", "IV_MAX": 90,
         "SHORT_PUT_DELTA": 0.25, "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5.0, "IV_SOURCE": "ATM_0DTE"}
    flat = S.import_definition(p["signal_type"], {k: v for k, v in p.items() if k != "signal_type"})
    plan, fatal, _ = analyse_entry(flat, canonical_structure(flat.get("STRUCTURE")))
    assert plan is not None and not fatal and plan.dual, fatal
    room = sum(s.cap for s in plan.dual) if not plan.dual_cap else min(plan.dual_cap, sum(s.cap for s in plan.dual))
    code = generate_strategy_code("t", p)
    assert "    if nt >= %d:  # the day's positions have opened" % room in code
    assert code.index("if nt >= %d:" % room) < code.index("iv = _atm_iv(ctx)")


# ---------------------------------------------------------------------------
# code size: the gate's bytes, and the compact form over the limit
# ---------------------------------------------------------------------------


def test_the_iv_gate_costs_under_3_4_kb():
    """The ATM IV gate (the solve, ``_min``, the clock and room checks, its settings) costs under 3,400 of the
    24,576 bytes, and the solve carries under 200 bytes of comments: its explanations live in
    ``backend/signals/entry.py`` (``ATM_IV_HELPER``), not in every strategy's code."""
    import io
    import tokenize

    sid = "ccs_vix_iv_dual_filter"
    atm = len(_code(sid).encode("utf-8"))
    flat = {k: v for k, v in _flat(sid).items() if k not in ("IV_MAX", "IV_SOURCE")}
    without = len(generate_strategy_code(sid, flat).encode("utf-8"))
    assert 2000 < atm - without < 3400, atm - without
    helper = entry_mod.ATM_IV_HELPER
    notes = sum(len(t.string) for t in tokenize.generate_tokens(io.StringIO(helper).readline)
                if t.type == tokenize.COMMENT)
    assert notes < 200 and helper in _code(sid), notes


def test_code_over_the_limit_with_the_iv_gate_takes_the_compact_form():
    """An ORB iron condor with the ATM IV, a daily SMA and every exit fit the limit with the approximation
    the solve replaced (23,322 bytes); with the solve it is over, so it comes in compact form (the same
    program: no comments inside the functions, indents halved), as code with the pair window does, and
    trades exactly as the commented form."""
    p = {"signal_type": "orb", "STRUCTURE": "ic", "SHORT_PUT_DELTA": 0.2, "SHORT_CALL_DELTA": 0.2,
         "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 10, "LONG_CALL_METHOD": "WIDTH", "LONG_CALL_VALUE": 10,
         "MAX_DAILY_TRADES": 5, "IV_SOURCE": "ATM_0DTE", "IV_MIN": 10, "IV_MAX": 80,
         "DAILY_SMA_DAYS": 8, "DAILY_SMA_MODE": "ABOVE", "DAILY_SMA_PCT": 0.1,
         "PROFIT_TARGET_PCT": 50, "STOP_LOSS_PCT": 200, "EXIT_METHOD": "trailing_profit", "ARM_PCT": 30,
         "TRAIL_PCT": 40, "SHORT_DELTA_STOP": 0.5, "CLOSE_SHORT_ONLY": True, "ITM_STOP_PCT": 0.5,
         "EXIT_TIME": "15:45"}
    commented, size = gen._generate("t", dict(p))
    assert size > gen.MAX_CODE_BYTES and gen.ATM_IV_MARK in commented, size
    code = generate_strategy_code("t", dict(p))
    assert gen.COMPACT_NOTE in code and code == gen.compact_code(commented)
    assert len(code.encode("utf-8")) <= gen.MAX_CODE_BYTES
    sc = next(sc for sc in S.scenarios(S.read_definition("t", dict(p))) if sc.default_market and not sc.no_trades)
    day = sc.build()
    key = lambda r: [(t.label, t.opened_at, t.leg_tuples, t.exit_at, t.exit_reason) for t in r.trades]
    a, b = Harness(code).run([day]), Harness(commented).run([day])
    assert a.errors == [] and len(a.trades) >= 1 and key(a) == key(b), (a.errors[:1], key(a), key(b))
    # (code over the limit without the gate or the pair window is still refused: test_strategy_bundled,
    # test_strategy_daily_rsi)


# ---------------------------------------------------------------------------
# None, never an error
# ---------------------------------------------------------------------------


def _iv_code(**extra) -> str:
    return generate_strategy_code("t", dict({"signal_type": "time", "STRUCTURE": "pcs", "IV_MAX": 50,
                                             "IV_SOURCE": "ATM_0DTE"}, **extra))


class _NoChainYet(Harness):
    """``ctx.option_chain()`` is ``None`` (no chain on this tick) while ``ctx.expected_move()`` has a value
    and ``ctx.atm_strike()`` / ``ctx.option()`` fail: a read that passes the sentinel is an error."""

    def py_chain(self):
        return None

    def py_atm_strike(self):
        raise RuntimeError("ctx.atm_strike: no 0DTE quotes yet")

    def py_option(self, strike, option_type):
        raise RuntimeError("ctx.option: no 0DTE quotes yet")


def test_a_missing_chain_strike_or_quote_is_no_iv_not_an_error():
    code = _iv_code()
    iv = lambda h, **kw: h.evaluate("_atm_iv(ctx)", **dict({"at": "10:00", "spx": 5000.0}, **kw))
    assert iv(Harness(code)) is not None
    # no chain on the tick (ctx.option_chain() documented "None when the tick has no chain data"), while
    # the strike and quote calls fail and ctx.expected_move() has a value: the sentinel stops the read
    assert iv(_NoChainYet(code)) is None
    # ... and ctx.expected_move() has no part in it: None all day, the IV is still read
    assert iv(Harness(code, expected_move_from="16:00")) is not None
    # no SPX print
    assert iv(Harness(code), spx=None) is None
    # the ATM strike is not listed: ctx.option returns None
    assert iv(Harness(code, chain=BlackScholesChain(listed=lambda k, t, spx: k != 5000))) is None
    # quotes at or below the straddle's intrinsic value, or above anything a volatility gives
    for c, p in ((0.0, 0.0), (2.0, 0.0), (6000.0, 6000.0)):
        h = Harness(code, chain=ScriptedChain(mids={(5000, "call"): c, (5000, "put"): p}))
        assert iv(h, spx=5002.0) is None, (c, p)
    # under a minute to the close
    assert iv(Harness(code), at="15:59:30") is None and iv(Harness(code), at="15:59:00") is not None


@pytest.mark.parametrize("close_type", ["string", "none"])
def test_without_a_clock_close_the_minutes_come_from_minutes_to_close(close_type):
    """``ctx.session_close()`` without ``.hour``: whole minutes from ``ctx.minutes_to_close()`` (the fallback)."""
    code = _iv_code()
    h = Harness(code, session_close_type=close_type)
    k = 5000
    c = h.chain_model.quote(5001.0, 330, 16.0, k, "call")["mid"]
    p = h.chain_model.quote(5001.0, 330, 16.0, k, "put")["mid"]
    got = h.evaluate("_atm_iv(ctx)", at="10:29:30", spx=5001.0)
    assert got == pytest.approx(atm_iv_reference(5001.0, k, c + p, 330.0), abs=1e-6)


# ---------------------------------------------------------------------------
# the convention
# ---------------------------------------------------------------------------


def _iv_at(code: str, spot: float, strike: int, call: float, put: float, at: str, close: str = "16:00"):
    """``_atm_iv`` with the ATM quotes scripted, and the straddle price it read."""
    h = Harness(code, chain=ScriptedChain(mids={(strike, "call"): call, (strike, "put"): put}))
    got = h.evaluate("_atm_iv(ctx)", at=at, spx=spot)
    return got, call + put


def _cases():
    """(spot, ATM strike, call mid, put mid, time): spot on and off the strike (up to half a 5-point step),
    from the open to the last minute, from very low to very high volatilities, quotes on the tick grid."""
    out = []
    for spot in (3000.0, 5000.0, 5002.4, 4997.5, 6987.6, 7349.16):
        k = int(round(spot / 5.0)) * 5
        for at in ("09:31:00", "09:45:00", "11:17:42", "13:00:00", "15:30:00", "15:55:15", "15:59:00"):
            mins = (16 * 3600 - _sec(at)) / 60.0
            for sigma in (0.06, 0.16, 0.35, 0.8, 2.5):
                w = sigma * math.sqrt(mins / 525600.0)
                d1 = math.log(spot / k) / w + w / 2.0
                n = lambda x: 0.5 * math.erfc(-x / math.sqrt(2.0))
                call = spot * n(d1) - k * n(d1 - w)
                put = call - (spot - k)
                tick = lambda v: round(round(v / (0.10 if v >= 3.0 else 0.05)) * (0.10 if v >= 3.0 else 0.05), 2)
                c, p = max(tick(call), 0.05), max(tick(put), 0.05)
                out.append((spot, k, c, p, at, mins))
    return out


def test_the_iv_is_the_black_scholes_iv_of_the_atm_straddle_on_calendar_time():
    """WhisperTrades' convention: the helper's IV equals an independent Black-Scholes solve (bisection,
    ``math.erfc``) of the ATM straddle mid with the real spot and strike and the actual time to the close in
    calendar years, to 1e-6 IV points, on 210 cases (on and off the strike, 09:31 to 15:59, IV 6 % to 250 %)."""
    code = _iv_code()
    worst, n = 0.0, 0
    for spot, k, c, p, at, mins in _cases():
        got, q = _iv_at(code, spot, k, c, p, at)
        want = atm_iv_reference(spot, k, q, mins)
        assert (got is None) == (want is None), (spot, k, c, p, at, got, want)
        if want is not None:
            n += 1
            worst = max(worst, abs(got - want))
    assert n > 150 and worst < 1e-6, (n, worst)


def test_the_time_is_seconds_to_the_session_close():
    """Seconds count (15:00:30 is 59.5 minutes to the close), and a half-day closes at 13:00."""
    code = _iv_code()
    h = Harness(code, chain=ScriptedChain(mids={(5000, "call"): 4.1, (5000, "put"): 3.6}))
    assert h.evaluate("_atm_iv(ctx)", at="15:00:30", spx=5001.0) == pytest.approx(
        atm_iv_reference(5001.0, 5000, 7.7, 59.5), abs=1e-6)
    s = session("2025-11-28", 5001.0, close="13:00", start="12:00", end="12:01")
    half = Harness(code, chain=ScriptedChain(mids={(5000, "call"): 4.1, (5000, "put"): 3.6}))
    half._session, half._tick, half._tick_index = s, s.ticks[0], 0
    half._eval("_session_reset(True)")
    half._eval("_ensure_session(ctx)")  # as on_tick does first
    assert half._eval("_atm_iv(ctx)") == pytest.approx(atm_iv_reference(5001.0, 5000, 7.7, 60.0), abs=1e-6)


def test_the_intrinsic_value_of_the_nearest_strike_is_priced():
    """SPX between strikes late in the session: the IV is the chain's volatility (the straddle's intrinsic
    value is priced), where the straddle / (0.7979 x SPX x sqrt(t)) approximation read 14 % high at 15:30."""
    code = _iv_code()
    chain = BlackScholesChain(snap_mids=False)
    h = Harness(code, chain=chain)
    got = h.evaluate("_atm_iv(ctx)", at="15:30", spx=5002.4, vix=12.0)
    assert got == pytest.approx(12.0, abs=1e-3)  # the quotes carry 4 decimals
    c = chain.quote(5002.4, 30, 12.0, 5000, "call")["mid"]
    p = chain.quote(5002.4, 30, 12.0, 5000, "put")["mid"]
    approx = (c + p) / (0.7978845608 * 5002.4 * math.sqrt(30 / 525600.0)) * 100.0
    assert approx > 1.13 * 12.0


def test_the_solve_converges_within_its_step_cap():
    """Newton from the inflection point: on tick-rounded ATM quotes at most 8 steps (cap ATM_IV_MAX_STEPS
    20); a cap too small to converge gives no IV rather than a rough one."""
    cap = entry_mod.ATM_IV_MAX_STEPS
    assert cap == 20
    code = _iv_code()
    tight = code.replace("for i in range(%d):\n        d = lg" % cap, "for i in range(1):\n        d = lg")
    assert tight != code
    spot, k, c, p, at, mins = 5002.4, 5000, 3.9, 1.5, "15:30:00", 30.0
    assert _iv_at(code, spot, k, c, p, at)[0] == pytest.approx(atm_iv_reference(spot, k, c + p, mins), abs=1e-6)
    assert _iv_at(tight, spot, k, c, p, at)[0] is None


# ---------------------------------------------------------------------------
# the scale: about 2.2 x the VIX on realistic quotes
# ---------------------------------------------------------------------------


def test_on_the_plain_chain_the_iv_is_the_vix_and_on_the_intraday_chain_2_2_x():
    code = _iv_code()
    for vix in (12.0, 16.0, 30.0):
        plain = Harness(code, chain=BlackScholesChain(snap_mids=False)).evaluate("_atm_iv(ctx)", at="10:00",
                                                                                spx=5001.3, vix=vix)
        intraday = Harness(code, chain=IntradayVolChain(snap_mids=False)).evaluate("_atm_iv(ctx)", at="10:00",
                                                                                  spx=5001.3, vix=vix)
        # (the quotes carry 4 decimals)
        assert plain == pytest.approx(vix, abs=1e-3) and intraday == pytest.approx(2.2 * vix, abs=1e-3)


@pytest.mark.parametrize("sid,inside,outside", [
    ("ccs_vix_iv_dual_filter", 22.0, 23.5),          # IV_MAX 50: IV about 48.4 / 51.7; VIX_MAX 25 passes both
    ("whisper_iron_condor_narrow_135pm", 16.5, 17.2),  # IV_MAX 37: IV about 36.3 / 37.8; VIX_MAX 23 passes both
])
def test_the_canonical_iv_caps_bind_on_the_real_scale(sid, inside, outside):
    """On the realistic chain the canonical IV caps bind where the VIX caps do not (each session under the
    unquoted opening)."""
    day, spx, _ = _good_day(sid)
    runs = {}
    for vix in (inside, outside):
        h = OpeningHarness(_code(sid), chain=IntradayVolChain(), unquoted_ticks=10)
        result = h.run([session(day, [("09:30", spx), ("16:00", spx + 5.0)], vix=vix)])
        assert result.errors == [], result.errors[:1]
        runs[vix] = result.trades
    assert len(runs[inside]) == 1 and runs[outside] == [], runs


# ---------------------------------------------------------------------------
# exits are unaffected
# ---------------------------------------------------------------------------


PATHS = {
    "rally": [("09:30", 5000.0), ("09:50", 5000.0), ("11:30", 5060.0), ("16:00", 5070.0)],
    "drift_down": [("09:30", 5000.0), ("16:00", 4970.0)],
    "late_rally": [("09:30", 5000.0), ("10:30", 4995.0), ("12:00", 5000.0), ("14:00", 5045.0), ("16:00", 5050.0)],
}


@pytest.mark.parametrize("path", sorted(PATHS))
def test_exits_of_open_positions_are_unaffected(path):
    """The dual filter with its entry window closing at 10:00 exits exactly as the same definition without
    the ATM IV gate (same position, same exit time, reason and cost), also after the window and under the
    unquoted opening: the window check only stops entries, ``_manage`` runs before it on every tick."""
    sid = "ccs_vix_iv_dual_filter"
    with_iv = _code(sid, ENTRY_TIME_END="10:00")
    flat = {k: v for k, v in _flat(sid).items() if k not in ("IV_MAX", "IV_SOURCE")}
    without = generate_strategy_code(sid, dict(flat, ENTRY_TIME_END="10:00"))
    assert "_atm_iv" in with_iv and "_atm_iv" not in without
    body = with_iv[with_iv.index("def on_tick(ctx):"):]
    assert body.index("_manage(ctx, t)") < body.index("if _min(ctx) < 585:") < body.index("iv = _atm_iv(ctx)")
    day = session("2025-03-04", PATHS[path], vix=16.0)
    key = lambda r: [(t.opened_at, t.leg_tuples, t.fill_price, t.exit_at, t.exit_reason, t.exit_cost)
                     for t in r.trades]
    plain = Harness(without).run([day])
    assert plain.errors == [] and len(plain.trades) == 1
    for h in (Harness(with_iv), OpeningHarness(with_iv, unquoted_ticks=10)):
        result = h.run([day])
        assert result.errors == [] and key(result) == key(plain), (path, key(result), key(plain))
