"""FastAPI application for 0DTE SPX Sweep & WhisperTrades Filter Backtester."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import sys
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import Body, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import get_settings
from .database import (
    RUN_JSON_FIELDS,
    RUN_METRIC_COLUMNS,
    RUN_SORT_FIELDS,
    RawPayloadError,
    get_database,
    has_raw_payload,
    raw_payload,
    raw_payload_text,
)
from .metrics import (
    METRIC_DEFINITIONS,
    METRIC_DIRECTIONS,
    METRICS_VERSION,
    WINDOW_COLUMNS,
    backtest_window,
    normalise_window,
    parse_decimal,
)
from .market_data_service import MarketDataService
from .models import (
    AuthRequest,
    AuthResponse,
    BacktestRunDetail,
    BacktestRunsResponse,
    HealthResponse,
    LatestWindow,
    MarketDataStatus,
    MetricsCatalogResponse,
    ParetoResponse,
    RunSummary,
    PreviewResults,
    PreviewStartRequest,
    SweepBatch,
    SweepControlRequest,
    SweepPlanResponse,
    SweepProgress,
    SweepRequest,
    SweepWindow,
    StrategyConfig,
    StrategyImportRequest,
    StrategyImportResponse,
    StrategyImportResult,
    StrategySaved,
    StrategyUpdate,
    StrategyWithCode,
    SystemStatus,
    DefinitionValidationRequest,
    DefinitionValidationResponse,
    ValidateRequest,
    ValidateResponse,
    strategy_id_problem,
)
from .optimizers import pareto
from .optimizers.params import code_fingerprint as _code_fingerprint
from .optimizers.params import param_hash as _param_hash
from .optimizers.manager import (
    ACTIVE_STATUSES,
    _is_mock_client,
    client_data_source,
    OptimizerManager,
    SweepControlError,
    SweepSpec,
    SweepValidationError,
)
from .starlark_gen import generate_strategy_code

logger = logging.getLogger(__name__)

settings = get_settings()
db = get_database()

#: Catalog parameters that hold a ``(minutes, %)`` exit schedule: whether its
#: steps are losses (take-profit steps are positive, stop-loss steps negative).
_EXIT_SCHEDULES = {"GRADUATED_TP": False, "GRADUATED_SL": True}


def _schedule_shape_problem(name: str, params: dict[str, Any]) -> str:
    """The refusal of a schedule value that is not a list of ``(minutes, %)`` pairs.

    Its example is legal on the definition's book (engine_parts.schedule_example:
    a debit stop cannot be below -100), judged by the structure the exits
    manage (on orb_dual_side the sides' structures).
    """
    from .engine_parts import STRUCTURES, schedule_example
    from .param_catalog import canonicalise_definition
    from .signals.entry import exit_structures

    try:
        traded = exit_structures(canonicalise_definition(params))
    except Exception:  # an unreadable definition: the other checks explain it
        traded = ()
    debit = bool(traded) and STRUCTURES[traded[0]].effect == "debit"
    example = schedule_example(_EXIT_SCHEDULES[name], debit)
    return f"'{name}' must be a list of (minutes, %) pairs, e.g. \"{example}\"."


def _normalized_schedule(value: Any) -> Any:
    """Parse a graduated schedule string so validation checks the actual steps."""
    from .param_catalog import _parse_graduated_text

    if isinstance(value, str):
        return _parse_graduated_text(value)
    return value


def _decode_json(value):
    """Return a parsed JSON value, or the original when it is absent/malformed."""
    if isinstance(value, (dict, list)) or value is None:
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return None


#: Keys that accompany a definition but are not catalog parameters.
_META_KEYS = {"signal_type", "SIGNAL_TYPE"}


def canonicalise_params(params: dict[str, Any]) -> dict[str, Any]:
    """Return the definition-time canonical form of a strategy's parameters.

    Import files carry legacy names (``TRAIL_ARM_PCT``, ``LONG_PUT_DELTA``,
    ``USE_TRAILING_STOP``), rich wrappers (``{"value": ...}``) and any-case
    enum spellings. Every row is stored in the generator's canonical form
    (:func:`backend.param_catalog.canonicalise_definition`), so sweeps, the
    builder and the generated code all read the same values. Numbers are
    never rescaled (CONTRACT section 1).
    """
    from .param_catalog import canonicalise_definition

    return canonicalise_definition(params or {})


def _value_problems(params: dict[str, Any]) -> list[str]:
    """Unknown parameter names and values outside the catalog's type/range."""
    from .param_catalog import ALL_PARAMS, normalise_param_name, validate_param_value

    # Unknown names and out-of-range values were previously accepted silently
    # and stored and swept as if valid. Check every declared value against the
    # catalog (in its declared unit, never rescaled).
    problems: list[str] = []
    for raw_name, raw_value in (params or {}).items():
        if str(raw_name) in _META_KEYS or str(raw_name).lower() == "signal_type":
            continue
        name = normalise_param_name(str(raw_name))
        defn = ALL_PARAMS.get(name)
        if defn is None:
            msg = f"Unknown parameter '{raw_name}'."
            if msg not in problems:
                problems.append(msg)
            continue
        value = raw_value["value"] if isinstance(raw_value, dict) and "value" in raw_value else raw_value
        if value is None:
            continue
        checked = _normalized_schedule(value) if name in _EXIT_SCHEDULES else value
        if validate_param_value(name, checked):
            continue
        if name in _EXIT_SCHEDULES:
            msg = _schedule_shape_problem(name, params)
            if msg not in problems:
                problems.append(msg)
            continue

        detail = ""
        param_type = defn.get("param_type")
        unit = f" {defn['unit']}" if defn.get("unit") and param_type == "number" else ""
        if param_type == "number":
            if defn.get("min_value") is not None and defn.get("max_value") is not None:
                detail = f" (allowed {defn['min_value']}..{defn['max_value']}{unit})"
            elif defn.get("min_value") is not None:
                detail = f" (minimum {defn['min_value']}{unit})"
            elif defn.get("max_value") is not None:
                detail = f" (maximum {defn['max_value']}{unit})"
        elif defn.get("options"):
            detail = " (allowed " + ", ".join(str(o) for o in defn["options"]) + ")"
        elif param_type == "boolean":
            detail = " (expected true or false)"

        msg = f"'{name}' has an invalid value {value!r}{detail}."
        if msg not in problems:
            problems.append(msg)
    return problems


def definition_report(params: dict[str, Any], signal_type: Optional[str] = None):
    """Every problem and warning of a strategy definition (one check for every entry point).

    ``problems`` (fatal) = unknown parameter names and values outside the
    catalog range, plus :func:`backend.param_catalog.validate_definition`:
    exactly what the generator refuses (no or unknown STRUCTURE, a wing that
    cannot be resolved, an unknown or unavailable entry model, an ORB
    direction the structure loses on, a contradictory exit ...).
    ``warnings`` = :func:`backend.param_catalog.definition_warnings`
    (settings that have no effect, data heads-ups); never a reason to reject.

    ``signal_type`` (the entry model) may also be given inside ``params``;
    the argument wins. Returns a :class:`backend.param_catalog.DefinitionReport`.
    """
    from .param_catalog import DefinitionReport, analyse_definition

    raw = dict(params or {})
    if signal_type is not None:
        raw.pop("SIGNAL_TYPE", None)
        raw["signal_type"] = signal_type
    problems = _value_problems(raw)
    report = analyse_definition(raw)
    # A schedule the exit method reads is refused by the exit analysis in its
    # own words (with the field's example): the shape message would repeat it.
    explained = [name for name in _EXIT_SCHEDULES
                 if any(m.startswith(name + " ") or ("needs %s," % name) in m for m in report.problems)]
    problems = [m for m in problems if not any(m.startswith("'%s' must be a list of (minutes, %%) pairs" % name)
                                               for name in explained)]
    for msg in report.problems:
        if msg not in problems:
            problems.append(msg)
    return DefinitionReport(problems=problems, warnings=list(report.warnings))


def validate_strategy_params(params: dict[str, Any], signal_type: Optional[str] = None) -> list[str]:
    """Fatal problems of a definition (empty when it can be stored and generated).

    See :func:`definition_report`; ``params`` may carry ``signal_type``.
    """
    return definition_report(params, signal_type).problems


@dataclass
class PreparedDefinition:
    """A definition checked and generated the way every entry point stores it."""

    strategy_id: str
    #: Canonical entry-model key (the given value when it is unknown).
    signal_type: str
    #: Canonical parameters, as stored (no ``signal_type`` key).
    params: dict[str, Any]
    problems: list[str]
    warnings: list[str]
    #: Generated Starlark (None when there are problems).
    code: Optional[str] = None
    #: Whether a problem is about the strategy ID (else the definition).
    id_problem: Optional[str] = None


def prepare_definition(
    strategy_id: Any,
    signal_type: Optional[str],
    parameters: dict[str, Any],
    *,
    structure: Optional[str] = None,
    check_id: bool = True,
) -> PreparedDefinition:
    """Check a definition and generate its Starlark (create, update, import, validate-definition).

    * The strategy ID must match :data:`backend.models.STRATEGY_ID_PATTERN`
      (``check_id=False`` only for the stored ID of an existing row).
    * Parameters are canonicalised (:func:`canonicalise_params`) and checked
      with :func:`definition_report`; ``structure`` overrides STRUCTURE.
    * Without problems the Starlark is generated; nothing is stored here.
    """
    from .signals.entrymodels import canonical_structure, resolve_model_key

    sid = strategy_id if isinstance(strategy_id, str) else ""
    id_problem = strategy_id_problem(strategy_id) if check_id else None
    raw_signal = signal_type if signal_type not in (None, "") else "time"
    model_key = resolve_model_key(raw_signal) or str(raw_signal)
    params = canonicalise_params(parameters)
    for key in _META_KEYS:
        params.pop(key, None)
    if structure:
        params["STRUCTURE"] = canonical_structure(structure) or structure
    report = definition_report(params, model_key)
    problems = ([id_problem] if id_problem else []) + list(report.problems)
    prepared = PreparedDefinition(
        strategy_id=sid, signal_type=model_key, params=params, problems=problems,
        warnings=list(report.warnings), id_problem=id_problem,
    )
    if problems:
        return prepared
    try:
        prepared.code = generate_strategy_code(strategy_id=sid, params={**params, "signal_type": model_key})
    except Exception as exc:  # validation and generation share one analysis; belt and braces
        prepared.problems.append(f"Could not generate Starlark: {exc}")
    return prepared


def _definition_422(prepared: PreparedDefinition) -> HTTPException:
    """422 with FastAPI-style ``detail`` items for a rejected definition."""
    detail = []
    for msg in prepared.problems:
        loc = ["body", "strategy_id"] if msg == prepared.id_problem else ["body", "parameters"]
        detail.append({"loc": loc, "msg": msg, "type": "value_error"})
    return HTTPException(status_code=422, detail=detail)


def _client_factory():
    """Return the current API client for optimizer sweeps."""
    client = getattr(app.state, "api_client", None)
    if not client or not getattr(app.state, "logged_in", False):
        return None
    return client


optimizer_manager = OptimizerManager(api_client_factory=_client_factory)
#: The app's market data (status, the in-app refresh, the startup check).
market_data_service = MarketDataService()


def _regenerated_code(row: dict[str, Any]) -> str:
    """A saved strategy's Starlark generated again from its stored definition (after a market data refresh)."""
    params = _decode_json(row.get("signal_config_json"))
    prepared = prepare_definition(row["strategy_id"], row["signal_type"], params if isinstance(params, dict) else {},
                                  check_id=False)
    if prepared.problems or not prepared.code:
        raise ValueError("; ".join(prepared.problems) or "no code generated")
    return prepared.code


# ============================================================================
# Application Lifespan
# ============================================================================


#: Loggers of this application whose records belong in the server log.
_APP_LOGGERS = ("backend", "packages")


def _configure_app_logging(level: str) -> None:
    """Send the ``backend.*`` and ``packages.*`` (platform client) log records to the server log.

    uvicorn configures only its own ``uvicorn.*`` loggers. Without a handler
    here, INFO records of the app (sweep summaries) were dropped and WARNINGs
    (platform retries, capacity refusals, failed abandons) reached stderr only
    through logging's last-resort handler, without level or logger name. One
    stderr handler (where uvicorn writes its own lines) is attached at
    ``LOG_LEVEL``, once. When the root logger already has handlers (``uvicorn
    --log-config``, pytest) nothing is added and records propagate there.
    """
    if logging.getLogger().handlers:
        return
    try:
        from uvicorn.logging import DefaultFormatter

        formatter: logging.Formatter = DefaultFormatter(
            "%(levelprefix)s %(name)s: %(message)s", use_colors=sys.stderr.isatty())
    except Exception:  # uvicorn missing or changed: a plain format does the job
        formatter = logging.Formatter("%(levelname)s: %(name)s: %(message)s")
    for name in _APP_LOGGERS:
        app_logger = logging.getLogger(name)
        if any(getattr(h, "_backtester_console", False) for h in app_logger.handlers):
            continue
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(formatter)
        handler._backtester_console = True  # type: ignore[attr-defined]
        app_logger.addHandler(handler)
        app_logger.setLevel(str(level).upper())


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager."""
    # Startup
    _configure_app_logging(settings.log_level)
    print("Starting 0DTE SPX Backtester...")
    db.initialize()
    # Batches a previous process left queued/running/paused have no task any
    # more: close them with an explanation instead of showing them as active.
    # Batches another live server process runs (fresh heartbeat) are left
    # alone; the watch closes them later if that process stops.
    recovered = optimizer_manager.recover_orphans()
    if recovered:
        print(f"Closed {len(recovered)} sweep(s) interrupted by the previous shutdown: {recovered}")
    # Restart-recovery delay: batches of a process that was hard-killed just
    # now (crash, or a uvicorn --reload restart on Windows) still carry a
    # fresh heartbeat. They cannot be told apart from a live second server,
    # so the orphan watch closes them once the heartbeat is stale, at most
    # RECOVERY_WINDOW_SECONDS (~120 s) after the kill. Cancel works meanwhile.
    pending = optimizer_manager.pending_foreign_batches()
    if pending:
        waits = ", ".join(f"#{batch_id} (~{int(left + optimizer_manager.ORPHAN_CHECK_SECONDS)} s)"
                          for batch_id, left in pending)
        print(f"{len(pending)} sweep(s) are still marked active by another server process: {waits}. "
              "If that process was stopped, they are closed as interrupted within that time; "
              "cancel them to close them now.")
    optimizer_manager.start_orphan_watch()

    # Market data: the refreshed bundle lives in MARKET_DATA_DIR (the shipped files are
    # read-only). One background check per start; it never delays startup.
    md_settings = get_settings()
    market_data_service.configure(
        runtime_dir=md_settings.market_data_path, source_dir=md_settings.market_data_source_dir,
        auto_refresh=md_settings.market_data_auto_refresh, mock=settings.use_mock,
        active_sweeps=lambda: list(optimizer_manager.active_sweeps), get_db=lambda: db,
        regenerate=_regenerated_code)
    market_data_service.startup_task()
    
    # Attempt to restore API session
    app.state.logged_in = False
    if settings.use_mock:
        from packages.zerodtespx_api.dtespx_client.mock import MockDteSpxClient
        app.state.api_client = MockDteSpxClient()
        # Mock mode: treat any prior login as valid so the app works offline.
        app.state.logged_in = True
        print("Using mock API client (USE_MOCK=true)")
    else:
        try:
            # Same factory as /api/auth/login so API_BASE_URL, API_TIMEOUT,
            # API_MAX_RETRIES and API_CONCURRENCY apply to restored sessions too.
            client = _get_api_client()

            if await client.restore_session():
                print("Restored API session from stored credentials")
                app.state.api_client = client
                app.state.logged_in = True
            else:
                print("No stored credentials found. Please login manually.")
                await client.close()
                app.state.api_client = None
        except Exception as e:
            print(f"Failed to restore session: {e}")
            app.state.api_client = None
    
    yield
    
    # Shutdown
    print("Shutting down...")
    await market_data_service.shutdown()
    # Close running sweeps cleanly (abandon in-flight previews, record why).
    await optimizer_manager.shutdown()
    await optimizer_manager.stop_background_tasks()
    if hasattr(app.state, "api_client") and app.state.api_client:
        await app.state.api_client.close()
    db.close()


# ============================================================================
# FastAPI App
# ============================================================================

app = FastAPI(
    title="0DTE SPX Sweep & WhisperTrades Filter Backtester",
    version="1.0.0",
    lifespan=lifespan,
)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

#: Mount prefix (BASE_PATH): "" serves at the origin root, "/backtester" under a prefix.
_BASE_PATH = settings.base_path
app.root_path = _BASE_PATH

# Static files: published under the prefix, and at the bare path as well so an
# already-cached page keeps loading during a rollout.
frontend_path = Path(__file__).parent.parent / "frontend"
app.mount(f"{_BASE_PATH}/static", StaticFiles(directory=str(frontend_path)), name="static")
app.mount("/static", StaticFiles(directory=str(frontend_path)), name="static_bare")


# ============================================================================
# WebSocket Connection Manager
# ============================================================================


class ConnectionManager:
    """WebSocket clients of ``/ws``; sweep events are pushed to all of them."""

    def __init__(self):
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast(self, message: dict):
        for connection in list(self.active_connections):
            try:
                await connection.send_json(message)
            except Exception:
                self.disconnect(connection)


manager = ConnectionManager()
#: Broadcast tasks in flight (held so they are not garbage-collected).
_broadcast_tasks: set[asyncio.Task] = set()


def _broadcast_sweep_event(event: dict[str, Any]) -> None:
    """Optimizer listener: push sweep status/progress events to /ws clients."""
    if not manager.active_connections:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(manager.broadcast(event))
    _broadcast_tasks.add(task)
    task.add_done_callback(_broadcast_tasks.discard)


optimizer_manager.add_listener(_broadcast_sweep_event)


# ============================================================================
# Root & Static Files
# ============================================================================


@app.get("/")
async def root():
    """Serve index.html at the origin root."""
    return _index_response()


def _index_html() -> str:
    """The raw ``frontend/index.html`` (its ``{{ base_href }}`` marker intact)."""
    return (frontend_path / "index.html").read_text(encoding="utf-8")


def _index_response() -> Response:
    """The document root response, with the page's <base> already resolved."""
    html = _index_html().replace("{{ base_href }}", settings.base_or_root)
    return HTMLResponse(html)


# ============================================================================
# Health & System
# ============================================================================


#: Seconds a platform reachability probe result is reused.
_HEALTH_TTL_SECONDS = 15.0
#: Timeout for the unauthenticated platform /health probe.
_HEALTH_PROBE_TIMEOUT = 3.0
_platform_health: dict[str, Any] = {"checked_at": None, "reachable": None}


async def _platform_reachable() -> Optional[bool]:
    """Probe the platform's public ``GET /health`` (no login needed), cached.

    Returns None in mock mode, where the platform is not used at all.
    """
    if settings.use_mock:
        return None
    now = time.monotonic()
    checked_at = _platform_health["checked_at"]
    if checked_at is not None and now - checked_at < _HEALTH_TTL_SECONDS:
        return _platform_health["reachable"]
    try:
        from packages.zerodtespx_api.dtespx_client import DteSpxClient

        async with DteSpxClient(
            base_url=settings.api_base_url,
            timeout=_HEALTH_PROBE_TIMEOUT,
            max_retries=0,
            concurrency=1,
        ) as probe:
            await probe.health()
        reachable = True
    except Exception:
        reachable = False
    _platform_health.update(checked_at=time.monotonic(), reachable=reachable)
    return reachable


@app.get("/api/health", response_model=HealthResponse)
async def health():
    """Server health, platform reachability and login state.

    ``api_reachable`` comes from an unauthenticated probe of the platform, so it
    is meaningful before login; ``authenticated`` reports the session.
    """
    return HealthResponse(
        status="ok",
        version="1.0.0",
        api_reachable=await _platform_reachable(),
        authenticated=bool(getattr(app.state, "logged_in", False) and getattr(app.state, "api_client", None)),
        mode="mock" if settings.use_mock else "live",
    )


@app.get("/api/metrics", response_model=MetricsCatalogResponse, response_model_exclude_none=True)
async def list_metrics():
    """Metric catalog: key, label, unit, optimisation direction, objective flag
    and, for some metrics, a plain-text ``description``."""
    return {"metrics": METRIC_DEFINITIONS}


@app.get("/api/settings/defaults")
async def settings_defaults():
    """Server-side defaults for the sweep form (from .env / settings)."""
    return {
        "default_concurrency": settings.default_concurrency,
        "default_budget_pct": settings.default_budget_pct,
        "mode": "mock" if settings.use_mock else "live",
    }


@app.get("/api/system/status", response_model=SystemStatus)
async def system_status():
    """Get system status."""
    api_authenticated = hasattr(app.state, "api_client") and app.state.api_client is not None

    # A paused sweep still holds the sweep queue, so it counts as active.
    active_sweeps = db.count_sweep_batches(("running", "paused"))
    queued_sweeps = db.count_sweep_batches(("queued",))
    client = getattr(app.state, "api_client", None)
    retries = getattr(client, "retry_stats", None) if client is not None else None

    return SystemStatus(
        database_connected=True,
        api_authenticated=api_authenticated,
        active_sweeps=active_sweeps,
        queued_sweeps=queued_sweeps,
        **optimizer_manager.platform_stats(),
        api_retries=retries if isinstance(retries, dict) else None,
    )


@app.get("/api/market-data", response_model=MarketDataStatus)
async def market_data_status():
    """The market data the generator embeds: coverage, how far behind it is, and the refresh state.

    ``days_behind`` counts the market days after ``coverage.last_close`` up to
    and including ``latest_completed_day`` (US Eastern; a market day counts as
    completed from 18:00 ET). ``refresh.state`` is ``idle`` (no refresh yet),
    ``running`` (with ``stage``), or the outcome of the last refresh:
    ``succeeded``, ``partial`` (stopped at the first market day a source
    lacks: ``stopped_at`` / ``stopped_because``) or ``failed`` (``error``; the
    previous data is kept).
    """
    return market_data_service.status()


@app.post("/api/market-data/refresh", response_model=MarketDataStatus, status_code=202)
async def refresh_market_data():
    """Start a market data refresh in the background (also in mock mode: it never touches the platform).

    Always 202 with the status. ``started`` is true when this request started
    the refresh, false when one was already running (one refresh at a time;
    the body is then that refresh's status). Poll ``GET /api/market-data``
    while ``refresh.state`` is ``running``.
    """
    started, status = market_data_service.start("manual")
    return {**status, "started": started}


# ============================================================================
# Authentication
# ============================================================================


def _get_api_client():
    """Create an API client (mock or real) based on settings."""
    if settings.use_mock:
        from packages.zerodtespx_api.dtespx_client.mock import MockDteSpxClient
        return MockDteSpxClient()

    from packages.zerodtespx_api.dtespx_client import DteSpxClient, FernetCredentialStore

    store = FernetCredentialStore(key_file=settings.secret_key_file)
    return DteSpxClient(
        base_url=settings.api_base_url,
        timeout=settings.api_timeout,
        max_retries=settings.api_max_retries,
        concurrency=settings.api_concurrency,
        credential_store=store,
    )


# NOTE: lifespan also creates the initial client; keep both paths in sync
# with the mock/real selection above.


@app.post("/api/auth/login", response_model=AuthResponse)
async def login(request: AuthRequest):
    """Login to 0dtespx.com API."""
    try:
        client = _get_api_client()

        if hasattr(client, "login_and_store"):
            await client.login_and_store(request.email, request.password, persist=True)
        else:
            # Mock client only needs authenticate()
            await client.authenticate(request.email, request.password)

        app.state.api_client = client
        app.state.logged_in = True

        return AuthResponse(success=True, email=request.email)

    except Exception as e:
        raise HTTPException(status_code=401, detail=str(e))


@app.post("/api/auth/logout")
async def logout():
    """Logout and clear credentials."""
    app.state.logged_in = False
    if hasattr(app.state, "api_client") and app.state.api_client:
        try:
            await app.state.api_client.logout()
        except AttributeError:
            pass  # mock client has no logout
        app.state.api_client = None
    
    return {"success": True}


@app.get("/api/auth/user")
async def get_user():
    """Get current user information.

    Tracks session state explicitly so logout fully clears it,
    and in mock mode requires a real login before returning a user.
    """
    if not getattr(app.state, "logged_in", False):
        raise HTTPException(status_code=401, detail="Not authenticated")

    if not hasattr(app.state, "api_client") or not app.state.api_client:
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        user = await app.state.api_client.get_user()
        return {"email": user.email, "usage_percent": user.usage_percent}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ============================================================================
# Strategies
# ============================================================================


@app.post("/api/strategies/validate", response_model=ValidateResponse)
async def validate_strategy(request: ValidateRequest):
    """Validate Starlark strategy source code."""
    if not hasattr(app.state, "api_client") or not app.state.api_client:
        raise HTTPException(status_code=401, detail="Not authenticated")
    
    try:
        result = await app.state.api_client.validate_strategy(request.source)
        valid, errors, warnings = _platform_validation(result)
        return ValidateResponse(valid=valid, errors=errors, warnings=warnings)
    except HTTPException:
        raise
    except Exception as e:
        # invalid_source / invalid_body carry the platform's first-problem text.
        message = str(e)
        code = 400 if ("invalid_source" in message or "invalid_body" in message) else 500
        raise HTTPException(status_code=code, detail=message)


def _platform_validation(result: Any) -> tuple[bool, list[str], list[str]]:
    """``(valid, errors, warnings)`` of a platform/mock validation answer.

    Upstream returns either a ValidationResult model or a raw dict like
    ``{"ok": true, "source_hash": ...}`` / ``{"error": ..., "message": ...}``.
    """
    if isinstance(result, dict):
        valid = bool(result.get("ok", result.get("valid", False)))
        errors: list[str] = []
        warnings: list[str] = []
        msg = result.get("message") or result.get("error")
        if msg and not valid:
            errors = [str(msg)]
        warn = result.get("warning")
        if warn:
            warnings = [str(warn)]
        return valid, errors, warnings
    valid = bool(getattr(result, "valid", False))
    errors = [str(e) for e in (getattr(result, "errors", None) or []) if e]
    if not valid and not errors:
        # The platform's human-readable text is in ``message``; ``error`` is its code.
        msg = getattr(result, "message", None) or getattr(result, "error", None)
        errors = [str(msg)] if msg else []
    warnings = [str(w) for w in (getattr(result, "warnings", None) or []) if w]
    warning = getattr(result, "warning", None)
    if warning and str(warning) not in warnings:
        warnings.append(str(warning))
    return valid, errors, warnings


def _client_data_source() -> Optional[str]:
    """``"mock"`` / ``"live"`` for the logged-in client (None when not logged in)."""
    client = getattr(app.state, "api_client", None)
    if client is None:
        return None
    return "mock" if _is_mock_client(client) else "live"


@app.post("/api/strategies/validate-definition", response_model=DefinitionValidationResponse)
async def validate_strategy_definition(request: DefinitionValidationRequest):
    """Check a strategy definition, generate its Starlark and validate that source.

    The definition is checked exactly as saving checks it (strategy ID, catalog
    ranges, ``param_catalog.validate_definition``); problems are returned as
    ``errors`` without calling the platform. Definition ``warnings`` (settings
    that have no effect) never make it invalid. The platform judges the
    emitted Starlark, so the builder must send the definition, not a stub.
    ``data_source`` says whether the platform or the offline mock validated it.
    """
    if not hasattr(app.state, "api_client") or not app.state.api_client:
        raise HTTPException(status_code=401, detail="Not authenticated")

    data_source = _client_data_source()
    prepared = prepare_definition(
        request.strategy_id, request.signal_type, request.parameters, structure=request.structure
    )
    if prepared.problems:
        return DefinitionValidationResponse(
            valid=False, errors=prepared.problems, warnings=prepared.warnings, data_source=data_source
        )
    code = prepared.code
    code_bytes = len(code.encode("utf-8"))

    try:
        result = await app.state.api_client.validate_strategy(code)
    except HTTPException:
        raise
    except Exception as exc:
        return DefinitionValidationResponse(
            valid=False, errors=[str(exc)], warnings=prepared.warnings, starlark_code=code,
            code_bytes=code_bytes, data_source=data_source,
        )

    valid, errors, platform_warnings = _platform_validation(result)
    return DefinitionValidationResponse(
        valid=valid,
        errors=errors,
        warnings=prepared.warnings + [w for w in platform_warnings if w not in prepared.warnings],
        starlark_code=code,
        code_bytes=code_bytes,
        data_source=data_source,
    )


def _pydantic_messages(exc: ValidationError) -> list[str]:
    """Readable ``field: message`` lines of a pydantic validation error."""
    out = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ()) if part != "__root__")
        msg = str(err.get("msg", "invalid value"))
        if msg.startswith("Value error, "):
            msg = msg[len("Value error, "):]
        line = f"{loc}: {msg}" if loc else msg
        if line not in out:
            out.append(line)
    return out


