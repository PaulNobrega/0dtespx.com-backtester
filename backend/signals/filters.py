"""Entry filters shared by every 0DTE SPX entry model.

These are the WhisperTrades-native gates (VIX level band, price-move gates,
economic-event windows) plus the non-WhisperTrades gates this backtester
computes itself (multi-candle ORB confirmation, GEX distance derived from the
simulated 0DTE chain, SPX beta weight). Each filter is emitted as plain
Starlark lines that read only the documented ``ctx`` surface, and each carries
its own ``None`` guards so a thin-data tick returns "no trade now" rather than
raising.
"""

from __future__ import annotations

from typing import Any, Optional


def emit_volatility_gate(p: dict[str, Any]) -> list[str]:
    """VIX level / percentile-rank / volatility-move gate."""
    out: list[str] = []

    vix_min = _num(p.get("VIX_MIN"))
    vix_max = _num(p.get("VIX_MAX"))
    if vix_min is not None or vix_max is not None:
        out.append("vix = ctx.vix()")
        out.append("if vix == None:")
        out.append("    return")
        if vix_min is not None:
            out.append("if ctx.cmp(vix, %.6f) < 0:" % vix_min)
            out.append("    return")
        if vix_max is not None:
            out.append("if ctx.cmp(vix, %.6f) > 0:" % vix_max)
            out.append("    return")

    rank_min = _num(p.get("VIX_RANK_MIN"))
    rank_max = _num(p.get("VIX_RANK_MAX"))
    if rank_min is not None and rank_max is not None and (rank_min > 0 or rank_max < 100):
        out.append('vrank = ctx.state["vix_rank"]')
        out.append("if vrank != None:")
        if rank_min > 0:
            out.append("    if ctx.cmp(vrank, %.6f) < 0:" % rank_min)
            out.append("        return")
        if rank_max < 100:
            out.append("    if ctx.cmp(vrank, %.6f) > 0:" % rank_max)
            out.append("        return")

    iv_rank_min = _num(p.get("IV_RANK_MIN"))
    iv_rank_max = _num(p.get("IV_RANK_MAX"))
    if (iv_rank_min is not None and iv_rank_min > 0) or (iv_rank_max is not None and iv_rank_max < 100):
        out.append('ivr = ctx.state["iv_rank"]')
        out.append("if ivr != None:")
        if iv_rank_min is not None and iv_rank_min > 0:
            out.append("    if ctx.cmp(ivr, %.6f) < 0:" % iv_rank_min)
            out.append("        return")
        if iv_rank_max is not None and iv_rank_max < 100:
            out.append("    if ctx.cmp(ivr, %.6f) > 0:" % iv_rank_max)
            out.append("        return")

    vol_move = _num(p.get("VOL_MOVE_PCT"))
    if vol_move is not None and vol_move > 0:
        out.append("vo = ctx.vix_open()")
        out.append("v = ctx.vix()")
        out.append("if vo == None or v == None:")
        out.append("    return")
        out.append("chg = ((v - vo) / vo) * 100.0")
        out.append("if ctx.cmp(chg, 0.0) < 0:")
        out.append("    chg = -chg")
        out.append("if ctx.cmp(chg, %.6f) < 0:" % vol_move)
        out.append("    return")

    return out


def emit_price_move_gate(p: dict[str, Any]) -> list[str]:
    """Move-from-open / move-from-today's-high/low filters."""
    out: list[str] = []

    move_open = _pct(p.get("MOVE_FROM_OPEN"))
    if move_open is not None:
        out.append("sm = ctx.spx_change_pct()")
        out.append("if sm == None:")
        out.append("    return")
        out.append("if ctx.cmp(sm, %.8f) < 0:" % move_open)
        out.append("    return")

    from_high = _pct(p.get("MOVE_FROM_TODAY_HIGH"))
    if from_high is not None:
        out.append('hi = ctx.state.get("day_high")')
        out.append("spx = ctx.spx()")
        out.append("if hi == None or spx == None:")
        out.append("    return")
        out.append("drop = (hi - spx) / hi")
        out.append("if ctx.cmp(drop, %.8f) < 0:" % from_high)
        out.append("    return")

    from_low = _pct(p.get("MOVE_FROM_TODAY_LOW"))
    if from_low is not None:
        out.append('lo = ctx.state.get("day_low")')
        out.append("spx = ctx.spx()")
        out.append("if lo == None or spx == None:")
        out.append("    return")
        out.append("rise = (spx - lo) / lo")
        out.append("if ctx.cmp(rise, %.8f) < 0:" % from_low)
        out.append("    return")

    return out


