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
the builder UI, already in their catalog units (``unit`` in
:mod:`backend.param_catalog`; percents are converted with
``percent_to_fraction`` where they are consumed, never rescaled here).

The entry side (window, days, opening ranges, candles, filters) is analysed
and emitted by :mod:`backend.signals.entry`; a definition it cannot trade as
written raises :class:`StrategyDefinitionError` with the reason (the same
messages ``validate_definition`` reports).

Bookkeeping (correct whether or not the platform keeps ``ctx.state`` between
sessions and whether or not it calls ``on_session_start``):

* ``_reset_session`` seeds every ``ctx.state`` key the code reads; it runs
  from ``on_session_start`` and again whenever ``ctx.session_date()`` differs
  from the stored ``day`` (first tick / fill callback of a session).
* ``MAX_DAILY_TRADES = N`` gives N sequential slots ``primary``,
  ``primary_2`` .. ``primary_N`` (WhisperTrades sequential bot): slot k opens
  only after slot k-1's trade is terminal (closed / stopped / not_filled, or
  a CLOSE_SHORT_ONLY remainder with no short left) and
  ``MIN_ENTRY_GAP`` minutes have passed since it finished. The finish time
  (``slot_done[label]``) is stamped by ``_note_finished`` on the first tick
  (or fill callback) that sees the trade finished, before any entry gate can
  return, so a closed filter does not delay the start of the cooldown. Every
  label is a constant at its call site; the platform's per-session label latch
  then guarantees at most one trade per slot. The dual-range ORB instead opens
  one position per trigger (labels ``lower``, ``lower_2`` .. / ``upper`` ..).
* Per-position state is keyed by label: ``entries[label]`` (entry premium and
  fill time), ``peak[label]`` (trailing), ``closing[label]`` (a resting
  close, the SELL_ABANDONED_LONG wing sale, is working), ``refresh[label]``
  (that close came back unfilled: place it again), ``exiting[label]`` (an
  exit was requested), ``breach[label]`` (STOP_SENSITIVITY),
  ``tbreach[label]`` (TRAIL_SENSITIVITY).
* Exits (engine_parts.emit_manage) apply only what the definition sets: no
  exit parameter is taken from a catalog default (CONTRACT section 3).