def _entry_label(index: int, strategy_id: Any, name: Any) -> str:
    sid = strategy_id if isinstance(strategy_id, str) and strategy_id else None
    label = name if isinstance(name, str) and name else None
    if sid and label:
        return f"{sid} ({label})"
    return sid or label or f"entry {index + 1}"


@app.post("/api/strategies/import", response_model=StrategyImportResponse)
async def import_strategies(request: StrategyImportRequest):
    """Import strategies (upsert by ``strategy_id``), reporting every entry.

    Each entry is parsed and checked on its own exactly like a create
    (strategy ID pattern, catalog ranges, ``param_catalog.validate_definition``)
    and its Starlark is generated before anything is stored. Valid entries
    are then stored in one transaction, so an entry is either stored complete
    (definition, provenance and code) or not at all; with ``atomic=true``
    nothing is stored unless every entry is valid. ``results`` has one item
    per entry (ok, created/updated, errors, warnings); ``errors`` one readable
    line per rejected entry. A schema 2.0 file's ``excluded`` list is counted,
    never imported.
    """
    results: list[StrategyImportResult] = []
    staged: list[tuple[StrategyImportResult, dict[str, Any]]] = []
    first_index: dict[str, int] = {}

    for index, raw in enumerate(request.strategies):
        raw_id = raw.get("strategy_id", raw.get("id")) if isinstance(raw, dict) else None
        raw_name = raw.get("name") if isinstance(raw, dict) else None
        result = StrategyImportResult(
            index=index,
            strategy_id=raw_id if isinstance(raw_id, str) else None,
            name=raw_name if isinstance(raw_name, str) else None,
            ok=False,
        )
        results.append(result)
        if not isinstance(raw, dict):
            result.errors = ["Each strategy must be a JSON object."]
            continue
        try:
            cfg = StrategyConfig.model_validate(raw)
        except ValidationError as exc:
            result.errors = _pydantic_messages(exc)
            continue
        try:
            prepared = prepare_definition(cfg.strategy_id, cfg.signal_type, cfg.parameters)
        except Exception as exc:  # never let one odd entry fail the whole import
            logger.exception("Import: could not check strategy %r", cfg.strategy_id)
            result.errors = [f"Could not check this definition: {type(exc).__name__}: {exc}"]
            continue
        result.warnings = list(prepared.warnings)
        if prepared.problems:
            result.errors = list(prepared.problems)
            continue
        if cfg.strategy_id in first_index:
            result.warnings.append(
                f"Repeats the strategy_id of entry {first_index[cfg.strategy_id] + 1}; "
                "this later entry is the one stored."
            )
        first_index.setdefault(cfg.strategy_id, index)
        staged.append((result, {
            "strategy_id": cfg.strategy_id,
            "name": cfg.name,
            "signal_type": prepared.signal_type,
            "signal_config": prepared.params,
            "starlark_code": prepared.code,
            "source": cfg.source,
            "unsupported": cfg.unsupported,
            "notes": cfg.notes,
        }))

    rejected = sum(1 for r in results if r.errors)
    if staged and request.atomic and rejected:
        for result, _row in staged:
            result.errors = [
                f"Not stored: the import is atomic and {rejected} other entr{'y' if rejected == 1 else 'ies'} "
                "failed validation."
            ]
        staged = []
    if staged:
        try:
            saved = db.save_strategies([row for _result, row in staged])
        except Exception as exc:
            logger.exception("Import: storing %d strategies failed", len(staged))
            for result, _row in staged:
                result.errors = [f"Not stored: the database write failed ({type(exc).__name__}: {exc})."]
        else:
            for (result, _row), (strategy_uuid, created) in zip(staged, saved):
                result.ok = True
                result.id = strategy_uuid
                result.action = "created" if created else "updated"

    stored = [r for r in results if r.ok]
    excluded = len(request.excluded) if isinstance(request.excluded, list) else 0
    return StrategyImportResponse(
        imported=len(stored),
        created=sum(1 for r in stored if r.action == "created"),
        updated=sum(1 for r in stored if r.action == "updated"),
        failed=len(results) - len(stored),
        excluded=excluded,
        schema_version=request.schema_version,
        errors=[f"{_entry_label(r.index, r.strategy_id, r.name)}: " + "; ".join(r.errors)
                for r in results if not r.ok],
        results=results,
    )


