"""Deterministic Starlark generator for 0DTE SPX strategies.

Emits code valid against the 0dtespx platform contract documented at
https://www.0dtespx.com/learn/strategy-code:

* module-level ``PLATFORM_ENTRY_WINDOW`` (the platform owns the entry window)
* constant unique labels on every ``ctx.open_trade`` call site
* builders returning ``[legs, ctx.snap_to_tick(price), "credit" | "debit"]``
* ``ctx.cmp`` / ``ctx.net_mid`` for numeric work and ``None`` guards throughout
* no imports, classes, try/except or while loops; under the 24 KB cap

Every strategy is 0DTE SPX only. ``signal_type`` selects an entry model from
:mod:`backend.signals.entrymodels`; parameters come from the import file or
the builder UI.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, Optional

from .engine_parts import _graduated_pairs, emit_builder, emit_manage
from .signals.economic_calendar import build_classifier, default_calendar
from .signals.entrymodels import ENTRY_MODELS, Structure, get_model

#: Kept for compatibility with callers of the previous module.
PLATFORM_ENTRY_WINDOW = '{"start": "09:31", "end": "15:59"}'

_WEEKDAY_LETTERS = {"M": 0, "T": 1, "W": 2, "R": 3, "F": 4, "S": 5, "U": 6}

_SIGNAL_ALIASES = {
    "orb_vix_pcs": "orb",
    "time_entry": "time",
    "vix_pcs": "iv",
    "custom": "time",
    "": "time",
}

_STRUCTURE_ALIASES = {
    "put_credit_spread": "pcs",
    "call_credit_spread": "ccs",
    "iron_condor": "ic",
    "iron_butterfly": "short_butterfly",
    "put_debit_spread": "put_debit_spread",
    "call_debit_spread": "call_debit_spread",
}


# ===========================================================================
# Public API
# ===========================================================================


#: Parameters whose *absent* value is meaningful, so their catalog default
#: must not be materialised over it.
#: * ``ENTRY_TIME_START`` / ``ENTRY_TIME_END`` — the entry model owns these and
#:   supplies its own window (the fixed-time model uses 09:45, not the catalog's
#:   09:31 platform bound).
#: * ``EXIT_METHOD`` — empty means "use the legacy ``USE_TRAILING_STOP`` toggle".
#: * ``DAYS_OF_WEEK`` — the model supplies MTWRF.
_MATERIALISE_SKIP = {
    "STRUCTURE",
    # Timing owns the window shape; a catalog default would silently truncate
    # the opening range before the platform is allowed to enter.
    "DAYS_OF_WEEK",
    "signal_type",
    "SIGNAL_TYPE",
    "EXIT_METHOD",
    "ENTRY_TIME_START",
    "ENTRY_TIME_END",
    # Gate *thresholds*, not neutral values. Materialising these silently turned
    # a plain fixed-time strategy into a VIX-band trade requiring price to be 5%
    # off the day high, so almost every session filtered out and every backtest
    # returned the same $0.00. A parameter stays off until the user sets it (or
    # the entry model owning it supplies it).
    "VIX_MIN",
    "VIX_MAX",
    "MOVE_FROM_TODAY_HIGH",
}


def materialise_defaults(params: dict[str, Any]) -> dict[str, Any]:
    """Fill in catalog defaults for any strategy parameter the builder omitted.

    The strategy builder starts from the entry model's timing defaults only, so
    a strategy saved from the UI carries just a handful of parameters. The
    catalog is the single source of truth for everything else, so a complete
    definition is materialised here rather than scattered through the emitters.
    """
    from .param_catalog import ALL_PARAMS

    p = dict(params or {})
    for name, definition in ALL_PARAMS.items():
        if name in _MATERIALISE_SKIP:
            continue
        if name in p and p[name] is not None:
            continue
        default = definition.get("default")
        if default in (None, "", [], {}):
            continue
        p[name] = default
    # EXIT_METHOD is the single switch; rows that predate it derive it from the
    # legacy trailing toggle so the builder and the emitted code agree.
    if not p.get("EXIT_METHOD"):
        p["EXIT_METHOD"] = "trailing_stop" if p.get("USE_TRAILING_STOP") else "standard"
    return p


def generate_strategy_code(strategy_id: str, params: dict[str, Any]) -> str:
    """Generate runnable Starlark source for one 0DTE SPX strategy."""
    raw = materialise_defaults(params)
    p = normalise_params({k: v for k, v in raw.items() if v is not None})
    structure = _structure(p)
    model = get_model(_model_key(p))

    qty = max(int(p.get("POSITION_SIZE", 1) or 1), 1)
    put_delta = float(p.get("SHORT_PUT_DELTA", 0.20))
    call_delta = float(p.get("SHORT_CALL_DELTA", 0.20))

    sections = [
        _header(strategy_id),
        _constants_block(p, model, structure),
        _day_facts_block(p),
        _iso_weekday_block(),
        _in_list_block(),
        _day_allowed_block(p),
        _track_block(p, model),
        _ma_blocks(p),
        _helpers_block(),
        emit_builder(structure, p, qty, put_delta, call_delta).rstrip("\n"),
        emit_manage(p).rstrip("\n"),
        _tick_block(p, structure, model),
        _order_filled_block(),
    ]
    code = "\n\n".join(s for s in sections if s.strip()).rstrip("\n") + "\n"

    size = len(code.encode("utf-8"))
    if size > 24 * 1024:
        raise ValueError(f"Generated code exceeds the 24KB limit ({size} bytes)")
    return code


def calculate_code_hash(code: str) -> str:
    """SHA-256 prefix identifying generated source."""
    return hashlib.sha256(code.encode("utf-8")).hexdigest()[:16]


def get_timestamp() -> str:
    """ISO timestamp written into the header."""
    return datetime.now().isoformat()


def get_signal_description(params: dict[str, Any]) -> str:
    """Human-readable summary of entry model + structure."""
    p = {k: v for k, v in (params or {}).items() if v is not None}
    try:
        label = get_model(_model_key(p)).label
        structure = _structure(p)
    except KeyError:
        return "fixed-time entry"
    direction = str(p.get("DIRECTION", "both")).lower()
    if direction in ("put", "call"):
        label += f" ({direction}s)"
    return f"{label} / {structure}"


# ===========================================================================
# Header / constants
# ===========================================================================


def _header(strategy_id: str) -> str:
    return "\n".join(
        [
            "# Auto-generated Starlark strategy",
            f"# Strategy ID: {strategy_id}",
            f"# Generated: {get_timestamp()}",
            "# DO NOT EDIT MANUALLY",
            "#",
            "# 0DTE SPX only: every leg is a same-day SPX option.",
        ]
    )


def _orb_window_end(p: dict[str, Any], model) -> str:
    """The fixed window over which the opening range is measured."""

    # The range must stop being extended once its window closes: a range that
    # keeps following price turns orb_high into today's high, so the breakout
    # test (spx > orb_high) can never be true and the strategy never trades.
    return _platform_clock(str(p.get("ORB_TIME_END") or p.get("ORB_RANGE_END") or "10:30"), "10:30")

def _clock_minutes(hhmm: str) -> int:
    """Minutes since midnight for a zero-padded HH:MM."""
    try:
        h, m = hhmm.split(":")
        return int(h) * 60 + int(m)
    except (ValueError, AttributeError):
        return -1

def _platform_clock(value: Any, default: str) -> str:
    """Render an entry-window time as the platform's zero-padded 24-hour HH:MM.

    WhisperTrades docs write afternoon times in 12-hour form ("3:56 PM" as
    "03:56"). The platform requires 09:31-15:59 ET, so pre-09:00 values are
    afternoon times and gain 12 hours ("03:56" -> "15:56").
    """
    text = str(value or "").strip()
    parts = text.split(":")
    if len(parts) == 2:
        try:
            hour = int(parts[0])
            minute = int(parts[1])
        except ValueError:
            hour = minute = -1
        if 0 <= minute < 60 and 0 <= hour < 24:
            if hour < 9:
                hour += 12
            # The platform window opens at 09:31, so a requested start at or
            # before then is clamped instead of rejected (a 09:30 "market open"
            # row would otherwise fail validation with no way to fix it).
            if (hour, minute) < (9, 31):
                return "09:31"
            return f"{hour:02d}:{minute:02d}"
    return default


def _entry_window(p: dict[str, Any], model) -> tuple[str, str]:
    start = p.get("ENTRY_TIME_START")
    end = p.get("ENTRY_TIME_END")
    if start is None and p.get("ENTRY_TIME"):
        start = str(p["ENTRY_TIME"])
    if start is None:
        start = model.defaults.get("ENTRY_TIME_START", "09:45")
    if end is None:
        end = model.defaults.get("ENTRY_TIME_END", "15:59")
    return _platform_clock(start, "09:31"), _platform_clock(end, "15:59")


def _as_day_letters(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        mapping = {
            "MON": "M", "TUE": "T", "WED": "W", "THU": "R", "FRI": "F",
            "SAT": "S", "SUN": "U",
        }
        out = ""
        for item in value:
            key = str(item).strip().upper()[:3]
            if key in mapping:
                out += mapping[key]
        return out or "MTWRF"
    text = str(value or "MTWRF").strip().upper()
    return text or "MTWRF"


def _platform_days(p: dict[str, Any], model) -> tuple[int, ...]:
    letters = _as_day_letters(p.get("DAYS_OF_WEEK", model.defaults.get("DAYS_OF_WEEK", "MTWRF")))
    seen = sorted({_WEEKDAY_LETTERS[c] for c in letters if c in _WEEKDAY_LETTERS})
    return tuple(seen) or (0, 1, 2, 3, 4)


def _platform_default_window() -> str:
    # Full platform session window; the strategy's own gates decide the moment.
    return '{"start": "09:31", "end": "15:59"}'


def _entry_epoch_minutes(p: dict[str, Any]) -> int:
    """Session-close epoch constant used by time-based exits (0 disables them).

    ``on_order_filled`` stamps ``entry_min`` as minutes since this epoch, and
    ``ctx.minutes_to_close()`` counts down from it, so ``minutes since entry =
    ENTRY_MIN_EPOCH - now_min - ctx.minutes_to_close()``. Only emit when a
    time-based exit or schedule is configured; otherwise the platform has no
    clock source in generated code and the feature would silently never fire.
    """
    exit_method = str(p.get("EXIT_METHOD", "") or "").strip().lower()
    schedules_time_based = any(
        _graduated_pairs(p.get(name))
        for name in ("GRADUATED_TP", "GRADUATED_SL")
    )
    if not schedules_time_based and int(p.get("TIME_STOP_MINUTES", 0) or 0) <= 0:
        return 0
    if exit_method in ("graduated_tp", "graduated_sl", "standard"):
        pass
    elif exit_method in ("trailing_profit", "trailing_stop"):
        return 0  # time-based trailing params are not part of the model
    raw = p.get("ENTRY_MIN_EPOCH")
    if raw is None:
        raw = p.get("ENTRY_MIN_EPOCH_CLOSE")
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return 0


def _lit(value: Any) -> str:
    """Render a Python value as a Starlark literal, never as ``None``."""
    if value is None:
        return "None"
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, str):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return '"' + escaped + '"'
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_lit(v) for v in value) + "]"
    if isinstance(value, dict):
        inner = ", ".join("%s: %s" % (_lit(k), _lit(v)) for k, v in sorted(value.items()))
        return "{" + inner + "}"
    return "None"


#: Parameters that are used structurally or by helper functions rather than as
#: standalone gates; still emitted so sweeps can vary them.
_EMIT_SKIP = {"DAYS_OF_WEEK", "SELL_ABANDONED_LONG"}


def _constants_block(p: dict[str, Any], model, structure: str) -> str:
    start, end = _entry_window(p, model)
    days = _platform_days(p, model)
    window = '{"start": "%s", "end": "%s"' % (start, end)
    if days != (0, 1, 2, 3, 4):
        # Platform weekday numbers are Monday=0 .. Sunday=6.
        window += ', "days": [%s]' % ", ".join(str(d) for d in days)
    window += "}"

    lines = [
        "# The platform places entries inside this window; the strategy never watches the clock.",
        "PLATFORM_ENTRY_WINDOW = " + window,
        "",
        'STRUCTURE = "%s"' % structure,
        "MAX_TRADES = %d" % max(int(p.get("MAX_DAILY_TRADES", 1) or 1), 1),
    ]
    if p.get("MINUTES_BETWEEN_POSITIONS"):
        lines.append("MIN_ENTRY_GAP = %d" % int(p["MINUTES_BETWEEN_POSITIONS"]))
    # Minutes-to-close epoch the entry fill is timestamped against (see
    # _entry_epoch_minutes); always emitted because on_order_filled reads it.
    lines.append("ENTRY_MIN_EPOCH = %d" % _entry_epoch_minutes(p))
    lines.append("")

    for name in sorted(k for k in p if k not in _EMIT_SKIP):
        const = name.upper()
        if const in ("SIGNAL_TYPE", "STRUCTURE", "ENTRY_MIN_EPOCH"):
            continue
        lines.append("%s = %s" % (const, _lit(p[name])))
    return "\n".join(lines)


# ===========================================================================
# Weekday / event filtering
# ===========================================================================


def _build_classifier(p: dict[str, Any]):
    def window(name: str) -> int:
        try:
            return int(p.get(name, 0) or 0)
        except (TypeError, ValueError):
            return 0

    fomc = window("FOMC_AVOIDANCE_DAYS")
    cpi = window("CPI_AVOIDANCE_DAYS")
    nfp = window("NFP_AVOIDANCE_DAYS")
    return build_classifier(
        days_of_week=_as_day_letters(p.get("DAYS_OF_WEEK", "MTWRF")),
        calendar=default_calendar(),
        fomc_before=fomc,
        fomc_after=fomc,
        cpi_before=cpi,
        cpi_after=cpi,
        nfp_before=nfp,
        nfp_after=nfp,
        opex_off=bool(window("OPEX_AVOIDANCE_DAYS")),
    )


def _day_facts_block(p: dict[str, Any]) -> str:
    classifier = _build_classifier(p)
    off = list(classifier.event_off_dates)
    weekdays = list(classifier.weekdays)
    return "\n".join(
        [
            "# Weekday mask in platform numbering (Monday=0 .. Sunday=6).",
            "_ALLOWED_WEEKDAYS = [" + ", ".join(str(w) for w in weekdays) + "]",
            "# Entry-blackout dates from the backtester's economic calendar.",
            "_EVENT_OFF_DATES = "
            + ("[" + ", ".join('"%s"' % d for d in off) + "]" if off else "[]"),
        ]
    )


def _iso_weekday_block() -> str:
    # Tomohiko Sakamoto, shifted from Sunday=0 to the platform's Monday=0.
    return '''\
def _iso_weekday(iso):
    y = int(iso[0:4])
    m = int(iso[5:7])
    d = int(iso[8:10])
    t = [0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4]
    yy = y - 1 if m < 3 else y
    sunday0 = (yy + yy // 4 - yy // 100 + yy // 400 + t[m - 1] + d) % 7
    return (sunday0 + 6) % 7
'''


def _in_list_block() -> str:
    return '''\
def _in_list(values, needle):
    for v in values:
        if v == needle:
            return True
    return False
'''


def _has_item_block() -> str:
    return '''\
def _contains_text(haystack, needle):
    if haystack == None or len(haystack) == 0:
        return False
    for i in range(0, len(haystack) - len(needle) + 1):
        if haystack[i:i + len(needle)] == needle:
            return True
    return False
'''


def _day_allowed_block(p: dict[str, Any]) -> str:
    lines = [
        "def _day_allowed(ctx):",
        '    iso = ctx.session_date()',
        "    if len(iso) != 10:",
        "        return False",
        "    if _in_list(_EVENT_OFF_DATES, iso):",
        "        return False",
        "    return _in_list(_ALLOWED_WEEKDAYS, _iso_weekday(iso))",
        "",
    ]
    # FOMC/CPI/NFP blackouts are folded into a per-date suffix table so the
    # emitted constant stays small while covering every event type.
    return "\n".join(lines)


def _dual_orb_enabled(p: dict[str, Any]) -> bool:
    """True when the strategy asks for the split lower/upper opening ranges."""
    return bool(p.get("ENABLE_LOWER") or p.get("ENABLE_UPPER"))


def _track_block(p: dict[str, Any], model=None) -> str:
    model_key = _model_key(p)
    lines = [
        "def _track(ctx):",
        '    """Reset per-day state; track today\'s high/low and the ORB range."""',
        '    d = ctx.session_date()',
        '    if ctx.state.get("day") != d:',
        '        ctx.state["day"] = d',
        '        ctx.state["opened"] = 0',
        '        ctx.state["gap_min"] = -1',
        '        ctx.state["closing"] = {}',
        '        ctx.state["armed"] = {}',
    ]
    if model_key in ("orb", "orb_fade"):
        lines += [
            '        ctx.state["orb_high"] = None',
            '        ctx.state["orb_low"] = None',
            '        ctx.state["streak_up"] = 0',
            '        ctx.state["streak_dn"] = 0',
        ]
    if _dual_orb_enabled(p):
        lines += [
            '        ctx.state["lo_hi"] = None',
            '        ctx.state["lo_lo"] = None',
            '        ctx.state["up_hi"] = None',
            '        ctx.state["up_up"] = None',
            '        ctx.state["lo_streak"] = 0',
            '        ctx.state["up_streak"] = 0',
            '        ctx.state["lo_trig"] = 0',
            '        ctx.state["up_trig"] = 0',
        ]
    lines += [
        "    spx = ctx.spx()",
        "    if spx == None:",
        "        return",
        '    hi = ctx.state.get("day_high")',
        '    lo = ctx.state.get("day_low")',
        "    if hi == None or spx > hi:",
        '        ctx.state["day_high"] = spx',
        "    if lo == None or spx < lo:",
        '        ctx.state["day_low"] = spx',
    ]
    if model_key in ("orb", "orb_fade") and (p.get("ORB_RANGE_END") or p.get("ORB_TIME_END")):
        default_start = p.get("ENTRY_TIME_START") or "09:31"
        first_bar = _platform_clock(str(p.get("ORB_FIRST_BAR") or default_start), "09:31")
        range_end = _orb_window_end(p, model)
        # ctx.between requires start <= end; an entry window that opens after the
        # range closes can never trigger, so record no range at all then.
        if (_clock_minutes(first_bar) < 0 or _clock_minutes(range_end) < 0
                or _clock_minutes(first_bar) >= _clock_minutes(range_end)):
            pass
        else:
            lines += [
                '    if ctx.between("%s", "%s"):' % (first_bar, range_end),
                '        if ctx.state.get("orb_high") == None:',
                '            ctx.state["orb_high"] = spx',
                '            ctx.state["orb_low"] = spx',
                '        else:',
                '            if spx > ctx.state["orb_high"]:',
                '                ctx.state["orb_high"] = spx',
                '            if spx < ctx.state["orb_low"]:',
                '                ctx.state["orb_low"] = spx',
            ]
    # Dual-range ORB: an upper and a lower opening range tracked separately.
    # Each side has its own window (FIRST_BAR..RANGE_END), padding and trigger
    # budget; MAX_VALID_TRIGGERS caps the combined count of valid entries.
    if _dual_orb_enabled(p):
        for side, prefix in (("lo", "LOWER"), ("up", "UPPER")):
            first_bar = str(p.get("%s_FIRST_BAR" % prefix) or "")
            range_end = str(p.get("ORB_TIME_END") or p.get("%s_RANGE_END" % prefix) or "")
            if not first_bar or not range_end:
                continue
            lines += [
                '    if ctx.between("%s", "%s"):' % (first_bar, range_end),
                '        if ctx.state.get("%s_hi") == None:' % side,
                '            ctx.state["%s_hi"] = spx' % side,
                '            ctx.state["%s_lo"] = spx' % side,
                "        else:",
                '            if spx > ctx.state["%s_hi"]:' % side,
                '                ctx.state["%s_hi"] = spx' % side,
                '            if spx < ctx.state["%s_lo"]:' % side,
                '                ctx.state["%s_lo"] = spx' % side,
            ]
    return "\n".join(lines)




