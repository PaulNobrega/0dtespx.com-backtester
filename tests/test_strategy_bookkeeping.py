"""Multi-position and per-session bookkeeping of generated strategies.

Regressions covered:

* ENTRY-12 / EXIT-8 / ORB-15 -- ``MAX_DAILY_TRADES > 1`` could never open a
  second position (one constant ``primary`` label is a per-session latch) and
  re-entries would have been managed against the first trade's premium.
* ENTRY-24 -- per-session state (day high/low, slot status, per-label records,
  indicator seeds) was never reset; the code must behave identically whether
  or not the platform keeps ``ctx.state`` between sessions and whether or not
  it calls ``on_session_start``.
"""

from __future__ import annotations

import re

import pytest

pytest.importorskip("starlark")

from starlark_harness import Harness, flat_session, session  # noqa: E402

from backend.param_catalog import definition_warnings, validate_definition  # noqa: E402
from backend.signals.entrymodels import STRUCTURES  # noqa: E402
from backend.starlark_gen import StrategyDefinitionError, generate_strategy_code, slot_labels  # noqa: E402


def _code(**params) -> str:
    definition = {"signal_type": "time", "STRUCTURE": "pcs", "PROFIT_TARGET_PCT": 50, **params}
    return generate_strategy_code("t_book", definition)


def _minutes(hhmm: str) -> int:
    """Minutes since midnight of ``HH:MM`` or ``HH:MM:SS``."""
    h, m = (int(x) for x in hhmm.split(":")[:2])
    return h * 60 + m


def _decided(result, trade) -> str:
    """The reason the position's exit was decided (its ``exit`` log; the close itself is a limit at the
    natural price, which the harness reports as a take_profit fill), or how the harness ended it."""
    for e in result.logs("exit"):
        if e["date"] == trade.date and e["fields"].get("trade") == trade.label:
            return e["fields"]["reason"]
    return trade.exit_reason


# ---------------------------------------------------------------------------
# multiple positions per day
# ---------------------------------------------------------------------------


def test_max_daily_trades_two_opens_two_positions_with_their_own_state():
    result = Harness(_code(MAX_DAILY_TRADES=2)).run([flat_session("2025-03-04")])
    assert result.errors == []
    first, second = result.trades
    assert (first.label, second.label) == ("primary", "primary_2")
    # Sequential (WhisperTrades): the second opens only after the first is done.
    assert _decided(result, first) == "profit_target"
    assert _minutes(second.opened_at) >= _minutes(first.exit_at)
    # Each position is managed against its own fill: its 50 % target is half of its own credit.
    entries = result.states["2025-03-04"]["entries"]
    assert entries["primary"]["premium"] == first.fill_price
    assert entries["primary_2"]["premium"] == second.fill_price
    # the only orders are the exits' closes, placed on the tick each exit is decided
    assert [e["time"] for e in result.kinds("take_profit_order")] == [e["time"] for e in result.logs("exit")]
    for trade in (first, second):
        assert _decided(result, trade) in ("profit_target", "settlement"), _decided(result, trade)
        if _decided(result, trade) == "profit_target":
            # the first tick at the target at the natural price, closed there (quotes on the tick grid)
            assert trade.pnl_per_share >= 0.5 * trade.fill_price - 1e-9
            assert trade.pnl_per_share < 0.5 * trade.fill_price + 0.05


