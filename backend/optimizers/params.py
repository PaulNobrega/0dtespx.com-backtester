"""Canonical parameter values, run identity (param_hash) and trial budgets.

One place decides when two candidates are "the same backtest":

* :func:`canonical_value` makes numbers type-stable (``12.0`` -> ``12``, floats
  rounded to 10 decimals, ``Decimal`` -> number) so a range sweep, a values
  list and a strategy's base params produce the same key for the same value.
* :func:`code_fingerprint` hashes the exact generated Starlark with only the
  volatile ``# Generated: <timestamp>`` header line removed, so a generator
  change always changes the fingerprint.
* :func:`param_hash` combines strategy identity, canonical params (clock
  times folded onto the minute used, :func:`identity_params`: '09:30' and
  '09:31' are one backtest), the code fingerprint and the data source (live
  platform vs offline mock). A cached result is therefore only ever reused
  for the same code run on the same kind of backend.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from decimal import Decimal
from typing import Any, Optional

#: Hard cap on the number of candidates one sweep may evaluate (trial budget,
#: summed over the batch's strategies). It bounds billed platform work, not
#: the size of the search space.
MAX_TRIAL_BUDGET = 5000

#: Most values a single swept parameter may expand to (min/max/increment).
MAX_VALUES_PER_PARAM = 10000

#: Generated-code lines that change on every generation without changing the
#: strategy (the generator stamps the wall-clock time into the header).
_VOLATILE_LINE = re.compile(r"^\s*#\s*Generated\s*:", re.IGNORECASE)


def canonical_value(value: Any) -> Any:
    """Type-stable form of a parameter value (recursively for lists/dicts).

    Integral floats and Decimals become ints, other floats are rounded to 10
    decimal places (range accumulation noise), bools and strings are kept.
    Non-finite floats are kept as-is (validation rejects them earlier).
    """
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            return float(value)
        value = float(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return value
        rounded = round(value, 10)
        if rounded == int(rounded) and abs(rounded) < 2 ** 53:
            return int(rounded)
        return rounded
    if isinstance(value, int):
        return int(value)
    if isinstance(value, (list, tuple)):
        return [canonical_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): canonical_value(item) for key, item in value.items()}
    return value


def canonical_params(params: dict[str, Any]) -> dict[str, Any]:
    """:func:`canonical_value` applied to every parameter."""
    return {str(name): canonical_value(value) for name, value in (params or {}).items()}


def identity_params(params: dict[str, Any]) -> dict[str, Any]:
    """:func:`canonical_params` with every clock time folded onto the minute the strategy uses.

    A session time the platform reads as another minute (the opening bell:
    ``09:30`` is read as ``09:31``, ``backend.signals.schedule.clock_clamp``)
    is the same backtest as that minute, so the two share one run identity.
    Time values that are not session times are kept for validation to report.
    Graduated schedules fold the same way: the list form ``[[60, -100],
    [30, -200]]``, the text form ``"(60,-100),(30,-200)"`` and the canonical
    text ``"(30,-200),(60,-100)"`` are one backtest and share one run
    identity. The candidate's stored parameters are not changed (the definition
    keeps the time and the schedule as written, and its warnings).
    """
    from ..param_catalog import TIME_PARAMS, normalise_param_value
    from ..signals.schedule import SESSION_LAST_MIN, format_clock, parse_clock_time

    out = canonical_params(params)
    for name, value in list(out.items()):
        if name in TIME_PARAMS and isinstance(value, str):
            minute = parse_clock_time(value)
            if minute is not None:
                out[name] = format_clock(minute)
        elif isinstance(value, (str, list, tuple)):
            canonical = normalise_param_value(name, value)
            if isinstance(canonical, str) and canonical != value:
                out[name] = canonical

    # Deduplicate equivalent effective entry window configs:
    # e.g., ENTRY_TIME_START="09:45" + ENTRY_WINDOW_MINUTES=5 == ENTRY_TIME_START="09:45" + ENTRY_TIME_END="09:50"
    entry_mode = str(out.get("ENTRY_MODE") or "").strip().lower() or None
    has_win_cfg = "ENTRY_WINDOW_MINUTES" in out or "SCAN_INTERVAL_MINUTES" in out
    if entry_mode == "window" or has_win_cfg:
        out["ENTRY_MODE"] = "window"
        if "ENTRY_WINDOW_MINUTES" in out and "ENTRY_TIME_START" in out:
            start_m = parse_clock_time(out["ENTRY_TIME_START"]) if isinstance(out["ENTRY_TIME_START"], str) else None
            wm = out.get("ENTRY_WINDOW_MINUTES")
            if start_m is not None and isinstance(wm, (int, float)) and not isinstance(wm, bool) and wm > 0:
                derived_end = start_m + int(wm)
                if derived_end <= SESSION_LAST_MIN and "ENTRY_TIME_END" not in out:
                    out["ENTRY_TIME_END"] = format_clock(derived_end)
                    out.pop("ENTRY_WINDOW_MINUTES", None)
                elif derived_end <= SESSION_LAST_MIN and isinstance(out.get("ENTRY_TIME_END"), str):
                    end_m = parse_clock_time(out["ENTRY_TIME_END"])
                    if end_m == derived_end:
                        out.pop("ENTRY_WINDOW_MINUTES", None)
        if out.get("SCAN_INTERVAL_MINUTES") is None:
            out["SCAN_INTERVAL_MINUTES"] = 1
        if not out.get("CONDITION_POLICY"):
            out["CONDITION_POLICY"] = "first_match"
    return out


def canonical_key(value: Any) -> str:
    """Stable text key for a value or a parameter dict (sorted keys)."""
    return json.dumps(canonical_value(value), sort_keys=True, separators=(",", ":"), default=str)


def code_fingerprint(code: Optional[str]) -> Optional[str]:
    """SHA-256 of the generated Starlark without its volatile header line.

    Line endings and trailing whitespace are normalised; every other byte of
    the source counts, so any generator change yields a new fingerprint.
    """
    if not code:
        return None
    text = code.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n") if not _VOLATILE_LINE.match(line)]
    return hashlib.sha256("\n".join(lines).strip().encode("utf-8")).hexdigest()


def param_hash(
    strategy_id: str,
    signal_type: str,
    params: dict[str, Any],
    code_fingerprint: Optional[str] = None,
    data_source: Optional[str] = None,
) -> str:
    """16-hex-digit run identity (the ``backtest_runs.param_hash`` key).

    Without ``code_fingerprint``/``data_source`` this is the legacy identity
    ``sha256({strategy_id, signal_type, params})`` (params canonicalised).
    Sweeps always pass both, so results from another generator version or
    from the mock never share a key with a live run of the current code.
    """
    canonical: dict[str, Any] = {
        "strategy_id": strategy_id,
        "signal_type": signal_type,
        "params": identity_params(params),
    }
    if code_fingerprint is not None:
        canonical["code"] = code_fingerprint
    if data_source is not None:
        canonical["data_source"] = data_source
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def budget_from_pct(size: int, budget_pct: Optional[float]) -> int:
    """Number of candidates for ``budget_pct`` % of a space of ``size``.

    The same rounding for every sweep mode: floor, at least one candidate,
    never more than the space (100 % = the whole space).
    """
    if size <= 0:
        return 0
    if budget_pct is None or budget_pct >= 100:
        return size
    return max(1, min(size, int(math.floor(size * float(budget_pct) / 100.0 + 1e-9))))


#: Seeds accepted by numpy and Optuna's samplers: 0 .. 2**32 - 1.
SEED_MODULUS = 2 ** 32


def strategy_seed(seed: Any, index: int) -> int:
    """Seed of the ``index``-th strategy of a multi-strategy sweep.

    ``seed + index`` (a distinct, reproducible stream per strategy; the first
    strategy uses the request's seed itself) wrapped into numpy/Optuna's
    range, so a large user seed such as ``2**32 - 1`` never overflows it.
    """
    return (int(seed) + int(index)) % SEED_MODULUS


def default_population(budget: int) -> int:
    """Population for NSGA-II / the GA when the request does not set one.

    Sized so the budget covers at least four generations (selection and
    crossover only start after the first, random, generation), between 2
    and 50 individuals.
    """
    return max(2, min(50, budget // 4))
