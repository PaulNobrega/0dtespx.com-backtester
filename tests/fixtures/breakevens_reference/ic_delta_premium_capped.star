# Frozen reference (tests/test_strategy_step_budget.py): the SHORT_EM_RULE BREAKEVENS builder and
# its helpers as generated before the linear search (module constants kept). Do not edit.
# params: {"LONG_CALL_METHOD": "PREMIUM", "LONG_CALL_VALUE": 0.3, "LONG_PUT_METHOD": "DELTA", "LONG_PUT_VALUE": 0.04, "MAX_SPREAD_WIDTH": 30, "SHORT_EM_PCT": 100, "SHORT_EM_RULE": "BREAKEVENS", "STRUCTURE": "ic", "signal_type": "time"}

PLATFORM_ENTRY_WINDOW = {"start": "09:45", "end": "15:59"}

STRUCTURE = "ic"

MAX_TRADES = 1

SHORT_EM_RULE = "BREAKEVENS"

_TERMINAL = ["closed", "stopped", "not_filled"]

LONG_CALL_VALUE = 0.3

LONG_PUT_VALUE = 0.04

MAX_SPREAD_WIDTH = 30.0

POSITION_SIZE = 1

SHORT_EM_PCT = 100.0

_ALLOWED_WEEKDAYS = [0, 1, 2, 3, 4]

_EVENT_OFF_DATES = []

def _near(ctx, side, x):
    # Listed `side` strike nearest x (tie: further OTM); None outside the listed strikes.
    chain = ctx.option_chain()
    if chain == None or x == None:
        return None
    best = None
    gap = 0.0
    lo = False
    hi = False
    for o in chain:
        if o == None or o.option_type != side or o.strike == None:
            continue
        d = o.strike - x
        lo = lo or d <= 0
        hi = hi or d >= 0
        d = d if d >= 0 else -d
        c = 1 if best == None else ctx.cmp(gap, d)
        if c > 0 or (c == 0 and (o.strike < best if side == "put" else o.strike > best)):
            best = o.strike
            gap = d
    return best if lo and hi else None

def _mid(ctx, k, side):
    # Mid of the option at strike k (None: no strike or no quote).
    o = ctx.option(k, side) if k != None else None
    return o.mid if o != None else None

def _ladder(ctx, side, spx, e):
    # `side` strikes from the money out to two beyond spx -/+ e (all, if it is beyond them).
    chain = ctx.option_chain()
    a = _near(ctx, side, spx)
    if chain == None or a == None:
        return []
    put = side == "put"
    t = _near(ctx, side, spx - e if put else spx + e)
    out = []
    more = -1
    for k in sorted([o.strike for o in chain if o != None and o.option_type == side and o.strike != None],
                    reverse=put):
        if (k > a) if put else (k < a):
            continue
        out.append(k)
        if k == t:
            more = 0
        elif more >= 0:
            more += 1
        if more == 2:
            break
    return out

def _wing(ctx, side, anchor, method, value, cap):
    # Listed strike beyond `anchor` out of the money (at most `cap` away) nearest
    # `value`: |delta| or PREMIUM mid; a tie goes nearer the anchor.
    if anchor == None or value == None:
        return None
    chain = ctx.option_chain()
    if chain == None:
        return None
    best = None
    best_gap = 0.0
    best_dist = 0.0
    for o in chain:
        if o == None or o.option_type != side or o.strike == None:
            continue
        dist = anchor - o.strike if side == "put" else o.strike - anchor
        if ctx.cmp(dist, 0.0) <= 0:
            continue
        if cap != None and ctx.cmp(dist, cap) > 0:
            continue
        if method == "DELTA":
            if o.delta == None:
                continue
            gap = (o.delta if o.delta >= 0 else -o.delta) - value
        else:
            if o.mid == None:
                continue
            gap = o.mid - value
        if gap < 0:
            gap = -gap
        if best == None or ctx.cmp(gap, best_gap) < 0 or (ctx.cmp(gap, best_gap) == 0 and dist < best_dist):
            best = o.strike
            best_gap = gap
            best_dist = dist
    return best

def build_ic(ctx):
    spx = ctx.spx()
    if spx == None:
        return None
    em = ctx.expected_move()
    if em == None or ctx.cmp(em, 0.0) <= 0:
        return None
    e = em * SHORT_EM_PCT / 100.0  # the expected-move distance
    # SHORT_EM_RULE BREAKEVENS: each side's _ladder shorts priced with their wings (live mids); kept:
    # the pair whose breakevens (put - total credit, call + total credit) are nearest spx -/+ e
    cp = []
    for k in _ladder(ctx, "put", spx, e):
        m = [_mid(ctx, k, "put"), _mid(ctx, _wing(ctx, "put", k, "DELTA", LONG_PUT_VALUE, MAX_SPREAD_WIDTH), "put")]
        if None not in m:
            cp.append([k, m[0] - m[1]])
    cc = []
    for k in _ladder(ctx, "call", spx, e):
        m = [_mid(ctx, k, "call"), _mid(ctx, _wing(ctx, "call", k, "PREMIUM", LONG_CALL_VALUE, MAX_SPREAD_WIDTH), "call")]
        if None not in m:
            cc.append([k, m[0] - m[1]])
    short_put = None
    short_call = None
    best = None
    for a in cp:
        for b in cc:
            if a[0] > b[0]:
                continue
            c = a[1] + b[1]
            dp = spx - a[0] + c - e
            dc = b[0] - spx + c - e
            g = (dp if dp > 0 else -dp) + (dc if dc > 0 else -dc)
            if best == None or ctx.cmp(g, best) < 0:
                best = g
                short_put = a[0]
                short_call = b[0]
    if short_put == None or short_call == None:
        return None
    if short_put > short_call:
        return None
    long_put = _wing(ctx, "put", short_put, "DELTA", LONG_PUT_VALUE, MAX_SPREAD_WIDTH)
    if long_put == None:
        return None
    long_call = _wing(ctx, "call", short_call, "PREMIUM", LONG_CALL_VALUE, MAX_SPREAD_WIDTH)
    if long_call == None:
        return None
    sp = ctx.option(short_put, "put")
    lp = ctx.option(long_put, "put")
    sc = ctx.option(short_call, "call")
    lc = ctx.option(long_call, "call")
    if sp == None or sp.mid == None or lp == None or lp.mid == None or sc == None or sc.mid == None or lc == None or lc.mid == None:
        return None
    credit = (sp.mid + sc.mid) - (lp.mid + lc.mid)
    if ctx.cmp(credit, 0.0) <= 0 or ctx.cmp(ctx.snap_to_tick(credit), 0.0) <= 0:
        return None

    return [[ctx.leg(sp, "sell", POSITION_SIZE), ctx.leg(lp, "buy", POSITION_SIZE), ctx.leg(sc, "sell", POSITION_SIZE), ctx.leg(lc, "buy", POSITION_SIZE)], ctx.snap_to_tick(credit), "credit"]

