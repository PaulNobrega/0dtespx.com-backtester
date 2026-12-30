"""Pydantic v2 schemas for API requests and responses."""

from __future__ import annotations

import json
import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, Field, PlainSerializer, field_validator, model_validator, ValidationInfo


def _money_json(value: Optional[Decimal]) -> Optional[float]:
    return None if value is None else float(value)


#: USD amount: Decimal in Python, a JSON number in API responses.
Money = Annotated[Optional[Decimal], PlainSerializer(_money_json, return_type=Optional[float], when_used="json")]


# ============================================================================
# Auth Schemas
# ============================================================================


class AuthRequest(BaseModel):
    """Login request."""

    email: str = Field(..., description="User email address")
    password: str = Field(..., description="User password")


class AuthResponse(BaseModel):
    """Login response."""

    success: bool
    email: Optional[str] = None
    message: Optional[str] = None


class UserInfo(BaseModel):
    """User information from API."""

    email: str
    usage_percent: float


# ============================================================================
# Strategy Schemas
# ============================================================================


class ParameterDefinition(BaseModel):
    """Definition of a single strategy parameter."""

    name: str
    label: str
    param_type: Literal["number", "string", "boolean", "select", "list", "graduated"]
    default: Any
    min_value: Optional[float] = None
    max_value: Optional[float] = None
    step: Optional[float] = None
    options: Optional[list[str]] = None
    category: Literal["whispertrades", "non_whispertrades"]
    sweep_min: Optional[float] = None
    sweep_max: Optional[float] = None
    sweep_step: Optional[float] = None
    sweep_values: Optional[list[Any]] = None


#: Strategy IDs: letters, digits, underscores and dashes (the builder's rule,
#: frontend/js/strategy_ui.js STRATEGY_ID_PATTERN). An ID is written into the
#: generated Starlark header, so control characters and newlines must never
#: get through.
STRATEGY_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
#: Longest accepted strategy ID (the generated header shortens long IDs with a
#: hash suffix; this only bounds absurd input).
STRATEGY_ID_MAX_LENGTH = 128


def strategy_id_problem(value: Any) -> Optional[str]:
    """Why ``value`` is not an acceptable strategy ID (``None`` when it is)."""
    if not isinstance(value, str) or not value:
        return "Strategy ID is required (letters, digits, underscores and dashes)."
    if len(value) > STRATEGY_ID_MAX_LENGTH:
        return f"Strategy ID is {len(value)} characters long; the maximum is {STRATEGY_ID_MAX_LENGTH}."
    if not STRATEGY_ID_PATTERN.fullmatch(value):
        return (f"Strategy ID {value!r} may only contain letters, digits, underscores and dashes "
                "(no spaces, newlines or other characters).")
    return None


def _unwrap_parameters(params: Any) -> Any:
    """Plain ``{name: value}`` from an import row's parameters (rich wrappers, nulls dropped)."""
    if not isinstance(params, dict):
        return params
    # An explicit "structure" key at strategy level becomes STRUCTURE.
    if "structure" in params and "STRUCTURE" not in params:
        params = dict(params)
        params["STRUCTURE"] = params.pop("structure")
    normalized: dict[str, Any] = {}
    for key, value in params.items():
        val = value["value"] if isinstance(value, dict) and "value" in value else value
        if val is None:
            continue
        normalized[key] = val
    return normalized


class StrategyMetadata(BaseModel):
    """Provenance of a definition (stored and returned verbatim, never generated from).

    * ``source``: where the definition comes from, e.g. ``{"doc", "section",
      "quote"}`` (samples/strategies_import.json) or a plain string.
    * ``unsupported``: settings of the source the 0dtespx platform cannot
      express, so the stored definition leaves them out (shown on the card).
    * ``notes``: free text.
    """

    source: Optional[Union[dict[str, Any], str]] = Field(None, description="Where the definition comes from")
    unsupported: Optional[list[str]] = Field(None, description="Source settings the platform cannot express")
    notes: Optional[str] = Field(None, description="Free-text notes")

    @field_validator("source", mode="before")
    @classmethod
    def _source_shape(cls, v: Any) -> Any:
        # Provenance never blocks an import: other JSON shapes are kept as text.
        if v is None or isinstance(v, (dict, str)):
            return v
        return json.dumps(v)

    @field_validator("unsupported", mode="before")
    @classmethod
    def _unsupported_list(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, str):
            return [v] if v.strip() else []
        if isinstance(v, (list, tuple)):
            return [item if isinstance(item, str) else json.dumps(item) for item in v if item is not None]
        return v

    @field_validator("notes", mode="before")
    @classmethod
    def _notes_text(cls, v: Any) -> Any:
        if isinstance(v, (list, tuple)):
            return "\n".join(str(item) for item in v if item is not None)
        return v


