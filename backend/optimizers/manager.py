"""Optimizer manager: sweep planning, lifecycle, evaluation and caching.

Lifecycle
---------
* Sweeps are serialised by one lock (the platform is a shared queue). Only the
  task that acquired the lock releases it; a queued sweep that is cancelled
  while waiting never touches another sweep's lock.
* ``queued -> running -> completed | failed | cancelled``; ``running <-> paused``.
  Pause is cooperative and real: no new candidate starts and nothing is
  submitted while paused, not even a resubmission after a capacity refusal
  (previews already on the platform finish and are recorded). Cancel stops
  the sweep promptly and abandons every in-flight platform preview. Invalid
  actions raise :class:`SweepControlError` (409); unknown batches 404.
* A sweep whose every candidate failed ends ``failed`` with a summary of the
  errors. At startup, batches left ``running``/``paused``/``queued`` by a
  previous process are marked failed/cancelled (:meth:`recover_orphans`).
* A sweep a server stop interrupted (shutdown, crash, another process closing
  it) is marked with that reason and offered for a resume
  (:meth:`OptimizerManager.resume_sweep`, control action ``restart``): the same
  batch runs again with its stored spec, seed and candidate order, so finished
  candidates are served from cache and nothing is evaluated twice. A sweep
  cancelled by its user is not resumeable.

Caching (dedup)
---------------
A candidate's identity is ``param_hash(strategy_id, signal_type, canonical
params, fingerprint of the generated Starlark, data_source)``. A stored row is
served from cache only when it is ``completed``, has the same data source and
code fingerprint and was computed with the current metrics version; anything
else (failed, mock vs live, stale generator, legacy formulas) is re-run.
Cached and fresh candidates both join the batch (``batch_runs``) and their
objective values are always read back from the persisted row, so cached and
fresh scores come from one source. The rule is :func:`is_cache_hit`; the
identity is :meth:`OptimizerManager.candidate`. The plan preview
(:meth:`OptimizerManager.preview_sweep`, ``POST /api/sweeps/plan``) counts
cache hits with the same two functions without running anything.

Concurrency
-----------
A sweep's ``concurrency`` N is the most platform backtests the whole sweep has
in flight at once, across all its strategies (default 1; the platform queues
and may reject parallel backtests, so raise it only if your account allows
it).

* N == 1: the strategies are searched strictly one after another, one
  candidate at a time, in plan order (the behaviour before sweep-wide
  concurrency existed).
* N > 1: up to N strategies are searched at the same time (workers take the
  next strategy in plan order as one finishes). Each keeps its own optimizer,
  seed, budget and candidate order, and its optimizer may itself run N
  candidates at once. They share one cap of N platform slots
  (:class:`_PlatformSlots`): a slot covers submit, polling and abandon, not
  the cache lookup, validation or generation. Free slots go to the earliest
  strategy in plan order first. A single-strategy sweep behaves as before.
* Within one strategy, a grid streams its whole budget through a sliding
  window of N slots: the next candidate starts as soon as any of its
  backtests ends, so one slow backtest never idles the others. The genetic
  search does the same within each generation and waits between
  generations; NSGA-II (``pareto``) likewise per generation of
  ``population_size``. TPE (``optuna``) asks N trials at a time and waits
  for the whole batch before it asks more (a seeded search then does not
  depend on which backtest ends first), so one slow backtest idles the
  batch's other slots until it ends. Slots a strategy leaves idle go to the
  sweep's other strategies.
* The same candidate (same identity, e.g. two strategy rows with one
  ``strategy_id``) is never submitted twice in one sweep, even while the
  first evaluation is still running: the later one waits for it and is
  counted as skipped (as failed, with the same error, when it repeats a
  failure), exactly as at N == 1.
* An unexpected error in one strategy's search cancels the other strategies
  (their in-flight previews are abandoned), waits for them, and fails the
  sweep with that error, as at N == 1.

A refusal because the account is at capacity (429 /
``too_many_active_backtests``) is back-pressure, not a failure (see
:meth:`OptimizerManager._submit_preview`); every refusal is logged with a
running count. At N > 1 the sweep adapts to the account's real limit
(:class:`_PlatformSlots`): a refusal holds new submissions to the number of
backtests the platform accepted, refused submissions resubmit first, oldest
first, as soon as one of the sweep's backtests finishes, and the cap creeps
back up after a run of acceptances (a refused probe doubles the run the next
one needs). A candidate fails only after
``preview_timeout`` seconds in which none of the sweep's backtests was
accepted or finished.

Several server processes
------------------------
Each batch records the process that runs it (``owner_token``) and a
``heartbeat_at`` refreshed every :attr:`OptimizerManager.HEARTBEAT_SECONDS`.
A second process sharing the database only closes a batch as orphaned once
its heartbeat is :attr:`OptimizerManager.STALE_AFTER_SECONDS` old, and a
batch cancelled from another process is stopped by its owner at the next
heartbeat. Pause/resume only work in the owning process.

Restart-recovery delay
----------------------
A graceful shutdown closes its own sweeps at once (``cancelled`` with the
reason). After a hard kill (crash, task manager, and every code reload of
``uvicorn --reload`` on Windows, which terminates the worker) the new process
cannot tell the dead owner from a live second server, so the dead process's
batches keep showing ``running`` / ``paused`` / ``queued`` until their last
heartbeat is :attr:`OptimizerManager.STALE_AFTER_SECONDS` (90 s) old; the
orphan watch (every :attr:`OptimizerManager.ORPHAN_CHECK_SECONDS`, 30 s) then
closes them, so the window is at most
:attr:`OptimizerManager.RECOVERY_WINDOW_SECONDS` (about 120 s) after the
kill. Meanwhile ``/api/system/status`` counts them as active and DELETE
answers 409, but cancel works and new sweeps start normally (the sweep lock
is per process). Startup logs which batches are waiting and for how long
(:meth:`OptimizerManager.pending_foreign_batches`).
"""

from __future__ import annotations

import asyncio
import contextlib
import heapq
import itertools
import json
import logging
import os
import random
import secrets
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Optional, Sequence

import httpx
from pydantic import ValidationError as PydanticValidationError

from ..database import get_database
from ..metrics import METRICS_VERSION, OBJECTIVE_METRICS, compute_run_metrics
from ..param_catalog import (
    ALL_PARAMS,
    normalise_param_name,
    normalise_param_value,
    validate_definition,
    validate_param_value,
)
from ..starlark_gen import generate_strategy_code
from packages.zerodtespx_api.dtespx_client.client import is_capacity_error
from packages.zerodtespx_api.dtespx_client.exceptions import ApiError, AuthError, RateLimitError

from . import pareto
from .base import Optimizer
from .genetic_runner import GeneticOptimizer
from .grid import GridSearchOptimizer, expand_range
from .optuna_runner import OptunaOptimizer
from .params import (
    MAX_TRIAL_BUDGET,
    budget_from_pct,
    canonical_key,
    canonical_params,
    canonical_value,
    code_fingerprint,
    default_population,
    identity_params,
    param_hash,
    strategy_seed,
)
from .space import ParamSpace

logger = logging.getLogger(__name__)

SWEEP_MODES = ("grid", "optuna", "genetic", "pareto")
ACTIVE_STATUSES = ("queued", "running", "paused")
TERMINAL_STATUSES = ("completed", "failed", "cancelled")


def _is_mock_client(client) -> bool:
    """True when sweeps run against the offline mock (synthetic metrics)."""
    return client is not None and type(client).__name__ == "MockDteSpxClient"


def client_data_source(client) -> str:
    """``data_source`` a sweep run with ``client`` records and hashes: ``mock`` or ``live``."""
    return "mock" if _is_mock_client(client) else "live"


def is_cache_hit(
    row: Optional[dict[str, Any]],
    fingerprint: Optional[str],
    data_source: str,
    overwrite_existing: bool = False,
) -> bool:
    """The sweep cache rule: may the stored ``row`` stand in for a new backtest?

    Only when the sweep does not overwrite, and the row completed on the same
    kind of backend (``data_source``), for exactly the same generated code
    (``fingerprint``) with the current metric formulas (``METRICS_VERSION``).
    The one definition used by running sweeps and by the plan preview.
    """
    if row is None or overwrite_existing:
        return False
    if row.get("status") != "completed" or row.get("data_source") != data_source:
        return False
    stored = row.get("code_fingerprint") or code_fingerprint(row.get("starlark_code"))
    if fingerprint is None or stored != fingerprint:
        return False
    return (row.get("metrics_version") or 0) >= METRICS_VERSION


def stale_cache_summary(
    sure: dict[int, Optional[str]],
    maybe: dict[int, Optional[str]],
    latest_window_to: Optional[str],
    bounds: Sequence[dict[str, Any]] = (),
) -> Optional[dict[str, Any]]:
    """Cached runs (run id -> ``window_to``) a sweep reuses that predate the newest window.

    ``sure`` are runs the sweep certainly reuses, ``maybe`` runs it may reuse
    (adaptive modes). Counts the distinct runs ending before
    ``latest_window_to`` and those with no recorded window. ``bounds`` add
    runs known only by count (search spaces too large to look up candidate
    by candidate): each has ``runs`` / ``unknown_window_runs`` it may reuse
    and the ``window_to_min`` / ``window_to_max`` of those runs; they make the
    summary an upper bound (``exact`` false). None when the newest window is
    unknown or no reused run is affected (the shape of
    :class:`backend.models.StaleCache`).
    """
    if not latest_window_to:
        return None
    runs = {**maybe, **sure}
    stale = {run_id: end for run_id, end in runs.items() if end is not None and end < latest_window_to}
    unknown = [run_id for run_id, end in runs.items() if end is None]
    counted = [b for b in bounds if b.get("runs") or b.get("unknown_window_runs")]
    if not stale and not unknown and not counted:
        return None
    affected = set(stale) | set(unknown)
    ends = list(stale.values()) + [b[k] for b in counted if b.get("runs")
                                   for k in ("window_to_min", "window_to_max") if b.get(k)]
    return {
        "runs": len(stale) + sum(int(b.get("runs") or 0) for b in counted),
        "exact": not counted and affected <= set(sure),
        "window_to_min": min(ends) if ends else None,
        "window_to_max": max(ends) if ends else None,
        "latest_window_to": latest_window_to,
        "unknown_window_runs": len(unknown) + sum(int(b.get("unknown_window_runs") or 0) for b in counted),
    }


def stale_cache_warning(summary: Optional[dict[str, Any]]) -> Optional[str]:
    """The readable warning for :func:`stale_cache_summary` (None when there is nothing to say)."""
    if not summary:
        return None
    newest = summary["latest_window_to"]
    up_to = "" if summary["exact"] else "Up to "
    parts = []
    count = summary["runs"]
    if count:
        lo, hi = summary["window_to_min"], summary["window_to_max"]
        subject = f"{up_to}{count} cached run{'s' if count != 1 else ''}"
        if not summary["exact"]:
            subject += " this sweep may reuse"
        verb = "ends" if count == 1 else "end"
        when = f"on {lo}" if lo == hi else f"between {lo} and {hi}"
        parts.append(f"{subject} {verb} {when}, before the newest platform window ending {newest}; "
                     f"tick Overwrite to re-run {'it' if count == 1 else 'them'}.")
    unknown = summary["unknown_window_runs"]
    if unknown:
        subject = f"{up_to}{unknown} cached run{'s' if unknown != 1 else ''}"
        if not summary["exact"]:
            subject += " this sweep may reuse"
        verb = "has" if unknown == 1 else "have"
        parts.append(f"{subject} {verb} no recorded backtest window and may end before {newest}; "
                     f"tick Overwrite to re-run {'it' if unknown == 1 else 'them'}.")
    return " ".join(parts)


@dataclass
class Candidate:
    """Identity of one sweep candidate (:meth:`OptimizerManager.candidate`).

    ``params`` are the merged canonical parameters, ``code`` the generated
    Starlark (None when ``error`` says why it cannot be generated or the
    validator refuses it), ``run_hash`` the ``backtest_runs.param_hash`` key.
    """

    params: dict[str, Any]
    code: Optional[str]
    error: Optional[Exception]
    fingerprint: Optional[str]
    run_hash: str


class PreviewFailed(RuntimeError):
    """A preview that failed, stalled or timed out; carries the last payload seen.

    ``abandon`` is True when the backtest may still be running on the platform
    (timeout, stall), so the caller should abandon it.
    """

    def __init__(self, message: str, raw_payload: Any = None, abandon: bool = False):
        super().__init__(message)
        self.raw_payload = raw_payload
        self.abandon = abandon


class InvalidCandidateError(ValueError):
    """A sweep candidate whose definition ``param_catalog.validate_definition`` refuses.

    It is recorded as a failed run with the reasons and never sent to the
    platform (nothing is billed).
    """


class SweepValidationError(ValueError):
    """The sweep request cannot run; ``problems`` is a list of (loc, msg)."""

    def __init__(self, problems: list[tuple[tuple, str]]):
        self.problems = problems
        super().__init__("; ".join(msg for _loc, msg in problems))

    def detail(self) -> list[dict[str, Any]]:
        """FastAPI-style 422 detail."""
        return [{"loc": ["body", *loc], "msg": msg, "type": "value_error"} for loc, msg in self.problems]