def emit_trend_filter(p: dict[str, Any]) -> list[str]:
    """EMA / SMA crossover and price-vs-MA regime filters.

    MA values are computed offline from historical SPX and injected per session
    day into ``ctx.state``; the strategy compares them and never re-derives.
    """
    out: list[str] = []
    ema_len = p.get("EMA_LENGTH")
    sma_len = p.get("SMA_LENGTH")
    mode_e = str(p.get("EMA_PRICE_MODE", "NONE")).upper()
    mode_s = str(p.get("SMA_PRICE_MODE", "NONE")).upper()

    if p.get("EMA_ENABLED") and mode_e != "NONE":
        thr = _num(p.get("EMA_THRESHOLD_PCT"), 0.0) or 0.0
        out.append('ema = ctx.state.get("ema_%s")' % ema_len)
        out.append("if ema == None:")
        out.append("    return")
        out.append("spx = ctx.spx()")
        out.append("if spx == None:")
        out.append("    return")
        if mode_e == "PRICE_ABOVE_EMA":
            out.append("if ctx.cmp(spx, ema * (1.0 + %.8f)) < 0:" % thr)
            out.append("    return")
        elif mode_e == "PRICE_BELOW_EMA":
            out.append("if ctx.cmp(spx, ema * (1.0 - %.8f)) > 0:" % thr)
            out.append("    return")
        elif mode_e == "EMA_CROSS_UP":
            out.append('pe = ctx.state.get("prev_ema_%s")' % ema_len)
            out.append('pp = ctx.state.get("prev_spx")')
            out.append('ctx.state["prev_ema_%s"] = ema' % ema_len)
            out.append('ctx.state["prev_spx"] = spx')
            out.append("if pe == None or pp == None:")
            out.append("    return")
            out.append("if ctx.cmp(pp, pe) >= 0 or ctx.cmp(spx, ema) <= 0:")
            out.append("    return")
        elif mode_e == "EMA_CROSS_DOWN":
            out.append('pe = ctx.state.get("prev_ema_%s")' % ema_len)
            out.append('pp = ctx.state.get("prev_spx")')
            out.append('ctx.state["prev_ema_%s"] = ema' % ema_len)
            out.append('ctx.state["prev_spx"] = spx')
            out.append("if pe == None or pp == None:")
            out.append("    return")
            out.append("if ctx.cmp(pp, pe) <= 0 or ctx.cmp(spx, ema) >= 0:")
            out.append("    return")

    if p.get("SMA_ENABLED") and mode_s != "NONE":
        thr = _num(p.get("SMA_THRESHOLD_PCT"), 0.0) or 0.0
        out.append('sma = ctx.state.get("sma_%s")' % sma_len)
        out.append("if sma == None:")
        out.append("    return")
        out.append("spx = ctx.spx()")
        out.append("if spx == None:")
        out.append("    return")
        if mode_s == "PRICE_ABOVE_SMA":
            out.append("if ctx.cmp(spx, sma * (1.0 + %.8f)) < 0:" % thr)
            out.append("    return")
        elif mode_s == "PRICE_BELOW_SMA":
            out.append("if ctx.cmp(spx, sma * (1.0 - %.8f)) > 0:" % thr)
            out.append("    return")
        elif mode_s == "SMA_CROSS_UP":
            out.append('ps = ctx.state.get("prev_sma_%s")' % sma_len)
            out.append('ctx.state["prev_sma_%s"] = sma' % sma_len)
            out.append("if ps == None or ctx.cmp(sma, ps) <= 0:")
            out.append("    return")
        elif mode_s == "SMA_CROSS_DOWN":
            out.append('ps = ctx.state.get("prev_sma_%s")' % sma_len)
            out.append('ctx.state["prev_sma_%s"] = sma' % sma_len)
            out.append("if ps == None or ctx.cmp(sma, ps) >= 0:")
            out.append("    return")

    return out


