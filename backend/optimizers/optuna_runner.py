"""Optuna TPE optimizer."""

import asyncio
import itertools
import json
import math
import random
import time
from typing import Any, Optional

import optuna

from .base import EvaluationCallback, Optimizer, ProgressCallback
from .grid import GridSearchOptimizer


class OptunaOptimizer(Optimizer):
    """Optuna TPE optimizer over the selected finite parameter ranges."""

    MAX_TRIALS_CAP = 5000

    def __init__(
        self,
        n_trials: Optional[int] = None,
        timeout: Optional[int] = None,
        sampler_params: Optional[dict[str, Any]] = None,
        param_overrides: Optional[dict[str, Any]] = None,
        override_only: bool = False,
        cancel_event: Optional[asyncio.Event] = None,
    ):
        if n_trials is not None and n_trials < 1:
            raise ValueError("Optuna n_trials must be at least 1.")
        if timeout is not None and timeout < 1:
            raise ValueError("Optuna timeout must be at least 1 second.")
        self.n_trials = n_trials
        self.timeout = timeout
        self.sampler_params = sampler_params or {}
        self.param_overrides = param_overrides or {}
        self.override_only = override_only
        self.cancel_event = cancel_event
        self.study: Optional[optuna.Study] = None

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

        requested = self.n_trials or max(1, math.ceil(total_combinations * budget_pct / 100))
        n_trials = min(requested, self.MAX_TRIALS_CAP, total_combinations)
        if total_combinations <= self.MAX_TRIALS_CAP:
            combinations = [
                dict(zip(param_space, values))
                for values in itertools.product(*param_space.values())
            ]
        else:
            sampler = GridSearchOptimizer()
            combinations = list(sampler._sample_combinations(param_space, self.MAX_TRIALS_CAP))
        remaining = {
            self._candidate_key(candidate): candidate
            for candidate in combinations
        }
        direction = (
            optuna.study.StudyDirection.MAXIMIZE
            if objective_direction == "maximize"
            else optuna.study.StudyDirection.MINIMIZE
        )
        self.study = optuna.create_study(
            direction=direction,
            sampler=optuna.samplers.TPESampler(**self.sampler_params),
        )

        results: list[dict[str, Any]] = []
        seen_scores: dict[str, float] = {}
        started = time.monotonic()
        attempts = 0
        while len(results) < n_trials:
            if self.cancel_event is not None and self.cancel_event.is_set():
                break
            if self.timeout is not None and time.monotonic() - started >= self.timeout:
                break

            attempts += 1
            if attempts > n_trials * 20:
                break
            trial = self.study.ask()
            params = {
                name: trial.suggest_categorical(name, list(values))
                for name, values in param_space.items()
            }
            key = self._candidate_key(params)
            if key in seen_scores:
                self.study.tell(trial, seen_scores[key])
                if remaining:
                    replacement = random.choice(list(remaining.values()))
                    self.study.enqueue_trial(replacement)
                continue

            remaining.pop(key, None)
            score = await evaluation_callback(params) if evaluation_callback else 0.0
            failed = score is None
            tell_score = score
            if failed:
                tell_score = -1e100 if objective_direction == "maximize" else 1e100
            self.study.tell(trial, float(tell_score))
            seen_scores[key] = float(tell_score)
            results.append({
                "params": params,
                "objective_score": score,
                "status": "failed" if failed else ("completed" if evaluation_callback else "pending"),
                "trial_number": trial.number + 1,
            })
            if progress_callback:
                progress_callback(len(results), n_trials)
            if len(results) % 50 == 0:
                await asyncio.sleep(0)

        if progress_callback and len(results) < n_trials:
            progress_callback(len(results), len(results))
        return results

    def _candidate_key(self, candidate: dict[str, Any]) -> str:
        return json.dumps(candidate, sort_keys=True, separators=(",", ":"), default=str)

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