def _ma_blocks(p: dict[str, Any]) -> str:
    out: list[str] = []
    if p.get("EMA_ENABLED"):
        length = max(int(p.get("EMA_LENGTH", 10) or 10), 2)
        alpha = 2.0 / (length + 1.0)
        out.append(
            "def _ema_%d(ctx):\n"
            "    spx = ctx.spx()\n"
            "    if spx == None:\n"
            "        return None\n"
            "    prev = ctx.state.get(\"ema_seed_%d\")\n"
            "    if prev == None:\n"
            "        ctx.state[\"ema_seed_%d\"] = spx\n"
            "        return spx\n"
            "    val = prev + %.8f * (spx - prev)\n"
            "    ctx.state[\"ema_seed_%d\"] = val\n"
            "    return val" % (length, length, length, alpha, length)
        )
    if p.get("SMA_ENABLED"):
        length = max(int(p.get("SMA_LENGTH", 10) or 10), 2)
        out.append(
            "def _sma_%d(ctx):\n"
            "    spx = ctx.spx()\n"
            "    if spx == None:\n"
            "        return None\n"
            "    bucket = ctx.minutes_to_close()\n"
            "    acc = ctx.state.get(\"sma_acc_%d\")\n"
            "    if acc == None or acc[\"bucket\"] != bucket:\n"
            "        acc = {\"bucket\": bucket, \"sum\": spx, \"n\": 1}\n"
            "        ctx.state[\"sma_acc_%d\"] = acc\n"
            "    else:\n"
            "        acc[\"sum\"] = acc[\"sum\"] + spx\n"
            "        acc[\"n\"] = acc[\"n\"] + 1\n"
            "    if acc[\"n\"] < %d:\n"
            "        return None\n"
            "    return acc[\"sum\"] / acc[\"n\"]" % (length, length, length, length)
        )
    if p.get("RSI_ENABLED") and str(p.get("RSI_MODE", "NONE")) != "NONE":
        # Wilder RSI over 1-minute closes; returns None until seeded.
        length = max(int(p.get("RSI_PERIOD", 14) or 14), 2)
        out.append(
            "def _rsi_%d(ctx):\n"
            "    spx = ctx.spx()\n"
            "    if spx == None:\n"
            "        return None\n"
            "    st = ctx.state.get(\"rsi_%d\")\n"
            "    if st == None:\n"
            "        st = {\"prev\": spx, \"gain\": 0.0, \"loss\": 0.0, \"n\": 1}\n"
            "        ctx.state[\"rsi_%d\"] = st\n"
            "        return None\n"
            "    chg = spx - st[\"prev\"]\n"
            "    st[\"prev\"] = spx\n"
            "    gain = chg if chg > 0 else 0.0\n"
            "    loss = -chg if chg < 0 else 0.0\n"
            "    n = st[\"n\"]\n"
            "    if n <= %d:\n"
            "        st[\"gain\"] = st[\"gain\"] + gain / (n + 1.0)\n"
            "        st[\"loss\"] = st[\"loss\"] + loss / (n + 1.0)\n"
            "    else:\n"
            "        st[\"gain\"] = (st[\"gain\"] * %d + gain) / (%d + 1.0)\n"
            "        st[\"loss\"] = (st[\"loss\"] * %d + loss) / (%d + 1.0)\n"
            "    st[\"n\"] = n + 1\n"
            "    if n < %d:\n"
            "        return None\n"
            "    if st[\"loss\"] == 0.0:\n"
            "        return 100.0\n"
            "    rs = st[\"gain\"] / st[\"loss\"]\n"
            "    return 100.0 - 100.0 / (1.0 + rs)" % (length, length, length, length - 1, length, length, length, length, length)
        )
    return "\n\n".join(out)


