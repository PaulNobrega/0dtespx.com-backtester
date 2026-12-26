"""Genetic algorithm over a :class:`ParamSpace` (single- or multi-objective).

Design (generational GA with an elite archive):

* Generation 1 is ``population_size`` distinct random candidates.
* Every later generation is ``population_size`` *new* candidates (never one
  already evaluated) bred from a parent pool = the previous generation plus
  the ``elitism_size`` best candidates evaluated so far. Elites therefore keep
  breeding without spending budget on re-evaluation; ``elitism_size`` is
  clamped to ``population_size - 1``.
* Parents are chosen by tournament. Single objective: higher oriented fitness
  wins (the objective negated when minimising). Two or more objectives:
  NSGA-II ordering, lower Pareto rank first, then larger crowding distance.
* Uniform crossover; mutation moves an ordered (numeric or clock-time) gene to a nearby
  value and resets a categorical gene to a different value.
* A failed candidate (``None`` values) ranks below every successful one; its
  result row keeps ``objective_score=None`` (no sentinel scores).
* Stops at the trial budget, after ``generations``, when the space has no
  unseen candidate left, or on cancel. All randomness comes from
  ``random.Random(seed)``.
"""

from __future__ import annotations

import asyncio
import math
import random
from typing import Any, Optional, Sequence

from . import pareto
from .base import EvaluationCallback, Optimizer, ProgressCallback, evaluate_concurrently, is_cancelled
from .params import default_population
from .space import ParamSpace

Genome = tuple[int, ...]