class StrategyConfig(StrategyMetadata):
    """Strategy configuration from user or import file.

    Accepts two formats:
    1. Plain format: {"strategy_id": ..., "name": ..., "signal_type": ...,
                     "parameters": {"VIX_MIN": 12.0, ...}}
    2. Schema v1.0 (import files): {"id": ..., "name": ..., "signal_type": ...,
                                     "parameters": {"VIX_MIN": {"value": 12.0, ...}}}

    ``strategy_id`` must match :data:`STRATEGY_ID_PATTERN`. ``source``,
    ``unsupported`` and ``notes`` (schema 2.0 rows) are stored with the
    strategy; other keys are ignored.
    """

    model_config = {"extra": "ignore"}

    strategy_id: str = Field(..., description="Strategy identifier (letters, digits, _ and -)")
    name: str = Field(..., description="Strategy display name")
    signal_type: str = Field(default="time", description="Entry model / signal provider type")
    parameters: dict[str, Any] = Field(default_factory=dict, description="Parameter values")

    @model_validator(mode="before")
    @classmethod
    def accept_id_alias_and_normalize(cls, data: Any) -> Any:
        """Accept 'id' as alias for 'strategy_id' and normalize rich params.

        Schema v1.0 import files use 'id' instead of 'strategy_id' and wrap
        parameter values in objects: {"value": 12.0, "type": "float", ...}.
        """
        if not isinstance(data, dict):
            return data

        data = dict(data)

        # Accept 'id' as alias for 'strategy_id'
        if "strategy_id" not in data and "id" in data:
            data["strategy_id"] = data.pop("id")

        data["parameters"] = _unwrap_parameters(data.get("parameters") or {})

        # Default the entry model for older samples that only say "time_entry".
        if not data.get("signal_type"):
            data["signal_type"] = "time"
        return data

    @field_validator("strategy_id")
    @classmethod
    def _valid_strategy_id(cls, v: str) -> str:
        problem = strategy_id_problem(v)
        if problem:
            raise ValueError(problem)
        return v


class StrategyUpdate(StrategyMetadata):
    """``PUT /api/strategies/{id}``: a new name and definition for a saved strategy.

    ``strategy_id`` and ``signal_type`` are fixed once saved (sweep history and
    cached runs reference them); when sent they must equal the stored values.
    ``source`` / ``unsupported`` / ``notes`` are only changed when the request
    contains them (an edit that omits them keeps the stored values).
    """

    model_config = {"extra": "ignore"}

    name: str = Field(..., description="Strategy display name")
    strategy_id: Optional[str] = Field(None, description="Must equal the stored strategy_id when sent")
    signal_type: Optional[str] = Field(None, description="Must equal the stored entry model when sent")
    parameters: dict[str, Any] = Field(default_factory=dict, description="Parameter values")

    @field_validator("parameters", mode="before")
    @classmethod
    def _plain_parameters(cls, v: Any) -> Any:
        return _unwrap_parameters(v or {})


class StrategyWithCode(StrategyMetadata):
    """Strategy with generated Starlark code (plus its stored provenance)."""

    id: str
    name: str
    strategy_id: str
    signal_type: str
    parameters: dict[str, Any]
    starlark_code: str
    created_at: str
    updated_at: str


class StrategySaved(StrategyWithCode):
    """Create/update answer: the stored strategy plus its definition warnings.

    ``warnings`` are settings that have no effect, or data heads-ups
    (``param_catalog.definition_warnings``); they never block saving.
    """

    warnings: list[str] = Field(default_factory=list)


class StrategyImportRequest(BaseModel):
    """Import strategies from JSON (``POST /api/strategies/import``).

    The body is ``{"strategies": [...]}``, a whole schema 2.0 file
    (``samples/strategies_import.json``: ``schema_version``, ``description``,
    ``conventions`` and ``excluded`` are read but not imported), or a bare
    list of strategies. Each entry is checked on its own, so one malformed
    entry is reported in the results instead of failing the request.
    ``atomic=true`` stores nothing unless every entry is valid.
    """

    model_config = {"extra": "ignore"}

    strategies: list[Any] = Field(..., description="Strategy configurations (see StrategyConfig)")
    atomic: bool = Field(False, description="Store nothing unless every strategy is valid")
    schema_version: Optional[str] = Field(None, description="Import file schema version (informational)")
    excluded: Optional[list[Any]] = Field(None, description="Source strategies left out of the file (counted)")

    @model_validator(mode="before")
    @classmethod
    def _accept_bare_list(cls, data: Any) -> Any:
        if isinstance(data, list):
            return {"strategies": data}
        if isinstance(data, dict) and data.get("schema_version") is not None:
            data = {**data, "schema_version": str(data["schema_version"])}
        return data


class StrategyImportResult(BaseModel):
    """Outcome for one entry of an import, in request order."""

    index: int
    strategy_id: Optional[str] = None
    name: Optional[str] = None
    ok: bool
    #: "created" or "updated" when stored; None when it was not stored.
    action: Optional[Literal["created", "updated"]] = None
    #: UUID of the stored strategy.
    id: Optional[str] = None
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class StrategyImportResponse(BaseModel):
    """Response from strategy import.

    ``imported`` = entries stored (``created`` + ``updated``). ``errors`` has one
    readable line per rejected entry (``"<strategy_id> (<name>): problem; ..."``);
    ``results`` the per-entry detail. ``excluded`` counts the file's
    ``excluded`` list (schema 2.0), which is never imported.
    """

    imported: int
    created: int = 0
    updated: int = 0
    failed: int = 0
    excluded: int = 0
    schema_version: Optional[str] = None
    errors: list[str] = Field(default_factory=list)
    results: list[StrategyImportResult] = Field(default_factory=list)


# ============================================================================
# Sweep Schemas
# ============================================================================


def _objective_metric_keys() -> tuple[str, ...]:
    from .metrics import OBJECTIVE_METRICS

    return OBJECTIVE_METRICS


def _check_objective_metric(metric: str) -> str:
    allowed = _objective_metric_keys()
    if metric not in allowed:
        raise ValueError(f"unknown objective metric {metric!r}; use one of: {', '.join(allowed)}")
    return metric


class ObjectiveSpec(BaseModel):
    """One optimisation objective (metric keys and directions: GET /api/metrics)."""

    model_config = {"extra": "forbid"}

    metric: str
    direction: Literal["maximize", "minimize"]

    @field_validator("metric")
    @classmethod
    def _known_metric(cls, v: str) -> str:
        return _check_objective_metric(v)