def _helpers_block() -> str:
    return '''\
def _short_delta(trade, ctx):
    worst = None
    for leg in trade.legs:
        if leg.direction != "short":
            continue
        o = ctx.option(leg.instrument.strike, leg.instrument.option_type)
        if o == None or o.delta == None:
            continue
        d = -o.delta if o.delta < 0 else o.delta
        if worst == None or d > worst:
            worst = d
    return worst


def _close(ctx, trade, reason):
    # WhisperTrades "close short strike only": a stop exits the short leg and
    # leaves the long wing open as protection. "Sell abandoned long strike"
    # liquidates that leftover wing once the short is gone.
    ctx.log("exit", reason=reason, trade=trade.label)
    if CLOSE_SHORT_ONLY:
        for leg in trade.legs:
            if leg.direction != "short":
                continue
            o = ctx.option(leg.instrument.strike, leg.instrument.option_type)
            if o == None:
                continue
            legs = [ctx.leg(o, "buy to close", leg.quantity)]
            ctx.stop_loss_order(trade, legs, ctx.snap_to_tick(o.mid), "debit")
            ctx.state["st_" + trade.label] = "done"
            return
    ctx.close_trade(trade, reason)
    ctx.state["st_" + trade.label] = "done"


def _place_target(ctx, trade, price, effect):
    if ctx.state["closing"].get(trade.label, False):
        return
    legs = []
    for p in trade.legs:
        if p.direction == "short":
            legs.append(ctx.leg(p.instrument, "buy to close", p.quantity))
        else:
            legs.append(ctx.leg(p.instrument, "sell to close", p.quantity))
    order = ctx.take_profit_order(trade, legs, price, effect)
    if order != None:
        ctx.state["closing"][trade.label] = True
'''