def test_second_position_opens_only_while_the_signal_holds_after_the_cooldown():
    """ORB day with two breakouts: after the cooldown the second slot waits for the signal.

    WhisperTrades sequential-bot semantics: slot 2 may open once slot 1 is
    finished and MINUTES_BETWEEN_POSITIONS have passed, *if the entry signal
    holds then*. Here the price is back inside the range when the cooldown
    ends, so slot 2 opens on the second breakout; while one breakout
    persists, slot 2 re-enters right at the cooldown end (second scenario).
    """
    code = generate_strategy_code("t_orb2", {
        "signal_type": "orb", "STRUCTURE": "pcs", "MAX_DAILY_TRADES": 2, "PROFIT_TARGET_PCT": 30,
        "ORB_RANGE_END": "10:00", "ORB_DIRECTION": "UP", "ENTRY_TIME_END": "15:00",
        "MINUTES_BETWEEN_POSITIONS": 60,
    })
    path = [("09:30", 5000), ("10:00", 5002), ("10:30", 5012), ("11:00", 4996),
            ("12:30", 4998), ("13:00", 5015), ("16:00", 5015)]
    result = Harness(code).run([session("2025-03-04", path)])
    assert result.errors == []
    assert [t.label for t in result.trades] == ["primary", "primary_2"]
    first, second = result.trades
    assert _minutes(first.opened_at) < _minutes("10:30")           # first breakout
    assert _minutes(second.opened_at) >= _minutes("12:40")         # second breakout, not the cooldown end
    assert len({tuple(t.leg_tuples) for t in result.trades}) == 2  # priced at their own time
    # one breakout that persists: no second breakout is needed after the cooldown
    held = [("09:30", 5000), ("10:00", 5002), ("10:30", 5012), ("12:00", 5020), ("16:00", 5025)]
    again = Harness(code).run([session("2025-03-04", held)])
    assert again.errors == []
    first, second = again.trades
    assert _minutes(second.opened_at) - _minutes(first.exit_at) == 60


def test_minutes_between_positions_is_a_cooldown_after_the_close():
    result = Harness(_code(MAX_DAILY_TRADES=3, MINUTES_BETWEEN_POSITIONS=30)).run([flat_session("2025-03-04")])
    assert result.errors == []
    trades = result.trades
    assert [t.label for t in trades] == ["primary", "primary_2", "primary_3"]
    for prev, nxt in zip(trades, trades[1:]):
        gap = _minutes(nxt.opened_at) - _minutes(prev.exit_at)
        assert 30 <= gap <= 31


_GATED = {"signal_type": "time", "STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.3, "PROFIT_TARGET_PCT": 30,
          "MAX_DAILY_TRADES": 2, "MINUTES_BETWEEN_POSITIONS": 30, "VIX_MAX": 20, "ENTRY_TIME_END": "15:00"}
_GATED_PATH = [("09:30", 5000), ("09:45", 5000), ("10:30", 5030), ("16:00", 5030)]


@pytest.mark.parametrize("step_s,end", [(60, "16:00"), (1, "12:01")])
def test_cooldown_counts_from_the_exit_while_an_entry_filter_is_closed(step_s, end):
    """ENTRY-12 / ORB-15 rework: the cooldown was stamped when the entry gates
    next passed, so a filter closed at exit time stretched the gap to
    (filter closed + MINUTES_BETWEEN_POSITIONS). Here the first trade exits
    near 10:05, VIX is above VIX_MAX from 09:50 to 12:00, and the cooldown
    (30 min) has long run out when the filter reopens: the second position
    opens on the first tick the filter passes again, 12:00, not 12:30."""
    vix = [("09:30", 15), ("09:50", 15), ("09:50:01", 25), ("11:59:59", 25), ("12:00", 15), ("16:00", 15)]
    code = generate_strategy_code("t_cool", _GATED)
    result = Harness(code).run([session("2025-03-04", _GATED_PATH, vix=vix, step_s=step_s, end=end)])
    assert result.errors == []
    first, second = result.trades
    assert _decided(result, first) == "profit_target" and _minutes(first.exit_at) < _minutes("10:30")
    assert (second.label, second.opened_at) == ("primary_2", "12:00:00")
    # the finish time was stamped at the exit, before the gate reopened
    done = result.states["2025-03-04"]["slot_done"]["primary"]
    assert done // 60 - _minutes(first.exit_at) in (0, 1)