class SweepControlError(Exception):
    """A pause/resume/cancel/delete that does not fit the batch's state."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _raw_payload(results_obj: Any) -> Any:
    """The platform JSON behind a PreviewResults (None for test doubles)."""
    return getattr(results_obj, "raw", None)


#: Exceptions treated as transient while polling for results.
_TRANSIENT_POLL_ERRORS = (httpx.TransportError, OSError, ConnectionError, asyncio.TimeoutError)


# ---------------------------------------------------------------------------
# Sweep specification and plan
# ---------------------------------------------------------------------------


@dataclass
class SweepSpec:
    """Everything needed to (re)run a sweep; stored on the batch as JSON."""

    strategy_ids: list[str]
    sweep_mode: str
    objectives: list[dict[str, str]]
    grid_params: dict[str, Any]
    budget_pct: Optional[float] = 100.0
    overwrite_existing: bool = False
    concurrency: int = 1
    optuna_params: dict[str, Any] = field(default_factory=dict)
    genetic_params: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "SweepSpec":
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)

    def resolved(self) -> "SweepSpec":
        """A copy with seeds fixed, so the stored spec reproduces the run."""
        optuna_params = {k: v for k, v in (self.optuna_params or {}).items() if v is not None}
        genetic_params = {k: v for k, v in (self.genetic_params or {}).items() if v is not None}
        if self.sweep_mode in ("optuna", "pareto") and optuna_params.get("seed") is None:
            optuna_params["seed"] = secrets.randbelow(2 ** 31)
        if self.sweep_mode == "genetic" and genetic_params.get("seed") is None:
            genetic_params["seed"] = secrets.randbelow(2 ** 31)
        return SweepSpec(
            strategy_ids=list(dict.fromkeys(self.strategy_ids or [])),
            sweep_mode=self.sweep_mode,
            objectives=pareto.normalise_objectives(self.objectives),
            grid_params=dict(self.grid_params or {}),
            budget_pct=self.budget_pct,
            overwrite_existing=bool(self.overwrite_existing),
            concurrency=max(1, int(self.concurrency or 1)),
            optuna_params=optuna_params,
            genetic_params=genetic_params,
        )


@dataclass
class StrategyPlan:
    strategy_uuid: str
    strategy_id: str
    name: str
    signal_type: str
    base_params: dict[str, Any]
    space: ParamSpace
    budget: int
    #: Optimizer settings the plan fixed for this strategy on top of the
    #: sweep's own (a genetic population sized from this strategy's budget
    #: when ``generations`` caps it), so the launch evaluates ``budget``.
    optimizer_params: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        return {
            "strategy_uuid": self.strategy_uuid,
            "strategy_id": self.strategy_id,
            "params": list(self.space.names),
            "search_space": self.space.size,
            "budget": self.budget,
            **({"optimizer_params": dict(self.optimizer_params)} if self.optimizer_params else {}),
        }


@dataclass
class SweepPlan:
    spec: SweepSpec
    strategies: list[StrategyPlan]
    #: What planning changed in the request (e.g. swept values that are one
    #: backtest, swept once); the plan preview lists them as warnings.
    notes: list[str] = field(default_factory=list)

    @property
    def total_budget(self) -> int:
        return sum(s.budget for s in self.strategies)

    @property
    def search_space(self) -> int:
        return sum(s.space.size for s in self.strategies)


def _strategy_params(strategy: dict[str, Any]) -> dict[str, Any]:
    raw = strategy.get("signal_config_json")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) or {}
        except (TypeError, ValueError):
            raw = {}
    out: dict[str, Any] = {}
    for name, value in dict(raw or {}).items():
        if isinstance(value, dict) and "value" in value:
            value = value["value"]
        if value is None or str(name).lower() == "signal_type":
            continue
        canonical = normalise_param_name(str(name))
        out[canonical] = canonical_value(normalise_param_value(canonical, value))
    return out


def _as_number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_bool(value: Any) -> Any:
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value in (0, 1):
        return bool(value)
    return value


def _allowed_text(defn: dict[str, Any]) -> str:
    unit = f" {defn['unit']}" if defn.get("unit") else ""
    if defn.get("param_type") == "number":
        lo, hi = defn.get("min_value"), defn.get("max_value")
        if lo is not None and hi is not None:
            return f"allowed {lo}..{hi}{unit}"
        if lo is not None:
            return f"minimum {lo}{unit}"
        if hi is not None:
            return f"maximum {hi}{unit}"
        return f"a number{unit}"
    if defn.get("options"):
        return "allowed " + ", ".join(str(o) for o in defn["options"])
    if defn.get("param_type") == "boolean":
        return "true or false"
    return f"a valid {defn.get('param_type', 'value')}"


#: Graduated schedules whose step sign the sweep layer can judge without a
#: definition (the exit analysis's structure-dependent bounds stay with
#: candidate generation): TP steps are positive, SL steps negative.
_GRADUATED_SIGN = {"GRADUATED_TP": 1, "GRADUATED_SL": -1}


def _graduated_schedule_problem(name: str, value: Any) -> Optional[str]:
    """Why a normalised graduated schedule is not a usable swept value, or None.

    The catalog's shape check alone accepts a step at minute 0, a duplicated
    minute, or a % of the wrong sign, and every one of those makes the
    candidate's generated code refuse (or a schedule the method ignores) --
    the sweep refuses them up front instead of spending a trial to learn it.
    """
    from ..param_catalog import _parse_graduated_text

    steps = _parse_graduated_text(value)
    if not isinstance(steps, (list, tuple)) or not steps:
        return None  # shape errors already reject; no schedule is valid
    seen_minutes: set[float] = set()
    for pair in steps:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return None
        minute, pct = pair
        if isinstance(minute, bool) or isinstance(pct, bool) \
                or not isinstance(minute, (int, float)) or not isinstance(pct, (int, float)):
            return None
        if minute <= 0:
            return "a step at minute 0 or below"
        if minute in seen_minutes:
            return f"two steps at minute {minute:g}"
        seen_minutes.add(minute)
        if _GRADUATED_SIGN[name] * pct <= 0:
            return ("a step with a % of 0 or above" if _GRADUATED_SIGN[name] > 0
                    else "a step with a % of 0 or below")
    return None


def prepare_values(name: str, raw_values: list[Any]) -> tuple[list[Any], list[Any]]:
    """Validate one parameter's swept values against the catalog.

    Numbers are checked as given against the catalog's bounds, in its
    declared unit (no magnitude-based rescaling: a stop of 5 is 5 %, never
    500 %). Other types (weekday sets, enums, times, graduated
    schedules) are normalised with the catalog's own normaliser first.
    A graduated schedule additionally needs positive minutes, unique
    minutes and steps of the sign its parameter uses (TP positive, SL
    negative). Returns ``(accepted_values, rejected_raw_values)``.
    """
    defn = ALL_PARAMS[name]
    accepted: list[Any] = []
    rejected: list[Any] = []
    for raw in raw_values:
        if defn.get("param_type") == "number":
            number = _as_number(raw)
            if number is None or number != number or number in (float("inf"), float("-inf")):
                rejected.append(raw)
                continue
            number = canonical_value(number)
            if validate_param_value(name, number):
                accepted.append(number)
            else:
                rejected.append(raw)
            continue
        value = _as_bool(raw) if defn.get("param_type") == "boolean" else raw
        normalised = normalise_param_value(name, value)
        if validate_param_value(name, normalised):
            if name in _GRADUATED_SIGN and _graduated_schedule_problem(name, normalised):
                rejected.append(raw)
                continue
            accepted.append(canonical_value(normalised))
        else:
            rejected.append(raw)
    return accepted, rejected


def _stored_spec(batch: dict[str, Any]) -> Optional[SweepSpec]:
    """The spec stored with a batch (``request_json``), or None for batches without one."""
    raw = batch.get("request_json")
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        return SweepSpec.from_json(data) if isinstance(data, dict) else None
    except (TypeError, ValueError):
        return None


def rerun_advice(spec: Optional[SweepSpec]) -> str:
    """How continuing an interrupted sweep finishes it (the end of its error message).

    A resume (:meth:`OptimizerManager.resume_sweep`) re-plans the stored spec,
    so the seed it stored is the one the search continues with. A grid
    re-evaluates the same candidates, so the finished ones come from the cache;
    optuna, genetic and pareto keep their settings and seed, so the search
    continues where it stopped (a fresh sweep with a new seed starts another
    search, which reuses only the candidates it happens to pick again).
    """
    mode = spec.sweep_mode if spec is not None else None
    if mode in ("optuna", "pareto", "genetic"):
        params = (spec.genetic_params if mode == "genetic" else spec.optuna_params) or {}
        if params.get("seed") is not None:
            return (
                f"resume it to continue the same search with seed {params['seed']} "
                "(or run the sweep again with the same settings); finished candidates are served from cache. "
                "Another seed starts a new search, which reuses only the candidates it happens to pick again."
            )
    return ("resume it to finish it (or run the sweep again); "
            "finished candidates are served from cache.")


def fold_same_backtest(name: str, values: list[Any]) -> tuple[list[Any], list[tuple[Any, Any]]]:
    """Keep one of each group of swept values that are the same backtest.

    Two values of one parameter are the same backtest when they give one run
    identity (:func:`backend.optimizers.params.identity_params`): the
    opening bell '09:30' is traded at '09:31', so a list holding both would
    spend a trial on a repeat. The first value of each group is kept, in the
    list's order. Returns ``(kept_values, [(dropped, kept), ...])``, each
    dropped value once; exact repeats (of a kept or of a dropped value) are
    dropped without being reported (the space ignores them too).
    """
    kept: list[Any] = []
    first: dict[str, Any] = {}
    folded: list[tuple[Any, Any]] = []
    listed: set[str] = set()
    for value in values:
        key = canonical_key(value)
        if key in listed:
            continue  # an exact repeat: already kept or already reported
        listed.add(key)
        identity = canonical_key(identity_params({name: value})[name])
        if identity not in first:
            first[identity] = value
            kept.append(value)
        else:
            folded.append((value, first[identity]))
    return kept, folded


# ---------------------------------------------------------------------------
# Per-sweep control state
# ---------------------------------------------------------------------------


def _fewest_classes(sizes: list[int], need: int) -> int:
    """Fewest of these identity classes (candidate counts) that hold ``need`` candidates.

    The pigeonhole minimum of distinct identities among ``need`` distinct
    candidates drawn from these classes: the largest classes first.
    """
    if need <= 0:
        return 0
    held = 0
    for count, n in enumerate(sorted(sizes, reverse=True), start=1):
        held += n
        if held >= need:
            return count
    return len(sizes)


class _Control:
    """Cancel/pause signals of one batch (created before it waits for the lock)."""

    def __init__(self) -> None:
        self.cancel = asyncio.Event()
        self.running = asyncio.Event()  # set = may start candidates; clear = paused
        self.running.set()
        self._paused_since: Optional[float] = None
        self._paused_total = 0.0
        #: Why the sweep is being cancelled when it is not the user's choice
        #: (server shutdown); recorded as the batch's error_message.
        self.reason: Optional[str] = None
        #: Why the batch is interrupted (``shutdown`` / ``orphan``) when the
        #: stop came from a server, so the batch is offered for a resume; None
        #: for a cancel the user chose.
        self.interrupt_reason: Optional[str] = None
        #: The resolved spec the sweep runs (seeds included), once it started.
        self.spec: Optional[SweepSpec] = None

    def pause(self) -> None:
        if self.running.is_set():
            self.running.clear()
            self._paused_since = time.monotonic()

    def resume(self) -> None:
        if not self.running.is_set():
            if self._paused_since is not None:
                self._paused_total += time.monotonic() - self._paused_since
            self._paused_since = None
            self.running.set()

    def request_cancel(self) -> None:
        self.cancel.set()
        self.resume()  # wake a paused sweep so it can unwind

    def active_clock(self) -> float:
        """Monotonic seconds that exclude paused time (for Optuna timeouts)."""
        now = time.monotonic()
        paused = self._paused_total + (now - self._paused_since if self._paused_since is not None else 0.0)
        return now - paused


def _loop_time() -> float:
    """The running event loop's clock (time.monotonic() outside a loop)."""
    try:
        return asyncio.get_running_loop().time()
    except RuntimeError:
        return time.monotonic()


