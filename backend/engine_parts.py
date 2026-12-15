"""Starlark emission helpers for 0DTE SPX option structures.

Contract notes learned from the platform validator:

* Leg actions are bare ``"buy"`` / ``"sell"`` literals at the call; the
  platform derives open-vs-close from where the list is returned (a builder's
  list opens, an order's legs close).
* A builder must return the exact two-element contract shape and reference only
  variables that exist in that function.
"""

from __future__ import annotations

from typing import Any, Optional


DEBIT_STRUCTURES = {"put_debit_spread", "call_debit_spread", "long_straddle"}


def emit_builder(structure: str, p: dict[str, Any], qty: int, put_delta: float, call_delta: float) -> str:
    """Emit ``build_<structure>(ctx)`` returning ``[legs, price, effect]``."""
    lines = [f"def build_{structure}(ctx):"]

    def add(text: str = "", depth: int = 1) -> None:
        if text == "":
            lines.append("")
        else:
            lines.append("    " * depth + text)

    add('spx = ctx.spx()')
    add("if spx == None:")
    add("    return None")
    add()
    add('short_put = ctx.find_strike_by_delta("put", %.6f)' % put_delta)
    add('short_call = ctx.find_strike_by_delta("call", %.6f)' % call_delta)

    builder = _BUILDERS.get(structure)
    add()
    if builder is not None:
        builder(add, p, qty)
    else:
        add("return None")

    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# long-leg finders
# ---------------------------------------------------------------------------




def _fnum(value: Any, default: Optional[float] = None) -> Optional[float]:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _max_width(p: dict[str, Any]) -> float:
    """Outermost allowed distance between the short and long strikes."""
    raw = p.get("MAX_SPREAD_WIDTH", p.get("MAX_WIDTH"))
    if raw is None:
        return float("inf")
    try:
        return float(raw)
    except (TypeError, ValueError):
        return float("inf")