def test_cooldown_still_applies_when_the_filter_reopens_inside_it():
    vix = [("09:30", 15), ("10:10", 15), ("10:10:01", 25), ("10:20", 25), ("10:20:01", 15), ("16:00", 15)]
    code = generate_strategy_code("t_cool", _GATED)
    result = Harness(code).run([session("2025-03-04", _GATED_PATH, vix=vix)])
    assert result.errors == []
    first, second = result.trades
    assert 30 <= _minutes(second.opened_at) - _minutes(first.exit_at) <= 31


def test_positions_never_overlap_and_never_exceed_the_cap():
    for cap in (1, 2, 4):
        result = Harness(_code(MAX_DAILY_TRADES=cap)).run([flat_session("2025-03-04"), flat_session("2025-03-05")])
        assert result.errors == []
        for day in ("2025-03-04", "2025-03-05"):
            trades = result.on(day)
            assert 1 <= len(trades) <= cap
            assert [t.label for t in trades] == slot_labels(cap)[: len(trades)]
            for prev, nxt in zip(trades, trades[1:]):
                assert _minutes(nxt.opened_at) >= _minutes(prev.exit_at)


def test_slot_labels_are_constant_and_unique_at_their_call_sites():
    code = _code(MAX_DAILY_TRADES=5)
    labels = re.findall(r'ctx\.open_trade\("([^"]+)", build_pcs\)', code)
    assert labels == ["primary", "primary_2", "primary_3", "primary_4", "primary_5"]
    assert len(code.encode("utf-8")) <= 24 * 1024


@pytest.mark.parametrize("bad", [0, 6, 2.5, "two", float("inf"), True])
def test_max_daily_trades_outside_one_to_five_is_rejected(bad):
    with pytest.raises(StrategyDefinitionError, match="MAX_DAILY_TRADES"):
        _code(MAX_DAILY_TRADES=bad)


@pytest.mark.parametrize("bad", [-5, "soon", float("nan")])
def test_negative_or_unreadable_cooldown_is_rejected(bad):
    with pytest.raises(StrategyDefinitionError, match="MINUTES_BETWEEN_POSITIONS"):
        _code(MAX_DAILY_TRADES=2, MINUTES_BETWEEN_POSITIONS=bad)


@pytest.mark.parametrize("signal_type", ["time", "orb"])
def test_a_cooldown_with_one_position_a_day_is_reported_and_not_emitted(signal_type):
    """Residual: MINUTES_BETWEEN_POSITIONS with one slot was a silent no-op (and a dead constant)."""
    base = {"signal_type": signal_type, "STRUCTURE": "pcs", "PROFIT_TARGET_PCT": 50}
    one = dict(base, MINUTES_BETWEEN_POSITIONS=30)
    assert validate_definition(one) == []
    (warning,) = [w for w in definition_warnings(one) if "MINUTES_BETWEEN_POSITIONS" in w]
    assert "no effect with MAX_DAILY_TRADES=1" in warning
    assert definition_warnings(dict(one, MAX_DAILY_TRADES=1)) == [warning]
    # the generated code has no cooldown constant, and it is the code without the setting
    code = generate_strategy_code("t_book", one)
    assert "MIN_ENTRY_GAP" not in code and "MAX_TRADES = 1" in code
    def logic(text):  # without the "# Generated:" clock line (generations may straddle a second)
        return "\n".join(ln for ln in text.splitlines() if not ln.startswith("# Generated:"))

    assert logic(code) == logic(generate_strategy_code("t_book", base))
    # an explicit 0, or two positions a day, are not reported
    assert definition_warnings(dict(base, MINUTES_BETWEEN_POSITIONS=0)) == []
    two = dict(one, MAX_DAILY_TRADES=2)
    assert not [w for w in definition_warnings(two) if "MINUTES_BETWEEN_POSITIONS" in w]
    assert "MIN_ENTRY_GAP = 30" in generate_strategy_code("t_book", two)


