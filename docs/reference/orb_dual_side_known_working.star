# Dual-side opening-range breakout/breakdown 0 DTE strategy.
PLATFORM_ENTRY_WINDOW = {"start": "09:31", "end": "15:59"}

# ==================== GLOBAL TRIGGER & RISK LIMITS ====================
MAX_VALID_TRIGGERS = 2     # 0 = Disabled; else max valid trigger events across both sides
MAX_LOWER_TRIGGERS = 1     # 0 = unlimited; else max lower-break trigger events per day
MAX_UPPER_TRIGGERS = 1     # 0 = unlimited; else max upper-break trigger events per day

ENABLE_LOWER = True        # Lower-bound breakdown trigger
ENABLE_UPPER = True        # Upper-bound breakout trigger

# ==================== LOWER (BREAKDOWN) PROFILE ====================
LOWER_RANGE_END = "10:00"          # Opening range window end
LOWER_FIRST_BAR = "10:05"          # Earliest evaluation of breakdown candles
LOWER_CANDLE_CLOSE = 5             # Candle aggregation in minutes
LOWER_PADDING_PCT = 0.01           # Percentage padding below lower bound
LOWER_CONFIRMATION_CANDLES = 2     # Consecutive closes required below padded range

# Boundary Structure Mode: "PCS", "CCS", "BOTH" (Independent PCS & CCS), or "IC" (Managed as Iron Condor)
LOWER_STRUCTURE = "CCS"

# Lower Put Credit Spread (PCS) Parameters
LOWER_PCS_SHORT_DELTA = 0.25
LOWER_PCS_LONG_METHOD = "DELTA"  # "PREMIUM", "DELTA", or "WIDTH"
LOWER_PCS_LONG_VALUE = 0.20
LOWER_PCS_SHORT_DELTA_STOP = 0.55
LOWER_PCS_TAKE_PROFIT_PCT = 100.0
LOWER_PCS_STOP_LOSS_PCT = 200.0
LOWER_PCS_ARM_PCT = 50.0
LOWER_PCS_TRAIL_PCT = 40.0
LOWER_PCS_CLOSE_SHORT_ONLY = True

# Lower Call Credit Spread (CCS) Parameters
LOWER_CCS_SHORT_DELTA = 0.25
LOWER_CCS_LONG_METHOD = "PREMIUM"  # "PREMIUM", "DELTA", or "WIDTH"
LOWER_CCS_LONG_VALUE = 0.05
LOWER_CCS_SHORT_DELTA_STOP = 0.50
LOWER_CCS_TAKE_PROFIT_PCT = 100.0
LOWER_CCS_STOP_LOSS_PCT = 200.0
LOWER_CCS_ARM_PCT = 50.0
LOWER_CCS_TRAIL_PCT = 40.0
LOWER_CCS_CLOSE_SHORT_ONLY = True

# Lower Iron Condor (IC) Combined Management (Active when LOWER_STRUCTURE = "IC")
LOWER_IC_TAKE_PROFIT_PCT = 100.0
LOWER_IC_STOP_LOSS_PCT = 100.0
LOWER_IC_ARM_PCT = 100.0
LOWER_IC_TRAIL_PCT = 100.0
LOWER_IC_CLOSE_SHORT_ONLY = True


# ==================== UPPER (BREAKOUT) PROFILE ====================
UPPER_RANGE_END = "11:00"          # Opening range window end
UPPER_FIRST_BAR = "11:05"          # Earliest evaluation of breakout candles
UPPER_CANDLE_CLOSE = 5             # Candle aggregation in minutes
UPPER_PADDING_PCT = 0.00           # Percentage padding above upper bound
UPPER_CONFIRMATION_CANDLES = 1     # Consecutive closes required above padded range

# Boundary Structure Mode: "PCS", "CCS", "BOTH" (Independent PCS & CCS), or "IC" (Managed as Iron Condor)
UPPER_STRUCTURE = "PCS"