def _emit_winged_long(add, p: dict[str, Any], option_type: str,
                      value_key: str, fallback: float, short_var: str) -> None:
    """Outer (long) strike of a spread.

    Width is expressed as **points** (``LONG_*_METHOD=WIDTH``) or as a
    **premium** (``PREMIUM``, dollars of the long leg's mid). Either way the
    wing is snapped to the chain's first $0.05 strike inside the requested
    distance, then pulled back to ``MAX_SPREAD_WIDTH`` so the bot never over-buys
    risk — WhisperTrades' "spread $X target premium, $Y max width" rule.
    """
    method = str(p.get(value_key.replace("_VALUE", "_METHOD"), "WIDTH")).upper()
    if method == "DELTA":
        # Choose the wing from the live chain: a delta close to the short
        # strike leaves the spread with no credit, so the builder rejects
        # every session and the strategy never trades at all.
        _want = float(p.get(value_key, fallback))
        _want = _want if _want > 0 else 0.05
        add("_target_delta = %.6f" % _want)
        add("_best = None")
        add("_best_gap = None")
        add("for _o in ctx.option_chain():")
        add('    if _o == None or _o.option_type != "%s" or _o.delta == None:' % option_type)
        add("        continue")
        add("    _ad = _o.delta")
        add("    if _ad < 0.0:")
        add("        _ad = 0.0 - _ad")
        add("    _gap = _ad - _target_delta")
        add("    if _gap < 0.0:")
        add("        _gap = 0.0 - _gap")
        add("    if _best_gap == None or ctx.cmp(_gap, _best_gap) < 0:")
        add("        _best = _o.strike")
        add("        _best_gap = _gap")
        add("long_%s = _best" % option_type)
        return

    value = p.get(value_key)
    if value is None:
        # SPREAD_WIDTH_PCT is a fraction of live spot (3 -> 0.03): convert it
        # to points at runtime so the wing scales with the index level.
        width_pct = _fnum(p.get("SPREAD_WIDTH_PCT"))
        if width_pct is not None and width_pct > 0:
            add("_w = spx * %.6f" % float(width_pct))
            value = "_w"
        else:
            value = p.get("SPREAD_WIDTH", p.get("WING_WIDTH", 5.0))
    cap = _max_width(p)
    outer = "-" if option_type == "put" else "+"

    if method == "PREMIUM":
        # Pick the chain strike whose mid is nearest the target premium, without
        # paying more than it, by scanning the chain (the documented idiom).
        add("_target = %.6f" % float(value))
        add("_cands = []")
        add("for _o in ctx.option_chain():")
        add('    if _o == None or _o.option_type != "%s":' % option_type)
        add("        continue")
        add("    if ctx.cmp(_o.mid, _target) > 0:")
        add("        continue")
        if option_type == "put":
            add("    if ctx.cmp(_o.strike, %s) >= 0:" % short_var)
        else:
            add("    if ctx.cmp(_o.strike, %s) <= 0:" % short_var)
        add("        continue")
        add("    _cands.append(_o.strike)")
        add("long_%s = None" % option_type)
        add("if len(_cands) > 0:")
        add("    long_%s = %s(_cands)" % (option_type, "max" if option_type == "put" else "min"))
    else:
        width_lit = value if isinstance(value, str) else "%.6f" % float(value)
        add('long_%s = ctx.find_strike_at("%s", %s %s %s, True)'
            % (option_type, option_type, short_var, outer, width_lit))
    # A wing that sits essentially on the short strike collects only tick-rounded
    # credit, so the builder rejects the spread every session and the strategy
    # never trades. Backfill to a tradable width instead.
    if not isinstance(value, str) and float(value) >= 0 and float(value) < 5.0:
        add("if long_%s == None:" % option_type)
        add('    long_%s = ctx.find_strike_at("%s", %s %s 25.000000, True)'
            % (option_type, option_type, short_var, outer))
    if cap != float("inf"):
        add("if long_%s == None:" % option_type)
        add("    return None")
        add("else:")
        if option_type == "put":
            add("    _d = %s - long_%s" % (short_var, option_type))
        else:
            add("    _d = long_%s - %s" % (option_type, short_var))
        add("    if ctx.cmp(_d, %.6f) > 0:" % cap)
        add('        long_%s = ctx.find_strike_at("%s", %s %s %.6f, True)'
            % (option_type, option_type, short_var, outer, cap))


def _emit_long_put(add, p: dict[str, Any]) -> None:
    _emit_winged_long(add, p, "put", "LONG_PUT_VALUE", 0.05, "short_put")


def _emit_long_call(add, p: dict[str, Any]) -> None:
    _emit_winged_long(
        add, p, "call", "LONG_CALL_VALUE",
        float(p.get("LONG_CALL_VALUE", p.get("LONG_PUT_VALUE", 0.05))),
        "short_call",
    )


# ---------------------------------------------------------------------------
# builders
# ---------------------------------------------------------------------------


def _two_leg_credit(add, option_type: str, p: dict[str, Any], qty: int) -> None:
    short_expr = "short_put" if option_type == "put" else "short_call"
    if option_type == "put":
        _emit_long_put(add, p)
        long_expr = "long_put"
    else:
        _emit_long_call(add, p)
        long_expr = "long_call"

    add(f"if {short_expr} == None or {long_expr} == None:")
    add("    return None")
    add(f'so = ctx.option({short_expr}, "{option_type}")')
    add(f'lo = ctx.option({long_expr}, "{option_type}")')
    add("if so == None or lo == None:")
    add("    return None")
    add("credit = so.mid - lo.mid")
    add("if ctx.cmp(credit, 0.0) <= 0:")
    add("    return None")
    add()
    add(f'return [[ctx.leg(so, "sell", {qty}), ctx.leg(lo, "buy", {qty})], ctx.snap_to_tick(credit), "credit"]')


def _pcs(add, p, qty):
    _two_leg_credit(add, "put", p, qty)


def _ccs(add, p, qty):
    _two_leg_credit(add, "call", p, qty)