# ===========================================================================
# Entry gates
# ===========================================================================


def _gate_lines(p: dict[str, Any], model=None) -> list[str]:
    """Entry gates, already indented for the body of ``on_tick``."""
    model_key = _model_key(p)
    lines: list[str] = []

    # --- volatility regime -------------------------------------------------
    if p.get("VIX_MIN") is not None and float(p["VIX_MIN"]) > 0:
        lines += [
            "vix = ctx.vix()",
            "if vix == None:",
            "    return",
            "if vix < VIX_MIN:",
            "    return",
        ]
    if p.get("VIX_MAX") is not None and float(p["VIX_MAX"]) < 100.0:
        if not (p.get("VIX_MIN") is not None and float(p["VIX_MIN"]) > 0):
            lines += ["vix = ctx.vix()", "if vix == None:", "    return"]
        lines += ["if vix > VIX_MAX:", "    return"]

    ivr_min = float(p.get("IV_RANK_MIN", 0.0) or 0.0)
    ivr_max = float(p.get("IV_RANK_MAX", 100.0))
    if ivr_min > 0.0 or ivr_max < 100.0:
        lines += [
            'ivr = ctx.state.get("iv_rank")',
            "if ivr == None:",
            "    return",
        ]
        if ivr_min > 0.0:
            lines += ["if ivr < IV_RANK_MIN:", "    return"]
        if ivr_max < 100.0:
            lines += ["if ivr > IV_RANK_MAX:", "    return"]

    vol_move = float(p.get("VOL_MOVE_PCT", 0.0) or 0.0)
    if vol_move > 0.0:
        lines += [
            "vo = ctx.vix_open()",
            "vnow = ctx.vix()",
            "if vo == None or vnow == None or vo == 0.0:",
            "    return",
            "chg = (vnow - vo) / vo * 100.0",
            "if chg < 0.0:",
            "    chg = -chg",
            "if chg < VOL_MOVE_PCT:",
            "    return",
        ]

    # --- GEX / beta regime (offline-computed, injected by the engine) -------
    if p.get("GEX_ENABLED"):
        gex_min = float(p.get("GEX_MIN", 0.0) or 0.0)
        wc = _pct(float(p.get("GEX_FROM_CALL_WALL_PCT", 0.0) or 0.0))
        wp = _pct(float(p.get("GEX_FROM_PUT_WALL_PCT", 0.0) or 0.0))
        wf = _pct(float(p.get("GEX_FROM_FLIP_PCT", 0.0) or 0.0))
        lines += [
            'g = ctx.state.get("gex_total")',
            'cw = ctx.state.get("gex_from_call_wall")',
            'pw = ctx.state.get("gex_from_put_wall")',
            'flp = ctx.state.get("gex_from_flip")',
            "if g == None or cw == None or pw == None or flp == None:",
            "    return",
            "if g < %.6f:" % gex_min,
            "    return",
            "if cw < %.6f:" % wc,
            "    return",
            "if pw < %.6f:" % wp,
            "    return",
        ]
        if wf > 0.0:
            lines += [
                "if flp >= 0.0:",
                "    if flp < %.6f:" % wf,
                "        return",
            ]
    if p.get("BETA_WEIGHT_ENABLED"):
        bmin = float(p.get("BETA_WEIGHT_MIN", 0.0) or 0.0)
        bmax = float(p.get("BETA_WEIGHT_MAX", 999.0) or 999.0)
        lines += [
            'bw = ctx.state.get("beta_weight")',
            "if bw == None:",
            "    return",
            "if bw < %.6f:" % bmin,
            "    return",
        ]
        if bmax < 100.0:
            lines += [
                "if bw > %.6f:" % bmax,
                "    return",
            ]

    # --- trend -------------------------------------------------------------
    if p.get("EMA_ENABLED") and str(p.get("EMA_PRICE_MODE", "NONE")) != "NONE":
        length = max(int(p.get("EMA_LENGTH", 10) or 10), 2)
        mode = str(p["EMA_PRICE_MODE"])
        thr = _pct(float(p.get("EMA_THRESHOLD_PCT", 0.0) or 0.0))
        lines += [
            "ema = _ema_%d(ctx)" % length,
            "if ema == None:",
            "    return",
            "spx = ctx.spx()",
            "if spx == None:",
            "    return",
        ]
        if mode == "PRICE_ABOVE_EMA":
            lines += ["if spx < ema * (1.0 + %.6f):" % thr, "    return"]
        elif mode == "PRICE_BELOW_EMA":
            lines += ["if spx > ema * (1.0 - %.6f):" % thr, "    return"]
        elif mode == "EMA_CROSS_UP":
            lines += [
                'pe = ctx.state.get("prev_ema_%d")' % length,
                'pp = ctx.state.get("prev_price_%d")' % length,
                'ctx.state["prev_ema_%d"] = ema' % length,
                'ctx.state["prev_price_%d"] = spx' % length,
                "if pe == None or pp == None:",
                "    return",
                "if pp >= pe or spx <= ema:",
                "    return",
            ]
        elif mode == "EMA_CROSS_DOWN":
            lines += [
                'pe = ctx.state.get("prev_ema_%d")' % length,
                'pp = ctx.state.get("prev_price_%d")' % length,
                'ctx.state["prev_ema_%d"] = ema' % length,
                'ctx.state["prev_price_%d"] = spx' % length,
                "if pe == None or pp == None:",
                "    return",
                "if pp <= pe or spx >= ema:",
                "    return",
            ]

    if p.get("SMA_ENABLED") and str(p.get("SMA_PRICE_MODE", "NONE")) != "NONE":
        length = max(int(p.get("SMA_LENGTH", 10) or 10), 2)
        mode = str(p["SMA_PRICE_MODE"])
        thr = _pct(float(p.get("SMA_THRESHOLD_PCT", 0.0) or 0.0))
        lines += [
            "sma = _sma_%d(ctx)" % length,
            "if sma == None:",
            "    return",
            "spx = ctx.spx()",
            "if spx == None:",
            "    return",
        ]
        if mode == "PRICE_ABOVE_SMA":
            lines += ["if spx < sma * (1.0 + %.6f):" % thr, "    return"]
        elif mode == "PRICE_BELOW_SMA":
            lines += ["if spx > sma * (1.0 - %.6f):" % thr, "    return"]
        elif mode == "SMA_CROSS_UP":
            lines += [
                'ps = ctx.state.get("prev_sma_%d")' % length,
                'ctx.state["prev_sma_%d"] = sma' % length,
                "if ps == None or sma <= ps:",
                "    return",
            ]
        elif mode == "SMA_CROSS_DOWN":
            lines += [
                'ps = ctx.state.get("prev_sma_%d")' % length,
                'ctx.state["prev_sma_%d"] = sma' % length,
                "if ps == None or sma >= ps:",
                "    return",
            ]

    # --- ORB ---------------------------------------------------------------
    if p.get("ORB_TIME_START") and p.get("ORB_TIME_END"):
        # Custom opening-range window (strategies_import.json): track a range
        # over ORB_TIME_START..ORB_TIME_END and gate breaks of it, with an
        # optional minimum extension beyond the range high/low.
        ext = 0.0
        if p.get("ORB_HIGH_PCT"):
            ext = _pct(float(p["ORB_HIGH_PCT"]))
        lines += [
            'hi = ctx.state.get("orb_high")',
            'hi = ctx.state.get("orb_high")',
            'lo = ctx.state.get("orb_low")',
            "spx = ctx.spx()",
            "if hi == None or lo == None or spx == None:",
            "    return",
            # Breakout flags are defined here so the confirmation gate below can
            # never read an undefined name when no extension filter is set.
            "over = spx > hi" + (" + spx * %.8f" % ext if ext else ""),
            "under = spx < lo" + (" - spx * %.8f" % ext if ext else ""),
        ]
        if ext:
            lines += [
                'ext_hi = (spx - hi) / hi',
                'ext_lo = (hi - spx) / hi',
                "if ext_hi < %.8f and ext_lo < %.8f:" % (ext, ext),
                "    return",
            ]
        direction = str(p.get("ORB_DIRECTION", "BOTH")).upper()
        candles = max(int(p.get("ORB_CONFIRMATION_CANDLES", 1) or 1), 1)
        lines += _orb_direction_lines(direction, candles)

    elif model_key == "orb":
        padding = _pct(float(p.get("ORB_PADDING_PCT", 0.0) or 0.0))
        candles = max(int(p.get("ORB_CONFIRMATION_CANDLES", 1) or 1), 1)
        direction = str(p.get("ORB_DIRECTION", "BOTH")).upper()
        range_start = (p.get("ORB_TIME_START") or p.get("ORB_FIRST_BAR")
                       or p.get("ENTRY_TIME_START") or "09:31")
        range_start = _platform_clock(str(range_start), "09:31")
        range_end = _orb_window_end(p, model)
        start_s = _platform_clock(range_start, "09:31")
        # A breakout can only act after the opening range has closed, so the
        # gate spans range-end..entry-end. Spanning range-start..range-end
        # instead would block every entry after the range closes, which is
        # exactly when the breakout fires.
        gate_start = _platform_clock(range_end, "10:30")
        gate_end = _platform_clock(str(p.get("ENTRY_TIME_END") or "15:59"), "15:59")
        if (_clock_minutes(gate_start) < 0 or _clock_minutes(gate_end) < 0
                or _clock_minutes(gate_start) >= _clock_minutes(gate_end)):
            gate_start = _platform_clock(str(p.get("ORB_TIME_START") or "09:31"), "09:31")
            gate_end = _platform_clock(str(p.get("ENTRY_TIME_END") or "15:59"), "15:59")
        if any(str(t).strip().upper() == "NONE" for t in (range_start, range_end)):
            gate_start, gate_end = "09:31", "15:59"
        lines += [
            'if not ctx.between("%s", "%s"):' % (gate_start, gate_end),
            "    return",
        ]
        lines += [
            'hi = ctx.state.get("orb_high")',
            'lo = ctx.state.get("orb_low")',
            "spx = ctx.spx()",
            "if hi == None or lo == None or spx == None:",
            "    return",
            "pad = spx * %.8f" % padding,
            "over = spx > hi + pad",
            "under = spx < lo - pad",
        ]
        lines += _orb_direction_lines(direction, candles)
    elif model_key == "orb_fade":
        fade = _pct(float(p.get("ORB_FADE_PCT", 0.004) or 0.004))
        before = str(p.get("ORB_FADE_BEFORE", "11:00"))
        direction = str(p.get("ORB_DIRECTION", "BOTH")).upper()
        lines += [
            'if not ctx.between("09:31", "%s"):' % before,
            "    return",
            'hi = ctx.state.get("orb_high")',
            'lo = ctx.state.get("orb_low")',
            "spx = ctx.spx()",
            "if hi == None or lo == None or spx == None:",
            "    return",
            "up_ext = (spx - lo) / lo",
            "dn_ext = (hi - spx) / hi",
            "fade_long = up_ext > %.8f" % fade,
            "fade_short = dn_ext > %.8f" % fade,
        ]
        if direction == "UP":
            lines += ["fade_short = False"]
        elif direction == "DOWN":
            lines += ["fade_long = False"]
        lines += ["if not (fade_long or fade_short):", "    return"]

    # --- dual-range ORB ----------------------------------------------------
    if _dual_orb_enabled(p) and model_key not in ("orb", "orb_fade"):
        # Lower + upper opening ranges tracked independently. Each side fires
        # when price breaks its range (with padding) for the required number
        # of confirmation ticks; per-side budgets cap each direction and
        # MAX_VALID_TRIGGERS caps the combined count of valid entries.
        max_valid = max(int(p.get("MAX_VALID_TRIGGERS", 2) or 2), 1)
        lines += [
            'spx = ctx.spx()',
            "if spx == None:",
            "    return",
            'open_side = ctx.state.get("dual_open")',
            'if open_side != None:',
            "    return",
            # The trigger budget is read straight from state so this block can
            # never reference a name its own scope never defined (which the
            # platform's compiler rejected as `undefined: trig_lo`).
            'if ctx.state.get("up_trig", 0) + ctx.state.get("lo_trig", 0) >= %d:' % max_valid,
            "    return",
        ]
        for side, prefix, other in (("lo", "LOWER", "up"), ("up", "UPPER", "lo")):
            if not p.get("ENABLE_%s" % prefix):
                continue
            budget = max(int(p.get("MAX_%s_TRIGGERS" % prefix, 1) or 1), 1)
            pad = _pct(float(p.get("%s_PADDING_PCT" % prefix, 0.0) or 0.0))
            candles = max(int(p.get("%s_CONFIRMATION_CANDLES" % prefix, 1) or 1), 1)
            lines += [
                '%s_hi = ctx.state.get("%s_hi")' % (side, side),
                '%s_lo = ctx.state.get("%s_lo")' % (side, side),
                # Only act when this side has budget left, the other side has not
                # just opened, and this side's range has been established.
                'if %s_hi != None and ctx.state.get("%s_trig", 0) < %d and ctx.state.get("dual_open") == None:'
                % (side, side, budget),
                '    pad = spx * %.8f' % pad,
                '    up_hit = "%s" == "up" and spx > %s_hi + pad' % (side, side),
                '    dn_hit = "%s" == "lo" and spx < %s_lo - pad' % (side, side),
                "    if up_hit or dn_hit:",
                '        ctx.state["%s_streak"] = ctx.state.get("%s_streak", 0) + 1' % (side, side),
                "    else:",
                '        ctx.state["%s_streak"] = 0' % side,
                '    if ctx.state["%s_streak"] >= %d:' % (side, candles),
                '        ctx.state["%s_trig"] = ctx.state.get("%s_trig", 0) + 1' % (side, side),
                '        ctx.state["dual_open"] = "%s"' % side,
            ]

    # --- price-move gates --------------------------------------------------
    move_open = _pct(float(p.get("MOVE_FROM_OPEN", 0.0) or 0.0))
    if move_open > 0.0:
        lines += [
            "sm = ctx.spx_change_pct()",
            "if sm == None:",
            "    return",
            "if sm < %.6f:" % move_open,
            "    return",
        ]
    from_high = _pct(float(p.get("MOVE_FROM_TODAY_HIGH", 0.0) or 0.0))
    if from_high > 0.0:
        lines += [
            'hi = ctx.state.get("day_high")',
            "spx = ctx.spx()",
            "if hi == None or spx == None:",
            "    return",
            "drop = (hi - spx) / hi",
            "if drop < %.6f:" % from_high,
            "    return",
        ]
    from_low = _pct(float(p.get("MOVE_FROM_TODAY_LOW", 0.0) or 0.0))
    if from_low > 0.0:
        lines += [
            'lo = ctx.state.get("day_low")',
            "spx = ctx.spx()",
            "if lo == None or spx == None:",
            "    return",
            "rise = (spx - lo) / lo",
            "if rise < %.6f:" % from_low,
            "    return",
        ]

    # --- signed move from the open -----------------------------------------
    mfo_pct = _pct(float(p.get("MOVE_FROM_OPEN_PCT", 0.0) or 0.0))
    if mfo_pct != 0.0:
        lines += [
            "op = ctx.spx_open()",
            "spx = ctx.spx()",
            "if op == None or spx == None:",
            "    return",
            "sm = (spx - op) / op * 100.0",
        ]
        if mfo_pct > 0.0:
            lines += ["if sm < %.6f:" % mfo_pct, "    return"]
        else:
            lines += ["if sm > %.6f:" % mfo_pct, "    return"]

    # --- gap gate -----------------------------------------------------------
    gap_gate = _pct(float(p.get("GAP_GATE", 0.0) or 0.0))
    gap_dir = str(p.get("GAP_DIR", "any") or "any").strip().lower()
    if gap_gate != 0.0 and gap_dir in ("up", "down", "any"):
        thr = abs(gap_gate)
        lines += [
            "op = ctx.spx_open()",
            "spx = ctx.spx()",
            "if op == None or spx == None:",
            "    return",
            "gap_pct = (spx - op) / op * 100.0",
        ]
        if gap_dir == "up":
            lines += ["if gap_pct < %.6f:" % thr, "    return"]
        elif gap_dir == "down":
            lines += ["if gap_pct > -%.6f:" % thr, "    return"]
        else:
            lines += [
                "if gap_pct < 0.0:",
                "    gap_pct = -gap_pct",
                "if gap_pct < %.6f:" % thr,
                "    return",
            ]

    # --- RSI gate -----------------------------------------------------------
    if p.get("RSI_ENABLED") and str(p.get("RSI_MODE", "NONE")) != "NONE":
        length = max(int(p.get("RSI_PERIOD", 14) or 14), 2)
        level = float(p.get("RSI_LEVEL", 50.0) or 50.0)
        mode = str(p["RSI_MODE"])
        lines += [
            "rsi = _rsi_%d(ctx)" % length,
            "if rsi == None:",
            "    return",
        ]
        if mode == "ABOVE_LEVEL":
            lines += ["if rsi < %.6f:" % level, "    return"]
        elif mode == "BELOW_LEVEL":
            lines += ["if rsi > %.6f:" % level, "    return"]

    return [ln for ln in lines if ln.strip()]


