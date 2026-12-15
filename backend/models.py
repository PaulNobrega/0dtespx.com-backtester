"""Pydantic v2 schemas for API requests and responses."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator, ValidationInfo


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


class StrategyConfig(BaseModel):
    """Strategy configuration from user or import file.

    Accepts two formats:
    1. Plain format: {"strategy_id": ..., "name": ..., "signal_type": ...,
                     "parameters": {"VIX_MIN": 12.0, ...}}
    2. Schema v1.0 (import files): {"id": ..., "name": ..., "signal_type": ...,
                                     "parameters": {"VIX_MIN": {"value": 12.0, ...}}}
    """

    model_config = {"extra": "ignore"}

    strategy_id: str = Field(..., description="Strategy identifier")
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

        params = data.get("parameters") or {}

        # An explicit "structure" key at strategy level becomes STRUCTURE.
        if isinstance(params, dict) and "structure" in params and "STRUCTURE" not in params:
            params = dict(params)
            params["STRUCTURE"] = params.pop("structure")

        # Normalize rich parameter wrappers to plain values, dropping nulls.
        if isinstance(params, dict):
            normalized: dict[str, Any] = {}
            for key, value in params.items():
                if isinstance(value, dict) and "value" in value:
                    val = value["value"]
                else:
                    val = value
                if val is None:
                    continue
                normalized[key] = val
            params = normalized

        # Default the entry model for older samples that only say "time_entry".
        if not data.get("signal_type"):
            data["signal_type"] = "time"

        data["parameters"] = params
        return data


class StrategyWithCode(BaseModel):
    """Strategy with generated Starlark code."""

    id: str
    name: str
    strategy_id: str
    signal_type: str
    parameters: dict[str, Any]
    starlark_code: str
    created_at: str
    updated_at: str


class StrategyImportRequest(BaseModel):
    """Import multiple strategies from JSON."""

    strategies: list[StrategyConfig] = Field(..., description="List of strategy configurations")


class StrategyImportResponse(BaseModel):
    """Response from strategy import."""

    imported: int
    errors: list[str] = Field(default_factory=list)


# ============================================================================
# Sweep Schemas
# ============================================================================


class SweepRequest(BaseModel):
    """Start a parameter sweep."""

    name: str = Field(..., description="Sweep batch name")
    strategy_ids: list[str] = Field(..., description="Strategy UUIDs to include")
    sweep_mode: Literal["grid", "optuna", "genetic"] = Field(..., description="Sweep algorithm")
    objective_metric: Optional[str] = Field(None, description="Objective metric to optimize")
    objective_direction: Optional[Literal["maximize", "minimize"]] = Field(None, description="Optimization direction")
    budget_pct: Optional[float] = Field(None, ge=0.1, le=100.0, description="Budget as % of total grid")
    overwrite_existing: bool = Field(default=False, description="Re-run existing param hashes")
    concurrency: int = Field(default=4, ge=1, le=16, description="Max concurrent API requests")
    grid_params: Optional[dict[str, Any]] = Field(None, description="Grid search parameter ranges")
    optuna_params: Optional[dict[str, Any]] = Field(None, description="Optuna-specific settings")
    genetic_params: Optional[dict[str, Any]] = Field(None, description="Genetic algorithm settings")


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
    total_combinations: int
    completed_count: int
    skipped_count: int
    failed_count: int
    created_at: str
    updated_at: str
    started_at: Optional[str]
    completed_at: Optional[str]
    error_message: Optional[str]

    @field_validator("strategy_ids", mode="before")
    @classmethod
    def parse_strategy_ids(cls, v: Any) -> list[str]:
        """Parse strategy_ids from JSON string if needed."""
        import json

        if isinstance(v, str):
            return json.loads(v)
        return v


class SweepProgress(BaseModel):
    """Sweep progress update."""

    batch_id: int
    status: str
    total: int
    completed: int
    skipped: int
    failed: int
    requests_per_second: float
    eta_seconds: Optional[float]


class SweepControlRequest(BaseModel):
    """Control sweep execution."""

    action: Literal["pause", "resume", "cancel"]


# ============================================================================
# Backtest Run Schemas
# ============================================================================


class BacktestRun(BaseModel):
    """Single backtest run result."""

    id: int
    batch_id: Optional[int]
    param_hash: str
    strategy_id: str
    params: dict[str, Any]
    status: Literal["pending", "running", "completed", "failed"]
    error_message: Optional[str]

    # Metrics
    total_pnl: Optional[Decimal] = None
    net_pnl: Optional[Decimal] = None
    gross_pnl: Optional[Decimal] = None
    total_commissions: Optional[Decimal] = None
    avg_trade_pnl: Optional[Decimal] = None
    largest_win: Optional[Decimal] = None
    largest_loss: Optional[Decimal] = None

    trade_count: Optional[int] = None
    winning_trades: Optional[int] = None
    losing_trades: Optional[int] = None
    win_rate: Optional[float] = None
    profit_factor: Optional[float] = None
    expectancy: Optional[float] = None

    max_drawdown: Optional[Decimal] = None
    cagr_pct: Optional[float] = None
    max_drawdown_pct: Optional[float] = None
    sharpe_ratio: Optional[float] = None
    sortino_ratio: Optional[float] = None
    calmar_ratio: Optional[float] = None
    volatility: Optional[float] = None

    avg_holding_time_minutes: Optional[float] = None
    avg_winning_trade: Optional[Decimal] = None
    avg_losing_trade: Optional[Decimal] = None

    seasonality_hourly: Optional[dict[str, float]] = None
    seasonality_daily: Optional[dict[str, float]] = None
    seasonality_weekday: Optional[dict[str, float]] = None

    #: Platform-reported per-session equity, plotted verbatim by the run detail.
    equity_curve: Optional[list[dict[str, Any]]] = None

    consecutive_wins: Optional[int] = None
    consecutive_losses: Optional[int] = None
    largest_trade_pct: Optional[float] = None
    #: `mock` marks synthetic offline results; `live` means platform backtests.
    data_source: str = "live"

    created_at: str

    @field_validator("params", mode="before")
    @classmethod
    def parse_params(cls, v: Any) -> dict[str, Any]:
        """Parse params from JSON string if needed."""
        import json

        if isinstance(v, str):
            return json.loads(v)
        return v

    @field_validator("equity_curve", mode="before")
    @classmethod
    def parse_equity_curve(cls, v: Any) -> Optional[list[dict[str, Any]]]:
        """Parse the per-session equity series from JSON string if needed."""
        import json

        if isinstance(v, str):
            return json.loads(v)
        return v

    @field_validator("seasonality_hourly", "seasonality_daily", "seasonality_weekday", mode="before")
    @classmethod
    def parse_seasonality(cls, v: Any) -> Optional[dict[str, float]]:
        """Parse seasonality from JSON string if needed."""
        import json

        if isinstance(v, str):
            return json.loads(v)
        return v

    @field_validator("total_pnl", "net_pnl", "gross_pnl", "total_commissions",
                     "avg_trade_pnl", "largest_win", "largest_loss", "max_drawdown",
                     "avg_winning_trade", "avg_losing_trade", mode="before")
    @classmethod
    def parse_decimal(cls, v: Any) -> Optional[Decimal]:
        """Parse Decimal from string or float."""
        if v is None:
            return None
        if isinstance(v, Decimal):
            return v
        if isinstance(v, str):
            return Decimal(v)
        return Decimal(str(v))


class BacktestRunDetail(BacktestRun):
    """Backtest run with full details including Starlark code."""

    starlark_code: Optional[str] = None
    raw_preview_response: Optional[dict[str, Any]] = None


class BacktestRunsResponse(BaseModel):
    """Paginated backtest runs response."""

    runs: list[BacktestRun]
    total: int
    limit: int
    offset: int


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
    warnings: list[str] = Field(default_factory=list)
    starlark_code: Optional[str] = Field(None, description="Generated source that was validated")
    code_bytes: Optional[int] = Field(None, description="Generated source size in bytes")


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
    api_reachable: bool = False
    mode: str = "live"


class SystemStatus(BaseModel):
    """System status information."""

    database_connected: bool
    api_authenticated: bool
    active_sweeps: int
    queued_sweeps: int