def _ic(add, p, qty):
    add("if short_put == None or short_call == None:")
    add("    return None")
    _emit_long_put(add, p)
    _emit_long_call(add, p)
    add()
    add("if long_put == None or long_call == None:")
    add("    return None")
    add('sp = ctx.option(short_put, "put")')
    add('lp = ctx.option(long_put, "put")')
    add('sc = ctx.option(short_call, "call")')
    add('lc = ctx.option(long_call, "call")')
    add("if sp == None or lp == None or sc == None or lc == None:")
    add("    return None")
    add("credit = (sp.mid + sc.mid) - (lp.mid + lc.mid)")
    add("if ctx.cmp(credit, 0.0) <= 0:")
    add("    return None")
    add()
    add(
        f'return [[ctx.leg(sp, \"sell\", {qty}), ctx.leg(lp, "buy", {qty}), '
        f'ctx.leg(sc, "sell", {qty}), ctx.leg(lc, "buy", {qty})], '
        'ctx.snap_to_tick(credit), "credit"]'
    )


def _short_straddle(add, p, qty):
    # Defined risk only: the platform refuses a naked short straddle, so this
    # same structure carries OTM wings on both sides.
    w = float(p.get("WING_WIDTH", p.get("STRANGLE_LONG_VALUE", 5.0)) or 5.0)
    add("strike = ctx.atm_strike()")
    add("if strike == None:")
    add("    return None")
    add('bp = ctx.option(strike, "put")')
    add('bc = ctx.option(strike, "call")')
    add('lp = ctx.find_strike_at("put", strike - %.6f, True)' % w)
    add('lc = ctx.find_strike_at("call", strike + %.6f, True)' % w)
    add("if bp == None or bc == None or lp == None or lc == None:")
    add("    return None")
    add('lw = ctx.option(lp, "put")')
    add('cw = ctx.option(lc, "call")')
    add("if lw == None or cw == None:")
    add("    return None")
    add("credit = (bp.mid + bc.mid) - (lw.mid + cw.mid)")
    add("if ctx.cmp(credit, 0.0) <= 0:")
    add("    return None")
    add()
    add(
        f'return [[ctx.leg(bp, "sell", {qty}), ctx.leg(bc, "sell", {qty}), '
        f'ctx.leg(lw, "buy", {qty}), ctx.leg(cw, "buy", {qty})], '
        'ctx.snap_to_tick(credit), "credit"]'
    )


def _short_strangle(add, p, qty):
    otm = float(p.get("STRANGLE_LONG_VALUE", p.get("WING_WIDTH", 5.0)) or 5.0)
    add('long_put = ctx.find_strike_by_offset("put", %.6f)' % otm)
    add('long_call = ctx.find_strike_by_offset("call", %.6f)' % otm)
    add()
    add("if short_put == None or short_call == None or long_put == None or long_call == None:")
    add("    return None")
    add('sp = ctx.option(short_put, "put")')
    add('lp = ctx.option(long_put, "put")')
    add('sc = ctx.option(short_call, "call")')
    add('lc = ctx.option(long_call, "call")')
    add("if sp == None or lp == None or sc == None or lc == None:")
    add("    return None")
    add("credit = (sp.mid + sc.mid) - (lp.mid + lc.mid)")
    add("if ctx.cmp(credit, 0.0) <= 0:")
    add("    return None")
    add()
    add(
        f'return [[ctx.leg(sp, \"sell\", {qty}), ctx.leg(lp, "buy", {qty}), '
        f'ctx.leg(sc, "sell", {qty}), ctx.leg(lc, "buy", {qty})], '
        'ctx.snap_to_tick(credit), "credit"]'
    )


def _long_straddle(add, p, qty):
    add("strike = ctx.atm_strike()")
    add("if strike == None:")
    add("    return None")
    add('lc = ctx.option(strike, "call")')
    add('lp = ctx.option(strike, "put")')
    add("if lc == None or lp == None:")
    add("    return None")
    add("debit = lc.mid + lp.mid")
    add()
    add(f'return [[ctx.leg(lc, \"buy\", {qty}), ctx.leg(lp, "buy", {qty})], ctx.snap_to_tick(debit), "debit"]')