def _orb_direction_lines(direction: str, candles: int) -> list[str]:
    """Confirmation gate for the ORB model, per requested direction."""
    out: list[str] = []
    if direction == "UP":
        out += [
            "under = False",
            "if over:",
            '    ctx.state["streak_up"] = ctx.state.get("streak_up", 0) + 1',
            "else:",
            '    ctx.state["streak_up"] = 0',
            'if ctx.state.get("streak_up", 0) < %d:' % candles,
            "    return",
        ]
    elif direction == "DOWN":
        out += [
            "over = False",
            "if under:",
            '    ctx.state["streak_dn"] = ctx.state.get("streak_dn", 0) + 1',
            "else:",
            '    ctx.state["streak_dn"] = 0',
            'if ctx.state.get("streak_dn", 0) < %d:' % candles,
            "    return",
        ]
    else:
        out += [
            "if over:",
            '    ctx.state["streak_up"] = ctx.state.get("streak_up", 0) + 1',
            '    ctx.state["streak_dn"] = 0',
            "elif under:",
            '    ctx.state["streak_dn"] = ctx.state.get("streak_dn", 0) + 1',
            '    ctx.state["streak_up"] = 0',
            "else:",
            '    ctx.state["streak_up"] = 0',
            '    ctx.state["streak_dn"] = 0',
            'ready_u = ctx.state.get("streak_up", 0) >= %d' % candles,
            'ready_d = ctx.state.get("streak_dn", 0) >= %d' % candles,
            "if not (ready_u or ready_d):",
            "    return",
        ]
    return out


