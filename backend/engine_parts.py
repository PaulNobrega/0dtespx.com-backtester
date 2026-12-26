"""Starlark emission helpers for 0DTE SPX option structures.

Contract notes learned from the platform validator and documentation:

* A builder's leg actions are bare ``"buy"`` / ``"sell"`` literals at the call;
  the platform derives open-vs-close from where the legs go (a builder's list
  opens, an exit order's legs close). Legs built anywhere else (``_natural``)
  must spell the action out (``"buy to close"`` / ``"sell to close"``):
  Validate refuses a bare action there (docs/platform_notes.md 5.4).
* A builder returns ``[legs, ctx.snap_to_tick(price), "credit" | "debit"]`` or
  ``None``. It is pure: it reads quotes only (no ``ctx.state``, no orders, no
  logs), so one builder can back several labels.
* ``ctx.find_strike_by_delta`` takes an absolute delta; ``ctx.option_chain()``
  is a list of option rows (``strike``, ``option_type``, ``mid``, ``delta``) or
  ``None`` when a tick has no chain. Every read is ``None``-guarded.
* Naked shorts are refused, so every short leg is covered by a wing.

Structure geometry lives in :data:`backend.signals.entrymodels.STRUCTURES`.
Wings are placed by :func:`resolve_wing` (generation time) and the emitted
``_wing`` helper (run time); see :data:`WING_PRECEDENCE`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Optional

from .signals.entrymodels import STRUCTURES, StructureSpec
from .signals.schedule import SESSION_FIRST_MIN, SESSION_LAST_MIN, clock_clamp, format_clock, parse_clock_time


class StrategyDefinitionError(ValueError):
    """A definition cannot be turned into code (missing/invalid structure, wing, delta)."""


#: Structures whose builder pays a debit (the risk logic inverts for these).
DEBIT_STRUCTURES = frozenset(k for k, s in STRUCTURES.items() if s.effect == "debit")

#: Wing precedence, documented once and shown in the catalog descriptions.
#: The per-leg ``LONG_<SIDE>_VALUE`` (with ``LONG_<SIDE>_METHOD``, default
#: WIDTH) always wins for its side; otherwise the first parameter set in the
#: structure family's list below supplies the wing, and if none is set the
#: family default applies. ``MAX_SPREAD_WIDTH`` is a cap (only when set): no
#: wing is ever placed further than that from its anchor strike.
WING_PRECEDENCE: dict[str, tuple[str, ...]] = {
    "vertical": ("SPREAD_WIDTH_PCT", "SPREAD_WIDTH", "WING_WIDTH"),
    "condor": ("WING_WIDTH", "SPREAD_WIDTH_PCT", "SPREAD_WIDTH"),
    "fly": ("WING_WIDTH", "SPREAD_WIDTH_PCT", "SPREAD_WIDTH"),
    "strangle": ("STRANGLE_LONG_VALUE", "WING_WIDTH", "SPREAD_WIDTH_PCT", "SPREAD_WIDTH"),
}

#: Family default (the catalog default of the family's primary width).
_FAMILY_DEFAULT = {"vertical": "SPREAD_WIDTH", "condor": "WING_WIDTH", "fly": "WING_WIDTH",
                   "strangle": "STRANGLE_LONG_VALUE"}

#: Every parameter that can size a wing (used to report dead/superseded ones).
WING_PARAMS = ("LONG_PUT_VALUE", "LONG_CALL_VALUE", "SPREAD_WIDTH", "SPREAD_WIDTH_PCT",
               "WING_WIDTH", "STRANGLE_LONG_VALUE")

_WING_METHODS = ("WIDTH", "PREMIUM", "DELTA")

#: Smallest meaningful point width; SPX 0DTE strikes are 5 points apart, a
#: "width" below one point is a premium or delta entered under the wrong method.
MIN_WIDTH_POINTS = 1.0


@dataclass(frozen=True)
class WingSpec:
    """How one wing is placed.

    ``method`` is ``WIDTH`` (``value`` in points), ``WIDTH_PCT`` (``value`` a
    fraction of live spot), ``PREMIUM`` (``value`` the wing's target mid, USD
    per share) or ``DELTA`` (``value`` the wing's target absolute delta).
    ``source`` names the parameter that supplied it (``"default:<NAME>"``
    when the family default applied).
    """

    side: str
    method: str
    value: float
    source: str


def _fnum(value: Any, default: Optional[float] = None) -> Optional[float]:
    if value is None or value == "" or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _catalog_default(name: str) -> Any:
    from .param_catalog import ALL_PARAMS

    return (ALL_PARAMS.get(name) or {}).get("default")


def structure_spec(structure: str) -> StructureSpec:
    try:
        return STRUCTURES[structure]
    except KeyError:
        raise StrategyDefinitionError("Unknown STRUCTURE %r" % (structure,)) from None


def resolve_wing(p: dict[str, Any], structure: str, side: str) -> WingSpec:
    """The wing for ``side`` of ``structure`` under :data:`WING_PRECEDENCE`."""
    spec = structure_spec(structure)
    if side not in spec.wing_sides:
        raise StrategyDefinitionError("%s has no %s wing" % (structure, side))
    s = side.upper()
    leg_value = _fnum(p.get("LONG_%s_VALUE" % s))
    leg_method = str(p.get("LONG_%s_METHOD" % s) or "").strip().upper()
    if leg_value is not None:
        return WingSpec(side, leg_method or "WIDTH", leg_value, "LONG_%s_VALUE" % s)
    if leg_method in ("PREMIUM", "DELTA"):
        raise StrategyDefinitionError(
            "LONG_%s_METHOD=%s needs LONG_%s_VALUE (the target %s)."
            % (s, leg_method, s, "premium in USD" if leg_method == "PREMIUM" else "delta")
        )
    for name in WING_PRECEDENCE[spec.family]:
        value = _fnum(p.get(name))
        if value is None:
            continue
        return _family_wing(p, side, name, value)
    name = _FAMILY_DEFAULT[spec.family]
    if name == "STRANGLE_LONG_VALUE":
        method = str(p.get("STRANGLE_LONG_METHOD") or "WIDTH").strip().upper()
        if method != "WIDTH":
            raise StrategyDefinitionError(
                "STRANGLE_LONG_METHOD=%s needs STRANGLE_LONG_VALUE (the target delta)." % method
            )
    value = _fnum(_catalog_default(name), 5.0)
    spec_out = _family_wing(p, side, name, value)
    return WingSpec(side, spec_out.method, spec_out.value, "default:" + name)


def _family_wing(p: dict[str, Any], side: str, name: str, value: float) -> WingSpec:
    if name == "SPREAD_WIDTH_PCT":
        from .param_catalog import percent_to_fraction

        return WingSpec(side, "WIDTH_PCT", percent_to_fraction(value), name)
    if name == "STRANGLE_LONG_VALUE":
        method = str(p.get("STRANGLE_LONG_METHOD") or "WIDTH").strip().upper()
        return WingSpec(side, method, value, name)
    return WingSpec(side, "WIDTH", value, name)


def wing_cap(p: dict[str, Any]) -> Optional[float]:
    """``MAX_SPREAD_WIDTH`` (points) when the definition sets it, else no cap."""
    return _fnum(p.get("MAX_SPREAD_WIDTH", p.get("MAX_WIDTH")))


def resolve_delta(p: dict[str, Any], side: str) -> float:
    """Absolute delta of the delta-selected ``side`` strike (definition or catalog default)."""
    name = "SHORT_%s_DELTA" % side.upper()
    value = _fnum(p.get(name))
    if value is None:
        value = _fnum(_catalog_default(name), 0.20)
    if not 0.0 < value < 1.0:
        raise StrategyDefinitionError(
            "%s=%r is not a delta fraction: deltas are 0-1 (0.20 = 20-delta)." % (name, p.get(name))
        )
    return value


#: WhisperTrades short-strike delta bounds ("Put / Call Short Strike Min / Max Delta"):
#: side -> (min parameter, max parameter). Absolute deltas as fractions; see
#: :func:`delta_bounds` and the emitted ``_bounded_strike``.
DELTA_BOUNDS = {"put": ("SHORT_PUT_DELTA_MIN", "SHORT_PUT_DELTA_MAX"),
                "call": ("SHORT_CALL_DELTA_MIN", "SHORT_CALL_DELTA_MAX")}

#: WhisperTrades "Center Call / Put Target Delta": the sold body of a fly-family
#: structure at the strike nearest that delta instead of the ATM strike.
CENTER_DELTAS = {"call": "CENTER_CALL_DELTA", "put": "CENTER_PUT_DELTA"}


def _delta_value(p: dict[str, Any], name: str) -> Optional[float]:
    """A delta-fraction parameter when it is set to a value strictly between 0 and 1, else ``None``."""
    raw = p.get(name)
    if not _is_set(raw) or isinstance(raw, bool):
        return None
    value = _fnum(raw)
    if value is None or not math.isfinite(value) or not 0.0 < value < 1.0:
        return None
    return value


def delta_bounds(p: dict[str, Any], side: str) -> tuple[Optional[float], Optional[float]]:
    """``(min, max)`` absolute delta of the ``side`` short strike (``None`` = that bound is open)."""
    lo_name, hi_name = DELTA_BOUNDS[side]
    return _delta_value(p, lo_name), _delta_value(p, hi_name)


def sold_by_delta(structure: str) -> tuple[str, ...]:
    """Sides whose strike ``structure`` sells by delta (where the Min / Max Delta bounds apply).

    Debit spreads and long strangles *buy* their SHORT_<SIDE>_DELTA strike
    (conventions.debit_spreads), and the fly family sells an ATM (or
    centre-delta) body, so neither has a delta-sold short strike.
    """
    spec = structure_spec(structure)
    return spec.delta_sides if spec.effect == "credit" else ()


#: Strike rules besides delta: SHORT_EM_PCT (both sold sides), SHORT_<SIDE>_OTM_PCT.
OTM_PARAMS = {"put": "SHORT_PUT_OTM_PCT", "call": "SHORT_CALL_OTM_PCT"}
EM_RULES = ("STRIKES", "BREAKEVENS")


def strike_rule(p: dict[str, Any], structure: str, side: str) -> str:
    """How ``structure`` places its ``side`` strike: ``"em"``, ``"otm"`` or ``"delta"``.

    A credit structure's sold side (:func:`sold_by_delta`) follows
    SHORT_EM_PCT (the expected move) when set, else SHORT_<SIDE>_OTM_PCT when
    set, else SHORT_<SIDE>_DELTA. Two rules on one side are refused by
    :func:`strike_report`; every other strike is chosen by delta (or is ATM).
    """
    if side in sold_by_delta(structure):
        if _is_set(p.get("SHORT_EM_PCT")):
            return "em"
        if _is_set(p.get(OTM_PARAMS[side])):
            return "otm"
    return "delta"


def em_rule(p: dict[str, Any]) -> str:
    """SHORT_EM_RULE (STRIKES / BREAKEVENS; default STRIKES)."""
    raw = p.get("SHORT_EM_RULE")
    return str(raw).strip().upper() if _is_set(raw) else "STRIKES"


def delta_sold(p: dict[str, Any], structure: str) -> tuple[str, ...]:
    """Sides ``structure`` sells at a SHORT_<SIDE>_DELTA strike (where the delta bounds apply)."""
    return tuple(side for side in sold_by_delta(structure) if strike_rule(p, structure, side) == "delta")


def delta_sides_used(p: dict[str, Any], structure: str) -> tuple[str, ...]:
    """Sides whose strike ``structure`` chooses by SHORT_<SIDE>_DELTA (sold or bought)."""
    return tuple(side for side in structure_spec(structure).delta_sides
                 if strike_rule(p, structure, side) == "delta")


def center_delta(p: dict[str, Any]) -> Optional[tuple[str, float]]:
    """``(side, delta)`` of a fly body chosen by delta (CENTER_CALL_DELTA / CENTER_PUT_DELTA), else ``None``."""
    for side, name in CENTER_DELTAS.items():
        value = _delta_value(p, name)
        if value is not None:
            return side, value
    return None


def _sold_delta(p: dict[str, Any], structure: str, side: str) -> float:
    """Largest absolute delta the ``side`` short strike can be sold at: its Max Delta, else the target."""
    hi = delta_bounds(p, side)[1] if side in delta_sold(p, structure) else None
    return hi if hi is not None else resolve_delta(p, side)


def strike_report(p: dict[str, Any], structures: tuple[str, ...] | list[str]) -> tuple[list[str], list[str]]:
    """``(fatal problems, no-effect warnings)`` of the strike bounds and the fly centre delta.

    Fatal: a bound or centre delta that is not a fraction strictly between 0
    and 1; Min above Max; bounds that do not contain the target
    SHORT_<SIDE>_DELTA (the catalog default 0.20 when the target is unset);
    both centre deltas set (WhisperTrades centres on one). No effect: bounds on
    a side none of ``structures`` sells by delta, a centre delta on a
    structure without a body.
    """
    fatal: list[str] = []
    dead: list[str] = []
    known = [s for s in structures if s in STRUCTURES]
    names = "/".join(known) or "this structure"
    _rule_report(p, known, names, fatal, dead)
    for side in ("put", "call"):
        lo_name, hi_name = DELTA_BOUNDS[side]
        written = [n for n in (lo_name, hi_name) if _is_set(p.get(n))]
        if not written:
            continue
        bad = [n for n in written if _delta_value(p, n) is None]
        for name in bad:
            fatal.append("%s=%r is not a delta fraction: deltas are 0-1 (0.10 = 10-delta)." % (name, p.get(name)))
        if bad:
            continue
        other = [strike_rule(p, s, side) for s in known if side in sold_by_delta(s)]
        if other and all(rule != "delta" for rule in other):
            dead.append("%s %s no effect: the %s strike is placed by %s, not by delta." % (
                ", ".join("%s=%r" % (n, p[n]) for n in written), "has" if len(written) == 1 else "have",
                side, "SHORT_EM_PCT" if other[0] == "em" else OTM_PARAMS[side]))
            continue
        if not any(side in sold_by_delta(s) for s in known):
            dead.append("%s %s no effect: %s sells no %s strike by delta (the Min / Max Delta bounds apply to "
                        "the short strike a credit structure selects with SHORT_%s_DELTA)." % (
                            ", ".join("%s=%r" % (n, p[n]) for n in written), "has" if len(written) == 1 else "have",
                            names, side, side.upper()))
            continue
        lo, hi = delta_bounds(p, side)
        target_name = "SHORT_%s_DELTA" % side.upper()
        try:
            target = resolve_delta(p, side)
        except StrategyDefinitionError:
            continue  # the target itself is reported
        default = "" if _is_set(p.get(target_name)) else " (the catalog default)"
        if lo is not None and hi is not None and lo > hi + 1e-12:
            fatal.append("%s=%g is above %s=%g: no strike can be inside the bounds." % (lo_name, lo, hi_name, hi))
            continue
        if lo is not None and lo > target + 1e-12:
            fatal.append("%s=%g is above the target %s=%g%s: the bounds must contain the target "
                         "(min <= target <= max)." % (lo_name, lo, target_name, target, default))
        if hi is not None and hi < target - 1e-12:
            fatal.append("%s=%g is below the target %s=%g%s: the bounds must contain the target "
                         "(min <= target <= max)." % (hi_name, hi, target_name, target, default))
    written = [n for n in CENTER_DELTAS.values() if _is_set(p.get(n))]
    if written:
        bad = [n for n in written if _delta_value(p, n) is None]
        for name in bad:
            fatal.append("%s=%r is not a delta fraction: deltas are 0-1 (0.51 = 51-delta)." % (name, p.get(name)))
        if len(written) == 2:
            fatal.append("CENTER_CALL_DELTA=%r and CENTER_PUT_DELTA=%r are both set: WhisperTrades centres the "
                         "body on one target delta (call or put); set only one."
                         % (p.get("CENTER_CALL_DELTA"), p.get("CENTER_PUT_DELTA")))
        if not bad and not any(STRUCTURES[s].family == "fly" for s in known):
            dead.append("%s has no effect: %s has no sold body (the centre delta places the body of "
                        "short_butterfly / short_straddle)." % (", ".join("%s=%r" % (n, p[n]) for n in written),
                                                                names))
    return fatal, dead


def _strike_pct(p: dict[str, Any], name: str, hi: float, fatal: list[str], what: str) -> Optional[float]:
    """A strike-distance percent 0..``hi`` (0 is a real distance: the strike nearest spot), else ``None``."""
    raw = p.get(name)
    if not _is_set(raw):
        return None
    value = _fnum(raw)
    if value is None or isinstance(raw, bool) or not math.isfinite(value) or not 0.0 <= value <= hi:
        fatal.append("%s=%r must be %s (empty = by delta)." % (name, raw, what))
        return None
    return value


def _rule_report(p: dict[str, Any], known: list[str], names: str, fatal: list[str], dead: list[str]) -> None:
    """SHORT_EM_PCT / SHORT_EM_RULE / SHORT_<SIDE>_OTM_PCT: values, structures, two rules on one side."""
    em = _strike_pct(p, "SHORT_EM_PCT", 300.0, fatal,
                     "a percent of the expected move from 0 to 300 (100 = at the expected move, 0 = the "
                     "strike nearest spot)")
    raw_rule = p.get("SHORT_EM_RULE")
    if _is_set(raw_rule) and em_rule(p) not in EM_RULES:
        fatal.append("SHORT_EM_RULE=%r must be STRIKES or BREAKEVENS." % (raw_rule,))
    elif _is_set(raw_rule) and not _is_set(p.get("SHORT_EM_PCT")) and em_rule(p) != "STRIKES":
        dead.append("SHORT_EM_RULE=%s has no effect without SHORT_EM_PCT (the short strikes are chosen by "
                    "delta)." % em_rule(p))
    sold = {side for s in known for side in sold_by_delta(s)}
    otm = {side: _strike_pct(p, OTM_PARAMS[side], 10.0, fatal,
                             "a percent of SPX from 0 to 10 (1 = 1% out of the money, 0 = the strike nearest "
                             "spot)")
           for side in ("put", "call")}
    if known and not sold:
        for name in ["SHORT_EM_PCT"] + [OTM_PARAMS[side] for side in ("put", "call")]:
            if _is_set(p.get(name)):
                fatal.append("%s=%r places a sold strike, but %s sells none chosen that way (it is for pcs, ccs, "
                             "ic and short_strangle; a debit spread buys its strike, a fly / straddle sells "
                             "the ATM body)." % (name, p.get(name), names))
        return
    for side in sorted(sold):
        delta_name = "SHORT_%s_DELTA" % side.upper()
        rules = [n for n, on in (("SHORT_EM_PCT", em is not None), (OTM_PARAMS[side], otm[side] is not None),
                                 (delta_name, _is_set(p.get(delta_name)))) if on]
        if len(rules) > 1:
            fatal.append("%s choose the %s strike in two ways: set only one of them." % (
                " and ".join("%s=%r" % (n, p.get(n)) for n in rules), side))


def _anchor_delta(p: dict[str, Any], structure: str, side: str) -> float:
    """Smallest absolute delta of the strike a wing is measured from.

    A delta-selected strike can be as far out of the money as its Min Delta
    (the target when unbounded); a fly body is 0.5 at the money, or the centre
    delta c on its own side and about 1 - c on the other.
    """
    spec = structure_spec(structure)
    if side in spec.delta_sides and strike_rule(p, structure, side) != "delta":
        return 0.5  # an OTM % / expected-move strike: out of the money, its delta known only live
    if side in spec.delta_sides:
        try:
            target = resolve_delta(p, side)
        except StrategyDefinitionError:
            return 0.5
        lo = delta_bounds(p, side)[0] if side in delta_sold(p, structure) else None
        return lo if lo is not None else target
    if spec.family == "fly":
        center = center_delta(p)
        if center is not None:
            return center[1] if center[0] == side else 1.0 - center[1]
    return 0.5


def _anchor_label(p: dict[str, Any], structure: str, side: str) -> str:
    """What :func:`_anchor_delta` measured, for messages."""
    spec = structure_spec(structure)
    if side in spec.delta_sides and strike_rule(p, structure, side) != "delta":
        return "%s strike (out of the money)" % (
            "SHORT_EM_PCT" if strike_rule(p, structure, side) == "em" else OTM_PARAMS[side])
    if side in spec.delta_sides:
        if side in delta_sold(p, structure) and delta_bounds(p, side)[0] is not None:
            return "SHORT_%s_DELTA_MIN strike (the nearest the bounds allow)" % side.upper()
        return "SHORT_%s_DELTA strike" % side.upper()
    center = center_delta(p) if spec.family == "fly" else None
    if center is not None:
        return "%s-delta body (%s, the %s side at about 1 - that)" % (
            center[1], CENTER_DELTAS[center[0]], "put" if center[0] == "call" else "call")
    return "ATM body"


def wing_problems(p: dict[str, Any], structure: str, include_dead: bool = False) -> list[str]:
    """Fatal problems with a structure's wings (empty when sound); see :func:`wing_report`.

    ``include_dead`` appends the no-effect warnings.
    """
    fatal, dead = wing_report(p, structure)
    return fatal + (dead if include_dead else [])


def wing_report(p: dict[str, Any], structure: str) -> tuple[list[str], list[str]]:
    """``(fatal problems, no-effect warnings)`` of a structure's wings.

    Fatal (generation raises, validation rejects):

    * a wing method that needs a value but has none, or an unknown method;
    * a WIDTH below one point (a premium or delta entered as a width);
    * a DELTA wing not strictly below its anchor's delta (it would sit on
      the money side of the anchor) or outside 0-1; a PREMIUM wing <= 0;
    * a WIDTH larger than MAX_SPREAD_WIDTH (no wing could be placed).

    No effect (a warning; the code is the same without it): a wing parameter
    that is set but superseded by a higher-precedence one, by the other
    side's per-leg value, or set on a structure without wings, unless it
    equals the effective width (a sweep over it would be inert).
    """
    spec = STRUCTURES.get(structure)
    if spec is None:
        return [], []
    problems: list[str] = []
    cap = wing_cap(p)
    used: dict[str, list[WingSpec]] = {}
    for side in spec.wing_sides:
        try:
            wing = resolve_wing(p, structure, side)
        except StrategyDefinitionError as exc:
            problems.append(str(exc))
            continue
        src = wing.source.split(":", 1)[-1]
        used.setdefault(src, []).append(wing)
        label = wing.source if not wing.source.startswith("default:") else "the %s default" % src
        if wing.method not in _WING_METHODS + ("WIDTH_PCT",):
            problems.append("%s wing method %r is not one of WIDTH, PREMIUM, DELTA." % (side, wing.method))
        elif wing.method == "WIDTH":
            if wing.value < MIN_WIDTH_POINTS:
                problems.append(
                    "%s=%g is a %g-point %s wing; WIDTH values are SPX points (>= %g, strikes are "
                    "5 points apart). If %g is a premium or a delta, set the method to PREMIUM or DELTA."
                    % (label, wing.value, wing.value, side, MIN_WIDTH_POINTS, wing.value)
                )
            elif cap is not None and wing.value > cap:
                problems.append(
                    "%s=%g exceeds MAX_SPREAD_WIDTH=%g: no %s wing can be placed."
                    % (label, wing.value, cap, side)
                )
        elif wing.method == "WIDTH_PCT":
            if wing.value <= 0:
                problems.append("SPREAD_WIDTH_PCT must be > 0.")
        elif wing.method == "DELTA":
            anchor = _anchor_delta(p, structure, side)
            if not 0.0 < wing.value < 1.0:
                problems.append("%s=%g is not a delta fraction (0-1)." % (label, wing.value))
            elif wing.value >= anchor:
                problems.append(
                    "%s=%g: a DELTA wing must be further out of the money than the %s it protects "
                    "(delta below %g); otherwise it lands on the money side and no %s can be priced."
                    % (label, wing.value, _anchor_label(p, structure, side), anchor, spec.effect)
                )
        elif wing.method == "PREMIUM" and wing.value <= 0:
            problems.append("%s=%g: a PREMIUM wing needs a target mid > 0 (USD)." % (label, wing.value))

    dead: list[str] = []
    effective = {w.value for ws in used.values() for w in ws if w.method == "WIDTH"}
    for name in WING_PARAMS:
        if p.get(name) is None or name in used:
            continue
        if name.startswith("LONG_") and name.split("_")[1].lower() not in spec.wing_sides:
            reason = "%s has no %s wing" % (structure, name.split("_")[1].lower())
        elif not spec.wing_sides:
            reason = "%s has no wings" % structure
        else:
            value = _fnum(p.get(name))
            if name != "SPREAD_WIDTH_PCT" and value is not None and value in effective:
                continue  # same width as the one in force: harmless
            reason = "the wing comes from %s" % ", ".join(sorted(
                {w.source for ws in used.values() for w in ws}))
        dead.append("%s=%r has no effect: %s (see the wing precedence in the catalog)."
                    % (name, p.get(name), reason))
    return problems, dead


# ---------------------------------------------------------------------------
# emission
# ---------------------------------------------------------------------------

#: How ``_wing`` measures a candidate per wing method: the comment wording
#: and the lines computing its signed ``gap`` from ``value``.
_WING_GAPS = {
    "WIDTH": ("WIDTH points", ["gap = dist - value"]),
    "DELTA": ("|delta|", ["if o.delta == None:", "    continue",
                          "gap = (o.delta if o.delta >= 0 else -o.delta) - value"]),
    "PREMIUM": ("PREMIUM mid", ["if o.mid == None:", "    continue", "gap = o.mid - value"]),
}


def wing_helper(methods: Any = tuple(_WING_GAPS)) -> str:
    """The run-time wing finder ``_wing`` for the wing ``methods`` a strategy uses.

    Emitted once per strategy that has wings. It scans the chain (the
    documented idiom) instead of the undocumented find_strike_at. Only the
    gap code of the methods in use is emitted (one method: no dispatch on
    ``method``), which keeps the shared helper small; every method set finds
    the same strike for the wings that use it.
    """
    used = [m for m in _WING_GAPS if m in set(methods)] or ["WIDTH"]
    words = [_WING_GAPS[m][0] for m in used]
    what = ": " + (", ".join(words[:-1]) + " or " + words[-1] if len(words) > 1 else words[0])
    body: list[str] = []
    if len(used) == 1:
        body = _WING_GAPS[used[0]][1]
    else:
        for i, m in enumerate(used):
            head = "else:" if i == len(used) - 1 else '%s method == "%s":' % ("if" if i == 0 else "elif", m)
            body += [head] + ["    " + ln for ln in _WING_GAPS[m][1]]
    gap = "\n".join("        " + ln for ln in body)
    return '''\
def _wing(ctx, side, anchor, method, value, cap):
    # Listed strike beyond `anchor` out of the money (at most `cap` away) nearest
    # `value`%s; a tie goes nearer the anchor.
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
%s
        if gap < 0:
            gap = -gap
        if best == None or ctx.cmp(gap, best_gap) < 0 or (ctx.cmp(gap, best_gap) == 0 and dist < best_dist):
            best = o.strike
            best_gap = gap
            best_dist = dist
    return best
''' % (what, gap)


#: The wing finder with every method (kept for callers of the previous module surface).
WING_HELPER = wing_helper()


def wing_methods(p: dict[str, Any], structure: str) -> set[str]:
    """The ``_wing`` methods ``structure``'s wings call (``WIDTH_PCT`` measures in WIDTH points).

    A BREAKEVENS side's wing comes from ``_rungs`` instead (:func:`breakeven_methods`).
    """
    out = set()
    for side in scan_wing_sides(p, structure):
        method = resolve_wing(p, structure, side).method
        out.add("WIDTH" if method == "WIDTH_PCT" else method)
    return out


#: Run-time strike finder for SHORT_<SIDE>_DELTA_MIN / _MAX (WhisperTrades
#: "Short Strike Min / Max Delta"), emitted once when a builder uses it.
BOUNDED_STRIKE_HELPER = '''\
def _bounded_strike(ctx, side, target, lo, hi):
    # The strike nearest `target` |delta| with |delta| in [lo, hi] (tie: the smaller), else None
    k = ctx.find_strike_by_delta(side, target)
    o = ctx.option(k, side) if k != None else None
    if o != None and o.delta != None:
        d = o.delta if o.delta >= 0 else -o.delta
        if ctx.cmp(d, lo) >= 0 and ctx.cmp(d, hi) <= 0:
            return k
    chain = ctx.option_chain()
    if chain == None:
        return None
    best, bg, bd = None, 0.0, 0.0
    for o in chain:
        if o == None or o.option_type != side or o.strike == None or o.delta == None:
            continue
        d = o.delta if o.delta >= 0 else -o.delta
        g = d - target if d >= target else target - d
        if ctx.cmp(d, lo) >= 0 and ctx.cmp(d, hi) <= 0 and (
                best == None or ctx.cmp(g, bg) < 0 or (ctx.cmp(g, bg) == 0 and d < bd)):
            best, bg, bd = o.strike, g, d
    return best
'''


def uses_bounded_strike(p: dict[str, Any], structure: str) -> bool:
    """Whether ``build_<structure>`` calls ``_bounded_strike`` (a delta-sold side has a Min / Max Delta)."""
    return any(any(b is not None for b in delta_bounds(p, side)) for side in delta_sold(p, structure))


def _strike_by_delta(p: dict[str, Any], structure: str, side: str) -> str:
    """Expression selecting the ``side`` strike by SHORT_<SIDE>_DELTA (bounded when the structure sells it)."""
    target = "SHORT_%s_DELTA" % side.upper()
    lo, hi = delta_bounds(p, side) if side in delta_sold(p, structure) else (None, None)
    if lo is None and hi is None:
        return 'ctx.find_strike_by_delta("%s", %s)' % (side, target)
    lo_name, hi_name = DELTA_BOUNDS[side]
    return '_bounded_strike(ctx, "%s", %s, %s, %s)' % (
        side, target, lo_name if lo is not None else "0.0", hi_name if hi is not None else "1.0")


def wing_constants(p: dict[str, Any], structure: str) -> dict[str, float]:
    """``{name: value}`` (catalog units) of the module constants ``structure``'s wings read.

    Each wing reads the parameter that supplies it under :data:`WING_PRECEDENCE`
    (a family default under its own name, e.g. ``WING_WIDTH``), and the cap
    ``MAX_SPREAD_WIDTH`` when set. SPREAD_WIDTH_PCT stays a percent of spot.
    """
    spec = structure_spec(structure)
    out: dict[str, float] = {}
    for side in spec.wing_sides:
        wing = resolve_wing(p, structure, side)
        name = wing.source.split(":", 1)[-1]
        value = _fnum(p.get(name))
        if value is None:
            value = round(wing.value * 100.0, 10) if wing.method == "WIDTH_PCT" else wing.value
        out[name] = value
    cap = wing_cap(p)
    if cap is not None and spec.wing_sides:
        out["MAX_SPREAD_WIDTH"] = cap
    return out


def _wing_args(p: dict[str, Any], structure: str, side: str) -> str:
    """``"<method>", <value>, <cap>`` of the ``side`` wing, reading its module constants (see :func:`wing_constants`)."""
    wing = resolve_wing(p, structure, side)
    name = wing.source.split(":", 1)[-1]
    cap = "None" if wing_cap(p) is None else "MAX_SPREAD_WIDTH"
    if wing.method == "WIDTH_PCT":
        method, value = "WIDTH", "spx * %s / 100.0" % name
    elif wing.method in _WING_METHODS:
        method, value = wing.method, name
    else:
        raise StrategyDefinitionError("%s wing method %r is not WIDTH, PREMIUM or DELTA" % (side, wing.method))
    return '"%s", %s, %s' % (method, value, cap)


def _wing_call(p: dict[str, Any], structure: str, side: str, anchor_var: str) -> str:
    """``_wing(...)`` reading the wing's module constant (see :func:`wing_constants`)."""
    return '_wing(ctx, "%s", %s, %s)' % (side, anchor_var, _wing_args(p, structure, side))


