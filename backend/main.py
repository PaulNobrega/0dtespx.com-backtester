"""FastAPI application for 0DTE SPX Sweep & WhisperTrades Filter Backtester."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import get_settings
from .database import get_database
from .models import (
    AuthRequest,
    AuthResponse,
    BacktestRun,
    BacktestRunDetail,
    BacktestRunsResponse,
    HealthResponse,
    PreviewResults,
    PreviewStartRequest,
    SweepBatch,
    SweepControlRequest,
    SweepProgress,
    SweepRequest,
    StrategyConfig,
    StrategyImportRequest,
    StrategyImportResponse,
    StrategyWithCode,
    SystemStatus,
    DefinitionValidationRequest,
    DefinitionValidationResponse,
    ValidateRequest,
    ValidateResponse,
)
from .optimizers.manager import OptimizerManager
from .optimizers.grid import GridSearchOptimizer
from .starlark_gen import generate_strategy_code

settings = get_settings()
db = get_database()

#: Catalog parameters that hold a ``(minutes, %)`` exit schedule.
_EXIT_SCHEDULES = ("GRADUATED_TP", "GRADUATED_SL")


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
        import json as _json
        return _json.loads(value)
    except (ValueError, TypeError):
        return None
def canonicalise_params(params: dict[str, Any]) -> dict[str, Any]:
    """Return the definition-time canonical form of a strategy's parameters.

    Import files carry legacy names (``TRAIL_ARM_PCT``, ``LONG_PUT_DELTA``),
    rich wrappers (``{"value": ...}``) and mixed units (deltas and percents as
    whole numbers or fractions). Every row is stored in this canonical form so
    sweeps, the builder and the generated code all read the same values.
    """
    from .param_catalog import normalise_param_name, normalise_param_value

    out: dict[str, Any] = {}
    for name, value in (params or {}).items():
        if isinstance(value, dict) and "value" in value:
            value = value["value"]
        if value is None:
            continue
        canonical = normalise_param_name(str(name))
        out[canonical] = normalise_param_value(canonical, value)
    return out

def validate_strategy_params(params: dict[str, Any]) -> list[str]:
    """Guarantee every exit method's parameters are captured at definition time.

    Import/sample rows predate the catalog's richer types and carry deltas and
    percents as whole numbers, so values are normalised to the catalog's
    fraction convention and legacy names are remapped before checking.
    """
    from .param_catalog import (
        ALL_PARAMS,
        normalise_param_name,
        validate_exit_method,
        validate_param_value,
    )

    # ``signal_type`` accompanies a definition but is not a catalog parameter.
    _META_KEYS = {"signal_type", "SIGNAL_TYPE"}

    flat = canonicalise_params(params)

    # Unknown names and out-of-range values were previously accepted silently:
    # a 2% stop is a legal number but below the catalog's 10% floor, and it was
    # stored and swept as if valid. Check every declared value, not just the
    # exit-method schedules.
    problems: list[str] = []
    for raw_name, raw_value in (params or {}).items():
        if str(raw_name).lower() in _META_KEYS:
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

        detail = ""
        param_type = defn.get("param_type")
        if param_type == "number":
            if defn.get("min_value") is not None and defn.get("max_value") is not None:
                detail = f" (allowed {defn['min_value']}..{defn['max_value']})"
            elif defn.get("min_value") is not None:
                detail = f" (minimum {defn['min_value']})"
            elif defn.get("max_value") is not None:
                detail = f" (maximum {defn['max_value']})"
        elif defn.get("options"):
            detail = " (allowed " + ", ".join(str(o) for o in defn["options"]) + ")"
        elif param_type == "boolean":
            detail = " (expected true or false)"

        msg = f"'{name}' has an invalid value {value!r}{detail}."
        if msg not in problems:
            problems.append(msg)

    for name in _EXIT_SCHEDULES:
        if name in flat and not validate_param_value(name, _normalized_schedule(flat[name])):
            msg = f"'{name}' must be a list of (minutes, %) pairs, e.g. \"(30,50),(60,80)\"."
            if msg not in problems:
                problems.append(msg)
    problems.extend(validate_exit_method(flat))
    return problems


def _client_factory():
    """Return the current API client for optimizer sweeps."""
    client = getattr(app.state, "api_client", None)
    if not client or not getattr(app.state, "logged_in", False):
        return None
    return client


optimizer_manager = OptimizerManager(api_client_factory=_client_factory)


# ============================================================================
# Application Lifespan
# ============================================================================


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager."""
    # Startup
    print("Starting 0DTE SPX Backtester...")
    db.initialize()
    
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
            from packages.zerodtespx_api.dtespx_client import DteSpxClient, FernetCredentialStore

            store = FernetCredentialStore(key_file=settings.secret_key_file)
            client = DteSpxClient(credential_store=store)

            if await client.restore_session():
                print("Restored API session from stored credentials")
                app.state.api_client = client
                app.state.logged_in = True
            else:
                print("No stored credentials found. Please login manually.")
                app.state.api_client = None
        except Exception as e:
            print(f"Failed to restore session: {e}")
            app.state.api_client = None
    
    yield
    
    # Shutdown
    print("Shutting down...")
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
    allow_origins=["http://localhost:*", "http://127.0.0.1:*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Static files
frontend_path = Path(__file__).parent.parent / "frontend"
app.mount("/static", StaticFiles(directory=str(frontend_path)), name="static")


# ============================================================================
# WebSocket Connection Manager
# ============================================================================


class ConnectionManager:
    """Manages WebSocket connections for real-time updates."""

    def __init__(self):
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        self.active_connections.remove(websocket)

    async def broadcast(self, message: dict):
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except Exception:
                pass


manager = ConnectionManager()


# ============================================================================
# Root & Static Files
# ============================================================================


@app.get("/")
async def root():
    """Serve frontend index.html."""
    return FileResponse(str(frontend_path / "index.html"))


# ============================================================================
# Health & System
# ============================================================================


@app.get("/api/health", response_model=HealthResponse)
async def health():
    """Check API health."""
    api_reachable = False
    if hasattr(app.state, "api_client") and app.state.api_client:
        try:
            await app.state.api_client.health()
            api_reachable = True
        except Exception:
            pass
    
    return HealthResponse(
        status="ok",
        version="1.0.0",
        api_reachable=api_reachable,
        mode="mock" if settings.use_mock else "live",
    )


@app.get("/api/system/status", response_model=SystemStatus)
async def system_status():
    """Get system status."""
    api_authenticated = hasattr(app.state, "api_client") and app.state.api_client is not None
    
    active_sweeps = len([s for s in db.list_sweep_batches() if s["status"] == "running"])
    queued_sweeps = len([s for s in db.list_sweep_batches() if s["status"] == "queued"])
    
    return SystemStatus(
        database_connected=True,
        api_authenticated=api_authenticated,
        active_sweeps=active_sweeps,
        queued_sweeps=queued_sweeps,
    )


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
        # Upstream returns either a ValidationResult model or a raw dict
        # like {"ok": true, "source_hash": ...} / {"error": ..., "message": ...}.
        if isinstance(result, dict):
            valid = bool(result.get("ok", result.get("valid", False)))
            errors = []
            warnings = []
            msg = result.get("message") or result.get("error")
            if msg and not valid:
                errors = [str(msg)]
            warn = result.get("warning")
            if warn:
                warnings = [str(warn)]
        else:
            valid = bool(getattr(result, "valid", False))
            errors = [str(e)] if getattr(result, "error", None) else []
            warnings = [str(w)] if (w := getattr(result, "warning", None)) else []
        return ValidateResponse(valid=valid, errors=errors, warnings=warnings)
    except HTTPException:
        raise
    except Exception as e:
        # invalid_source / invalid_body carry the platform's first-problem text.
        message = str(e)
        code = 400 if ("invalid_source" in message or "invalid_body" in message) else 500
        raise HTTPException(status_code=code, detail=message)


@app.post("/api/strategies/validate-definition", response_model=DefinitionValidationResponse)
async def validate_strategy_definition(request: DefinitionValidationRequest):
    """Generate the Starlark for a strategy definition and validate that source.

    Validating the parameters directly would be wrong: the platform judges the
    emitted Starlark, so the builder must send the generated code, not a stub.
    """
    if not hasattr(app.state, "api_client") or not app.state.api_client:
        raise HTTPException(status_code=401, detail="Not authenticated")

    params = canonicalise_params(request.parameters)
    structure = request.structure or params.get("STRUCTURE")
    if structure:
        params["STRUCTURE"] = structure

    problems = validate_strategy_params(params)
    if problems:
        return DefinitionValidationResponse(valid=False, errors=problems)

    try:
        from .starlark_gen import generate_strategy_code

        code = generate_strategy_code(
            strategy_id=request.strategy_id,
            params={**params, "signal_type": request.signal_type},
        )
    except Exception as exc:
        return DefinitionValidationResponse(
            valid=False, errors=[f"Could not generate Starlark: {exc}"]
        )

    try:
        result = await app.state.api_client.validate_strategy(code)
    except HTTPException:
        raise
    except Exception as exc:
        return DefinitionValidationResponse(
            valid=False, errors=[str(exc)], starlark_code=code, code_bytes=len(code.encode("utf-8"))
        )

    if isinstance(result, dict):
        valid = bool(result.get("ok", result.get("valid", False)))
        errors = []
        warnings = []
        msg = result.get("message") or result.get("error")
        if msg and not valid:
            errors = [str(msg)]
        warn = result.get("warning")
        if warn:
            warnings = [str(warn)]
    else:
        valid = bool(getattr(result, "valid", False))
        errors = [str(e)] if getattr(result, "error", None) else []
        warnings = [str(w)] if (w := getattr(result, "warning", None)) else []

    return DefinitionValidationResponse(
        valid=valid,
        errors=errors,
        warnings=warnings,
        starlark_code=code,
        code_bytes=len(code.encode("utf-8")),
    )


@app.post("/api/strategies/import", response_model=StrategyImportResponse)
async def import_strategies(request: StrategyImportRequest):
    """Import multiple strategies from JSON."""
    imported = 0
    errors = []
    
    for strategy_config in request.strategies:
        try:
            params = dict(strategy_config.parameters)
            params.setdefault("signal_type", strategy_config.signal_type)
            params = canonicalise_params(params)
            problems = validate_strategy_params(params)
            if problems:
                errors.append(f"{strategy_config.name}: " + "; ".join(problems))
                continue
            # Generate from the canonical params *and* the entry model: without
            # signal_type the generator silently falls back to the fixed-time
            # model and drops that model's entry filters.
            gen_params = {**params, "signal_type": strategy_config.signal_type}
            starlark_code = generate_strategy_code(
                strategy_id=strategy_config.strategy_id,
                params=gen_params,
            )
            stored_params = {k: v for k, v in params.items() if k != "signal_type"}

            # Save to database
            strategy_uuid = db.save_strategy(
                strategy_id=strategy_config.strategy_id,
                name=strategy_config.name,
                signal_type=strategy_config.signal_type,
                signal_config=stored_params,
                starlark_code=starlark_code,
            )
            
            imported += 1
            
        except Exception as e:
            errors.append(f"Failed to import {strategy_config.name}: {str(e)}")
    
    return StrategyImportResponse(imported=imported, errors=errors)


@app.get("/api/strategies", response_model=list[StrategyWithCode])
async def list_strategies():
    """List all saved strategies."""
    strategies = db.list_strategies()
    
    result = []
    for s in strategies:
        result.append(StrategyWithCode(
            id=s["id"],
            name=s["name"],
            strategy_id=s["strategy_id"],
            signal_type=s["signal_type"],
            parameters=json.loads(s["signal_config_json"]),
            starlark_code=s["starlark_code"],
            created_at=s["created_at"],
            updated_at=s["updated_at"],
        ))
    
    return result


@app.get("/api/strategies/{strategy_uuid}", response_model=StrategyWithCode)
async def get_strategy(strategy_uuid: str):
    """Get a specific strategy."""
    strategy = db.get_strategy(strategy_uuid)
    
    if not strategy:
        raise HTTPException(status_code=404, detail="Strategy not found")
    
    return StrategyWithCode(
        id=strategy["id"],
        name=strategy["name"],
        strategy_id=strategy["strategy_id"],
        signal_type=strategy["signal_type"],
        parameters=json.loads(strategy["signal_config_json"]),
        starlark_code=strategy["starlark_code"],
        created_at=strategy["created_at"],
        updated_at=strategy["updated_at"],
    )


@app.put("/api/strategies/{strategy_uuid}", response_model=StrategyWithCode)
async def update_strategy(strategy_uuid: str, request: StrategyConfig):
    """Update an existing strategy (name, parameters -> regenerates Starlark code)."""
    strategy = db.get_strategy(strategy_uuid)

    if not strategy:
        raise HTTPException(status_code=404, detail="Strategy not found")

    # Only editable fields accepted: name and parameters.
    # strategy_id / signal_type stay fixed so sweep params keep matching.
    params = canonicalise_params(request.parameters)

    problems = validate_strategy_params(params)
    if problems:
        raise HTTPException(status_code=400, detail="; ".join(problems))

    try:
        # signal_type lives on the row, not the parameter map, but the generator
        # needs it to pick the entry model.
        gen_params = {**params, "signal_type": strategy["signal_type"]}
        starlark_code = generate_strategy_code(
            strategy_id=strategy["strategy_id"],
            params=gen_params,
        )
        db.update_strategy(
            strategy_uuid=strategy_uuid,
            name=request.name,
            signal_config=params,
            starlark_code=starlark_code,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    updated = db.get_strategy(strategy_uuid)
    return StrategyWithCode(
        id=updated["id"],
        name=updated["name"],
        strategy_id=updated["strategy_id"],
        signal_type=updated["signal_type"],
        parameters=json.loads(updated["signal_config_json"]),
        starlark_code=updated["starlark_code"],
        created_at=updated["created_at"],
        updated_at=updated["updated_at"],
    )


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
    """List selectable entry models (signal types) for the strategy builder.

    Every model runs 0DTE SPX only; the generator emits platform-valid Starlark
    for each, so anything listed here is selectable in the UI.
    """
    from .signals.entrymodels import ENTRY_MODELS, VALID_MODEL_STRUCTURES, Structure

    return {
        "entry_models": [
            {
                "key": key,
                "label": model.label,
                "description": model.description,
                "defaults": model.defaults,
            }
            for key, model in ENTRY_MODELS.items()
        ],
        "structures": [
            {"value": s.value, "label": s.name.replace("_", " ").title()}
            for s in Structure
        ],
        "model_structures": {k: list(v) for k, v in VALID_MODEL_STRUCTURES.items()},
    }


# ============================================================================
# Sweeps
# ============================================================================


@app.post("/api/sweeps")
async def create_sweep(request: SweepRequest):
    """Create and start a parameter sweep."""
    if not request.grid_params:
        raise HTTPException(
            status_code=400,
            detail="Provide at least one sweep parameter range or values list.",
        )
    try:
        grid_optimizer = GridSearchOptimizer(
            param_overrides=request.grid_params,
            override_only=True,
        )
        total_combinations = grid_optimizer.estimate_total_combinations(request.strategy_ids)
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=400, detail=f"Invalid sweep parameter ranges: {e}") from e
    override_only = True

    if total_combinations < 1:
        raise HTTPException(status_code=400, detail="No valid values were provided for the sweep parameters.")
    if total_combinations > 5000:
        raise HTTPException(
            status_code=400,
            detail=f"Search space has {total_combinations} combinations; max is 5000. Narrow your ranges.",
        )

    batch_id = db.create_sweep_batch(
        name=request.name,
        strategy_ids=request.strategy_ids,
        sweep_mode=request.sweep_mode,
        objective_metric=request.objective_metric,
        objective_direction=request.objective_direction,
        budget_pct=request.budget_pct,
        overwrite_existing=request.overwrite_existing,
        concurrency=request.concurrency,
        total_combinations=total_combinations,  # Will be recalculated by optimizer
        grid_params=request.grid_params,
    )

    # Start sweep in background
    task = asyncio.create_task(
        optimizer_manager.run_sweep(
            batch_id=batch_id,
            strategy_ids=request.strategy_ids,
            sweep_mode=request.sweep_mode,
            objective_metric=request.objective_metric,
            objective_direction=request.objective_direction,
            budget_pct=request.budget_pct or 100.0,
            overwrite_existing=request.overwrite_existing,
            concurrency=request.concurrency,
            optimizer_kwargs={
                "grid_params": request.grid_params,
                "override_only": override_only,
                "optuna_params": request.optuna_params,
                "genetic_params": request.genetic_params,
            },
        )
    )
    
    optimizer_manager.active_sweeps[batch_id] = task
    
    return {"batch_id": batch_id, "status": "queued"}


@app.get("/api/sweeps", response_model=list[SweepBatch])
async def list_sweeps(limit: int = Query(50, ge=1, le=200)):
    """List sweep batches."""
    batches = db.list_sweep_batches(limit=limit)
    
    return [
        SweepBatch(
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
            completed_count=b["completed_count"],
            skipped_count=b["skipped_count"],
            failed_count=b["failed_count"],
            created_at=b["created_at"],
            updated_at=b["updated_at"],
            started_at=b["started_at"],
            completed_at=b["completed_at"],
            error_message=b["error_message"],
        )
        for b in batches
    ]


@app.get("/api/sweeps/{batch_id}", response_model=SweepBatch)
async def get_sweep(batch_id: int):
    """Get a specific sweep batch."""
    batch = db.get_sweep_batch(batch_id)
    
    if not batch:
        raise HTTPException(status_code=404, detail="Sweep batch not found")
    
    return SweepBatch(
        id=batch["id"],
        name=batch["name"],
        strategy_ids=batch["strategy_ids_json"],
        sweep_mode=batch["sweep_mode"],
        objective_metric=batch["objective_metric"],
        objective_direction=batch["objective_direction"],
        budget_pct=batch["budget_pct"],
        overwrite_existing=bool(batch["overwrite_existing"]),
        concurrency=batch["concurrency"],
        status=batch["status"],
        total_combinations=batch["total_combinations"],
        completed_count=batch["completed_count"],
        skipped_count=batch["skipped_count"],
        failed_count=batch["failed_count"],
        created_at=batch["created_at"],
        updated_at=batch["updated_at"],
        started_at=batch["started_at"],
        completed_at=batch["completed_at"],
        error_message=batch["error_message"],
    )


@app.post("/api/sweeps/{batch_id}/control")
async def control_sweep(batch_id: int, request: SweepControlRequest):
    """Control sweep execution (pause/resume/cancel)."""
    if request.action == "pause":
        await optimizer_manager.pause_sweep(batch_id)
    elif request.action == "resume":
        await optimizer_manager.resume_sweep(batch_id)
    elif request.action == "cancel":
        await optimizer_manager.cancel_sweep(batch_id)
    
    return {"success": True}


@app.delete("/api/sweeps/{batch_id}")
async def delete_sweep(batch_id: int):
    """Delete a sweep batch from the queue (and its runs)."""
    batch = db.get_sweep_batch(batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Sweep batch not found")

    if batch["status"] in ("running", "queued"):
        raise HTTPException(
            status_code=409,
            detail="Cannot delete a sweep while it is queued or running. Cancel it first.",
        )

    deleted = db.delete_sweep_batch(batch_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Sweep batch not found")

    return {"success": True}


@app.delete("/api/runs/{run_id}")
async def delete_run(run_id: int):
    """Delete a single backtest run from results."""
    deleted = db.delete_backtest_run(run_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Run not found")

    return {"success": True}


@app.delete("/api/runs")
async def delete_all_runs(batch_id: Optional[int] = Query(None)):
    """Delete runs from results. Optionally filter by batch_id."""
    if batch_id is not None:
        deleted = db.delete_runs_for_batch(batch_id)
    else:
        # Delete all runs
        from .database import get_database

        database = get_database()
        cursor = database.conn.cursor()
        cursor.execute("DELETE FROM backtest_runs")
        database.conn.commit()
        deleted = cursor.rowcount

    return {"success": True, "deleted": deleted}


@app.get("/api/sweeps/{batch_id}/progress", response_model=SweepProgress)
async def get_sweep_progress(batch_id: int):
    """Get sweep progress."""
    batch = db.get_sweep_batch(batch_id)
    
    if not batch:
        raise HTTPException(status_code=404, detail="Sweep batch not found")
    
    # Calculate requests per second and ETA
    total = batch["total_combinations"]
    completed = batch["completed_count"]
    
    rps = 0.0
    eta_seconds = None
    
    if batch["started_at"] and completed > 0:
        started = datetime.fromisoformat(batch["started_at"])
        now = datetime.now(timezone.utc)
        elapsed = (now - started).total_seconds()
        
        if elapsed > 0:
            rps = completed / elapsed
            
            remaining = total - completed
            if rps > 0:
                eta_seconds = remaining / rps
    
    return SweepProgress(
        batch_id=batch_id,
        status=batch["status"],
        total=total,
        completed=completed,
        skipped=batch["skipped_count"],
        failed=batch["failed_count"],
        requests_per_second=rps,
        eta_seconds=eta_seconds,
    )


# ============================================================================
# Backtest Runs
# ============================================================================


@app.get("/api/runs", response_model=BacktestRunsResponse)
async def list_runs(
    batch_id: Optional[int] = None,
    status: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """List backtest runs with pagination."""
    runs = db.get_backtest_runs(batch_id=batch_id, status=status, limit=limit, offset=offset)
    total = db.count_backtest_runs(batch_id=batch_id, status=status)
    
    return BacktestRunsResponse(
        runs=[
            BacktestRun(
                id=r["id"],
                batch_id=r["batch_id"],
                param_hash=r["param_hash"],
                strategy_id=r["strategy_id"],
                params=r["params_json"],
                status=r["status"],
                error_message=r["error_message"],
                total_pnl=r["total_pnl"],
                net_pnl=r["net_pnl"],
                gross_pnl=r["gross_pnl"],
                total_commissions=r["total_commissions"],
                avg_trade_pnl=r["avg_trade_pnl"],
                largest_win=r["largest_win"],
                largest_loss=r["largest_loss"],
                trade_count=r["trade_count"],
                winning_trades=r["winning_trades"],
                losing_trades=r["losing_trades"],
                win_rate=r["win_rate"],
                profit_factor=r["profit_factor"],
                expectancy=r["expectancy"],
                max_drawdown=r["max_drawdown"],
                cagr_pct=r["cagr_pct"],
                max_drawdown_pct=r["max_drawdown_pct"],
                sharpe_ratio=r["sharpe_ratio"],
                sortino_ratio=r["sortino_ratio"],
                calmar_ratio=r["calmar_ratio"],
                volatility=r["volatility"],
                avg_holding_time_minutes=r["avg_holding_time_minutes"],
                avg_winning_trade=r["avg_winning_trade"],
                avg_losing_trade=r["avg_losing_trade"],
                seasonality_hourly=r["seasonality_hourly_json"],
                seasonality_daily=r["seasonality_daily_json"],
                seasonality_weekday=r["seasonality_weekday_json"],
                 equity_curve=r.get("equity_curve_json"),
                consecutive_wins=r["consecutive_wins"],
                consecutive_losses=r["consecutive_losses"],
                largest_trade_pct=r["largest_trade_pct"],
                data_source=r.get("data_source") or "live",
                created_at=r["created_at"],
            )
            for r in runs
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@app.get("/api/runs/{run_id}", response_model=BacktestRunDetail)
async def get_run(run_id: int):
    """Get a specific backtest run, including the Starlark that produced it."""
    r = db.get_backtest_run(run_id)
    if not r:
        raise HTTPException(status_code=404, detail="Run not found")

    return BacktestRunDetail(
        id=r["id"],
        batch_id=r["batch_id"],
        param_hash=r["param_hash"],
        strategy_id=r["strategy_id"],
        params=r["params_json"],
        status=r["status"],
        error_message=r["error_message"],
        total_pnl=r["total_pnl"],
        net_pnl=r["net_pnl"],
        gross_pnl=r["gross_pnl"],
        total_commissions=r["total_commissions"],
        avg_trade_pnl=r["avg_trade_pnl"],
        largest_win=r["largest_win"],
        largest_loss=r["largest_loss"],
        trade_count=r["trade_count"],
        winning_trades=r["winning_trades"],
        losing_trades=r["losing_trades"],
        win_rate=r["win_rate"],
        profit_factor=r["profit_factor"],
        expectancy=r["expectancy"],
        max_drawdown=r["max_drawdown"],
        cagr_pct=r["cagr_pct"],
        max_drawdown_pct=r["max_drawdown_pct"],
        sharpe_ratio=r["sharpe_ratio"],
        sortino_ratio=r["sortino_ratio"],
        calmar_ratio=r["calmar_ratio"],
        volatility=r["volatility"],
        avg_holding_time_minutes=r["avg_holding_time_minutes"],
        avg_winning_trade=r["avg_winning_trade"],
        avg_losing_trade=r["avg_losing_trade"],
        seasonality_hourly=r["seasonality_hourly_json"],
        seasonality_daily=r["seasonality_daily_json"],
        seasonality_weekday=r["seasonality_weekday_json"],
                 equity_curve=r.get("equity_curve_json"),
        consecutive_wins=r["consecutive_wins"],
        consecutive_losses=r["consecutive_losses"],
        largest_trade_pct=r["largest_trade_pct"],
        created_at=r["created_at"],
        starlark_code=r.get("starlark_code"),
        raw_preview_response=_decode_json(r.get("raw_preview_response_json")),
    )


@app.post("/api/runs/export")
async def export_runs(request: dict):
    """Export runs to JSON or CSV.

    Accepts ``{"format": "json"|"csv", "run_ids": [...], "batch_id": ...}``.
    Returns the file inline with a content-disposition name the UI can reuse.
    """
    fmt = (request.get("format") or "json").lower()
    run_ids = request.get("run_ids")
    batch_id = request.get("batch_id")

    rows = db.get_backtest_runs(batch_id=batch_id, limit=500) if batch_id else db.get_backtest_runs(limit=500)
    if run_ids:
        wanted = set(run_ids)
        rows = [r for r in rows if r["id"] in wanted]

    serialisable = [_serialise_run(r) for r in rows]

    if fmt == "csv":
        import csv as _csv
        import io as _io

        buffer = _io.StringIO()
        columns: list[str] = []
        for row in serialisable:
            for key in row:
                if key not in columns:
                    columns.append(key)
        writer = _csv.DictWriter(buffer, fieldnames=columns)
        writer.writeheader()
        for row in serialisable:
            writer.writerow({k: str(row.get(k)) for k in columns})
        body = buffer.getvalue().encode("utf-8-sig")
        media_type = "text/csv"
        filename = f"runs_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    else:
        body = json.dumps({"runs": serialisable}, indent=2).encode("utf-8")
        media_type = "application/json"
        filename = f"runs_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"

    from fastapi.responses import Response

    return Response(
        content=body,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/runs/import")
async def import_runs(request: dict):
    """Import previously-exported runs.

    Accepts ``{"runs": [{...}, ...]}`` or a bare list. Rows are matched on
    ``param_hash``; existing hashes are skipped unless ``overwrite`` is true.
    """
    payload = request.get("runs")
    if payload is None and isinstance(request, list):
        payload = request
    if not isinstance(payload, list):
        raise HTTPException(status_code=400, detail="Expected {'runs': [...]} or a list of runs.")

    overwrite = bool(request.get("overwrite")) if isinstance(request, dict) else False
    imported = 0
    skipped = 0
    errors: list[str] = []

    for idx, row in enumerate(payload):
        try:
            params = row.get("params") or {}
            strategy_id = row.get("strategy_id")
            batch_id = row.get("batch_id")
            param_hash = row.get("param_hash")
            if not param_hash:
                canonical = json.dumps(
                    {"strategy_id": strategy_id, "signal_type": row.get("signal_type", ""), "params": params},
                    sort_keys=True, separators=(",", ":"),
                )
                param_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

            if db.get_run_by_param_hash(param_hash) and not overwrite:
                skipped += 1
                continue

            db.save_backtest_run(
                batch_id=batch_id,
                param_hash=param_hash,
                strategy_id=strategy_id or "imported",
                params=params,
                starlark_code=row.get("starlark_code") or "",
                status=row.get("status") or "completed",
                metrics=_metrics_from_export(row),
                raw_response=row.get("raw_preview_response"),
            )
            imported += 1
        except Exception as exc:  # keep importing the rest
            errors.append(f"row {idx}: {exc}")

    return {"imported": imported, "skipped": skipped, "errors": errors}


def _serialise_run(row: dict[str, Any]) -> dict[str, Any]:
    """Convert sqlite row values into JSON-safe primitives."""
    out: dict[str, Any] = {}
    for key, value in row.items():
        if isinstance(value, Decimal):
            out[key] = str(value)
        elif isinstance(value, datetime):
            out[key] = value.isoformat()
        else:
            out[key] = value
    for json_col in ("params_json", "seasonality_hourly_json", "seasonality_daily_json",
                     "seasonality_weekday_json", "equity_curve_json"):
        raw = out.get(json_col)
        if isinstance(raw, str):
            out[json_col] = json.loads(raw)
    if "params_json" in out:
        out["params"] = out.pop("params_json")
    return out


_METRIC_KEYS = (
    "total_pnl", "net_pnl", "gross_pnl", "total_commissions", "avg_trade_pnl",
    "largest_win", "largest_loss", "trade_count", "winning_trades", "losing_trades",
    "win_rate", "profit_factor", "expectancy", "max_drawdown", "cagr_pct",
    "max_drawdown_pct", "sharpe_ratio", "sortino_ratio", "calmar_ratio", "volatility",
    "avg_holding_time_minutes", "consecutive_wins", "consecutive_losses",
    "seasonality_hourly", "seasonality_daily", "seasonality_weekday",
)


def _metrics_from_export(row: dict[str, Any]) -> dict[str, Any]:
    """Pull metric fields out of an exported run row."""
    nested = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
    out: dict[str, Any] = {}
    for key in _METRIC_KEYS:
        if key in nested:
            out[key] = nested[key]
        elif key in row:
            out[key] = row[key]
    return out


# ============================================================================
# WebSocket for Real-time Updates
# ============================================================================


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """WebSocket endpoint for real-time updates."""
    await manager.connect(websocket)
    try:
        while True:
            # Receive messages (if any)
            data = await websocket.receive_text()
            # Echo back for now
            await websocket.send_text(f"Message received: {data}")
    except WebSocketDisconnect:
        manager.disconnect(websocket)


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
        reload=True,
    )