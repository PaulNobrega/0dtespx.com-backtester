"""Genetic algorithm optimizer."""

import asyncio
import itertools
import json
import math
import random
from typing import Any, Optional

from .base import EvaluationCallback, Optimizer, ProgressCallback
from .grid import GridSearchOptimizer


class GeneticOptimizer(Optimizer):
    """Fitness-driven genetic search over discrete parameter ranges."""

    MAX_TRIALS_CAP = 5000

    def __init__(
        self,
        population_size: int = 50,
        generations: int = 100,
        crossover_rate: float = 0.8,
        mutation_rate: float = 0.1,
        elitism_size: int = 5,
        tournament_size: int = 3,
        param_overrides: Optional[dict[str, Any]] = None,
        override_only: bool = False,
        cancel_event: Optional[asyncio.Event] = None,
    ):
        if population_size < 1 or generations < 1:
            raise ValueError("Genetic population_size and generations must be at least 1.")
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
        self.param_overrides = param_overrides or {}
        self.override_only = override_only
        self.cancel_event = cancel_event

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
        if objective_direction not in {"maximize", "minimize"}:
            raise ValueError(f"Unsupported objective direction: {objective_direction}")

        param_space = self.get_param_space(strategy_ids)
        total_combinations = self.estimate_total_combinations(strategy_ids)
        if not param_space or total_combinations < 1:
            raise ValueError("No valid sweep parameters were provided.")

        trial_budget = min(
            total_combinations,
            self.MAX_TRIALS_CAP,
            self.population_size * self.generations,
            max(1, math.ceil(total_combinations * budget_pct / 100)),
        )
        population_size = min(self.population_size, trial_budget)
        population = self._unique_random_population(param_space, population_size, set())
        results: list[dict[str, Any]] = []
        fitness: dict[str, float] = {}
        candidates: dict[str, dict[str, Any]] = {}
        maximize = objective_direction == "maximize"

        for generation in range(self.generations):
            if self.cancel_event is not None and self.cancel_event.is_set():
                break

            for individual in population:
                key = self._candidate_key(individual)
                if key in fitness:
                    continue
                score = await evaluation_callback(individual) if evaluation_callback else 0.0
                failed = score is None
                if failed:
                    score = -1e100 if maximize else 1e100
                fitness[key] = float(score)
                candidates[key] = individual
                results.append({
                    "params": individual,
                    "objective_score": score,
                    "status": "failed" if failed else ("completed" if evaluation_callback else "pending"),
                    "generation": generation + 1,
                })
                if progress_callback:
                    progress_callback(len(results), trial_budget)
                if len(results) >= trial_budget:
                    break

            if len(results) >= trial_budget:
                break

            ranked_keys = sorted(fitness, key=fitness.get, reverse=maximize)
            if not ranked_keys:
                break
            elites = [candidates[key] for key in ranked_keys[:min(self.elitism_size, population_size)]]
            next_population = list(elites)
            attempts = 0
            while len(next_population) < population_size and attempts < population_size * 50 + 100:
                attempts += 1
                parent_a = self._tournament_parent(ranked_keys, fitness, candidates, maximize)
                parent_b = self._tournament_parent(ranked_keys, fitness, candidates, maximize)
                child = self._make_child(parent_a, parent_b, param_space)
                key = self._candidate_key(child)
                if key not in fitness and all(self._candidate_key(item) != key for item in next_population):
                    next_population.append(child)

            if len(next_population) < population_size:
                additional = self._unique_random_population(
                    param_space,
                    population_size - len(next_population),
                    set(fitness) | {self._candidate_key(item) for item in next_population},
                )
                next_population.extend(additional)
            if not any(self._candidate_key(item) not in fitness for item in next_population):
                break
            population = next_population
            await asyncio.sleep(0)

        return results

    def get_param_space(self, strategy_ids: list[str]) -> dict[str, list[Any]]:
        return GridSearchOptimizer(
            param_overrides=self.param_overrides,
            override_only=self.override_only,
        ).get_param_space(strategy_ids)

    def estimate_total_combinations(self, strategy_ids: list[str]) -> int:
        return GridSearchOptimizer(
            param_overrides=self.param_overrides,
            override_only=self.override_only,
        ).estimate_total_combinations(strategy_ids)

    def _initialize_population(self, param_space: dict[str, list[Any]], size: int) -> list[dict[str, Any]]:
        return [
            {name: random.choice(values) for name, values in param_space.items()}
            for _ in range(size)
        ]

    def _unique_random_population(
        self,
        param_space: dict[str, list[Any]],
        size: int,
        excluded: set[str],
    ) -> list[dict[str, Any]]:
        population: list[dict[str, Any]] = []
        keys = set(excluded)
        for _ in range(size * 50 + 100):
            individual = {name: random.choice(values) for name, values in param_space.items()}
            key = self._candidate_key(individual)
            if key not in keys:
                keys.add(key)
                population.append(individual)
                if len(population) == size:
                    return population

        total = GridSearchOptimizer().estimate_total_combinations_from_space(param_space)
        if total <= self.MAX_TRIALS_CAP:
            for combination in itertools.product(*param_space.values()):
                individual = dict(zip(param_space, combination))
                key = self._candidate_key(individual)
                if key not in keys:
                    keys.add(key)
                    population.append(individual)
                    if len(population) == size:
                        break
        return population

    def _tournament_parent(
        self,
        ranked_keys: list[str],
        fitness: dict[str, float],
        candidate_values: dict[str, dict[str, Any]],
        maximize: bool,
    ) -> dict[str, Any]:
        tournament = random.sample(ranked_keys, min(self.tournament_size, len(ranked_keys)))
        best = min(tournament, key=fitness.get) if not maximize else max(tournament, key=fitness.get)
        return candidate_values[best]

    def _make_child(
        self,
        parent_a: dict[str, Any],
        parent_b: dict[str, Any],
        param_space: dict[str, list[Any]],
    ) -> dict[str, Any]:
        child = {}
        crossover = random.random() < self.crossover_rate
        for name, values in param_space.items():
            value = (parent_a if not crossover or random.random() < 0.5 else parent_b)[name]
            if random.random() < self.mutation_rate:
                value = random.choice(values)
            child[name] = value
        return child

    def _candidate_key(self, candidate: dict[str, Any]) -> str:
        return json.dumps(candidate, sort_keys=True, separators=(",", ":"), default=str)