#: ``_near``: the listed strike nearest a price, found by scanning the chain (the
#: documented idiom, as ``_wing`` does). The OTM % and SHORT_EM_RULE STRIKES strikes use
#: it instead of ``ctx.find_strike_by_offset``, whose rounding for an offset that does
#: not land on a listed strike is not documented. One scan per strike placed.
NEAR_HELPER = '''\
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
'''

# ---------------------------------------------------------------------------
# SHORT_EM_RULE BREAKEVENS: the search, linear in the chain
# ---------------------------------------------------------------------------
#
# The platform runs each callback under a step budget (starlark-go counts one step per
# bytecode instruction), and its Validate refused the first form of this search ("strategy
# step budget exceeded"): it scanned the whole chain for the wing of every candidate short
# (and twice more per side for the nearest strikes), so its work grew as candidates x chain
# rows. The search now reads the chain once per side: ``_side`` sorts that side's rows by
# strike, and every lookup runs on them -- a bisection for the strike nearest a price
# (``_nearest``), the candidates as a run of indices moving out of the money (``_ladder``),
# and their wings from one window that moves out with them (``_rungs``): each row beyond the
# first candidate enters it once (out to the cap, the far end uncapped, or, WIDTH, just past
# the width) and leaves it once, so the cost is the rows it passes, not candidates x rows
# (or candidates x the cap, or the width). A DELTA / PREMIUM wing is the window's least gap
# (a sliding-window minimum); a WIDTH wing, the row at or past the width or the one before
# it (a pointer that also only moves out). The put x call pair scoring of a two-sided search
# then scores only the pairs that can still be picked (``PAIR_WINDOW``), so it too is linear
# in the candidates, not their square.
# Every pick is the one the scans made (the same comparisons, the same ties: nearest a
# price, further OTM; wing, nearer the anchor) on a chain whose distinct strikes are more
# than 2e-9 apart (listed strikes are whole or half points) and whose DELTA / PREMIUM wing
# gaps (|delta| or mid, minus the target) are, row to row, equal or more than 1e-9 apart:
# ``ctx.cmp``'s 1e-9 tolerance is not transitive, and the scans compared rows in chain
# order where the window compares them by distance. Listed quotes meet both (mids move in
# 0.05 steps; the deltas of neighbouring listed strikes differ by far more than 1e-9). The
# pair scoring keeps the full loop's pick on any chain while that tolerance times the number
# of put x call pairs stays below 0.01 (``PAIR_WINDOW``).

#: Rows of one side sorted by strike, and the lookups on them (``_ladder``: the BREAKEVENS
#: candidates as indices into the rows, the money first).
SIDE_HELPER = '''\
def _strike(o):
    return o.strike


def _side(ctx, side):
    # `side` rows sorted by strike (stable).
    chain = ctx.option_chain()
    if chain == None:
        return []
    return sorted([o for o in chain if o != None and o.option_type == side and o.strike != None], key=_strike)


def _at(rows, x, after):
    # First index with strike >= x (> x if `after`): a bisection.
    lo = 0
    hi = len(rows)
    for _ in range(64):
        if lo >= hi:
            break
        m = (lo + hi) // 2
        k = rows[m].strike
        if k < x or (after and k == x):
            lo = m + 1
        else:
            hi = m
    return lo


def _nearest(ctx, rows, side, x):
    # Strike nearest x (tie: further OTM); None outside the rows.
    i = _at(rows, x, False)
    if i == len(rows) or (i == 0 and rows[0].strike != x):
        return None
    hi = rows[i].strike
    lo = hi if hi == x else rows[i - 1].strike
    c = ctx.cmp(x - lo, hi - x)
    return lo if c < 0 or (c == 0 and side == "put") else hi


def _ladder(ctx, rows, side, spx, e):
    # Indices from the money to two past the strike nearest spx -/+ e (or the end).
    a = _nearest(ctx, rows, side, spx)
    if a == None:
        return []
    put = side == "put"
    t = _nearest(ctx, rows, side, spx - e if put else spx + e)
    out = []
    more = -1
    for j in (range(_at(rows, a, True) - 1, -1, -1) if put else range(_at(rows, a, False), len(rows))):
        out.append(j)
        if rows[j].strike == t:
            more = 0
        elif more >= 0:
            more += 1
        if more == 2:
            break
    return out
'''