# Upper Put Credit Spread (PCS) Parameters
UPPER_PCS_SHORT_DELTA = 0.50
UPPER_PCS_LONG_METHOD = "PREMIUM"  # "PREMIUM", "DELTA", or "WIDTH"
UPPER_PCS_LONG_VALUE = 0.05
UPPER_PCS_SHORT_DELTA_STOP = 0.80
UPPER_PCS_TAKE_PROFIT_PCT = 100.0
UPPER_PCS_STOP_LOSS_PCT = 100.0
UPPER_PCS_ARM_PCT = 50.0
UPPER_PCS_TRAIL_PCT = 40.0
UPPER_PCS_CLOSE_SHORT_ONLY = True

# Upper Call Credit Spread (CCS) Parameters
UPPER_CCS_SHORT_DELTA = 0.25
UPPER_CCS_LONG_METHOD = "PREMIUM"  # "PREMIUM", "DELTA", or "WIDTH"
UPPER_CCS_LONG_VALUE = 0.05
UPPER_CCS_SHORT_DELTA_STOP = 0.55
UPPER_CCS_TAKE_PROFIT_PCT = 100.0
UPPER_CCS_STOP_LOSS_PCT = 100.0
UPPER_CCS_ARM_PCT = 50.0
UPPER_CCS_TRAIL_PCT = 40.0
UPPER_CCS_CLOSE_SHORT_ONLY = False

# Upper Iron Condor (IC) Combined Management (Active when UPPER_STRUCTURE = "IC")
UPPER_IC_TAKE_PROFIT_PCT = 100.0
UPPER_IC_STOP_LOSS_PCT = 100.0
UPPER_IC_ARM_PCT = 90.0
UPPER_IC_TRAIL_PCT = 40.0
UPPER_IC_CLOSE_SHORT_ONLY = False


# ==================== MARKET GATES ====================
EXPECTED_MOVE_PCT = 0.00           # Move-from-open must exceed this % of option-implied expected move
SPX_MOVE_GATE = None               # Min move-from-open %
GAP_GATE = None                    # Min opening gap vs prev close in SPX points
GAP_DIR = None                     # "up", "down", or None
VIX_LEVEL_GATE = None              # Minimum VIX level
VIX_MOVE_GATE = None               # Min |VIX change from open| %
LOWER_DAYS_OF_WEEK = "MTWRF"       # M=Mon, T=Tue, W=Wed, R=Thu, F=Fri
UPPER_DAYS_OF_WEEK = "MTWRF"       # M=Mon, T=Tue, W=Wed, R=Thu, F=Fri


def on_session_start(ctx):
    ctx.state["day_open"] = None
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


def _market_ok(ctx, day_open):
    if EXPECTED_MOVE_PCT > 0.0:
        em = ctx.expected_move()
        spx = ctx.spx()
        if em == None or spx == None or day_open == None or day_open == 0:
            return False
        move = spx - day_open
        if move < 0:
            move = -move
        req = (EXPECTED_MOVE_PCT / 100.0) * em
        if ctx.cmp(move, req) < 0:
            return False

    if SPX_MOVE_GATE != None:
        spx = ctx.spx()
        if spx == None or day_open == None or day_open == 0:
            return False
        pct_change = ((spx - day_open) / day_open) * 100.0
        if SPX_MOVE_GATE < 0:
            if ctx.cmp(pct_change, SPX_MOVE_GATE) > 0:
                return False
        else:
            if ctx.cmp(pct_change, SPX_MOVE_GATE) < 0:
                return False

    if GAP_GATE != None or GAP_DIR != None:
        o = ctx.spx_open()
        pc = ctx.prev_spx_close()
        if o == None or pc == None:
            return False
        gap_pts = o - pc
        if GAP_GATE != None:
            if GAP_GATE < 0:
                if ctx.cmp(gap_pts, GAP_GATE) > 0:
                    return False
            else:
                if ctx.cmp(gap_pts, GAP_GATE) < 0:
                    return False
        if GAP_DIR == "up" and ctx.cmp(gap_pts, 0.0) <= 0:
            return False
        if GAP_DIR == "down" and ctx.cmp(gap_pts, 0.0) >= 0:
            return False

    if VIX_LEVEL_GATE != None:
        vix = ctx.vix()
        if vix == None or ctx.cmp(vix, VIX_LEVEL_GATE) < 0:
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
        # Explicitly open positions for validation
        ctx.leg(short_opt, "sell to open", 1),
        ctx.leg(long_opt, "buy to open", 1),
    ]
    return (legs, credit)


