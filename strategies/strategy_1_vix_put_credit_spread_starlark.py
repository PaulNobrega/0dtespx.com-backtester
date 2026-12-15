"""
Strategy 1: VIX-Filtered Short Put Credit Spread (Starlark version)

This is the Starlark/builder version of Strategy 1, designed for
server-side execution via the 0 DTE SPX Trading Simulator API.

Parameters are injected at runtime via the config dict.
"""

# ============================================================================
# STRATEGY 1: VIX FILTERED SHORT PUT CREDIT SPREAD - STARLARK
# ============================================================================

# Platform-owned entry window. Times are ET; "end" is EXCLUSIVE.
# The platform places the entry inside this window and withdraws it at the
# end, so the strategy must not check the clock itself.
PLATFORM_ENTRY_WINDOW = {"start": "09:35", "end": "11:00", "days": [0, 1, 2, 3, 4]}

# --- VIX Filter Gates ---
VIX_MIN = 10.0
VIX_MAX = 25.0

# --- Put Credit Spread Configuration ---
SHORT_PUT_DELTA = 0.25
LONG_PUT_METHOD = "DELTA"
LONG_PUT_VALUE = 0.15
DTE = 0

# --- Risk Management ---
PROFIT_TARGET_PCT = 50.0
STOP_LOSS_PCT = 100.0
# Trailing-stop toggle: True = arm at ARM_PCT then trail at TRAIL_PCT.
# False = disable the trailing stop (hold to stop-loss or take-profit).
# If ARM_PCT >= PROFIT_TARGET_PCT the trailing stop can never arm before the
# take-profit fires, so it is skipped automatically.
USE_TRAILING_STOP = True
ARM_PCT = 50.0
TRAIL_PCT = 40.0
CLOSE_SHORT_ONLY = True

# --- Trading Schedule Gates ---
DAYS_OF_WEEK = "MTWRF"
VIX_LEVEL_GATE = None
VIX_MOVE_GATE = None

# --- Entry Timing ---
# Kept for reference only. The platform owns the entry window via
# PLATFORM_ENTRY_WINDOW above, so on_tick does not gate on these.
ENTRY_START = "09:35"
ENTRY_END = "14:00"


def on_session_start(ctx):
    """Reset state at the start of each trading session."""
    ctx.state["day_open"] = None
    ctx.state["vix_open"] = None
    ctx.state["trades"] = []
    ctx.state["trades_by_id"] = {}
    ctx.state["peak_profit"] = {}
    ctx.state["armed"] = {}
    ctx.state["trade_opened"] = False


def _vix_gate_ok(ctx):
    """Check if VIX conditions are met for entry."""
    if VIX_MIN != None and VIX_MAX != None:
        vix = ctx.vix()
        if vix == None:
            return False
        if vix < VIX_MIN or vix > VIX_MAX:
            return False

    if VIX_LEVEL_GATE != None:
        vix = ctx.vix()
        if vix == None or vix < VIX_LEVEL_GATE:
            return False

    if VIX_MOVE_GATE != None:
        vix = ctx.vix()
        vo = ctx.vix_open()
        if vix == None or vo == None or vo == 0:
            return False
        vix_pct_change = ((vix - vo) / vo) * 100.0
        if VIX_MOVE_GATE < 0:
            if ctx.cmp(vix_pct_change, VIX_MOVE_GATE) > 0:
                return False
        else:
            if ctx.cmp(vix_pct_change, VIX_MOVE_GATE) < 0:
                return False

    return True


