"""Optuna optimizers: TPE (single- or multi-objective) and NSGA-II (``pareto``).

Search-space encoding
---------------------
* Ordered parameters (numbers, and session clock times by minute; see
  :class:`~backend.optimizers.space.ParamSpace`) are sampled as an integer
  *index* into their sorted value list (``suggest_int("<name>__idx", 0,
  n-1)``), so TPE and NSGA-II see neighbouring values as neighbours instead
  of unrelated categories.
* Categorical parameters (weekday sets, method names, booleans) use
  ``suggest_categorical("<name>__cat", [0..n-1])`` over value indices, which
  also covers list-valued choices Optuna cannot store directly.
* Single-value parameters are constants and are not sampled.

Loop
----
TPE: trials are asked in batches of ``concurrency``. A proposal that repeats
an evaluated candidate is told the cached result again (failed ones as
``TrialState.FAIL``) and a seeded random unseen candidate is enqueued in its
place, so the budget always counts distinct candidates.

NSGA-II (``pareto``): each batch is the rest of the current generation, so
a generation holds ``population_size`` evaluated candidates whatever the
concurrency (asking more before telling would stamp them all into one
generation), and its candidates run through a sliding window of
``concurrency``. A proposal that repeats a known candidate is told ``FAIL``
(it never fills a generation slot) and replaced by a random unseen candidate
that is stamped into the current generation, so it can be a parent like any
other member.

Failed evaluations are told as ``FAIL`` (never as a fake score). The sampler
and the replacement RNG share the request's seed.
"""

from __future__ import annotations

import asyncio
import random
import time
import warnings
from typing import Any, Callable, Optional, Sequence

import optuna
from optuna.trial import TrialState

from .base import EvaluationCallback, Optimizer, ProgressCallback, evaluate_concurrently, is_cancelled
from .params import default_population
from .space import ParamSpace

optuna.logging.set_verbosity(optuna.logging.WARNING)


