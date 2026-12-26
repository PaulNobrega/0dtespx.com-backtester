"""Self-tests of the mock-ctx harness (tests/starlark_harness.py).

The behavioural strategy tests are only as good as the harness, so its
modelled platform semantics are pinned here with small hand-written
strategies: the per-session label latch, builder purity, resting
take-profit / stop orders, close_trade, settlement, state modes and the
pricing model.
"""

from __future__ import annotations

import pytest

pytest.importorskip("starlark")

from starlark_harness import BlackScholesChain, Harness, flat_session, session, snap_to_tick  # noqa: E402

_PCS = '''
PLATFORM_ENTRY_WINDOW = {"start": "09:45", "end": "15:00"}

def build(ctx):
    k = ctx.find_strike_by_delta("put", 0.20)
    if k == None:
        return None
    s = ctx.option(k, "put")
    l = ctx.option(k - 5, "put")
    if s == None or l == None:
        return None
    credit = s.mid - l.mid
    if ctx.cmp(credit, 0.0) <= 0:
        return None
    return [[ctx.leg(s, "sell", 1), ctx.leg(l, "buy", 1)], ctx.snap_to_tick(credit), "credit"]
'''


def _strategy(body: str) -> str:
    return _PCS + "\n" + body


def test_snap_and_pricing_model():
    assert snap_to_tick(1.02) == 1.0 and snap_to_tick(1.03) == 1.05 and snap_to_tick(3.04) == 3.0
    chain = BlackScholesChain()
    puts = [chain.quote(5000, 300, 16, k, "put") for k in (4950, 4975, 5000)]
    assert puts[0]["mid"] < puts[1]["mid"] < puts[2]["mid"]
    assert 0 > puts[0]["delta"] > puts[1]["delta"] > puts[2]["delta"] > -1
    assert chain.quote(5000, 300, 16, 4972, "put") is None          # not on the 5-point grid
    assert all(abs(snap_to_tick(q["mid"]) - q["mid"]) < 1e-9 for q in puts)


def test_label_is_a_per_session_latch():
    code = _strategy('''
def on_tick(ctx):
    ctx.open_trade("a", build)
    ctx.open_trade("a", build)
''')
    result = Harness(code).run([flat_session("2025-03-04"), flat_session("2025-03-05")])
    assert result.errors == []
    assert [(t.date, t.label, t.opened_at) for t in result.trades] == [
        ("2025-03-04", "a", "09:45:00"), ("2025-03-05", "a", "09:45:00")]
    assert result.trades[0].exit_reason == "settlement"


def test_builders_are_pure_and_open_trade_only_runs_in_on_tick():
    impure = _PCS.replace('    k = ctx.find_strike_by_delta("put", 0.20)',
                          '    ctx.log("x")\n    k = ctx.find_strike_by_delta("put", 0.20)')
    result = Harness(impure + "\ndef on_tick(ctx):\n    ctx.open_trade(\"a\", build)\n").run([flat_session("2025-03-04")])
    assert result.trades == [] and any("builders are pure" in e for e in result.errors)
    code = _strategy('''
def on_session_start(ctx):
    ctx.open_trade("a", build)

def on_tick(ctx):
    pass
''')
    result = Harness(code).run([flat_session("2025-03-04")])
    assert result.trades == [] and any("called from on_session_start" in e for e in result.errors)


def test_take_profit_rests_and_fills_and_fill_callback_fires():
    code = _strategy('''
def on_session_start(ctx):
    ctx.state["fills"] = 0
    ctx.state["placed"] = False

def on_order_filled(ctx, order):
    if order.status == "filled":
        ctx.state["fills"] = ctx.state["fills"] + 1

def on_tick(ctx):
    ctx.open_trade("a", build)
    for t in ctx.trades():
        if t.status == "open" and not ctx.state["placed"]:
            legs = [ctx.leg(p.instrument, "buy" if p.direction == "short" else "sell", p.quantity) for p in t.legs]
            if ctx.take_profit_order(t, legs, ctx.snap_to_tick(t.entry_fill_price * 0.5), "debit") != None:
                ctx.state["placed"] = True
''')
    result = Harness(code).run([flat_session("2025-03-04")])
    assert result.errors == []
    (trade,) = result.trades
    assert trade.exit_reason == "take_profit" and trade.status == "closed"
    assert trade.exit_cost <= snap_to_tick(trade.fill_price * 0.5) + 1e-9
    assert result.states["2025-03-04"]["fills"] == 2                 # entry + target
    assert trade.pnl_per_share > 0