def _gap_lines(methods: list[str], table: dict[str, list[str]], indent: str) -> str:
    """The gap code of ``methods`` from ``table`` (one method: no dispatch on ``method``)."""
    body: list[str] = []
    if len(methods) == 1:
        body = table[methods[0]]
    else:
        for i, m in enumerate(methods):
            head = "else:" if i == len(methods) - 1 else '%s method == "%s":' % ("if" if i == 0 else "elif", m)
            body += [head] + ["    " + ln for ln in table[m]]
    return "\n".join(indent + ln for ln in body)


def rungs_helper(methods: Any) -> str:
    """``_rungs``: one side's BREAKEVENS candidates ``[strike, credit, wing]``, the money first.

    The wing of each ``_ladder`` short is the ``_wing`` pick for it, from one window over the
    side's rows. The shorts move out one row at a time, so the rows a short's wing may use
    (beyond it, at most ``cap`` away) form a window whose two ends only move out: each row
    enters once at the far end (``n``: the next one) and leaves once at the near end when the
    short is no longer below it (``ctx.cmp`` of the distance, as ``_wing``); ``q[h:]`` holds
    the window's rows near to far.

    * DELTA / PREMIUM (the row's own gap): a sliding-window minimum. A row entering first
      drops the rows at the back whose gap is greater (``ctx.cmp``), as it beats them for
      every later short too, so the gaps rise from the front and the front is the least, the
      nearest of equal ones (``_wing``'s tie). A row without the quote the method reads never
      enters (``_wing`` skips it). Rows enter out to the cap (uncapped: the far end).
    * WIDTH (the gap is the distance's): rows enter up to the first one at or past the width
      (``m``; it only moves out, as every distance falls when the short moves out). Inside the
      width the gaps fall row by row and past it they rise, so ``_wing``'s pick is that row
      or the one before it, the nearer on a tie (``ctx.cmp``) -- what a walk from the front
      would keep, for distinct strikes more than 2e-9 apart.

    Linear in the rows the window passes (the run plus the cap, or the width), not candidates x
    the cap or the width. Only the code of ``methods`` is emitted (one method family: no
    dispatch on ``method``).
    """
    methods = set(methods) or {"WIDTH"}
    banded = [m for m in ("DELTA", "PREMIUM") if m in methods]
    width = "WIDTH" in methods
    enter_width = ["q.append([o.strike])", "if dist >= value and ctx.cmp(dist, 0.0) > 0:", "    break"]
    enter_band = (_gap_lines(banded, {m: g[1] for m, g in _WING_GAPS.items()}, "").split("\n") + [
        "if gap < 0:", "    gap = -gap",
        "for _ in range(len(q) - h):", "    if ctx.cmp(q[-1][1], gap) <= 0:", "        break", "    q.pop()",
        "q.append([o.strike, gap])"]) if banded else []
    if width and banded:
        enter = ['if method == "WIDTH":'] + ["    " + ln for ln in enter_width] + ["    continue"] + enter_band
    else:
        enter = enter_width if width else enter_band
    # WIDTH: m, the first window row at or past the width, only moves out (the distances fall as
    # the short moves out); the pick is it or the row before it (the nearer on a tie)
    pick_width = ["if m < h:", "    m = h", "for _ in range(len(q) - m):",
                 "    if (k - q[m][0] if put else q[m][0] - k) >= value:", "        break", "    m += 1",
                 "w = q[m][0] if m < len(q) else None",
                 "if m > h and (w == None or ctx.cmp((k - w if put else w - k) - value, "
                 "value - (k - q[m - 1][0] if put else q[m - 1][0] - k)) >= 0):",
                 "    w = q[m - 1][0]"]
    if width and banded:
        pick = ['if method == "WIDTH":'] + ["    " + ln for ln in pick_width] + [
            "else:", "    w = q[h][0] if h < len(q) else None"]
    elif width:
        pick = pick_width
    else:
        pick = ["w = q[h][0] if h < len(q) else None"]
    return """\
def _rungs(ctx, side, spx, e, method, value, cap):
    # [strike, credit, wing] per _ladder strike priced with its wing (live mids).
    if value == None:
        return []
    rows = _side(ctx, side)
    put = side == "put"
    d = -1 if put else 1
    q = []
    h = 0
%s    n = len(rows) if put else -1
    out = []
    for j in _ladder(ctx, rows, side, spx, e):
        k = rows[j].strike
        if (n - j) * d <= 0:
            n = j + d
        for i in range(n, -1 if put else len(rows), d):
            o = rows[i]
            dist = k - o.strike if put else o.strike - k
            if cap != None and ctx.cmp(dist, cap) > 0:
                break
            n = i + d
%s
        for _ in range(len(q) - h):
            if ctx.cmp(k - q[h][0] if put else q[h][0] - k, 0.0) > 0:
                break
            h += 1
%s
        o = ctx.option(k, side)
        p = ctx.option(w, side) if w != None else None
        if o != None and o.mid != None and p != None and p.mid != None:
            out.append([k, o.mid - p.mid, w])
    return out
""" % ("    m = 0\n" if width else "", "\n".join("            " + ln for ln in enter),
       "\n".join("        " + ln for ln in pick))


def uses_near(p: dict[str, Any], structure: str) -> bool:
    """Whether ``build_<structure>`` places a short strike by OTM % or SHORT_EM_RULE STRIKES (it calls ``_near``)."""
    return any(strike_rule(p, structure, side) == "otm"
               or (strike_rule(p, structure, side) == "em" and em_rule(p) != "BREAKEVENS")
               for side in structure_spec(structure).delta_sides)


def breakeven_sides(p: dict[str, Any], structure: str) -> tuple[str, ...]:
    """The sides ``build_<structure>`` places by SHORT_EM_RULE BREAKEVENS (their wings come from ``_rungs``)."""
    if em_rule(p) != "BREAKEVENS":
        return ()
    return tuple(side for side in structure_spec(structure).delta_sides if strike_rule(p, structure, side) == "em")


def uses_breakevens(p: dict[str, Any], structure: str) -> bool:
    """Whether ``build_<structure>`` runs the SHORT_EM_RULE BREAKEVENS search (it calls ``_rungs``)."""
    return bool(breakeven_sides(p, structure))


def scan_wing_sides(p: dict[str, Any], structure: str) -> tuple[str, ...]:
    """The wing sides ``build_<structure>`` places with ``_wing`` (every one but the BREAKEVENS sides)."""
    skip = breakeven_sides(p, structure)
    return tuple(side for side in structure_spec(structure).wing_sides if side not in skip)


def breakeven_methods(p: dict[str, Any], structure: str) -> set[str]:
    """The wing methods of the BREAKEVENS sides (``WIDTH_PCT`` measures in WIDTH points)."""
    out = set()
    for side in breakeven_sides(p, structure):
        method = resolve_wing(p, structure, side).method
        out.add("WIDTH" if method == "WIDTH_PCT" else method)
    return out


def breakeven_helpers(methods: Any) -> list[str]:
    """The helpers of the BREAKEVENS search for the wing ``methods`` of its sides."""
    return [SIDE_HELPER, rungs_helper(methods)]


#: The put x call pair scoring of a two-sided BREAKEVENS search, without scoring every pair. With
#: x = spx - put - e, y = call - spx - e and c the summed credit, a pair scores
#: g = |x + c| + |y + c| = max(|x - y|, |u + v|), u = x + 2 x put credit, v = y + 2 x call credit,
#: so its g is at least t when |x - y| >= t or |u + v| >= t. The calls' y rise from the money
#: (``_rungs`` lists them by strike), and so does ``lo``, the running max of their v. Each put
#: scores only the calls from ``s``, the first whose y and lo pass the lower bounds (y > x - t,
#: lo > -u - t; a pointer that moves either way as the puts move out), up to the first whose y
#: reaches x + t; every call outside that run scores at least t. Those it scores, it scores in
#: the same order with the same arithmetic as the full put x call loop. ``t`` is the lesser of
#: two bounds, and dropping the pairs that score at least either one keeps the full loop's pick:
#: * best + 1e-6: such a pair scores above ``best`` (1e-6 is far above the float error of these
#:   sums), so ``ctx.cmp(g, best) < 0`` is false at its turn, whatever ``ctx.cmp``'s tolerance;
#: * 0.01 above the score of the farthest put and call (``1e300`` when that pair is not a valid
#:   one), so at least 0.01 above the least score m: in the full loop such a pair can change
#:   ``best`` only while ``best`` is above that bound, and the two loops' bests then stay above
#:   m + 0.01 - k x the tolerance (k: the pairs scored since) until the first pair scoring m
#:   beats both; from it on the two loops run alike. So the pick is the same when the tolerance
#:   times the number of pairs is below 0.01 (the harness's ``ctx.cmp``: 1e-9). This bound spares
#:   the puts far from their target, which the full loop scores against every call they beat.
#: On a priced chain the run is empty or a few calls per put, so the scoring is linear in the
#: candidates instead of their square. It takes about 1 KB of code a builder more than the loop that
#: scored every pair (which no code carries any more): code it pushes over the code size limit comes in
#: compact form (``starlark_gen.compact_code``), which always has room for it where that loop had room.
PAIR_WINDOW = [
    "# a put scores only the calls with y > xt, lo > ut and y < x + t: the others score t or more",
    "y = [r[0] - spx - e for r in cc]",
    "lo = [y[j] + 2 * cc[j][1] for j in range(len(cc))]",
    "for j in range(1, len(lo)):",
    "    if lo[j] < lo[j - 1]:",
    "        lo[j] = lo[j - 1]",
    "t = 1e300",
    "if cp and cc and cp[-1][0] <= cc[-1][0]:",
    "    c = cp[-1][1] + cc[-1][1]",
    "    dp = spx - cp[-1][0] + c - e",
    "    dc = cc[-1][0] - spx + c - e",
    "    t = (dp if dp > 0 else -dp) + (dc if dc > 0 else -dc) + 0.01",
    "s = 0",
    "for a in cp:",
    "    z = spx - a[0]",
    "    x = z - e",
    "    xt = x - t",
    "    ut = -x - 2 * a[1] - t",
    "    for _ in cc:",
    "        if s == len(cc) or (y[s] > xt and lo[s] > ut):",
    "            break",
    "        s += 1",
    "    for _ in cc:",
    "        if s == 0 or y[s - 1] <= xt or lo[s - 1] <= ut:",
    "            break",
    "        s -= 1",
    "    for j in range(s, len(cc)):",
    "        if y[j] >= x + t:",
    "            break",
    "        b = cc[j]",
    "        if a[0] > b[0]:",
    "            continue",
    "        c = a[1] + b[1]",
]

#: A line only the code with :data:`PAIR_WINDOW` carries.
PAIR_WINDOW_MARK = PAIR_WINDOW[2]


def _breakeven_search(p: dict[str, Any], structure: str, sides: list[str]) -> list[str]:
    """Builder lines choosing the ``sides`` short strikes (and their wings) by SHORT_EM_RULE BREAKEVENS.

    Each side on its own, every listed short strike from the money (the strike
    nearest spot) out to two listed strikes beyond its target (the strike nearest
    spot -/+ ``e``; ``_ladder`` reads the sorted chain rows, so no strike spacing is
    assumed) is priced with its wing at the live mids (``_rungs``). Then every put / call
    pair (the put strike at or below the call strike) is scored by the summed
    distance of its breakevens (put strike - total credit, call strike + total
    credit) from their targets spot -/+ ``e``, and the least is kept: the
    breakevens *nearest* the expected move, on either side of it (the decided
    reading of "strikes placed at expected move (breakevens)"; not "at or
    beyond"). On a tie the first pair from the money wins. A one-sided spread
    scores its one breakeven. The pairs are scored in plain arithmetic over
    the priced lists (no further quote reads); each kept short brings the wing it
    was priced with. Only the pairs that can beat the best so far are scored
    (:data:`PAIR_WINDOW`: the same pick, linear in the candidates on a priced chain).
    """
    if len(sides) == 2:
        lines = ["# SHORT_EM_RULE BREAKEVENS: the _rungs pair whose breakevens (put - / call + total credit) "
                 "are nearest spx -/+ e"]
    else:
        sign = "-" if sides[0] == "put" else "+"
        lines = ["# SHORT_EM_RULE BREAKEVENS: the _rungs short whose breakeven (strike %s credit) is nearest "
                 "spx %s e" % (sign, sign)]
    lists = {"put": "cp", "call": "cc"}
    for side in sides:
        lines.append('%s = _rungs(ctx, "%s", spx, e, %s)' % (lists[side], side, _wing_args(p, structure, side)))
    # long_<side> is set with short_<side> and read only once that is set
    lines += ["short_%s = None" % side for side in sides] + ["best = None"]
    gap = {"put": "spx - a[0] + c - e", "call": "b[0] - spx + c - e"}
    if len(sides) == 2:
        lines += PAIR_WINDOW
        pad = "        "
        terms = ["dp", "dc"]
        # z = spx - a[0]: dp is the same float as the put's gap above
        lines += [pad + "dp = z + c - e", pad + "dc = " + gap["call"]]
        picks = ["if g + 1e-6 < t:", "    t = g + 1e-6", "short_put = a[0]", "long_put = a[2]", "short_call = b[0]",
                 "long_call = b[2]"]
    else:
        side = sides[0]
        var = "a" if side == "put" else "b"
        lines += ["for %s in %s:" % (var, lists[side])]
        pad = "    "
        terms = ["dp" if side == "put" else "dc"]
        lines += [pad + "%s = %s" % (terms[0], gap[side].replace(" c ", " %s[1] " % var))]
        picks = ["short_%s = %s[0]" % (side, var), "long_%s = %s[2]" % (side, var)]
    lines.append(pad + "g = " + " + ".join("(%s if %s > 0 else -%s)" % (t, t, t) for t in terms))
    lines += [pad + "if best == None or ctx.cmp(g, best) < 0:", pad + "    best = g"]
    lines += [pad + "    " + pick for pick in picks]
    lines += ["if %s:" % " or ".join("short_%s == None" % s for s in sides), "    return None"]
    return lines