class OptunaParams(BaseModel):
    """Settings for ``sweep_mode`` ``optuna`` (TPE) and ``pareto`` (NSGA-II).

    ``n_trials`` is the trial budget per strategy (distinct candidates; it
    overrides ``budget_pct``). ``seed`` makes the run reproducible (a random
    one is chosen and stored on the batch when omitted). ``timeout_s`` stops a
    strategy's study after that many seconds of active (non-paused) time,
    counted from the strategy's start. At concurrency > 1, time in which the
    strategy was starved (its candidates all waited for one of the sweep's
    shared platform slots, or for the platform to accept them after a
    capacity refusal) does not count, so a strategy late in the plan is not
    timed out while earlier strategies hold the slots.
    ``population_size`` applies to ``pareto`` only; by default it is sized
    from the budget (budget // 4, 2..50) so NSGA-II runs several generations.
    """

    model_config = {"extra": "forbid"}

    n_trials: Optional[int] = Field(None, ge=1, le=5000)
    seed: Optional[int] = Field(None, ge=0, le=2 ** 32 - 1)
    timeout_s: Optional[float] = Field(None, gt=0)
    population_size: Optional[int] = Field(None, ge=2, le=1000)

    @model_validator(mode="before")
    @classmethod
    def _legacy_timeout(cls, data: Any) -> Any:
        if isinstance(data, dict) and "timeout" in data and "timeout_s" not in data:
            data = dict(data)
            data["timeout_s"] = data.pop("timeout")
        return data


class GeneticParams(BaseModel):
    """Settings for ``sweep_mode`` ``genetic``.

    The trial budget is ``n_trials`` (or ``budget_pct`` of the space), capped
    at ``population_size * generations`` when both are given. Without
    ``population_size`` the population is sized from the budget (budget // 4,
    2..50). ``elitism_size`` is clamped below the population.
    """

    model_config = {"extra": "forbid"}

    population_size: Optional[int] = Field(None, ge=2, le=1000)
    generations: Optional[int] = Field(None, ge=1, le=100000)
    mutation_rate: Optional[float] = Field(None, ge=0, le=1)
    crossover_rate: Optional[float] = Field(None, ge=0, le=1)
    elitism_size: Optional[int] = Field(None, ge=0)
    tournament_size: Optional[int] = Field(None, ge=1, le=100)
    seed: Optional[int] = Field(None, ge=0, le=2 ** 32 - 1)
    n_trials: Optional[int] = Field(None, ge=1, le=5000)


class SweepRequest(BaseModel):
    """Start a parameter sweep (``POST /api/sweeps``).

    Objectives: either ``objectives`` (1-4 ``{metric, direction}``) or the
    legacy pair ``objective_metric`` + ``objective_direction`` (both required
    then). ``sweep_mode='pareto'`` (Optuna NSGA-II) needs two or more
    objectives. Every listed strategy is swept with the swept parameters it
    defines (one search per strategy); a strategy defining none of them, or a
    parameter no selected strategy defines, is rejected.

    ``POST /api/sweeps/plan`` takes the same body and previews the launch
    (:class:`SweepPlanResponse`) without starting anything.
    """

    name: str = Field(..., description="Sweep batch name")
    strategy_ids: list[str] = Field(..., min_length=1, description="Strategy UUIDs to include")
    sweep_mode: Literal["grid", "optuna", "genetic", "pareto"] = Field(..., description="Sweep algorithm")
    objective_metric: Optional[str] = Field(None, description="Objective metric to optimize")
    objective_direction: Optional[Literal["maximize", "minimize"]] = Field(None, description="Optimization direction")
    objectives: Optional[list[ObjectiveSpec]] = Field(None, min_length=1, max_length=4)
    #: Trial budget as % of each strategy's search space. Omitted: ``grid``
    #: runs the full grid (100 %); ``optuna`` / ``genetic`` / ``pareto`` use
    #: ``settings.default_budget_pct`` (DEFAULT_BUDGET_PCT) unless their
    #: ``n_trials`` is given. The stored batch records the value used.
    budget_pct: Optional[float] = Field(
        None, ge=0.1, le=100.0,
        description=("Budget as % of each strategy's search space. Omitted: grid runs the full grid; "
                     "optuna/genetic/pareto use settings.default_budget_pct unless n_trials is given"),
    )
    overwrite_existing: bool = Field(default=False, description="Re-run candidates that have a cached result")
    concurrency: Optional[int] = Field(
        default=None, ge=1, le=16,
        description="Platform backtests this sweep runs at the same time, across all its strategies "
                    "(defaults to settings.default_concurrency, 1). Above 1 the strategies are searched "
                    "concurrently and share this one cap; at 1 they run one after another",
    )
    grid_params: Optional[dict[str, Any]] = Field(None, description="Swept parameters: {name: {values} | {min, max, increment}}")
    optuna_params: Optional[OptunaParams] = Field(None, description="Optuna / NSGA-II settings")
    genetic_params: Optional[GeneticParams] = Field(None, description="Genetic algorithm settings")

    @field_validator("objective_metric")
    @classmethod
    def _known_objective_metric(cls, v: Optional[str]) -> Optional[str]:
        return None if v is None else _check_objective_metric(v)

    @field_validator("strategy_ids")
    @classmethod
    def _unique_strategies(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(v))

    @model_validator(mode="after")
    def _resolve_objectives(self) -> "SweepRequest":
        if self.objectives is None:
            missing = [n for n in ("objective_metric", "objective_direction") if getattr(self, n) is None]
            if missing:
                raise ValueError(
                    f"{' and '.join(missing)} required (or give objectives=[{{metric, direction}}, ...])"
                )
            self.objectives = [ObjectiveSpec(metric=self.objective_metric, direction=self.objective_direction)]
        else:
            first = self.objectives[0]
            if self.objective_metric is not None and self.objective_metric != first.metric:
                raise ValueError("objective_metric must match objectives[0].metric (or be omitted)")
            if self.objective_direction is not None and self.objective_direction != first.direction:
                raise ValueError("objective_direction must match objectives[0].direction (or be omitted)")
            self.objective_metric, self.objective_direction = first.metric, first.direction
        metrics = [o.metric for o in self.objectives]
        if len(set(metrics)) != len(metrics):
            raise ValueError("each objective metric may appear only once")
        if self.sweep_mode == "pareto" and len(self.objectives) < 2:
            raise ValueError("sweep_mode 'pareto' needs at least two objectives")
        if (self.optuna_params is not None and self.optuna_params.population_size is not None
                and self.sweep_mode != "pareto"):
            raise ValueError("optuna_params.population_size applies to sweep_mode 'pareto' only")
        return self