def test_stop_order_ends_stopped_and_close_trade_fills_at_mid():
    code = _strategy('''
def on_tick(ctx):
    ctx.open_trade("a", build)
    for t in ctx.trades():
        if t.status == "open" and ctx.cmp(ctx.net_mid(t.legs), t.entry_fill_price * 2.0) >= 0:
            legs = [ctx.leg(p.instrument, "buy" if p.direction == "short" else "sell", p.quantity) for p in t.legs]
            ctx.stop_loss_order(t, legs, ctx.snap_to_tick(t.entry_fill_price * 2.0), "debit")
''')
    crash = session("2025-03-04", [("09:30", 5000), ("10:00", 5000), ("11:00", 4960), ("16:00", 4960)])
    result = Harness(code).run([crash])
    (trade,) = result.trades
    assert trade.status == "stopped" and trade.exit_reason == "stop_loss"

    code = _strategy('''
def on_tick(ctx):
    ctx.open_trade("a", build)
    if ctx.minutes_to_close() <= 60:
        for t in ctx.trades():
            if t.status == "open":
                ctx.close_trade(t, "late")
''')
    result = Harness(code).run([flat_session("2025-03-04")])
    (trade,) = result.trades
    assert trade.exit_reason == "late" and trade.exit_at == "15:00:00"


def test_state_modes_and_between_misuse():
    code = _strategy('''
def on_tick(ctx):
    ctx.state["n"] = ctx.state.get("n", 0) + 1
    if ctx.between("11:00", "10:00"):
        pass
''')
    days = [flat_session("2025-03-04", end="09:35"), flat_session("2025-03-05", end="09:35")]
    fresh = Harness(code, state_mode="session").run(days)
    kept = Harness(code, state_mode="persist").run(days)
    assert fresh.states["2025-03-05"]["n"] == 5
    assert kept.states["2025-03-05"]["n"] == 10
    assert fresh.misuse and "start after end" in fresh.misuse[0]
    raising = Harness(code, between_mode="raise").run(days[:1])
    assert raising.errors


def test_probe_reports_contract_problems():
    def probe(source):
        return Harness(source + "\ndef on_tick(ctx):\n    pass\n").probe_builder("build")

    assert probe(_PCS).problems == []
    unsnapped = probe(_PCS.replace('ctx.snap_to_tick(credit), "credit"]', 'credit + 0.013, "credit"]'))
    assert any("not snapped" in p for p in unsnapped.problems)
    wrong_effect = probe(_PCS.replace('ctx.snap_to_tick(credit), "credit"]', 'ctx.snap_to_tick(credit), "debit"]'))
    assert any("debit order whose legs net a credit" in p for p in wrong_effect.problems)


# ---------------------------------------------------------------------------
# Knobs used by the exit tests (tests/test_strategy_exits.py)
# ---------------------------------------------------------------------------


def test_scripted_chain_follows_its_paths_and_keeps_the_rest():
    from starlark_harness import ScriptedChain

    chain = ScriptedChain(mids={(4980, "put"): lambda k: 1.0 + k, (4975, "put"): 0.5},
                          deltas={(4980, "put"): lambda k: None if k < 1 else -0.3}, t0="09:45")
    plain = BlackScholesChain()
    chain.set_clock(9 * 3600 + 45 * 60)
    q = chain.quote(5000, 375, 16, 4980, "put")
    assert q["mid"] == 1.0 and q["ask"] == pytest.approx(1.05)
    assert q["delta"] == pytest.approx(plain.quote(5000, 375, 16, 4980, "put")["delta"])
    chain.set_clock(9 * 3600 + 47 * 60 + 30)                       # k = 2.5
    assert chain.quote(5000, 373, 16, 4980, "put")["mid"] == 3.5
    assert chain.quote(5000, 373, 16, 4980, "put")["delta"] == -0.3
    assert chain.quote(5000, 373, 16, 4975, "put")["mid"] == 0.5
    assert chain.quote(5000, 373, 16, 4970, "put") == plain.quote(5000, 373, 16, 4970, "put")