def _strategy_out(row: dict[str, Any], model=StrategyWithCode, **extra: Any):
    """API shape of a stored strategy row (provenance decoded from JSON)."""
    params = _decode_json(row.get("signal_config_json"))
    unsupported = _decode_json(row.get("unsupported_json"))
    if unsupported is not None and not isinstance(unsupported, list):
        unsupported = [str(unsupported)]
    source = _decode_json(row.get("source_json"))
    if source is not None and not isinstance(source, (dict, str)):
        source = json.dumps(source)
    return model(
        id=row["id"],
        name=row["name"],
        strategy_id=row["strategy_id"],
        signal_type=row["signal_type"],
        parameters=params if isinstance(params, dict) else {},
        starlark_code=row["starlark_code"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        source=source,
        unsupported=unsupported,
        notes=row.get("notes"),
        **extra,
    )


@app.post("/api/strategies", response_model=StrategySaved, status_code=201)
async def create_strategy(request: StrategyConfig):
    """Create one strategy (the builder's Save for a new strategy).

    * 422 (FastAPI ``detail`` list of ``{loc, msg}``) for a strategy ID that
      breaks the pattern or a definition that fails the same check as import
      (catalog ranges, ``param_catalog.validate_definition``).
    * 409 when the strategy ID (ignoring case) already exists: edit that
      strategy instead (PUT), or import to overwrite it deliberately.
    * 201 with the stored strategy and its definition ``warnings``.
    """
    clash = db.find_strategy_by_strategy_id(request.strategy_id, case_insensitive=True)
    if clash:
        raise HTTPException(
            status_code=409,
            detail=(f"A strategy with ID '{clash['strategy_id']}' already exists ('{clash['name']}'). "
                    "Choose a different Strategy ID, or edit that strategy."),
        )
    prepared = prepare_definition(request.strategy_id, request.signal_type, request.parameters)
    if prepared.problems:
        raise _definition_422(prepared)
    strategy_uuid = db.save_strategy(
        strategy_id=request.strategy_id,
        name=request.name,
        signal_type=prepared.signal_type,
        signal_config=prepared.params,
        starlark_code=prepared.code,
        source=request.source,
        unsupported=request.unsupported,
        notes=request.notes,
    )
    return _strategy_out(db.get_strategy(strategy_uuid), StrategySaved, warnings=prepared.warnings)


@app.get("/api/strategies", response_model=list[StrategyWithCode])
async def list_strategies():
    """List all saved strategies (with ``source`` / ``unsupported`` / ``notes``)."""
    return [_strategy_out(s) for s in db.list_strategies()]


@app.get("/api/strategies/{strategy_uuid}", response_model=StrategyWithCode)
async def get_strategy(strategy_uuid: str):
    """Get a specific strategy."""
    strategy = db.get_strategy(strategy_uuid)

    if not strategy:
        raise HTTPException(status_code=404, detail="Strategy not found")

    return _strategy_out(strategy)


@app.put("/api/strategies/{strategy_uuid}", response_model=StrategySaved)
async def update_strategy(strategy_uuid: str, request: StrategyUpdate):
    """Update a saved strategy's name and definition (regenerates its Starlark).

    ``strategy_id`` and ``signal_type`` are fixed once saved (sweep history
    and cached runs reference them): sending different values is a 422. The
    definition is checked like a create (422 with ``{loc, msg}`` items).
    ``source`` / ``unsupported`` / ``notes`` change only when sent.
    """
    from .signals.entrymodels import resolve_model_key

    strategy = db.get_strategy(strategy_uuid)
    if not strategy:
        raise HTTPException(status_code=404, detail="Strategy not found")

    fixed = []
    if request.strategy_id is not None and request.strategy_id != strategy["strategy_id"]:
        fixed.append({"loc": ["body", "strategy_id"], "type": "value_error", "msg": (
            f"strategy_id is fixed once saved (this strategy is '{strategy['strategy_id']}'); "
            "create a new strategy to use another ID.")})
    stored_model = resolve_model_key(strategy["signal_type"]) or strategy["signal_type"]
    if request.signal_type is not None and (resolve_model_key(request.signal_type) or request.signal_type) != stored_model:
        fixed.append({"loc": ["body", "signal_type"], "type": "value_error", "msg": (
            f"The entry model is fixed once saved (this strategy uses '{strategy['signal_type']}'); "
            "create a new strategy to use another entry model.")})
    if fixed:
        raise HTTPException(status_code=422, detail=fixed)

    # The stored ID is not re-checked: rows saved before the ID rule existed
    # stay editable (the generator writes a sanitised ID into the header).
    prepared = prepare_definition(strategy["strategy_id"], strategy["signal_type"], request.parameters,
                                  check_id=False)
    if prepared.problems:
        raise _definition_422(prepared)

    metadata = {key: getattr(request, key) for key in ("source", "unsupported", "notes")
                if key in request.model_fields_set}
    db.update_strategy(
        strategy_uuid=strategy_uuid,
        name=request.name,
        signal_config=prepared.params,
        starlark_code=prepared.code,
        **metadata,
    )
    return _strategy_out(db.get_strategy(strategy_uuid), StrategySaved, warnings=prepared.warnings)


@app.delete("/api/strategies/all")
async def delete_all_strategies():
    """Delete every saved strategy."""
    deleted = db.delete_all_strategies()
    return {"success": True, "deleted": deleted}


@app.delete("/api/strategies/{strategy_uuid}")
async def delete_strategy(strategy_uuid: str):
    """Delete a strategy."""
    deleted = db.delete_strategy(strategy_uuid)
    
    if not deleted:
        raise HTTPException(status_code=404, detail="Strategy not found")
    
    return {"success": True}


# ============================================================================
# Parameter Catalog
# ============================================================================


@app.get("/api/params/catalog")
async def get_param_catalog():
    """Get parameter catalog with WhisperTrades classification and entry/exit grouping."""
    from .param_catalog import (
        ALL_PARAMS,
        get_catalog_for_builder,
    )

    builder = get_catalog_for_builder()

    # Derive the categories from the definitions themselves so this list can
    # never drift from the category stamped on every parameter (e.g. the long
    # call width pair was previously served as Custom while its definition
    # declared whispertrades).
    defs = builder["definitions"] or ALL_PARAMS
    whispertrades = [n for n, d in defs.items() if d.get("category") == "whispertrades"]
    non_whispertrades = [n for n, d in defs.items() if d.get("category") != "whispertrades"]

    return {
        "whispertrades": whispertrades,
        "non_whispertrades": non_whispertrades,
        "definitions": ALL_PARAMS,
        "groups": builder["groups"],
        "builder_definitions": builder["definitions"],
        "section_order": builder.get("section_order", {}),
    }


@app.get("/api/signals")
async def get_signals():
    """List entry models (signal types) and option structures for the strategy builder.

    Every model runs 0DTE SPX only. Per model (additive fields, see
    :class:`backend.signals.entrymodels.EntryModel`): ``available`` (False:
    the platform has no data for it; listed so old rows explain themselves,
    but validation and generation refuse it), ``needs_gate`` (the model is
    defined by its filters and refused when none is active), ``params`` (the
    parameters only this model reads) and, when the model declares them,
    ``gate_params`` / ``gate_defaults`` (its own filter settings and the
    defaults forming its default gate) or ``materialised``. Per structure:
    ``bias`` (bullish/bearish/neutral), ``effect`` (credit/debit), ``family``
    and ``description``.
    """
    from .signals.entrymodels import ENTRY_MODELS, STRUCTURES, VALID_MODEL_STRUCTURES, Structure

    def structure_entry(s: Structure) -> dict[str, Any]:
        spec = STRUCTURES.get(s.value)
        entry: dict[str, Any] = {"value": s.value, "label": s.name.replace("_", " ").title()}
        if spec is not None:
            entry.update(bias=spec.bias, effect=spec.effect, family=spec.family,
                         description=spec.description, name=spec.label)
        return entry

    def model_entry(key: str, model: Any) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "key": key,
            "label": model.label,
            "description": model.description,
            "defaults": model.defaults,
            "available": bool(getattr(model, "available", True)),
            "needs_gate": bool(getattr(model, "needs_gate", False)),
        }
        for name in ("params", "gate_params", "gate_defaults", "materialised"):
            if hasattr(model, name):
                entry[name] = list(getattr(model, name) or ())
        return entry

    return {
        "entry_models": [model_entry(key, model) for key, model in ENTRY_MODELS.items()],
        "structures": [structure_entry(s) for s in Structure],
        "model_structures": {k: list(v) for k, v in VALID_MODEL_STRUCTURES.items()},
    }


