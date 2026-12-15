"""Grid search optimizer."""

import asyncio
import itertools
import random
from typing import Any, Optional

from .base import EvaluationCallback, Optimizer, ProgressCallback


class GridSearchOptimizer(Optimizer):
    """Grid search optimizer that tries all parameter combinations.
    
    Generates a Cartesian product of all parameter values and evaluates
    each combination. Supports budget limiting to explore only a percentage
    of the total grid.
    """

    # Cap on the number of trials to keep sweeps practical even when the
    # full grid is enormous (e.g. millions of combinations).
    MAX_TRIALS_CAP = 5000

    def __init__(
        self,
        max_trials: Optional[int] = None,
        cancel_event: Optional[asyncio.Event] = None,
        param_overrides: Optional[dict[str, Any]] = None,
        override_only: bool = False,
    ):
        """Initialize grid search optimizer.

        Args:
            max_trials: Maximum number of trials (overrides budget_pct if set)
            cancel_event: Optional asyncio.Event to signal cooperative cancellation
            param_overrides: Optional per-parameter sweep overrides. Each entry is
                {"min": float, "max": float, "increment": float} and may include
                "values": list. Overrides apply on top of the catalog defaults.
        """
        self.max_trials = max_trials
        self._cancel_event = cancel_event
        self.param_overrides = param_overrides or {}
        self.override_only = override_only

    async def optimize(
        self,
        strategy_ids: list[str],
        objective_metric: str,
        objective_direction: str,
        budget_pct: float,
        concurrency: int,
        progress_callback: Optional[ProgressCallback] = None,
        evaluation_callback: Optional[EvaluationCallback] = None,
    ) -> list[dict[str, Any]]:
        """Run grid search optimization.
        
        Args:
            strategy_ids: List of strategy UUIDs
            objective_metric: Metric to optimize
            objective_direction: "maximize" or "minimize"
            budget_pct: Budget as % of total combinations
            concurrency: Max concurrent API requests
            progress_callback: Progress update callback
        
        Returns:
            List of parameter combinations with objective scores
        """
        # Get parameter space
        param_space = self.get_param_space(strategy_ids)
        if not param_space or any(not values for values in param_space.values()):
            raise ValueError("No valid sweep parameters were provided.")

        # Calculate total combinations first to avoid materializing the full
        # Cartesian product (which can be millions of combinations).
        total_combinations = self.estimate_total_combinations_from_space(param_space)

        # The budget is a percentage of the full grid; the hard cap only truncates
        # grids the user did not deliberately size.
        if total_combinations > 0:
            if self.max_trials:
                budget = min(total_combinations, self.max_trials)
            else:
                budget = max(1, int(total_combinations * budget_pct / 100.0))
            # Never run more than the grid nor more than the platform-safe cap.
            total = min(budget, total_combinations, self.MAX_TRIALS_CAP)
        else:
            total = self.max_trials or self.MAX_TRIALS_CAP
        results = []

        # Evaluate combinations. When the full grid fits in the budget, iterate
        # deterministically; otherwise sample randomly without materializing
        # the whole product. Yield to the event loop periodically so the
        # server stays responsive while a sweep runs.
        if total_combinations <= total:
            iterator = self._generate_combinations(param_space)
        else:
            iterator = self._sample_combinations(param_space, total)

        yielded = 0
        for params in iterator:
            # Check for cancellation (cooperative)
            if self._cancel_event is not None and self._cancel_event.is_set():
                break

            objective_score = None
            if evaluation_callback is not None:
                objective_score = await evaluation_callback(params)
            result = {
                "params": params,
                "objective_score": objective_score,
                "status": (
                    "pending" if evaluation_callback is None
                    else ("completed" if objective_score is not None else "failed")
                ),
            }
            results.append(result)
            yielded += 1

            if progress_callback:
                progress_callback(yielded, total)

            # Yield to the event loop every 50 evaluations to keep the
            # server responsive during long-running sweeps.
            if yielded % 50 == 0:
                await asyncio.sleep(0)

        return results

    def estimate_total_combinations_from_space(self, param_space: dict[str, list[Any]]) -> int:
        """Calculate Cartesian product size for a parameter space.

        Args:
            param_space: Dictionary of parameter names to value lists

        Returns:
            Total number of combinations
        """
        if not param_space:
            return 0

        total = 1
        for values in param_space.values():
            total *= len(values)

        return total

    def _sample_combinations(self, param_space: dict[str, list[Any]], budget: int):
        """Yield up to `budget` random combinations without materializing the
        full Cartesian product.

        Args:
            param_space: Dictionary of parameter names to value lists
            budget: Maximum number of combinations to yield

        Yields:
            Dictionary of parameter values for each combination
        """
        param_names = list(param_space.keys())
        param_values = [param_space[name] for name in param_names]
        lengths = [len(v) for v in param_values]

        seen = set()
        yielded = 0
        max_attempts = budget * 10 + 1000

        for _ in range(max_attempts):
            if yielded >= budget:
                return
            indices = tuple(random.randrange(length) for length in lengths)
            if indices in seen:
                continue
            seen.add(indices)
            yielded += 1
            yield dict(zip(param_names, (param_values[i][j] for i, j in enumerate(indices))))

    def get_param_space(self, strategy_ids: list[str]) -> dict[str, list[Any]]:
        """Get parameter search space for grid search.

        Starts from the catalog sweepable parameters, then applies any
        user-supplied per-parameter overrides (min/max/increment or explicit
        values) passed via param_overrides.

        Args:
            strategy_ids: Strategy UUIDs

        Returns:
            Dictionary of parameter names to value lists
        """
        # When the caller supplied explicit ranges, use ONLY those ranges.
        # Otherwise fall back to the catalog sweepable parameters.
        param_space = {}
        if self.override_only and self.param_overrides:
            for param_name, override in self.param_overrides.items():
                values = self._values_for_param(param_name, {}, override)
                if values:
                    param_space[param_name] = values
            return param_space

        # Import here to avoid circular dependency
        from ..param_catalog import get_sweepable_params

        sweepable = get_sweepable_params()

        for param_name, param_def in sweepable.items():
            values = self._values_for_param(param_name, param_def)
            if values:
                param_space[param_name] = values

        # Add override params that are not sweepable in the catalog
        for param_name, override in self.param_overrides.items():
            if param_name in param_space:
                continue
            values = self._values_for_param(param_name, {}, override)
            if values:
                param_space[param_name] = values

        return param_space

    def _values_for_param(
        self, param_name: str, param_def: dict[str, Any], override: Optional[dict[str, Any]] = None
    ) -> list[Any]:
        """Build the value list for one parameter, applying overrides.

        Args:
            param_name: Parameter name
            param_def: Catalog definition (may be empty for override-only params)
            override: Optional {"min", "max", "increment", "values"} override

        Returns:
            List of values to sweep
        """
        if override is None:
            override = {}
        elif not isinstance(override, dict):
            raise ValueError(f"Sweep range for {param_name} must be an object.")

        # Explicit discrete values win
        if "values" in override:
            values = override["values"]
            if not isinstance(values, list):
                raise ValueError(f"Sweep values for {param_name} must be a list.")
            if not values:
                return []
            return list(values)
        if param_def.get("sweep_values"):
            return list(param_def["sweep_values"])

        min_val = override.get("min", param_def.get("sweep_min"))
        max_val = override.get("max", param_def.get("sweep_max"))
        if min_val is None or max_val is None:
            return []

        step = float(override.get("increment", param_def.get("sweep_step", 1.0)) or 0)
        if step <= 0:
            raise ValueError(f"Sweep increment for {param_name} must be greater than zero.")

        values = []
        current = float(min_val)
        max_f = float(max_val)
        step_f = float(step)
        # Guard against pathological grids
        guard = 0
        while current <= max_f + 1e-9 and guard < 10000:
            values.append(round(current, 10))
            current += step_f
            guard += 1

        return values

    def estimate_total_combinations(self, strategy_ids: list[str]) -> int:
        """Estimate total number of parameter combinations.
        
        Args:
            strategy_ids: Strategy UUIDs
        
        Returns:
            Total number of combinations
        """
        param_space = self.get_param_space(strategy_ids)
        
        if not param_space:
            return 0
        
        # Calculate Cartesian product size
        total = 1
        for values in param_space.values():
            total *= len(values)
        
        return total

    def _generate_combinations(self, param_space: dict[str, list[Any]]):
        """Generate all parameter combinations.
        
        Args:
            param_space: Dictionary of parameter names to value lists
        
        Yields:
            Dictionary of parameter values for each combination
        """
        if not param_space:
            yield {}
            return
        
        param_names = list(param_space.keys())
        param_values = [param_space[name] for name in param_names]
        
        for combination in itertools.product(*param_values):
            yield dict(zip(param_names, combination))