def emit_builder(structure: str, p: dict[str, Any], qty: int, with_helpers: bool = True,
                 premium_min: Optional[float] = None, premium_max: Optional[float] = None) -> str:
    """Emit ``build_<structure>(ctx)`` (plus the ``_wing`` helper when used).

    Leg geometry per :data:`STRUCTURES`: credit structures sell the
    delta-selected (or ATM / CENTER_<SIDE>_DELTA) strikes and buy wings beyond
    them; debit spreads buy the delta-selected strike and sell a wing further
    out of the money; long straddles/strangles buy both sides. Wings are
    measured from the strike they protect, never from spot. The builder
    returns ``None`` (no order) whenever a quote is missing, no strike is
    inside SHORT_<SIDE>_DELTA_MIN / _MAX, the priced credit/debit is not
    positive after tick snapping, or it is outside PREMIUM_MIN / PREMIUM_MAX
    (USD per share, compared with the snapped price actually sent).
    ``with_helpers=False`` leaves out the ``_wing`` and ``_bounded_strike``
    helpers (a strategy with several builders emits them once).

    The builder reads the module constants SHORT_<SIDE>_DELTA, the delta
    bounds, CENTER_<SIDE>_DELTA, the wing values and cap (:func:`wing_constants`),
    POSITION_SIZE (``qty``) and PREMIUM_MIN / PREMIUM_MAX (set when
    ``premium_min`` / ``premium_max`` is not ``None``), so the script header
    must define them (see starlark_gen).
    """
    spec = structure_spec(structure)
    lines = ["def build_%s(ctx):" % structure]

    def add(text: str = "") -> None:
        lines.append("    " + text if text else "")

    add("spx = ctx.spx()")
    add("if spx == None:")
    add("    return None")

    # legs: (option var, strike var, side, action)
    legs: list[tuple[str, str, str, str]] = []
    if spec.family == "long" and not spec.delta_sides:  # long straddle
        add("body = ctx.atm_strike()")
        add("if body == None:")
        add("    return None")
        legs = [("lc", "body", "call", "buy"), ("lp", "body", "put", "buy")]
    elif spec.family == "long":  # long strangle
        for side in ("put", "call"):
            var = "long_%s" % side
            add("%s = %s" % (var, _strike_by_delta(p, structure, side)))
            add("if %s == None:" % var)
            add("    return None")
        add("if long_put > long_call:")
        add("    return None")
        legs = [("lp", "long_put", "put", "buy"), ("lc", "long_call", "call", "buy")]
    elif spec.family == "fly":  # ATM (or centre-delta) body sold, wings bought
        center = center_delta(p)
        if center is None:
            add("body = ctx.atm_strike()")
        else:
            add('body = ctx.find_strike_by_delta("%s", %s)  # put and call sold at this strike'
                % (center[0], CENTER_DELTAS[center[0]]))
        add("if body == None:")
        add("    return None")
        add("wing_put = %s" % _wing_call(p, structure, "put", "body"))
        add("wing_call = %s" % _wing_call(p, structure, "call", "body"))
        add("if wing_put == None or wing_call == None:")
        add("    return None")
        legs = [("bp", "body", "put", "sell"), ("bc", "body", "call", "sell"),
                ("wp", "wing_put", "put", "buy"), ("wc", "wing_call", "call", "buy")]
    elif spec.effect == "debit":  # debit vertical: buy the delta strike, sell the wing beyond
        side = spec.delta_sides[0]
        add("long_%s = %s" % (side, _strike_by_delta(p, structure, side)))
        add("if long_%s == None:" % side)
        add("    return None")
        add("short_%s = %s" % (side, _wing_call(p, structure, side, "long_%s" % side)))
        add("if short_%s == None:" % side)
        add("    return None")
        legs = [("lo", "long_%s" % side, side, "buy"), ("so", "short_%s" % side, side, "sell")]
    else:  # credit verticals, condor, strangle: sell the delta (OTM % / EM) strikes, buy wings beyond
        rules = {side: strike_rule(p, structure, side) for side in spec.delta_sides}
        if "em" in rules.values():
            add("em = ctx.expected_move()")
            add("if em == None or ctx.cmp(em, 0.0) <= 0:")
            add("    return None")
            add("e = em * SHORT_EM_PCT / 100.0  # the expected-move distance")
        if "em" in rules.values() and em_rule(p) == "BREAKEVENS":
            for line in _breakeven_search(p, structure, [s for s in spec.delta_sides if rules[s] == "em"]):
                add(line)
        for side in spec.delta_sides:
            if rules[side] == "em" and em_rule(p) == "BREAKEVENS":
                continue
            sign = "-" if side == "put" else "+"
            if rules[side] == "em":
                expr = '_near(ctx, "%s", spx %s e)' % (side, sign)
            elif rules[side] == "otm":
                expr = '_near(ctx, "%s", spx %s spx * %s / 100.0)' % (side, sign, OTM_PARAMS[side])
            else:
                expr = _strike_by_delta(p, structure, side)
            add("short_%s = %s" % (side, expr))
            add("if short_%s == None:" % side)
            add("    return None")
        if len(spec.delta_sides) == 2:
            add("if short_put > short_call:")
            add("    return None")
        for side in scan_wing_sides(p, structure):  # a BREAKEVENS short brings its wing from _rungs
            add("long_%s = %s" % (side, _wing_call(p, structure, side, "short_%s" % side)))
            add("if long_%s == None:" % side)
            add("    return None")
        for side in spec.delta_sides:
            legs.append(("s" + side[0], "short_%s" % side, side, "sell"))
            legs.append(("l" + side[0], "long_%s" % side, side, "buy"))

    for var, strike, side, _ in legs:
        add('%s = ctx.option(%s, "%s")' % (var, strike, side))
    add("if %s:" % " or ".join("%s == None or %s.mid == None" % (v, v) for v, _, _, _ in legs))
    add("    return None")
    sells = [v + ".mid" for v, _, _, a in legs if a == "sell"]
    buys = [v + ".mid" for v, _, _, a in legs if a == "buy"]
    price = spec.effect

    def total(terms: list[str]) -> str:
        return terms[0] if len(terms) == 1 else "(%s)" % " + ".join(terms)

    if price == "credit":
        expr = "%s - %s" % (total(sells), total(buys))
    elif sells:
        expr = "%s - %s" % (total(buys), total(sells))
    else:
        expr = " + ".join(buys)
    add("%s = %s" % (price, expr))
    add("if ctx.cmp(%s, 0.0) <= 0 or ctx.cmp(ctx.snap_to_tick(%s), 0.0) <= 0:" % (price, price))
    add("    return None")
    if premium_min is not None:
        add("if ctx.cmp(ctx.snap_to_tick(%s), PREMIUM_MIN) < 0:" % price)
        add("    return None")
    if premium_max is not None:
        add("if ctx.cmp(ctx.snap_to_tick(%s), PREMIUM_MAX) > 0:" % price)
        add("    return None")
    add("")
    add("return [[%s], ctx.snap_to_tick(%s), \"%s\"]" % (
        ", ".join('ctx.leg(%s, "%s", POSITION_SIZE)' % (v, a) for v, _, _, a in legs), price, price))
    lines.append("")
    builder = "\n".join(lines)
    if not with_helpers:
        return builder
    helpers = []
    if scan_wing_sides(p, structure):
        helpers.append(wing_helper(wing_methods(p, structure)))
    if uses_bounded_strike(p, structure):
        helpers.append(BOUNDED_STRIKE_HELPER)
    if uses_near(p, structure):
        helpers.append(NEAR_HELPER)
    if uses_breakevens(p, structure):
        helpers += breakeven_helpers(breakeven_methods(p, structure))
    return "\n\n".join(helpers + [builder])


# ---------------------------------------------------------------------------
# Exits (CONTRACT sections 3-4, WhisperTrades exit settings)
# ---------------------------------------------------------------------------
#
# Profit is measured as a fraction of the entry premium P (the recorded entry
# fill, positive for credits and debits alike), on the position's NATURAL
# cost to close (``_natural``): each short leg bought back at its ask, each
# long leg sold at its bid, with the signs and quantities of ctx.net_mid (a
# missing ask or bid, or one better than the mid, counts as the leg's mid):
#
# * credit book: cost = the natural cost to close (per share),
#   fraction = (P - cost) / P;
# * debit book: value = -cost (a long book's value is the negation of its
#   cost to close: the longs' bids less the shorts' asks),
#   fraction = (value - P) / P.
#
# So PROFIT_TARGET_PCT=50 means fraction >= 0.5 (a credit closed at P * 0.5,
# a debit sold at P * 1.5) and STOP_LOSS_PCT=200 means fraction <= -2.0 (a
# credit bought back at P * 3), at the prices the close would trade at. Every
# exit below uses that one fraction; on a tick a leg has no mid (or no quote)
# the position cannot be priced: the price-based exits wait, the time, delta
# and ITM exits still run.
#
# Orders: every exit, the profit target included, is monitored on each tick
# and nothing rests before an exit is decided. (A profit target used to rest
# as a limit at its price from the first tick after the fill: the live
# platform filled that order at once, at the market, so every such trade was
# a round trip at the spread; docs/platform_notes.md 5.7.) When an exit
# trips, the close is one limit (ctx.take_profit_order) for every leg held
# at the natural price rounded against us onto the tick grid (a credit
# book's cost up, a debit book's value down), so it is marketable when it is
# placed; without such a price (unpriceable, a credit cost not above $0, a
# debit value below $0.05) it is ctx.close_trade. CLOSE_SHORT_ONLY replaces
# that close with one limit that buys back all short legs at their natural
# price (the sum of their asks), rounded up, and SELL_ABANDONED_LONG offers
# the leftover wings only once their bids add up to the $0.05 minimum, so
# every close order the code places is marketable when it is placed, as far
# as the quotes allow. (The entry orders are limits at the net mid and may
# rest.)
# ``ctx.state["exiting"][label]`` = [second requested, reason, limit placed]
# latches an exit so it is requested once. The platform has no cancel and no
# replace, so the limit is never re-priced: if the position is still open
# EXIT_RETRY_S seconds later, or the limit comes back unfilled sooner
# (on_order_filled with another status: ``_note_unfilled`` brings the retry
# forward to the next tick), the position is handed to
# ctx.close_trade(trade, reason + "_escalated") (logged exit_escalated; it
# cancels the resting limit), and a ctx.close_trade still open EXIT_RETRY_S
# later is requested again (logged exit_retry). The session's last
# ESCALATE_BEFORE_CLOSE_S bounds it as under CLOSE_SHORT_ONLY: a limit still
# open at 15:59:00 (12:59:00 on a half-day) is escalated then, and an exit
# that trips from 15:59:00 on gets no limit (no time is left for it to fill
# or be escalated before the bell) but ctx.close_trade(trade, reason) at once.
#
# CLOSE_SHORT_ONLY. The platform has no replace and no cancel, so a buy-back
# that the market runs away from would rest at a stale price, and while an
# exit is latched nothing else closes the position. The latch is
# [second placed, reason, placed, deadline] and these rules bound it:
#
# * first action: the shorts-only buy-back at the ask (the wings stay). It is
#   tried again on the next tick while it cannot be priced (placed None), and
#   placed again at the then-current ask (logged exit_retry) when it ended
#   unfilled and nothing of it still works, at most once per EXIT_RETRY_S (an
#   unfilled callback brings that forward);
# * a get-me-out -- every loss exit: STOP_LOSS_PCT, the graduated_sl step,
#   SHORT_DELTA_STOP, ITM_STOP_PCT, the trailing_stop trail, TIME_STOP_MINUTES
#   and EXIT_TIME -- gets a deadline EXIT_ESCALATE_S after it is first requested (re-placed
#   buy-backs do not move it), and none later than ESCALATE_BEFORE_CLOSE_S
#   before the session close (ctx.session_close(): 15:59:00, 12:59:00 on a
#   half-day; see ESCALATE_BEFORE_CLOSE_S for its fallback), so the
#   bound also holds at the end of the session: a get-me-out requested from
#   15:57:00 on escalates at 15:59:00, and one requested from 15:59:00 on (an
#   EXIT_TIME of 15:59, a stop in the last minute) has no time left for a
#   buy-back and is a full close at once (logged exit_escalated, reason
#   "<reason>_escalated" as below). A position still holding a short at
#   the deadline is escalated: ctx.close_trade(trade, "<reason>_escalated")
#   hands the whole trade to the platform, which cancels the resting buy-back
#   and also sells the wings (logged exit_escalated; the latch's placed
#   becomes "full" and a close that comes back unfilled is requested again
#   every EXIT_RETRY_S like any full close);
# * a profit exit -- PROFIT_TARGET_PCT, the graduated_tp step, the profit
#   premium value (PREMIUM_STOP) and the trailing_profit lock -- has no
#   deadline: waiting for its limit is acceptable because the get-me-outs keep
#   being evaluated on every tick while it rests (also in the last minute).
#   One that trips while the profit buy-back still works (a stale limit below
#   the market, which cannot be re-priced) is escalated at once like a loss
#   exit at its deadline; one that trips while nothing works becomes the exit
#   (a new shorts-only buy-back at the current ask, with its own deadline);
#   with no get-me-out configured a stale profit buy-back rests to the close;
# * the get-me-outs are checked before the profit exits, so when both trip on
#   one tick the exit is the get-me-out;
# * the platform's order handles carry no trade, so "the buy-back still
#   works" (``_working``) means an open order whose legs are all legs of the
#   position. Concurrent positions on the same strikes (MAX_DAILY_TRADES > 1,
#   dual sides) can therefore see each other's resting orders: a get-me-out
#   that trips over a profit latch may then escalate at once instead of
#   placing a new buy-back (the safe side: a full close), and a profit
#   buy-back may be re-placed later than EXIT_RETRY_S (a later profit exit;
#   the get-me-outs keep running). Neither moves a deadline.

#: EXIT_METHOD values, in catalog order.
EXIT_METHODS = ("standard", "trailing_profit", "trailing_stop", "graduated_tp", "graduated_sl")

#: WhisperTrades monitored-stop sensitivity: consecutive 10-second checks a
#: stop must stay breached. The generated code measures the breach on the
#: clock ((checks - 1) * 10 s), so the result does not depend on tick cadence.
STOP_SENSITIVITY_CHECKS = {
    "SUPER_AGGRESSIVE": 1, "AGGRESSIVE": 2, "NEUTRAL": 3, "PATIENT": 4, "SUPER_PATIENT": 5,
}

#: Seconds an exit may go without taking effect (the position still open)
#: before it is requested again: the limit at the natural price is then
#: escalated to ctx.close_trade (a ctx.close_trade is requested again), or
#: under CLOSE_SHORT_ONLY the short-leg buy-back is placed again once none is
#: working. Measured on the clock, so a pending close is never re-issued tick
#: after tick.
EXIT_RETRY_S = 60

#: CLOSE_SHORT_ONLY: seconds a get-me-out's shorts-only buy-back may go
#: without filling (a short still held), counted on the clock from the
#: exit's first request, before it is escalated to a full ctx.close_trade.
#: Two retry periods: on the platform's 1 s ticks a marketable limit at the
#: ask fills on the next tick or two, so one still unfilled after this long
#: was passed by the market; the first buy-back gets a whole EXIT_RETRY_S,
#: and one still unfilled then is re-placed at the fresh ask by the clock
#: retry and gets the other period at that price. The deadline is fixed at
#: the first request: a re-placement (by the clock retry or an unfilled
#: callback) gets only what is left of it, so a buy-back re-placed at +59 s
#: by an unfilled callback has 61 s, one re-placed at +119 s has 1 s. It
#: keeps the old bound's order (the full close after EXIT_RETRY_S) while
#: giving the wings-preserving buy-back its retry.
EXIT_ESCALATE_S = 2 * EXIT_RETRY_S

#: CLOSE_SHORT_ONLY: no get-me-out deadline is later than this many seconds
#: before ctx.session_close() (15:59:00, 12:59:00 on a half-day), and a
#: get-me-out first requested from then on is a full close at once. Without
#: it a request in the last EXIT_ESCALATE_S of the session never reached its
#: deadline and a stale buy-back rode to settlement. Without CLOSE_SHORT_ONLY
#: the same bound holds for an exit's limit at the natural price: one still
#: open then is escalated, and an exit requested from then on is
#: ctx.close_trade at once (:func:`late_test`). One retry period: the
#: full close gets the same minute before the bell that any exit gets before
#: it is requested again, and a buy-back placed until 15:58:59 still gets its
#: chance (at least the rest of that minute) before the hand-over.
ESCALATE_BEFORE_CLOSE_S = EXIT_RETRY_S
#: The close is read from ctx.session_close() (a Time, like ctx.now()); should
#: it not carry .hour (a string, or None) the generated code falls back to
#: ctx.minutes_to_close() <= ESCALATE_BEFORE_CLOSE_S // 60, the reading the
#: platform's own examples use, which is late from 15:59:00 if the platform
#: rounds the minutes up or reports them exactly, and up to 59 s sooner if it
#: rounds them down (the safe side: a full close sooner, never later).

#: CLOSE_SHORT_ONLY exit classes by the reason ``_manage`` gives them: a
#: get-me-out escalates to a full close at its EXIT_ESCALATE_S deadline; a
#: profit exit has none (the get-me-outs keep running while it rests).
CSO_LOSS_EXITS = ("stop_loss", "graduated_stop", "short_delta_stop", "itm_stop", "trailing_stop", "time_stop",
                  "exit_time")
CSO_PROFIT_EXITS = ("profit_target", "graduated_tp", "premium_target", "trailing_profit")

#: The SPX minimum price, used by SELL_ABANDONED_LONG (WhisperTrades).
MIN_PRICE = 0.05

#: Sensitivity parameters (WhisperTrades consecutive 10-second checks):
#: STOP_SENSITIVITY for the monitored stops, TRAIL_SENSITIVITY for the trail.
SENSITIVITY_PARAMS = ("STOP_SENSITIVITY", "TRAIL_SENSITIVITY")


def sensitivity_key(value: Any) -> Optional[str]:
    """The STOP_SENSITIVITY_CHECKS key of a sensitivity value ("Normal" = NEUTRAL), else ``None``."""
    if not isinstance(value, str):
        return None
    key = "_".join(value.strip().upper().replace("-", " ").split())
    key = {"NORMAL": "NEUTRAL"}.get(key, key)
    return key if key in STOP_SENSITIVITY_CHECKS else None


#: Exit parameters a method uses beyond the common ones (PT, SL, delta stop,
#: premium target, time stop, exit time, sensitivity, close-short-only).
_METHOD_PARAMS = {
    "standard": (),
    "trailing_profit": ("ARM_PCT", "TRAIL_PCT"),
    "trailing_stop": ("TRAIL_PCT",),
    "graduated_tp": ("GRADUATED_TP",),
    "graduated_sl": ("GRADUATED_SL",),
}


