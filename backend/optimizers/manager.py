"""Optimizer manager for coordinating sweep execution."""

import asyncio
import hashlib
import json
from typing import Any, Optional

from ..database import get_database
from ..metrics import calculate_all_metrics
from ..param_catalog import normalise_param_name, normalise_param_value
from ..starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client.exceptions import ApiError

from .base import Optimizer
from .genetic_runner import GeneticOptimizer
from .grid import GridSearchOptimizer
from .optuna_runner import OptunaOptimizer


def _is_mock_client(client) -> bool:
    """True when sweeps run against the offline mock (synthetic metrics)."""
    return client is not None and type(client).__name__ == "MockDteSpxClient"


class OptimizerManager:
    """Manages optimizer execution and parameter sweep coordination.
    
    Handles:
    - Creating optimizers based on sweep mode
    - Running sweeps with progress tracking
    - Deduplication via param_hash
    - Caching results in database
    """

    def __init__(self, api_client_factory=None, db=None):
        """Initialize optimizer manager.

        Args:
            api_client_factory: Callable returning the API client used to run
                backtests. If None, sweeps will fail runs with a clear error.
            db: Optional database instance (defaults to the global singleton).
        """
        self.db = db if db is not None else get_database()
        self.active_sweeps: dict[int, asyncio.Task] = {}
        self.cancel_events: dict[int, asyncio.Event] = {}
        self.pause_events: dict[int, asyncio.Event] = {}
        self.api_client_factory = api_client_factory
        # Serialises sweeps: concurrent batches interleave progress writes and
        # starve each other, so a newly started sweep appears frozen.
        self._run_lock = asyncio.Lock()

    def create_optimizer(
        self,
        sweep_mode: str,
        grid_params: Optional[dict[str, Any]] = None,
        override_only: bool = False,
        optuna_params: Optional[dict[str, Any]] = None,
        genetic_params: Optional[dict[str, Any]] = None,
        cancel_event: Optional[asyncio.Event] = None,
        **kwargs,
    ) -> Optimizer:
        """Create an optimizer instance based on sweep mode.
        
        Args:
            sweep_mode: "grid", "optuna", or "genetic"
            grid_params: Grid search parameter ranges (reserved for per-param overrides)
            optuna_params: Optuna-specific settings (n_trials, timeout, sampler_params)
            genetic_params: Genetic algorithm settings
            **kwargs: Additional optimizer parameters
        
        Returns:
            Optimizer instance
        """
        if sweep_mode == "grid":
            # GridSearchOptimizer accepts max_trials and per-param overrides
            allowed = {"max_trials"}
            opt_kwargs = {k: v for k, v in kwargs.items() if k in allowed}
            if optuna_params:
                opt_kwargs.update({k: v for k, v in optuna_params.items() if k in allowed})
            if cancel_event is not None:
                opt_kwargs["cancel_event"] = cancel_event
            if grid_params:
                opt_kwargs["param_overrides"] = grid_params
                if override_only:
                    opt_kwargs["override_only"] = True
            return GridSearchOptimizer(**opt_kwargs)
        elif sweep_mode == "optuna":
            allowed = {"n_trials", "timeout", "sampler_params"}
            opt_kwargs = {k: v for k, v in kwargs.items() if k in allowed}
            if optuna_params:
                opt_kwargs.update({k: v for k, v in optuna_params.items() if k in allowed})
            if grid_params:
                opt_kwargs["param_overrides"] = grid_params
                opt_kwargs["override_only"] = override_only
            if cancel_event is not None:
                opt_kwargs["cancel_event"] = cancel_event
            return OptunaOptimizer(**opt_kwargs)
        elif sweep_mode == "genetic":
            allowed = {"population_size", "generations", "crossover_rate", "mutation_rate", "elitism_size", "tournament_size"}
            opt_kwargs = {k: v for k, v in kwargs.items() if k in allowed}
            if genetic_params:
                opt_kwargs.update({k: v for k, v in genetic_params.items() if k in allowed})
            if grid_params:
                opt_kwargs["param_overrides"] = grid_params
                opt_kwargs["override_only"] = override_only
            if cancel_event is not None:
                opt_kwargs["cancel_event"] = cancel_event
            return GeneticOptimizer(**opt_kwargs)
        else:
            raise ValueError(f"Unknown sweep mode: {sweep_mode}")

    def calculate_param_hash(self, strategy_id: str, signal_type: str, params: dict[str, Any]) -> str:
        """Calculate SHA-256 hash of parameters for deduplication.
        
        Args:
            strategy_id: Strategy identifier
            signal_type: Signal provider type
            params: Parameter dictionary
        
        Returns:
            SHA-256 hash (first 16 characters)
        """
        # Create canonical JSON with sorted keys
        canonical = {
            "strategy_id": strategy_id,
            "signal_type": signal_type,
            "params": params,
        }
        
        json_str = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
        hash_obj = hashlib.sha256(json_str.encode("utf-8"))
        
        return hash_obj.hexdigest()[:16]

    async def run_sweep(
        self,
        batch_id: int,
        strategy_ids: list[str],
        sweep_mode: str,
        objective_metric: str,
        objective_direction: str,
        budget_pct: float,
        overwrite_existing: bool,
        concurrency: int,
        optimizer_kwargs: Optional[dict] = None,
    ) -> None:
        """Run a parameter sweep.
        
        Args:
            batch_id: Sweep batch ID
            strategy_ids: Strategy UUIDs to optimize
            sweep_mode: Sweep algorithm
            objective_metric: Metric to optimize
            objective_direction: "maximize" or "minimize"
            budget_pct: Budget as % of total grid
            overwrite_existing: Whether to re-run existing param hashes
            concurrency: Max concurrent API requests
            optimizer_kwargs: Additional optimizer parameters
        """
        try:
            # Wait for any in-flight sweep before touching progress rows.
            await self._run_lock.acquire()
            # Update batch status to running
            self.db.update_sweep_batch_status(batch_id, "running")

            # Create a cancel event so the sweep can be stopped cooperatively
            cancel_event = asyncio.Event()
            self.cancel_events[batch_id] = cancel_event

            # Create optimizer
            optimizer = self.create_optimizer(sweep_mode, cancel_event=cancel_event, **(optimizer_kwargs or {}))

            if not strategy_ids:
                raise ValueError("Select at least one strategy for the sweep.")
            strategy_uuid = strategy_ids[0]
            strategy = self.db.get_strategy(strategy_uuid)
            if strategy is None:
                raise RuntimeError(
                    f"Selected strategy {strategy_uuid} no longer exists; re-select it in the builder."
                )
            strategy_id = strategy["strategy_id"]
            signal_type = strategy.get("signal_type", "time")
            raw_params = strategy.get("signal_config_json")
            if isinstance(raw_params, str):
                try:
                    base_params = json.loads(raw_params) or {}
                except (TypeError, ValueError):
                    base_params = {}
            else:
                base_params = dict(raw_params or {})
            base_params = {
                normalise_param_name(str(name)): normalise_param_value(str(name), value)
                for name, value in base_params.items()
                if value is not None
            }

            completed = 0
            skipped = 0
            failed = 0
            total_combinations = 0
            api_client = self.api_client_factory() if self.api_client_factory else None

            # Record whether the metrics came from the platform or the offline mock
            # so synthetic results can never be mistaken for backtests.
            data_source = "mock" if _is_mock_client(api_client) else "live"
            def progress_callback(completed_trials: int, total: int):
                nonlocal total_combinations
                total_combinations = total
                self.db.set_batch_progress(
                    batch_id,
                    total=total,
                    completed=completed,
                    skipped=skipped,
                    failed=failed,
                )

            async def evaluate_candidate(params: dict[str, Any]) -> Optional[float]:
                nonlocal completed, skipped, failed
                if cancel_event.is_set():
                    return None

                effective = {
                    normalise_param_name(str(name)): normalise_param_value(str(name), value)
                    for name, value in params.items()
                    if normalise_param_name(str(name)) in base_params
                }
                if not effective:
                    raise ValueError(
                        "The selected sweep ranges do not match parameters defined by the strategy."
                    )
                merged_params = {**base_params, **effective}
                param_hash = self.calculate_param_hash(strategy_id, signal_type, merged_params)
                existing = self.db.get_run_by_param_hash(param_hash)

                if existing and not overwrite_existing:
                    skipped += 1
                    self.db.set_batch_progress(
                        batch_id,
                        completed=completed,
                        skipped=skipped,
                        failed=failed,
                    )
                    try:
                        return float(existing[objective_metric])
                    except (KeyError, TypeError, ValueError):
                        return None

                try:
                    if api_client is None:
                        raise RuntimeError("Backtest API client not available (not logged in)")
                    starlark_code, results_obj, metrics, trades = await self._run_candidate_preview(
                        api_client,
                        strategy_id,
                        signal_type,
                        merged_params,
                    )
                    self.db.save_backtest_run(
                        batch_id=batch_id,
                        param_hash=param_hash,
                        strategy_id=strategy_id,
                        params=merged_params,
                        starlark_code=starlark_code,
                        status="completed",
                        metrics=metrics,
                        raw_response={
                            "source_hash": getattr(results_obj, "source_hash", None),
                            "trade_count": len(trades),
                        },
                        data_source=data_source,
                    )
                    completed += 1
                    score = metrics.get(objective_metric)
                    try:
                        objective_score = float(score) if score is not None else None
                    except (TypeError, ValueError):
                        objective_score = None
                except Exception as e:
                    failed += 1
                    self.db.save_backtest_run(
                        batch_id=batch_id,
                        param_hash=param_hash,
                        strategy_id=strategy_id,
                        params=merged_params,
                        starlark_code="",
                        status="failed",
                        error_message=str(e),
                        data_source=data_source,
                    )
                    objective_score = None

                self.db.set_batch_progress(
                    batch_id,
                    completed=completed,
                    skipped=skipped,
                    failed=failed,
                )
                return objective_score

            results = await optimizer.optimize(
                strategy_ids=strategy_ids,
                objective_metric=objective_metric,
                objective_direction=objective_direction,
                budget_pct=budget_pct,
                concurrency=concurrency,
                progress_callback=progress_callback,
                evaluation_callback=evaluate_candidate,
            )

            if total_combinations == 0 and results:
                total_combinations = len(results)
            self.db.set_batch_progress(batch_id, total=total_combinations)

            # Update batch status to completed (or cancelled if stop was requested)
            if cancel_event.is_set():
                self.db.update_sweep_batch_status(batch_id, "cancelled")
            else:
                self.db.update_sweep_batch_status(batch_id, "completed")

        except asyncio.CancelledError:
            self.db.update_sweep_batch_status(batch_id, "cancelled")
            # Release the serialisation lock before propagating so the next
            # queued batch is not left blocked behind a cancelled sweep.
            if self._run_lock.locked():
                self._run_lock.release()
            raise

        except Exception as e:
            # Update batch status to failed
            self.db.update_sweep_batch_status(batch_id, "failed", error_message=str(e))
            raise

        finally:
            self.cancel_events.pop(batch_id, None)
            self.active_sweeps.pop(batch_id, None)
            if self._run_lock.locked():
                self._run_lock.release()

    async def _run_candidate_preview(
        self,
        api_client,
        strategy_id: str,
        signal_type: str,
        params: dict[str, Any],
    ) -> tuple[str, Any, dict[str, Any], list[dict[str, Any]]]:
        """Run one preview and normalize its metrics for persistence/optimization."""
        starlark_code = generate_strategy_code(
            strategy_id=strategy_id,
            params={**params, "signal_type": signal_type},
        )
        preview = await api_client.preview_strategy(source=starlark_code)
        source_hash = getattr(preview, "source_hash", "") or ""
        if not source_hash:
            raise RuntimeError("Preview API did not return a source hash")
        results_obj = await self._wait_for_preview(api_client, source_hash, timeout_seconds=3600.0)
        trades = results_obj.trades or []
        metrics = results_obj.metrics or {}
        if trades:
            computed = calculate_all_metrics(trades)
            computed.update(metrics)
            metrics = computed
        else:
            daily = getattr(results_obj, "daily_pnls", None) or []
            if daily:
                # Count a session as traded when it reports fills OR carries a
                # non-zero P&L; drop unfilled flat days entirely.
                def _session_traded(d):
                    nf = int(d.get("num_filled") or 0)
                    if nf > 0:
                        return True
                    val = d.get("net_pnl", d.get("pnl"))
                    return val not in (None, 0, "0", "0.0")

                traded = [d for d in daily if _session_traded(d)]
                trades = [
                    {
                        "entry_time": f"{d.get('date')}T09:31:00",
                        "exit_time": f"{d.get('date')}T15:59:00",
                        "pnl": d.get("net_pnl", d.get("pnl", 0)),
                        "session_date": d.get("date"),
                    }
                    for d in traded
                ]
                fills = sum(int(d.get("num_filled") or 0) for d in traded) or len(traded)
                computed = calculate_all_metrics(trades)
                derived = self._map_platform_metrics(dict(metrics))
                if fills:
                    derived["trade_count"] = fills
                    computed.update(derived)
                    metrics = computed
                else:
                    metrics = {**computed, **derived}
                    metrics["trade_count"] = 0
            else:
                metrics = self._map_platform_metrics(dict(metrics))
        # No per-session rows were injected, so count the money movements
        # that did occur rather than leaving trade_count blank.
        if metrics.get('trade_count') in (None, 0) and trades:
            metrics['trade_count'] = len(trades)

        # The platform already reports a per-session equity curve. Carry it
        # through so the run detail plots measured data; only fall back to
        # building one from the daily rows when the platform sent none.
        if not metrics.get('equity_curve'):
            curve = getattr(results_obj, 'equity_curve', None)
            if not curve:
                daily = getattr(results_obj, 'daily_pnls', None) or []
                if daily:
                    curve = [
                        {'date': d.get('date'),
                         'pnl': d.get('net_pnl', d.get('pnl', 0)),
                         'num_filled': int(d.get('num_filled') or 0)}
                        for d in daily
                    ]
            if curve:
                metrics['equity_curve'] = curve

        return starlark_code, results_obj, metrics, trades

    def _map_platform_metrics(self, metrics: dict[str, Any]) -> dict[str, Any]:
        """Translate the platform's snapshot metric names onto ours.

        The platform reports fractions and decimal strings; our columns mix
        dollars and percentages. Unknown keys pass through untouched.
        """
        out = dict(metrics)

        renames = [
            ("ending_nlv", "final_equity_usd"),
            ("total_return", "total_return_frac"),
            ("cagr", "cagr_frac"),
            ("sharpe_annualized", "sharpe_ratio"),
            ("sortino_annualized", "sortino_ratio"),
            ("max_drawdown", "max_drawdown_frac"),
            ("max_drawdown_amount", "max_drawdown"),
            ("calmar", "calmar_ratio"),
            ("win_rate", "win_rate"),
            ("profit_factor", "profit_factor"),
            ("expectancy_per_day", "avg_daily_profit_usd"),
            ("best_day", "best_day_usd"),
            ("worst_day", "worst_day_usd"),
            ("fees", "total_commissions"),
            ("longest_win_streak", "consecutive_wins"),
            ("longest_loss_streak", "consecutive_losses"),
        ]
        for src, dst in renames:
            if src in out and dst not in out:
                out[dst] = out[src]

        def as_float(value):
            if value is None:
                return None
            try:
                return float(value)
            except (TypeError, ValueError):
                return None

        cagr = as_float(out.get("cagr"))
        if cagr is not None:
            out["cagr_pct"] = cagr * 100.0
        win_rate = as_float(out.get("win_rate"))
        if win_rate is not None:
            out["win_rate"] = win_rate * 100.0 if abs(win_rate) <= 1.0 else win_rate

        # The platform reports net liquidation value rather than a P&L column;
        # total_pnl is the dollars made over starting capital.
        if out.get("total_pnl") is None:
            start = as_float(out.get("starting_capital"))
            end = as_float(out.get("ending_nlv"))
            if end is not None:
                out["total_pnl"] = end - (start if start is not None else 100000.0)
        return out

    async def _wait_for_preview(self, api_client, source_hash: str, timeout_seconds: float = 3600.0, poll_interval: float = 10.0):
        """Poll the preview API until results are ready or the timeout elapses.

        The remote backtest runs over ~1000 trading sessions and may take
        several minutes. The results endpoint returns 404 until the run
        finishes, so 404s are treated as "still running".
        """
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout_seconds
        last_error = None
        while loop.time() < deadline:
            try:
                results_obj = await api_client.preview_results(source_hash)
            except ApiError as e:
                # 404 means the backtest is still running; any other API
                # error (e.g. invalid source) will not heal - fail fast.
                if e.status == 404:
                    last_error = e
                    await asyncio.sleep(poll_interval)
                    continue
                raise RuntimeError(f"Backtest preview error: {e}") from e
            except Exception as e:
                # Transient network errors: keep polling until deadline.
                last_error = e
                await asyncio.sleep(poll_interval)
                continue
            status = getattr(results_obj, "status", None)
            if status is None:
                # Results endpoint often omits status once results exist.
                metrics = getattr(results_obj, "metrics", None)
                trades = getattr(results_obj, "trades", None)
                has_results = (trades is not None and len(trades) > 0) or (metrics is not None and len(metrics) > 0)
                status = "completed" if has_results else "queued"
            if status == "completed":
                # Partial snapshots may already carry metrics; wait for full coverage so
                # a half-run is never recorded as a finished backtest.
                total = getattr(results_obj, "total_sessions", None)
                covered = getattr(results_obj, "covered_days", None)
                if total and covered is not None and covered < total:
                    last_error = RuntimeError(f"partial coverage {covered}/{total}")
                    await asyncio.sleep(poll_interval)
                    continue
                return results_obj
            if status == "failed":
                raise RuntimeError("Backtest preview failed on the server")
            await asyncio.sleep(poll_interval)
        raise RuntimeError(f"Backtest preview timed out after {timeout_seconds}s (last error: {last_error})")

    async def cancel_sweep(self, batch_id: int) -> None:
        """Cancel a running sweep.
        
        Args:
            batch_id: Sweep batch ID
        """
        # Signal cooperative cancellation to the optimizer loop first
        if batch_id in self.cancel_events:
            self.cancel_events[batch_id].set()

        # Give the cooperative loop a brief moment to stop on its own
        task = self.active_sweeps.get(batch_id)
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except asyncio.TimeoutError:
                task.cancel()
            except asyncio.CancelledError:
                pass

        self.db.update_sweep_batch_status(batch_id, "cancelled")

    async def pause_sweep(self, batch_id: int) -> None:
        """Pause a running sweep.
        
        Args:
            batch_id: Sweep batch ID
        """
        pause_event = asyncio.Event()
        pause_event.set()  # set = paused
        self.pause_events[batch_id] = pause_event
        self.db.update_sweep_batch_status(batch_id, "paused")

    async def resume_sweep(self, batch_id: int) -> None:
        """Resume a paused sweep.
        
        Args:
            batch_id: Sweep batch ID
        """
        if batch_id in self.pause_events:
            self.pause_events[batch_id].clear()  # clear = running
        self.db.update_sweep_batch_status(batch_id, "running")