_MARKETABLE_TP = '''
def on_session_start(ctx):
    ctx.state["placed"] = False
    ctx.state["notes"] = []

def on_order_filled(ctx, order):
    ctx.state["notes"].append(order.status)

def on_tick(ctx):
    ctx.open_trade("a", build)
    for t in ctx.trades():
        if t.status == "open" and not ctx.state["placed"]:
            legs = [ctx.leg(p.instrument, "buy" if p.direction == "short" else "sell", p.quantity) for p in t.legs]
            if ctx.take_profit_order(t, legs, ctx.snap_to_tick(ctx.net_mid(t.legs) + 0.10), "debit") != None:
                ctx.state["placed"] = True
'''


@pytest.mark.parametrize("mode,exit_at", [("cross", "09:46:00"), ("next_tick", "09:47:00"), ("never", None),
                                          ("market", "09:47:00")])
def test_resting_fill_modes(mode, exit_at):
    result = Harness(_strategy(_MARKETABLE_TP), resting_fill=mode).run([flat_session("2025-03-04", end="10:00")])
    assert result.errors == []
    (trade,) = result.trades
    if exit_at is None:
        assert trade.exit_reason == "settlement"
    else:
        assert (trade.exit_at, trade.exit_reason) == (exit_at, "take_profit")



def test_market_fills_a_resting_order_at_once_at_the_market_whatever_its_price():
    """``resting_fill="market"``: what the live platform did with a take-profit resting away from the
    market (docs/platform_notes.md 5.7). The target at half the credit is not marketable when placed
    (recorded so); it fills on the next tick at the cost to close then, not at its limit."""
    code = _strategy('''
def on_session_start(ctx):
    ctx.state["placed"] = False

def on_tick(ctx):
    ctx.open_trade("a", build)
    for t in ctx.trades():
        if t.status == "open" and not ctx.state["placed"]:
            legs = [ctx.leg(p.instrument, "buy" if p.direction == "short" else "sell", p.quantity) for p in t.legs]
            if ctx.take_profit_order(t, legs, ctx.snap_to_tick(t.entry_fill_price * 0.5), "debit") != None:
                ctx.state["placed"] = True
''')
    for mode in ("next_tick", "market"):
        result = Harness(code, resting_fill=mode).run([flat_session("2025-03-04", end="10:00")])
        assert result.errors == []
        (trade,) = result.trades
        (placed,) = result.kinds("take_profit_order")
        assert placed["marketable"] is False and placed["cost"] > placed["price"]
        if mode == "next_tick":
            assert trade.exit_reason == "settlement"          # the flat session never reaches the limit
        else:
            assert (trade.exit_at, trade.exit_reason) == ("09:47:00", "take_profit")
            assert trade.exit_cost > placed["price"]
            assert trade.pnl_per_share == pytest.approx(0.0)  # a round trip at the mids (live: spread, fees)

_CLOSE_EVERY_TICK = '''
def on_session_start(ctx):
    ctx.state["notes"] = []

def on_order_filled(ctx, order):
    ctx.state["notes"].append(order.status)

def on_tick(ctx):
    ctx.open_trade("a", build)
    for t in ctx.trades():
        if t.status == "open" and ctx.now().minute >= 50:
            ctx.close_trade(t, "go")
'''