def emit_orb_range_tracking(p: dict[str, Any]) -> list[str]:
    """Track the opening-range high/low (side-effecting, runs before gates)."""
    out: list[str] = []
    rng_end = str(p.get("ORB_RANGE_END", "10:30"))
    first_bar = str(p.get("ORB_FIRST_BAR", "09:31"))
    out.append("# track the %s-%s opening range" % (first_bar, rng_end))
    out.append('if ctx.between("%s", "%s"):' % (first_bar, rng_end))
    out.append("    if ctx.state.get(\"orb_high\") == None:")
    out.append("        ctx.state[\"orb_high\"] = ctx.spx()")
    out.append("        ctx.state[\"orb_low\"] = ctx.spx()")
    out.append("    else:")
    out.append("        if ctx.cmp(ctx.spx(), ctx.state[\"orb_high\"]) > 0:")
    out.append("            ctx.state[\"orb_high\"] = ctx.spx()")
    out.append("        if ctx.cmp(ctx.spx(), ctx.state[\"orb_low\"]) < 0:")
    out.append("            ctx.state[\"orb_low\"] = ctx.spx()")
    out.append("")
    return out


def emit_orb_streak(p: dict[str, Any]) -> list[str]:
    """Consecutive-close confirmation beyond the padded opening range."""
    out: list[str] = []
    padding = _pct(p.get("ORB_PADDING_PCT"), 0.0) or 0.0
    candles = max(int(p.get("ORB_CONFIRMATION_CANDLES", 1) or 1), 1)
    out.append("hi = ctx.state.get(\"orb_high\")")
    out.append("lo = ctx.state.get(\"orb_low\")")
    out.append("spx = ctx.spx()")
    out.append("if hi == None or lo == None or spx == None:")
    out.append("    return")
    out.append("pad = spx * %.8f" % padding)
    out.append("if ctx.cmp(spx, hi + pad) >= 0:")
    out.append("    ctx.state[\"streak\"] = ctx.state.get(\"streak\", 0) + 1")
    out.append("elif ctx.cmp(spx, lo - pad) <= 0:")
    out.append("    ctx.state[\"streak\"] = ctx.state.get(\"streak\", 0) - 1")
    out.append("else:")
    out.append("    ctx.state[\"streak\"] = 0")
    out.append("if ctx.cmp(streak_abs(ctx.state[\"streak\"]), %d) < 0:" % candles)
    out.append("    return")
    direction = str(p.get("ORB_DIRECTION", "BOTH")).upper()
    if direction == "UP":
        out.append("if ctx.cmp(ctx.state[\"streak\"], 0) < 0:")
        out.append("    return")
    elif direction == "DOWN":
        out.append("if ctx.cmp(ctx.state[\"streak\"], 0) > 0:")
        out.append("    return")
    return out