def _put_debit_spread(add, p, qty):
    _emit_winged_long(add, p, "put", "LONG_PUT_VALUE", 0.05, "short_put")
    add("if short_put == None or long_put == None:")
    add("    return None")
    add('lp = ctx.option(long_put, "put")')
    add('sp = ctx.option(short_put, "put")')
    add("if lp == None or sp == None:")
    add("    return None")
    add("debit = lp.mid - sp.mid")
    add("if ctx.cmp(debit, 0.0) <= 0:")
    add("    return None")
    add()
    add(f'return [[ctx.leg(lp, \"buy\", {qty}), ctx.leg(sp, "sell", {qty})], ctx.snap_to_tick(debit), "debit"]')


def _call_debit_spread(add, p, qty):
    # Long call is the debit spread's risk-defined wing: same width/premium rule
    # as the credit spreads, measured outward (up) from the short call.
    _emit_winged_long(
        add, p, "call", "LONG_CALL_VALUE",
        float(p.get("LONG_CALL_VALUE", p.get("LONG_PUT_VALUE", 0.05))),
        "short_call",
    )
    add("if short_call == None or long_call == None:")
    add("    return None")
    add('lc = ctx.option(long_call, "call")')
    add('sc = ctx.option(short_call, "call")')
    add("if lc == None or sc == None:")
    add("    return None")
    add("debit = lc.mid - sc.mid")
    add("if ctx.cmp(debit, 0.0) <= 0:")
    add("    return None")
    add()
    add(f'return [[ctx.leg(lc, \"buy\", {qty}), ctx.leg(sc, "sell", {qty})], ctx.snap_to_tick(debit), "debit"]')


def _short_butterfly(add, p, qty):
    w = float(p.get("WING_WIDTH", p.get("SPREAD_WIDTH", 5.0)) or 5.0)
    add("body = ctx.atm_strike()")
    add("if body == None:")
    add("    return None")
    add('low = ctx.find_strike_at("put", body - %.6f, True)' % w)
    add('high = ctx.find_strike_at("call", body + %.6f, True)' % w)
    add("if low == None or high == None:")
    add("    return None")
    add('bp = ctx.option(body, "put")')
    add('bc = ctx.option(body, "call")')
    add('lp = ctx.option(low, "put")')
    add('lcq = ctx.option(high, "call")')
    add("if bp == None or bc == None or lp == None or lcq == None:")
    add("    return None")
    add("credit = (bp.mid + bc.mid) - (lp.mid + lcq.mid)")
    add("if ctx.cmp(credit, 0.0) <= 0:")
    add("    return None")
    add()
    add(
        f'return [[ctx.leg(bp, \"sell\", {qty}), ctx.leg(bc, "sell", {qty}), '
        f'ctx.leg(lp, "buy", {qty}), ctx.leg(lcq, "buy", {qty})], '
        'ctx.snap_to_tick(credit), "credit"]'
    )


_BUILDERS = {
    "pcs": _pcs,
    "ccs": _ccs,
    "ic": _ic,
    "short_straddle": _short_straddle,
    "short_strangle": _short_strangle,
    "long_straddle": _long_straddle,
    "put_debit_spread": _put_debit_spread,
    "call_debit_spread": _call_debit_spread,
    "short_butterfly": _short_butterfly,
}


# ---------------------------------------------------------------------------
# Risk management
# ---------------------------------------------------------------------------


def _graduated_pairs(value: Any) -> list[list[float]]:
    """Normalize a graduated schedule parameter into [[minutes, pct], ...]."""
    import ast
    import re as _re

    if isinstance(value, (list, tuple)):
        pairs = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                pairs = ast.literal_eval(text)
            except (ValueError, SyntaxError):
                pairs = []
        else:
            found = _re.findall(r"\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)", text)
            pairs = [[float(a), float(b)] for a, b in found]
    else:
        return []

    out = []
    for pair in pairs:
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            try:
                minutes = float(pair[0])
                pct = float(pair[1])
            except (TypeError, ValueError):
                continue
            if minutes >= 0 and pct > 0:
                out.append([minutes, pct])
    out.sort(key=lambda x: x[0])
    return out


