"""
Strategy 0: ORB VIX-Filtered Short Put Credit Spread (Starlark version)

Opening-range breakdown/breakout 0 DTE strategy using VIX-filtered put credit spreads.
Parameters are injected at runtime via the config dict by the sweep engine.
"""

# Platform-owned entry window. Times are ET; "end" is EXCLUSIVE.
PLATFORM_ENTRY_WINDOW = {"start": "09:31", "end": "15:59"}

# === GLOBAL TRIGGER & RISK LIMITS ===
MAX_VALID_TRIGGERS = 2     # 0 = Disabled; else max valid trigger events across both sides
MAX_LOWER_TRIGGERS = 1     # 0 = unlimited; else max lower-break trigger events per day
MAX_UPPER_TRIGGERS = 1     # 0 = unlimited; else max upper-break trigger events per day

ENABLE_LOWER = True        # Lower-bound breakdown trigger
ENABLE_UPPER = True        # Upper-bound breakout trigger

# === LOWER (BREAKDOWN) PROFILE ===
LOWER_RANGE_END = "10:00"          # Opening range window end
LOWER_FIRST_BAR = "10:05"          # Earliest evaluation of breakdown candles
LOWER_CANDLE_CLOSE = 5             # Candle aggregation in minutes
LOWER_PADDING_PCT = 0.01           # Percentage padding below lower bound
LOWER_CONFIRMATION_CANDLES = 2     # Consecutive closes required below padded range

# Lower Put Credit Spread (PCS) Parameters - sweepable
SHORT_PUT_DELTA = 0.25
LONG_PUT_METHOD = "DELTA"          # "PREMIUM", "DELTA", or "WIDTH"
LONG_PUT_VALUE = 0.15
PROFIT_TARGET_PCT = 100.0
STOP_LOSS_PCT = 200.0
ARM_PCT = 50.0
TRAIL_PCT = 40.0
USE_TRAILING_STOP = True
CLOSE_SHORT_ONLY = True

# === UPPER (BREAKOUT) PROFILE ===
UPPER_RANGE_END = "11:00"          # Opening range window end
UPPER_FIRST_BAR = "11:05"          # Earliest evaluation of breakout candles
UPPER_CANDLE_CLOSE = 5             # Candle aggregation in minutes
UPPER_PADDING_PCT = 0.00           # Percentage padding above upper bound
UPPER_CONFIRMATION_CANDLES = 1     # Consecutive closes required above padded range

# Upper Put Credit Spread (PCS) Parameters - sweepable (mirror lower params)
UPPER_SHORT_PUT_DELTA = SHORT_PUT_DELTA
UPPER_LONG_PUT_METHOD = LONG_PUT_METHOD
UPPER_LONG_PUT_VALUE = LONG_PUT_VALUE
UPPER_PROFIT_TARGET_PCT = PROFIT_TARGET_PCT
UPPER_STOP_LOSS_PCT = STOP_LOSS_PCT
UPPER_ARM_PCT = ARM_PCT
UPPER_TRAIL_PCT = TRAIL_PCT
UPPER_USE_TRAILING_STOP = USE_TRAILING_STOP
UPPER_CLOSE_SHORT_ONLY = CLOSE_SHORT_ONLY

# === MARKET GATES ===
VIX_MIN = 12.0
VIX_MAX = 20.0
DAYS_OF_WEEK = "MTWRF"       # M=Mon, T=Tue, W=Wed, R=Thu, F=Fri
VIX_LEVEL_GATE = None        # Minimum VIX level
VIX_MOVE_GATE = None         # Min |VIX change from open| %


def on_session_start(ctx):
    """Reset state at the start of each trading session."""
    ctx.state["day_open"] = None
    ctx.state["vix_open"] = None
    ctx.state["lower_triggers"] = 0
    ctx.state["upper_triggers"] = 0
    ctx.state["lower_range_low"] = None
    ctx.state["upper_range_high"] = None
    ctx.state["lower_last_bucket"] = None
    ctx.state["upper_last_bucket"] = None
    ctx.state["lower_bucket_last"] = None
    ctx.state["upper_bucket_last"] = None
    ctx.state["lower_consecutive"] = 0
    ctx.state["upper_consecutive"] = 0
    ctx.state["armed"] = {}
    ctx.state["peak_profit"] = {}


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


def _find_long_strike(ctx, option_type, short_strike, method, val):
    """Find the long strike based on the specified method."""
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


def build_lower_pcs(ctx):
    """Builder function for the lower breakdown put credit spread."""
    res = _get_spread_legs(ctx, "put", SHORT_PUT_DELTA, LONG_PUT_METHOD, LONG_PUT_VALUE)
    if res == None:
        return None
    legs, credit = res
    return [legs, ctx.snap_to_tick(credit), "credit"]


def build_upper_pcs(ctx):
    """Builder function for the upper breakout put credit spread."""
    # For an upper breakout we sell a put credit spread below the current price.
    res = _get_spread_legs(ctx, "put", UPPER_SHORT_PUT_DELTA, UPPER_LONG_PUT_METHOD, UPPER_LONG_PUT_VALUE)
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