def emit_orb_fade_gate(p: dict[str, Any]) -> list[str]:
    """Fade an over-extension beyond the opening range back toward the open."""
    out: list[str] = []
    fade_pct = _pct(p.get("ORB_FADE_PCT"), 0.004) or 0.004
    before = str(p.get("ORB_FADE_BEFORE", "11:00"))
    direction = str(p.get("ORB_DIRECTION", "BOTH")).upper()

    out.append('if not ctx.between("09:31", "%s"):' % before)
    out.append("    return")
    out.append('ref = ctx.spx_open()')
    out.append('spx = ctx.spx()')
    out.append("if ref == None or spx == None:")
    out.append("    return")
    out.append("if ctx.cmp(ctx.spx_change_pct(), %.8f) > 0:" % (-fade_pct))
    out.append("    pass  # extended below the open")
    out.append("elif ctx.cmp(ctx.spx_change_pct(), %.8f) < 0:" % fade_pct)
    out.append("    pass  # extended above the open")
    out.append("else:")
    out.append("    return")
    if direction == "UP":
        out.append("if ctx.cmp(ctx.spx_change_pct(), 0.0) < 0:")
        out.append("    return")
    elif direction == "DOWN":
        out.append("if ctx.cmp(ctx.spx_change_pct(), 0.0) > 0:")
        out.append("    return")
    return out


def emit_gex_gate(p: dict[str, Any]) -> list[str]:
    """Dealer-gamma regime gate, computed offline and injected per day."""
    out: list[str] = []
    gmin = _num(p.get("GEX_MIN"))
    wall_call = _pct(p.get("GEX_FROM_CALL_WALL_PCT"), 0.0) or 0.0
    wall_put = _pct(p.get("GEX_FROM_PUT_WALL_PCT"), 0.0) or 0.0
    flip = _pct(p.get("GEX_FROM_FLIP_PCT"), 0.0) or 0.0

    out.append('g = ctx.state.get("gex_total")')
    out.append("if g == None:")
    out.append("    return")
    if gmin is not None:
        out.append("if ctx.cmp(g, %.6f) < 0:" % gmin)
        out.append("    return")
    out.append('cw = ctx.state.get("gex_from_call_wall")')
    out.append('pw = ctx.state.get("gex_from_put_wall")')
    out.append('fl = ctx.state.get("gex_from_flip")')
    out.append("if cw == None or pw == None or fl == None:")
    out.append("    return")
    out.append("if ctx.cmp(cw, %.8f) < 0:" % wall_call)
    out.append("    return")
    out.append("if ctx.cmp(pw, %.8f) < 0:" % wall_put)
    out.append("    return")
    if flip > 0:
        out.append("if ctx.cmp(fl, 0.0) >= 0:")
        out.append("    if ctx.cmp(fl, %.8f) < 0:" % flip)
        out.append("        return")
    return out


def emit_beta_weight_gate(p: dict[str, Any]) -> list[str]:
    """SPX beta-weight band gate (hedged book), injected per day."""
    out: list[str] = []
    bmin = _num(p.get("BETA_WEIGHT_MIN"))
    bmax = _num(p.get("BETA_WEIGHT_MAX"))
    out.append('bw = ctx.state.get("beta_weight")')
    out.append("if bw == None:")
    out.append("    return")
    if bmin is not None:
        out.append("if ctx.cmp(bw, %.6f) < 0:" % bmin)
        out.append("    return")
    if bmax is not None:
        out.append("if ctx.cmp(bw, %.6f) > 0:" % bmax)
        out.append("    return")
    return out


# ---------------------------------------------------------------------------
# numerics
# ---------------------------------------------------------------------------


def _num(value: Any, default: Optional[float] = None) -> Optional[float]:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _pct(value: Any, default: Optional[float] = None) -> Optional[float]:
    """Normalize a percentage-like parameter to a fraction.

    The catalog convention is whole percents: 100 means 100%, so values >= 1
    are divided by 100 (25 -> 0.25). Values below 1 are legacy fractions and
    pass through unchanged.
    """
    n = _num(value, None)
    if n is None:
        return default
    if abs(n) >= 1.0:
        return n / 100.0
    return n


__all__ = [
    "emit_volatility_gate",
    "emit_price_move_gate",
    "emit_trend_filter",
    "emit_orb_range_tracking",
    "emit_orb_streak",
    "emit_orb_fade_gate",
    "emit_gex_gate",
    "emit_beta_weight_gate",
]