# ============================================================================
# Sweeps
# ============================================================================


def _sweep_spec(request: SweepRequest) -> tuple[SweepSpec, float, int]:
    """The resolved spec of a sweep request, with the budget_pct and concurrency used.

    Omitted knobs take the configured defaults; the stored batch records the
    values actually used. A grid sweep without budget_pct runs the full grid
    (100 %); DEFAULT_BUDGET_PCT applies to the sampling modes (optuna,
    genetic, pareto) only, and only when they give no n_trials. Shared by
    ``POST /api/sweeps`` and ``POST /api/sweeps/plan`` so both plan the same.
    """
    concurrency = request.concurrency or settings.default_concurrency
    if request.budget_pct is not None:
        budget_pct = request.budget_pct
    elif request.sweep_mode == "grid":
        budget_pct = 100.0
    else:
        budget_pct = settings.default_budget_pct
    spec = SweepSpec(
        strategy_ids=request.strategy_ids,
        sweep_mode=request.sweep_mode,
        objectives=[o.model_dump() for o in request.objectives or []],
        grid_params=request.grid_params or {},
        budget_pct=budget_pct,
        overwrite_existing=request.overwrite_existing,
        concurrency=concurrency,
        optuna_params=request.optuna_params.model_dump(exclude_none=True) if request.optuna_params else {},
        genetic_params=request.genetic_params.model_dump(exclude_none=True) if request.genetic_params else {},
    ).resolved()
    return spec, budget_pct, concurrency