# ==================== BUILDERS ====================
def build_lower_pcs(ctx):
    res = _get_spread_legs(ctx, "put", LOWER_PCS_SHORT_DELTA, LOWER_PCS_LONG_METHOD, LOWER_PCS_LONG_VALUE)
    return [res[0], ctx.snap_to_tick(res[1]), "credit"] if res != None else None

def build_lower_ccs(ctx):
    res = _get_spread_legs(ctx, "call", LOWER_CCS_SHORT_DELTA, LOWER_CCS_LONG_METHOD, LOWER_CCS_LONG_VALUE)
    return [res[0], ctx.snap_to_tick(res[1]), "credit"] if res != None else None

def build_lower_ic(ctx):
    pcs = _get_spread_legs(ctx, "put", LOWER_PCS_SHORT_DELTA, LOWER_PCS_LONG_METHOD, LOWER_PCS_LONG_VALUE)
    ccs = _get_spread_legs(ctx, "call", LOWER_CCS_SHORT_DELTA, LOWER_CCS_LONG_METHOD, LOWER_CCS_LONG_VALUE)
    if pcs == None or ccs == None:
        return None
    credit = pcs[1] + ccs[1]
    return [pcs[0] + ccs[0], ctx.snap_to_tick(credit), "credit"] if ctx.cmp(credit, 0.0) > 0 else None

def build_upper_pcs(ctx):
    res = _get_spread_legs(ctx, "put", UPPER_PCS_SHORT_DELTA, UPPER_PCS_LONG_METHOD, UPPER_PCS_LONG_VALUE)
    return [res[0], ctx.snap_to_tick(res[1]), "credit"] if res != None else None

def build_upper_ccs(ctx):
    res = _get_spread_legs(ctx, "call", UPPER_CCS_SHORT_DELTA, UPPER_CCS_LONG_METHOD, UPPER_CCS_LONG_VALUE)
    return [res[0], ctx.snap_to_tick(res[1]), "credit"] if res != None else None

def build_upper_ic(ctx):
    pcs = _get_spread_legs(ctx, "put", UPPER_PCS_SHORT_DELTA, UPPER_PCS_LONG_METHOD, UPPER_PCS_LONG_VALUE)
    ccs = _get_spread_legs(ctx, "call", UPPER_CCS_SHORT_DELTA, UPPER_CCS_LONG_METHOD, UPPER_CCS_LONG_VALUE)
    if pcs == None or ccs == None:
        return None
    credit = pcs[1] + ccs[1]
    return [pcs[0] + ccs[0], ctx.snap_to_tick(credit), "credit"] if ctx.cmp(credit, 0.0) > 0 else None


# ==================== MANAGEMENT LOGIC ====================
def _close_trade(ctx, trade, reason, close_short_only):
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
            # Explicitly close position for validation
            close_legs.append(ctx.leg(o, "buy to close", p.quantity))
            total = total + o.mid
            count = count + 1
        if count == 0:
            return
        price = ctx.snap_to_tick(total / count)
        ctx.stop_loss_order(trade, close_legs, price, "debit")
        ctx.log("exit", reason=reason, trade=trade.label)
        return
    ctx.log("exit", reason=reason, trade=trade.label)
    ctx.close_trade(trade, reason)