class SweepPlanStrategy(BaseModel):
    """Cache preview of one strategy of a sweep (``POST /api/sweeps/plan``).

    Counts are candidates (backtests). ``null`` = not known before the run.
    For ``grid`` every count is exact and ``cached + new + invalid +
    duplicates == planned``. ``optuna`` / ``genetic`` / ``pareto`` choose their
    candidates from earlier results, so only the bounds are certain:
    ``cached`` / ``new`` / ``invalid`` / ``duplicates`` are null unless their
    bounds coincide (``exact`` is True when all four are known).
    """

    #: Strategy UUID (the value listed in the request's ``strategy_ids``).
    strategy_uuid: str
    #: The strategy's own ``strategy_id`` (its slug, as in the launch summary).
    strategy_id: str
    name: str
    #: Swept parameters this strategy defines (its search dimensions).
    params: list[str]
    #: Size of this strategy's search space (every combination of its values).
    combinations: int
    #: Trial budget: candidates the launch plans to evaluate (the launch's
    #: per-strategy ``budget``; summed into ``total``).
    planned: int
    #: Fewest / most of the planned trials the optimizer evaluates when not
    #: cancelled (grid: both ``planned``; an Optuna ``timeout_s`` makes the
    #: minimum 0; a genetic ``generations`` cap can make the maximum smaller).
    trials_min: int
    trials_max: int
    #: Planned candidates served from a stored run (the sweep cache rule:
    #: completed, same data_source, same generated-code fingerprint, current
    #: metrics_version, overwrite_existing off). Not billed.
    cached: Optional[int]
    #: Planned candidates that run a fresh platform backtest (billed).
    new: Optional[int]
    #: Guaranteed bounds of ``cached`` / ``new`` (equal to them when exact).
    cached_min: int
    cached_max: int
    new_min: int
    new_max: int
    #: Planned candidates the definition validator / generator refuses:
    #: recorded as failed runs, never sent to the platform.
    invalid: Optional[int]
    #: Planned candidates identical to one an earlier strategy of this sweep
    #: evaluates (same strategy_id, signal type and merged parameters): they
    #: reuse that result, not billed.
    duplicates: Optional[int]
    #: Candidates of the whole search space with a cache-valid stored run;
    #: null when the space was not enumerated (budgeted grid, or an adaptive
    #: space above the preview limit).
    cached_in_space: Optional[int]
    exact: bool


class LatestWindow(BaseModel):
    """The newest backtest window seen in stored runs (``GET /api/runs/latest-window``).

    The window fields are those of the completed run with the latest
    ``window_to`` among the runs of ``data_source`` (all null when no run has
    a recorded window). The platform's window grows by one session per
    trading day, so this is the "latest platform window" as far as stored
    results show it, not a live platform query.
    """

    #: Runs considered: "live" or "mock" (null = every run).
    data_source: Optional[str] = None
    #: The run that has this window (null when none is known).
    run_id: Optional[int] = None
    window_from: Optional[str] = None
    window_to: Optional[str] = None
    window_label: Optional[str] = None
    window_sessions: Optional[int] = None
    slippage_setting: Optional[str] = None
    #: Completed runs of ``data_source``.
    completed_runs: int = 0
    #: ... ending on ``window_to``.
    runs_on_latest: int = 0
    #: ... ending before ``window_to`` (they cover fewer sessions).
    runs_before_latest: int = 0
    #: ... with no recorded window (stored without a raw payload).
    runs_without_window: int = 0


class StaleCache(BaseModel):
    """Cached runs a sweep would reuse whose window ends before the newest one.

    The cache rule does not look at the window: a run completed on an earlier
    day is reused although it covers fewer sessions. ``overwrite_existing``
    re-runs such candidates.
    """

    #: Distinct cached runs ending before ``latest_window_to``. When ``exact``
    #: is False (adaptive modes that may not evaluate their whole space) an
    #: upper bound: the cache-valid runs of the search space, of which the
    #: optimizer may pick only some, or for a space too large to enumerate the
    #: strategy's stored completed runs that could be hits (at most its trials).
    runs: int
    exact: bool
    #: Earliest / latest ``window_to`` among those runs (null when ``runs`` is 0).
    window_to_min: Optional[str] = None
    window_to_max: Optional[str] = None
    #: The newest window end seen for the sweep's data source.
    latest_window_to: str
    #: Cached runs it would reuse that have no recorded window (same
    #: exactness as ``runs``).
    unknown_window_runs: int = 0