Size (the platform's 24 KB limit): shared helpers are emitted once and only
with what the strategy uses (``_wing`` carries the gap code of the wing
methods in use, ``_bounded_strike`` only with a delta bound set, the
breakeven search's ``_side`` / ``_ladder`` / ``_rungs`` (``_rungs`` with the
gap code of its wings' methods only) only with SHORT_EM_RULE BREAKEVENS, ``_day_number`` once for the
event bitmap and the bundled market data together), and dual sides whose
builders come out identical (a winged short_strangle and an ic on the same
settings) share one builder, which opens both sides' positions. Code with the
BREAKEVENS pair window (``engine_parts.PAIR_WINDOW``, about 1 KB a two-sided
builder) that is over the limit is emitted in compact form
(:func:`compact_code`: the same program without the comments inside its
functions, indents halved), which always has room for the window where the
put x call loop it replaced had room; no code scores every pair. Code with the
ATM IV gate (``ATM_IV_MARK``) that is over the limit takes the compact form too.

Bundled market data (daily SMA, daily RSI, IV rank, EMA crossover;
:mod:`backend.signals.market_data`, the active bundle at generation time) is
embedded into the code of a definition that needs it; such code carries the
licence line ``market_data.BUNDLED_DATA_HEADER`` in its header. A series
that cannot be encoded (a value beyond the encoding's capacity) fails
generation with the reason.
"""

from __future__ import annotations

import ast
import hashlib
import io
import math
import re
import tokenize
from datetime import date
from datetime import datetime
from typing import Any, Optional

from .engine_parts import (
    CENTER_DELTAS,
    DELTA_BOUNDS,
    NEAR_HELPER,
    OTM_PARAMS,
    PAIR_WINDOW_MARK,
    ExitPlan,
    StrategyDefinitionError,
    center_delta,
    delta_bounds,
    delta_sides_used,
    delta_sold,
    em_rule,
    emit_builder,
    emit_manage,
    emit_rearm,
    exit_constants,
    breakeven_helpers,
    breakeven_methods,
    resolve_delta,
    resolve_exits,
    scan_wing_sides,
    sold_by_delta,
    strike_rule,
    structure_spec,
    uses_bounded_strike,
    uses_breakevens,
    uses_near,
    wing_constants,
    wing_helper,
    wing_methods,
    wing_problems,
)
from .param_catalog import canonicalise_definition, percent_to_fraction, structure_report
from .signals.economic_calendar import blackout_windows, build_classifier, default_calendar
from .signals.entry import (
    EntryPlan,
    analyse_entry,
    constant_values,
    emit_dual_entry_lines,
    emit_gate_lines,
    emit_helpers,
    emit_market_data,
    emit_track_lines,
    shape_comments,
    shape_values,
)
from .signals import market_data as _md
from .signals.entrymodels import (
    ENTRY_MODELS,
    MODEL_SPECIFIC_PARAMS,
    SIGNAL_ALIASES,
    applied_defaults,
    canonical_structure,
    get_model,
    resolve_model_key,
    structure_choices,
)

#: Kept for compatibility with callers of the previous module.
PLATFORM_ENTRY_WINDOW = '{"start": "09:31", "end": "15:59"}'

#: Kept for callers of the previous module surface (single source: entrymodels).
_SIGNAL_ALIASES = SIGNAL_ALIASES

#: Most positions per day (WhisperTrades "Max Entries Per Day" allows 1-5).
MAX_SLOTS = 5

#: Trade statuses after which a slot is finished.
TERMINAL_STATUSES = ("closed", "stopped", "not_filled")

#: Above this many blackout dates the list is emitted as a day bitmap.
_DATE_LIST_LIMIT = 120

#: The platform's limit on strategy source size.
MAX_CODE_BYTES = 24 * 1024

#: Marks code with the ATM IV gate (IV_SOURCE ATM_0DTE), which takes the compact form over the limit.
ATM_IV_MARK = "def _atm_iv(ctx):"

#: Widest strategy id written into the header (see :func:`_header_id`).
_HEADER_ID_MAX = 64

#: Exit settings that decide which code is emitted (the method, schedules,
#: switches, sensitivities, clock times): shown in the header's "shape"
#: block, which the code does not read (regenerate to change them). Every
#: other header constant is read by the code (edit it to change the value).
SHAPE_EXIT_CONSTANTS = frozenset({
    "EXIT_METHOD", "GRADUATED_TP", "GRADUATED_SL", "CLOSE_SHORT_ONLY", "SELL_ABANDONED_LONG",
    "STOP_SENSITIVITY", "TRAIL_SENSITIVITY", "EXIT_TIME", "EARLIEST_STOP_TIME", "LATEST_STOP_TIME",
})


# ===========================================================================
# Public API
# ===========================================================================


#: Parameters whose *absent* value is meaningful, so their catalog default
#: must not be materialised over it.
_MATERIALISE_SKIP = {
    "STRUCTURE",
    "DAYS_OF_WEEK",
    "signal_type",
    "SIGNAL_TYPE",
    "EXIT_METHOD",
    "ENTRY_TIME_START",
    "ENTRY_TIME_END",
    "ENTRY_MODE",
    "ENTRY_WINDOW_MINUTES",
    "SCAN_INTERVAL_MINUTES",
    "CONDITION_POLICY",
    # Gate thresholds, not neutral values: a filter stays off until the
    # definition sets it (materialising them turned a plain fixed-time
    # strategy into a VIX-band trade).
    "VIX_MIN",
    "VIX_MAX",
    "MOVE_FROM_TODAY_HIGH",
    # Strike/wing selection is resolved from what the definition actually sets
    # (engine_parts.resolve_wing / resolve_delta, with the catalog default only
    # as the last step).
    "SHORT_PUT_DELTA",
    "SHORT_CALL_DELTA",
    "LONG_PUT_METHOD",
    "LONG_PUT_VALUE",
    "LONG_CALL_METHOD",
    "LONG_CALL_VALUE",
    "SPREAD_WIDTH",
    "SPREAD_WIDTH_PCT",
    "WING_WIDTH",
    "STRANGLE_LONG_METHOD",
    "STRANGLE_LONG_VALUE",
    "MAX_SPREAD_WIDTH",
    # Position count / spacing: absent means one position, no cooldown.
    "MAX_DAILY_TRADES",
    "MINUTES_BETWEEN_POSITIONS",
    "DIRECTION",
    # Diagnostics only when asked for.
    "ORB_DEBUG_LOG",
}


def _never_materialised(name: str, definition: dict[str, Any]) -> bool:
    """Exit/risk, cost, unsupported and informational parameters are never filled in.

    CONTRACT section 3: an exit (target, stop, delta stop, trail, timed exit,
    close-short-only ...) applies only when the definition sets it. Cost
    parameters are informational (the platform applies its own fill and fee
    model); unsupported features stay at their neutral value.
    """
    return (name in _MATERIALISE_SKIP or definition.get("group") == "exit"
            or definition.get("section") == "Costs" or bool(definition.get("deprecated"))
            or definition.get("support", "strategy") != "strategy")


def materialise_defaults(params: dict[str, Any]) -> dict[str, Any]:
    """A definition completed with the defaults the generator works from.

    The entry model's defaults come first, by the one rule every path uses
    (:func:`backend.signals.entrymodels.applied_defaults`: the values the
    builder UI seeds), then catalog defaults for every other strategy
    parameter, except parameters only another entry model reads and the
    never-filled groups of :func:`_never_materialised`.
    """
    from .param_catalog import ALL_PARAMS

    p = dict(params or {})
    key = _model_key(p)
    model = ENTRY_MODELS.get(key) if key else None
    if model is not None:
        p.update(applied_defaults(model, {k: v for k, v in p.items() if v is not None}))
    own = set(model.params) if model is not None else set()
    for name, definition in ALL_PARAMS.items():
        if _never_materialised(name, definition):
            continue
        if name in MODEL_SPECIFIC_PARAMS and name not in own:
            continue
        if name in p and p[name] is not None:
            continue
        default = definition.get("default")
        if default in (None, "", [], {}):
            continue
        p[name] = default
    return p


def generate_strategy_code(strategy_id: str, params: dict[str, Any]) -> str:
    """Generate runnable Starlark source for one 0DTE SPX strategy.

    Raises :class:`StrategyDefinitionError` (a ``ValueError``) with a readable
    message when the definition cannot be traded as written: no or unknown
    STRUCTURE, leg settings that contradict it (only the other side's short
    delta, a contradicting DIRECTION), an unknown or unavailable entry model,
    an invalid or empty window, an ORB direction the structure loses on, a
    feature the platform cannot express, an unresolvable wing, a delta outside
    0-1, a contradictory or likely mis-scaled exit, or a MAX_DAILY_TRADES
    outside 1-5 -- the problems ``validate_definition`` reports. Settings
    that only have no effect (``definition_warnings``) are left out.

    Code with the two-sided BREAKEVENS pair window (``PAIR_WINDOW``) that is
    over the code size limit comes in compact form (:func:`compact_code`: the
    same program, so the same picks and steps, without the comments inside its
    functions), and is refused only if that is over too: with its comments, the
    put x call loop the window replaced would have been over as well. So does
    code with the ATM IV gate (``ATM_IV_MARK``, IV_SOURCE ATM_0DTE): its solve
    adds about 2.4 KB that the approximation it replaced did not.
    """
    code, size = _generate(strategy_id, params)
    if size > MAX_CODE_BYTES and (PAIR_WINDOW_MARK in code or ATM_IV_MARK in code):
        small = compact_code(code)
        size += len(small.encode("utf-8")) - len(code.encode("utf-8"))
        code = small
    if size > MAX_CODE_BYTES:
        raise ValueError(f"Generated code exceeds the 24KB limit ({size} bytes)" + _size_breakdown(
            code, size - MAX_CODE_BYTES))
    return code


def _generate(strategy_id: str, params: dict[str, Any]) -> tuple[str, int]:
    """``(code, size)`` of :func:`generate_strategy_code`, the size not yet checked."""
    canonical = canonicalise_definition(params)
    structure = _structure(canonical)
    # Leg settings that contradict the structure (only the other side's delta,
    # a DIRECTION naming the other side ...) are refused like a broken wing:
    # the strategy would otherwise trade legs nobody configured.
    contradictions, _ = structure_report(canonical)
    if contradictions:
        raise StrategyDefinitionError("; ".join(contradictions))
    plan, fatal, _ = analyse_entry(canonical, structure)
    if fatal or plan is None:
        raise StrategyDefinitionError("; ".join(fatal) or "The entry side cannot be generated.")
    p = normalise_params({k: v for k, v in materialise_defaults(canonical).items() if v is not None})
    p["STRUCTURE"] = structure
    structures = plan.structures or (structure,)
    for s in structures:
        for side in delta_sides_used(p, s):
            # The strike actually used, visible as a module constant.
            p["SHORT_%s_DELTA" % side.upper()] = resolve_delta(p, side)
    problems: list[str] = []
    for s in structures:
        for msg in wing_problems(p, s, include_dead=False):
            if msg not in problems:
                problems.append(msg)
    if problems:
        raise StrategyDefinitionError("; ".join(problems))
    exits = resolve_exits(p, structures[0])
    for s in structures[1:]:
        resolve_exits(p, s)  # fatal exit problems of the other side's structure
    slots = 0 if plan.dual else _slot_count(p)
    gap = 0.0 if plan.dual else _entry_gap(p)
    for name, value in constant_values(plan).items():
        p[name] = value

    qty = _position_size(p)
    builders = []
    wing_done = bounded_done = mid_done = near_done = False
    bodies: dict[str, str] = {}   # builder body -> the structure whose builder it is
    shared: dict[str, str] = {}   # structure -> the structure whose identical builder opens it
    # the wing methods of every builder: the one shared _wing carries their code only (and the
    # BREAKEVENS search's helpers the code of their sides' wings only)
    methods = set().union(*(wing_methods(p, s) for s in structures))
    be_methods = set().union(*(breakeven_methods(p, s) for s in structures))
    for s in structures:
        has_wings = bool(scan_wing_sides(p, s))
        bounded = uses_bounded_strike(p, s)
        if uses_near(p, s) and not near_done:
            builders.append(NEAR_HELPER.rstrip("\n"))
            near_done = True
        if uses_breakevens(p, s) and not mid_done:
            builders += [h.rstrip("\n") for h in breakeven_helpers(be_methods)]
            mid_done = True
        if (has_wings and not wing_done) or (bounded and not bounded_done):
            # the helpers this builder needs, each emitted once per strategy
            from .engine_parts import BOUNDED_STRIKE_HELPER

            if has_wings and not wing_done:
                builders.append(wing_helper(methods).rstrip("\n"))
            if bounded and not bounded_done:
                builders.append(BOUNDED_STRIKE_HELPER.rstrip("\n"))
        text = emit_builder(s, p, qty, with_helpers=False, premium_min=plan.premium_min,
                            premium_max=plan.premium_max).rstrip("\n")
        body = text.split("\n", 1)[1]
        if body in bodies:
            # Two dual-side structures with the same legs and price (a winged
            # short_strangle and an ic on the same settings): one builder opens
            # both sides' positions, as one builder already backs many labels.
            shared[s] = bodies[body]
            builders.append("# build_%s also opens the %s positions (the same legs and price)."
                            % (bodies[body], s))
        else:
            bodies[body] = s
            builders.append(text)
        wing_done = wing_done or has_wings
        bounded_done = bounded_done or bounded
    tick = _tick_block(plan, structure, slots)
    for s, first in shared.items():
        tick = tick.replace(", build_%s)" % s, ", build_%s)" % first)

    market = ""
    if plan.bundled:
        try:
            market = emit_market_data(plan)
        except _md.MarketDataError as exc:
            from .signals.entry import market_data_problem_text

            raise StrategyDefinitionError(
                "The bundled market data cannot be embedded in this strategy: %s" % market_data_problem_text(exc)
            ) from None
    manage = emit_manage(p, exits).rstrip("\n")
    sections = [
        _header(strategy_id, bundled=plan.bundled),
        _constants_block(p, plan, structures, exits, slots, gap),
        _day_facts_block(p, day_number=plan.bundled),
        market,
        _RESET_PLACEHOLDER,
        _track_block(plan),
        emit_helpers(plan),
        _helpers_block(exits, sequential=not plan.dual, slots=slots),
        *builders,
        manage,
        emit_rearm(exits.close_short_only, "def _exit(" in manage).rstrip("\n"),
        tick,
        _order_filled_block(track_finished=not plan.dual and slots > 1),
    ]
    code = "\n\n\n".join(s.strip("\n") for s in sections if s.strip()) + "\n"
    code = code.replace(_RESET_PLACEHOLDER, _reset_session_block(code))

    # The limit is applied as if the id took its widest header form, so
    # whether a definition fits never depends on the id it is generated
    # under (validation generates with a short placeholder id).
    return code, len(code.encode("utf-8")) + _HEADER_ID_MAX - len(_header_id(strategy_id))


#: The header line of code in compact form (:func:`compact_code`).
COMPACT_NOTE = "# Compact form, to fit the 24 KB limit: no comments inside the functions, indents halved."


def compact_code(code: str) -> str:
    """``code`` in compact form: the same program in fewer bytes.

    Inside every function, comment lines and blank lines are left out, a comment after code is cut and
    each indent is halved (2 spaces a level for 4); every top-level line stays as it is (the header
    blocks, the settings, the data tables) and :data:`COMPACT_NOTE` is added to the header. Neither a
    comment nor the width of an indent is part of a Starlark program, so the tokens (an indent's width
    aside), the syntax tree and every step the platform counts are those of ``code``. Checked: when the
    syntax tree differs (code this does not expect, such as a string running over lines), ``code`` comes
    back as it is. Code in compact form comes back as it is.
    """
    lines = code.split("\n")
    if COMPACT_NOTE in lines:
        return code
    try:
        tree = ast.parse(code)
        tokens = list(tokenize.generate_tokens(io.StringIO(code).readline))
    except (SyntaxError, tokenize.TokenError):
        return code
    inside: set[int] = set()   # indexes of the lines after a function's def line
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            inside.update(range(node.lineno, node.end_lineno))
    cut: dict[int, int] = {}
    for tok in tokens:
        row = tok.start[0] - 1
        if tok.type == tokenize.STRING and tok.end[0] > tok.start[0] and inside.intersection(
                range(row, tok.end[0])):
            return code   # a string over lines inside a function: its lines hold no indents
        if tok.type == tokenize.COMMENT and row in inside:
            cut[row] = tok.start[1]
    out = []
    for i, line in enumerate(lines):
        if i in inside:
            line = line[:cut.get(i, len(line))].rstrip()
            if not line:
                continue
            n = len(line) - len(line.lstrip(" "))
            line = " " * (n // 2) + line[n:]
        out.append(line)
        if line == "# DO NOT EDIT MANUALLY":
            out.append(COMPACT_NOTE)
    if COMPACT_NOTE not in out:
        out.insert(0, COMPACT_NOTE)
    small = "\n".join(out)
    try:
        same = ast.dump(ast.parse(small)) == ast.dump(tree)
    except SyntaxError:
        same = False
    return small if same else code


#: The bundled market data streams of the generated code, by the filter that embeds them.
_BUNDLED_STREAMS = (
    (("_XF", "_XS", "_XT"), "the EMA crossover seeds", ("EMA_CROSS_FAST", "EMA_CROSS_SLOW")),
    (("_SPX",), "the SPX closes of the daily SMA", ("DAILY_SMA_DAYS",)),
    (("_VLO", "_VHI"), "the VIX 252-day lows / highs of the IV rank", ("IV_RANK_MIN", "IV_RANK_MAX")),
    (("_DRSI",), "the daily RSI decisions", ("DAILY_RSI_PERIOD",)),
)


def _size_breakdown(code: str, over: int) -> str:
    """``": ... over; the bundled market data takes ..."`` for a refused size (empty without bundled data)."""
    parts = []
    for names, what, settings in _BUNDLED_STREAMS:
        size = sum(len(m.group(0).encode("utf-8")) + 1 for n in names
                   for m in re.finditer(r'(?m)^%s(?:_START|_N)? = .*$' % n, code))
        if size:
            parts.append((size, "%s (%s) about %.1f KB" % (what, " / ".join(settings), size / 1024.0)))
    if not parts:
        return ", %d bytes over." % over
    parts.sort(reverse=True)
    return (", %d bytes over. The bundled market data takes about %.1f KB of it: %s. Turn off one of these "
            "filters, or another feature, to fit." % (
                over, sum(n for n, _ in parts) / 1024.0, "; ".join(t for _, t in parts)))


def _position_size(p: dict[str, Any]) -> int:
    """Contracts per leg (POSITION_SIZE, at least 1; the header shows this value)."""
    return max(int(p.get("POSITION_SIZE", 1) or 1), 1)


def _slot_count(p: dict[str, Any]) -> int:
    raw = p.get("MAX_DAILY_TRADES", 1)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = 0.0
    if isinstance(raw, bool) or not math.isfinite(value) or value != int(value) or not 1 <= value <= MAX_SLOTS:
        raise StrategyDefinitionError(
            "MAX_DAILY_TRADES=%r must be a whole number from 1 to %d." % (raw, MAX_SLOTS)
        )
    return int(value)


def _entry_gap(p: dict[str, Any]) -> float:
    raw = p.get("MINUTES_BETWEEN_POSITIONS")
    gap = 0.0 if raw is None else _fnum(raw)
    if gap is None or isinstance(raw, bool) or not math.isfinite(gap) or gap < 0:
        raise StrategyDefinitionError(
            "MINUTES_BETWEEN_POSITIONS=%r must be a number of minutes >= 0." % (raw,)
        )
    return gap


def calculate_code_hash(code: str) -> str:
    """SHA-256 prefix identifying generated source."""
    return hashlib.sha256(code.encode("utf-8")).hexdigest()[:16]


def get_timestamp() -> str:
    """ISO timestamp written into the header (always ``YYYY-MM-DDTHH:MM:SS``)."""
    return datetime.now().isoformat(timespec="seconds")


def get_signal_description(params: dict[str, Any]) -> str:
    """Human-readable summary of entry model + structure."""
    p = {k: v for k, v in (params or {}).items() if v is not None}
    key = _model_key(p)
    if key is None:
        return "unknown entry model"
    label = get_model(key).label
    structure = canonical_structure(p.get("STRUCTURE")) or "no structure"
    direction = str(p.get("DIRECTION", "both")).lower()
    if direction in ("put", "call"):
        label += f" ({direction}s)"
    return f"{label} / {structure}"


# ===========================================================================
# Header / constants
# ===========================================================================


_HEADER_ID_SAFE = re.compile(r"[^A-Za-z0-9_.:-]")


def _header_id(strategy_id: Any) -> str:
    """The strategy id as written in the header comment: one line, at most ``_HEADER_ID_MAX`` chars.

    Characters outside ``[A-Za-z0-9_.:-]`` become ``_`` (a newline in an id
    must not end the comment); a longer id keeps its first characters plus a
    hash of the whole id, so distinct ids stay distinct.
    """
    text = _HEADER_ID_SAFE.sub("_", str(strategy_id))
    if len(text) <= _HEADER_ID_MAX:
        return text
    digest = hashlib.sha256(str(strategy_id).encode("utf-8")).hexdigest()[:8]
    return text[: _HEADER_ID_MAX - 9] + "~" + digest


def _header(strategy_id: str, bundled: bool = False) -> str:
    lines = [
        "# Auto-generated Starlark strategy",
        f"# Strategy ID: {_header_id(strategy_id)}",
        f"# Generated: {get_timestamp()}",
        "# DO NOT EDIT MANUALLY",
        "#",
        "# 0DTE SPX only: every leg is a same-day SPX option.",
    ]
    if bundled:
        lines.append(_md.BUNDLED_DATA_HEADER)
    return "\n".join(lines)


def _lit(value: Any) -> str:
    """Render a Python value as a Starlark literal."""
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


def _constants_block(p: dict[str, Any], plan: EntryPlan, structures: tuple[str, ...],
                     exits: Optional[ExitPlan], slots: int, gap: float) -> str:
    start, end = plan.platform_window
    window = '{"start": "%s", "end": "%s"' % (start, end)
    if plan.weekdays != (0, 1, 2, 3, 4):
        # Platform weekday numbers are Monday=0 .. Sunday=6.
        window += ', "days": [%s]' % ", ".join(str(d) for d in plan.weekdays)
    window += "}"
    if plan.tracks_session:
        lines = ["# The platform places entries inside this window; it opens at 09:31 to track the",
                 "# session from its first tick, and on_tick checks %s-%s (end exclusive)." % plan.window_text]
    else:
        lines = ["# The platform places entries inside this window."]
    lines += ["PLATFORM_ENTRY_WINDOW = " + window, ""]
    exit_shown = exit_constants(p, exits) if exits is not None else {}
    # 1. shape: what decides which code is emitted (not read back)
    lines += ["# Code shape (not read by it): regenerate to change.",
              'STRUCTURE = "%s"' % p["STRUCTURE"]]
    for side in plan.dual:
        lines.append('%s_STRUCTURE = "%s"' % (side.name.upper(), side.structure))
    if slots > 1:
        lines += ["# Sequential positions per day (labels primary, primary_2 ..).", "MAX_TRADES = %d" % slots]
    elif slots:
        # (one position per day: no cooldown, MINUTES_BETWEEN_POSITIONS has no effect)
        lines += ["# One position per day (label primary).", "MAX_TRADES = 1"]
    lines += ["%s = %s" % (name, _lit(value)) for name, value in sorted(exit_shown.items())
              if name in SHAPE_EXIT_CONSTANTS]
    shape = dict(shape_values(plan))
    if any(strike_rule(p, s, side) == "em" for s in structures for side in sold_by_delta(s)):
        shape["SHORT_EM_RULE"] = em_rule(p)
    lines += shape_comments(plan)
    lines += ["%s = %s" % (name, _lit(value)) for name, value in sorted(shape.items())]
    lines.append("_TERMINAL = [%s]" % ", ".join('"%s"' % t for t in TERMINAL_STATUSES))
    # 2. live: values the code reads
    lines += ["", "# Settings in effect (catalog units): edit to change."]
    if slots > 1:
        lines += ["# Cooldown in minutes after a position is finished before the next may open.",
                  "MIN_ENTRY_GAP = %s" % (int(gap) if gap == int(gap) else repr(gap))]
    shown: dict[str, Any] = {"POSITION_SIZE": _position_size(p)}
    for s in structures:
        for side in delta_sides_used(p, s):
            name = "SHORT_%s_DELTA" % side.upper()
            shown[name] = p[name]
        for side in delta_sold(p, s):
            for name, value in zip(DELTA_BOUNDS[side], delta_bounds(p, side)):
                if value is not None:
                    shown[name] = value
        for side in sold_by_delta(s):
            rule = strike_rule(p, s, side)
            if rule != "delta":
                name = "SHORT_EM_PCT" if rule == "em" else OTM_PARAMS[side]
                shown[name] = _fnum(p.get(name))
        center = center_delta(p) if structure_spec(s).family == "fly" else None
        if center is not None:
            shown[CENTER_DELTAS[center[0]]] = center[1]
        shown.update(wing_constants(p, s))
    shown.update(constant_values(plan))
    if plan.premium_min is not None:
        shown["PREMIUM_MIN"] = plan.premium_min
    if plan.premium_max is not None:
        shown["PREMIUM_MAX"] = plan.premium_max
    shown.update({k: v for k, v in exit_shown.items() if k not in SHAPE_EXIT_CONSTANTS})
    lines += ["%s = %s" % (name, _lit(value)) for name, value in sorted(shown.items())]
    return "\n".join(lines)


# ===========================================================================
# Weekday / event filtering
# ===========================================================================


def _calendar_policy(p: dict[str, Any]) -> str:
    """OUTSIDE_EVENT_CALENDAR: what a session outside the bundled event dates does."""
    raw = p.get("OUTSIDE_EVENT_CALENDAR")
    policy = "SKIP_SESSION" if raw is None or str(raw).strip() == "" else str(raw).strip().upper()
    if policy not in ("SKIP_SESSION", "TRADE"):
        raise StrategyDefinitionError("OUTSIDE_EVENT_CALENDAR=%r must be SKIP_SESSION or TRADE." % (raw,))
    return policy


def _build_classifier(p: dict[str, Any]):
    # FOMC / CPI / NFP windows: the symmetric *_AVOIDANCE_DAYS, or the
    # WhisperTrades form AVOID_<EVENT> with <EVENT>_DAYS_BEFORE / _AFTER (0 / 0 =
    # the event day only); see economic_calendar.blackout_windows.
    windows, opex, fatal, _ = blackout_windows(p)
    if fatal:
        raise StrategyDefinitionError("; ".join(fatal))
    try:
        return build_classifier(
            days_of_week=p.get("DAYS_OF_WEEK", "MTWRF"),
            calendar=default_calendar(),
            events=windows,
            opex_off=opex,
            trade_outside_coverage=_calendar_policy(p) == "TRADE",
        )
    except ValueError as exc:
        raise StrategyDefinitionError(str(exc)) from None


def _day_number(day: date) -> int:
    """Same arithmetic as the emitted ``_day_number`` (days from a fixed epoch)."""
    y, m = (day.year - 1, day.month + 12) if day.month < 3 else (day.year, day.month)
    return 365 * y + y // 4 - y // 100 + y // 400 + (153 * (m - 3) + 2) // 5 + day.day


def _off_bitmap(off: list[str]) -> tuple[int, str]:
    """``(base, digits)``: the blackout sessions ``off`` as a compact weekday bitmap.

    Weekday ``i`` counted from the Monday ``base`` (a ``_day_number``) is
    ``k = _day_number(day) - base`` -> ``i = k // 7 * 5 + k % 7`` (weekends
    are skipped: they never trade). Digit ``i // 3`` holds days ``i``,
    ``i + 1``, ``i + 2`` as the octal bits 1, 2, 4, so the emitted decoder
    needs only ``int()`` of a digit and integer arithmetic.
    """
    first = date.fromisoformat(off[0])
    base = _day_number(first) - first.weekday()
    weekdays: set[int] = set()
    for iso in off:
        k = _day_number(date.fromisoformat(iso)) - base
        if k % 7 < 5:
            weekdays.add(k // 7 * 5 + k % 7)
    digits = [0] * (max(weekdays) // 3 + 1)
    for i in weekdays:
        digits[i // 3] += (1, 2, 4)[i % 3]
    return base, "".join(str(d) for d in digits)


def _day_facts_block(p: dict[str, Any], day_number: bool = False) -> str:
    """Weekday mask, event blackouts and ``_day_allowed``.

    ``_day_number`` is emitted once, for the event bitmap and (``day_number``)
    the bundled market data block together (``market_data.STARLARK_DAY_NUMBER``,
    the one source of it).
    """
    classifier = _build_classifier(p)
    off = sorted(classifier.event_off_dates)
    lines = [
        "# Weekday mask in platform numbering (Monday=0 .. Sunday=6).",
        "_ALLOWED_WEEKDAYS = [" + ", ".join(str(w) for w in classifier.weekdays) + "]",
    ]
    big = len(off) > _DATE_LIST_LIMIT
    if big:
        base, digits = _off_bitmap(off)
        lines += [
            "# Blackout sessions (FOMC/CPI/NFP/OpEx windows): weekday i from the Monday",
            "# _OFF_BASE is bit i % 3 (1, 2, 4) of digit i // 3.",
            "_OFF_BASE = %d" % base,
            '_OFF_MAP = "%s"' % digits,
        ]
    else:
        lines += [
            "# Entry-blackout sessions from the backtester's economic calendar.",
            "_EVENT_OFF_DATES = [" + ", ".join('"%s"' % d for d in off) + "]",
        ]
    lines += ["", "", '''\
def _iso_weekday(iso):
    # Tomohiko Sakamoto, shifted to the platform's Monday=0.
    y = int(iso[0:4])
    m = int(iso[5:7])
    d = int(iso[8:10])
    t = [0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4]
    yy = y - 1 if m < 3 else y
    sunday0 = (yy + yy // 4 - yy // 100 + yy // 400 + t[m - 1] + d) % 7
    return (sunday0 + 6) % 7


def _in_list(values, needle):
    for v in values:
        if v == needle:
            return True
    return False''']
    if big or day_number:
        lines += ["", "", _md.STARLARK_DAY_NUMBER]
    body = [
        "",
        "",
        "def _day_allowed(ctx):",
        "    iso = ctx.session_date()",
        "    if iso == None or len(iso) != 10:",
        "        return False",
    ]
    if classifier.coverage is not None:
        lo, hi = classifier.coverage
        action = "trade" if classifier.trade_outside_coverage else "skip_session"
        body += [
            "    # Blackouts unknown outside these dates: %s (OUTSIDE_EVENT_CALENDAR)."
            % ("trade without them" if classifier.trade_outside_coverage else "skip the session"),
            '    if iso < "%s" or iso > "%s":' % (lo, hi),
            '        if ctx.state["cal_gap"] != iso:',
            '            ctx.state["cal_gap"] = iso',
            '            ctx.log("event_calendar_gap", day=iso, covered_from="%s", covered_to="%s", action="%s")'
            % (lo, hi, action),
        ]
        if not classifier.trade_outside_coverage:
            body.append("        return False")
    if big:
        body += [
            "    k = _day_number(iso) - _OFF_BASE",
            "    i = k // 7 * 5 + k % 7",
            "    if k >= 0 and k % 7 < 5 and i // 3 < len(_OFF_MAP):",
            "        if (int(_OFF_MAP[i // 3]) // [1, 2, 4][i % 3]) % 2 == 1:",
            "            return False",
        ]
    elif off:
        body += ["    if _in_list(_EVENT_OFF_DATES, iso):", "        return False"]
    body.append("    return _in_list(_ALLOWED_WEEKDAYS, _iso_weekday(iso))")
    return "\n".join(lines + body)


# ===========================================================================
# Tracking, helpers, on_tick
# ===========================================================================


def _track_block(plan: EntryPlan) -> str:
    lines = [
        "def _track(ctx):",
        "    # Start the session, then track what the entry reads (before any gate returns).",
        "    _ensure_session(ctx)",
    ]
    if plan.bundled:
        lines.append("    _md_load(ctx)")
    body = emit_track_lines(plan)
    if body:
        lines += ["    spx = ctx.spx()", "    if spx == None:", "        return"] + body
    return "\n".join(lines)


def _helpers_block(exits: Optional[ExitPlan] = None, sequential: bool = True, slots: int = 1) -> str:
    text = '''\
def _sec(ctx):
    now = ctx.now()
    return now.hour * 3600 + now.minute * 60 + now.second


def _entry_record(ctx, trade):
    # Entry premium and fill second, recorded once per label (at the fill).
    if trade.entry_fill_price == None:
        return None
    entries = ctx.state["entries"]
    rec = entries.get(trade.label)
    if rec == None:
        rec = {"premium": trade.entry_fill_price, "entry_sec": _sec(ctx)}
        entries[trade.label] = rec
    return rec'''
    if not sequential:
        return text
    if slots <= 1:
        return text + '''


def _slot_free(ctx, label, prev):
    # `label` opens once per session.
    for t in ctx.trades():
        if t.label == label:
            return False
    return True'''
    finished = '_in_list(_TERMINAL, t.status)'
    note = ""
    has_short = ""
    if exits is not None and exits.close_short_only:
        # CLOSE_SHORT_ONLY leaves the wings open after the shorts are bought
        # back; WhisperTrades counts that position as exited.
        finished = '(_in_list(_TERMINAL, t.status) or (t.status == "open" and not _has_short(t)))'
        note = "\n    # (a CLOSE_SHORT_ONLY remainder, open with no short left, is finished)"
        has_short = '''


def _has_short(trade):
    for p in trade.legs:
        if p.direction == "short" and p.quantity > 0:
            return True
    return False'''
    return text + '''


def _note_finished(ctx):
    # The second each position was first seen finished (every tick before any
    # gate, and on fills): MIN_ENTRY_GAP counts from the exit itself.%s
    done = ctx.state["slot_done"]
    for t in ctx.trades():
        if done.get(t.label) == None and %s:
            done[t.label] = _sec(ctx)


def _slot_free(ctx, label, prev):
    # Once per session; a later slot MIN_ENTRY_GAP minutes after the previous finished.
    for t in ctx.trades():
        if t.label == label:
            return False
    if prev == None:
        return True
    end = ctx.state["slot_done"].get(prev)
    if end == None:
        return False
    return ctx.cmp(_sec(ctx) - end, MIN_ENTRY_GAP * 60.0) >= 0''' % (note, finished) + has_short


def _tick_block(plan: EntryPlan, structure: str, slots: int = 1) -> str:
    lines = [
        "def on_tick(ctx):",
        "    _track(ctx)",
        "    # manage open positions before any entry gate returns",
        "    _rearm(ctx)",
        "    for t in ctx.trades():",
        '        if t.status == "open":',
        "            _manage(ctx, t)",
    ]
    if not plan.dual and slots > 1:
        lines.append("    _note_finished(ctx)")
    lines += [
        "",
        "    if not _day_allowed(ctx):",
        "        return",
    ]
    lines += ["    " + ln for ln in emit_gate_lines(plan, slots)]
    if plan.dual:
        lines += emit_dual_entry_lines(plan)
        return "\n".join(lines)
    lines += ["", "    # sequential slots: one constant label per call site"]
    labels = slot_labels(slots)
    for index, label in enumerate(labels):
        prev = "None" if index == 0 else '"%s"' % labels[index - 1]
        keyword = "if" if index == 0 else "elif"
        lines += [
            '    %s _slot_free(ctx, "%s", %s):' % (keyword, label, prev),
            '        ctx.open_trade("%s", build_%s)' % (label, structure),
        ]
    return "\n".join(lines)


def slot_labels(slots: int) -> list[str]:
    """Labels of the sequential position slots: primary, primary_2, ..."""
    return ["primary"] + ["primary_%d" % k for k in range(2, slots + 1)]


def _order_filled_block(track_finished: bool = False) -> str:
    finished = "\n    _note_finished(ctx)" if track_finished else ""
    return '''\
def on_order_filled(ctx, order):
    # Any status, possibly repeated: a non-fill re-arms closes, a fill records entries.
    _ensure_session(ctx)
    if order.status != "filled":
        _note_unfilled(ctx, order)
        return
    for t in ctx.trades():
        if t.status == "open":
            _entry_record(ctx, t)%s
''' % finished


#: Replaced by :func:`_reset_session_block` once the rest of the code exists.
_RESET_PLACEHOLDER = "# @@RESET_SESSION@@"

#: ctx.state keys holding per-label (or per-candle-series) dicts.
_DICT_STATE_KEYS = ("closing", "exiting", "breach", "tbreach", "peak", "entries", "slot_done", "refresh", "cbucket",
                    "clast")

#: Dict keys every strategy seeds (read by the exit and slot helpers).
_ALWAYS_SEEDED = ("closing", "exiting", "breach", "peak", "entries", "slot_done", "refresh")


def _reset_session_block(code: str) -> str:
    """``_reset_session`` / ``_ensure_session`` / ``on_session_start``.

    Seeds every ``ctx.state`` key the generated code reads or writes (found
    by scanning the code, so a new key can never be left unseeded): per-label
    dicts start empty, counters read as ``get(key, 0)`` start at 0, all other
    keys at ``None``. ``day`` records the session the state belongs to.
    """
    keys = set(re.findall(r'ctx\.state(?:\.get)?[\[(]"([A-Za-z0-9_]+)"', code))
    counters = set(re.findall(r'ctx\.state\.get\("([A-Za-z0-9_]+)", 0\)', code))
    keys -= {"day"}
    keys |= set(_ALWAYS_SEEDED)
    lines = [
        "def _reset_session(ctx):",
        "    # Seeds every state key the code reads.",
        "    s = ctx.state",
        '    s["day"] = ctx.session_date()',
    ]
    for key in sorted(keys):
        if key in _DICT_STATE_KEYS:
            value = "{}"
        elif key in counters:
            value = "0"
        else:
            value = "None"
        lines.append('    s["%s"] = %s' % (key, value))
    lines += [
        "",
        "",
        "def _ensure_session(ctx):",
        "    # Correct whether or not ctx.state persists and on_session_start runs.",
        '    if ctx.state.get("day") != ctx.session_date():',
        "        _reset_session(ctx)",
        "",
        "",
        "def on_session_start(ctx):",
        "    _reset_session(ctx)",
    ]
    return "\n".join(lines)


# ===========================================================================
# Parameter normalisation
# ===========================================================================


def normalise_params(raw: dict[str, Any]) -> dict[str, Any]:
    """Return the parameters unchanged (kept for callers of the old API).

    Values are already in their declared catalog ``unit`` (CONTRACT section
    1). Percent parameters are converted exactly once, where they are
    consumed, with :func:`backend.param_catalog.percent_to_fraction`.
    """
    return dict(raw)


def _pct(value: float) -> float:
    """A ``unit == "percent"`` value as a fraction (the one helper: ``v / 100``)."""
    return percent_to_fraction(value)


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


def _model_key(p: dict[str, Any]) -> Optional[str]:
    """Entry-model key of a definition (``None`` for an unknown signal_type)."""
    return resolve_model_key(p.get("signal_type", p.get("SIGNAL_TYPE")))


def _structure(p: dict[str, Any]) -> str:
    """Canonical STRUCTURE; a missing or unknown one is an error, never pcs."""
    raw = p.get("STRUCTURE")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise StrategyDefinitionError(
            "STRUCTURE is required: choose one of %s." % structure_choices()
        )
    key = canonical_structure(raw)
    if key is None:
        raise StrategyDefinitionError(
            "Unknown STRUCTURE %r: choose one of %s." % (raw, structure_choices())
        )
    return key


__all__ = [
    "PLATFORM_ENTRY_WINDOW",
    "MAX_CODE_BYTES",
    "StrategyDefinitionError",
    "generate_strategy_code",
    "slot_labels",
    "calculate_code_hash",
    "get_timestamp",
    "get_signal_description",
    "materialise_defaults",
    "normalise_params",
]