def _plan_or_422(spec: SweepSpec):
    """Validate and plan a sweep; 422 with the ``{loc, msg}`` problem list."""
    try:
        return optimizer_manager.plan_sweep(spec)
    except SweepValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.detail()) from exc


#: Cache totals of the plan preview that POST /api/sweeps also returns.
_LAUNCH_CACHE_KEYS = (
    "cached_total", "new_total", "cached_min_total", "cached_max_total", "new_min_total", "new_max_total",
)
#: Backtest-window keys of the plan preview that POST /api/sweeps also returns
#: (see SweepPlanResponse): the newest window seen and the stale-cache warning.
_LAUNCH_WINDOW_KEYS = ("latest_window", "stale_cache", "window_warning")


@app.post("/api/sweeps")
async def create_sweep(request: SweepRequest):
    """Validate, plan and queue a parameter sweep.

    * 401 when not logged in to the platform (nothing is queued, no failed rows).
    * 422 with a list of ``{loc, msg}`` problems when the request cannot run:
      unknown strategies or parameters, swept values outside the catalog range,
      empty/inverted ranges, a strategy defining none of the swept parameters,
      or a trial budget above the 5000-candidate cap.
    * Every listed strategy gets its own search over the swept parameters it
      defines; the response lists the per-strategy plan.
    * Additive cache totals, as ``POST /api/sweeps/plan`` computes them at
      launch: ``cached_total`` / ``new_total`` (null when not certain, e.g.
      adaptive modes) and the guaranteed bounds ``cached_min_total``,
      ``cached_max_total``, ``new_min_total``, ``new_max_total`` (all null if
      the preview itself failed; the sweep is queued regardless).
    * The preview's backtest-window keys: ``latest_window``, ``stale_cache``
      and ``window_warning`` (cached runs it reuses that end before the newest
      window seen; null when there are none).
    """
    client = _client_factory()
    if client is None:
        raise HTTPException(
            status_code=401,
            detail="Not logged in to the backtest platform. Log in before starting a sweep.",
        )

    spec, budget_pct, concurrency = _sweep_spec(request)
    plan = _plan_or_422(spec)
    try:
        preview: dict[str, Any] = await optimizer_manager.preview_sweep(plan, client_data_source(client))
    except Exception:  # informational only: never block a valid launch
        logger.exception("Could not compute the cache preview of a new sweep")
        preview = {}

    strategies = [s.summary() for s in plan.strategies]
    batch_id = db.create_sweep_batch(
        name=request.name,
        strategy_ids=request.strategy_ids,
        sweep_mode=request.sweep_mode,
        objective_metric=request.objective_metric,
        objective_direction=request.objective_direction,
        budget_pct=budget_pct,
        overwrite_existing=request.overwrite_existing,
        concurrency=concurrency,
        total_combinations=plan.total_budget,
        grid_params=request.grid_params,
        data_source="mock" if settings.use_mock else "live",
        objectives=plan.spec.objectives,
        request={**plan.spec.to_json(), "search_space": plan.search_space, "plan": strategies},
    )
    optimizer_manager.start_sweep(batch_id, plan.spec)
    return {
        "batch_id": batch_id,
        "status": "queued",
        "total": plan.total_budget,
        "search_space": plan.search_space,
        "strategies": strategies,
        **{key: preview.get(key) for key in _LAUNCH_CACHE_KEYS},
        **{key: preview.get(key) for key in _LAUNCH_WINDOW_KEYS},
    }


@app.post("/api/sweeps/plan", response_model=SweepPlanResponse)
async def plan_sweep_preview(request: SweepRequest):
    """Preview a sweep: what ``POST /api/sweeps`` with this body would evaluate.

    Same body, same validation and the same 422 bodies as ``POST
    /api/sweeps``, but nothing is queued, stored or sent to the platform.
    Per strategy it reports the search space (``combinations``), the trial
    budget (``planned``) and how many candidates the cache would serve
    (``cached``) versus backtest anew (``new``), using the sweep's own cache
    rule and candidate choice (see
    :meth:`backend.optimizers.manager.OptimizerManager.preview_sweep` and
    :class:`backend.models.SweepPlanResponse`). It does not need a platform
    login; the cache is checked for the data source the launch would use.
    """
    spec, _budget_pct, _concurrency = _sweep_spec(request)
    plan = _plan_or_422(spec)
    client = _client_factory()
    data_source = client_data_source(client) if client is not None else ("mock" if settings.use_mock else "live")
    preview = await optimizer_manager.preview_sweep(plan, data_source)
    if client is None:
        preview["warnings"].insert(0, "Not logged in to the backtest platform: log in before starting this sweep.")
    return preview


def _sweep_batch(b: dict[str, Any], window: Optional[dict[str, Any]] = None) -> SweepBatch:
    request = _decode_json(b.get("request_json"))
    return SweepBatch(
        id=b["id"],
        name=b["name"],
        strategy_ids=b["strategy_ids_json"],
        sweep_mode=b["sweep_mode"],
        objective_metric=b["objective_metric"],
        objective_direction=b["objective_direction"],
        budget_pct=b["budget_pct"],
        overwrite_existing=bool(b["overwrite_existing"]),
        concurrency=b["concurrency"],
        status=b["status"],
        total_combinations=b["total_combinations"],
        completed_count=b["completed_count"] or 0,
        skipped_count=b["skipped_count"] or 0,
        failed_count=b["failed_count"] or 0,
        created_at=b["created_at"],
        updated_at=b["updated_at"],
        started_at=b["started_at"],
        completed_at=b["completed_at"],
        error_message=b["error_message"],
        data_source=b.get("data_source"),
        objectives=optimizer_manager.batch_objectives(b),
        best_run_id=b.get("best_run_id"),
        best_score=b.get("best_score"),
        pareto_size=b.get("pareto_size"),
        optimizer_params=request if isinstance(request, dict) else None,
        window=SweepWindow(**window) if window else None,
        interrupt_reason=b.get("interrupt_reason"),
        interrupt_at=b.get("interrupt_at"),
    )


@app.get("/api/sweeps", response_model=list[SweepBatch])
async def list_sweeps(limit: int = Query(50, ge=1, le=10000)):
    """List sweep batches (each with its ``window`` aggregate, see GET /api/sweeps/{id})."""
    batches = db.list_sweep_batches(limit=limit)
    windows = db.batch_windows([b["id"] for b in batches])
    return [_sweep_batch(b, windows.get(b["id"])) for b in batches]