class SweepPlanResponse(BaseModel):
    """``POST /api/sweeps/plan``: what ``POST /api/sweeps`` with the same body
    would evaluate, serve from cache and backtest anew. Starts and stores
    nothing. Validation and 422 bodies are those of ``POST /api/sweeps``;
    unlike it, the preview does not need a platform login (a warning says
    so when logged out).
    """

    sweep_mode: str
    #: Data source the cache is checked against ("live" or "mock"): the one
    #: the launch would record.
    data_source: Literal["live", "mock"]
    overwrite_existing: bool
    #: Trial budget summed over strategies (equals ``total`` of POST /api/sweeps).
    total: int
    #: Search-space size summed over strategies.
    search_space: int
    strategies: list[SweepPlanStrategy]
    #: Sums over ``strategies``; null when any strategy's value is null.
    cached_total: Optional[int]
    new_total: Optional[int]
    cached_min_total: int
    cached_max_total: int
    new_min_total: int
    new_max_total: int
    #: True when every strategy's counts are exact.
    exact: bool
    #: Readable notes: why counts are bounds, refused candidates, other
    #: sweeps that may fill the cache first, not logged in, ...
    #: (``window_warning`` is one of them when set).
    warnings: list[str] = Field(default_factory=list)
    #: Newest backtest window seen for ``data_source`` (null when none is stored).
    latest_window: Optional[LatestWindow] = None
    #: Cached runs this sweep would reuse that end before ``latest_window``
    #: (null when there are none, or overwrite_existing is on).
    stale_cache: Optional[StaleCache] = None
    #: The readable form of ``stale_cache`` ("N cached runs end on DATE, before
    #: the newest platform window ending DATE; tick Overwrite to re-run them."),
    #: null when ``stale_cache`` is null. POST /api/sweeps returns it too.
    window_warning: Optional[str] = None


class SweepWindow(BaseModel):
    """Backtest windows of a sweep's completed member runs (cached ones included)."""

    #: Earliest ``window_from`` / latest ``window_to`` (null when no member
    #: run has a recorded window).
    window_from: Optional[str] = None
    window_to: Optional[str] = None
    #: Earliest ``window_to``: equals ``window_to`` unless the runs end on
    #: different sessions.
    window_to_min: Optional[str] = None
    #: True when the runs with a recorded window do not all share one window
    #: (``window_from``, ``window_to``, ``window_sessions``): their metrics
    #: cover different session ranges.
    windows_differ: bool = False
    runs_with_window: int = 0
    runs_without_window: int = 0


class SweepBatch(BaseModel):
    """Sweep batch information."""

    id: int
    name: str
    strategy_ids: list[str]
    sweep_mode: str
    objective_metric: Optional[str]
    objective_direction: Optional[str]
    budget_pct: Optional[float]
    overwrite_existing: bool
    concurrency: int
    status: Literal["queued", "running", "paused", "completed", "cancelled", "failed"]
    #: Candidates planned (trial budget summed over strategies); once a batch
    #: completes, the number actually evaluated.
    total_combinations: int
    completed_count: int
    skipped_count: int
    failed_count: int
    created_at: str
    updated_at: str
    started_at: Optional[str]
    completed_at: Optional[str]
    error_message: Optional[str]
    #: "live" (platform) or "mock" (synthetic); None for batches that predate tagging.
    data_source: Optional[str] = None
    #: Objectives the batch optimised (legacy batches: the single objective).
    objectives: list[dict[str, str]] = Field(default_factory=list)
    #: Single-objective batches: the best completed member run and its score.
    best_run_id: Optional[int] = None
    best_score: Optional[float] = None
    #: Multi-objective batches: number of runs on the Pareto front.
    pareto_size: Optional[int] = None
    #: Resolved settings (seeds, optimizer parameters, per-strategy plan).
    optimizer_params: Optional[dict[str, Any]] = None
    #: Backtest windows of the completed member runs (:class:`SweepWindow`).
    window: Optional[SweepWindow] = None
    #: Entry window / scan interval sweep configuration metadata, when swept.
    entry_window_config: Optional[dict[str, Any]] = None
    #: Why the sweep was interrupted by a server stop ("shutdown" | "orphan"),
    #: so the queue can offer to resume it; None when it was not interrupted
    #: (a sweep cancelled by its user is not resumeable).
    interrupt_reason: Optional[str] = None
    #: When that interruption was recorded (ISO timestamp).
    interrupt_at: Optional[str] = None

    @field_validator("strategy_ids", mode="before")
    @classmethod
    def parse_strategy_ids(cls, v: Any) -> list[str]:
        """Parse strategy_ids from JSON string if needed."""
        import json

        if isinstance(v, str):
            return json.loads(v)
        return v


class SweepProgress(BaseModel):
    """Sweep progress update.

    ``requests_per_second``: platform backtests (completed + failed) per second
    of active (non-paused) time. ``eta_seconds``: remaining candidates
    (total - completed - skipped - failed) at that backtest rate (cache hits
    are instant and do not raise it); null when the batch is finished or no
    backtest has ended yet.
    """

    batch_id: int
    status: str
    total: int
    completed: int
    skipped: int
    failed: int
    requests_per_second: float
    eta_seconds: Optional[float]


class SweepControlRequest(BaseModel):
    """Control sweep execution.

    ``restart`` continues an interrupted sweep (``cancelled`` with
    ``interrupt_reason``) from where it stopped, on the same batch.
    """

    action: Literal["pause", "resume", "cancel", "restart"]


class ParetoResponse(BaseModel):
    """``GET /api/sweeps/{id}/pareto``.

    ``front`` are the non-dominated completed member runs (best first by the
    first objective). ``ranks`` maps every ranked run id to its 0-based Pareto
    rank (0 = front). ``crowding`` is the NSGA-II crowding distance per run
    (null = boundary point, i.e. infinite). ``excluded_count`` counts
    completed members missing an objective value.
    """

    batch_id: int
    objectives: list[dict[str, str]]
    front: list["RunSummary"]
    ranks: dict[str, int]
    crowding: dict[str, Optional[float]]
    excluded_count: int
    total: int


# ============================================================================
# Backtest Run Schemas
# ============================================================================