def _tick_block(p: dict[str, Any], structure: str, model=None) -> str:
    min_gap = int(p.get("MINUTES_BETWEEN_POSITIONS", 0) or 0)

    lines = [
        "def on_tick(ctx):",
        "    closing = ctx.state.get(\"closing\")",
        "    if closing == None:",
        '        ctx.state["closing"] = {}',
        "    armed = ctx.state.get(\"armed\")",
        "    if armed == None:",
        '        ctx.state["armed"] = {}',
        "    _track(ctx)",
        "",
        "    if not _day_allowed(ctx):",
        "        return",
        "",
        "    for t in ctx.trades():",
        '        if t.status == "open":',
        "            _manage(ctx, t)",
        "",
    ]

    lines += ["    " + ln for ln in _gate_lines(p, model)]
    lines += [
        "",
        '    if ctx.state.get("opened", 0) >= MAX_TRADES:',
        "        return",
        "",
    ]
    if min_gap > 0:
        lines += [
            "    now_min = ctx.now().hour * 60 + ctx.now().minute",
            '    if ctx.state["gap_min"] >= 0 and now_min - ctx.state["gap_min"] < MIN_ENTRY_GAP:',
            "        return",
            "",
        ]
    lines += [
        '    if ctx.state.get("st_primary") != "open":',
        '        t = ctx.open_trade("primary", build_%s)' % structure,
        '        if t != None:',
        '            ctx.state["st_primary"] = "open"',
        '            ctx.state["opened"] = ctx.state.get("opened", 0) + 1',
        '            ctx.state["gap_min"] = ctx.now().hour * 60 + ctx.now().minute',
    ]
    return "\n".join(lines)