def interrupt_stamp() -> str:
    """When an interrupted sweep was closed (ISO UTC, like the other batch columns)."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


class _StrategyClock:
    """One strategy's clock for its Optuna ``timeout_s`` when strategies share slots.

    The sweep's active clock (paused time excluded) minus the time during
    which the strategy was starved: some of its candidates were waiting for a
    sweep slot (or for the platform to accept them after a capacity refusal)
    and none of them held one. Time the strategy could not use because other
    strategies held the shared slots therefore does not count against its
    timeout.
    """

    def __init__(self, base: Callable[[], float]):
        self._base = base
        self.waiting = 0
        self.holding = 0
        self._starved_since: Optional[float] = None
        self._starved_total = 0.0

    def __call__(self) -> float:
        now = self._base()
        starved = self._starved_total + (now - self._starved_since if self._starved_since is not None else 0.0)
        return now - starved

    def change(self, waiting: int = 0, holding: int = 0) -> None:
        self.waiting += waiting
        self.holding += holding
        starved = self.waiting > 0 and self.holding == 0
        now = self._base()
        if starved and self._starved_since is None:
            self._starved_since = now
        elif not starved and self._starved_since is not None:
            self._starved_total += now - self._starved_since
            self._starved_since = None


class _SlotTicket:
    """One candidate's claim on the sweep's platform capacity (:class:`_PlatformSlots`)."""

    def __init__(self, slots: "_PlatformSlots", priority: int, clock: Optional[_StrategyClock]):
        self.slots = slots
        self.priority = priority
        self.clock = clock
        self.state: Optional[str] = None  # None | "waiting" | "holding"
        self.accepted = False             # the platform accepted this ticket's backtest and runs it
        self.future: Optional[asyncio.Future] = None
        self.retry_order: Optional[int] = None  # place in the retry queue (first refusal)
        self.ready = False
        self.timer: Optional[asyncio.TimerHandle] = None

    def set_state(self, state: Optional[str]) -> None:
        if self.clock is not None and state != self.state:
            self.clock.change(waiting=(state == "waiting") - (self.state == "waiting"),
                              holding=(state == "holding") - (self.state == "holding"))
        self.state = state

    def accept(self) -> None:
        """The platform accepted the submission (call once, right after it)."""
        self.slots.on_accepted(self)

    async def refused(self, wait: float) -> None:
        """The platform refused the submission as at capacity: wait for a turn to resubmit."""
        await self.slots.on_refused(self, wait)

    def idle_since(self, started: float) -> float:
        """When this sweep last saw platform progress (a backtest accepted or finished)."""
        return max(started, self.slots.last_progress)


class _PlatformSlots:
    """The sweep-wide cap on platform backtests, adapted to what the platform accepts.

    ``limit`` (the sweep's concurrency N) is never exceeded. ``allowed`` is
    how many slot holders (candidates submitting, or with a backtest on the
    platform) the sweep has at once; it starts at N.

    * A capacity refusal lowers ``allowed`` to the number of this sweep's
      backtests the platform has accepted and still runs (at least 1), so new
      candidates wait in the queue instead of racing for capacity that is not
      there. ``allowed`` rises again by one after ``allowed`` acceptances in a
      row without a refusal (up to N), which probes for capacity that came
      back; an acceptance above ``allowed`` raises it at once.
    * A probe that is refused (a refusal while ``allowed`` is above the cap
      it was raised from) doubles the run of clean acceptances the next probe
      needs, up to :attr:`PROBE_BACKOFF_MAX` times ``allowed``; a probe that
      is accepted (the platform runs more of the sweep's backtests than
      before) resets it. So at a fixed account limit L the probes cost one
      refusal after L, 2L, 4L, ... acceptances, not one every L.
    * A refused submission gives its slot back and joins the retry queue,
      which is served before any new candidate, oldest refusal first. Its
      head resubmits as soon as a slot is free and either a backtest of this
      sweep finished (capacity just freed) or its back-off timer expired (for
      capacity held outside this sweep).
    * New candidates are served by ``priority`` (the strategy's index in the
      plan, so the earliest strategy gets a free slot first), then in arrival
      order. A waiter that is cancelled leaves its queue; one cancelled just
      after it was granted a slot hands the slot on.
    """

    #: Most a refused probe multiplies the run of acceptances the next probe needs.
    PROBE_BACKOFF_MAX = 8

    def __init__(self, limit: int, name: str = "sweep"):
        self.limit = max(1, int(limit))
        self.allowed = self.limit
        self.name = name
        self.in_use = 0
        self.accepted = 0
        self.peak = 0            # most slot holders at once
        self.peak_accepted = 0   # most backtests the platform ran for this sweep at once
        self.refusals = 0
        self.last_progress = _loop_time()
        self._fresh: list[tuple[int, int, _SlotTicket]] = []
        self._retry: list[_SlotTicket] = []
        self._arrival = itertools.count()
        self._clean = 0          # acceptances since the last refusal or raise
        self._probe_from: Optional[int] = None  # the cap a probe raised ``allowed`` from (None: no probe)
        self._probe_backoff = 1  # the next probe needs ``allowed`` x this many acceptances in a row

    @property
    def waiting(self) -> int:
        live = [t for _p, _n, t in self._fresh] + self._retry
        return sum(1 for t in live if t.future is not None and not t.future.done())

    @property
    def retrying(self) -> int:
        return sum(1 for t in self._retry if t.future is not None and not t.future.done())

    # -- queue ------------------------------------------------------------

    def _grant(self, ticket: _SlotTicket) -> None:
        self.in_use += 1
        self.peak = max(self.peak, self.in_use)
        ticket.set_state("holding")
        if ticket.timer is not None:
            ticket.timer.cancel()
            ticket.timer = None
        if ticket.future is not None and not ticket.future.done():
            ticket.future.set_result(None)

    def _dispatch(self) -> None:
        while self.in_use < self.allowed:
            while self._retry and (self._retry[0].future is None or self._retry[0].future.done()):
                self._retry.pop(0)  # cancelled while waiting
            if self._retry:
                head = self._retry[0]
                if not head.ready:
                    return  # refused submissions go first; the others wait behind them
                self._retry.pop(0)
                self._grant(head)
                continue
            while self._fresh and self._fresh[0][2].future.done():
                heapq.heappop(self._fresh)
            if not self._fresh:
                return
            _priority, _arrival, ticket = heapq.heappop(self._fresh)
            self._grant(ticket)

    async def _wait_turn(self, ticket: _SlotTicket) -> None:
        try:
            await ticket.future
        except asyncio.CancelledError:
            if ticket.future.done() and not ticket.future.cancelled():
                raise  # granted at the moment we were cancelled: the caller releases it
            ticket.future.cancel()
            ticket.set_state(None)
            if ticket.timer is not None:
                ticket.timer.cancel()
                ticket.timer = None
            self._dispatch()
            raise

    async def acquire(self, priority: int = 0, clock: Optional[_StrategyClock] = None) -> _SlotTicket:
        ticket = _SlotTicket(self, priority, clock)
        ticket.future = asyncio.get_running_loop().create_future()
        ticket.set_state("waiting")
        heapq.heappush(self._fresh, (priority, next(self._arrival), ticket))
        self._dispatch()
        try:
            await self._wait_turn(ticket)
        except asyncio.CancelledError:
            if ticket.state == "holding":
                self.release(ticket)  # granted at the moment we were cancelled: pass it on
            raise
        return ticket

    def release(self, ticket: _SlotTicket) -> None:
        """The candidate is done with the platform (result read, failed or abandoned)."""
        if ticket.state == "holding":
            self.in_use -= 1
        elif ticket.future is not None and not ticket.future.done():
            ticket.future.cancel()  # still queued (an error before its turn): never grant it later
        if ticket.timer is not None:
            ticket.timer.cancel()
            ticket.timer = None
        ticket.set_state(None)
        if ticket.accepted:
            ticket.accepted = False
            self.accepted -= 1
            self._finished()
        self._dispatch()

    @contextlib.asynccontextmanager
    async def slot(self, priority: int = 0, clock: Optional[_StrategyClock] = None):
        ticket = await self.acquire(priority, clock)
        try:
            yield ticket
        finally:
            self.release(ticket)

    # -- what the platform says -------------------------------------------

    def _finished(self) -> None:
        """A backtest of this sweep left the platform: its capacity goes to the oldest refusal."""
        self.last_progress = _loop_time()
        for ticket in self._retry:
            if ticket.future is not None and not ticket.future.done():
                ticket.ready = True
                break

    def on_accepted(self, ticket: _SlotTicket) -> None:
        if ticket.accepted:
            return
        ticket.accepted = True
        self.accepted += 1
        self.peak_accepted = max(self.peak_accepted, self.accepted)
        self.last_progress = _loop_time()
        if self.accepted > self.allowed or (self._probe_from is not None and self.accepted > self._probe_from):
            # More capacity than the cap assumed (a probe accepted): probe at the normal pace again.
            self._probe_from = None
            self._probe_backoff = 1
        if self.accepted > self.allowed:
            self.allowed = min(self.limit, self.accepted)
        self._clean += 1
        needed = self.allowed * self._probe_backoff
        if self.allowed < self.limit and self._clean >= needed:
            self._probe_from = self.allowed
            self.allowed += 1
            self._clean = 0
            logger.info("%s: %d backtest(s) accepted in a row; allowing %d submissions at once (of %d)",
                        self.name, needed, self.allowed, self.limit)
        self._dispatch()

    async def on_refused(self, ticket: _SlotTicket, wait: float) -> None:
        """Give the slot back, lower ``allowed`` and wait in the retry queue for a turn."""
        self.refusals += 1
        self._clean = 0
        if self._probe_from is not None:
            # The probe for more capacity was refused: the next one waits for a longer clean run.
            self._probe_from = None
            self._probe_backoff = min(self.PROBE_BACKOFF_MAX, self._probe_backoff * 2)
        lowered = max(1, self.accepted)
        if lowered < self.allowed:
            logger.info("%s: the platform refused a backtest with %d of this sweep's running; "
                        "allowing %d submissions at once (of %d) until %d more are accepted in a row",
                        self.name, self.accepted, lowered, self.limit, lowered * self._probe_backoff)
        self.allowed = lowered
        if ticket.state == "holding":
            self.in_use -= 1
        ticket.set_state("waiting")
        loop = asyncio.get_running_loop()
        ticket.future = loop.create_future()
        ticket.ready = False
        if ticket.retry_order is None:
            ticket.retry_order = next(self._arrival)
        position = next((i for i, other in enumerate(self._retry)
                         if other.retry_order is not None and other.retry_order > ticket.retry_order),
                        len(self._retry))
        self._retry.insert(position, ticket)
        ticket.timer = loop.call_later(max(0.0, wait), self._timer_expired, ticket)
        self._dispatch()
        await self._wait_turn(ticket)

    def _timer_expired(self, ticket: _SlotTicket) -> None:
        ticket.timer = None
        if ticket.future is not None and not ticket.future.done():
            ticket.ready = True
            self._dispatch()


class _NotSubmitted(Exception):
    """The sweep was cancelled while a candidate waited for a platform slot.

    Nothing was submitted or recorded; :meth:`_SweepRun.evaluate` reports the
    candidate as not evaluated (``None``) without caching that.
    """


class _SharedEvaluationAbandoned(Exception):
    """The evaluation another strategy was waiting for stopped without a result."""


async def _wait_while_paused(control: Optional[_Control]) -> None:
    """Block while the sweep is paused; :class:`_NotSubmitted` once it is cancelled.

    Called right before every submission (the first and each resubmission
    after a capacity refusal), so nothing is submitted while paused.
    """
    if control is None:
        return
    if not control.running.is_set():
        await control.running.wait()
    if control.cancel.is_set():
        raise _NotSubmitted()


def _short(exc: BaseException, limit: int = 200) -> str:
    """An exception as one log-sized line (platform error bodies can be long)."""
    text = " ".join((str(exc) or type(exc).__name__).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _retrieve_exception(future: asyncio.Future) -> None:
    """Mark a shared evaluation's exception as retrieved (no asyncio warning when nobody waits)."""
    if not future.cancelled():
        future.exception()


class _SweepRun:
    """Mutable state of one executing sweep (counters, cache memo, best run)."""

    def __init__(self, manager: "OptimizerManager", batch_id: int, plan: SweepPlan, api_client,
                 data_source: str, control: _Control, done: Optional[dict[str, int]] = None,
                 total_batch: Optional[int] = None):
        self.manager = manager
        self.db = manager.db
        self.batch_id = batch_id
        self.plan = plan
        self.spec = plan.spec
        self.objectives = plan.spec.objectives
        self.api_client = api_client
        self.data_source = data_source
        self.control = control
        self.total = plan.total_budget
        #: Candidates the batch already served before this run, by kind (a
        #: resume): its own counters start from these, so progress is the
        #: batch's, not this run's.
        stored = dict(done or {})
        self.done_completed = int(stored.get("completed", 0))
        self.done_skipped = int(stored.get("skipped", 0))
        self.done_failed = int(stored.get("failed", 0))
        self.done = self.done_completed + self.done_skipped + self.done_failed
        #: The whole batch's candidate count, as the card shows it.
        self.total_batch = int(total_batch if total_batch is not None else plan.total_budget)
        self.completed = 0
        self.skipped = 0
        self.failed = 0
        self.errors: Counter[str] = Counter()
        self.memo: dict[str, Optional[list[float]]] = {}
        #: Candidates being evaluated right now, by run identity: a repeat
        #: that arrives meanwhile (another strategy with the same identity,
        #: or a twin in the same strategy's window) waits for this result
        #: instead of submitting it again.
        self.pending: dict[str, asyncio.Future] = {}
        #: Error (as counted in :attr:`errors`) of each identity whose
        #: evaluation failed without a result: a repeat of it is a failure too.
        self.failures: dict[str, str] = {}
        self.members: dict[int, Optional[list[float]]] = {}
        self.best: Optional[tuple[int, float]] = None  # (run_id, oriented score)
        #: Multi-objective: the Pareto front of the members so far (run_id -> oriented point).
        self.front: dict[int, pareto.Point] = {}
        self._pareto_written: Optional[int] = None
        self._observed = 0
        #: The sweep-wide cap on platform backtests in flight (None at concurrency 1,
        #: where everything runs one at a time anyway).
        self.slots: Optional[_PlatformSlots] = (
            _PlatformSlots(self.spec.concurrency, name=f"Sweep {batch_id}")
            if int(self.spec.concurrency or 1) > 1 else None
        )
        #: Name of the strategy whose search raised first (concurrent strategies only).
        self.failed_strategy: Optional[str] = None

    @property
    def processed(self) -> int:
        """Candidates the batch has served in total, the stored ones included."""
        return self.done + self.completed + self.skipped + self.failed

    def progress(self) -> None:
        # A resume continues the batch's own counters: the candidates it served
        # before this run (done_*) stay counted while its own add to them.
        self.db.set_batch_progress(
            self.batch_id, total=self.total_batch,
            completed=self.done_completed + self.completed,
            skipped=self.done_skipped + self.skipped,
            failed=self.done_failed + self.failed,
        )
        self.manager._emit({
            "type": "sweep_progress", "batch_id": self.batch_id, "total": self.total_batch,
            "completed": self.done_completed + self.completed,
            "skipped": self.done_skipped + self.skipped,
            "failed": self.done_failed + self.failed,
        })

    # -- best / pareto bookkeeping ----------------------------------------

    def observe(self, run_id: Optional[int], values: Optional[list[float]]) -> None:
        if run_id is None:
            return
        again = run_id in self.members
        self.members[run_id] = values
        self._observed += 1
        point = pareto.orient(values, self.objectives)
        if len(self.objectives) == 1:
            if point is not None and (
                self.best is None or point[0] > self.best[1] or (point[0] == self.best[1] and run_id < self.best[0])
            ):
                self.best = (run_id, point[0])
                self.db.set_batch_summary(self.batch_id, best_run_id=run_id, best_score=values[0])
            return
        # Multi-objective: the front of the members so far, kept up to date at
        # every observation (the queue card's "Pareto front: N runs" agrees
        # with GET /pareto while the sweep runs).
        if again:
            self.front = self._front_of_members()
        elif point is not None and not any(pareto.dominates(other, point) for other in self.front.values()):
            self.front = {rid: p for rid, p in self.front.items() if not pareto.dominates(point, p)}
            self.front[run_id] = point
        size = len(self.front)
        if size != self._pareto_written:
            self._pareto_written = size
            self.db.set_batch_summary(self.batch_id, pareto_size=size)

    def _front_of_members(self) -> dict[int, pareto.Point]:
        ids = list(self.members)
        points = [pareto.orient(self.members[rid], self.objectives) for rid in ids]
        fronts = pareto.non_dominated_sort_points(points)
        return {ids[i]: points[i] for i in fronts[0]} if fronts else {}

    def pareto_size(self) -> int:
        return len(self._front_of_members())

    # -- evaluation -------------------------------------------------------

    async def evaluate(self, entry: StrategyPlan, params: dict[str, Any], meta: dict[str, Any],
                       priority: int = 0, clock: Optional[_StrategyClock] = None) -> Optional[list[float]]:
        """Evaluate one candidate of ``entry``: memo, shared in-flight result, cache or platform.

        ``priority`` is the strategy's index in the plan (who gets a free
        platform slot first when strategies run concurrently); ``clock`` is
        the strategy's Optuna timeout clock, told when its candidates wait for
        a slot.
        """
        control = self.control
        while True:
            if not control.running.is_set():
                await control.running.wait()  # paused: start nothing new
            if control.cancel.is_set():
                return None

            candidate = self.manager.candidate(entry, params, self.data_source)
            key = candidate.run_hash
            if key in self.memo:
                # The same candidate again within this sweep (e.g. two selected
                # strategies with the same identity): never bill (or retry a
                # failure) twice.
                self._count_repeat(key)
                return self.memo[key]
            shared = self.pending.get(key)
            if shared is None:
                break
            # This very candidate is being evaluated right now (another
            # strategy, or a twin in this strategy's window): share its
            # result. shield(): cancelling this waiter must not cancel the
            # owner's evaluation.
            try:
                values = await asyncio.shield(shared)
            except _SharedEvaluationAbandoned:
                continue  # the owner stopped without a result: decide again
            self._count_repeat(key)
            return values

        future = asyncio.get_running_loop().create_future()
        future.add_done_callback(_retrieve_exception)
        self.pending[key] = future
        try:
            values = await self._evaluate_once(entry, candidate, meta, priority, clock)
        except _NotSubmitted:
            self._settle(key, future, _SharedEvaluationAbandoned())
            return None
        except Exception as exc:
            # Name the strategy where the error started: a twin waiting for
            # this evaluation re-raises the same exception from its own search.
            if getattr(exc, "_sweep_strategy", None) is None:
                with contextlib.suppress(AttributeError, TypeError):
                    exc._sweep_strategy = entry.name
            self._settle(key, future, exc)
            raise
        except BaseException:  # cancelled: a waiter decides again (and sees the cancel)
            self._settle(key, future, _SharedEvaluationAbandoned())
            raise
        self.memo[key] = values
        self._settle(key, future, None, values)
        return values

    def _settle(self, key: str, future: asyncio.Future, error: Optional[BaseException],
                values: Optional[list[float]] = None) -> None:
        if self.pending.get(key) is future:
            del self.pending[key]
        if future.done():
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(values)

    def _count_repeat(self, key: str) -> None:
        """Count a repeat served from this sweep's own result for ``key``.

        Skipped (nothing billed) when that result is reused; failed, with the
        same error, when it is a failure without a result: a repeat of a
        failure is no cache hit, and a sweep whose every candidate failed ends
        ``failed``.
        """
        error = self.failures.get(key) if self.memo.get(key) is None else None
        if error is not None:
            self.failed += 1
            self.errors[error] += 1
        else:
            self.skipped += 1
        self.progress()

    def _platform_slot(self, priority: int, clock: Optional[_StrategyClock] = None):
        """The sweep-wide platform slot (a no-op yielding None at concurrency 1)."""
        return self.slots.slot(priority, clock) if self.slots is not None else contextlib.nullcontext()

    async def _evaluate_once(self, entry: StrategyPlan, candidate: Candidate, meta: dict[str, Any],
                             priority: int = 0, clock: Optional[_StrategyClock] = None):
        db = self.db
        merged, code, generation_error = candidate.params, candidate.code, candidate.error
        fingerprint, run_hash = candidate.fingerprint, candidate.run_hash
        link_meta = {"trial_number": meta.get("trial_number"), "generation": meta.get("generation")}
        existing = self.manager.cached_run(candidate, self.data_source, self.spec.overwrite_existing)
        if existing is not None:
            values = pareto.objective_values(existing, self.objectives)
            db.link_run_to_batch(self.batch_id, existing["id"], cached=True, objective_values=values, **link_meta)
            self.skipped += 1
            self.observe(existing["id"], values)
            self.progress()
            return values

        common = dict(
            batch_id=self.batch_id, param_hash=run_hash, strategy_id=entry.strategy_id, params=merged,
            data_source=self.data_source, code_fingerprint=fingerprint,
        )
        values: Optional[list[float]] = None
        attempt_failed = True
        error_key = ""
        if generation_error is not None:
            if isinstance(generation_error, InvalidCandidateError):
                message = f"Invalid definition for these parameters (not sent to the platform): {generation_error}"
            else:
                message = f"Could not generate Starlark for these parameters: {generation_error}"
            run_id = db.save_backtest_run(starlark_code="", status="failed", error_message=message, **common)
            self.failed += 1
            error_key = message[:200]
            self.errors[error_key] += 1
        else:
            try:
                async with self._platform_slot(priority, clock) as ticket:
                    # A slot may take a while to free up: honour a pause or
                    # cancel that arrived meanwhile before submitting.
                    await _wait_while_paused(self.control)
                    code, results_obj, metrics, _trades = await self.manager._run_candidate_preview(
                        self.api_client, entry.strategy_id, entry.signal_type, merged, starlark_code=code,
                        control=self.control, ticket=ticket,
                    )
                run_id = db.save_backtest_run(
                    starlark_code=code, status="completed", metrics=metrics,
                    raw_response=_raw_payload(results_obj) or {"source_hash": getattr(results_obj, "source_hash", None)},
                    source_hash=getattr(results_obj, "source_hash", None), **common,
                )
                self.completed += 1
                attempt_failed = False
            except (asyncio.CancelledError, _NotSubmitted):
                raise
            except Exception as exc:
                run_id = db.save_backtest_run(
                    starlark_code=code or "", status="failed", error_message=str(exc),
                    raw_response=getattr(exc, "raw_payload", None), **common,
                )
                self.failed += 1
                error_key = str(exc)[:200]
                self.errors[error_key] += 1
        # Read the objective back from the persisted row: one source for fresh
        # and cached scores. A failed re-run that kept an earlier completed
        # result (same code and source) still yields that result.
        row = db.get_backtest_run(run_id) if run_id is not None else None
        kept_earlier_result = False
        if row is not None and row.get("status") == "completed":
            values = pareto.objective_values(row, self.objectives)
            kept_earlier_result = attempt_failed
        elif attempt_failed:
            self.failures[run_hash] = error_key  # a repeat of this candidate fails the same way
        if run_id is not None:
            db.link_run_to_batch(self.batch_id, run_id, cached=kept_earlier_result,
                                 objective_values=values, **link_meta)
        self.observe(run_id, values)
        self.progress()
        return values

    def failure_summary(self) -> str:
        if not self.errors:
            return "Every candidate failed."
        message, count = self.errors.most_common(1)[0]
        others = self.failed - count
        tail = f" ({others} other failure(s) with different errors)" if others > 0 else ""
        return f"All {self.failed} candidate(s) failed. Most common error ({count}x): {message}{tail}"


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------


class OptimizerManager:
    """Plans, runs and controls parameter sweeps."""

    #: Seconds a cancelled sweep gets to abandon its previews and record state.
    CANCEL_GRACE_SECONDS = 15.0
    #: Seconds allowed for one best-effort abandon call.
    ABANDON_TIMEOUT_SECONDS = 5.0
    #: Seconds between heartbeats written for the batches this process runs.
    HEARTBEAT_SECONDS = 15.0
    #: A batch owned by another process is only treated as orphaned once its
    #: heartbeat is this old (that process crashed, was killed or suspended).
    STALE_AFTER_SECONDS = 90.0
    #: Seconds between checks for batches whose owning process stopped.
    ORPHAN_CHECK_SECONDS = 30.0
    #: Longest time a hard-killed process's batches stay "active" after the
    #: kill before the orphan watch closes them (module docstring,
    #: "Restart-recovery delay").
    RECOVERY_WINDOW_SECONDS = STALE_AFTER_SECONDS + ORPHAN_CHECK_SECONDS
    #: First wait (doubling up to the max) when the platform refuses a new
    #: backtest because the account is at its active-backtest limit.
    CAPACITY_BACKOFF_SECONDS = 5.0
    CAPACITY_BACKOFF_MAX_SECONDS = 60.0
    #: Each capacity back-off timer is stretched by a random 0..25 %, so N
    #: refused submissions do not retry in lockstep. The timer is never
    #: shorter than the refusal's Retry-After (which the client caps at
    #: 120 s); a backtest of the same sweep finishing ends it earlier.
    CAPACITY_JITTER = 0.25
    #: Consecutive polls of one backtest that may end in an authentication
    #: error (a re-login in progress or failing) before the candidate fails
    #: and its backtest is abandoned.
    AUTH_ERROR_POLLS = 3

    def __init__(self, api_client_factory=None, db=None, preview_timeout: float = 3600.0):
        """
        Args:
            api_client_factory: Callable returning the API client used to run
                backtests (None when not logged in: the sweep fails at once).
            db: Optional database instance (defaults to the global singleton).
            preview_timeout: Seconds one platform backtest may take.
        """
        self.db = db if db is not None else get_database()
        self.api_client_factory = api_client_factory
        self.preview_timeout = preview_timeout
        self.active_sweeps: dict[int, asyncio.Task] = {}
        self._controls: dict[int, _Control] = {}
        self._listeners: list[Callable[[dict[str, Any]], Any]] = []
        self._lock_obj: Optional[asyncio.Lock] = None
        self._abandon_tasks: set[asyncio.Task] = set()
        self._lock_loop: Optional[asyncio.AbstractEventLoop] = None
        #: Identifies this server process on the batches it runs, so a second
        #: process sharing the database never closes them while they are alive.
        self.owner_token = f"pid{os.getpid()}-{secrets.token_hex(6)}"
        self._owned: set[int] = set()
        self._heartbeat_task: Optional[asyncio.Task] = None
        self._heartbeat_wake: Optional[asyncio.Event] = None
        self._orphan_watch_task: Optional[asyncio.Task] = None
        #: Platform gauges of this process (all sweeps), see :meth:`platform_stats`.
        self._backtests_in_flight = 0
        self._submissions_waiting = 0
        self.capacity_refusals = 0

    # -- infrastructure ---------------------------------------------------

    @property
    def _run_lock(self) -> asyncio.Lock:
        """The sweep serialisation lock of the running event loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if self._lock_obj is None or (loop is not None and self._lock_loop is not loop):
            self._lock_obj = asyncio.Lock()
            self._lock_loop = loop
        return self._lock_obj

    @property
    def cancel_events(self) -> dict[int, asyncio.Event]:
        return {batch_id: control.cancel for batch_id, control in self._controls.items()}

    def add_listener(self, callback: Callable[[dict[str, Any]], Any]) -> None:
        """Register a callback for sweep events (status changes and progress)."""
        self._listeners.append(callback)

    def _emit(self, event: dict[str, Any]) -> None:
        for callback in list(self._listeners):
            try:
                callback(event)
            except Exception:  # a broken listener must never stop a sweep
                logger.exception("sweep event listener failed")

    def _set_status(self, batch_id: int, status: str, **kwargs) -> None:
        self.db.update_sweep_batch_status(batch_id, status, **kwargs)
        self._emit({"type": "sweep_status", "batch_id": batch_id, "status": status})

    def platform_stats(self) -> dict[str, int]:
        """Read-only platform gauges of this process (``GET /api/system/status``).

        ``backtests_in_flight``: candidates between submit and result (or
        abandon) right now, over all sweeps; ``submissions_waiting``: those of
        them backing off after a capacity refusal; ``capacity_refusals``:
        refusals since the server started (each is retried, none fails a
        candidate by itself).
        """
        return {
            "backtests_in_flight": self._backtests_in_flight,
            "submissions_waiting": self._submissions_waiting,
            "capacity_refusals": self.capacity_refusals,
        }

    def is_active(self, batch_id: int) -> bool:
        """True when this process has a live task for the batch."""
        task = self.active_sweeps.get(batch_id)
        if task is None or task.done():
            return False
        try:
            return task.get_loop() is asyncio.get_running_loop()
        except RuntimeError:
            return True

    def create_optimizer(self, sweep_mode: str, **params) -> Optimizer:
        """Optimizer for a mode; ``params`` are the mode's settings."""
        if sweep_mode == "grid":
            return GridSearchOptimizer(seed=params.get("seed"))
        if sweep_mode in ("optuna", "pareto"):
            return OptunaOptimizer(
                seed=params.get("seed"),
                timeout_s=params.get("timeout_s"),
                sampler="nsga2" if sweep_mode == "pareto" else "tpe",
                population_size=params.get("population_size") if sweep_mode == "pareto" else None,
                clock=params.get("clock"),
            )
        if sweep_mode == "genetic":
            allowed = ("population_size", "generations", "crossover_rate", "mutation_rate",
                       "elitism_size", "tournament_size", "seed")
            return GeneticOptimizer(**{k: params[k] for k in allowed if params.get(k) is not None})
        raise ValueError(f"Unknown sweep mode: {sweep_mode}")

    def calculate_param_hash(
        self,
        strategy_id: str,
        signal_type: str,
        params: dict[str, Any],
        code_fingerprint: Optional[str] = None,
        data_source: Optional[str] = None,
    ) -> str:
        """Run identity; see :func:`backend.optimizers.params.param_hash`."""
        return param_hash(strategy_id, signal_type, params, code_fingerprint, data_source)

    def candidate(self, entry: StrategyPlan, params: dict[str, Any], data_source: str) -> Candidate:
        """Merge, validate and generate one candidate and compute its run identity.

        The generator's single source of truth decides first: a candidate it
        refuses (a swept value that breaks a wing, contradicts the structure
        ...) carries an :class:`InvalidCandidateError` with the readable
        reasons and is recorded as failed, unbilled. Used by running sweeps
        and by :meth:`preview_sweep`.
        """
        merged = canonical_params({**entry.base_params, **params})
        code: Optional[str] = None
        error: Optional[Exception] = None
        problems = self._definition_problems(entry.signal_type, merged)
        if problems:
            error = InvalidCandidateError("; ".join(problems))
        else:
            try:
                code = self._generate_code(entry.strategy_id, entry.signal_type, merged)
            except Exception as exc:  # the candidate cannot be expressed; record why
                error = exc
        fingerprint = code_fingerprint(code)
        run_hash = param_hash(entry.strategy_id, entry.signal_type, merged, fingerprint or "no-code", data_source)
        return Candidate(params=merged, code=code, error=error, fingerprint=fingerprint, run_hash=run_hash)

    def cached_run(self, candidate: Candidate, data_source: str, overwrite_existing: bool) -> Optional[dict[str, Any]]:
        """The stored run that serves ``candidate`` from cache, or None (:func:`is_cache_hit`)."""
        if overwrite_existing:
            return None
        existing = self.db.get_run_by_param_hash(candidate.run_hash)
        return existing if is_cache_hit(existing, candidate.fingerprint, data_source, overwrite_existing) else None

    @staticmethod
    def _strategy_spec(spec: SweepSpec, entry: StrategyPlan) -> SweepSpec:
        """``spec`` with the optimizer settings the plan fixed for ``entry`` (:attr:`StrategyPlan.optimizer_params`)."""
        if not entry.optimizer_params:
            return spec
        block = "genetic_params" if spec.sweep_mode == "genetic" else "optuna_params"
        return SweepSpec(**{**spec.to_json(), block: {**(getattr(spec, block) or {}), **entry.optimizer_params}})

    def _optimizer_for(self, spec: SweepSpec, index: int, clock: Optional[Callable[[], float]] = None) -> Optimizer:
        """The optimizer that searches the ``index``-th strategy of ``spec``
        (pass :meth:`_strategy_spec` to include what the plan fixed for it)."""
        if spec.sweep_mode in ("optuna", "pareto"):
            params = dict(spec.optuna_params or {})
        elif spec.sweep_mode == "genetic":
            params = dict(spec.genetic_params or {})
        else:
            params = {}
        if params.get("seed") is not None:
            # A distinct, reproducible stream per strategy, kept inside the
            # 0..2**32-1 range numpy and Optuna accept.
            params["seed"] = strategy_seed(params["seed"], index)
        params["clock"] = clock
        return self.create_optimizer(spec.sweep_mode, **params)

    # -- planning ---------------------------------------------------------

    def plan_sweep(self, spec: SweepSpec) -> SweepPlan:
        """Validate a sweep and build one search space per strategy.

        Raises :class:`SweepValidationError` listing every problem.
        """
        problems: list[tuple[tuple, str]] = []
        if spec.sweep_mode not in SWEEP_MODES:
            problems.append((("sweep_mode",), f"Unknown sweep_mode {spec.sweep_mode!r}; use {', '.join(SWEEP_MODES)}."))
        try:
            objectives = pareto.normalise_objectives(spec.objectives)
        except ValueError as exc:
            objectives = []
            problems.append((("objectives",), str(exc)))
        if not objectives:
            problems.append((("objectives",), "Give an objective metric and direction."))
        for i, objective in enumerate(objectives):
            if objective["metric"] not in OBJECTIVE_METRICS:
                problems.append((("objectives", i, "metric"),
                                 f"Unknown objective metric {objective['metric']!r}; use one of "
                                 f"{', '.join(OBJECTIVE_METRICS)}."))
        if len({o["metric"] for o in objectives}) != len(objectives):
            problems.append((("objectives",), "Each objective metric may appear only once."))
        if spec.sweep_mode == "pareto" and len(objectives) < 2:
            problems.append((("objectives",), "sweep_mode 'pareto' needs at least two objectives."))
        # Settings of another mode would be silently ignored (and the budget
        # with them): refuse them instead of running a different sweep.
        for block, modes in (("optuna_params", ("optuna", "pareto")), ("genetic_params", ("genetic",))):
            given = sorted(k for k, v in (getattr(spec, block) or {}).items() if v is not None)
            if given and spec.sweep_mode in SWEEP_MODES and spec.sweep_mode not in modes:
                problems.append(((block,), (
                    f"{block} ({', '.join(given)}) applies to sweep_mode {' or '.join(repr(m) for m in modes)} "
                    f"only; this sweep is {spec.sweep_mode!r}, which would ignore it. Remove {block} or "
                    f"change the mode."
                )))

        # Swept parameters (strategy independent).
        swept: dict[str, list[Any]] = {}
        notes: list[str] = []
        if not spec.grid_params:
            problems.append((("grid_params",), "Provide at least one sweep parameter range or values list."))
        for raw_name, range_spec in (spec.grid_params or {}).items():
            name = normalise_param_name(str(raw_name))
            loc = ("grid_params", str(raw_name))
            if name not in ALL_PARAMS:
                problems.append((loc, f"Unknown parameter {raw_name!r}."))
                continue
            if name in swept:
                problems.append((loc, f"{raw_name} and another entry both set {name}."))
                continue
            if (isinstance(range_spec, dict) and "values" not in range_spec and "axes" not in range_spec
                    and "ranges" not in range_spec
                    and ALL_PARAMS[name].get("param_type") != "number"):
                from ..param_catalog import TIME_PARAMS

                if name not in TIME_PARAMS:
                    # Before expanding: a non-numeric non-time range should ask for values list.
                    problems.append((loc, f"{name} is not numeric; give a values list instead of min/max."))
                    continue
            try:
                raw_values = expand_range(name, range_spec)
            except ValueError as exc:
                problems.append((loc, str(exc)))
                continue
            values, rejected = prepare_values(name, raw_values)
            if rejected:
                shown = ", ".join(repr(v) for v in rejected[:5]) + (" ..." if len(rejected) > 5 else "")
                problems.append((loc, f"{name}: invalid sweep value(s) {shown} ({_allowed_text(ALL_PARAMS[name])})."))
                continue
            values, folded = fold_same_backtest(name, values)
            if folded:
                pairs = "; ".join(
                    f"{dropped!r} is the same backtest as {kept!r} (both trade at "
                    f"{identity_params({name: kept})[name]}), so only {kept!r} is swept" for dropped, kept in folded)
                notes.append(f"{name}: {pairs}.")
            swept[name] = values

        # Strategies.
        strategies: list[tuple[str, dict[str, Any]]] = []
        if not spec.strategy_ids:
            problems.append((("strategy_ids",), "Select at least one strategy."))
        for uuid in dict.fromkeys(spec.strategy_ids or []):
            row = self.db.get_strategy(uuid)
            if row is None:
                problems.append((("strategy_ids",), f"Strategy {uuid} does not exist (re-select it in the builder)."))
            else:
                strategies.append((uuid, row))

        # A graduated schedule only changes a candidate when the exit method
        # reads it. Sweeping EXIT_METHOD itself varies the method, so any
        # schedule in the space is read for the candidates that pick its
        # method (the base is then just the default). A fixed strategy's
        # EXIT_METHOD, however, must be the schedule's companion, or every
        # value generates the same code: refuse that plan instead of running
        # a dead sweep. A companion fixed in the base is a legitimate fixed
        # strategy override, so the schedule need not already be in the base.
        from ..engine_parts import exit_method as _exit_method

        def _swept_method(swept_values: list[Any]) -> Optional[str]:
            methods = {str(v).strip().lower() for v in swept_values}
            return next(iter(methods)) if len(methods) == 1 else None

        plans: list[StrategyPlan] = []
        used: set[str] = set()
        _ALWAYS_SWEEPABLE_WINDOW_PARAMS = frozenset({
            "ENTRY_MODE", "ENTRY_TIME_START", "ENTRY_WINDOW_MINUTES", "SCAN_INTERVAL_MINUTES", "CONDITION_POLICY",
        })
        for index, (uuid, row) in enumerate(strategies):
            base = _strategy_params(row)
            names = [n for n in swept if n in base or n in _ALWAYS_SWEEPABLE_WINDOW_PARAMS]
            swept_method = _swept_method(swept["EXIT_METHOD"]) if "EXIT_METHOD" in swept else None
            if swept_method is None and "EXIT_METHOD" in swept:
                # EXIT_METHOD varies: every schedule value is read by some
                # candidate, and a swept schedule with no base value is a
                # fixed strategy override (the method supplies it).
                for param in _GRADUATED_SIGN:
                    if param in swept and param not in names:
                        names.append(param)
            else:
                # The method is fixed, by a swept constant or by the base: a
                # swept schedule for its companion is a fixed override and
                # need not already be in the base.
                effective_method = swept_method if swept_method is not None else _exit_method(base)
                for param, companion in (("GRADUATED_TP", "graduated_tp"), ("GRADUATED_SL", "graduated_sl")):
                    if param in swept and param not in names and effective_method == companion:
                        names.append(param)
            used.update(names)
            label = row.get("name") or row.get("strategy_id") or uuid
            signal_type = row.get("signal_type") or "time"
            # A swept schedule can supply the companion a method needs, so a
            # base whose only problem is a missing companion that the sweep
            # always supplies is sweepable: judge the base with the first
            # swept value of each schedule the method reads.
            probe = dict(base)
            effective = swept_method if swept_method is not None else _exit_method(base)
            if "EXIT_METHOD" in swept and swept_method is not None:
                probe["EXIT_METHOD"] = swept_method
            if effective == "graduated_tp" and "GRADUATED_TP" in swept and "GRADUATED_TP" not in base:
                probe["GRADUATED_TP"] = swept["GRADUATED_TP"][0]
            if effective == "graduated_sl" and "GRADUATED_SL" in swept and "GRADUATED_SL" not in base:
                probe["GRADUATED_SL"] = swept["GRADUATED_SL"][0]
            # A stored definition the generator refuses (a row saved before
            # validation covered structures, wings and entry models) would
            # fail every candidate: refuse the sweep up front instead.
            base_problems = self._definition_problems(signal_type, probe)
            if base_problems:
                problems.append((("strategy_ids",), (
                    f"Strategy '{label}' cannot be swept: its saved definition is invalid: "
                    f"{'; '.join(base_problems)} Edit and save the strategy first."
                )))
                continue
            if swept and not names:
                problems.append((("strategy_ids",),
                                 f"Strategy '{label}' defines none of the swept parameters "
                                 f"({', '.join(swept)}); deselect it or sweep its own parameters."))
                continue
            # A graduated schedule the method does not read is a dead sweep:
            # every value generates the same code. Only a varying swept
            # EXIT_METHOD can read a schedule; a fixed method (from the base
            # or a swept constant) that is not the schedule's companion is
            # refused here.
            dead: list[str] = []
            if swept_method is not None or "EXIT_METHOD" not in swept:
                effective = swept_method if swept_method is not None else _exit_method(base)
                for param, companion in (("GRADUATED_TP", "graduated_tp"), ("GRADUATED_SL", "graduated_sl")):
                    if param in names and effective != companion:
                        dead.append(param)
                        problems.append((("grid_params", param), (
                            f"Strategy '{label}' runs EXIT_METHOD={effective!r}, which does not read "
                            f"{param}, so sweeping it would generate the same code for every value. "
                            f"Set EXIT_METHOD to {companion!r} (or sweep EXIT_METHOD), or drop {param}."
                        )))
            if dead:
                continue
            if not names:
                continue
            space = ParamSpace({n: swept[n] for n in names})
            fixed: dict[str, Any] = {}
            budget = self._budget(spec, space, problems, label, fixed, notes)
            plans.append(StrategyPlan(
                strategy_uuid=uuid, strategy_id=row["strategy_id"], name=str(label),
                signal_type=signal_type, base_params=base, space=space, budget=budget,
                optimizer_params=fixed,
            ))
        if strategies:
            for name in swept:
                if name not in used:
                    problems.append((("grid_params", name),
                                     f"{name} is not defined by any selected strategy; add it to the strategy first."))

        plan = SweepPlan(spec=SweepSpec(**{**spec.to_json(), "objectives": objectives}), strategies=plans,
                         notes=notes)
        if plans and plan.total_budget > MAX_TRIAL_BUDGET:
            problems.append(((), (
                f"The sweep would evaluate {plan.total_budget} candidates (search space {plan.search_space} "
                f"over {len(plans)} strateg{'y' if len(plans) == 1 else 'ies'}); the trial budget is capped at "
                f"{MAX_TRIAL_BUDGET}. Lower budget_pct / n_trials or narrow the ranges."
            )))
        if problems:
            raise SweepValidationError(problems)
        return plan

    def _budget(self, spec: SweepSpec, space: ParamSpace, problems: list, label: str,
                fixed: Optional[dict[str, Any]] = None, notes: Optional[list[str]] = None) -> int:
        """One strategy's trial budget (the trials its search evaluates); refusals go to ``problems``.

        ``fixed`` receives optimizer settings the budget depends on, which the
        launch must use as planned (:attr:`StrategyPlan.optimizer_params`);
        ``notes`` what the plan preview should say about the budget.
        """
        fixed = {} if fixed is None else fixed
        size = space.size
        mode = spec.sweep_mode
        if mode in ("optuna", "pareto"):
            n_trials = (spec.optuna_params or {}).get("n_trials")
            budget = min(size, int(n_trials)) if n_trials else budget_from_pct(size, spec.budget_pct)
            population = (spec.optuna_params or {}).get("population_size")
            if mode == "pareto" and population and budget < 2 * int(population) and budget < size:
                problems.append((("optuna_params", "population_size"), (
                    f"Strategy '{label}': NSGA-II needs a trial budget of at least 2 x population_size "
                    f"({2 * int(population)}) to evolve beyond its random first generation; the budget is "
                    f"{budget} (search space {size}). Raise n_trials or lower population_size."
                )))
            return budget
        if mode == "genetic":
            params = spec.genetic_params or {}
            n_trials = params.get("n_trials")
            budget = min(size, int(n_trials)) if n_trials else budget_from_pct(size, spec.budget_pct)
            population, generations = params.get("population_size"), params.get("generations")
            uncapped = budget
            if population and generations:
                budget = min(budget, int(population) * int(generations))
            elif generations and budget:
                # The search stops after `generations` of a population sized
                # from the budget. Fix that population for the launch and plan
                # exactly the trials it runs (a capped budget alone would size
                # a smaller population, so the search would stop earlier still).
                sized = min(default_population(budget), budget)
                if sized >= 2:  # a budget of 1 is one random candidate either way
                    fixed["population_size"] = sized
                budget = min(budget, sized * int(generations))
                if budget < uncapped and notes is not None:
                    notes.append(
                        f"Strategy '{label}': the genetic search stops after {int(generations)} generation(s) "
                        f"of {sized} (population_size sized from the budget), so it runs {budget} of the "
                        f"{uncapped} trials the budget allows."
                    )
            if population and budget < 2 * int(population) and budget < size:
                if generations and int(generations) < 2:
                    # population x 1 is always below 2 x population: only more
                    # generations help (plus a larger budget when that is short too).
                    loc = ("genetic_params", "generations")
                    fix = ("Set generations to at least 2 (generation 1 is only a random sample; breeding "
                           "starts in generation 2)")
                    fix += ", and raise the budget or lower population_size." if uncapped < 2 * int(population) else "."
                else:
                    loc = ("genetic_params", "population_size")
                    fix = "Raise the budget or lower population_size."
                problems.append((loc, (
                    f"Strategy '{label}': the genetic search needs a trial budget of at least 2 x "
                    f"population_size ({2 * int(population)}); the budget is {budget}. {fix}"
                )))
            return budget
        return budget_from_pct(size, spec.budget_pct)

    # -- plan preview -----------------------------------------------------

    #: Most search-space candidates one preview of an adaptive sweep (optuna,
    #: genetic, pareto) validates, generates and looks up in the cache. Grid
    #: previews always fit: their total budget is capped at MAX_TRIAL_BUDGET.
    PREVIEW_ENUMERATION_LIMIT = MAX_TRIAL_BUDGET
    #: Longest stretch (seconds) of candidate preparation between yields to
    #: the event loop, so a long preview never stalls other requests or a
    #: running sweep (each candidate costs one validation and one generation).
    PREVIEW_YIELD_SECONDS = 0.02

    async def preview_sweep(self, plan: SweepPlan, data_source: str) -> dict[str, Any]:
        """What launching ``plan`` would evaluate, serve from cache and backtest anew.

        Read-only: nothing is queued, stored or sent to the platform. Every
        candidate goes through the run's own steps (:meth:`candidate`,
        :meth:`cached_run` / :func:`is_cache_hit`, the optimizer's candidate
        choice), so the counts follow the cache rule exactly. Per strategy:

        * ``planned``: the trial budget (``StrategyPlan.budget``, the launch's
          per-strategy total); ``trials_min``/``trials_max`` bound how many of
          them the optimizer evaluates when not cancelled (a genetic
          ``generations`` cap, an Optuna ``timeout_s``).
        * ``cached``: planned candidates served from a stored run;
          ``invalid``: refused by the validator/generator (recorded failed,
          unbilled); ``duplicates``: repeats of a candidate this sweep
          evaluates earlier (an earlier strategy, or an earlier trial with the
          same run identity), served from it, unbilled (a repeat of a
          refused candidate counts as ``invalid``: the run records it failed
          too); ``new``: fresh platform backtests. For a grid all four are
          exact and sum to ``planned``. A candidate two strategies share is
          credited to the earlier one in plan order; at concurrency > 1 the
          later strategy may reach it first, so the per-strategy split of
          ``new`` and ``duplicates`` can differ from the run while the
          totals hold.
        * ``warnings`` also lists what planning changed in the request
          (:attr:`SweepPlan.notes`), e.g. swept values that are one backtest.
        * Adaptive modes choose candidates from earlier results, so only bounds
          are certain: ``cached_min``..``cached_max`` and ``new_min``..
          ``new_max`` (pigeonhole over the enumerated space: the trials are
          distinct candidates, grouped by run identity). ``cached`` / ``new`` /
          ``invalid`` / ``duplicates`` are null unless their bounds coincide
          (e.g. nothing in the space is cached, or the budget covers the whole
          space).
        * ``cached_in_space``: candidates of the whole search space with a
          cache-valid stored run (null when the space was not enumerated:
          budgeted grids, adaptive spaces above
          :attr:`PREVIEW_ENUMERATION_LIMIT`).

        Backtest windows: ``latest_window`` is the newest window seen for
        ``data_source`` (:meth:`Database.latest_window`). The cache rule does
        not look at windows, so a run completed on an earlier day is reused
        although the platform's window has grown since; ``stale_cache`` counts
        the cached runs the sweep would reuse that end before
        ``latest_window`` or record no window, and ``window_warning`` says so
        (also one of ``warnings``). Grid: exact. Adaptive: exact when the
        optimizer certainly evaluates the whole space, otherwise an upper
        bound (``exact`` false, "Up to N ..."): the cached runs of the
        enumerated space, or for a space above
        :attr:`PREVIEW_ENUMERATION_LIMIT` the strategy's stored completed runs
        of ``data_source`` that could be cache hits
        (:meth:`Database.runs_before_window`), at most its trial maximum. Both
        are null when there are none (or with ``overwrite_existing``).

        The counts are a snapshot: the launch re-plans when it starts, and
        sweeps ahead of it in the queue may store results meanwhile.
        """
        spec = plan.spec
        grid = spec.sweep_mode == "grid"
        overwrite = bool(spec.overwrite_existing)
        warnings: list[str] = []
        if overwrite:
            warnings.append("overwrite_existing is on: stored results are re-run, nothing is served from cache.")
        warnings.extend(plan.notes)
        allowance = self.PREVIEW_ENUMERATION_LIMIT
        evaluated: set[str] = set()          # grid: identities evaluated earlier in this sweep (its memo)
        refused: set[str] = set()            # grid: those of them the validator / generator refused
        maybe_earlier: set[str] = set()      # adaptive: identities an earlier strategy may evaluate
        earlier_unknown: set[tuple[str, str]] = set()  # adaptive: earlier strategies not enumerated
        earlier_identities: set[tuple[str, str]] = set()
        last_yield = time.monotonic()
        out: list[dict[str, Any]] = []
        latest_of = getattr(self.db, "latest_window", None)
        latest = latest_of(data_source) if callable(latest_of) else None
        latest_to = (latest or {}).get("window_to")
        # Cached runs (id -> window_to) the sweep reuses for sure / may reuse.
        reused_sure: dict[int, Optional[str]] = {}
        reused_maybe: dict[int, Optional[str]] = {}
        # Strategies whose space is not enumerated: strategy_id -> the most
        # trials they run (their stale cached runs are bounded by count).
        unenumerated: dict[str, int] = {}

        def known(lo: int, hi: int) -> Optional[int]:
            return lo if lo == hi else None

        for index, entry in enumerate(plan.strategies):
            optimizer = self._optimizer_for(self._strategy_spec(spec, entry), index)
            fewest, most = optimizer.trial_bounds(entry.space, entry.budget)
            size = entry.space.size
            identity = (entry.strategy_id, entry.signal_type)
            shared_identity = identity in earlier_identities
            label = entry.name
            if grid:
                points = itertools.islice(optimizer.candidates(entry.space, entry.budget), entry.budget)
            elif size <= allowance:
                points = entry.space.iter_all()
                allowance -= size
            else:
                points = None

            counts: Counter[str] = Counter()
            in_space_cached = 0
            hashes: set[str] = set()
            hits: dict[int, Optional[str]] = {}
            # adaptive: space candidates per run identity, and each identity's kind
            # (two candidates of one identity are one backtest: the second trial is a repeat).
            class_size: Counter[str] = Counter()
            class_kind: dict[str, str] = {}
            if points is not None:
                for params in points:
                    candidate = self.candidate(entry, params, data_source)
                    hit = self.cached_run(candidate, data_source, overwrite)
                    if hit is not None:
                        kind = "cached"
                        in_space_cached += 1
                        hits[hit["id"]] = hit.get("window_to")
                    else:
                        kind = "invalid" if candidate.error is not None else "new"
                    if grid:
                        if candidate.run_hash in evaluated:
                            # A repeat is served from the first evaluation, except that a
                            # repeat of a refused one is recorded failed (_SweepRun._count_repeat).
                            kind = "invalid" if candidate.run_hash in refused else "duplicates"
                        elif kind == "invalid":
                            refused.add(candidate.run_hash)
                        counts[kind] += 1
                        evaluated.add(candidate.run_hash)
                    else:
                        hashes.add(candidate.run_hash)
                        repeatable = candidate.run_hash in maybe_earlier or identity in earlier_unknown
                        counts[f"maybe_{kind}" if repeatable else kind] += 1
                        class_size[candidate.run_hash] += 1
                        class_kind[candidate.run_hash] = f"maybe_{kind}" if repeatable else kind
                    if time.monotonic() - last_yield >= self.PREVIEW_YIELD_SECONDS:
                        await asyncio.sleep(0)  # keep the server (and running sweeps) responsive
                        last_yield = time.monotonic()

            if grid:
                cached_lo = cached_hi = counts["cached"]
                new_lo = new_hi = counts["new"]
                invalid, duplicates = counts["invalid"], counts["duplicates"]
                cached_in_space: Optional[int] = in_space_cached if entry.budget >= size else None
            elif points is not None:
                # Pigeonhole over identities: the trials are distinct space
                # candidates, only the first trial of an identity is evaluated
                # (later ones repeat it), and an identity an earlier strategy
                # may evaluate ('maybe_') can be a repeat as well.
                sizes = {k: [class_size[h] for h, c in class_kind.items() if c == k]
                         for k in ("cached", "new", "invalid")}
                maybe_classes = sum(1 for c in class_kind.values() if c.startswith("maybe_"))
                maybe_points = sum(n for h, n in class_size.items() if class_kind[h].startswith("maybe_"))

                def bounds(kind: str) -> tuple[int, int]:
                    own = sizes[kind]
                    return _fewest_classes(own, fewest - (size - sum(own))), min(most, len(own) + maybe_classes)

                cached_lo, cached_hi = bounds("cached")
                new_lo, new_hi = bounds("new")
                invalid = known(*bounds("invalid"))
                firsts = sizes["cached"] + sizes["new"] + sizes["invalid"]
                duplicates = known(max(0, fewest - len(class_size)),
                                   most - _fewest_classes(firsts, most - maybe_points))
                cached_in_space = in_space_cached
                maybe_earlier |= hashes
                refused_in_space = counts["invalid"] + counts["maybe_invalid"]
                if invalid is None and refused_in_space:
                    warnings.append(
                        f"Strategy '{label}': {refused_in_space} of its {size} search-space candidates are refused "
                        f"by the definition validator; a trial that picks one is recorded as failed without a backtest."
                    )
            else:
                count = getattr(self.db, "count_backtest_runs", None)
                stored = 0 if overwrite else (
                    count(status="completed", strategy_id=entry.strategy_id) if callable(count) else most)
                cached_lo, cached_hi = 0, min(most, stored)
                new_lo, new_hi = 0, most
                invalid = None
                duplicates = None if shared_identity else 0
                cached_in_space = None
                earlier_unknown.add(identity)
                if not overwrite:
                    unenumerated[entry.strategy_id] = unenumerated.get(entry.strategy_id, 0) + most
                warnings.append(
                    f"Strategy '{label}': its search space ({size} candidates) is too large to check against the "
                    f"cache before the run (preview limit {self.PREVIEW_ENUMERATION_LIMIT} candidates); "
                    f"cached_max counts its stored completed runs."
                )
            earlier_identities.add(identity)

            if invalid:
                warnings.append(
                    f"Strategy '{label}': {invalid} planned candidate(s) are refused by the definition validator; "
                    f"they are recorded as failed without a backtest."
                )
            if duplicates:
                warnings.append(
                    f"Strategy '{label}': {duplicates} planned candidate(s) repeat a candidate an earlier strategy "
                    f"of this sweep evaluates; they reuse that result without a backtest."
                )
            if spec.sweep_mode == "pareto":
                population = optimizer.population_size or default_population(min(entry.budget, size))
                if spec.concurrency > population and entry.budget > population:
                    warnings.append(
                        f"Strategy '{label}': NSGA-II evaluates one generation of population_size ({population}) "
                        f"at a time, so this strategy has at most {population} of the sweep's "
                        f"{spec.concurrency} concurrent backtests in flight."
                    )
            row = {
                "strategy_uuid": entry.strategy_uuid,
                "strategy_id": entry.strategy_id,
                "name": label,
                "params": list(entry.space.names),
                "combinations": size,
                "planned": entry.budget,
                "trials_min": fewest,
                "trials_max": most,
                "cached": known(cached_lo, cached_hi),
                "new": known(new_lo, new_hi),
                "cached_min": cached_lo,
                "cached_max": cached_hi,
                "new_min": new_lo,
                "new_max": new_hi,
                "invalid": invalid,
                "duplicates": duplicates,
                "cached_in_space": cached_in_space,
            }
            row["exact"] = all(row[k] is not None for k in ("cached", "new", "invalid", "duplicates"))
            out.append(row)
            # A grid evaluates every planned candidate, and an adaptive search
            # whose fewest trials cover its space evaluates all of it; any
            # other adaptive search may pick only some of the hits (even when
            # how many is certain, e.g. a budget below an all-cached space).
            (reused_sure if grid or fewest >= size else reused_maybe).update(hits)

        def total(key: str) -> Optional[int]:
            values = [row[key] for row in out]
            return None if any(v is None for v in values) else sum(values)

        exact = all(row["exact"] for row in out)
        if not grid and not exact:
            warnings.insert(0, (
                f"sweep_mode '{spec.sweep_mode}' chooses its candidates from earlier results, so which ones it "
                f"evaluates is not known in advance: 'cached' and 'new' are null where they are not certain; "
                f"cached_min..cached_max and new_min..new_max bound them."
            ))
        if spec.sweep_mode in ("optuna", "pareto") and (spec.optuna_params or {}).get("timeout_s") is not None:
            warnings.append(
                "optuna_params.timeout_s may end a strategy's search before its planned trials run; "
                "the minimums allow for that."
            )
        count_batches = getattr(self.db, "count_sweep_batches", None)
        active = count_batches(ACTIVE_STATUSES) if callable(count_batches) else 0
        if active:
            warnings.append(
                f"{active} sweep(s) are queued or running; results they store before this sweep starts can turn "
                f"'new' candidates into cache hits."
            )
        stale_cache = stale_cache_summary(reused_sure, reused_maybe, latest_to,
                                          self._stale_bounds(unenumerated, latest_to, data_source))
        window_warning = stale_cache_warning(stale_cache)
        if window_warning:
            warnings.append(window_warning)
        return {
            "sweep_mode": spec.sweep_mode,
            "data_source": data_source,
            "overwrite_existing": overwrite,
            "total": plan.total_budget,
            "search_space": plan.search_space,
            "strategies": out,
            "cached_total": total("cached"),
            "new_total": total("new"),
            "cached_min_total": sum(row["cached_min"] for row in out),
            "cached_max_total": sum(row["cached_max"] for row in out),
            "new_min_total": sum(row["new_min"] for row in out),
            "new_max_total": sum(row["new_max"] for row in out),
            "exact": exact,
            "warnings": warnings,
            "latest_window": latest if latest and latest.get("window_to") else None,
            "stale_cache": stale_cache,
            "window_warning": window_warning,
        }

    def _stale_bounds(self, most_by_strategy: dict[str, int], latest_to: Optional[str],
                      data_source: str) -> list[dict[str, Any]]:
        """Upper bounds on the stale cached runs of strategies whose space was not enumerated.

        Per strategy id: its stored completed runs of ``data_source`` with the
        current metric formulas that end before ``latest_to`` or record no
        window (:meth:`Database.runs_before_window`; only they can be stale
        cache hits), each count capped at the trials the strategy runs. A
        database without the query gives no bound.
        """
        query = getattr(self.db, "runs_before_window", None)
        if not latest_to or not most_by_strategy or not callable(query):
            return []
        out = []
        for strategy_id, most in sorted(most_by_strategy.items()):
            found = query(latest_to, data_source, strategy_id=strategy_id, min_metrics_version=METRICS_VERSION)
            out.append({**found, "runs": min(found["runs"], most),
                        "unknown_window_runs": min(found["unknown_window_runs"], most)})
        return out

    # -- running ----------------------------------------------------------

    def start_sweep(
        self,
        batch_id: int,
        spec: SweepSpec,
        stored: Optional[dict[str, int]] = None,
    ) -> asyncio.Task:
        """Queue a sweep as a background task (held in :attr:`active_sweeps`).

        ``stored`` resumes an interrupted sweep: ``completed``/``skipped``/
        ``failed`` are the candidates the batch already served. Its plan is
        scaled back by their number, so the remaining budget runs and every
        finished candidate is reused from the cache (a plain restart would
        re-bill them), while its progress keeps counting them.
        """
        self._controls[batch_id] = _Control()
        self._mark_running(batch_id)
        # Active now, before the task runs, and without an event: a resume's
        # caller reads this status back and the heartbeat must not mistake the
        # batch for one another process closed. ``execute`` emits the real
        # ``running`` transition when it starts.
        self.db.update_sweep_batch_status(batch_id, "queued")
        self._claim(batch_id)
        task = asyncio.create_task(self.execute(batch_id, spec, stored=stored), name=f"sweep-{batch_id}")
        self.active_sweeps[batch_id] = task
        task.add_done_callback(lambda t, b=batch_id: self._task_done(b, t))
        return task

    def _mark_running(self, batch_id: int) -> None:
        """A batch runs again by choice: clear any "interrupted" flag.

        The sweep lock, the control state and the heartbeat all belong to this
        start, so a batch that runs now is no longer one the queue should offer
        to resume.
        """
        clear = getattr(self.db, "clear_batch_interrupt", None)
        if callable(clear):
            with contextlib.suppress(Exception):
                clear(batch_id)

    def mark_interrupted(self, batch_id: int, reason: str) -> None:
        """Record that a server stop interrupted ``batch_id``, so it can resume.

        Called by the shutdown and by :meth:`recover_orphans` before the batch is
        closed: "the server stopped" is the one reason a resume is a plain
        continuation, since the finished candidates are already stored.
        """
        mark = getattr(self.db, "mark_batch_interrupt", None)
        if not callable(mark):
            return
        try:
            mark(batch_id, reason)
        except Exception:
            logger.exception("Could not record how sweep %s was interrupted", batch_id)

    def _task_done(self, batch_id: int, task: asyncio.Task) -> None:
        if self.active_sweeps.get(batch_id) is task:
            self.active_sweeps.pop(batch_id, None)
            # A task cancelled before its first step never ran execute()'s
            # cleanup; drop its control state here.
            self._controls.pop(batch_id, None)
            self._release(batch_id)
        if task.cancelled():
            return
        exc = task.exception()  # retrieve, so it is never "never retrieved"
        if exc is not None:
            logger.error("Sweep %s stopped with an unexpected error", batch_id, exc_info=exc)

    async def run_sweep(
        self,
        batch_id: int,
        strategy_ids: list[str],
        sweep_mode: str,
        objective_metric: Optional[str] = None,
        objective_direction: Optional[str] = None,
        budget_pct: Optional[float] = 100.0,
        overwrite_existing: bool = False,
        concurrency: int = 1,
        optimizer_kwargs: Optional[dict[str, Any]] = None,
        objectives: Optional[list[dict[str, str]]] = None,
        grid_params: Optional[dict[str, Any]] = None,
        optuna_params: Optional[dict[str, Any]] = None,
        genetic_params: Optional[dict[str, Any]] = None,
    ) -> None:
        """Run a sweep in the current task (see :meth:`execute`)."""
        extra = optimizer_kwargs or {}
        spec = SweepSpec(
            strategy_ids=list(strategy_ids or []),
            sweep_mode=sweep_mode,
            objectives=objectives or [{"metric": objective_metric, "direction": objective_direction}],
            grid_params=grid_params or extra.get("grid_params") or {},
            budget_pct=100.0 if budget_pct is None else budget_pct,
            overwrite_existing=overwrite_existing,
            concurrency=concurrency or 1,
            optuna_params=optuna_params or extra.get("optuna_params") or {},
            genetic_params=genetic_params or extra.get("genetic_params") or {},
        )
        await self.execute(batch_id, spec)

    async def execute(self, batch_id: int, spec: SweepSpec,
                      stored: Optional[dict[str, int]] = None) -> None:
        """Wait for the sweep lock, run every strategy's search, record the outcome.

        ``stored`` (``completed``/``skipped``/``failed``) are the candidates the
        batch already served, for a resumed sweep: each strategy's budget is
        scaled back by their number, so the remaining plan runs and the stored
        results are reused.
        """
        control = self._controls.setdefault(batch_id, _Control())
        lock = self._run_lock
        acquired = False
        run: Optional[_SweepRun] = None
        self._claim(batch_id)
        try:
            if control.cancel.is_set():
                self._finish(batch_id, "cancelled", run, error=control.reason)
                return
            await lock.acquire()
            acquired = True
            if control.cancel.is_set():
                self._finish(batch_id, "cancelled", run, error=control.reason)
                return
            self._set_status(batch_id, "running")
            try:
                # Re-plan at run time: a strategy may have been edited while queued.
                plan = self.plan_sweep(spec.resolved())
                if stored:
                    plan = self._shrink_plan(plan, sum(int(v) for v in stored.values()))
            except (SweepValidationError, ValueError) as exc:
                self._finish(batch_id, "failed", run, error=f"The sweep cannot run: {exc}")
                return
            control.spec = plan.spec
            api_client = self.api_client_factory() if self.api_client_factory else None
            if api_client is None:
                self._finish(batch_id, "failed", run,
                             error="Not logged in to the backtest platform: log in and start the sweep again.")
                return
            data_source = client_data_source(api_client)
            set_source = getattr(self.db, "set_batch_data_source", None)
            if callable(set_source):
                set_source(batch_id, data_source)

            served = sum(int(v) for v in (stored or {}).values())
            run = _SweepRun(self, batch_id, plan, api_client, data_source, control,
                            done=stored or None, total_batch=plan.total_budget + served)
            run.progress()
            await self._run_strategies(run)

            if control.cancel.is_set():
                self._finish(batch_id, "cancelled", run, error=control.reason)
            elif run.completed + run.skipped == 0 and run.failed > 0:
                self._finish(batch_id, "failed", run, error=run.failure_summary())
            else:
                self._finish(batch_id, "completed", run)
        except asyncio.CancelledError:
            # A server stop (shutdown, orphan recovery, another process closing
            # it) marked the batch resumeable before cancelling the task; a
            # user cancel leaves the flag clear.
            self._finish(batch_id, "cancelled", run, error=control.reason,
                         interrupt_reason=control.interrupt_reason)
            raise
        except Exception as exc:
            logger.exception("Sweep %s failed", batch_id)
            where = f"Strategy '{run.failed_strategy}': " if run is not None and run.failed_strategy else ""
            self._finish(batch_id, "failed", run, error=f"{where}{type(exc).__name__}: {exc}")
        finally:
            if acquired:
                lock.release()
            if self._controls.get(batch_id) is control:
                self._controls.pop(batch_id, None)
            self._release(batch_id)

    async def _run_strategies(self, run: _SweepRun) -> None:
        """Search every strategy of the plan (module docstring, "Concurrency").

        Concurrency 1 (or one strategy): strictly one after another, in plan
        order. Concurrency N > 1: N workers take the next strategy in plan
        order as one finishes, all sharing the sweep's N platform slots. An
        unexpected error in one search cancels the others (their in-flight
        previews are abandoned), waits for them and is raised.
        """
        control = run.control
        strategies = list(enumerate(run.plan.strategies))
        if run.slots is None or len(strategies) <= 1:
            for index, entry in strategies:
                if control.cancel.is_set():
                    break
                await self._run_strategy(run, entry, index)
            return

        queue = iter(strategies)  # shared: each worker takes the next strategy in plan order

        async def worker() -> None:
            for index, entry in queue:
                if control.cancel.is_set():
                    return
                try:
                    await self._run_strategy(run, entry, index)
                except Exception as exc:
                    if run.failed_strategy is None:
                        # A twin re-raises the exception of the strategy it waited for: name that one.
                        run.failed_strategy = getattr(exc, "_sweep_strategy", None) or entry.name
                        logger.error("Sweep %s: the search of strategy %r raised; stopping its other strategies",
                                     run.batch_id, run.failed_strategy)
                    raise

        workers = min(run.slots.limit, len(strategies))
        try:
            async with asyncio.TaskGroup() as group:
                for number in range(workers):
                    group.create_task(worker(), name=f"sweep-{run.batch_id}-worker-{number + 1}")
        except BaseExceptionGroup as group_error:
            errors = [e for e in group_error.exceptions if not isinstance(e, asyncio.CancelledError)]
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                # The sweep itself is being cancelled; the errors happened while unwinding.
                for error in errors:
                    logger.warning("Sweep %s: a strategy raised while the sweep was being cancelled",
                                   run.batch_id, exc_info=error)
                raise asyncio.CancelledError() from None
            raise (errors or list(group_error.exceptions))[0] from None
        finally:
            slots = run.slots
            logger.info("Sweep %s: strategies done; at most %d of %d sweep slots were in use at once and the "
                        "platform ran at most %d of this sweep's backtests at once (%d capacity refusal(s))",
                        run.batch_id, slots.peak, slots.limit, slots.peak_accepted, slots.refusals)

    async def _run_strategy(self, run: _SweepRun, entry: StrategyPlan, index: int) -> None:
        spec = run.spec
        # With shared slots, a strategy's Optuna timeout leaves out the time it
        # was starved of slots (models.OptunaParams).
        clock = _StrategyClock(run.control.active_clock) if run.slots is not None else None
        optimizer = self._optimizer_for(self._strategy_spec(spec, entry), index,
                                        clock=clock or run.control.active_clock)

        async def evaluate(candidate: dict[str, Any], meta: dict[str, Any]):
            return await run.evaluate(entry, candidate, meta, priority=index, clock=clock)

        await optimizer.optimize(
            entry.space,
            run.objectives,
            entry.budget,
            evaluate,
            concurrency=spec.concurrency,
            cancel_event=run.control.cancel,
        )

    def _finish(
        self,
        batch_id: int,
        status: str,
        run: Optional[_SweepRun],
        error: Optional[str] = None,
        interrupt_reason: Optional[str] = None,
    ) -> None:
        """Terminal status plus final counts and best/Pareto summary.

        ``interrupt_reason`` ("shutdown" / "orphan") marks the batch as
        interrupted by a server stop, so the queue can offer to resume it
        instead of only a restart that begins the search again. It is kept only
        together with ``cancelled``: a batch that reached any other terminal
        status (or was resumed) closes by choice, so the flag is cleared.
        """
        current = self.db.get_sweep_batch(batch_id)
        if current is None:
            return  # deleted meanwhile
        if run is not None:
            # The batch's own totals: the resume adds its counters to the ones
            # the interrupted run had stored, so nothing is lost.
            self.db.set_batch_progress(batch_id, total=run.total_batch,
                                       completed=run.done_completed + run.completed,
                                       skipped=run.done_skipped + run.skipped,
                                       failed=run.done_failed + run.failed)
        try:
            self.refresh_summary(batch_id)
        except Exception:
            logger.exception("Could not summarise sweep %s", batch_id)
        # A terminal status without an interrupt reason (completed, failed,
        # cancelled by its user) closes the sweep by choice: the flag is
        # cleared, so the card no longer offers a resume.
        self._set_status(batch_id, status, error_message=error,
                         interrupt_reason=interrupt_reason,
                         interrupt_at=interrupt_stamp() if interrupt_reason else None)

    # -- summaries --------------------------------------------------------

    def batch_objectives(self, batch: dict[str, Any]) -> list[dict[str, str]]:
        """Objectives stored on a batch (legacy batches: the single objective)."""
        stored = batch.get("objectives_json")
        if isinstance(stored, str) and stored.strip():
            try:
                return pareto.normalise_objectives(json.loads(stored))
            except (TypeError, ValueError):
                pass
        metric, direction = batch.get("objective_metric"), batch.get("objective_direction")
        if metric and direction:
            try:
                return pareto.normalise_objectives([{"metric": metric, "direction": direction}])
            except ValueError:
                return []
        return []

    def refresh_summary(self, batch_id: int) -> None:
        """Recompute best_run_id / best_score / pareto_size from membership."""
        batch = self.db.get_sweep_batch(batch_id)
        if batch is None:
            return
        objectives = self.batch_objectives(batch)
        if not objectives:
            return
        rows = self.db.get_batch_member_runs(batch_id, status="completed", light=True)
        if len(objectives) == 1:
            best = pareto.best_index(rows, objectives[0])
            if best is None:
                self.db.set_batch_summary(batch_id, best_run_id=None, best_score=None, pareto_size=None)
            else:
                row = rows[best]
                self.db.set_batch_summary(batch_id, best_run_id=row["id"],
                                          best_score=pareto.metric_value(row, objectives[0]["metric"]),
                                          pareto_size=None)
        else:
            analysis = pareto.analyse(rows, objectives)
            self.db.set_batch_summary(batch_id, best_run_id=None, best_score=None,
                                      pareto_size=len(analysis.front))

    # -- control ----------------------------------------------------------

    def _batch_or_404(self, batch_id: int) -> dict[str, Any]:
        batch = self.db.get_sweep_batch(batch_id)
        if batch is None:
            raise SweepControlError(404, "Sweep batch not found.")
        return batch

    async def control_sweep(self, batch_id: int, action: str) -> str:
        """Apply pause/resume/cancel/restart; returns the new status."""
        if action == "pause":
            await self.pause_sweep(batch_id)
        elif action == "resume":
            await self.resume_sweep(batch_id)
        elif action == "cancel":
            await self.cancel_sweep(batch_id)
        elif action == "restart":
            await self.resume_sweep(batch_id, restart=True)
        else:
            raise SweepControlError(422, f"Unknown action {action!r}; use pause, resume, restart or cancel.")
        return self._batch_or_404(batch_id)["status"]

    async def pause_sweep(self, batch_id: int) -> None:
        """Stop starting new candidates (the one on the platform finishes)."""
        batch = self._batch_or_404(batch_id)
        if batch["status"] != "running":
            raise SweepControlError(409, f"Only a running sweep can be paused; this one is {batch['status']}.")
        control = self._controls.get(batch_id)
        if control is None or not self.is_active(batch_id):
            raise SweepControlError(409, "This sweep is not running in this server process; cancel it instead.")
        control.pause()
        self._set_status(batch_id, "paused")

    async def resume_sweep(self, batch_id: int, restart: bool = False) -> None:
        """Resume a sweep: a paused one now, an interrupted one from where it stopped.

        * paused: the running task continues (its control is resumed).
        * interrupted (``cancelled`` with ``interrupt_reason``): the batch runs
          again with the spec stored on it, its seed and candidate order intact,
          so every candidate already backtested is served from cache
          (:func:`rerun_advice`). It keeps its id, its counters, its best run
          and its Pareto front. A batch still ``running``/``queued`` belongs to a
          live process; only a stale one (:meth:`recover_orphans`) is closed
          first, so 409 here.
        """
        batch = self._batch_or_404(batch_id)
        status = batch["status"]
        if status == "paused":
            control = self._controls.get(batch_id)
            if control is None or not self.is_active(batch_id):
                raise SweepControlError(409, "This sweep is not running in this server process; cancel it instead.")
            self._set_status(batch_id, "running")
            control.resume()
            return
        if status in ACTIVE_STATUSES:
            raise SweepControlError(409, f"Cannot resume a sweep that is {status}; cancel it first.")
        if not restart and batch.get("interrupt_reason") is None:
            raise SweepControlError(
                409, f"Only a paused sweep or one interrupted by a server stop can be resumed; this one is {status}.")
        self._resume(batch_id, batch)

    @staticmethod
    def _shrink_plan(plan: SweepPlan, already_done: int) -> SweepPlan:
        """``plan`` scaled back by ``already_done`` candidates, for a resume.

        An interrupted sweep had ``already_done`` candidates served of its total
        budget. Each strategy gives up its share, largest remainder first, so
        the re-run's plan plus what is stored covers the original budget; the
        seed and candidate order are untouched, hence the stored candidates are
        served from cache. A strategy left with no budget keeps its (empty) plan,
        as before its budget shrank to 0.
        """
        total = plan.total_budget
        if total <= 0 or already_done <= 0:
            return plan
        already_done = min(already_done, total)
        if already_done == total:
            return SweepPlan(spec=plan.spec, strategies=[], notes=list(plan.notes))
        exact = [already_done * entry.budget / total for entry in plan.strategies]
        take = [int(value) for value in exact]
        left = already_done - sum(take)
        if left > 0:
            order = sorted(range(len(plan.strategies)),
                           key=lambda i: (exact[i] - take[i], -plan.strategies[i].budget), reverse=True)
            for i in order[:left]:
                take[i] += 1
        strategies = [StrategyPlan(
            strategy_uuid=entry.strategy_uuid, strategy_id=entry.strategy_id, name=entry.name,
            signal_type=entry.signal_type, base_params=dict(entry.base_params),
            space=entry.space, budget=max(0, entry.budget - give),
            optimizer_params=dict(entry.optimizer_params),
        ) for entry, give in zip(plan.strategies, take)]
        notes = list(plan.notes)
        if sum(entry.budget for entry in strategies) != total - already_done:  # pragma: no cover - guard
            logger.warning("Resume plan budget mismatch: %d planned of %d left",
                           sum(entry.budget for entry in strategies), total - already_done)
        return SweepPlan(spec=plan.spec, strategies=strategies, notes=notes)

    def _resume(self, batch_id: int, batch: dict[str, Any]) -> None:
        """(Re)run ``batch_id`` with the spec stored on it, as a continuation."""
        spec = _stored_spec(batch)
        if spec is None:
            raise SweepControlError(409, "This sweep has no stored settings; start it again from the Sweep Builder.")
        # Re-plan now: a strategy edited or deleted since the stop must change the
        # plan (and a deleted one fail the launch), as a fresh sweep would.
        try:
            plan = self.plan_sweep(spec.resolved())
        except SweepValidationError as exc:
            raise SweepControlError(422, "; ".join(msg for _loc, msg in exc.problems)) from exc
        if self.is_active(batch_id) or batch_id in self._controls:
            raise SweepControlError(409, "This sweep is already running in this server process; cancel it instead.")
        client = self.api_client_factory() if self.api_client_factory else None
        if client is None:
            raise SweepControlError(401, "Not logged in to the backtest platform. Log in before resuming this sweep.")
        stored = {key: int(batch.get(f"{key}_count") or 0) for key in ("completed", "skipped", "failed")}
        logger.info("Resuming sweep %s: %d candidates planned, %d already stored (served from cache)",
                    batch_id, plan.total_budget, sum(stored.values()))
        # start_sweep() clears the interrupt flag ("running by choice again"), so
        # the original start time is restored after it set status 'running'.
        started = batch.get("started_at")
        self.start_sweep(batch_id, plan.spec, stored=stored)
        restore = getattr(self.db, "restore_sweep_started_at", None)
        if callable(restore) and started:
            try:
                restore(batch_id, started)
            except Exception:
                logger.exception("Could not restore the start time of sweep %s", batch_id)

    async def cancel_sweep(self, batch_id: int) -> None:
        """Cancel a queued, running or paused sweep promptly.

        A queued sweep is removed from the lock queue at once; a running one is
        interrupted and its in-flight platform previews are abandoned. The
        task's own exception (if it was failing at the same moment) never
        propagates to the caller.
        """
        batch = self._batch_or_404(batch_id)
        if batch["status"] not in ACTIVE_STATUSES:
            raise SweepControlError(409, f"This sweep is already {batch['status']}; nothing to cancel.")
        control = self._controls.get(batch_id)
        if control is not None:
            # The user chose this stop: it is not a server interruption, so the
            # batch must not come back as resumeable.
            control.interrupt_reason = None
            clear = getattr(self.db, "clear_batch_interrupt", None)
            if callable(clear):
                with contextlib.suppress(Exception):
                    clear(batch_id)
            control.request_cancel()
        task = self.active_sweeps.get(batch_id)
        if task is not None and not task.done() and self.is_active(batch_id):
            task.cancel()
            await asyncio.wait({task}, timeout=self.CANCEL_GRACE_SECONDS)
        batch = self.db.get_sweep_batch(batch_id)
        if batch is not None and batch["status"] in ACTIVE_STATUSES:
            self._set_status(batch_id, "cancelled")

    async def shutdown(self) -> None:
        """Stop every sweep of this process (server shutdown).

        In-flight platform previews are abandoned and each batch is closed as
        ``cancelled`` with the reason, instead of being left ``running`` for
        the next start-up to find.
        """
        tasks = []
        for batch_id, task in list(self.active_sweeps.items()):
            if task.done() or not self.is_active(batch_id):
                continue
            control = self._controls.get(batch_id)
            if control is not None:
                spec = control.spec
                if spec is None:
                    batch = self.db.get_sweep_batch(batch_id)
                    spec = _stored_spec(batch) if batch is not None else None
                control.reason = (
                    f"Stopped because the server shut down. Results so far are kept; {rerun_advice(spec)}"
                )
                control.interrupt_reason = "shutdown"
                self.mark_interrupted(batch_id, "shutdown")
                control.request_cancel()
            task.cancel()
            tasks.append(task)
        if tasks:
            await asyncio.wait(tasks, timeout=self.CANCEL_GRACE_SECONDS)

    # -- ownership across processes ----------------------------------------

    def _claim(self, batch_id: int) -> None:
        """Mark the batch as run by this process and keep its heartbeat fresh."""
        self._owned.add(batch_id)
        claim = getattr(self.db, "claim_sweep_batch", None)
        if callable(claim):
            try:
                claim(batch_id, self.owner_token)
            except Exception:
                logger.exception("Could not record the owner of sweep %s", batch_id)
        self._ensure_heartbeat()

    def _release(self, batch_id: int) -> None:
        """This process no longer runs the batch; stop the heartbeat when idle."""
        self._owned.discard(batch_id)
        if self._owned or self._heartbeat_wake is None:
            return
        task = self._heartbeat_task
        try:
            same_loop = task is not None and task.get_loop() is asyncio.get_running_loop()
        except RuntimeError:
            same_loop = False
        if same_loop:
            self._heartbeat_wake.set()

    def _ensure_heartbeat(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop yet: the claim's timestamp is the heartbeat
        task = self._heartbeat_task
        if task is not None and not task.done() and task.get_loop() is loop:
            return
        self._heartbeat_wake = wake = asyncio.Event()
        self._heartbeat_task = loop.create_task(self._heartbeat_loop(wake), name="sweep-heartbeat")

    def heartbeat(self) -> None:
        """Refresh this process's batches; stop any that were closed elsewhere.

        Another process sharing the database may have cancelled a batch this
        process runs (or recovered it after this process was suspended past
        :attr:`STALE_AFTER_SECONDS`). Then the local task is stopped and its
        previews abandoned, so no billed work continues under a closed batch.
        """
        owned = sorted(self._owned)
        beat = getattr(self.db, "heartbeat_sweep_batches", None)
        if not owned or not callable(beat):
            return
        statuses = beat(self.owner_token, owned)
        for batch_id in owned:
            if batch_id not in self._owned:
                continue
            status = statuses.get(batch_id)
            if status in ACTIVE_STATUSES:
                continue
            control = self._controls.get(batch_id)
            if control is not None:
                control.reason = (
                    f"Stopped: another server process sharing this database closed this sweep "
                    f"(status {status or 'deleted'})."
                )
                # Closed by another process: flag it while it is still marked
                # active here, so the closing status stays resumeable.
                control.interrupt_reason = "orphan"
                self.mark_interrupted(batch_id, "orphan")
                control.request_cancel()
            task = self.active_sweeps.get(batch_id)
            if task is not None and not task.done():
                task.cancel()

    async def _heartbeat_loop(self, wake: asyncio.Event) -> None:
        try:
            while self._owned:
                try:
                    self.heartbeat()
                except Exception:
                    logger.exception("Sweep heartbeat failed")
                wake.clear()
                try:
                    await asyncio.wait_for(wake.wait(), timeout=self.HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    pass
        finally:
            if self._heartbeat_task is asyncio.current_task():
                self._heartbeat_task = None

    def start_orphan_watch(self) -> Optional[asyncio.Task]:
        """Periodically close batches whose owning process stopped (lifespan).

        A batch of a process that died moments before this one started still
        has a fresh heartbeat at start-up; the watch closes it once it is stale.
        """
        loop = asyncio.get_running_loop()
        task = self._orphan_watch_task
        if task is not None and not task.done() and task.get_loop() is loop:
            return task

        async def watch() -> None:
            while True:
                await asyncio.sleep(self.ORPHAN_CHECK_SECONDS)
                try:
                    self.recover_orphans()
                except Exception:
                    logger.exception("Orphaned sweep check failed")

        self._orphan_watch_task = loop.create_task(watch(), name="sweep-orphan-watch")
        return self._orphan_watch_task

    async def stop_background_tasks(self) -> None:
        """Stop the orphan watch and heartbeat of the running loop (shutdown)."""
        loop = asyncio.get_running_loop()
        tasks = [t for t in (self._orphan_watch_task, self._heartbeat_task)
                 if t is not None and not t.done() and t.get_loop() is loop]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=5)
        self._orphan_watch_task = None
        self._heartbeat_task = None

    def _is_orphan(self, batch: dict[str, Any], now: float) -> bool:
        """True when no live process runs the batch."""
        batch_id = batch["id"]
        if self.is_active(batch_id) or batch_id in self._owned:
            return False
        owner = batch.get("owner_token")
        if not owner or owner == self.owner_token:
            return True  # written before ownership existed, or ours without a task
        try:
            beat = float(batch.get("heartbeat_at"))
        except (TypeError, ValueError):
            return True
        return now - beat >= self.STALE_AFTER_SECONDS

    def pending_foreign_batches(self, now: Optional[float] = None) -> list[tuple[int, float]]:
        """Active batches another process owns with a fresh heartbeat.

        ``(batch_id, seconds until the heartbeat is stale)``. Right after a
        restart these are usually batches of the killed previous process;
        the orphan watch closes them within the reported time plus
        :attr:`ORPHAN_CHECK_SECONDS` if their owner really stopped.
        """
        now = time.time() if now is None else now
        pending = []
        for batch in self.db.list_sweep_batches(limit=None, statuses=ACTIVE_STATUSES):
            owner = batch.get("owner_token")
            if not owner or owner == self.owner_token or self._is_orphan(batch, now):
                continue
            try:
                beat = float(batch.get("heartbeat_at"))
            except (TypeError, ValueError):
                continue
            pending.append((batch["id"], max(0.0, self.STALE_AFTER_SECONDS - (now - beat))))
        return pending

    def recover_orphans(self, now: Optional[float] = None) -> list[int]:
        """Close active batches that no live server process runs any more.

        A batch is orphaned when this process has no task for it and it is
        not owned by another process with a fresh heartbeat (see
        :attr:`STALE_AFTER_SECONDS`), so a second server sharing the database
        never closes sweeps that are still running. ``running``/``paused``
        become ``failed`` (interrupted) and ``queued`` become ``cancelled``;
        the message says what happened and how a re-run finishes the sweep
        (:func:`rerun_advice`: the stored seed for optuna, genetic and
        pareto). Both are marked resumeable (:meth:`mark_interrupted`), so the
        queue offers to continue them instead of only a restart. Never
        restarts billed work on its own.

        Batches of a process that was hard-killed just before this one started
        still have a fresh heartbeat, so they are only closed by a later call
        (the orphan watch), up to :attr:`RECOVERY_WINDOW_SECONDS` after the
        kill; see the module docstring, "Restart-recovery delay".
        """
        now = time.time() if now is None else now
        recovered = []
        for batch in self.db.list_sweep_batches(limit=None, statuses=ACTIVE_STATUSES):
            batch_id = batch["id"]
            if not self._is_orphan(batch, now):
                continue
            done = (batch.get("completed_count") or 0) + (batch.get("skipped_count") or 0) + (batch.get("failed_count") or 0)
            reason = "Interrupted: the server process running this sweep stopped (restart or crash)"
            if batch["status"] == "queued":
                self._set_status(batch_id, "cancelled", error_message=(
                    f"{reason} before this sweep started. Results so far are kept; {rerun_advice(_stored_spec(batch))}"))
            else:
                self._set_status(batch_id, "failed", error_message=(
                    f"{reason} while it was {batch['status']} "
                    f"({done} of {batch.get('total_combinations') or '?'} candidates done). "
                    f"Results so far are kept; {rerun_advice(_stored_spec(batch))}"))
            # After the status write, which clears the flag: this close is
            # itself the interruption the batch can resume from.
            self.mark_interrupted(batch_id, "orphan")
            try:
                self.refresh_summary(batch_id)
            except Exception:
                logger.exception("Could not summarise recovered sweep %s", batch_id)
            recovered.append(batch_id)
        return recovered

    # -- platform calls ---------------------------------------------------

    @staticmethod
    def _definition_problems(signal_type: str, params: dict[str, Any]) -> list[str]:
        """Fatal problems of a definition (``param_catalog.validate_definition``)."""
        return validate_definition({**params, "signal_type": signal_type})

    @staticmethod
    def _generate_code(strategy_id: str, signal_type: str, params: dict[str, Any]) -> str:
        return generate_strategy_code(
            strategy_id=strategy_id,
            params={**params, "signal_type": signal_type},
        )

    async def _abandon(self, api_client, source_hash: Optional[str]) -> None:
        """Best effort: tell the platform to drop a backtest we no longer wait for.

        The request runs in its own (shielded, referenced) task with a short
        timeout, so a second cancel of the sweep cannot interrupt it.
        """
        abandon = getattr(api_client, "abandon_preview", None)
        if not source_hash or not callable(abandon):
            return
        task = asyncio.ensure_future(asyncio.wait_for(abandon(source_hash), timeout=self.ABANDON_TIMEOUT_SECONDS))
        self._abandon_tasks.add(task)
        task.add_done_callback(lambda t, h=source_hash: self._abandon_done(h, t))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            raise  # the abandon request itself keeps running
        except Exception:
            pass  # logged by _abandon_done

    def _abandon_done(self, source_hash: str, task: asyncio.Task) -> None:
        self._abandon_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.warning("Could not abandon preview %s: %s", source_hash, str(exc) or type(exc).__name__)

    async def _run_candidate_preview(
        self,
        api_client,
        strategy_id: str,
        signal_type: str,
        params: dict[str, Any],
        starlark_code: Optional[str] = None,
        *,
        control: Optional[_Control] = None,
        ticket: Optional[_SlotTicket] = None,
    ) -> tuple[str, Any, dict[str, Any], list[dict[str, Any]]]:
        """Run one preview and compute its metrics for persistence/optimization.

        Returns ``(starlark_code, results_obj, metrics, trades)``. ``metrics`` is
        the full persisted metric set from :func:`backend.metrics.compute_run_metrics`
        (DB column names plus ``equity_curve``, ``warnings``, ``stats_basis``).
        If the wait is cancelled, times out, stalls or ends in an unexpected
        error (an authentication failure, for example), the platform backtest
        is abandoned so it does not keep occupying the account's queue.
        ``control`` and ``ticket`` are the sweep's pause/cancel state and the
        candidate's sweep slot (see :meth:`_submit_preview`).
        """
        if starlark_code is None:
            starlark_code = self._generate_code(strategy_id, signal_type, params)
        self._backtests_in_flight += 1
        try:
            preview = await self._submit_preview(api_client, starlark_code, control=control, ticket=ticket)
            source_hash = getattr(preview, "source_hash", "") or ""
            if not source_hash:
                raise RuntimeError("Preview API did not return a source hash")
            try:
                results_obj = await self._wait_for_preview(api_client, source_hash,
                                                           timeout_seconds=self.preview_timeout)
            except asyncio.CancelledError:
                await self._abandon(api_client, source_hash)
                raise
            except PreviewFailed as exc:
                if exc.abandon:
                    await self._abandon(api_client, source_hash)
                raise
            except Exception:
                # We stop reading this backtest: never leave it running on the platform.
                await self._abandon(api_client, source_hash)
                raise
        finally:
            self._backtests_in_flight -= 1
        trades = list(getattr(results_obj, "trades", None) or [])
        metrics = compute_run_metrics(
            platform_metrics=dict(getattr(results_obj, "metrics", None) or {}),
            days=getattr(results_obj, "daily_pnls", None) or [],
            trades=trades,
            equity_curve=getattr(results_obj, "equity_curve", None),
        )
        return starlark_code, results_obj, metrics, trades

    async def _submit_preview(self, api_client, source: str, *, control: Optional[_Control] = None,
                              ticket: Optional[_SlotTicket] = None):
        """Submit a backtest, waiting while the platform is at capacity.

        A 429 or ``too_many_active_backtests`` refusal (e.g. the account's
        parallel-backtest limit is lower than the sweep's concurrency) is
        back-pressure, not a failure:

        * The submission waits and submits again. Its back-off timer is the
          longer of the advertised Retry-After and its own back-off
          (:attr:`CAPACITY_BACKOFF_SECONDS`, doubling to at most
          :attr:`CAPACITY_BACKOFF_MAX_SECONDS`), then up to
          :attr:`CAPACITY_JITTER` longer, so refused submissions do not retry
          in lockstep.
        * With a sweep slot (``ticket``, concurrency > 1) the submission gives
          the slot back and waits in the sweep's retry queue
          (:class:`_PlatformSlots`): the oldest refusal resubmits first, as
          soon as a backtest of the same sweep finishes (even before its
          timer) or its timer expires, and new candidates wait behind it.
        * Nothing is resubmitted while the sweep is paused (``control``); a
          cancel ends the wait without submitting (:class:`_NotSubmitted`).
        * The candidate fails only after ``preview_timeout`` seconds in which
          the sweep saw no progress: no backtest of it was accepted or
          finished (without a slot: since the first attempt). Any other error
          fails it at once.

        Every refusal is logged at WARNING with this submission's and the
        process's running counts (:meth:`platform_stats`).
        """
        started = _loop_time()
        delay = self.CAPACITY_BACKOFF_SECONDS
        refusals = 0
        while True:
            try:
                preview = await api_client.preview_strategy(source=source)
            except (RateLimitError, ApiError) as exc:
                if not is_capacity_error(exc):
                    raise
                idle_since = ticket.idle_since(started) if ticket is not None else started
                remaining = self.preview_timeout - (_loop_time() - idle_since)
                if remaining <= 0:
                    raise PreviewFailed(
                        f"The platform kept refusing new backtests (at capacity) for {self.preview_timeout:.0f}s "
                        f"without accepting or finishing any backtest of this sweep, after {refusals + 1} "
                        f"attempts: {_short(exc)}"
                    ) from exc
                refusals += 1
                self.capacity_refusals += 1
                retry_after = float(getattr(exc, "retry_after", None) or 0.0)
                wait = max(retry_after, min(delay, self.CAPACITY_BACKOFF_MAX_SECONDS))
                wait = min(wait * (1.0 + random.random() * self.CAPACITY_JITTER), remaining)
                self._submissions_waiting += 1
                logger.warning(
                    "Platform at capacity (%s): refusal %d of this submission, %d since the server started; "
                    "%d backtest(s) of this server in flight (%d waiting to resubmit); resubmitting %s",
                    _short(exc), refusals, self.capacity_refusals, self._backtests_in_flight,
                    self._submissions_waiting,
                    (f"in refusal order as backtests of this sweep finish, or after {wait:.1f}s "
                     f"if the sweep has a free slot then" if ticket is not None else f"in {wait:.1f}s"),
                )
                try:
                    if ticket is not None:
                        await ticket.refused(wait)
                    else:
                        await asyncio.sleep(wait)
                    await _wait_while_paused(control)
                finally:
                    self._submissions_waiting -= 1
                delay = min(delay * 2, self.CAPACITY_BACKOFF_MAX_SECONDS)
                continue
            if ticket is not None:
                ticket.accept()
            return preview

    def _map_platform_metrics(self, metrics: dict[str, Any]) -> dict[str, Any]:
        """Map a platform ``results.metrics`` dict (no day rows) onto our metrics.

        Explicit name-by-name mapping (no passthrough of raw keys, so the
        platform's ``max_drawdown`` fraction can never land in the dollar
        column); fractions are converted to percent exactly once.
        """
        return compute_run_metrics(platform_metrics=dict(metrics or {}))

    async def _wait_for_preview(
        self,
        api_client,
        source_hash: str,
        timeout_seconds: float = 3600.0,
        poll_interval: float = 10.0,
        stall_seconds: float = 900.0,
    ):
        """Poll the preview API until results are ready, the platform reports a
        failure, progress stalls, or the timeout elapses.

        * A 404 or a ``processing`` snapshot means "still running".
        * ``status == "failed"`` (platform error text or a failing exec_status)
          raises immediately with the platform's message.
        * Once coverage has started, ``covered_days`` must keep advancing: no
          progress for ``stall_seconds`` raises "stalled at X/Y". A run still at
          0 covered sessions is treated as queued and only bounded by the timeout.
        * A payload that cannot be parsed is not retried (it will not heal).
        * Rate limits (429) back off for the advertised Retry-After.
        * An authentication error is retried for :attr:`AUTH_ERROR_POLLS`
          polls in a row, then raises with ``abandon=True``.
        """
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = started + timeout_seconds
        last_error: Any = None
        last_payload: Any = None
        best_covered: Optional[int] = None
        progress_at = started
        covered = total = exec_status = None
        auth_errors = 0
        while loop.time() < deadline:
            try:
                results_obj = await api_client.preview_results(source_hash)
            except AuthError as e:
                # Usually a token that just expired while another request logs
                # in again: retry a few polls, then fail (the caller abandons).
                auth_errors += 1
                if auth_errors > self.AUTH_ERROR_POLLS:
                    raise PreviewFailed(
                        f"Backtest results could not be read: authentication failed on {auth_errors} polls "
                        f"in a row ({_short(e)})",
                        last_payload,
                        abandon=True,
                    ) from e
                last_error = e
                await asyncio.sleep(poll_interval)
                continue
            except RateLimitError as e:
                last_error = e
                await asyncio.sleep(max(poll_interval, float(e.retry_after or 0)))
                continue
            except ApiError as e:
                status_code = getattr(e, "status", None)
                if status_code == 404:
                    last_error = e
                    await asyncio.sleep(poll_interval)
                    continue
                if status_code == 429 or (status_code is not None and status_code >= 500):
                    last_error = e
                    await asyncio.sleep(poll_interval)
                    continue
                raise PreviewFailed(f"Backtest preview error: {e}", last_payload) from e
            except PydanticValidationError as e:
                raise PreviewFailed(
                    f"Platform results payload could not be parsed: {str(e)[:800]}", last_payload
                ) from e
            except _TRANSIENT_POLL_ERRORS as e:
                last_error = e
                await asyncio.sleep(poll_interval)
                continue

            auth_errors = 0
            last_payload = _raw_payload(results_obj) or last_payload
            covered = getattr(results_obj, "covered_days", None)
            total = getattr(results_obj, "total_sessions", None)
            exec_status = getattr(results_obj, "exec_status", None)
            status = getattr(results_obj, "status", None)
            if status is None:
                # Results endpoint often omits status once results exist.
                metrics = getattr(results_obj, "metrics", None)
                trades = getattr(results_obj, "trades", None)
                has_results = (trades is not None and len(trades) > 0) or (metrics is not None and len(metrics) > 0)
                status = "completed" if has_results else "queued"
            if status == "failed":
                detail = getattr(results_obj, "error", None) or f"exec_status={exec_status!r}"
                raise PreviewFailed(f"Backtest failed on the platform: {detail}", last_payload)
            if status == "completed":
                # Partial snapshots may already carry metrics; wait for full coverage so
                # a half-run is never recorded as a finished backtest.
                if total and covered is not None and covered < total:
                    last_error = RuntimeError(f"partial coverage {covered}/{total}")
                else:
                    return results_obj

            now = loop.time()
            if covered is not None:
                if best_covered is None or covered > best_covered:
                    best_covered = covered
                    progress_at = now
                elif covered > 0 and now - progress_at >= stall_seconds:
                    raise PreviewFailed(
                        f"Backtest stalled at {covered}/{total if total is not None else '?'} sessions: "
                        f"no progress for {int(now - progress_at)}s (exec_status={exec_status!r})",
                        last_payload,
                        abandon=True,
                    )
            await asyncio.sleep(poll_interval)
        raise PreviewFailed(
            f"Backtest preview timed out after {timeout_seconds}s at "
            f"{covered if covered is not None else '?'}/{total if total is not None else '?'} sessions "
            f"(exec_status={exec_status!r}, last error: {last_error})",
            last_payload,
            abandon=True,
        )
