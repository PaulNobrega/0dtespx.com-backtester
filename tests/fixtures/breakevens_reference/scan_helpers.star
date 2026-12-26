# Frozen reference (tests/test_strategy_step_budget.py): the chain-scan strike helpers as generated
# before the linear BREAKEVENS search -- _near, _ladder, _mid and _wing with every wing method.
# Do not edit.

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
    # `value`: WIDTH points, |delta| or PREMIUM mid; a tie goes nearer the anchor.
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
        if method == "WIDTH":
            gap = dist - value
        elif method == "DELTA":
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