def _order_filled_block() -> str:
    return '''\
def on_order_filled(ctx, order):
    if order.status != "filled":
        return
    for t in ctx.trades():
        if t.status == "open":
            rec = ctx.state.get(t.label)
            if rec == None:
                rec = {"credit": t.entry_fill_price}
                ctx.state[t.label] = rec
            rec["entry_min"] = ENTRY_MIN_EPOCH - ctx.minutes_to_close()
'''


# ===========================================================================
# Parameter normalisation
# ===========================================================================


def normalise_params(raw: dict[str, Any]) -> dict[str, Any]:
    """Convert catalog percent units into the fractions/values the code uses.

    The UI/catalog convention is whole percents: ``100`` means ``100%`` and
    ``25`` means ``25%``. Legacy fraction inputs (``0.25``) are still accepted.

    * Delta columns (``SHORT_PUT_DELTA`` / ``SHORT_CALL_DELTA``) are whole
      deltas in some catalog rows (25) and fractions in others (0.25); the
      emitted value is always a fraction.
    * Move keys (VIX/IV ranks, ``VOL_MOVE_PCT``, ``MOVE_FROM_*``,
      ``ORB_PADDING_PCT``/``ORB_FADE_PCT``, ``GEX_FROM_*_PCT``) are scaled to
      percent-points / 0-100 ranks: values >= 1 pass through unchanged, legacy
      fractions (< 1) are multiplied by 100. Consumers (``_pct`` / filters)
      then divide by 100 where a fraction is needed for comparisons.
    * Risk/target columns (``*_PCT`` / ``*_PERCENT``) become fractions: whole
      percents >= 1 are divided by 100 (50 -> 0.50); legacy fractions pass
      through unchanged.
    """
    out = dict(raw)
    delta_keys = {"SHORT_PUT_DELTA", "SHORT_CALL_DELTA", "LONG_PUT_VALUE", "LONG_CALL_VALUE"}
    move_keys = {
        "VIX_RANK_MIN",
        "VIX_RANK_MAX",
        "IV_RANK_MIN",
        "IV_RANK_MAX",
        "VOL_MOVE_PCT",
        "MOVE_FROM_OPEN",
        "MOVE_FROM_TODAY_HIGH",
        "MOVE_FROM_TODAY_LOW",
        "ORB_PADDING_PCT",
        "ORB_FADE_PCT",
        "GEX_FROM_CALL_WALL_PCT",
        "GEX_FROM_PUT_WALL_PCT",
        "GEX_FROM_FLIP_PCT",
    }
    rank_keys = {"BETA_WEIGHT_MIN", "BETA_WEIGHT_MAX"}

    for key in list(out):
        value = out[key]
        if isinstance(value, bool) or value is None or not isinstance(value, (int, float)):
            continue
        f = float(value)

        if key in delta_keys and key != "LONG_PUT_VALUE" and key != "LONG_CALL_VALUE":
            # delta: whole-delta (25) -> fraction (0.25)
            out[key] = f / 100.0 if f >= 1.0 else f
        elif key in ("LONG_PUT_VALUE", "LONG_CALL_VALUE"):
            # method-dependent: PREMIUM/PERCENT values are dollars; DELTA is a
            # delta fraction. Emitted as-is; the finder picks the right column.
            out[key] = f
        elif key in move_keys:
            # Catalog convention is already a percentage point (0.1 == 0.1%),
            # matching the field labels; do not reinterpret it as a fraction.
            out[key] = f
        elif key in rank_keys:
            out[key] = f
        elif key.endswith("_PCT") or key.endswith("_PERCENT"):
            out[key] = f / 100.0 if f >= 1.0 else f
    return out