def test_close_failures_pending_status_and_delays_are_visible():
    day = [flat_session("2025-03-04", end="10:00")]
    failed = Harness(_strategy(_CLOSE_EVERY_TICK), close_failures=1).run(day)
    assert [e["time"] for e in failed.kinds("close_unfilled")] == ["09:50:00"]
    assert [e["time"] for e in failed.kinds("close_trade")] == ["09:50:00", "09:51:00"]
    assert failed.trades[0].exit_at == "09:51:00"
    assert failed.states["2025-03-04"]["notes"] == ["filled", "cancelled", "filled"]

    pending = Harness(_strategy(_CLOSE_EVERY_TICK), closing_status="open", close_delay_ticks=2).run(day)
    # the trade looks open while the close is pending, so every repeat is recorded
    assert [e["time"] for e in pending.kinds("close_trade")] == ["09:50:00", "09:51:00", "09:52:00"]
    assert pending.trades[0].exit_at == "09:52:00"


def test_cancel_resting_at_cancels_with_a_callback():
    result = Harness(_strategy(_MARKETABLE_TP.replace("+ 0.10", "- 0.50")),
                     cancel_resting_at=["09:50"]).run([flat_session("2025-03-04", end="10:00")])
    assert [e["time"] for e in result.kinds("cancelled")] == ["09:50:00"]
    assert result.states["2025-03-04"]["notes"] == ["filled", "cancelled"]


@pytest.mark.parametrize("kind,shown", [("time", "13:00:00"), ("string", "13:00"), ("none", "None")])
def test_session_close_follows_the_session_and_its_type_is_a_knob(kind, shown):
    """A half-day: ``session(..., close="13:00")`` ends its ticks at 13:00, and ctx.session_close()
    and ctx.minutes_to_close() report that close; ``session_close_type`` sets what the
    (undocumented) ctx.session_close() returns."""
    code = _strategy('''
def on_tick(ctx):
    c = ctx.session_close()
    if hasattr(c, "hour"):
        c = "%d:%d:%d" % (c.hour, c.minute, c.second)
    ctx.state["close"] = str(c)
    ctx.state["mtc"] = ctx.minutes_to_close()
    ctx.state["last"] = ctx.now().hour * 3600 + ctx.now().minute * 60 + ctx.now().second
''')
    result = Harness(code, session_close_type=kind).run([session("2025-03-04", 5000.0, step_s=1, start="12:58",
                                                                 close="13:00")])
    assert result.errors == []
    state = result.states["2025-03-04"]
    assert state["close"] == ("13:0:0" if kind == "time" else shown)
    assert state["last"] == 12 * 3600 + 59 * 60 + 59 and state["mtc"] == 0
    regular = Harness(code).run([session("2025-03-04", 5000.0, step_s=60, start="15:58")])
    assert regular.states["2025-03-04"]["close"] == "16:0:0" and regular.states["2025-03-04"]["mtc"] == 1


def test_a_finished_harness_is_freed():
    import gc
    import weakref

    code = _strategy('def on_tick(ctx):\n    ctx.open_trade("a", build)\n')
    refs = []
    for _ in range(3):
        h = Harness(code)
        h.run([flat_session("2025-03-04")])
        refs.append(weakref.ref(h))
        del h
    gc.collect()
    assert [r() for r in refs] == [None, None, None]


def test_exit_order_legs_read_spelled_actions_as_verbs():
    """docs/platform_notes.md 5.4: "buy to close" in an exit order is a buy; "to open" cannot close."""
    from starlark_harness import _OPEN_ACTIONS, _exit_legs

    legs = [{"strike": 4985, "option_type": "put", "action": "buy to close", "quantity": 1},
            {"strike": 4980, "option_type": "put", "action": "sell", "quantity": 1}]
    out, bad = _exit_legs(legs)
    assert bad is None and [l["action"] for l in out] == ["buy", "sell"]
    assert legs[0]["action"] == "buy to close"  # the caller's legs are not changed
    _, bad = _exit_legs([{**legs[0], "action": "buy to open"}])
    assert bad == "leg action 'buy to open' cannot close a position"
    assert "sell to close" not in _OPEN_ACTIONS and "sell to open" in _OPEN_ACTIONS