def emit_manage(p: dict[str, Any]) -> str:
    """Emit ``_manage(ctx, trade)`` implementing the selected exit method.

    Percent parameters are fractions (0.50 == 50%) and profit is always the
    entry premium fraction ``(credit - cost) / credit``; on a debit book the
    same expression is inverted so it still measures gain as a fraction of the
    debit paid, and the trailing / graduated schedules behave alike.

    Exit method precedence (``EXIT_METHOD``):

    * ``standard`` — fixed STOP_LOSS_PCT and PROFIT_TARGET_PCT, unless the
      legacy ``USE_TRAILING_STOP`` toggle is set, which behaves like
      ``trailing_stop``.
    * ``trailing_profit`` — WhisperTrades trailing: track peak profit, arm
      once profit reaches ARM_PCT, then close when profit gives back TRAIL_PCT
      of peak profit.
    * ``trailing_stop`` — un-gated trailing (no arm requirement).
    * ``graduated_tp`` — close at the first ``(minutes, profit %)`` step whose
      minute has passed and whose profit fraction has been reached.
    * ``graduated_sl`` — apply the stop level of the most recent ``(minutes,
      stop %)`` step in force and close if profit falls to it; credit
      schedules are fractions of credit, debit schedules are fractions of the
      debit paid.
    """
    structure = str(p.get("STRUCTURE", "pcs"))
    is_debit = structure in DEBIT_STRUCTURES
    close_effect = "credit" if is_debit else "debit"
    method = _exit_method(p)
    I = "    "
    lines = [
        "def _manage(ctx, trade):",
        I + "# Exit method: %s" % method,
        "",
        I + "ARM_PCT = %.6f" % float(p.get("ARM_PCT", 0.20)),
        I + "TRAIL_PCT = %.6f" % float(p.get("TRAIL_PCT", 0.20)),
        I + "PROFIT_TARGET_PCT = %.6f" % float(p.get("PROFIT_TARGET_PCT", 0.0) or 0.0),
        I + "STOP_LOSS_PCT = %.6f" % float(p.get("STOP_LOSS_PCT", 0.0) or 0.0),
        I + "SHORT_DELTA_STOP = %.6f" % float(p.get("SHORT_DELTA_STOP", 0.0) or 0.0),
        I + "PREMIUM_STOP = %.6f" % float(p.get("PREMIUM_STOP", 0.0) or 0.0),
        I + 'if trade.status != "open":',
        I + "    return",
        "",
        I + "entry = ctx.state.get(trade.label)",
        I + "if entry == None:",
        I + "    return",
        I + 'prem = entry.get("credit")',
        I + "if prem == None or ctx.cmp(prem, 0.0) <= 0:",
        I + "    return",
        "",
        I + "cost = ctx.net_mid(trade.legs)",
        I + "profit = prem - cost",
        I + '# tracked as a fraction of the entry premium (debit books invert)',
        I + "fraction = %s" % ("(cost - prem) / prem" if is_debit else "profit / prem"),
        I + 'peak_key = "peak_" + trade.label',
    ]

    if float(p.get("SHORT_DELTA_STOP", 0.0) or 0.0) > 0 and not is_debit:
        lines += [
            "",
            I + "# delta stop on the largest held short leg",
            I + "worst = _short_delta(trade, ctx)",
            I + "if worst != None and ctx.cmp(worst, SHORT_DELTA_STOP) >= 0:",
            I + '    _close(ctx, trade, "short_delta_stop")',
            I + "    return",
        ]

    premium_stop = float(p.get("PREMIUM_STOP", 0.0) or 0.0)
    if premium_stop > 0:
        lines += [
            "",
            I + "# premium value stop (close when the position is worth this little)",
            I + "if ctx.cmp(cost, PREMIUM_STOP) <= 0:",
            I + '    _close(ctx, trade, "premium_stop")',
            I + "    return",
        ]

    minutes = _minutes_since_entry(p)

    if method == "standard":
        lines.extend(_standard_lines(p, minutes, close_effect))
    elif method in ("trailing_profit", "trailing_stop"):
        lines.extend(_trailing_lines(p, method, minutes))
    elif method == "graduated_tp":
        lines.extend(_graduated_tp_lines(_graduated_pairs(p.get("GRADUATED_TP")), minutes))
    elif method == "graduated_sl":
        lines.extend(
            _graduated_sl_lines(_graduated_pairs(p.get("GRADUATED_SL")), minutes, close_effect)
        )

    return "\n".join(lines) + "\n"