class OptunaOptimizer(Optimizer):
    """Ask/tell Optuna search over a :class:`ParamSpace`.

    ``sampler``: ``"tpe"`` (default) or ``"nsga2"`` (multi-objective Pareto
    search; ``population_size`` defaults to :func:`default_population`).
    """

    name = "optuna"

    def __init__(
        self,
        seed: Optional[int] = None,
        timeout_s: Optional[float] = None,
        sampler: str = "tpe",
        population_size: Optional[int] = None,
        clock: Optional[Callable[[], float]] = None,
    ):
        super().__init__()
        if sampler not in ("tpe", "nsga2"):
            raise ValueError(f"Unknown Optuna sampler {sampler!r}")
        if timeout_s is not None and timeout_s <= 0:
            raise ValueError("Optuna timeout_s must be positive.")
        if population_size is not None and population_size < 2:
            raise ValueError("NSGA-II population_size must be at least 2.")
        self.seed = seed
        self.timeout_s = timeout_s
        self.sampler_name = sampler
        self.population_size = population_size
        self.clock = clock or time.monotonic
        self.study: Optional[optuna.Study] = None
        self.front_trial_numbers: list[int] = []

    # -- encoding ---------------------------------------------------------

    @staticmethod
    def _dist_name(space: ParamSpace, name: str) -> str:
        return f"{name}__idx" if space.ordered[name] else f"{name}__cat"

    def _suggest(self, trial: optuna.Trial, space: ParamSpace) -> dict[str, Any]:
        params = {}
        for name in space.names:
            values = space.values[name]
            if len(values) == 1:
                params[name] = values[0]
                continue
            dist = self._dist_name(space, name)
            if space.ordered[name]:
                index = trial.suggest_int(dist, 0, len(values) - 1)
            else:
                index = trial.suggest_categorical(dist, list(range(len(values))))
            params[name] = values[index]
        return params

    def _enqueue(self, params: dict[str, Any], space: ParamSpace) -> None:
        indices = space.indices_of(params)
        fixed = {
            self._dist_name(space, name): index
            for name, index in zip(space.names, indices)
            if len(space.values[name]) > 1
        }
        if fixed:
            self.study.enqueue_trial(fixed, skip_if_exists=False)

    def _stamp_generation(self, trial: optuna.Trial) -> None:
        """Make sure NSGA-II has given ``trial`` its generation.

        A sampled trial is stamped when its parameters are drawn; an enqueued
        one (a replacement, every parameter fixed) never reaches the sampler,
        so without this it would belong to no generation and could never be
        a parent. A trial that already has its generation keeps it.
        """
        sampler = self.study.sampler
        stamp = getattr(sampler, "get_trial_generation", None)
        if callable(stamp):
            stamp(self.study, self.study._storage.get_trial(trial._trial_id))

    def _make_study(self, objectives: Sequence[dict[str, str]], budget: int, concurrency: int) -> optuna.Study:
        directions = [o["direction"] for o in objectives]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # experimental-feature notices
            if self.sampler_name == "nsga2":
                population = self.population_size or default_population(budget)
                self.population_size = population
                sampler = optuna.samplers.NSGAIISampler(population_size=population, seed=self.seed)
            else:
                sampler = optuna.samplers.TPESampler(seed=self.seed, constant_liar=concurrency > 1)
        if len(directions) == 1:
            return optuna.create_study(direction=directions[0], sampler=sampler)
        return optuna.create_study(directions=directions, sampler=sampler)

    # -- loop -------------------------------------------------------------

    def trial_bounds(self, space: ParamSpace, budget: int) -> tuple[int, int]:
        """Every trial is a distinct candidate and a repeated proposal is
        replaced, so the study runs its whole budget; with ``timeout_s`` it may
        stop after any number of trials."""
        budget = max(0, min(int(budget), space.size))
        return (0 if self.timeout_s is not None else budget), budget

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
        if not objectives:
            raise ValueError("At least one objective is required.")
        budget = max(0, min(int(budget), space.size))
        width = max(1, int(concurrency))
        multi = len(objectives) > 1
        self.study = self._make_study(objectives, budget, width)
        rng = random.Random(self.seed)
        # NSGA-II: batches follow its generations (module docstring, "Loop").
        population = self.population_size if self.sampler_name == "nsga2" else None
        generation_done = 0  # NSGA-II: evaluated members of the current generation

        seen: dict[str, Optional[list[float]]] = {}
        started = self.clock()
        attempts = 0
        max_attempts = budget * 20 + 100

        def timed_out() -> bool:
            return self.timeout_s is not None and self.clock() - started >= self.timeout_s

        def tell(trial: optuna.Trial, values: Optional[list[float]]) -> None:
            if values is None:
                self.study.tell(trial, state=TrialState.FAIL)
            else:
                self.study.tell(trial, list(values) if multi else values[0])

        def replace() -> None:
            replacement = space.random_unseen(rng, set(seen) | pending_keys)
            if replacement is not None:
                self._enqueue(replacement, space)

        pending_keys: set[str] = set()
        while len(seen) < budget:
            if is_cancelled(cancel_event) or timed_out():
                break
            if len(seen) >= space.size or attempts >= max_attempts:
                break

            batch: list[tuple[optuna.Trial, str, dict[str, Any]]] = []
            repeats: list[tuple[optuna.Trial, str]] = []
            pending_keys = set()
            if population is not None:
                if generation_done >= population:
                    generation_done = 0  # the asks below open the next generation
                want = min(population - generation_done, budget - len(seen))
            else:
                want = min(width, budget - len(seen))
            while len(batch) < want and attempts < max_attempts:
                attempts += 1
                trial = self.study.ask()
                params = self._suggest(trial, space)
                key = space.key(params)
                if population is not None:
                    if key in seen or key in pending_keys:
                        # A repeat is no new member: it must not fill a slot of the generation.
                        self.study.tell(trial, state=TrialState.FAIL)
                        replace()
                        continue
                    self._stamp_generation(trial)  # an enqueued replacement joins the generation too
                elif key in seen:
                    tell(trial, seen[key])
                    replace()
                    continue
                elif key in pending_keys:
                    repeats.append((trial, key))
                    replace()
                    continue
                pending_keys.add(key)
                batch.append((trial, key, params))
            if not batch:
                for trial, key in repeats:
                    tell(trial, seen.get(key))
                continue

            items = [
                (params, {"trial_number": len(seen) + offset + 1})
                for offset, (_trial, _key, params) in enumerate(batch)
            ]
            if population is not None:
                # One generation through a sliding window; a timeout or cancel
                # starts nothing more of it (unstarted trials are failed below).
                stop = asyncio.Event()

                async def evaluate_member(params: dict[str, Any], meta: dict[str, Any]):
                    values = await evaluate(params, meta)
                    if is_cancelled(cancel_event) or timed_out():
                        stop.set()
                    return values

                results = await evaluate_concurrently(evaluate_member, items, width, stop)
            else:
                results = await evaluate_concurrently(evaluate, items, width)
            for (trial, key, params), (_params, meta), values in zip(batch, items, results):
                seen[key] = values
                tell(trial, values)
                if values is not None:
                    generation_done += 1
                self._record(params, values, {**meta, "optuna_trial": trial.number})
                if progress_callback:
                    progress_callback(len(seen), budget)
            for trial, key in repeats:
                tell(trial, seen.get(key))
            pending_keys = set()
            if len(results) < len(batch):
                break
            await asyncio.sleep(0)

        # Abandon trials that were asked but never told (cancel/timeout paths).
        for trial in self.study.get_trials(deepcopy=False, states=(TrialState.RUNNING,)):
            self.study.tell(trial.number, state=TrialState.FAIL)
        if multi:
            self.front_trial_numbers = [t.number for t in self.study.best_trials]
        if progress_callback and len(seen) < budget:
            progress_callback(len(seen), len(seen))
        return self.results