def _pct(value: float) -> float:
    """Convert a percentage point column to a fraction (0.1 == 0.1%).

    Catalog fields are stored as percentages, not fractions; dividing by 100
    unconditionally keeps ORB padding at the intended scale instead of making
    the breakout condition unreachable.
    """
    return float(value) / 100.0

def _fnum(value: Any, default: Optional[float] = None) -> Optional[float]:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ===========================================================================
# Entry model / structure resolution
# ===========================================================================


def _model_key(p: dict[str, Any]) -> str:
    raw = str(p.get("signal_type", p.get("SIGNAL_TYPE", "time")) or "time").strip().lower()
    key = _SIGNAL_ALIASES.get(raw, raw)
    return key if key in ENTRY_MODELS else "time"


def _structure(p: dict[str, Any]) -> str:
    raw = str(p.get("STRUCTURE", "pcs") or "pcs").strip().lower()
    if raw in {s.value for s in Structure}:
        return raw
    return _STRUCTURE_ALIASES.get(raw, "pcs")


# Backwards-compatible names retained from the previous module surface.
build_constants = _constants_block
generate_signal_logic = _gate_lines


__all__ = [
    "PLATFORM_ENTRY_WINDOW",
    "generate_strategy_code",
    "calculate_code_hash",
    "get_timestamp",
    "get_signal_description",
    "normalise_params",
]