class GeneticOptimizer(Optimizer):
    """Fitness-driven genetic search; see the module docstring."""

    name = "genetic"

    def __init__(
        self,
        population_size: Optional[int] = None,
        generations: Optional[int] = None,
        crossover_rate: float = 0.8,
        mutation_rate: float = 0.1,
        elitism_size: int = 2,
        tournament_size: int = 3,
        seed: Optional[int] = None,
    ):
        super().__init__()
        if population_size is not None and population_size < 2:
            raise ValueError("Genetic population_size must be at least 2.")
        if generations is not None and generations < 1:
            raise ValueError("Genetic generations must be at least 1.")
        if not 0 <= crossover_rate <= 1 or not 0 <= mutation_rate <= 1:
            raise ValueError("Genetic crossover_rate and mutation_rate must be between 0 and 1.")
        if elitism_size < 0 or tournament_size < 1:
            raise ValueError("Genetic elitism_size must be non-negative and tournament_size at least 1.")
        self.population_size = population_size
        self.generations = generations
        self.crossover_rate = crossover_rate
        self.mutation_rate = mutation_rate
        self.elitism_size = elitism_size
        self.tournament_size = tournament_size
        self.seed = seed
        self.rng = random.Random(seed)
        self.generations_run = 0

    # -- fitness ----------------------------------------------------------

    def _rank_keys(
        self, keys: Sequence[Genome], fitness: dict[Genome, Optional[list[float]]], objectives
    ) -> dict[Genome, tuple]:
        """Sort key per genome: smaller is better."""
        points = [pareto.orient(fitness[k], objectives) for k in keys]
        order: dict[Genome, tuple] = {}
        if len(objectives) == 1:
            for k, p in zip(keys, points):
                order[k] = (0, -p[0]) if p is not None else (1, 0.0)
            return order
        fronts = pareto.non_dominated_sort_points(points)
        for rank, front in enumerate(fronts):
            crowd = pareto.crowding_distance(front, points)
            for i in front:
                order[keys[i]] = (0, rank, -crowd[i])
        for k, p in zip(keys, points):
            if p is None:
                order[k] = (1, math.inf, 0.0)
        return order

    def _tournament(self, pool: Sequence[Genome], order: dict[Genome, tuple]) -> Genome:
        size = min(self.tournament_size, len(pool))
        contenders = self.rng.sample(list(pool), size)
        return min(contenders, key=lambda g: (order[g], g))

    # -- variation --------------------------------------------------------

    def _mutate_gene(self, index: int, n: int, ordered: bool) -> int:
        if n <= 1:
            return index
        if ordered:
            reach = max(1, n // 10)
            step = self.rng.randint(1, reach) * self.rng.choice((-1, 1))
            return min(n - 1, max(0, index + step))
        choice = self.rng.randrange(n - 1)
        return choice if choice < index else choice + 1

    def _child(self, a: Genome, b: Genome, space: ParamSpace) -> Genome:
        genes = []
        crossover = self.rng.random() < self.crossover_rate
        for i, name in enumerate(space.names):
            gene = (a if not crossover or self.rng.random() < 0.5 else b)[i]
            if self.rng.random() < self.mutation_rate:
                gene = self._mutate_gene(gene, len(space.values[name]), space.ordered[name])
            genes.append(gene)
        return tuple(genes)

    def _random_unseen(self, space: ParamSpace, excluded: set[Genome], count: int) -> list[Genome]:
        keys = {space.key(space.params_at(g)) for g in excluded}
        out: list[Genome] = []
        while len(out) < count:
            params = space.random_unseen(self.rng, keys)
            if params is None:
                break
            genome = space.indices_of(params)
            keys.add(space.key(params))
            out.append(genome)
        return out

    # -- loop -------------------------------------------------------------

    def effective_population(self, budget: int) -> int:
        """Population :meth:`optimize` uses for ``budget`` (see the module docstring)."""
        return min(self.population_size or default_population(budget), max(1, budget))

    def trial_bounds(self, space: ParamSpace, budget: int) -> tuple[int, int]:
        """Generation 1 evaluates one population and every later one a full
        population of new children, so the search evaluates
        ``min(budget, population * generations)`` candidates (the budget when
        ``generations`` is unset). Short generations are topped up with
        random unseen candidates; in a space above
        ``ParamSpace.random_unseen``'s enumeration limit that top-up is random
        draws, whose failure (a smaller count) is vanishingly unlikely for
        budgets up to MAX_TRIAL_BUDGET."""
        budget = max(0, min(int(budget), space.size))
        if self.generations is None:
            return budget, budget
        most = min(budget, self.effective_population(budget) * int(self.generations))
        return most, most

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
        population_size = self.effective_population(budget)
        self.population_size = population_size
        elitism = max(0, min(self.elitism_size, population_size - 1))
        self.elitism_size = elitism
        width = max(1, int(concurrency))

        fitness: dict[Genome, Optional[list[float]]] = {}
        population = [space.unravel(i) for i in self.rng.sample(range(space.size), population_size)]
        generation = 0
        while population and len(fitness) < budget:
            if is_cancelled(cancel_event):
                break
            if self.generations is not None and generation >= self.generations:
                break
            generation += 1
            self.generations_run = generation
            todo = [g for g in population if g not in fitness][: budget - len(fitness)]
            items = []
            for offset, genome in enumerate(todo):
                meta = {"trial_number": len(fitness) + offset + 1, "generation": generation}
                items.append((space.params_at(genome), meta))

            def record(index: int, result) -> None:
                params, meta = items[index]
                fitness[space.indices_of(params)] = result
                self._record(params, result, meta)
                if progress_callback:
                    progress_callback(len(fitness), budget)

            # The whole generation through one sliding window: a slow backtest
            # never idles the other slots (the barrier is between generations).
            await evaluate_concurrently(evaluate, items, width, cancel_event, on_result=record)
            if len(fitness) >= budget or is_cancelled(cancel_event):
                break

            archive = list(fitness)
            order = self._rank_keys(archive, fitness, objectives)
            elites = sorted(archive, key=lambda g: (order[g], g))[:elitism]
            pool = list(dict.fromkeys([g for g in population if g in fitness] + elites))
            if not pool:
                break
            size = min(population_size, budget - len(fitness))
            children: list[Genome] = []
            chosen: set[Genome] = set()
            attempts = 0
            while len(children) < size and attempts < size * 50 + 100:
                attempts += 1
                child = self._child(self._tournament(pool, order), self._tournament(pool, order), space)
                if child not in fitness and child not in chosen:
                    chosen.add(child)
                    children.append(child)
            if len(children) < size:
                children.extend(self._random_unseen(space, set(fitness) | chosen, size - len(children)))
            population = children
            await asyncio.sleep(0)

        if progress_callback and len(fitness) < budget:
            progress_callback(len(fitness), len(fitness))
        return self.results