def _get_trade_config(label):
    if label.startswith("lower_pcs"):
        return {
            "tp": LOWER_PCS_TAKE_PROFIT_PCT, "sl": LOWER_PCS_STOP_LOSS_PCT,
            "arm": LOWER_PCS_ARM_PCT, "trail": LOWER_PCS_TRAIL_PCT,
            "pcs_delta_stop": LOWER_PCS_SHORT_DELTA_STOP, "ccs_delta_stop": None,
            "close_short_only": LOWER_PCS_CLOSE_SHORT_ONLY
        }
    elif label.startswith("lower_ccs"):
        return {
            "tp": LOWER_CCS_TAKE_PROFIT_PCT, "sl": LOWER_CCS_STOP_LOSS_PCT,
            "arm": LOWER_CCS_ARM_PCT, "trail": LOWER_CCS_TRAIL_PCT,
            "pcs_delta_stop": None, "ccs_delta_stop": LOWER_CCS_SHORT_DELTA_STOP,
            "close_short_only": LOWER_CCS_CLOSE_SHORT_ONLY
        }
    elif label.startswith("lower_ic"):
        return {
            "tp": LOWER_IC_TAKE_PROFIT_PCT, "sl": LOWER_IC_STOP_LOSS_PCT,
            "arm": LOWER_IC_ARM_PCT, "trail": LOWER_IC_TRAIL_PCT,
            "pcs_delta_stop": LOWER_PCS_SHORT_DELTA_STOP, "ccs_delta_stop": LOWER_CCS_SHORT_DELTA_STOP,
            "close_short_only": LOWER_IC_CLOSE_SHORT_ONLY
        }
    elif label.startswith("upper_pcs"):
        return {
            "tp": UPPER_PCS_TAKE_PROFIT_PCT, "sl": UPPER_PCS_STOP_LOSS_PCT,
            "arm": UPPER_PCS_ARM_PCT, "trail": UPPER_PCS_TRAIL_PCT,
            "pcs_delta_stop": UPPER_PCS_SHORT_DELTA_STOP, "ccs_delta_stop": None,
            "close_short_only": UPPER_PCS_CLOSE_SHORT_ONLY
        }
    elif label.startswith("upper_ccs"):
        return {
            "tp": UPPER_CCS_TAKE_PROFIT_PCT, "sl": UPPER_CCS_STOP_LOSS_PCT,
            "arm": UPPER_CCS_ARM_PCT, "trail": UPPER_CCS_TRAIL_PCT,
            "pcs_delta_stop": None, "ccs_delta_stop": UPPER_CCS_SHORT_DELTA_STOP,
            "close_short_only": UPPER_CCS_CLOSE_SHORT_ONLY
        }
    elif label.startswith("upper_ic"):
        return {
            "tp": UPPER_IC_TAKE_PROFIT_PCT, "sl": UPPER_IC_STOP_LOSS_PCT,
            "arm": UPPER_IC_ARM_PCT, "trail": UPPER_IC_TRAIL_PCT,
            "pcs_delta_stop": UPPER_PCS_SHORT_DELTA_STOP, "ccs_delta_stop": UPPER_CCS_SHORT_DELTA_STOP,
            "close_short_only": UPPER_IC_CLOSE_SHORT_ONLY
        }
    return None


def _manage_trade(ctx, trade):
    if trade.status != "open":
        return
    cfg = _get_trade_config(trade.label)
    if cfg == None:
        return

    cred = trade.entry_fill_price
    if cred == None or ctx.cmp(cred, 0.0) <= 0:
        return

    # Delta Stop Check per short leg
    for p in trade.legs:
        if p.direction != "short":
            continue
        opt = ctx.option(p.instrument.strike, p.instrument.option_type)
        if opt != None and opt.delta != None:
            d = opt.delta if opt.delta >= 0 else -opt.delta
            thresh = cfg["ccs_delta_stop"] if p.instrument.option_type == "call" else cfg["pcs_delta_stop"]
            if thresh != None and ctx.cmp(d, thresh) >= 0:
                _close_trade(ctx, trade, "short_delta_stop", cfg["close_short_only"])
                return

    cost = ctx.net_mid(trade.legs)
    profit = cred - cost

    # Stop Loss
    if ctx.cmp(profit, -(cfg["sl"] / 100.0) * cred) <= 0:
        _close_trade(ctx, trade, "stop_loss", cfg["close_short_only"])
        return

    # Take Profit
    if ctx.cmp(profit, (cfg["tp"] / 100.0) * cred) >= 0:
        _close_trade(ctx, trade, "take_profit", cfg["close_short_only"])
        return

    # Trailing Stop
    t_key = trade.label
    if not ctx.state["armed"].get(t_key, False):
        if ctx.cmp(profit, (cfg["arm"] / 100.0) * cred) >= 0:
            ctx.state["armed"][t_key] = True
            ctx.state["peak_profit"][t_key] = profit
            ctx.log("arm", reason="trail_armed", trade=t_key)
    else:
        peak = ctx.state["peak_profit"].get(t_key)
        if peak == None or ctx.cmp(profit, peak) > 0:
            ctx.state["peak_profit"][t_key] = profit
            peak = profit
        if ctx.cmp(profit, peak - (cfg["trail"] / 100.0) * cred) <= 0:
            _close_trade(ctx, trade, "trailing_profit", cfg["close_short_only"])
            return