def test_unfilled_or_cancelled_callbacks_and_duplicates_are_harmless():
    code = _code(MAX_DAILY_TRADES=2)
    base = Harness(code).run([flat_session("2025-03-04")])
    dup = Harness(code, duplicate_callbacks=True).run([flat_session("2025-03-04")])
    none = Harness(code, deliver_fill_callbacks=False).run([flat_session("2025-03-04")])
    for result in (dup, none):
        assert result.errors == []
        assert [(t.label, t.opened_at, t.exit_at, t.exit_reason) for t in result.trades] == \
               [(t.label, t.opened_at, t.exit_at, t.exit_reason) for t in base.trades]


# ---------------------------------------------------------------------------
# per-session state
# ---------------------------------------------------------------------------

_MODES = [
    {"state_mode": "session", "call_session_start": True},
    {"state_mode": "session", "call_session_start": False},
    {"state_mode": "persist", "call_session_start": True},
    {"state_mode": "persist", "call_session_start": False},
]


def _two_days():
    return [
        session("2025-03-04", [("09:30", 5000), ("12:00", 5040), ("16:00", 5020)]),
        session("2025-03-05", [("09:30", 4950), ("12:00", 4930), ("16:00", 4940)]),
    ]


@pytest.mark.parametrize("structure", ["pcs", "ic", "put_debit_spread"])
def test_results_do_not_depend_on_state_persistence_or_session_start(structure):
    # MOVE_FROM_TODAY_LOW makes the strategy track the session high/low (it is
    # only tracked when a gate reads it), so their reset is checked as well.
    code = generate_strategy_code("t_modes", {
        "signal_type": "time", "STRUCTURE": structure, "MAX_DAILY_TRADES": 2, "PROFIT_TARGET_PCT": 50,
        "MOVE_FROM_TODAY_LOW": 0.01,
    })
    outcomes = []
    for mode in _MODES:
        result = Harness(code, **mode).run(_two_days())
        assert result.errors == [], mode
        assert result.on("2025-03-05"), "no trade on day 2 under %s" % mode
        day2 = result.states["2025-03-05"]
        assert day2["day"] == "2025-03-05"
        # Day 1 state does not leak into day 2.
        assert day2["day_high"] <= 4950 + 1e-9
        assert set(day2["entries"]) <= {"primary", "primary_2"}
        assert all(set(rec) == {"premium", "entry_sec"} and rec["entry_sec"] >= 9 * 3600 + 30 * 60
                   for rec in day2["entries"].values())
        outcomes.append([(t.date, t.label, t.opened_at, t.leg_tuples, t.exit_at, t.exit_reason)
                         for t in result.trades])
    assert all(o == outcomes[0] for o in outcomes)


def test_orb_range_and_streaks_reset_each_session_even_when_state_persists():
    code = generate_strategy_code("t_orb", {
        "signal_type": "orb", "STRUCTURE": "pcs", "ORB_RANGE_END": "10:00", "ORB_DIRECTION": "UP",
    })
    days = [
        session("2025-03-04", [("09:30", 5000), ("10:00", 5002), ("10:30", 5020), ("16:00", 5020)]),
        session("2025-03-05", [("09:30", 4900), ("10:00", 4902), ("10:30", 4920), ("16:00", 4920)]),
    ]
    a = Harness(code, state_mode="persist", call_session_start=False).run(days)
    b = Harness(code, state_mode="session").run(days)
    assert a.errors == [] and b.errors == []
    assert a.states["2025-03-05"]["orb_high"] == b.states["2025-03-05"]["orb_high"] < 4910
    assert [t.opened_at for t in a.trades] == [t.opened_at for t in b.trades]
    assert len(a.on("2025-03-05")) == 1


