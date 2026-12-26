"""Common optimizer interface.

The manager builds the search space (:class:`~backend.optimizers.space.ParamSpace`)
and the trial budget; an optimizer only decides *which* candidates to evaluate
and in which order.

Evaluation contract
-------------------
``evaluate(params, meta)`` is an async callable returning the candidate's
objective values (a list in the order of ``objectives``, in metric units) or
``None`` when the candidate failed or a value is unavailable. ``meta`` carries
``trial_number`` (1-based evaluation order within this optimizer) and, for the
GA, ``generation``. The optimizer never evaluates the same candidate twice.

Concurrency
-----------
Up to ``concurrency`` evaluations run at the same time (each is one platform
backtest), as a sliding window (:func:`evaluate_concurrently`): the next
candidate starts as soon as any slot is free. A grid streams its whole budget
through the window, the GA each generation, Optuna each batch of asked
trials. Results are consumed in a deterministic order, so a seeded run is
reproducible for ``concurrency == 1``.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Any, Optional, Sequence

from .space import ParamSpace

ObjectiveValues = Optional[list[float]]
EvaluationCallback = Callable[[dict[str, Any], dict[str, Any]], Awaitable[ObjectiveValues]]
ProgressCallback = Callable[[int, int], None]


async def evaluate_concurrently(
    evaluate: EvaluationCallback,
    items: Sequence[tuple[dict[str, Any], dict[str, Any]]],
    concurrency: int,
    cancel_event: Optional[asyncio.Event] = None,
    on_result: Optional[Callable[[int, ObjectiveValues], None]] = None,
) -> list[ObjectiveValues]:
    """Evaluate ``(params, meta)`` pairs with at most ``concurrency`` in flight.

    A sliding window: items start in input order, and the next one starts as
    soon as any slot is free (one slow evaluation never holds the others
    back). Results come back in input order; ``on_result(index, values)`` is
    called in input order as soon as an item and every item before it are
    done. Once ``cancel_event`` is set no further item starts, and the result
    list covers only the items that started (a prefix of ``items``). If one
    evaluation raises, the others are cancelled and the exception propagates
    (candidate failures are reported as ``None`` by the manager, so an
    exception means the sweep must stop).
    """
    if not items:
        return []
    results: list[ObjectiveValues] = [None] * len(items)
    finished = [False] * len(items)
    started = reported = 0

    def report() -> None:
        nonlocal reported
        while reported < started and finished[reported]:
            if on_result is not None:
                on_result(reported, results[reported])
            reported += 1

    async def worker() -> None:
        nonlocal started
        while started < len(items) and not is_cancelled(cancel_event):
            i = started
            started += 1
            params, meta = items[i]
            results[i] = await evaluate(params, meta)
            finished[i] = True
            report()
            # Yield between candidates: a run of cache hits never awaits
            # anything, and must not stall the server or miss a cancel.
            await asyncio.sleep(0)

    width = max(1, min(int(concurrency), len(items)))
    if width == 1:
        await worker()
    else:
        try:
            async with asyncio.TaskGroup() as group:
                for _ in range(width):
                    group.create_task(worker())
        except BaseExceptionGroup as group_error:  # unwrap: callers expect the original error
            first = group_error.exceptions[0]
            raise first from None
    return results[:started]


def is_cancelled(cancel_event: Optional[asyncio.Event]) -> bool:
    return cancel_event is not None and cancel_event.is_set()


class Optimizer(ABC):
    """Search strategy over a finite :class:`ParamSpace`."""

    #: Human-readable name stored with results.
    name = "optimizer"

    def __init__(self) -> None:
        self.results: list[dict[str, Any]] = []

    @abstractmethod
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
        """Evaluate up to ``budget`` distinct candidates of ``space``.

        Returns one row per evaluated candidate:
        ``{"params", "values", "status", "trial_number", ...}`` where
        ``status`` is ``completed`` (values available) or ``failed``.
        """

    def trial_bounds(self, space: ParamSpace, budget: int) -> tuple[int, int]:
        """``(fewest, most)`` candidates :meth:`optimize` evaluates for ``budget``
        when it is not cancelled.

        Used by the sweep plan preview (``POST /api/sweeps/plan``) to bound
        cache hits. The default is the safe ``(0, budget)``; optimizers that
        know their stopping rule narrow it.
        """
        return 0, max(0, min(int(budget), space.size))

    def _record(self, params: dict[str, Any], values: ObjectiveValues, meta: dict[str, Any]) -> dict[str, Any]:
        row = {
            "params": params,
            "values": values,
            "objective_score": values[0] if values else None,
            "status": "completed" if values is not None else "failed",
            **meta,
        }
        self.results.append(row)
        return row