def _try_lower(ctx, now, spx):
    """Evaluate lower breakdown trigger."""
    if MAX_VALID_TRIGGERS > 0 and ctx.state["lower_triggers"] + ctx.state["upper_triggers"] >= MAX_VALID_TRIGGERS:
        return
    if MAX_LOWER_TRIGGERS > 0 and ctx.state["lower_triggers"] >= MAX_LOWER_TRIGGERS:
        return

    bucket = (now.hour * 60 + now.minute) // LOWER_CANDLE_CLOSE
    if ctx.state["lower_last_bucket"] == None:
        ctx.state["lower_last_bucket"] = bucket
    if not ctx.between(LOWER_FIRST_BAR, "15:56"):
        ctx.state["lower_bucket_last"] = spx
        return

    if bucket > ctx.state["lower_last_bucket"]:
        close = ctx.state["lower_bucket_last"]
        rl = ctx.state["lower_range_low"]
        day_open = ctx.state["day_open"]

        if close != None and rl != None and day_open != None:
            padded_rl = rl - (day_open * (LOWER_PADDING_PCT / 100.0))
            if ctx.cmp(close, padded_rl) < 0:
                ctx.state["lower_consecutive"] += 1
            else:
                ctx.state["lower_consecutive"] = 0

            if ctx.state["lower_consecutive"] >= LOWER_CONFIRMATION_CANDLES:
                # Evaluate gates ONLY when trade conditions are met
                if _day_of_week_ok(ctx, DAYS_OF_WEEK) and _vix_gate_ok(ctx):
                    ctx.state["lower_triggers"] += 1
                    trig_id = ctx.state["lower_triggers"]
                    ctx.log("entry", reason="lower_breakdown")

                    if trig_id == 1:
                        ctx.open_trade("lower_pcs", build_lower_pcs)

                    elif trig_id == 2:
                        ctx.open_trade("lower_pcs_2", build_lower_pcs)

    ctx.state["lower_last_bucket"] = bucket
    ctx.state["lower_bucket_last"] = spx


def _try_upper(ctx, now, spx):
    """Evaluate upper breakout trigger."""
    if MAX_VALID_TRIGGERS > 0 and ctx.state["lower_triggers"] + ctx.state["upper_triggers"] >= MAX_VALID_TRIGGERS:
        return
    if MAX_UPPER_TRIGGERS > 0 and ctx.state["upper_triggers"] >= MAX_UPPER_TRIGGERS:
        return

    bucket = (now.hour * 60 + now.minute) // UPPER_CANDLE_CLOSE
    if ctx.state["upper_last_bucket"] == None:
        ctx.state["upper_last_bucket"] = bucket
    if not ctx.between(UPPER_FIRST_BAR, "15:56"):
        ctx.state["upper_bucket_last"] = spx
        return

    if bucket > ctx.state["upper_last_bucket"]:
        close = ctx.state["upper_bucket_last"]
        rh = ctx.state["upper_range_high"]
        day_open = ctx.state["day_open"]

        if close != None and rh != None and day_open != None:
            padded_rh = rh + (day_open * (UPPER_PADDING_PCT / 100.0))
            if ctx.cmp(close, padded_rh) > 0:
                ctx.state["upper_consecutive"] += 1
            else:
                ctx.state["upper_consecutive"] = 0

            if ctx.state["upper_consecutive"] >= UPPER_CONFIRMATION_CANDLES:
                # Evaluate gates ONLY when trade conditions are met
                if _day_of_week_ok(ctx, DAYS_OF_WEEK) and _vix_gate_ok(ctx):
                    ctx.state["upper_triggers"] += 1
                    trig_id = ctx.state["upper_triggers"]
                    ctx.log("entry", reason="upper_breakout")

                    if trig_id == 1:
                        ctx.open_trade("upper_pcs", build_upper_pcs)

                    elif trig_id == 2:
                        ctx.open_trade("upper_pcs_2", build_upper_pcs)

    ctx.state["upper_last_bucket"] = bucket
    ctx.state["upper_bucket_last"] = spx


def on_tick(ctx):
    """Process each market tick."""
    spx = ctx.spx()
    now = ctx.now()
    if spx == None:
        return

    if ctx.state["day_open"] == None:
        ctx.state["day_open"] = spx

    # Record Opening Range Levels
    if ENABLE_LOWER and ctx.between("09:31", LOWER_RANGE_END):
        if ctx.state["lower_range_low"] == None or ctx.cmp(spx, ctx.state["lower_range_low"]) < 0:
            ctx.state["lower_range_low"] = spx

    if ENABLE_UPPER and ctx.between("09:31", UPPER_RANGE_END):
        if ctx.state["upper_range_high"] == None or ctx.cmp(spx, ctx.state["upper_range_high"]) > 0:
            ctx.state["upper_range_high"] = spx

    # Manage Active Positions
    for t in ctx.trades():
        if t.status == "open":
            _manage_trade(ctx, t)

    # Evaluate Boundary Triggers
    if ENABLE_LOWER:
        _try_lower(ctx, now, spx)
    if ENABLE_UPPER:
        _try_upper(ctx, now, spx)


def on_session_end(ctx):
    """Cleanup at end of session."""
    pass