class EquityPoint(BaseModel):
    """One point of ``equity_curve``: the end of one backtest session.

    The list has one point per platform session (filled or not), in date order:

    * ``date``: session date, ``YYYY-MM-DD``.
    * ``pnl``: that session's net P&L in USD (day 1 included).
    * ``cum_pnl``: cumulative net P&L in USD through this session; the last
      point equals the run's ``total_pnl``.
    * ``equity``: ``starting_capital + cum_pnl`` in USD (the account curve the
      drawdown metrics are measured on).
    * ``num_filled``: order fills that session (None when unreported).

    Plot ``cum_pnl`` (or ``equity``) against ``date``; the curve starts from the
    starting capital, so the first point already includes the first session.
    Rows stored before this format may only carry ``date``/``pnl``/``num_filled``
    (cumulate ``pnl``) or a platform ``nlv``.
    """

    date: Optional[str] = None
    pnl: Optional[float] = None
    cum_pnl: Optional[float] = None
    equity: Optional[float] = None
    num_filled: Optional[int] = None

    model_config = {"extra": "allow"}

    @field_validator("pnl", "cum_pnl", "equity", mode="before")
    @classmethod
    def _number_or_none(cls, v: Any) -> Optional[float]:
        """Numeric strings are accepted; anything unreadable is unavailable (None)."""
        if v is None or isinstance(v, bool):
            return None
        try:
            number = float(v)
        except (TypeError, ValueError):
            return None
        return number if number == number and abs(number) != float("inf") else None

    @field_validator("num_filled", mode="before")
    @classmethod
    def _count_or_none(cls, v: Any) -> Optional[int]:
        if v is None or isinstance(v, bool):
            return None
        try:
            number = float(v)
        except (TypeError, ValueError):
            return None
        return int(number) if number.is_integer() else None

    @field_validator("date", mode="before")
    @classmethod
    def _date_text(cls, v: Any) -> Optional[str]:
        return None if v is None else str(v)


def _decode_json_field(v: Any) -> Any:
    if isinstance(v, str):
        if not v.strip():
            return None
        return json.loads(v)
    return v


class RunSummary(BaseModel):
    """One backtest run as listed by ``GET /api/runs`` (no heavy series).

    Units follow the metrics contract: USD for P&L-type fields (JSON numbers);
    ``max_drawdown`` is a USD magnitude >= 0 and ``max_drawdown_pct`` a percent
    magnitude >= 0 of the running equity peak; ``win_rate``, ``cagr_pct``,
    ``volatility``, ``total_return_pct`` are percent (0-100); counts are
    integers whose meaning ``stats_basis`` gives ("trade" = per-trade records,
    "session" = traded sessions). ``None`` means unavailable.
    """

    id: int
    batch_id: Optional[int] = None
    param_hash: str
    strategy_id: str
    params: dict[str, Any] = Field(default_factory=dict)
    #: completed | failed (pending | running are reserved).
    status: str
    error_message: Optional[str] = None
    #: Most recent failed attempt, also when a previous good result was kept.
    last_error: Optional[str] = None
    attempts: Optional[int] = None

    # USD
    total_pnl: Money = None
    net_pnl: Money = None
    gross_pnl: Money = None
    total_commissions: Money = None
    avg_trade_pnl: Money = None
    largest_win: Money = None
    largest_loss: Money = None
    avg_winning_trade: Money = None
    avg_losing_trade: Money = None
    max_drawdown: Money = None
    best_day: Money = None
    worst_day: Money = None
    starting_capital: Money = None
    final_equity: Money = None
    expectancy: Optional[float] = None

    # Counts
    stats_basis: Optional[Literal["trade", "session"]] = None
    trade_count: Optional[int] = None
    winning_trades: Optional[int] = None
    losing_trades: Optional[int] = None
    breakeven_trades: Optional[int] = None
    fills_count: Optional[int] = None
    session_count: Optional[int] = None
    consecutive_wins: Optional[int] = None
    consecutive_losses: Optional[int] = None

    # Percent (0-100)
    win_rate: Optional[float] = None
    cagr_pct: Optional[float] = None
    total_return_pct: Optional[float] = None
    max_drawdown_pct: Optional[float] = None
    volatility: Optional[float] = None
    largest_trade_pct: Optional[float] = None

    # Ratios
    sharpe_ratio: Optional[float] = None
    sortino_ratio: Optional[float] = None
    calmar_ratio: Optional[float] = None
    #: CAGR % / max drawdown %, whole backtest period; always this run's
    #: cagr_pct / max_drawdown_pct (never the platform's). None when either is
    #: unknown or there is no drawdown.
    mar_ratio: Optional[float] = None
    recovery_factor: Optional[float] = None
    profit_factor: Optional[float] = None

    avg_holding_time_minutes: Optional[float] = None
    seasonality_hourly: Optional[dict[str, float]] = None
    seasonality_weekday: Optional[dict[str, float]] = None

    # Backtest window (platform metadata, see backend.metrics.WINDOW_COLUMNS).
    # Null when unknown (no raw payload stored, failed run).
    #: First / last session of the platform window the run covers (YYYY-MM-DD).
    window_from: Optional[str] = None
    window_to: Optional[str] = None
    #: The platform's window name, e.g. "all trading sessions".
    window_label: Optional[str] = None
    #: Sessions in the window (the platform's ``total_sessions``); compare
    #: ``session_count``, the session rows the metrics were computed from.
    window_sessions: Optional[int] = None
    #: The platform's slippage setting as sent, e.g. "0.05".
    slippage_setting: Optional[str] = None

    # Entry timing window & scan interval metadata (null on legacy rows).
    entry_mode: Optional[str] = None
    entry_window_start: Optional[str] = None
    entry_window_end: Optional[str] = None
    entry_window_minutes: Optional[int] = None
    scan_interval_minutes: Optional[int] = None
    condition_policy: Optional[str] = None

    #: "live" = platform backtest, "mock" = synthetic offline result,
    #: "unknown" = legacy row stored before runs were tagged.
    data_source: str = "unknown"
    #: Data-quality notes (assumed starting capital, reconciliation mismatches,
    #: legacy formulas, ...). Empty when the run is clean.
    warnings: list[str] = Field(default_factory=list)
    metrics_version: Optional[int] = None
    source_hash: Optional[str] = None

    created_at: str
    updated_at: Optional[str] = None

    @field_validator("params", mode="before")
    @classmethod
    def parse_params(cls, v: Any) -> dict[str, Any]:
        """Parse params from JSON string if needed."""
        v = _decode_json_field(v)
        return v if isinstance(v, dict) else {}

    @field_validator("seasonality_hourly", "seasonality_weekday", mode="before")
    @classmethod
    def parse_seasonality(cls, v: Any) -> Optional[dict[str, float]]:
        """Parse seasonality from JSON string if needed."""
        v = _decode_json_field(v)
        return v if isinstance(v, dict) and v else None

    @field_validator("warnings", mode="before")
    @classmethod
    def parse_warnings(cls, v: Any) -> list[str]:
        v = _decode_json_field(v)
        if v is None:
            return []
        return [str(item) for item in v] if isinstance(v, list) else [str(v)]

    @field_validator("total_pnl", "net_pnl", "gross_pnl", "total_commissions",
                     "avg_trade_pnl", "largest_win", "largest_loss", "max_drawdown",
                     "avg_winning_trade", "avg_losing_trade", "best_day", "worst_day",
                     "starting_capital", "final_equity", mode="before")
    @classmethod
    def parse_decimal(cls, v: Any) -> Optional[Decimal]:
        """Parse Decimal from string or float."""
        if v is None or v == "":
            return None
        if isinstance(v, Decimal):
            return v
        if isinstance(v, str):
            return Decimal(v)
        return Decimal(str(v))