def _day_of_week_ok(ctx, allowed_days):
    """Check if today is an allowed trading day."""
    session_date = ctx.session_date()
    if len(session_date) != 10 or session_date[4] != "-" or session_date[7] != "-":
        return False
    year = int(session_date[0:4])
    month = int(session_date[5:7])
    day = int(session_date[8:10])

    if month < 1 or month > 12 or day < 1:
        return False
    month_lengths = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    is_leap_year = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    if month == 2 and is_leap_year:
        month_lengths[1] = 29
    if day > month_lengths[month - 1]:
        return False

    month_offsets = [0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4]
    adjusted_year = year - 1 if month < 3 else year
    weekday = (adjusted_year + adjusted_year // 4 - adjusted_year // 100 + adjusted_year // 400 + month_offsets[month - 1] + day) % 7
    return "SMTWRFS"[weekday] in allowed_days


def _find_long_strike(ctx, option_type, short_strike, method, val):
    """Find the long strike based on the specified method.

    Global nickel rule (DELTA method only): when the matched delta sits
    exactly on a nickel (a multiple of 0.05) and a higher strike on the chain
    (closer to the short strike) still carries a delta at or above the target,
    use that higher strike instead.
    """
    if method == "WIDTH":
        return short_strike + val if option_type == "call" else short_strike - val

    chain = ctx.option_chain()
    if chain == None:
        return None

    best = None
    best_diff = None

    for o in chain:
        if o.option_type != option_type:
            continue
        if option_type == "call" and ctx.cmp(o.strike, short_strike) <= 0:
            continue
        if option_type == "put" and ctx.cmp(o.strike, short_strike) >= 0:
            continue

        target_metric = o.delta if method == "DELTA" else o.mid
        if target_metric == None:
            continue

        if method == "DELTA" and target_metric < 0:
            target_metric = -target_metric

        diff = target_metric - val
        if diff < 0.0:
            diff = -diff
        if best_diff == None or diff < best_diff:
            best_diff = diff
            best = o.strike

    # Nickel rule: bump the long strike up the chain when the matched delta
    # is a multiple of 0.05 and the higher strike still meets the target.
    if best != None and method == "DELTA":
        best_delta = None
        for o in chain:
            if o.option_type != option_type:
                continue
            if ctx.cmp(o.strike, best) != 0:
                continue
            od = o.delta
            if od != None and od < 0:
                od = -od
            best_delta = od

        on_nickel = (
            best_delta != None
            and best_delta * 20.0 == int(best_delta * 20.0)
        )
        if on_nickel:
            candidates = []
            for o in chain:
                if o.option_type != option_type:
                    continue
                if ctx.cmp(o.strike, best) <= 0:
                    continue
                if ctx.cmp(o.strike, short_strike) >= 0:
                    continue
                od = o.delta
                if od != None and od < 0:
                    od = -od
                if od != None and ctx.cmp(od, val) >= 0:
                    candidates.append(o)

            if len(candidates) > 0:
                candidates.sort(key=lambda x: x.strike)
                best = candidates[0].strike

    return best


def _get_spread_legs(ctx, option_type, short_delta, long_method, long_value):
    """Build a credit spread and return (legs, credit) or None."""
    short_strike = ctx.find_strike_by_delta(option_type, short_delta)
    if short_strike == None:
        return None

    long_strike = _find_long_strike(ctx, option_type, short_strike, long_method, long_value)
    if long_strike == None:
        return None

    short_opt = ctx.option(short_strike, option_type)
    long_opt = ctx.option(long_strike, option_type)
    if short_opt == None or long_opt == None:
        return None

    credit = short_opt.mid - long_opt.mid
    if ctx.cmp(credit, 0.0) <= 0:
        return None
    legs = [
        ctx.leg(short_opt, "sell to open", 1),
        ctx.leg(long_opt, "buy to open", 1),
    ]
    return (legs, credit)


def build_pcs(ctx):
    """Builder function for the put credit spread."""
    res = _get_spread_legs(ctx, "put", SHORT_PUT_DELTA, LONG_PUT_METHOD, LONG_PUT_VALUE)
    if res == None:
        return None
    legs, credit = res
    return [legs, ctx.snap_to_tick(credit), "credit"]


def _close_trade(ctx, trade, reason, close_short_only):
    """Close a trade with the specified reason."""
    if close_short_only:
        close_legs = []
        total = 0.0
        count = 0
        for p in trade.legs:
            if p.direction != "short":
                continue
            o = ctx.option(p.instrument.strike, p.instrument.option_type)
            if o == None:
                return
            close_legs.append(ctx.leg(o, "buy to close", p.quantity))
            total += o.mid
            count += 1
        if count == 0:
            return
        price = ctx.snap_to_tick(total / count)
        ctx.stop_loss_order(trade, close_legs, price, "debit")
        ctx.log("exit", reason=reason, trade=trade.label)
        return

    ctx.log("exit", reason=reason, trade=trade.label)
    ctx.close_trade(trade, reason)


def _manage_trade(ctx, trade):
    """Manage risk on an open trade."""
    if trade.status != "open":
        return

    credit = trade.entry_fill_price
    if credit == None or ctx.cmp(credit, 0.0) <= 0:
        return

    # Delta Stop Check on short put leg
    for p in trade.legs:
        if p.direction != "short":
            continue
        if p.instrument.option_type != "put":
            continue
        opt = ctx.option(p.instrument.strike, p.instrument.option_type)
        if opt != None and opt.delta != None:
            d = opt.delta if opt.delta >= 0 else -opt.delta
            if ctx.cmp(d, 0.55) >= 0:
                _close_trade(ctx, trade, "short_delta_stop", CLOSE_SHORT_ONLY)
                return

    cost = ctx.net_mid(trade.legs)
    profit = credit - cost

    # Trailing stop logic
    # ARM_PCT >= PROFIT_TARGET_PCT means the trade can never arm before the
    # take-profit fires, so skip the trailing stop entirely in that case.
    if USE_TRAILING_STOP and ARM_PCT < PROFIT_TARGET_PCT:
        t_key = trade.label
        if not ctx.state["armed"].get(t_key, False):
            if ctx.cmp(profit, ARM_PCT / 100.0 * credit) >= 0:
                ctx.state["armed"][t_key] = True
                ctx.state["peak_profit"][t_key] = profit
                ctx.log("arm", reason="trail_armed", trade=t_key)
        else:
            peak = ctx.state["peak_profit"].get(t_key)
            if peak == None or ctx.cmp(profit, peak) > 0:
                ctx.state["peak_profit"][t_key] = profit
                peak = profit
            if ctx.cmp(profit, peak - TRAIL_PCT / 100.0 * credit) <= 0:
                _close_trade(ctx, trade, "trailing_profit", CLOSE_SHORT_ONLY)
                return

    # Stop Loss
    if ctx.cmp(profit, -(STOP_LOSS_PCT / 100.0) * credit) <= 0:
        _close_trade(ctx, trade, "stop_loss", CLOSE_SHORT_ONLY)
        return

    # Take Profit
    if ctx.cmp(profit, PROFIT_TARGET_PCT / 100.0 * credit) >= 0:
        _close_trade(ctx, trade, "take_profit", CLOSE_SHORT_ONLY)
        return


def on_tick(ctx):
    """Process each market tick."""
    spx = ctx.spx()
    now = ctx.now()
    if spx == None:
        return

    if ctx.state["day_open"] == None:
        ctx.state["day_open"] = spx
        ctx.state["vix_open"] = ctx.vix()

    # Day of week check
    if not _day_of_week_ok(ctx, DAYS_OF_WEEK):
        return

    # Check if we already have a trade open for this day
    if ctx.state.get("trade_opened", False):
        # Only manage existing trades, don't open new ones
        for t in ctx.trades():
            if t.status == "open":
                _manage_trade(ctx, t)
        return

    # Entry window is owned by PLATFORM_ENTRY_WINDOW; do not check the clock.

    # VIX gate check
    if not _vix_gate_ok(ctx):
        return

    # Open the trade via builder pattern (only once per day)
    result = ctx.open_trade("strategy1_pcs", build_pcs)
    if result != None:
        ctx.state["trade_opened"] = True
        ctx.log("entry", reason="vix_gate_ok")

    # Manage existing trades
    for t in ctx.trades():
        if t.status == "open":
            _manage_trade(ctx, t)


def on_session_end(ctx):
    """Cleanup at end of session."""
    pass
