"""Abstract base class for parameter optimizers."""

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Any, Optional


EvaluationCallback = Callable[[dict[str, Any]], Awaitable[Optional[float]]]
ProgressCallback = Callable[[int, int], None]


class Optimizer(ABC):
    """Abstract base class for parameter optimization algorithms.
    
    Optimizers explore the parameter space to find optimal values
    for a given objective metric.
    """

    @abstractmethod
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
        """Run the optimization.
        
        Args:
            strategy_ids: List of strategy UUIDs to optimize
            objective_metric: Metric to optimize (e.g., "total_pnl")
            objective_direction: "maximize" or "minimize"
            budget_pct: Budget as percentage of total grid (for grid search)
            concurrency: Max concurrent API requests
            progress_callback: Callback for progress updates
            evaluation_callback: Async callback that runs a backtest and returns
                its objective score. Failed evaluations return None.
        
        Returns:
            List of parameter combinations with their objective scores
        """
        pass

    @abstractmethod
    def get_param_space(self, strategy_ids: list[str]) -> dict[str, list[Any]]:
        """Get the parameter search space.
        
        Args:
            strategy_ids: Strategy UUIDs
        
        Returns:
            Dictionary mapping parameter names to lists of possible values
        """
        pass

    @abstractmethod
    def estimate_total_combinations(self, strategy_ids: list[str]) -> int:
        """Estimate total number of parameter combinations.
        
        Args:
            strategy_ids: Strategy UUIDs
        
        Returns:
            Total number of combinations
        """
        pass