#: Backwards-compatible name for the list row model.
BacktestRun = RunSummary


class BacktestRunDetail(RunSummary):
    """``GET /api/runs/{id}``: the summary plus series and the backtested code."""

    #: Per-session equity series; see :class:`EquityPoint` for the point shape.
    equity_curve: Optional[list[EquityPoint]] = None
    seasonality_daily: Optional[dict[str, float]] = None
    #: Exactly the Starlark that produced these metrics (or that failed).
    starlark_code: Optional[str] = None
    #: True when the raw platform payload is stored (GET /api/runs/{id}/raw).
    has_raw_response: bool = False

    @field_validator("equity_curve", mode="before")
    @classmethod
    def parse_equity_curve(cls, v: Any) -> Optional[list[dict[str, Any]]]:
        """Parse the per-session equity series from JSON string if needed;
        entries that are not points (non-objects) are dropped."""
        v = _decode_json_field(v)
        if not isinstance(v, list):
            return None
        return [point for point in v if isinstance(point, dict)]

    @field_validator("seasonality_daily", mode="before")
    @classmethod
    def parse_daily(cls, v: Any) -> Optional[dict[str, float]]:
        v = _decode_json_field(v)
        return v if isinstance(v, dict) and v else None


class BacktestRunsResponse(BaseModel):
    """Paginated backtest runs response."""

    runs: list[RunSummary]
    total: int
    limit: int
    offset: int


class MetricDefinition(BaseModel):
    """One entry of ``GET /api/metrics``."""

    key: str
    label: str
    unit: Literal["usd", "percent", "ratio", "count", "minutes"]
    direction: Literal["maximize", "minimize"]
    objective: bool
    #: Plain-text definition (tooltips); only some metrics carry one, and the
    #: key is left out of the response when absent.
    description: Optional[str] = None


class MetricsCatalogResponse(BaseModel):
    metrics: list[MetricDefinition]


class RunsExportRequest(BaseModel):
    """Export runs to file."""

    format: Literal["json", "csv"] = Field(..., description="Export format")
    run_ids: Optional[list[int]] = Field(None, description="Specific run IDs to export")
    batch_id: Optional[int] = Field(None, description="Export all runs from batch")


# ============================================================================
# Validation Schemas
# ============================================================================


class ValidateRequest(BaseModel):
    """Validate strategy source code."""

    source: str = Field(..., description="Starlark source code")


class ValidateResponse(BaseModel):
    """Validation result."""

    valid: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class DefinitionValidationRequest(BaseModel):
    """Validate a strategy *definition* before it is saved."""

    strategy_id: str = Field(default="draft", description="Strategy identifier")
    name: str = Field(default="", description="Display name (unused by the validator)")
    signal_type: str = Field(default="time", description="Entry model key")
    structure: Optional[str] = Field(None, description="Option structure override")
    parameters: dict[str, Any] = Field(default_factory=dict, description="Parameter values")


class DefinitionValidationResponse(BaseModel):
    """Result of generating and validating a strategy definition."""

    valid: bool
    errors: list[str] = Field(default_factory=list)
    #: Definition warnings (settings with no effect, data heads-ups; never
    #: fatal) followed by the platform validator's warnings.
    warnings: list[str] = Field(default_factory=list)
    starlark_code: Optional[str] = Field(None, description="Generated source that was validated")
    code_bytes: Optional[int] = Field(None, description="Generated source size in bytes")
    #: "live" = checked by the 0dtespx platform; "mock" = the offline mock
    #: client checked it (syntax only, not a platform validation).
    data_source: Optional[Literal["live", "mock"]] = None


# ============================================================================
# Preview Schemas
# ============================================================================


class PreviewStartRequest(BaseModel):
    """Start a preview backtest."""

    source: Optional[str] = Field(None, description="Starlark source code")
    config: Optional[dict[str, Any]] = Field(None, description="Strategy configuration")