# ==================== TRIGGER EVALUATIONS ====================
def _try_lower(ctx, now, spx):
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
                if _day_of_week_ok(ctx, LOWER_DAYS_OF_WEEK) and _market_ok(ctx, day_open):
                    ctx.state["lower_triggers"] += 1
                    trig_id = ctx.state["lower_triggers"]
                    ctx.log("entry", reason="lower_breakdown")
                    
                    if trig_id == 1:
                        if LOWER_STRUCTURE in ("PCS", "BOTH", "INDEPENDENT"):
                            ctx.open_trade("lower_pcs", build_lower_pcs)
                        if LOWER_STRUCTURE in ("CCS", "BOTH", "INDEPENDENT"):
                            ctx.open_trade("lower_ccs", build_lower_ccs)
                        if LOWER_STRUCTURE == "IC":
                            ctx.open_trade("lower_ic", build_lower_ic)
                    
                    elif trig_id == 2:
                        if LOWER_STRUCTURE in ("PCS", "BOTH", "INDEPENDENT"):
                            ctx.open_trade("lower_pcs_2", build_lower_pcs)
                        if LOWER_STRUCTURE in ("CCS", "BOTH", "INDEPENDENT"):
                            ctx.open_trade("lower_ccs_2", build_lower_ccs)
                        if LOWER_STRUCTURE == "IC":
                            ctx.open_trade("lower_ic_2", build_lower_ic)

        ctx.state["lower_last_bucket"] = bucket
    ctx.state["lower_bucket_last"] = spx


def _try_upper(ctx, now, spx):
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
                if _day_of_week_ok(ctx, UPPER_DAYS_OF_WEEK) and _market_ok(ctx, day_open):
                    ctx.state["upper_triggers"] += 1
                    trig_id = ctx.state["upper_triggers"]
                    ctx.log("entry", reason="upper_breakout")

                    if trig_id == 1:
                        if UPPER_STRUCTURE in ("PCS", "BOTH", "INDEPENDENT"):
                            ctx.open_trade("upper_pcs", build_upper_pcs)
                        if UPPER_STRUCTURE in ("CCS", "BOTH", "INDEPENDENT"):
                            ctx.open_trade("upper_ccs", build_upper_ccs)
                        if UPPER_STRUCTURE == "IC":
                            ctx.open_trade("upper_ic", build_upper_ic)
                    
                    elif trig_id == 2:
                        if UPPER_STRUCTURE in ("PCS", "BOTH", "INDEPENDENT"):
                            ctx.open_trade("upper_pcs_2", build_upper_pcs)
                        if UPPER_STRUCTURE in ("CCS", "BOTH", "INDEPENDENT"):
                            ctx.open_trade("upper_ccs_2", build_upper_ccs)
                        if UPPER_STRUCTURE == "IC":
                            ctx.open_trade("upper_ic_2", build_upper_ic)

        ctx.state["upper_last_bucket"] = bucket
    ctx.state["upper_bucket_last"] = spx


def on_tick(ctx):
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

    # Note: _market_ok early return was removed so logic tracking stays valid
    # during market gate failures!

    # Evaluate Boundary Triggers
    if ENABLE_LOWER:
        _try_lower(ctx, now, spx)
    if ENABLE_UPPER:
        _try_upper(ctx, now, spx)