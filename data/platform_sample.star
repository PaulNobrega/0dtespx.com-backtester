# ============================================================
# CONFIG — sweep these parameters
# ============================================================
ENTRY_TIME = "15:55"                 # entry time ET
ENTRY_END = "15:56"                  # one minute after entry
ENTRY_DELTA = 0.30                   # short strike delta (abs)
SIDE = "PCS"                         # "PCS" = put credit spread, "CCS" = call credit spread
MAX_WIDTH = 300                       # fallback wing width in points when no ~0.05 strike is listed
MIN_PREMIUM = 0.25                   # minimum net credit to enter ($25)
SHORT_STRIKE_TIME_LOOKBACK = "9:31" # same-day reference time ET for the delta snapshot
SHORT_STRIKE_DELTA_MIN = None        # min abs delta of the intended short strike at lookback
SHORT_STRIKE_DELTA_MAX = None        # max abs delta of the intended short strike at lookback
EXIT_DELTA = 0.60                    # close when short leg abs delta reaches this
# ============================================================

PLATFORM_ENTRY_WINDOW = {"start": ENTRY_TIME, "end": ENTRY_END}

def on_session_start(ctx):
    ctx.state["snap"] = None
    ctx.state["snap_done"] = False
    ctx.state["gate_logged"] = False
    ctx.state["entered_today"] = False

def _side():
    return "put" if SIDE == "PCS" else "call"

def _find_wing(ctx, short_strike, side):
    chain = ctx.option_chain()
    if chain == None:
        return None
    
    best = None
    best_gap = None
    for o in chain:
        if o.option_type != side or o.mid == None:
            continue
        if side == "put" and o.strike >= short_strike:
            continue
        if side == "call" and o.strike <= short_strike:
            continue
        
        gap = abs(o.mid - 0.05)
        if best_gap == None or gap < best_gap:
            best = o.strike
            best_gap = gap

    # Fallback to MAX_WIDTH if no ~0.05 mid strike is found
    if best == None:
        best = (short_strike - MAX_WIDTH) if side == "put" else (short_strike + MAX_WIDTH)
        o = ctx.option(best, side)
        if o == None or o.mid == None:
            return None

    return best

def _capture_lookback(ctx):
    if ctx.state["snap_done"]:
        return
    if not ctx.between(SHORT_STRIKE_TIME_LOOKBACK, "16:00"):
        return
        
    chain = ctx.option_chain()
    if chain == None:
        return
        
    side = _side()
    snap = {}
    for o in chain:
        if o.option_type == side and o.delta != None:
            snap[o.strike] = abs(o.delta)
    
    if len(snap) == 0:
        return
        
    ctx.state["snap"] = snap
    ctx.state["snap_done"] = True
    ctx.log("entry", reason="lookback_snapshot", time=SHORT_STRIKE_TIME_LOOKBACK, strikes=len(snap))

def _entry_allowed(ctx, strike):
    if SHORT_STRIKE_DELTA_MIN == None and SHORT_STRIKE_DELTA_MAX == None:
        return True
        
    snap = ctx.state["snap"]
    d = snap.get(strike) if snap != None else None
    if d == None:
        return False
        
    if SHORT_STRIKE_DELTA_MIN != None and ctx.cmp(d, SHORT_STRIKE_DELTA_MIN) < 0:
        return False
    if SHORT_STRIKE_DELTA_MAX != None and ctx.cmp(d, SHORT_STRIKE_DELTA_MAX) > 0:
        return False
        
    return True

def build_spread(ctx):
    side = _side()
    short_strike = ctx.find_strike_by_delta(side, ENTRY_DELTA)
    if short_strike == None:
        return None
        
    o_short = ctx.option(short_strike, side)
    if o_short == None or o_short.mid == None:
        return None
        
    wing_strike = _find_wing(ctx, short_strike, side)
    if wing_strike == None:
        return None
        
    o_wing = ctx.option(wing_strike, side)
    if o_wing == None or o_wing.mid == None:
        return None
        
    credit = o_short.mid - o_wing.mid
    if ctx.cmp(credit, MIN_PREMIUM) < 0 or ctx.cmp(credit, 0.0) <= 0:
        return None
        
    entry_legs = [
        ctx.leg(o_short.instrument, "sell", 1), 
        ctx.leg(o_wing.instrument, "buy", 1)
    ]
    
    return [entry_legs, ctx.snap_to_tick(credit), "credit"]

def _manage(ctx):
    for t in ctx.trades():
        if t.status != "open":
            continue
            
        short_leg = None
        for p in t.legs:
            if p.direction == "short":
                short_leg = p
                break
                
        if short_leg == None:
            continue
            
        o = ctx.option(short_leg.instrument.strike, short_leg.instrument.option_type)
        if o == None or o.delta == None:
            continue
            
        if ctx.cmp(abs(o.delta), EXIT_DELTA) >= 0:
            ctx.log("exit", reason="short_delta_stop", trade=t.label)
            ctx.close_trade(t, "short_delta_stop")

def on_tick(ctx):
    _manage(ctx)
    _capture_lookback(ctx)
    
    if ctx.state["entered_today"] or not ctx.between(ENTRY_TIME, ENTRY_END):
        return
        
    side = _side()
    strike = ctx.find_strike_by_delta(side, ENTRY_DELTA)
    if strike == None:
        return
        
    if not _entry_allowed(ctx, strike):
        if not ctx.state["gate_logged"]:
            ctx.state["gate_logged"] = True
            ctx.log("entry", reason="lookback_filter", strike=strike)
        return
        
    ctx.state["entered_today"] = True
    ctx.open_trade("spread", build_spread)