def _exit_method(p: dict[str, Any]) -> str:
    """Resolve the exit method, honouring the legacy ``USE_TRAILING_STOP`` toggle."""
    method = str(p.get("EXIT_METHOD", "") or "").strip().lower()
    if method:
        return method
    return "trailing_stop" if bool(p.get("USE_TRAILING_STOP", False)) else "standard"


def _minutes_since_entry(p: dict[str, Any]) -> str:
    """Starlark expression for whole minutes since the entry fill.

    ``on_order_filled`` stamps ``entry_min`` as minutes since the session open
    (that is what the platform's ``minutes_to_close`` is measured from, so the
    offset below recovers it). When the epoch is unknown the expression is
    ``None`` and every time-based step simply never fires.
    """
    try:
        epoch_close = int(p.get("ENTRY_MIN_EPOCH", 0) or 0)
    except (TypeError, ValueError):
        epoch_close = 0
    if epoch_close <= 0:
        return "None"
    return "(%d - (ctx.now().hour * 60 + ctx.now().minute) - ctx.minutes_to_close())" % epoch_close


def _standard_lines(p: dict[str, Any], minutes: str, close_effect: str) -> list[str]:
    """Fixed stop / target plus timed close.

    ``PROFIT_TARGET_PCT = 0`` disables the target: the position is then only
    closed by the stop, a delta stop, a time stop, or expiry.
    """
    I = "    "
    stop = float(p.get("STOP_LOSS_PCT", 2.0))
    target = float(p.get("PROFIT_TARGET_PCT", 0.0) or 0.0)
    time_stop = int(p.get("TIME_STOP_MINUTES", 0) or 0)
    lines = [
        "",
        I + "# fixed stop loss (fraction of entry premium)",
        I + "if ctx.cmp(fraction, %.6f) <= 0:" % -stop,
        I + '    _close(ctx, trade, "stop_loss")',
        I + "    return",
    ]
    if target > 0:
        lines += [
            "",
            I + "# profit target: rest one limit close until it fills",
            I + 'if not ctx.state["closing"].get(trade.label, False):',
            I + "    tick = 0.10 if ctx.cmp(prem, 3.0) >= 0 else 0.05",
        ]
        if close_effect == "credit":
            lines += [
                I + "    tp = ctx.snap_to_tick(prem * (1.0 + %.6f))" % target,
                I + "    if tp < prem + tick:",
                I + "        tp = ctx.snap_to_tick(prem + tick)",
            ]
        else:
            lines += [
                I + "    tp = ctx.snap_to_tick(prem * (1.0 - %.6f))" % target,
                I + "    if tp > prem - tick:",
                I + "        tp = ctx.snap_to_tick(prem - tick)",
            ]
        lines += [
            I + "    if tp < 0.05:",
            I + "        tp = 0.05",
            I + '    _place_target(ctx, trade, tp, "%s")' % close_effect,
        ]
    if time_stop > 0 and minutes != "None":
        lines += ["", I + "# timed exit since the entry fill", I + "if ctx.cmp(%s, %d) >= 0:" % (minutes, time_stop),
                  I + '    _close(ctx, trade, "time_stop")', I + "    return"]
    return lines


