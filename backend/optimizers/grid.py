"""Grid search and the sweep-range expansion helpers."""

from __future__ import annotations

import asyncio
import math
import random
from typing import Any, Iterator, Optional, Sequence

from .base import EvaluationCallback, Optimizer, ProgressCallback, evaluate_concurrently
from .params import MAX_TRIAL_BUDGET, MAX_VALUES_PER_PARAM, canonical_value
from .space import ParamSpace


def expand_range(name: str, spec: Any) -> list[Any]:
    """Expand one ``grid_params`` entry into its explicit value list.

    ``spec`` is ``{"values": [...]}`` (explicit values win) or
    ``{"min", "max", "increment"}``. Ranges are generated as
    ``min + i * increment`` (no float accumulation) and are ints when min and
    increment are integral. Empty, inverted, incomplete or oversized ranges
    raise ``ValueError`` instead of being dropped or truncated.
    """
    if not isinstance(spec, dict):
        raise ValueError(f"Sweep range for {name} must be an object with values or min/max/increment.")
    if "ranges" in spec and spec["ranges"] is not None:
        # Compact per-step sweep: "([15,60,5],[30,50,5])" with the schedule
        # those ranges rewrite in ``base`` (see param_catalog
        # expand_graduated_step_ranges, which validates and expands it).
        from ..param_catalog import ALL_PARAMS

        if ALL_PARAMS.get(name, {}).get("param_type") != "graduated":
            raise ValueError(
                f"Sweep ranges for {name} are for graduated schedules only; {name} is not a graduated schedule."
            )
        from ..param_catalog import expand_graduated_step_ranges

        swept = spec.get("swept")
        if isinstance(swept, list):
            swept = [int(i) for i in swept if isinstance(i, int) and not isinstance(i, bool)]
        values, _base = expand_graduated_step_ranges(spec["ranges"], name, spec.get("base"),
                                                     swept=swept or None)
        return list(dict.fromkeys(values))
    if not ("values" in spec and spec["values"] is not None):
        from ..param_catalog import ALL_PARAMS

        if ALL_PARAMS.get(name, {}).get("param_type") == "graduated":
            raise ValueError(
                f"Sweep range for {name} is a graduated schedule, not a number: give a values list of "
                f"schedule strings (e.g. \"(30,50),(60,25)\") instead of min/max."
            )
    if "values" in spec and spec["values"] is not None:
        values = spec["values"]
        if not isinstance(values, list):
            raise ValueError(f"Sweep values for {name} must be a list.")
        if not values:
            raise ValueError(f"Sweep values for {name} are empty.")
        if len(values) > MAX_VALUES_PER_PARAM:
            raise ValueError(f"Sweep values for {name} have {len(values)} entries; at most {MAX_VALUES_PER_PARAM}.")
        return list(values)

    missing = [k for k in ("min", "max") if spec.get(k) is None]
    if missing:
        raise ValueError(
            f"Sweep range for {name} needs both min and max (missing {', '.join(missing)}), or a values list."
        )
    # Time-range expansion (e.g. {"min": "09:45", "max": "10:15", "increment": 5})
    if isinstance(spec.get("min"), str) or isinstance(spec.get("max"), str):
        from ..param_catalog import TIME_PARAMS
        from ..signals.schedule import format_clock, parse_clock_time

        if name in TIME_PARAMS:
            lo_m = parse_clock_time(spec["min"])
            hi_m = parse_clock_time(spec["max"])
            if lo_m is None or hi_m is None:
                raise ValueError(
                    f"Sweep range for {name} must use valid session times (09:31-15:59 ET) for min and max."
                )
            raw_step = spec.get("increment") if spec.get("increment") is not None else spec.get("step", 1)
            try:
                step_f = float(raw_step)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Sweep increment for {name} must be a positive whole number of minutes.") from exc
            if not math.isfinite(step_f) or step_f <= 0 or step_f != int(step_f):
                raise ValueError(f"Sweep increment for {name} must be a positive whole number of minutes.")
            step_m = int(step_f)
            if lo_m > hi_m:
                raise ValueError(f"Sweep range for {name} has min {spec['min']} greater than max {spec['max']}.")
            count = (hi_m - lo_m) // step_m + 1
            if count > MAX_VALUES_PER_PARAM:
                raise ValueError(
                    f"Sweep range for {name} expands to {count} values; at most {MAX_VALUES_PER_PARAM}. "
                    f"Use a larger increment."
                )
            return [format_clock(lo_m + i * step_m) for i in range(count)]

    try:
        lo = float(spec["min"])
        hi = float(spec["max"])
        raw_step = spec.get("increment") if spec.get("increment") is not None else spec.get("step")
        step = float(raw_step if raw_step is not None else 1)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Sweep range for {name} must use numbers for min, max and increment.") from exc
    if not all(math.isfinite(v) for v in (lo, hi, step)):
        raise ValueError(f"Sweep range for {name} must use finite numbers.")
    if step <= 0:
        raise ValueError(f"Sweep increment for {name} must be greater than zero.")
    if lo > hi:
        raise ValueError(f"Sweep range for {name} has min {spec['min']} greater than max {spec['max']}.")
    count = int(math.floor((hi - lo) / step + 1e-9)) + 1
    if count > MAX_VALUES_PER_PARAM:
        raise ValueError(
            f"Sweep range for {name} expands to {count} values (min {spec['min']}, max {spec['max']}, "
            f"increment {step:g}); at most {MAX_VALUES_PER_PARAM}. Use a larger increment."
        )
    return [canonical_value(lo + i * step) for i in range(count)]