class PreviewStatus(BaseModel):
    """Preview status."""

    source_hash: str
    status: Literal["processing", "completed", "failed"]
    progress: Optional[float] = None


class PreviewResults(BaseModel):
    """Preview results."""

    source_hash: str
    status: str
    metrics: dict[str, Any]
    daily_pnls: list[dict[str, Any]] = Field(default_factory=list)
    trades: list[dict[str, Any]] = Field(default_factory=list)
    equity_curve: Optional[list[dict[str, Any]]] = None


# ============================================================================
# Health & System Schemas
# ============================================================================


class HealthResponse(BaseModel):
    """API health status.

    ``mode`` distinguishes a real platform session from the offline mock client.
    Mock results are synthetic, so the UI surfaces this rather than letting
    ``api_reachable`` imply real backtest data.
    """

    status: str
    version: str = "1.0.0"
    #: Whether the platform's public /health answered (no login needed);
    #: None in mock mode, where the platform is not used.
    api_reachable: Optional[bool] = None
    #: Whether a platform session (or the mock) is logged in.
    authenticated: bool = False
    mode: str = "live"


class SystemStatus(BaseModel):
    """System status information."""

    database_connected: bool
    api_authenticated: bool
    active_sweeps: int
    queued_sweeps: int
    backtests_in_flight: int = Field(
        0, description="Platform backtests this server process has between submit and result right now, all sweeps")
    submissions_waiting: int = Field(
        0, description="Of those, submissions backing off after a capacity refusal (429 / too_many_active_backtests)")
    capacity_refusals: int = Field(
        0, description="Submissions the platform refused as at capacity since the server started (each is retried)")
    api_retries: Optional[dict[str, Any]] = Field(
        None, description=("Retries of the current platform client since it was created (login or restart): "
                           "total, by_kind (rate_limited, server_error, timeout, connection_error, relogin), "
                           "exhausted, last, concurrency. Null in mock mode or when not logged in"))


# ============================================================================
# Market data (GET /api/market-data, POST /api/market-data/refresh)
# ============================================================================

MarketDataRefreshStage = Literal["starting", "downloading", "building", "checking", "waiting_for_sweep",
                                 "applying", "updating_strategies"]


class MarketDataCoverage(BaseModel):
    """The sessions the active market data covers."""

    first_session: str = Field(..., description="First session every bundled series covers (ISO date)")
    last_session: str = Field(..., description=(
        "Last session covered: the market day after the last close (its prior closes and seeds are known)"))
    last_close: str = Field(..., description="The last market day with an SPX / VIX close (the data runs through it)")
    sessions: int = Field(..., description="Market days first_session .. last_session")


class MarketDataRefreshState(BaseModel):
    """The running refresh, else the outcome of the last one (``idle``: none yet)."""

    state: Literal["idle", "running", "succeeded", "partial", "failed"]
    stage: Optional[MarketDataRefreshStage] = Field(None, description="While running: what it is doing")
    stage_text: Optional[str] = Field(None, description="While running: the stage in plain words")
    trigger: Optional[Literal["manual", "startup"]] = None
    message: Optional[str] = Field(None, description="The state in one or two plain sentences")
    started_at: Optional[str] = Field(None, description="UTC ISO timestamp")
    finished_at: Optional[str] = Field(None, description="UTC ISO timestamp (null while running)")
    appended_days: list[str] = Field(default_factory=list, description="Market days the refresh added")
    stopped_at: Optional[str] = Field(None, description="Partial: the first market day it could not add")
    stopped_because: Optional[str] = Field(None, description="Partial: why (the source that lacks the day)")
    warnings: list[str] = Field(default_factory=list, description=(
        "Revisions of existing rows and source disagreements (never applied), strategies left unchanged"))
    error: Optional[str] = Field(None, description="Failed: why, in plain words (the previous data is kept)")
    waiting_for_sweep: bool = Field(False, description="The new data waits for the active sweep(s) to finish")
    waiting_for_sweeps: list[int] = Field(default_factory=list, description="Ids of the sweeps it waits for")
    strategies_updated: int = Field(0, description="Saved strategies whose stored code was regenerated")


class MarketDataStatus(BaseModel):
    """The app's market data: coverage, how far behind it is, and the refresh state."""

    coverage: Optional[MarketDataCoverage] = Field(None, description="Null when the data cannot be read")
    source: Optional[Literal["shipped", "runtime"]] = Field(None, description=(
        "shipped: the files that come with the app; runtime: data the app refreshed (MARKET_DATA_DIR)"))
    data_problem: Optional[str] = Field(None, description="Why the market data cannot be read")
    source_note: Optional[str] = Field(None, description="Why the refreshed data is not used (if it exists)")
    latest_completed_day: Optional[str] = Field(None, description=(
        "Latest completed NYSE market day (US Eastern; a day counts from 18:00 ET)"))
    days_behind: Optional[int] = Field(None, description=(
        "Market days after last_close up to and including latest_completed_day (null when unknown)"))
    calendar_note: Optional[str] = Field(None, description="Why days_behind is unknown")
    auto_refresh: bool = Field(..., description="MARKET_DATA_AUTO_REFRESH (a refresh at startup when > 1 day behind)")
    auto_refresh_note: Optional[str] = Field(None, description="Why no refresh ran at startup (mock mode, off)")
    mock: bool = Field(..., description="USE_MOCK: no automatic refresh; the Refresh button still works")
    last_attempt_at: Optional[str] = Field(None, description="Start of the running refresh, else end of the last one")
    last_success_at: Optional[str] = Field(None, description="End of the last refresh that succeeded or was partial")
    refresh: MarketDataRefreshState
    started: Optional[bool] = Field(None, description=(
        "POST only: true when this request started the refresh, false when one was already running"))

ParetoResponse.model_rebuild()