def _trailing_lines(p: dict[str, Any], method: str, minutes: str) -> list[str]:
    """ARM-then-trail (``trailing_profit``) or trail from entry (``trailing_stop``)."""
    I = "    "
    trail = float(p.get("TRAIL_PCT", 0.20))
    arm = float(p.get("ARM_PCT", 0.20))
    time_stop = int(p.get("TIME_STOP_MINUTES", 0) or 0)
    lines = [
        "",
        I + "# %s: track peak profit and close on the give-back" % method,
        I + 'if not ctx.state["armed"].get(trade.label, False):',
        I + "    ctx.state[peak_key] = fraction",
    ]
    if method == "trailing_profit":
        lines += [I + "    if ctx.cmp(fraction, %.6f) >= 0:" % arm,
                  I + '        ctx.state["armed"][trade.label] = True']
    else:
        lines += [I + '    ctx.state["armed"][trade.label] = True']
    lines += [
        I + "else:",
        I + '    _peak = ctx.state[peak_key]',
        I + "    if ctx.cmp(fraction, _peak) > 0:",
        I + "        _peak = fraction",
        I + '        ctx.state[peak_key] = fraction',
        I + "    if ctx.cmp(fraction, _peak - %.6f) <= 0:" % trail,
        I + '        _close(ctx, trade, "%s")' % method,
        I + "        return",
    ]
    if time_stop > 0 and minutes != "None":
        lines += ["", I + "# timed exit since the entry fill", I + "if ctx.cmp(%s, %d) >= 0:" % (minutes, time_stop),
                  I + '    _close(ctx, trade, "time_stop")', I + "    return"]
    return lines


def _graduated_tp_lines(schedule: list[list[float]], minutes: str) -> list[str]:
    """First ``(minute, profit_fraction)`` step whose minute and profit are met."""
    I = "    "
    lines = [
        "",
        I + "# graduated take profit: first schedule step whose minute and profit are met",
        I + "if %s != None:" % minutes,
    ]
    for index, (minute, pct) in enumerate(schedule, start=1):
        lines += [
            I + "    if ctx.cmp(%s, %d) >= 0 and ctx.cmp(fraction, %.6f) >= 0:" % (minutes, int(minute), pct / 100.0),
            I + '        _close(ctx, trade, "graduated_tp_step_%d")' % index,
            I + "        return",
        ]
    return lines


def _graduated_sl_lines(schedule: list[list[float]], minutes: str, close_effect: str) -> list[str]:
    """Most recent ``(minute, stop_fraction)`` step whose minute has passed."""
    I = "    "
    lines = [
        "",
        I + "# graduated stop loss: stop level of the most recent step in force",
        I + "stop = 0.0",
        I + "if %s != None:" % minutes,
    ]
    for index, (minute, pct) in enumerate(schedule, start=1):
        level = pct / 100.0
        lines += [
            I + "    if ctx.cmp(%s, %d) >= 0:" % (minutes, int(minute)),
            I + "        stop = %.6f" % level,
        ]
    lines += [
        I + "if ctx.cmp(fraction, -stop) <= 0:",
        I + '    _close(ctx, trade, "graduated_stop")',
        I + "    return",
        "",
        I + "# profit target: rest one limit close until it fills",
        I + 'if not ctx.state["closing"].get(trade.label, False):',
        I + "    tick = 0.10 if ctx.cmp(prem, 3.0) >= 0 else 0.05",
    ]
    if close_effect == "credit":
        lines += [
            I + "    tp = ctx.snap_to_tick(prem * 1.10)",
            I + "    if tp < prem + tick:",
            I + "        tp = ctx.snap_to_tick(prem + tick)",
        ]
    else:
        lines += [
            I + "    tp = ctx.snap_to_tick(prem * 0.90)",
            I + "    if tp > prem - tick:",
            I + "        tp = ctx.snap_to_tick(prem - tick)",
        ]
    lines += [
        I + "    if tp < 0.05:",
        I + "        tp = 0.05",
        I + '    _place_target(ctx, trade, tp, "%s")' % close_effect,
    ]
    return lines


__all__ = ["emit_builder", "emit_manage", "DEBIT_STRUCTURES"]


__all__ = ["emit_builder", "emit_manage", "DEBIT_STRUCTURES"]