class GridSearchOptimizer(Optimizer):
    """Every candidate (budget >= space) or a seeded uniform random sample."""

    name = "grid"
    #: Kept for callers that read the class attribute.
    MAX_TRIALS_CAP = MAX_TRIAL_BUDGET

    def __init__(
        self,
        seed: Optional[int] = None,
        *,
        param_overrides: Optional[dict[str, Any]] = None,
        override_only: bool = True,
    ):
        """``param_overrides``/``override_only`` only serve the counting helpers
        kept for older callers (:meth:`estimate_total_combinations`); sweeps
        are planned by ``OptimizerManager.plan_sweep``, which passes the space
        to :meth:`optimize`.
        """
        super().__init__()
        self.seed = 0 if seed is None else int(seed)
        if not override_only:
            raise ValueError(
                "override_only=False (sweeping catalog defaults) is no longer supported: "
                "list the swept parameters in param_overrides / grid_params."
            )
        self.param_overrides = dict(param_overrides or {})

    # -- counting helpers kept for older callers (UI tests) -----------------

    def _values_for_param(self, name: str, definition: Any, override: Any) -> list[Any]:
        """Values one ``grid_params`` entry expands to; ``[]`` when it is invalid.

        Same expansion as the sweep itself (:func:`expand_range`), which
        raises for invalid ranges instead.
        """
        try:
            return expand_range(name, override)
        except ValueError:
            return []

    def estimate_total_combinations(self, strategy_ids: Sequence[str] = ()) -> int:
        """Grid size of ``param_overrides`` (0 when there is nothing to sweep)."""
        if not self.param_overrides:
            return 0
        total = 1
        for name, override in self.param_overrides.items():
            total *= len(self._values_for_param(name, None, override))
        return total

    def candidates(self, space: ParamSpace, budget: int) -> Iterator[dict[str, Any]]:
        """Exactly the candidates :meth:`optimize` evaluates for ``budget``, in order.

        The whole grid in row-major order when the budget covers the space,
        otherwise a uniform sample without replacement drawn from
        ``random.Random(seed)``. The sweep plan preview walks the same
        iterator, so its counts describe the candidates the launch evaluates.
        """
        budget = max(0, min(int(budget), space.size))
        if budget >= space.size:
            return space.iter_all()
        return iter(space.sample(random.Random(self.seed), budget))

    def trial_bounds(self, space: ParamSpace, budget: int) -> tuple[int, int]:
        """A grid always evaluates its whole budget (unless cancelled)."""
        budget = max(0, min(int(budget), space.size))
        return budget, budget

    async def optimize(
        self,
        space: ParamSpace,
        objectives: Sequence[dict[str, str]],
        budget: int,
        evaluate: EvaluationCallback,
        *,
        concurrency: int = 1,
        progress_callback: Optional[ProgressCallback] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> list[dict[str, Any]]:
        budget = max(0, min(int(budget), space.size))
        # One sliding window over the whole budget (at most MAX_TRIAL_BUDGET
        # candidates): a slow backtest never idles the other slots. Results
        # are recorded in candidate order; nothing starts after a cancel.
        items = [(params, {"trial_number": number})
                 for number, params in enumerate(self.candidates(space, budget), start=1)]

        def record(index: int, values) -> None:
            params, meta = items[index]
            self._record(params, values, meta)
            if progress_callback:
                progress_callback(index + 1, budget)

        await evaluate_concurrently(evaluate, items, max(1, int(concurrency)), cancel_event, on_result=record)
        return self.results