def _flag(value: Any) -> bool:
    """A boolean parameter (True, or a 'true'/'yes'/'1' string)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1", "on")
    return False


def _is_set(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip()) and value.strip() not in ("[]", "{}")
    if isinstance(value, (list, tuple, dict)):
        return bool(value)
    return True


def exit_method(p: dict[str, Any]) -> str:
    """The exit method a definition runs with.

    An explicit EXIT_METHOD wins. Otherwise the legacy toggles map onto it:
    ``USE_TRAILING_STOP`` (WhisperTrades trailing) -> ``trailing_profit``
    (CONTRACT section 4), ``TRAILING_STOP_ENABLED`` (the old custom flag) ->
    ``trailing_stop``; neither -> ``standard``.
    """
    raw = p.get("EXIT_METHOD")
    if raw is not None and str(raw).strip():
        return str(raw).strip().lower()
    if _flag(p.get("USE_TRAILING_STOP")):
        return "trailing_profit"
    if _flag(p.get("TRAILING_STOP_ENABLED")):
        return "trailing_stop"
    return "standard"


@dataclass(frozen=True)
class ExitPlan:
    """The exits a definition actually runs (0 / empty = off).

    Fractions are of the entry premium: ``target`` and ``stop`` come from
    PROFIT_TARGET_PCT / STOP_LOSS_PCT, ``arm`` / ``trail`` from ARM_PCT /
    TRAIL_PCT, ``schedule`` holds the graduated ``(minutes, fraction)`` steps
    sorted by minute (graduated_sl fractions are negative: a loss); step i is
    in force while ``m(i-1) < minutes since the fill <= m(i)`` (m(0) = 0) and
    none is after the last.
    ``premium`` is the profit premium value in USD per share (PREMIUM_STOP),
    ``delta_stop`` an absolute delta, ``time_stop`` minutes since the entry
    fill, ``exit_at`` the EXIT_TIME minute of day (0 = off), ``confirm_s``
    the STOP_SENSITIVITY and ``trail_confirm_s`` the TRAIL_SENSITIVITY
    confirmation in seconds. ``stop_from`` / ``stop_until`` bound the
    monitored loss stops (STOP_LOSS_PCT, the graduated_sl step,
    SHORT_DELTA_STOP, ITM_STOP_PCT) to
    ``stop_from <= second of day < stop_until`` (EARLIEST_STOP_TIME /
    LATEST_STOP_TIME, the latest minute included; 0 = from the open / to
    the close).
    """

    structure: str
    debit: bool
    method: str
    target: float = 0.0
    stop: float = 0.0
    arm: float = 0.0
    trail: float = 0.0
    trail_active: bool = False
    schedule: tuple = ()
    premium: float = 0.0
    delta_stop: float = 0.0
    #: ITM_STOP_PCT: percent of SPX beyond a short strike (0 = off)
    itm_stop: float = 0.0
    time_stop: float = 0.0
    exit_at: int = 0
    confirm_s: int = 0
    trail_confirm_s: int = 0
    close_short_only: bool = False
    sell_abandoned: bool = False
    stop_from: int = 0
    stop_until: int = 0
    #: catalog names whose values shape the emitted code (shown as constants)
    in_effect: tuple = ()

    @property
    def timed(self) -> bool:
        return self.time_stop > 0 or bool(self.schedule)


#: Minutes of a full regular session (09:30-16:00 ET). No position is open
#: longer, so a graduated step ending at this minute or later lasts to the close.
SESSION_MINUTES = 390

#: One "(minutes, %)" step of the text form of a graduated schedule, ASCII digits only
#: (``\d`` would also take full-width or Arabic-Indic digits, which float() reads but
#: the builder does not: StrategyUI.STEP_TEXT spells [0-9] too).
_STEP_TEXT = r"\(\s*(-?[0-9]+(?:\.[0-9]+)?)\s*,\s*(-?[0-9]+(?:\.[0-9]+)?)\s*\)"


def schedule_example(loss: bool, debit: bool = False) -> str:
    """An example schedule for a message, legal on every structure of its kind.

    Take profit: ``(30,50),(60,25)`` (credit or debit). Stop loss: ``(30,-200),(60,-100)``
    on a credit (or unknown) structure, ``(30,-50),(60,-30)`` on a debit one, which
    cannot lose more than 100 % of the debit paid.
    """
    if not loss:
        return "(30,50),(60,25)"
    return "(30,-50),(60,-30)" if debit else "(30,-200),(60,-100)"


def _example_value(value: float, loss: bool, debit: bool) -> float:
    """``value`` with the method's sign when that is a legal step on the book, else a typical step.

    Take profit: positive, 100 at most on a credit structure (else 50). Stop
    loss: negative, no lower than -100 on a debit structure (else -50); 0 -> 50 / -50.
    """
    v = -abs(value) if loss else abs(value)
    if v == 0 or (loss and debit and v < -100) or (not loss and not debit and v > 100):
        return -50.0 if loss else 50.0
    return v


def _old_meaning(pairs: list[list[float]], loss: bool, debit: bool, structure: Optional[str],
                 before: float = 0.0) -> str:
    """The sentence that translates a schedule written the old way into today's form ('' when none).

    The old meaning: each step in force FROM its minute on until the next
    step's, the last one to the close; before the first step only
    ``before`` (graduated_sl: the STOP_LOSS_PCT in force, 0 = none). The old
    code accepted positive steps only, so a schedule with another sign gets
    no translation. On a debit structure an old stop step above 100 never
    triggered (a bought position loses at most its debit), which today's form
    cannot express: the sentence says so instead. Today's form differs only at
    each step's own minute (the old reading switched to the next step there,
    today a step lasts through its minute), so it is not called "the same".
    Its last step lasts to the close, so a STOP_LOSS_PCT in force (``before``)
    would never apply again: the sentence says it can go.
    """
    if not pairs or any(step[1] <= 0 for step in pairs):
        return ""
    sign = -1 if loss else 1
    head = "Written with each step in force from its minute on"
    if before > 0 and pairs[0][0] > 0:
        head += " and STOP_LOSS_PCT=%g before the first" % before
    head += " (the old meaning)? "
    # (start, end, %) windows of the old reading, cut at the close
    windows = [(0.0, pairs[0][0], before)] if before > 0 else []
    ends = [step[0] for step in pairs[1:]] + [SESSION_MINUTES]
    windows += [(step[0], end, step[1]) for step, end in zip(pairs, ends)]
    windows = [(start, min(end, SESSION_MINUTES), v) for start, end, v in windows if start < SESSION_MINUTES]
    windows = [w for w in windows if w[1] > w[0]]
    if not windows:
        return ""
    if loss and debit and any(v > 100 for _, _, v in windows):
        return (head + "Its steps above 100 never triggered on %s, a debit structure (a bought position loses at "
                       "most 100%% of the debit paid), so no schedule today is the same" % structure)
    if not loss and not debit and structure is not None and any(v > 100 for _, _, v in windows):
        return ""  # the old code refused these too (see _graduated_tp_problems)
    new = ",".join(_step([end, sign * v]) for _, end, v in windows)
    if loss and before <= 0 and pairs[0][0] > 0:
        return (head + "The closest is now %s: today the first step applies from the fill (the old schedule had "
                       "no %% stop before minute %g)" % (new, pairs[0][0]))
    text = head + "In today's form that is %s" % new
    if loss and before > 0:
        text += ", and STOP_LOSS_PCT can then be removed (the last step lasts to the close)"
    return text


def _schedule(value: Any, loss: bool = False, debit: bool = False,
              structure: Optional[str] = None) -> tuple[list[list[float]], Optional[str]]:
    """Strictly parse a graduated schedule: ``(pairs sorted by minute, error)``.

    The text form ``"(30,50),(60,25)"`` and the list form ``[[30, 50], [60, 25]]``
    (also as text) are read, in any order; the steps come back sorted by
    minute. A step lasts from the previous step's minute (the entry fill, for
    the first) through its own minute, so every minute must be above 0 and
    no two steps may share one. The % keeps its sign: what it may be (a
    positive profit, a negative loss) depends on the method and the
    structure and is checked by :func:`_analyse_exits`. A step at minute 0
    usually means a schedule written the old way (each step in force FROM
    its minute on): the refusal spells out the schedule in today's form
    (:func:`_old_meaning`). ``loss`` (GRADUATED_SL, whose steps are
    negative) and ``debit`` (the book of ``structure``) choose the examples
    the messages give, so every suggested step is legal on the structure.
    """
    import ast
    import re as _re

    example = schedule_example(loss, debit)
    shape = "is not a list of (minutes, %%) pairs, e.g. \"%s\"" % example
    if value is None:
        return [], None
    raw: Any = value
    if isinstance(raw, str):
        text = raw.strip()
        if not text or text in ("[]", "{}"):
            return [], None
        if text.startswith("["):
            try:
                raw = ast.literal_eval(text)
            except (ValueError, SyntaxError):
                return [], shape
        else:
            found = _re.findall(_STEP_TEXT, text)
            rest = _re.sub(_STEP_TEXT, "", text)
            if not found or rest.replace(",", "").strip():
                return [], shape
            raw = [[float(a), float(b)] for a, b in found]
    if not isinstance(raw, (list, tuple)):
        return [], shape
    pairs: list[list[float]] = []
    for pair in raw:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            # (no %-formatting: the "%)" of "(minutes, %)" is text)
            return [], ("has a step that is not a (minutes, %) pair: " + repr(pair)
                        + ". Write each step as (minutes, %), e.g. \"" + example + "\"")
        if isinstance(pair[0], bool) or isinstance(pair[1], bool):
            return [], "has a non-numeric step %r" % (pair,)
        try:
            minutes, pct = float(pair[0]), float(pair[1])
        except (TypeError, ValueError):
            return [], "has a non-numeric step %r" % (pair,)
        if not (math.isfinite(minutes) and math.isfinite(pct)):
            return [], "has a non-numeric step %r" % (pair,)
        if minutes < 0:
            return [], ("step (%g,%g) has a negative minute: minutes count from the entry fill and must be above 0"
                        % (minutes, pct))
        pairs.append([minutes, pct])
    pairs.sort(key=lambda x: x[0])
    for a, b in zip(pairs, pairs[1:]):
        if a[0] == b[0]:
            return [], ("has two steps at minute %g: (%g,%g) and (%g,%g). Each step ends at its own minute, so "
                        "give every step a different minute" % (a[0], a[0], a[1], b[0], b[1]))
    if pairs and pairs[0][0] == 0:
        first = pairs[0]
        error = ("step (0,%g) is at minute 0, which covers no time: a step lasts from the previous step's minute "
                 "(the entry fill, for the first) through its own minute, so every minute must be above 0, e.g. "
                 "(30,%g) = from the fill through minute 30" % (first[1], _example_value(first[1], loss, debit)))
        old = _old_meaning(pairs, loss, debit, structure)
        return [], error + (". " + old if old else "")
    return pairs, None


def _step(step: Any) -> str:
    """A ``[minutes, %]`` step as the user writes it: ``(30,50)``."""
    return "(%g,%g)" % (step[0], step[1])


def _graduated_tp_problems(schedule: list[list[float]], structure: Optional[str],
                           debit: bool) -> tuple[list[str], list[str]]:
    """``(fatal problems, heads-ups)`` of GRADUATED_TP steps (positive profit percents).

    On a credit structure a step is a % of the credit kept, 100 at most (100
    closes only once the cost to close is $0); on a debit structure a % gain
    on the debit paid, any size. ``structure`` is ``None`` when unknown (no
    credit / debit check). Each step is its own window, so a later step may
    ask for more profit.
    """
    fatal: list[str] = []
    notes: list[str] = []
    credit = structure is not None and not debit
    loss = next((step for step in schedule if step[1] <= 0), None)
    if loss is not None:
        fatal.append("GRADUATED_TP step %s is not a profit: take-profit steps are positive percents, e.g. (%g,50) "
                     "closes at a 50%% profit or more through minute %g. For a loss use EXIT_METHOD=graduated_sl "
                     "with negative steps, e.g. (%g,%d)." % (_step(loss), loss[0], loss[0], loss[0],
                                                            -50 if debit else -150))
    beyond = next((step for step in schedule if step[1] > 100), None)
    if beyond is not None and credit:
        # the PROFIT_TARGET_PCT > 100 rule: a credit position keeps at most its credit
        fatal.append("GRADUATED_TP step %s is impossible on %s, a credit structure: the most a credit position "
                     "can keep is 100%% of the credit (closing for $0). Use steps of 100 or less (50 = buy back at "
                     "half the credit)." % (_step(beyond), structure))
    whole = next((step for step in schedule if step[1] == 100), None)
    if whole is not None and credit and not fatal:
        # monitored as profit >= 100 %: the cost to close at the mids must reach $0,
        # the same rule as a credit PROFIT_TARGET_PCT=100 (its heads-up: _analyse_exits)
        notes.append("GRADUATED_TP step %s on %s, a credit structure, closes only once the cost to close is $0 "
                     "(100%% of the credit kept). Use a smaller target such as (%g,95) to close while it still "
                     "costs a few cents." % (_step(whole), structure, whole[0]))
    return fatal, notes


def _graduated_sl_problems(schedule: list[list[float]], structure: Optional[str], debit: bool,
                           before: float = 0.0) -> tuple[list[str], list[str]]:
    """``(fatal problems, heads-ups)`` of GRADUATED_SL steps (negative loss percents).

    The unit is STOP_LOSS_PCT's with a minus sign: a credit step is the loss
    as a % of the credit received (any size: -200 closes when the cost to
    close reaches 3x the credit); a debit step the loss as a % of the debit
    paid, from -100 up to just below 0 (-50 closes once the position is worth half
    the debit).
    A schedule of positive steps is most likely written the old way (each
    step from its minute on, ``before`` = the STOP_LOSS_PCT in force before
    the first): the refusal adds the schedule in today's form. On a debit
    structure a step below -100 is refused next to a wrong-sign one.
    """
    fatal: list[str] = []
    notes: list[str] = []
    wrong = next((step for step in schedule if step[1] >= 0), None)
    beyond = next((step for step in schedule if step[1] < -100), None) if debit else None
    if wrong is not None:
        example = _example_value(wrong[1], True, debit)
        # (on a debit structure a flipped step beyond -100 is no example: say the range)
        bound = " (from -100 up to just below 0 on a debit structure)" if debit and wrong[1] > 100 else ""
        old = _old_meaning(schedule, True, debit, structure, before)
        fatal.append("GRADUATED_SL steps are losses and must be negative%s: (%g,%g) closes at a %g%% loss through "
                     "minute %g. %s is refused.%s" % (bound, wrong[0], example, -example, wrong[0], _step(wrong),
                                                     " " + old + "." if old else ""))
    if beyond is not None:
        # (also next to a wrong-sign step: one round of fixes is enough)
        fatal.append("GRADUATED_SL step %s is impossible on %s, a debit structure: a bought position can lose "
                     "at most 100%% of the debit paid. Use steps from -100 up to just below 0 (-50 = close "
                     "once the position is worth half the debit)." % (_step(beyond), structure))
    if fatal:
        return fatal, notes
    if debit:
        whole = next((step for step in schedule if step[1] == -100), None)
        if whole is not None:
            notes.append("GRADUATED_SL step %s on %s, a debit structure, closes only once the position is worth "
                         "$0 (a 100%% loss of the debit paid). Use a smaller loss such as (%g,-90) to close while "
                         "it still has value." % (_step(whole), structure, whole[0]))
    else:
        small = next((step for step in schedule if -10 < step[1] < 0), None)
        if small is not None:
            # the STOP_LOSS_PCT < 10 rule: old imports wrote -2 for -200 %
            notes.append("GRADUATED_SL step %s is a %g%% stop (it closes when the cost to close reaches %g x the "
                         "credit): percents are whole numbers, -200 means a 200%% loss. Check the unit (a likely "
                         "unit mistake)." % (_step(small), -small[1], 1 - small[1] / 100.0))
    return fatal, notes


def _graduated_session_notes(name: str, schedule: list[list[float]]) -> list[str]:
    """Heads-ups for steps at or past a full session (SESSION_MINUTES), which last to the close.

    A step ending after minute 390 is legal (it stays in force until the
    close); a step after one that already lasts to the close is never in force.
    """
    full = next((i for i, step in enumerate(schedule) if step[0] >= SESSION_MINUTES), None)
    if full is None:
        return []
    first = schedule[full]
    out = []
    if first[0] > SESSION_MINUTES:
        out.append("%s step %s ends at minute %g, after a full session (%d minutes, 09:30-16:00): it simply "
                   "stays in force until the close, as (%d,%g) would." % (name, _step(first), first[0],
                                                                         SESSION_MINUTES, SESSION_MINUTES, first[1]))
    for step in schedule[full + 1:]:
        out.append("%s step %s is never in force: the step %s before it already lasts until the close."
                   % (name, _step(step), _step(first)))
    return out


def _short_delta_anchor(p: dict[str, Any], structure: str) -> Optional[float]:
    """Largest absolute delta a structure's short strikes can be sold at.

    A delta-sold strike: its SHORT_<SIDE>_DELTA_MAX when set (the bounds let
    the strike drift up to it), else the target. A fly body: 0.5 at the money,
    or max(c, 1 - c) for a CENTER_<SIDE>_DELTA c (the body sells both sides).
    """
    spec = STRUCTURES[structure]
    if spec.effect != "credit":
        return None
    if not spec.delta_sides:
        center = center_delta(p) if spec.family == "fly" else None
        return 0.5 if center is None else max(center[1], 1.0 - center[1])
    sides = delta_sold(p, structure)
    if not sides:
        return None  # OTM % / expected-move strikes: their delta is known only live
    try:
        return max(_sold_delta(p, structure, side) for side in sides)
    except StrategyDefinitionError:
        return None


def _sold_at_note(p: dict[str, Any], structure: str) -> str:
    """Where :func:`_short_delta_anchor` came from, for messages."""
    spec = STRUCTURES[structure]
    if not spec.delta_sides:
        center = center_delta(p) if spec.family == "fly" else None
        if center is None:
            return ", the ATM body"
        return ", the body at %s=%g sells both sides" % (CENTER_DELTAS[center[0]], center[1])
    capped = [DELTA_BOUNDS[side][1] for side in sold_by_delta(structure) if delta_bounds(p, side)[1] is not None]
    return ", up to %s" % " / ".join(capped) if capped else ""


#: EARLIEST_STOP_TIME / LATEST_STOP_TIME (WhisperTrades "Earliest / Latest Stop Time").
STOP_WINDOW_PARAMS = ("EARLIEST_STOP_TIME", "LATEST_STOP_TIME")


def _analyse_exits(p: dict[str, Any], structure: Optional[str]) -> tuple[Optional[ExitPlan], list[str], list[str]]:
    """``(plan, fatal problems, no-effect warnings)`` of a definition's exits.

    Fatal problems make the definition untradeable as written: generation
    raises and validation rejects (contradictions and likely unit mistakes
    included). Warnings are parameters that change nothing (a dead stop, a
    parameter the method does not read ...) or a value that is legal but
    looks like a unit mistake: generation uses / leaves them out as written,
    validation reports them as warnings, never as errors.
    """
    from .param_catalog import percent_to_fraction

    fatal: list[str] = []
    dead: list[str] = []
    spec = STRUCTURES.get(structure) if structure else None
    debit = spec is not None and spec.effect == "debit"
    method = exit_method(p)
    explicit = p.get("EXIT_METHOD") is not None and str(p.get("EXIT_METHOD")).strip() != ""
    if method not in EXIT_METHODS:
        fatal.append("Unknown EXIT_METHOD %r; expected %s." % (p.get("EXIT_METHOD"), ", ".join(EXIT_METHODS)))

    def num(name: str, hi: Optional[float] = None, what: str = "a number >= 0") -> float:
        raw = p.get(name)
        if not _is_set(raw):
            return 0.0
        value = _fnum(raw)
        if value is None or isinstance(raw, bool) or not math.isfinite(value) or value < 0 or (
                hi is not None and value > hi):
            fatal.append("%s=%r must be %s (0 or empty = off)." % (name, raw, what))
            return 0.0
        return value

    pt = num("PROFIT_TARGET_PCT", what="a whole percent >= 0 (50 = 50%)")
    sl = num("STOP_LOSS_PCT", what="a whole percent >= 0 (200 = 200%)")
    arm = num("ARM_PCT", what="a whole percent >= 0 (25 = 25%)")
    trail = num("TRAIL_PCT", what="a whole percent >= 0 (10 = 10%)")
    premium = num("PREMIUM_STOP", what="a premium in USD per share >= 0")
    delta_stop = num("SHORT_DELTA_STOP", hi=1.0, what="a delta fraction from 0 to 1 (0.40 = 40-delta)")
    time_stop = num("TIME_STOP_MINUTES", what="a number of minutes >= 0")

    # EXIT_METHOD is shown when the definition chose one (or a legacy toggle did)
    in_effect: list[str] = ["EXIT_METHOD"] if explicit or method != "standard" else []
    # --- the method's own parameters --------------------------------------
    schedule: list[list[float]] = []
    if method in ("graduated_tp", "graduated_sl"):
        # Step i is in force from the previous step's minute (the entry fill,
        # for the first) through its own minute: m(i-1) < mins <= m(i). After
        # the last step the graduated rule ends (PROFIT_TARGET_PCT /
        # STOP_LOSS_PCT still apply when set).
        name = "GRADUATED_TP" if method == "graduated_tp" else "GRADUATED_SL"
        known = structure if spec is not None else None
        loss = method == "graduated_sl"
        schedule, error = _schedule(p.get(name), loss=loss, debit=debit, structure=known)
        if error:
            fatal.append("%s %s." % (name, error))
        elif not schedule:
            fatal.append("EXIT_METHOD=%s needs %s, a list of (minutes since the entry fill, %%) steps, e.g. %s."
                         % (method, name, schedule_example(loss, debit)))
        else:
            if method == "graduated_tp":
                problems, notes = _graduated_tp_problems(schedule, known, debit)
                covered = [step for step in schedule if pt > 0 and step[1] >= pt]
                if covered:
                    # (a 100 % step's own heads-up is moot: the target closes first)
                    notes = ["GRADUATED_TP step %s has no effect: PROFIT_TARGET_PCT=%g is active the whole "
                             "time and closes the position first. Remove PROFIT_TARGET_PCT or lower the step."
                             % (_step(covered[0]), pt)]
            else:
                # the STOP_LOSS_PCT in force before the first step under the old meaning
                before = sl if sl > 0 and not (debit and sl > 100) else 0.0
                problems, notes = _graduated_sl_problems(schedule, known, debit, before)
            fatal += problems
            if problems:
                schedule = []
            else:
                dead += notes + _graduated_session_notes(name, schedule)
        in_effect.append(name)
    if method == "trailing_profit" and (arm <= 0 or trail <= 0):
        fatal.append("EXIT_METHOD=trailing_profit needs ARM_PCT (profit % that arms the trail) and "
                     "TRAIL_PCT (points of the entry premium given back from the peak).")
    if method == "trailing_stop" and trail <= 0:
        fatal.append("EXIT_METHOD=trailing_stop needs TRAIL_PCT (points of the entry premium given "
                     "back from the peak, measured from entry).")
    trail_active = False
    if method == "trailing_profit" and arm > 0 and trail > 0:
        # backtester rule: a target at or below the arm level fills first, so
        # the trail could never act; it is skipped (not rejected).
        trail_active = not (pt > 0 and arm >= pt)
        in_effect += ["ARM_PCT", "TRAIL_PCT"] if trail_active else []
        if not trail_active:
            dead.append("ARM_PCT=%g and TRAIL_PCT=%g have no effect: the PROFIT_TARGET_PCT=%g target closes "
                        "the position by the time the profit reaches the %g%% arm, so the trail never "
                        "starts. Use an ARM_PCT below PROFIT_TARGET_PCT, or remove PROFIT_TARGET_PCT to let "
                        "the trail take the profit." % (arm, trail, pt, arm))
    elif method == "trailing_stop" and trail > 0:
        trail_active = True
        in_effect.append("TRAIL_PCT")

    # --- parameters the method does not use -------------------------------
    for name in ("ARM_PCT", "TRAIL_PCT", "GRADUATED_TP", "GRADUATED_SL"):
        if _is_set(p.get(name)) and name not in _METHOD_PARAMS.get(method, ()):
            dead.append("%s=%r has no effect: EXIT_METHOD=%s does not use it." % (name, p.get(name), method))
    for legacy, implied in (("USE_TRAILING_STOP", "trailing_profit"), ("TRAILING_STOP_ENABLED", "trailing_stop")):
        if _flag(p.get(legacy)) and method != implied and (explicit or legacy == "TRAILING_STOP_ENABLED"):
            # two settings that ask for different exits: which one was meant is unknown
            fatal.append("%s=true contradicts EXIT_METHOD=%s (the legacy toggle means %s): remove it or "
                         "choose that method." % (legacy, method, implied))

    if pt > 100 and spec is not None and not debit:
        # A credit position keeps at most the whole credit (the cost to close
        # cannot fall below 0): a larger target has no price; it used to be
        # clamped silently to a $0.05 buy-back.
        fatal.append("PROFIT_TARGET_PCT=%g is impossible on %s, a credit structure: the most a credit "
                     "position can keep is 100%% of the credit (closing for $0). Use 100 or less "
                     "(50 = buy back at half the credit)." % (pt, structure))

    # --- monitored stops ----------------------------------------------------
    if 0 < sl < 10 and not debit:
        # A credit stop below 10 % of the credit is a likely unit mistake (old
        # imports wrote 2 for 200 %). The value is used as written (CONTRACT
        # section 1: never rescaled), so it is a warning, not a refusal.
        dead.append("STOP_LOSS_PCT=%g is a %g%% stop (it closes when the cost to close reaches %g x the "
                    "credit): percents are whole numbers, 200 means 200%%. Check the unit (a likely unit "
                    "mistake); 0 or empty means no stop." % (sl, sl, 1 + sl / 100.0))
    if debit and sl > 100:
        dead.append("STOP_LOSS_PCT=%g can never trigger on a debit structure: a %s position loses at "
                    "most 100%% of the debit paid." % (sl, structure))
    if method == "graduated_sl" and schedule and schedule[-1][0] >= SESSION_MINUTES and sl > 0 and not (
            debit and sl > 100):
        # STOP_LOSS_PCT only follows the last step, which here lasts to the close
        dead.append("STOP_LOSS_PCT=%g has no effect: under EXIT_METHOD=graduated_sl it applies only after the "
                    "last GRADUATED_SL step, and the last step %s lasts until the close (no position is open "
                    "longer than %d minutes)." % (sl, _step(schedule[-1]), SESSION_MINUTES))
        sl = 0.0
    if sl > 0 and not (debit and sl > 100):
        in_effect.append("STOP_LOSS_PCT")
    if delta_stop > 0:
        if debit:
            dead.append("SHORT_DELTA_STOP has no effect on %s: delta stops watch the short strikes of "
                        "credit structures." % structure)
            delta_stop = 0.0
        elif spec is not None:
            anchor = _short_delta_anchor(p, structure)
            if anchor is not None and delta_stop <= anchor + 1e-12:
                fatal.append(
                    "SHORT_DELTA_STOP=%g is at or below the delta the short strikes are sold at "
                    "(%g%s): the stop would close every trade on its first managed tick. Use a larger "
                    "delta, or 0 to disable it." % (delta_stop, anchor, _sold_at_note(p, structure)))
            in_effect.append("SHORT_DELTA_STOP")
    itm_stop = 0.0
    raw_itm = p.get("ITM_STOP_PCT")
    if _is_set(raw_itm):
        value = _fnum(raw_itm)
        if value is None or isinstance(raw_itm, bool) or not math.isfinite(value) or value < 0 or value > 50:
            fatal.append("ITM_STOP_PCT=%r must be a percent of SPX from 0 to 50 (2 = close once SPX is 2%% "
                         "beyond a short strike, in the money); 0 or empty = off." % (raw_itm,))
        elif value == 0:
            pass  # 0 = off, like the other optional stops (CONTRACT rule 3)
        elif debit:
            dead.append("ITM_STOP_PCT has no effect on %s: the ITM %% stop watches the short strikes of credit "
                        "structures." % structure)
        else:
            itm_stop = value
            in_effect.append("ITM_STOP_PCT")

    def sensitivity(name: str, active: bool, what: str) -> int:
        """Seconds the exit must stay breached (0: at once, or the setting is unset / dead)."""
        raw = p.get(name)
        if not _is_set(raw):
            return 0
        key = sensitivity_key(raw)
        if key is None:
            fatal.append("%s=%r is not one of %s." % (name, raw, ", ".join(STOP_SENSITIVITY_CHECKS)))
            return 0
        if not active:
            dead.append("%s has no effect: %s." % (name, what))
            return 0
        seconds = (STOP_SENSITIVITY_CHECKS[key] - 1) * 10
        if seconds:
            in_effect.append(name)
        return seconds

    has_stop = (sl > 0 and not (debit and sl > 100)) or delta_stop > 0 or itm_stop > 0 or method == "graduated_sl"
    confirm_s = sensitivity("STOP_SENSITIVITY", has_stop,
                            "no monitored stop (STOP_LOSS_PCT, SHORT_DELTA_STOP, ITM_STOP_PCT or graduated_sl) "
                            "is set")
    trail_confirm_s = sensitivity("TRAIL_SENSITIVITY", trail_active,
                                  "no trail is active (EXIT_METHOD trailing_profit / trailing_stop with "
                                  "TRAIL_PCT, and a trailing_profit arm below PROFIT_TARGET_PCT)")

    # --- clock-time exit ------------------------------------------------------
    exit_at = 0
    raw_exit = p.get("EXIT_TIME")
    if _is_set(raw_exit):
        minute = parse_clock_time(raw_exit) if isinstance(raw_exit, str) else None
        if minute is None:
            fatal.append("EXIT_TIME=%r is not a session time: use HH:MM (24-hour) or h:mm AM/PM between "
                         "09:32 and 15:59 ET; every position still open is closed at that minute."
                         % (raw_exit,))
        elif minute <= SESSION_FIRST_MIN:
            fatal.append("EXIT_TIME=%s is the first session minute: every position would be closed as it "
                         "opens. Use a later time, or leave it empty for no clock-time exit."
                         % _as_written(raw_exit, minute))
        else:
            exit_at = minute
            in_effect.append("EXIT_TIME")

    # --- monitored-stop window (EARLIEST_STOP_TIME / LATEST_STOP_TIME) --------
    # The loss stops are checked only from EARLIEST:00 up to the end of the
    # LATEST minute; trailing stops, profit targets and timed exits are not
    # gated (WhisperTrades lists the stop times under Monitored Stops).
    stop_from = stop_until = 0
    window: dict[str, int] = {}
    shown: dict[str, str] = {}  # the times as written (and the minute read, when the bell moved them)
    for name in STOP_WINDOW_PARAMS:
        raw = p.get(name)
        if not _is_set(raw):
            continue
        minute = parse_clock_time(raw) if isinstance(raw, str) else None
        if minute is None:
            fatal.append("%s=%r is not a session time: use HH:MM (24-hour) or h:mm AM/PM between 09:31 and "
                         "15:59 ET (the monitored loss stops are checked from EARLIEST_STOP_TIME through "
                         "LATEST_STOP_TIME)." % (name, raw))
        else:
            window[name] = minute
            shown[name] = _as_written(raw, minute)
    earliest, latest = window.get("EARLIEST_STOP_TIME"), window.get("LATEST_STOP_TIME")
    if earliest is not None and latest is not None and earliest > latest:
        fatal.append("EARLIEST_STOP_TIME=%s is after LATEST_STOP_TIME=%s: the monitored stops could never be "
                     "checked. Swap them, or leave one empty." % (shown["EARLIEST_STOP_TIME"],
                                                                   shown["LATEST_STOP_TIME"]))
    elif window and not has_stop:
        dead.append("%s %s no effect: no monitored loss stop (STOP_LOSS_PCT, SHORT_DELTA_STOP, ITM_STOP_PCT or "
                    "graduated_sl) is set; trailing stops, profit targets and timed exits are not gated by the stop "
                    "times."
                    % (" / ".join("%s=%s" % (n, shown[n]) for n in window),
                       "has" if len(window) == 1 else "have"))
    elif window:
        if earliest is not None and earliest <= SESSION_FIRST_MIN:
            dead.append("EARLIEST_STOP_TIME=%s has no effect: the monitored stops are checked from the first "
                        "session minute anyway." % shown["EARLIEST_STOP_TIME"])
        elif earliest is not None:
            stop_from = earliest * 60
            in_effect.append("EARLIEST_STOP_TIME")
        if latest is not None and latest >= SESSION_LAST_MIN:
            dead.append("LATEST_STOP_TIME=%s has no effect: the monitored stops are checked through the last "
                        "session minute anyway." % shown["LATEST_STOP_TIME"])
        elif latest is not None:
            stop_until = (latest + 1) * 60
            in_effect.append("LATEST_STOP_TIME")
        raw_start = p.get("ENTRY_TIME_START")
        start = parse_clock_time(raw_start) if isinstance(raw_start, str) and raw_start.strip() else None
        if stop_until and start is not None and latest < start:
            dead.append("LATEST_STOP_TIME=%s is before ENTRY_TIME_START=%s: the monitored loss stops are never "
                        "checked while a position is open (the positions run without a loss stop)."
                        % (shown["LATEST_STOP_TIME"], _as_written(raw_start, start)))
        if stop_from and exit_at and earliest >= exit_at:
            dead.append("EARLIEST_STOP_TIME=%s is at or after EXIT_TIME=%s: every position is closed before the "
                        "monitored loss stops are first checked (the positions run without a loss stop)."
                        % (shown["EARLIEST_STOP_TIME"], _as_written(raw_exit, exit_at)))

    # --- close-short-only / abandoned long ----------------------------------
    cso = _flag(p.get("CLOSE_SHORT_ONLY"))
    if cso and debit:
        dead.append("CLOSE_SHORT_ONLY has no effect on %s: WhisperTrades applies it to credit spreads "
                    "and short condors/butterflies only; the whole position is closed." % structure)
        cso = False
    sal = _flag(p.get("SELL_ABANDONED_LONG"))
    if sal and not cso:
        dead.append("SELL_ABANDONED_LONG has no effect without CLOSE_SHORT_ONLY on a credit structure "
                    "(there is no leftover long wing to sell).")
        sal = False
    if pt == 100 and spec is not None and not debit and not cso:
        # (a heads-up only: the plan and the code are those of any other target) The target is
        # monitored, fraction >= 1.0, so the cost to close at the natural price must reach $0. It used
        # to rest as a $0.05 buy-back. Under CLOSE_SHORT_ONLY the rule was always this one.
        dead.append("PROFIT_TARGET_PCT=100 on %s, a credit structure, closes only once the cost to close is $0 "
                    "(100%% of the credit kept), with the shorts bought back at their asks and the wings sold "
                    "at their bids. That rarely happens, so the position is usually held to settlement (this "
                    "target used to buy back at $0.05). Use a smaller target such as 95 to close while it "
                    "still costs a few cents." % structure)
    if cso:
        in_effect.append("CLOSE_SHORT_ONLY")
    if sal:
        in_effect.append("SELL_ABANDONED_LONG")
    if pt > 0:
        in_effect.append("PROFIT_TARGET_PCT")
    if premium > 0:
        in_effect.append("PREMIUM_STOP")
    if time_stop > 0:
        in_effect.append("TIME_STOP_MINUTES")

    if fatal or spec is None:
        return None, fatal, dead
    plan = ExitPlan(
        structure=structure,
        debit=debit,
        method=method,
        target=percent_to_fraction(pt),
        stop=0.0 if (debit and sl > 100) else percent_to_fraction(sl),
        arm=percent_to_fraction(arm),
        trail=percent_to_fraction(trail),
        trail_active=trail_active,
        schedule=tuple((m, percent_to_fraction(v)) for m, v in schedule),
        premium=premium,
        delta_stop=delta_stop,
        itm_stop=itm_stop,
        time_stop=time_stop,
        exit_at=exit_at,
        confirm_s=confirm_s,
        trail_confirm_s=trail_confirm_s,
        close_short_only=cso,
        sell_abandoned=sal,
        stop_from=stop_from,
        stop_until=stop_until,
        in_effect=tuple(dict.fromkeys(in_effect)),
    )
    return plan, fatal, dead


def exit_problems(p: dict[str, Any], structure: Optional[str], include_dead: bool = False) -> list[str]:
    """Fatal problems with a definition's exits (empty when sound); see :func:`_analyse_exits`.

    ``include_dead`` appends the no-effect warnings (:func:`exit_warnings`).
    """
    _, fatal, dead = _analyse_exits(p, structure)
    return fatal + (dead if include_dead else [])


def exit_warnings(p: dict[str, Any], structure: Optional[str]) -> list[str]:
    """Exit settings that have no effect (never a reason to reject); see :func:`_analyse_exits`."""
    return list(_analyse_exits(p, structure)[2])


def _as_written(raw: Any, minute: int) -> str:
    """A clock time for a message: ``HH:MM`` as written, plus the minute read when they differ.

    The opening bell is the one time read as another minute (09:30 is read as
    09:31, see :func:`backend.signals.schedule.clock_clamp`), so a message
    about ``EARLIEST_STOP_TIME=09:30`` names the 09:30 the user entered:
    ``"09:30 (read as 09:31)"``; every other time is just ``HH:MM``.
    """
    clamp = clock_clamp(raw)
    if clamp is None:
        return format_clock(minute)
    return "%s (read as %s)" % (format_clock(clamp[0]), format_clock(clamp[1]))


def resolve_exits(p: dict[str, Any], structure: str) -> ExitPlan:
    """The :class:`ExitPlan` of a definition; raises on a fatal exit problem."""
    plan, fatal, _ = _analyse_exits(p, structure)
    if fatal:
        raise StrategyDefinitionError("; ".join(fatal))
    assert plan is not None
    return plan


def _resolved_structure(p: dict[str, Any]) -> str:
    """Canonical structure of a definition (the generator stores it resolved)."""
    from .signals.entrymodels import canonical_structure

    key = canonical_structure(p.get("STRUCTURE"))
    if key is None:
        raise StrategyDefinitionError("STRUCTURE %r is missing or unknown" % (p.get("STRUCTURE"),))
    return key


def _f(value: float) -> str:
    return "%.6f" % value


def _steps(schedule: tuple) -> str:
    """A graduated schedule as a Starlark list of [minutes, fraction], LATEST minute first.

    The generated loop assigns every step whose minute is not passed yet
    (``mins <= minutes``), so in this order the last assignment is the step
    with the smallest such minute: the step in force, without a ``break``.
    Fractions keep their sign (graduated_sl steps are negative).
    """
    steps = sorted(schedule, key=lambda step: -float(step[0]))
    return "[%s]" % ", ".join("[%r, %r]" % (float(m), round(float(v), 6)) for m, v in steps)


def emit_manage(p: dict[str, Any], plan: Optional[ExitPlan] = None) -> str:
    """Emit ``_manage(ctx, trade)`` plus the exit helpers for ``plan``.

    One pass per tick and open position, in this order:

    1. the entry record (premium and fill time, per label) and, under
       CLOSE_SHORT_ONLY, the leftover-wing check (no short left: the wings
       ride to settlement, or SELL_ABANDONED_LONG sells them at $0.05, the
       sale placed once their bids add up to $0.05; until then they are held);
    2. an exit already requested waits; one that has not taken effect after
       EXIT_RETRY_S seconds (or whose limit came back unfilled, or once the
       session's last ESCALATE_BEFORE_CLOSE_S begins) is handed to
       ``ctx.close_trade`` (see 7. for the close itself). Under
       CLOSE_SHORT_ONLY the checks below run on every tick and ``_exit``
       keeps the exit's state (the module comment above): the short-leg
       buy-back again once none of it is working (one that could not be
       priced is tried on the next tick), and a full close for a get-me-out
       whose buy-back has not taken effect after EXIT_ESCALATE_S seconds (or
       ESCALATE_BEFORE_CLOSE_S before the session close, if that is sooner;
       requested later than that, at once) or that trips while a profit
       buy-back rests;
    3. monitored stops: STOP_LOSS_PCT (under graduated_sl the step in force
       replaces it: step i from minute m(i-1) through m(i) after the entry
       fill, m(0) = the fill; after the last step STOP_LOSS_PCT, if set),
       SHORT_DELTA_STOP, ITM_STOP_PCT (SPX that far beyond a short strike,
       in percent of SPX: puts (K - S) / S * 100, calls (S - K) / S * 100),
       confirmed for STOP_SENSITIVITY seconds and checked only inside
       EARLIEST_STOP_TIME .. LATEST_STOP_TIME when set;
    4. the trail (trailing_profit arms at ARM_PCT; trailing_stop from entry):
       close when profit falls TRAIL_PCT points of the entry premium below
       its peak, the WhisperTrades definition ("$1.00 pullback from a $2.00
       entry = 50%"), confirmed for TRAIL_SENSITIVITY seconds;
    5. monitored targets: the graduated_tp step in force (the same windows;
       none after the last step), the profit premium value (PREMIUM_STOP);
    6. TIME_STOP_MINUTES since the entry fill, and EXIT_TIME on the clock
       (under CLOSE_SHORT_ONLY the get-me-outs 3, the trailing_stop trail and
       6 come before the profit exits 4-5);
    7. PROFIT_TARGET_PCT: the fraction reaching the target (fraction >=
       PROFIT_TARGET_PCT / 100, the CONTRACT section 4 price at the natural
       price, the same fraction on credit and debit books). On every path it
       is checked on every tick after the stops (3.), the trail (4.) and the
       timed exits (6.), so one of those wins a tick the target trips on too;
       under CLOSE_SHORT_ONLY it sits with the profit exits (between
       graduated_tp and PREMIUM_STOP) and buys back the shorts, otherwise it
       comes last (after 5. too) and is a close through ``_exit`` like every
       other exit. Nothing rests at the target: the live platform filled a
       take-profit resting away from the market at once, at the market
       (docs/platform_notes.md 5.7).

    Every fraction, the trail's peak and PREMIUM_STOP's value read the
    position at the natural price (each short at its ask, each long at its
    bid: the module comment above); a tick without a mid on a leg skips the
    price-based checks (3. to 7.) while SHORT_DELTA_STOP, ITM_STOP_PCT and the
    timed exits still run. Without CLOSE_SHORT_ONLY an exit's close
    (``_exit``, :func:`exit_helper`) is one limit for every leg at that
    natural price rounded against us, or ``ctx.close_trade`` when it has none;
    a limit still open EXIT_RETRY_S later, or reported unfilled, or still
    open when the session's last ESCALATE_BEFORE_CLOSE_S begins (15:59:00),
    goes to ``ctx.close_trade(trade, reason + "_escalated")``, and an exit
    decided from then on is ``ctx.close_trade`` at once (``_late``).

    The profit target stays active under every method, and so does the fixed
    stop, except under graduated_sl while a step is in force (3.).
    The values are read from the module constants in catalog units
    (STOP_LOSS_PCT / 100.0 ...), so editing a header value changes the
    behaviour; nothing is rebound locally.
    """
    if plan is None:
        plan = resolve_exits(p, _resolved_structure(p))
    I = "    "
    debit = plan.debit
    lines = [
        "def _manage(ctx, trade):",
        I + "# Exit method: %s (%s book; fractions of the entry premium)" % (plan.method, "debit" if debit else "credit"),
    ]
    if plan.method == "trailing_profit" and not plan.trail_active:
        lines.append(I + "# trail skipped: ARM_PCT >= PROFIT_TARGET_PCT, the target fills before it could arm")
    lines += [
        I + 'if trade.status != "open":',
        I + "    return",
        I + "label = trade.label",
        I + "entry = _entry_record(ctx, trade)",
        I + "if entry == None:",
        I + "    return",
        I + 'prem = entry["premium"]',
        I + "if prem == None or ctx.cmp(prem, 0.0) <= 0:",
        I + "    return",
    ]
    if plan.close_short_only:
        lines += [
            I + "n = _natural(ctx, trade, False)",
            I + "if n[2] == None:",
            I + "    # CLOSE_SHORT_ONLY remainder (no short held): the wings are not re-managed",
        ]
        if plan.sell_abandoned:
            lines.append(I + "    _sell_longs(ctx, trade, n)")
        lines.append(I + "    return")

    checks: list[str] = []
    # every price-based check reads ``fraction``, None on a tick the position cannot be priced at
    # (a leg without a mid): those checks wait, the time, delta and ITM exits still run
    P = "fraction != None and "
    # 3. monitored stops (inside the EARLIEST_STOP_TIME .. LATEST_STOP_TIME window)
    live = ""
    if (plan.stop_from or plan.stop_until) and (plan.method == "graduated_sl" or plan.stop or plan.delta_stop
                                                 or plan.itm_stop):
        bounds = []
        if plan.stop_from:
            bounds.append("_sec(ctx) >= %d" % plan.stop_from)
        if plan.stop_until:
            bounds.append("_sec(ctx) < %d" % plan.stop_until)
        checks.append(I + "live = %s  # loss stops checked %s" % (" and ".join(bounds), " ".join(
            (["from EARLIEST_STOP_TIME %s" % format_clock(plan.stop_from // 60)] if plan.stop_from else [])
            + (["through LATEST_STOP_TIME %s" % format_clock(plan.stop_until // 60 - 1)] if plan.stop_until else []))))
        live = "live"
    if plan.method == "graduated_sl":
        # the step in force (mins <= its minute, the smallest such) replaces
        # STOP_LOSS_PCT; after the last step only STOP_LOSS_PCT applies, if set
        gate = live + " and " if live else ""
        if plan.stop:
            checks += [
                I + "# step in force: first minute >= mins; after the last, STOP_LOSS_PCT",
                I + "stop = -STOP_LOSS_PCT / 100.0",
                I + 'kind = "stop_loss"',
                I + "for step in %s:" % _steps(plan.schedule),
                I + "    if ctx.cmp(mins, step[0]) <= 0:",
                I + "        stop = step[1]",
                I + '        kind = "graduated_stop"',
                I + "if %s%sctx.cmp(fraction, stop) <= 0:" % (gate, P),
                I + "    why = kind",
            ]
        else:
            checks += [
                I + "# step in force: first minute >= mins; none after the last",
                I + "stop = None",
                I + "for step in %s:" % _steps(plan.schedule),
                I + "    if ctx.cmp(mins, step[0]) <= 0:",
                I + "        stop = step[1]",
                I + "if %sstop != None and %sctx.cmp(fraction, stop) <= 0:" % (gate, P),
                I + '    why = "graduated_stop"',
            ]
    elif plan.stop:
        checks += [I + "if %s%sctx.cmp(fraction, -STOP_LOSS_PCT / 100.0) <= 0:" % (live + " and " if live else "", P),
                   I + '    why = "stop_loss"']
    if plan.delta_stop:
        checks += [
            I + "if why == None%s and n[2] != None and ctx.cmp(n[2], SHORT_DELTA_STOP) >= 0:" % (
                " and " + live if live else ""),
            I + '    why = "short_delta_stop"',
        ]
    if plan.itm_stop:
        checks += [
            I + "if why == None%s:" % (" and " + live if live else ""),
            I + "    itm = _itm_pct(ctx, trade)",
            I + "    if itm != None and ctx.cmp(itm, ITM_STOP_PCT) >= 0:",
            I + '        why = "itm_stop"',
        ]
    if plan.confirm_s and checks:
        checks += [
            I + "# STOP_SENSITIVITY: the stop must stay breached for %d s" % plan.confirm_s,
            I + 'seen = ctx.state["breach"]',
            I + "if why == None:",
            I + "    seen[label] = None",
            I + "else:",
            I + "    if seen.get(label) == None:",
            I + "        seen[label] = _sec(ctx)",
            I + "    if _sec(ctx) - seen[label] < %d:" % plan.confirm_s,
            I + "        why = None",
        ]

    # 4. trail
    stops, checks = checks, []
    if plan.trail_active:
        checks += [
            I + 'peaks = ctx.state["peak"]',
            I + "peak = peaks.get(label, 0.0)",
            I + "if %sctx.cmp(fraction, peak) > 0:" % P,
            I + "    peak = fraction",
            I + "    peaks[label] = peak",
        ]
        armed = "ctx.cmp(peak, ARM_PCT / 100.0) >= 0 and " if plan.method == "trailing_profit" else ""
        if plan.trail_confirm_s:
            checks += [
                I + "# TRAIL_SENSITIVITY: the give-back must hold for %d s" % plan.trail_confirm_s,
                I + 'tseen = ctx.state["tbreach"]',
                I + "if %s%sctx.cmp(fraction, peak - TRAIL_PCT / 100.0) <= 0:" % (P, armed),
                I + "    if tseen.get(label) == None:",
                I + "        tseen[label] = _sec(ctx)",
                I + "    if why == None and _sec(ctx) - tseen[label] >= %d:" % plan.trail_confirm_s,
                I + '        why = "%s"' % plan.method,
                I + "else:",
                I + "    tseen[label] = None",
            ]
        else:
            checks += [
                I + "if why == None and %s%sctx.cmp(fraction, peak - TRAIL_PCT / 100.0) <= 0:" % (P, armed),
                I + '    why = "%s"' % plan.method,
            ]

    # 5. monitored targets
    trail, checks = checks, []
    if plan.method == "graduated_tp":
        checks += [
            I + "if why == None and fraction != None:",
            I + "    # step in force: first minute >= mins; none after the last",
            I + "    goal = None",
            I + "    for step in %s:" % _steps(plan.schedule),
            I + "        if ctx.cmp(mins, step[0]) <= 0:",
            I + "            goal = step[1]",
        ]
        checks += [I + "    if goal != None and ctx.cmp(fraction, goal) >= 0:",
                   I + '        why = "graduated_tp"']
    # 7. PROFIT_TARGET_PCT (with the profit exits under CLOSE_SHORT_ONLY, else after the timed exits)
    target = [I + "if why == None and %sctx.cmp(fraction, PROFIT_TARGET_PCT / 100.0) >= 0:" % P,
              I + '    why = "profit_target"'] if plan.target else []
    if plan.close_short_only:
        checks += target
    if plan.premium:
        if debit:
            cond = "ctx.cmp(PREMIUM_STOP, prem) > 0 and ctx.cmp(-cost, PREMIUM_STOP) >= 0"
        else:
            cond = "ctx.cmp(PREMIUM_STOP, prem) < 0 and ctx.cmp(cost, PREMIUM_STOP) <= 0"
        checks += [I + "if why == None and %s%s:" % (P, cond), I + '    why = "premium_target"']

    # 6. timed exits
    targets, checks = checks, []
    if plan.time_stop:
        checks += [I + "if why == None and ctx.cmp(mins, TIME_STOP_MINUTES) >= 0:",
                   I + '    why = "time_stop"']
    if plan.exit_at:
        checks += [I + "if why == None and _sec(ctx) >= %d:  # EXIT_TIME %s" % (plan.exit_at * 60,
                                                                           format_clock(plan.exit_at)),
                   I + '    why = "exit_time"']

    timed, checks = checks, []
    if plan.close_short_only:
        # CLOSE_SHORT_ONLY: the get-me-outs first (one of them wins a tick on
        # which a profit exit trips too), then the profit exits; all of them
        # run on every tick, also while an exit is latched (see _exit)
        loss = stops + (trail if plan.method == "trailing_stop" else []) + timed
        profit = ([] if plan.method == "trailing_stop" else trail) + targets
        checks = loss + ([I + "loss = why != None  # a get-me-out"] if loss else []) + profit
    else:
        # the profit target last: any other exit that trips on the same tick wins
        checks = stops + trail + targets + timed + target
    if checks and not plan.close_short_only:
        lines += [
            I + 'ex = ctx.state["exiting"].get(label)',
            I + "if ex != None:",
            I + "    if _sec(ctx) - ex[0] >= %d or (ex[2] and _late(ctx)):" % EXIT_RETRY_S,
            I + "        _exit(ctx, trade, ex[1])",
            I + "    return",
        ]
    if checks:
        if not plan.close_short_only:
            lines.append(I + "n = _natural(ctx, trade)")
        lines += [
            I + "cost = n[0]",
            I + "fraction = None if cost == None else %s" % ("(-cost - prem) / prem" if debit else "(prem - cost) / prem"),
        ]
        if plan.timed:
            lines.append(I + 'mins = (_sec(ctx) - entry["entry_sec"]) / 60.0')
        lines.append(I + "why = None")
        lines += checks
    if checks and plan.close_short_only:
        lines += [I + 'if why != None or ctx.state["exiting"].get(label) != None:',
                  I + "    _exit(ctx, trade, why, %s)" % ("loss" if loss else "False")]
    elif checks:
        lines += [I + "if why != None:", I + "    _exit(ctx, trade, why, n)", I + "    return"]
    return "\n".join(lines) + "\n\n\n" + emit_exit_helpers(plan, monitored=bool(checks))


def _round_lines(var: str, up: bool, indent: str) -> list[str]:
    """Lines setting ``p`` to the price ``var`` on the tick grid ($0.05 below $3.00, $0.10 from
    $3.00): the nearest grid price at or above it (``up``: a close that pays) or at or below it (one
    that receives), so never a better price than ``var`` and never a tick worse than needed (the old
    resting target's ``_tick_round``: one tick on from the snapped price, not from ``var``, which went
    a tick too far on an exact half tick such as 0.725). The $0.05 / $0.10 switch reads the snapped
    price through ctx.cmp, as ``_tick_round`` did, so float noise in the platform's snap at $3.00
    cannot pick the wrong tick."""
    if up:
        return [indent + "p = ctx.snap_to_tick(%s)" % var,
                indent + "if ctx.cmp(p, %s) < 0:" % var,
                indent + "    p = ctx.snap_to_tick(p + (0.10 if ctx.cmp(p, 3.0) >= 0 else 0.05))"]
    return [indent + "p = ctx.snap_to_tick(%s)" % var,
            indent + "if ctx.cmp(p, %s) > 0:" % var,
            indent + "    p = ctx.snap_to_tick(p - (0.10 if ctx.cmp(p, 3.0) > 0 else 0.05))"]


def late_test(now: str) -> str:
    """The Starlark test "the session's last ESCALATE_BEFORE_CLOSE_S has begun" at second ``now``
    (with ``c = ctx.session_close()`` in scope): from 15:59:00 (12:59:00 on a half-day), or, should
    the close carry no ``.hour``, ``ctx.minutes_to_close() <= ESCALATE_BEFORE_CLOSE_S // 60``. Both
    ``_exit`` helpers read it. Without CLOSE_SHORT_ONLY (``_late``) an exit requested from then on
    gets no limit but ctx.close_trade at once, and a limit still resting is handed to
    ctx.close_trade: there is no time left before the bell for it to fill or to be escalated later.
    Under CLOSE_SHORT_ONLY it caps the get-me-outs' deadline (a profit buy-back keeps resting; the
    module comment)."""
    return '%s >= c.hour * 3600 + c.minute * 60 - %d if hasattr(c, "hour") else ctx.minutes_to_close() <= %d' % (
        now, ESCALATE_BEFORE_CLOSE_S, ESCALATE_BEFORE_CLOSE_S // 60)


def late_helper() -> str:
    """``_late(ctx)`` for the ``_exit`` without CLOSE_SHORT_ONLY (:func:`late_test`)."""
    return "\n".join([
        "def _late(ctx):",
        "    # The session's last %d s: no time for a limit to fill or be escalated." % ESCALATE_BEFORE_CLOSE_S,
        "    c = ctx.session_close()",
        "    return " + late_test("_sec(ctx)"),
    ]) + "\n"


def natural_helper(shorts: bool = False, delta: bool = False, bids: bool = False) -> str:
    """``_natural(ctx, trade)``: the legs held, priced at the natural price.

    Returns ``[cost, legs]``, with ``delta`` ``[cost, legs, delta]`` and with
    ``bids`` ``[cost, legs, delta, bids]``. ``cost`` is the per-unit cost to
    close the legs held, each short bought back at its ask and each long sold
    at its bid, with the signs and quantities of ``ctx.net_mid`` (+short,
    -long, divided by the smallest leg quantity); a missing ask or bid counts
    as the leg's mid, and so does one better than the mid (an ask below it, a
    bid above it), so a close is never priced better than the mids. It is
    ``None`` when a leg has no quote or no mid: the position cannot be priced
    on this tick. ``legs`` are the closing legs (``ctx.leg``: buy the shorts,
    sell the longs), ``delta`` the largest short |delta| (what
    SHORT_DELTA_STOP reads, a leg without a delta as 0; ``None`` when no short
    is held) and ``bids`` the sum of the long legs' bids, a missing bid or
    quote counted as $0 (what SELL_ABANDONED_LONG reads), all from the same
    quotes. With ``shorts`` the helper takes a third argument, True for the
    short legs only (the CLOSE_SHORT_ONLY buy-back).
    """
    lines = [
        "def _natural(ctx, trade%s):" % (", shorts" if shorts else ""),
        "    # [natural cost per unit (shorts at the ask, longs at the bid; None: no mid), closing legs%s]%s" % (
            ", largest short |delta|" if delta else "", ", shorts: of the shorts" if shorts else ""),
        "    c = 0.0",
        "    u = 0",
    ]
    if delta:
        lines.append("    d = None")
    if bids:
        lines.append("    b = 0.0")
    lines += [
        "    legs = []",
        "    for p in trade.legs:",
        "        q = p.quantity",
        '        s = p.direction == "short"',
        "        if q > 0%s:" % (" and (s or not shorts)" if shorts else ""),
        "            o = ctx.option(p.instrument.strike, p.instrument.option_type)",
        "            if o == None or o.mid == None:",
        "                c = None",
        "            elif c != None:",
        "                c += max(o.ask or 0.0, o.mid) * q if s else -min(o.mid if o.bid == None else o.bid, o.mid) * q",
    ]
    if delta:
        lines += [
            "            if s:",
            "                x = 0.0 if o == None or o.delta == None else (-o.delta if o.delta < 0 else o.delta)",
            "                d = x if d == None or x > d else d",
        ]
    if bids:
        lines += [
            "            if not s and o != None and o.bid != None:",
            "                b += o.bid",
        ]
    lines += [
        "            u = min(u or q, q)",
        # spelled out: these legs are built outside the exit call, where the platform cannot tell a
        # bare "buy"/"sell" apart (Validate refused it: section 5.4)
        '            legs.append(ctx.leg(p.instrument, "buy to close", q) if s else ctx.leg(p.instrument, "sell to close", q))',
        "    return [c / u if c != None and u else None, legs%s%s]" % (", d" if delta else "", ", b" if bids else ""),
    ]
    return "\n".join(lines) + "\n"


def exit_helper(debit: bool) -> str:
    """``_exit(ctx, trade, why, n=None)`` without CLOSE_SHORT_ONLY: the exit's latch and its close.

    Decided (``n``: the tick's :func:`natural_helper` result): one limit
    (``ctx.take_profit_order``) for every leg held at the natural price rounded
    against us onto the tick grid -- a credit book pays its cost to close
    rounded up ("debit"; only when it is above $0, so at least $0.05), a debit
    book receives its value rounded down ("credit"; only from $0.05) -- which
    is marketable when it is placed (at or beyond the bids and asks, so at or
    beyond the mids). Without such a limit (the position cannot be priced, the
    cost is not above $0 or the value is below $0.05) or when the platform
    refuses it, or when the session's last ESCALATE_BEFORE_CLOSE_S has begun
    (``_late``: no time left for a limit to fill or be escalated before the
    bell), the close is ``ctx.close_trade(trade, why)``. Retried (no ``n``:
    ``_manage`` calls it EXIT_RETRY_S after the request, on the next tick once
    ``_note_unfilled`` heard that the limit ended unfilled, or on the first
    tick of the last ESCALATE_BEFORE_CLOSE_S while the limit rests): a limit
    goes to ``ctx.close_trade(trade, why + "_escalated")`` (logged
    exit_escalated; ctx.close_trade cancels the resting limit, so there is
    never a second closing order) and a ctx.close_trade is requested again
    with its reason (logged exit_retry), every EXIT_RETRY_S while the position
    is open. The latch is ``[second, reason, limit placed]``: the reason gets
    the "_escalated" suffix with the escalation, and limit placed is True only
    while the limit is the close.
    """
    if debit:
        price = ["        c = None if n[0] == None else -n[0]",
                 "        if c != None and ctx.cmp(c, %.2f) >= 0 and not _late(ctx):" % MIN_PRICE] + _round_lines(
                     "c", False, " " * 12)
        effect = "credit"
    else:
        price = ["        c = n[0]",
                 "        if c != None and ctx.cmp(c, 0.0) > 0 and not _late(ctx):"] + _round_lines("c", True, " " * 12)
        effect = "debit"
    return "\n".join([
        "def _exit(ctx, trade, why, n=None):",
        "    # Latch [second, reason, limit placed]. Decided (n): one limit at the natural price rounded",
        "    # against us, else ctx.close_trade; retried (no n): ctx.close_trade, escalated after a limit.",
        "    k = trade.label",
        "    ok = False",
        "    if n == None:",
        '        if ctx.state["exiting"][k][2]:',
        '            ctx.log("exit_escalated", reason=why, trade=k)',
        '            why += "_escalated"',
        "        else:",
        '            ctx.log("exit_retry", reason=why, trade=k)',
        "    else:",
        '        ctx.log("exit", reason=why, trade=k)',
    ] + price + [
        '            ok = ctx.take_profit_order(trade, n[1], p, "%s") != None' % effect,
        "    if not ok:",
        "        ctx.close_trade(trade, why)",
        '    ctx.state["exiting"][k] = [_sec(ctx), why, ok]',
    ]) + "\n"


def emit_exit_helpers(plan: ExitPlan, monitored: bool = True) -> str:
    """Helpers used by ``_manage`` (only the ones the plan needs)."""
    if plan.close_short_only:
        parts = ['''\
def _exit(ctx, trade, why, loss):
    # Latch [second, why, placed, deadline]: the shorts' buy-back; a get-me-out may close whole
    now = _sec(ctx)
    c = ctx.session_close()
    late = %(late)s
    x = ctx.state["exiting"]
    k = trade.label
    ex = x.get(k)
    if ex != None and ex[2] == "full" and now - ex[0] < %(retry)d:
        return
    full = None
    if ex != None and (ex[2] == "full" or (ex[3] != None and (late or now >= ex[3]))):
        full = ex[1]
    elif loss and (ex == None or ex[3] == None) and (late or (ex != None and _working(ctx, trade))):
        full = why
    if full != None:
        ctx.log("exit_retry" if ex != None and ex[2] == "full" else "exit_escalated", reason=full, trade=k)
        x[k] = [now, full, "full", None]
        ctx.close_trade(trade, full + "_escalated")
    elif ex == None or (loss and ex[3] == None):
        ctx.log("exit", reason=why, trade=k)
        x[k] = [now, why, _close_shorts(ctx, trade), now + %(bound)d if loss else None]
    elif ex[2] == None or (now - ex[0] >= %(retry)d and not _working(ctx, trade)):
        if ex[2] != None:
            ctx.log("exit_retry", reason=ex[1], trade=k)
        x[k] = [now, ex[1], _close_shorts(ctx, trade), ex[3]]
''' % {"retry": EXIT_RETRY_S, "bound": EXIT_ESCALATE_S, "late": late_test("now")}]
    else:
        parts = [exit_helper(plan.debit), late_helper()]
    if not monitored:
        parts = []
    if monitored or plan.close_short_only:
        parts.append(natural_helper(shorts=plan.close_short_only, delta=bool(plan.delta_stop) or plan.close_short_only,
                                    bids=plan.sell_abandoned))
    if plan.itm_stop:
        parts.append('''\
def _itm_pct(ctx, trade):
    # How far SPX is beyond the deepest short strike, in the money, in % of SPX:
    # puts (strike - SPX) / SPX * 100, calls (SPX - strike) / SPX * 100 (None: no SPX).
    spx = ctx.spx()
    if spx == None or ctx.cmp(spx, 0.0) <= 0:
        return None
    worst = None
    for leg in trade.legs:
        if leg.direction != "short" or leg.quantity <= 0:
            continue
        k = leg.instrument.strike
        x = k - spx if leg.instrument.option_type == "put" else spx - k
        if worst == None or x > worst:
            worst = x
    return None if worst == None else worst / spx * 100.0
''')
    if plan.close_short_only and monitored:
        parts.append("\n".join([
            "def _close_shorts(ctx, trade):",
            "    # The shorts in one buy at their natural price, rounded up (None: a quote is missing).",
            "    n = _natural(ctx, trade, True)",
            "    c = n[0]",
            "    if c == None:",
            "        return None",
        ] + _round_lines("c", True, "    ") + [
            '    return ctx.take_profit_order(trade, n[1], max(p, %.2f), "debit") != None' % MIN_PRICE,
        ]) + "\n")
        parts.append('''\
def _working(ctx, trade):
    # An order on the position's legs (its buy-back) still rests.
    for o in ctx.open_orders():
        if o != None and _holds(ctx, trade, o.legs):
            return True
    return False
''')
    if plan.sell_abandoned:
        # called with the remainder's _natural once no short is held, so every leg left is a wing
        # (its legs sell them, its bids add up theirs, a missing bid as $0); the sale is placed only
        # when the bids reach the minimum, so it never rests away from the market (5.7)
        parts.append('''\
def _sell_longs(ctx, trade, n):
    # SELL_ABANDONED_LONG: sell the wings at $%(m).2f once their bids add up to it.
    if ctx.state["closing"].get(trade.label, False):
        return
    if ctx.cmp(n[3], %(m).2f) >= 0 and ctx.take_profit_order(trade, n[1], %(m).2f, "credit") != None:
        ctx.state["closing"][trade.label] = True
''' % {"m": MIN_PRICE})
    return "\n\n".join(p.rstrip("\n") + "\n" for p in parts) if parts else ""


def emit_rearm(close_short_only: bool = False, limit_close: bool = False) -> str:
    """``_note_unfilled`` / ``_rearm``: act on a resting close that ended unfilled.

    The latched resting close is the SELL_ABANDONED_LONG wing sale (no profit
    target rests any more; the CLOSE_SHORT_ONLY buy-back has its own latch in
    ``exiting``). Without a wing sale both functions have nothing to re-arm;
    they are still emitted in every strategy, which keeps the generated code
    (and so the run-cache identity) of every definition whose exits did not
    change as it was. ``on_order_filled`` hands every non-filled outcome (cancel,
    reject, expiry) to ``_note_unfilled``, which does two things:

    * when the order's legs are legs of exactly one open position whose
      resting close is latched (``closing[label]``), that position is marked
      in ``ctx.state["refresh"]``: ``_rearm`` clears its latch on the next
      tick and ``_manage`` places its close again, even while another
      position's close is still resting (concurrent positions);
    * it sets ``ctx.state["rearm"]``: once nothing works at all
      (``ctx.open_orders()`` is empty), every latch is cleared (the platform
      reference pattern; it covers an order whose legs say nothing, or legs
      shared by several positions).

    A re-placement the platform refuses (the old order still counted as
    working) leaves the latch unset, so it is tried again on the next tick.
    Requested exits are retried on the clock (EXIT_RETRY_S), never because
    some other order was cancelled (close_trade cancelling a resting close
    is one). The exceptions: ``limit_close`` (an exit closed by one limit at
    the natural price, without CLOSE_SHORT_ONLY): when the unfilled order's
    legs are the position's and its exit's limit is the close (placed True),
    the retry clock is brought forward so the next tick hands the position to
    ``ctx.close_trade`` (escalated) instead of waiting out EXIT_RETRY_S with
    nothing working; an escalated close or a close_trade is left to the clock.
    And ``close_short_only``: when the unfilled order
    is the buy-back of a CLOSE_SHORT_ONLY exit whose position still holds a
    short, its retry clock is brought forward so the next tick places the
    buy-back again (``_exit`` still checks that none of it is working, so a
    duplicated callback cannot double it). Its EXIT_ESCALATE_S deadline is
    kept, and an exit already escalated to a full close (placed "full") is
    left to the clock retry: the buy-back that ctx.close_trade cancelled, or
    a full close that came back unfilled, never brings a buy-back back.
    """
    early = ""
    if close_short_only:
        early = '''
    for t in ctx.trades():
        ex = ctx.state["exiting"].get(t.label)
        if ex != None and ex[2] == True and _holds(ctx, t, order.legs):
            ctx.state["exiting"][t.label] = [_sec(ctx) - %d, ex[1], True, ex[3]]''' % EXIT_RETRY_S
    elif limit_close:
        early = '''
    for t in ctx.trades():
        ex = ctx.state["exiting"].get(t.label)
        if ex != None and ex[2] == True and _holds(ctx, t, order.legs):
            ctx.state["exiting"][t.label] = [_sec(ctx) - %d, ex[1], True]''' % EXIT_RETRY_S
    holds = '''\
def _holds(ctx, trade, legs):
    # Every leg of `legs` is a leg of the trade (pre-run check order legs: ._instrument).
    if legs == None or len(legs) == 0:
        return False
    for q in legs:
        qi = q.instrument if hasattr(q, "instrument") else (q._instrument if hasattr(q, "_instrument") else None)
        if qi == None:
            return False
        found = False
        for p in trade.legs:
            if p.instrument.option_type == qi.option_type and ctx.cmp(p.instrument.strike, qi.strike) == 0:
                found = True
        if not found:
            return False
    return True
'''
    return holds + '''

def _note_unfilled(ctx, order):
    # An unfilled close re-arms its position (if the legs say which), all once nothing rests.
    ctx.state["rearm"] = True%s
    hit = None
    for t in ctx.trades():
        if t.status == "open" and ctx.state["closing"].get(t.label, False) and _holds(ctx, t, order.legs):
            if hit != None:
                return
            hit = t.label
    if hit != None:
        ctx.state["refresh"][hit] = True


def _rearm(ctx):
    for label in ctx.state["refresh"]:
        ctx.state["closing"][label] = False
    ctx.state["refresh"] = {}
    if ctx.state["rearm"] and len(ctx.open_orders()) == 0:
        ctx.state["rearm"] = False
        ctx.state["closing"] = {}
''' % early


def exit_constants(p: dict[str, Any], plan: ExitPlan) -> dict[str, Any]:
    """Exit parameters in effect, in their catalog units (module constants)."""
    out: dict[str, Any] = {}
    for name in plan.in_effect:
        if name == "EXIT_METHOD":
            out[name] = plan.method
        elif name in ("EXIT_TIME",) + STOP_WINDOW_PARAMS and parse_clock_time(p.get(name)) is not None:
            out[name] = format_clock(parse_clock_time(p[name]))  # the minute used (09:30 is read as 09:31)
        elif name in p:
            out[name] = p[name]
    return out


__all__ = [
    "CSO_LOSS_EXITS",
    "CSO_PROFIT_EXITS",
    "EM_RULES",
    "NEAR_HELPER",
    "PAIR_WINDOW",
    "PAIR_WINDOW_MARK",
    "SIDE_HELPER",
    "OTM_PARAMS",
    "DEBIT_STRUCTURES",
    "ESCALATE_BEFORE_CLOSE_S",
    "EXIT_ESCALATE_S",
    "EXIT_METHODS",
    "EXIT_RETRY_S",
    "ExitPlan",
    "MIN_WIDTH_POINTS",
    "SENSITIVITY_PARAMS",
    "STOP_SENSITIVITY_CHECKS",
    "StrategyDefinitionError",
    "WING_PRECEDENCE",
    "WingSpec",
    "delta_sides_used",
    "delta_sold",
    "em_rule",
    "emit_builder",
    "emit_manage",
    "emit_rearm",
    "exit_method",
    "exit_problems",
    "exit_warnings",
    "resolve_delta",
    "resolve_exits",
    "resolve_wing",
    "sensitivity_key",
    "strike_rule",
    "uses_breakevens",
    "uses_near",
    "wing_cap",
    "wing_constants",
    "wing_helper",
    "wing_methods",
    "wing_problems",
    "wing_report",
]