_MODEL_PARAMS = {
    "time": {},
    "orb": {"ORB_RANGE_END": "10:00"},
    "orb_fade": {},
    "orb_dual_side": {"ENABLE_LOWER": True, "ENABLE_UPPER": True, "LOWER_FIRST_BAR": "10:10",
                      "UPPER_FIRST_BAR": "10:05", "LOWER_RANGE_END": "10:00", "UPPER_RANGE_END": "10:00"},
    "trend": {"EMA_ENABLED": True, "EMA_PRICE_MODE": "EMA_CROSS_UP", "SMA_ENABLED": True,
              "SMA_PRICE_MODE": "SMA_CROSS_DOWN", "RSI_ENABLED": True, "RSI_MODE": "ABOVE_LEVEL"},
    # the ORB_TIME_* / ORB_HIGH_PCT spellings of the orb range and padding
    "custom_orb": {"ORB_TIME_START": "09:31", "ORB_TIME_END": "10:00", "ORB_HIGH_PCT": 0.2},
}


_METHOD_PARAMS = {
    "standard": {"CLOSE_SHORT_ONLY": True, "SELL_ABANDONED_LONG": True},
    "trailing_profit": {"ARM_PCT": 25, "TRAIL_PCT": 10},
    "graduated_sl": {"GRADUATED_SL": "(30,-150),(60,-100)"},
}


@pytest.mark.parametrize("model", sorted(_MODEL_PARAMS))
@pytest.mark.parametrize("method", ["standard", "trailing_profit", "graduated_sl"])
def test_every_state_key_is_reset_each_session(model, method):
    """Seed every key you read (platform rule) -- and reset it per session."""
    params = {"signal_type": "orb" if model == "custom_orb" else model, "STRUCTURE": "ic",
              "EXIT_METHOD": method, "MAX_DAILY_TRADES": 3, **_MODEL_PARAMS[model],
              # every exit a method can use, so every exit state key is exercised
              # (a trailing/graduated method without its parameters is refused)
              "PROFIT_TARGET_PCT": 50, "STOP_LOSS_PCT": 200, "STOP_SENSITIVITY": "PATIENT",
              "SHORT_DELTA_STOP": 0.45, "TIME_STOP_MINUTES": 120, **_METHOD_PARAMS[method]}
    code = generate_strategy_code("t_keys", params)
    reset = code[code.index("def _reset_session"):code.index("def _ensure_session")]
    assert "    s = ctx.state\n" in reset  # the reset writes through this alias
    seeded = set(re.findall(r'\bs\["([A-Za-z0-9_]+)"\] = ', reset))
    used = set(re.findall(r'ctx\.state(?:\.get)?[\[(]"([A-Za-z0-9_]+)"', code))
    assert used <= seeded
    assert "def on_session_start(ctx):\n    _reset_session(ctx)" in code
    # No per-label keys stored at the top level of ctx.state any more.
    assert 'ctx.state["st_' not in code and "ctx.state[t.label]" not in code
    assert "ctx.state.get(trade.label)" not in code


@pytest.mark.parametrize("structure", sorted(STRUCTURES))
def test_two_sessions_run_cleanly_for_every_structure(structure):
    code = generate_strategy_code("t_two", {"signal_type": "time", "STRUCTURE": structure, "MAX_DAILY_TRADES": 2})
    result = Harness(code, state_mode="persist", call_session_start=False).run(_two_days())
    assert result.errors == []
    assert result.on("2025-03-04") and result.on("2025-03-05")


def test_slots_work_the_same_with_one_second_ticks():
    """The platform ticks every second; slot spacing must not depend on it. (The 10 % target at the
    natural price closes the first position near 11:05 on this flat day.)"""
    code = _code(MAX_DAILY_TRADES=2, PROFIT_TARGET_PCT=10, MINUTES_BETWEEN_POSITIONS=10,
                 ENTRY_TIME_START="09:45", ENTRY_TIME_END="11:30")
    fine = Harness(code).run([session("2025-03-04", 5000.0, step_s=1, end="11:45")])
    coarse = Harness(code).run([session("2025-03-04", 5000.0, step_s=60, end="11:45")])
    assert fine.errors == [] and coarse.errors == []
    assert [t.label for t in fine.trades] == [t.label for t in coarse.trades] == ["primary", "primary_2"]
    first, second = fine.trades
    assert 10 <= _minutes(second.opened_at) - _minutes(first.exit_at) <= 11