@app.get("/api/sweeps/{batch_id}", response_model=SweepBatch)
async def get_sweep(batch_id: int):
    """Get a specific sweep batch.

    ``window`` aggregates the backtest windows of the batch's completed
    member runs (cached ones included): earliest ``window_from``, latest
    ``window_to``, earliest end ``window_to_min``, ``windows_differ`` and the
    run counts with / without a recorded window.
    """
    batch = db.get_sweep_batch(batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Sweep batch not found")
    return _sweep_batch(batch, db.batch_windows([batch_id]).get(batch_id))


@app.post("/api/sweeps/{batch_id}/control")
async def control_sweep(batch_id: int, request: SweepControlRequest):
    """Pause, resume, cancel or restart a sweep.

    pause: running -> paused (no new candidate starts; one already on the
    platform finishes). resume: paused -> running. cancel: queued, running or
    paused -> cancelled (in-flight platform previews are abandoned). restart: a
    sweep interrupted by a server stop (``interrupt_reason`` set, i.e. the
    "stopped because the server shut down" ones) -> running again on the same
    batch, with its stored spec, seed and candidate order, so the candidates
    already backtested are served from cache (409 for any other status; 401
    when not logged in to the platform; 422 when its stored plan no longer
    validates). Any other transition is 409; an unknown batch 404.
    """
    try:
        status = await optimizer_manager.control_sweep(batch_id, request.action)
    except SweepControlError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return {"success": True, "status": status}


@app.delete("/api/sweeps/{batch_id}")
async def delete_sweep(batch_id: int):
    """Delete a sweep batch from the queue (and the runs only it used)."""
    batch = db.get_sweep_batch(batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Sweep batch not found")

    if batch["status"] in ACTIVE_STATUSES or optimizer_manager.is_active(batch_id):
        raise HTTPException(
            status_code=409,
            detail=f"Cannot delete a sweep while it is {batch['status']}. Cancel it first.",
        )

    deleted = db.delete_sweep_batch(batch_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Sweep batch not found")

    return {"success": True}


def _refresh_summaries(batch_ids: list[int]) -> None:
    for batch_id in batch_ids:
        try:
            optimizer_manager.refresh_summary(batch_id)
        except Exception:
            logger.exception("Could not refresh the summary of sweep %s", batch_id)


@app.delete("/api/runs/{run_id}")
async def delete_run(run_id: int):
    """Delete a single backtest run from results."""
    batches = db.get_run_batch_ids(run_id)
    deleted = db.delete_backtest_run(run_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Run not found")
    _refresh_summaries(batches)
    return {"success": True}


@app.delete("/api/runs")
async def delete_all_runs(batch_id: Optional[int] = Query(None)):
    """Delete runs from results. Optionally filter by batch_id."""
    if batch_id is not None:
        deleted = db.delete_runs_for_batch(batch_id)
        _refresh_summaries([batch_id])
    else:
        deleted = db.delete_all_runs()

    return {"success": True, "deleted": deleted}


def _active_seconds(batch: dict[str, Any], now: datetime) -> Optional[float]:
    """Seconds the batch has been running, excluding paused time."""
    started = batch.get("started_at")
    if not started:
        return None
    try:
        start = datetime.fromisoformat(started)
        end = datetime.fromisoformat(batch["completed_at"]) if batch.get("completed_at") else now
        elapsed = (end - start).total_seconds() - float(batch.get("paused_seconds") or 0.0)
        if batch.get("paused_at"):
            elapsed -= (now - datetime.fromisoformat(batch["paused_at"])).total_seconds()
    except (TypeError, ValueError):
        return None
    return max(0.0, elapsed)


@app.get("/api/sweeps/{batch_id}/progress", response_model=SweepProgress)
async def get_sweep_progress(batch_id: int):
    """Progress, platform request rate and ETA.

    Processed = completed + skipped (cache hits) + failed. The ETA is the
    remaining candidates at the observed backtest rate (completed + failed
    over active, non-paused time). Cache hits take no platform time, so they
    do not raise that rate: the ETA allows a backtest for every remaining
    candidate. It is null when the batch has finished or no backtest has
    ended yet.
    """
    batch = db.get_sweep_batch(batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Sweep batch not found")

    total = batch["total_combinations"] or 0
    completed = batch["completed_count"] or 0
    skipped = batch["skipped_count"] or 0
    failed = batch["failed_count"] or 0
    processed = completed + skipped + failed

    rps = 0.0
    eta_seconds = None
    active = _active_seconds(batch, datetime.now(timezone.utc))
    if active and active > 0:
        rps = (completed + failed) / active
        if batch["status"] in ("running", "paused") and rps > 0:
            eta_seconds = max(0, total - processed) / rps

    return SweepProgress(
        batch_id=batch_id,
        status=batch["status"],
        total=total,
        completed=completed,
        skipped=skipped,
        failed=failed,
        requests_per_second=rps,
        eta_seconds=eta_seconds,
    )


def _pareto_objectives(batch: dict[str, Any], text: Optional[str]) -> list[dict[str, str]]:
    """Objectives from ``?objectives=metric:dir,...`` or the batch's stored ones."""
    if text:
        try:
            objectives = pareto.parse_objectives(text)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    else:
        objectives = optimizer_manager.batch_objectives(batch)
        if not objectives:
            raise HTTPException(
                status_code=422,
                detail="This batch has no stored objectives; pass ?objectives=metric:maximize,metric:minimize.",
            )
    unknown = [o["metric"] for o in objectives if o["metric"] not in METRIC_DIRECTIONS]
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown metric(s) {', '.join(unknown)}; see GET /api/metrics for the keys.",
        )
    if len({o["metric"] for o in objectives}) != len(objectives) or len(objectives) > 4:
        raise HTTPException(status_code=422, detail="Give 1-4 distinct objective metrics.")
    return objectives


def _batch_pareto(batch_id: int, objectives_text: Optional[str]):
    batch = db.get_sweep_batch(batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Sweep batch not found")
    objectives = _pareto_objectives(batch, objectives_text)
    rows = db.get_batch_member_runs(batch_id, status="completed", light=True)
    return objectives, rows, pareto.analyse(rows, objectives)


@app.get("/api/sweeps/{batch_id}/pareto", response_model=ParetoResponse)
async def get_sweep_pareto(
    batch_id: int,
    objectives: Optional[str] = Query(
        None, description="metric:maximize|minimize pairs, comma separated (default: the batch's objectives)"
    ),
):
    """Pareto front of a batch's completed member runs (cached members included).

    Computed on read from batch membership, so it is never stale after an
    overwrite or a deleted run. Drawdowns are magnitudes (lower is better).
    """
    objectives_used, rows, analysis = _batch_pareto(batch_id, objectives)
    front = sorted(analysis.front, key=lambda i: (tuple(-x for x in analysis.points[i]), rows[i]["id"]))
    return ParetoResponse(
        batch_id=batch_id,
        objectives=objectives_used,
        front=[_run_summary(rows[i]) for i in front],
        ranks={str(rows[i]["id"]): rank for i, rank in analysis.ranks.items()},
        crowding={
            str(rows[i]["id"]): (None if math.isinf(distance) else distance)
            for i, distance in analysis.crowding.items()
        },
        excluded_count=len(analysis.excluded),
        total=len(rows),
    )


# ============================================================================
# Backtest Runs
# ============================================================================


_LEGACY_METRICS_WARNING = (
    "Metrics were stored by an older backtester version (before the metrics audit: "
    "drawdown, Sharpe/Sortino, CAGR and win-rate formulas differ). Re-run to refresh."
)
_RUN_STATUSES = ("completed", "failed")
_DATA_SOURCES = ("live", "mock")


def _run_fields(row: dict[str, Any]) -> dict[str, Any]:
    """Map a backtest_runs row onto RunSummary field names."""
    fields: dict[str, Any] = {name: row.get(name) for name in RunSummary.model_fields if name in row}
    fields["params"] = row.get("params_json")
    fields["seasonality_hourly"] = row.get("seasonality_hourly_json")
    fields["seasonality_weekday"] = row.get("seasonality_weekday_json")
    source = row.get("data_source")
    fields["data_source"] = source if source in _DATA_SOURCES else "unknown"
    warnings = _decode_json(row.get("warnings_json"))
    warnings = [str(w) for w in warnings] if isinstance(warnings, list) else []
    version = row.get("metrics_version")
    if row.get("status") == "completed" and (version is None or version < METRICS_VERSION):
        warnings.append(_LEGACY_METRICS_WARNING)
    fields["warnings"] = warnings
    return fields


def _undecodable(row: dict[str, Any], exc: Exception, model=RunSummary):
    """A minimal row for a stored run that no longer fits the response model.

    One bad row (foreign import, hand edit) must not take the whole list down.
    """
    source = row.get("data_source")
    return model(
        id=int(row.get("id") or 0),
        batch_id=row.get("batch_id") if isinstance(row.get("batch_id"), int) else None,
        param_hash=str(row.get("param_hash") or ""),
        strategy_id=str(row.get("strategy_id") or ""),
        status=str(row.get("status") or "unknown"),
        error_message=f"Stored run could not be decoded: {str(exc)[:500]}",
        data_source=source if source in _DATA_SOURCES else "unknown",
        created_at=str(row.get("created_at") or ""),
        updated_at=row.get("updated_at") if isinstance(row.get("updated_at"), str) else None,
    )


def _run_summary(row: dict[str, Any]) -> RunSummary:
    try:
        return RunSummary(**_run_fields(row))
    except (ValidationError, ValueError, TypeError, ArithmeticError) as exc:
        return _undecodable(row, exc)


@app.get("/api/runs", response_model=BacktestRunsResponse)
async def list_runs(
    batch_id: Optional[int] = None,
    strategy_id: Optional[str] = None,
    status: Optional[str] = None,
    entry_mode: Optional[str] = Query(None, description="Filter by entry_mode ('exact' or 'window')"),
    scan_interval_minutes: Optional[int] = Query(None, ge=1, le=60, description="Filter by scan_interval_minutes"),
    sort: Optional[str] = Query(None, description="Sort field (id, created_at, updated_at or any metric column)"),
    order: Literal["asc", "desc"] = "desc",
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    pareto_only: bool = Query(False, description="Only the batch's Pareto front (requires batch_id)"),
    objectives: Optional[str] = Query(
        None, description="With pareto_only: metric:maximize|minimize pairs (default: the batch's objectives)"
    ),
):
    """List run summaries (no equity curve / daily seasonality; see /api/runs/{id}).

    ``batch_id`` matches batch membership, so runs a batch served from cache are
    included. Missing values sort last in either order. ``pareto_only=1`` keeps
    the batch's Pareto-front runs (for a single-objective batch: its best run(s)).
    """
    if sort is not None and sort not in RUN_SORT_FIELDS:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown sort field {sort!r}. Allowed: {', '.join(sorted(RUN_SORT_FIELDS))}.",
        )
    if pareto_only:
        if batch_id is None:
            raise HTTPException(status_code=422, detail="pareto_only=1 requires batch_id.")
        pareto_ids = _pareto_front_run_ids(batch_id, objectives)
        runs = db.get_backtest_runs(run_ids=pareto_ids, status="completed", strategy_id=strategy_id,
                                    sort=sort, order=order, limit=limit, offset=offset, light=True,
                                    entry_mode=entry_mode, scan_interval_minutes=scan_interval_minutes)
        total = db.count_backtest_runs(run_ids=pareto_ids, status="completed", strategy_id=strategy_id,
                                       entry_mode=entry_mode, scan_interval_minutes=scan_interval_minutes)
    else:
        runs = db.get_backtest_runs(batch_id=batch_id, status=status, strategy_id=strategy_id,
                                    sort=sort, order=order, limit=limit, offset=offset, light=True,
                                    entry_mode=entry_mode, scan_interval_minutes=scan_interval_minutes)
        total = db.count_backtest_runs(batch_id=batch_id, status=status, strategy_id=strategy_id,
                                       entry_mode=entry_mode, scan_interval_minutes=scan_interval_minutes)

    return BacktestRunsResponse(
        runs=[_run_summary(r) for r in runs],
        total=total,
        limit=limit,
        offset=offset,
    )


@app.get("/api/runs/latest-window", response_model=LatestWindow)
async def latest_run_window(data_source: Optional[Literal["live", "mock"]] = None):
    """The newest backtest window seen in stored runs ("latest platform window").

    The completed run of ``data_source`` with the latest ``window_to`` gives
    the window; counts say how many completed runs end on it, before it, or
    have no recorded window. ``data_source`` defaults to the one sweeps use now
    (the logged-in client's, else mock in USE_MOCK mode, else live). Read-only;
    the platform is not contacted.
    """
    if data_source is None:
        client = _client_factory()
        data_source = client_data_source(client) if client is not None else (
            "mock" if settings.use_mock else "live")
    return LatestWindow(**db.latest_window(data_source))


def _pareto_front_run_ids(batch_id: int, objectives_text: Optional[str] = None) -> list[int]:
    """Run ids on the batch's Pareto front (computed from batch membership)."""
    _objectives, rows, analysis = _batch_pareto(batch_id, objectives_text)
    return [rows[i]["id"] for i in analysis.front]


@app.get("/api/runs/{run_id}", response_model=BacktestRunDetail)
async def get_run(run_id: int):
    """Full run detail: every metric, params, equity curve, seasonality and the
    exact Starlark that was backtested."""
    r = db.get_backtest_run(run_id)
    if not r:
        raise HTTPException(status_code=404, detail="Run not found")

    fields = _run_fields(r)
    fields.update(
        equity_curve=r.get("equity_curve_json"),
        seasonality_daily=r.get("seasonality_daily_json"),
        starlark_code=r.get("starlark_code"),
        has_raw_response=has_raw_payload(r),
    )
    try:
        return BacktestRunDetail(**fields)
    except (ValidationError, ValueError, TypeError, ArithmeticError) as exc:
        detail = _undecodable(r, exc, model=BacktestRunDetail)
        detail.starlark_code = r.get("starlark_code")
        return detail


@app.get("/api/runs/{run_id}/raw")
async def get_run_raw(run_id: int):
    """The platform results payload exactly as received (for audit)."""
    r = db.get_backtest_run(run_id)
    if not r:
        raise HTTPException(status_code=404, detail="Run not found")
    try:
        text = raw_payload_text(r)
        if text is not None:
            json.loads(text)  # stored text is served verbatim, but must be JSON
    except (RawPayloadError, ValueError) as exc:
        raise HTTPException(status_code=500, detail=f"The stored raw platform response is unreadable: {exc}")
    if text is None:
        raise HTTPException(status_code=404, detail="No raw platform response stored for this run")
    return Response(content=text.encode("utf-8"), media_type="application/json")


#: Scalar backtest_runs columns written to exports (metrics included).
_EXPORT_SCALARS = (
    "id", "batch_id", "param_hash", "strategy_id", "status", "error_message", "last_error",
    "attempts", "data_source", "source_hash", "code_fingerprint", "metrics_version", "created_at",
    "updated_at", "starlark_code", *RUN_METRIC_COLUMNS, *WINDOW_COLUMNS,
)
#: Fields that are not restored on import (local identity / attempt history).
_EXPORT_LOCAL_ONLY = ("id", "batch_id", "attempts", "last_error")
_INT_COLUMNS = {
    "trade_count", "winning_trades", "losing_trades", "breakeven_trades", "fills_count",
    "session_count", "consecutive_wins", "consecutive_losses",
}


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _export_columns(include_raw: bool = True) -> list[str]:
    """Keys of one exported run, in order (also the CSV header)."""
    columns = [*_EXPORT_SCALARS, "params", *RUN_JSON_FIELDS]
    return [*columns, "raw_preview_response"] if include_raw else columns


def _serialise_run(row: dict[str, Any], include_raw: bool = True) -> dict[str, Any]:
    """The one export format: API field names, JSON columns decoded.

    ``import_runs`` reads exactly these names (and the legacy ``*_json`` ones).
    The raw payload is decompressed; an unreadable one exports as null (it is
    unavailable, never invented). ``include_raw=False`` leaves the key out.
    """
    out: dict[str, Any] = {key: _plain(row.get(key)) for key in _EXPORT_SCALARS}
    out["params"] = _decode_json(row.get("params_json")) or {}
    for key, column in RUN_JSON_FIELDS.items():
        out[key] = _decode_json(row.get(column))
    if include_raw:
        try:
            out["raw_preview_response"] = raw_payload(row)
        except RawPayloadError as exc:
            logger.warning("Run %s: raw payload not exported: %s", row.get("id"), exc)
            out["raw_preview_response"] = None
    return out


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(",", ":"), default=str)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


#: Rows read per database page while streaming an export (bounded memory:
#: one page of decompressed payloads at a time).
_EXPORT_PAGE_SIZE = 50


@app.post("/api/runs/export")
async def export_runs(request: dict = Body(default_factory=dict)):
    """Export runs to JSON or CSV, streamed.

    Accepts ``{"format": "json"|"csv", "run_ids": [...], "batch_id": ...,
    "include_raw": true}``. Every matching run that exists when the export
    starts is exported (paged through the table, no row cap, a page at a time
    so memory stays bounded); ``run_ids`` and ``batch_id`` filter in SQL.
    ``include_raw: false`` leaves out the raw platform payloads (the bulk of a
    live run's size). The JSON body is
    ``{"format_version", "exported_at", "runs": [...], "count"}`` and can be
    re-imported with POST /api/runs/import; ``count`` is the number of runs
    actually written, and the ``X-Total-Count`` header the number matched
    when the export started. CSV cells hold JSON for nested values and an
    empty cell for null.
    """
    fmt = str(request.get("format") or "json").lower()
    if fmt not in ("json", "csv"):
        raise HTTPException(status_code=422, detail="format must be 'json' or 'csv'.")
    run_ids = request.get("run_ids")
    batch_id = request.get("batch_id")
    include_raw = request.get("include_raw", True)
    if run_ids is not None and (not isinstance(run_ids, list) or not all(isinstance(i, int) for i in run_ids)):
        raise HTTPException(status_code=422, detail="run_ids must be a list of integers.")
    if isinstance(batch_id, str) and batch_id.strip().isdigit():
        batch_id = int(batch_id)
    if batch_id is not None and (isinstance(batch_id, bool) or not isinstance(batch_id, int)):
        raise HTTPException(status_code=422, detail="batch_id must be an integer.")
    if not isinstance(include_raw, bool):
        raise HTTPException(status_code=422, detail="include_raw must be true or false.")

    # Pin the scan so runs a live sweep adds meanwhile do not change the export.
    max_id = db.max_run_id()
    total = db.count_backtest_runs(batch_id=batch_id, run_ids=run_ids, max_id=max_id)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')

    async def rows():
        for index, row in enumerate(db.iter_backtest_runs(
                batch_id=batch_id, run_ids=run_ids, max_id=max_id,
                include_raw=include_raw, page_size=_EXPORT_PAGE_SIZE)):
            yield _serialise_run(row, include_raw=include_raw)
            if index % _EXPORT_PAGE_SIZE == _EXPORT_PAGE_SIZE - 1:
                await asyncio.sleep(0)  # let running sweeps make progress

    if fmt == "csv":
        import csv as _csv
        import io as _io

        columns = _export_columns(include_raw)

        async def body():
            buffer = _io.StringIO()
            writer = _csv.DictWriter(buffer, fieldnames=columns)
            buffer.write("\ufeff")  # UTF-8 BOM so spreadsheet apps detect the encoding
            writer.writeheader()
            async for row in rows():
                writer.writerow({k: _csv_cell(row.get(k)) for k in columns})
                yield buffer.getvalue().encode("utf-8")
                buffer.seek(0)
                buffer.truncate()
            if buffer.tell():
                yield buffer.getvalue().encode("utf-8")

        media_type = "text/csv; charset=utf-8"
        filename = f"runs_{stamp}.csv"
    else:
        exported_at = datetime.now(timezone.utc).isoformat()

        async def body():
            # format_version stays 2 for additive columns such as mar_ratio
            # and the window_* columns: readers ignore unknown keys, the
            # importer re-derives MAR and reads a missing window from the
            # row's raw payload.
            head = {"format_version": 2, "exported_at": exported_at}
            yield (json.dumps(head, separators=(",", ":"))[:-1] + ',"runs":[').encode("utf-8")
            count = 0
            async for row in rows():
                yield (("," if count else "") + json.dumps(row, separators=(",", ":"), default=str)).encode("utf-8")
                count += 1
            yield f'],"count":{count}}}'.encode("utf-8")

        media_type = "application/json"
        filename = f"runs_{stamp}.json"

    return StreamingResponse(
        body(),
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Total-Count": str(total),
        },
    )


def _import_value(row: dict[str, Any], key: str, legacy_column: str) -> Any:
    """Read ``key`` (or the older ``*_json`` export name); JSON text is decoded."""
    value = row[key] if key in row else row.get(legacy_column)
    return _decode_json(value) if isinstance(value, str) else value


def _import_metrics(row: dict[str, Any]) -> dict[str, Any]:
    """Metric columns of an exported row, validated (values are stored as-is).

    ``mar_ratio`` is not read: it is derived from the row's ``cagr_pct`` and
    ``max_drawdown_pct`` when saved (``Database.save_backtest_run``). A file
    exported before MAR existed therefore gets it, and a file that carries one
    can never disagree with the CAGR and drawdown shown next to it (an
    exported value was produced by the same rule, so a faithful file
    round-trips unchanged).
    """
    metrics: dict[str, Any] = {}
    for column in RUN_METRIC_COLUMNS:
        if column == "mar_ratio":
            continue
        value = row.get(column)
        if value is None or value == "":
            continue
        if column == "stats_basis":
            if value not in ("trade", "session"):
                raise ValueError(f"stats_basis must be 'trade' or 'session', got {value!r}")
            metrics[column] = value
            continue
        number = parse_decimal(value)
        if number is None:
            raise ValueError(f"{column} is not a number: {value!r}")
        metrics[column] = int(number) if column in _INT_COLUMNS else value
    for key, column in RUN_JSON_FIELDS.items():
        value = _import_value(row, key, column)
        if value is not None:
            metrics[key] = value
    metrics["metrics_version"] = row.get("metrics_version")
    return metrics


#: Days past today an imported backtest window may end: the platform's session
#: dates are US Eastern, so its newest session can be a day ahead of the local date.
IMPORT_WINDOW_FUTURE_DAYS = 1


def _import_window(row: dict[str, Any], raw: Any = None, today: Optional[date] = None) -> Optional[dict[str, Any]]:
    """The backtest-window fields an exported row carries, validated.

    None when the row has none (a file from before windows were exported):
    the window is then read from the row's raw payload ``raw``, if any. Given
    fields take precedence over the payload's (``Database.save_backtest_run``).

    The window the run would store (the payload's, overridden by the given
    fields) must be possible: ``window_from`` not after ``window_to``, and
    neither after ``today`` + :data:`IMPORT_WINDOW_FUTURE_DAYS`. One
    impossible row would otherwise become the newest platform window of its
    data source and mark every cached run stale. Raises ValueError (the row is
    rejected) otherwise, as for a field that is not a date / a whole number.
    """
    given = {k: row.get(k) for k in WINDOW_COLUMNS if row.get(k) not in (None, "")}
    window = normalise_window(given) if given else None
    for key in given:
        if window[key] is None:
            kind = "a date (YYYY-MM-DD)" if key in ("window_from", "window_to") else (
                "a non-negative whole number" if key == "window_sessions" else "text")
            raise ValueError(f"{key} must be {kind}, got {given[key]!r}")
    try:
        effective = backtest_window(raw)
    except Exception:  # an unreadable payload stores no window (as on save)
        effective = dict.fromkeys(WINDOW_COLUMNS)
    effective.update({k: v for k, v in (window or {}).items() if v is not None})
    start, end = effective["window_from"], effective["window_to"]

    def origin(*keys: str) -> str:
        return "" if set(keys) <= set(given) else " (read from its raw_preview_response)"

    if start and end and start > end:
        raise ValueError(f"window_from {start} is after window_to {end}{origin('window_from', 'window_to')}")
    latest = ((today or date.today()) + timedelta(days=IMPORT_WINDOW_FUTURE_DAYS)).isoformat()
    for key in ("window_from", "window_to"):
        if effective[key] and effective[key] > latest:
            raise ValueError(f"{key} {effective[key]} is in the future (latest possible {latest}){origin(key)}")
    return window


@app.post("/api/runs/import")
async def import_runs(payload: Any = Body(...)):
    """Import previously exported runs (the format written by /api/runs/export).

    Body: ``{"runs": [...], "overwrite": false, "default_data_source": null}`` or a
    bare list of runs. Rows match on ``param_hash``; existing hashes are skipped
    unless ``overwrite`` is true (an import never replaces a completed result
    with a failed one). Every row must say ``data_source`` ("live" or "mock");
    rows without it are rejected unless ``default_data_source`` is given.
    ``status`` must be "completed" or "failed". Imported runs are not attached
    to local sweep batches (``batch_id`` is not imported). The backtest-window
    fields (``window_from``, ``window_to``, ``window_label``,
    ``window_sessions``, ``slippage_setting``) are restored as exported; a row
    without them takes them from its ``raw_preview_response``. A row whose
    window cannot be real (``window_from`` after ``window_to``, a date after
    tomorrow, a fractional ``window_sessions``) is rejected (:func:`_import_window`).
    """
    if isinstance(payload, list):
        rows, overwrite, default_source = payload, False, None
    elif isinstance(payload, dict):
        rows = payload.get("runs")
        overwrite = bool(payload.get("overwrite"))
        default_source = payload.get("default_data_source")
    else:
        raise HTTPException(status_code=422, detail="Expected {'runs': [...]} or a list of runs.")
    if not isinstance(rows, list):
        raise HTTPException(status_code=422, detail="Expected {'runs': [...]} or a list of runs.")
    if default_source is not None and default_source not in _DATA_SOURCES:
        raise HTTPException(status_code=422, detail="default_data_source must be 'live' or 'mock'.")

    imported = 0
    skipped = 0
    errors: list[str] = []

    for idx, row in enumerate(rows):
        try:
            if not isinstance(row, dict):
                raise ValueError("run must be an object")
            params = _import_value(row, "params", "params_json") or {}
            if not isinstance(params, dict):
                raise ValueError("params must be an object")
            status = row.get("status")
            if status not in _RUN_STATUSES:
                raise ValueError(f"status must be one of {', '.join(_RUN_STATUSES)}, got {status!r}")
            data_source = row.get("data_source") or default_source
            if data_source not in _DATA_SOURCES:
                raise ValueError(
                    "data_source must be 'live' or 'mock' (pass default_data_source to import rows without one)"
                )
            strategy_id = row.get("strategy_id")
            starlark_code = row.get("starlark_code") or ""
            fingerprint = row.get("code_fingerprint") or _code_fingerprint(starlark_code)
            param_hash = row.get("param_hash")
            if not param_hash:
                # The sweep's run identity (canonical params + code + source), so
                # 12 and 12.0 match and an imported run can serve as a cache hit.
                param_hash = _param_hash(strategy_id or "imported", str(row.get("signal_type") or ""),
                                         params, fingerprint or "no-code", data_source)

            if db.get_run_by_param_hash(param_hash) and not overwrite:
                skipped += 1
                continue

            raw = _import_value(row, "raw_preview_response", "raw_preview_response_json")
            # Given window fields are checked on every row; only a completed
            # run stores a window, so only its payload's window is checked.
            window = _import_window(row, raw if status == "completed" else None)
            db.save_backtest_run(
                batch_id=None,
                param_hash=param_hash,
                strategy_id=strategy_id or "imported",
                params=params,
                starlark_code=starlark_code,
                status=status,
                metrics=_import_metrics(row),
                raw_response=raw,
                error_message=row.get("error_message"),
                data_source=data_source,
                source_hash=row.get("source_hash"),
                code_fingerprint=row.get("code_fingerprint") or None,  # stored as exported
                created_at=row.get("created_at") if isinstance(row.get("created_at"), str) else None,
                updated_at=row.get("updated_at") if isinstance(row.get("updated_at"), str) else None,
                window=window,
            )
            imported += 1
        except Exception as exc:  # keep importing the rest
            errors.append(f"row {idx}: {exc}")

    return {"imported": imported, "skipped": skipped, "errors": errors}


# ============================================================================
# WebSocket for Real-time Updates
# ============================================================================


@app.websocket("/ws")
@app.websocket(f"{_BASE_PATH}/ws")
async def websocket_endpoint(websocket: WebSocket):
    """Push channel for sweep events.

    Sends ``{"type": "hello", "events": [...]}`` on connect, then one JSON
    message per sweep event: ``{"type": "sweep_status", "batch_id", "status"}``
    on every status change and ``{"type": "sweep_progress", "batch_id",
    "total", "completed", "skipped", "failed"}`` after every candidate. The
    text ``ping`` is answered with ``{"type": "pong"}``. Polling
    ``GET /api/sweeps`` remains fully supported.
    """
    await manager.connect(websocket)
    try:
        await websocket.send_json({"type": "hello", "events": ["sweep_status", "sweep_progress"]})
        while True:
            data = await websocket.receive_text()
            if data.strip().lower() == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(websocket)


# ============================================================================
# Prefixed document root
# ============================================================================


if _BASE_PATH:
    from fastapi.responses import RedirectResponse

    @app.get(_BASE_PATH)
    async def prefixed_root_redirect():
        """``/backtester`` -> ``/backtester/``: the assets are published under the slash form."""
        return RedirectResponse(f"{_BASE_PATH}/", status_code=307)

    #: Registered last, after every API route: a ``/{base_path}/`` route placed
    #: before them would match ``/backtester/api/…`` and shadow the API.
    @app.get(f"{_BASE_PATH}/")
    async def prefixed_root():
        """index.html under ``BASE_PATH``, with the page's <base> resolved."""
        return _index_response()


# ============================================================================
# Main Entry Point
# ============================================================================

if __name__ == "__main__":
    import uvicorn
    
    uvicorn.run(
        "backend.main:app",
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level,
        reload=settings.reload,
    )