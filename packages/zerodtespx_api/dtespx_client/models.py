"""Typed Pydantic models for the 0dtespx.com API with decimal.Decimal monetary fields."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel, Field, field_validator, model_validator


class PreviewRequest(BaseModel):
    """Request payload for POST /strategies/preview."""

    source: Optional[str] = None
    config: Optional[Dict[str, Any]] = None
    abandon_hash: Optional[str] = Field(default=None, description="Hash to abandon a previous preview")


class PreviewResponse(BaseModel):
    """Response from POST /strategies/preview.

    The real API returns ``{"queued": true, "snapshot": {"backtest_id": ...}}``
    when a backtest is queued (no ``source_hash``/``status``), or
    ``{"source_hash": ..., "status": ...}`` in other cases. Both shapes are
    accepted; ``source_hash`` falls back to the snapshot's ``backtest_id``.
    """

    source_hash: str = Field(default="", description="Unique hash identifying this strategy configuration")
    status: str = Field(default="queued", description="Status of the preview: queued, running, completed, failed")
    position_count: Optional[int] = None
    message: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def _coerce_aliases(cls, data: Any) -> Any:
        """Normalize the queued shape: {"queued": true, "snapshot": {...}}."""
        if not isinstance(data, dict):
            return data
        if not data.get("source_hash"):
            snap = data.get("snapshot")
            if isinstance(snap, dict):
                # Prefer the snapshot's source_hash; backtest_id is a UUID
                # that is not the hash used by the results endpoint.
                for key in ("source_hash", "hash"):
                    if snap.get(key) is not None:
                        data["source_hash"] = str(snap[key])
                        break
                else:
                    for key in ("backtest_id", "id"):
                        if snap.get(key) is not None:
                            data["source_hash"] = str(snap[key])
                            break
            data.setdefault("source_hash", "")
        if not data.get("status"):
            data["status"] = "queued" if data.get("queued") else "queued"
        return data

    model_config = {"extra": "allow"}


class PreviewResults(BaseModel):
    """Response from GET /strategies/preview/{hash}/results.

    The platform returns ``{"status", "snapshot": {...}}``; older deployments
    returned the snapshot fields at top level. ``error`` may accompany a
    non-completed status.

    ``status`` is ``processing`` | ``completed`` | ``failed``. Coverage
    (``covered_days``/``total_sessions``), ``exec_status`` and ``error`` are
    populated on every snapshot, including in-flight ones, so callers can report
    progress and detect stalls. ``daily_pnls`` holds the platform day rows
    as sent (minus their ``orders``/``trades`` lists); ``orders`` are order fills
    and ``trades`` are per-trade records, kept apart because fills carry no
    realized P&L. ``raw`` is the platform JSON exactly as received.
    """

    source_hash: Optional[str] = None
    status: str = "processing"
    #: Platform metric values: numeric strings become Decimal; null and nested
    #: values are kept as-is (they must never fail parsing).
    metrics: Dict[str, Any] = Field(default_factory=dict)
    daily_pnls: Optional[List[Dict[str, Any]]] = None
    trades: Optional[List[Dict[str, Any]]] = None
    orders: Optional[List[Dict[str, Any]]] = None
    equity_curve: Optional[List[Dict[str, Any]]] = None
    error: Optional[str] = None
    exec_status: Optional[str] = None
    covered_days: Optional[int] = None
    total_sessions: Optional[int] = None
    raw: Optional[Any] = None

    @field_validator("covered_days", "total_sessions", mode="before")
    @classmethod
    def _lenient_int(cls, v: Any) -> Optional[int]:
        if v is None or isinstance(v, bool):
            return None
        try:
            return int(Decimal(str(v)))
        except Exception:
            return None

    @field_validator("error", "exec_status", mode="before")
    @classmethod
    def _text(cls, v: Any) -> Optional[str]:
        if v is None or v == "":
            return None
        if isinstance(v, str):
            return v
        return str(v)

    @field_validator("daily_pnls", "trades", "orders", "equity_curve", mode="before")
    @classmethod
    def _dict_rows(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, list):
            return [row for row in v if isinstance(row, dict)]
        return None

    @model_validator(mode="before")
    @classmethod
    def unwrap_snapshot(cls, data: Any) -> Any:
        """Flatten ``{"status": ..., "snapshot": {...}}`` into this model."""
        if isinstance(data, dict):
            snap = data.get("snapshot")
            if isinstance(snap, dict):
                merged = dict(snap)
                for key in ("source_hash", "status", "error"):
                    if key in data and key not in merged:
                        merged[key] = data[key]
                return merged
        return data

    @field_validator("metrics", mode="before")
    @classmethod
    def parse_decimal_metrics(cls, v: Any) -> Dict[str, Any]:
        """Convert numeric strings to Decimal; keep None, nested and text values."""
        if v is None:
            return {}
        if not isinstance(v, dict):
            return {}
        result: Dict[str, Any] = {}
        for k, val in v.items():
            if isinstance(val, str):
                try:
                    parsed = Decimal(val.strip())
                    result[k] = parsed if parsed.is_finite() else val
                except Exception:
                    result[k] = val
            else:
                result[k] = val
        return result

    model_config = {"extra": "allow"}


class ValidationResult(BaseModel):
    """Response from POST /strategies/validate.

    The real API answers ``{"ok": true, "source_hash": ...}`` on success and,
    on failure, an error envelope (``invalid_source`` / ``invalid_body``) whose
    human-readable text is in ``message``. Both shapes are accepted here so
    callers get a uniform ``valid`` flag plus the message for errors.
    """

    valid: bool
    error: Optional[str] = None
    message: Optional[str] = None
    details: Optional[Dict[str, Any]] = None
    source_hash: Optional[str] = None
    warning: Optional[str] = None

    @field_validator("valid", mode="before")
    @classmethod
    def _coerce_valid(cls, v: Any) -> bool:
        """API sends ``ok`` on success; legacy callers may send ``valid``."""
        if isinstance(v, bool):
            return v
        return False

    @model_validator(mode="before")
    @classmethod
    def _accept_ok_shape(cls, data: Any) -> Any:
        """Map the API's ``{"ok": true, "source_hash": ...}`` onto ``valid``."""
        if isinstance(data, dict) and "valid" not in data and "ok" in data:
            data = dict(data)
            data["valid"] = bool(data.get("ok"))
        return data

    model_config = {"extra": "allow"}


class UserResponse(BaseModel):
    """Response from GET /user."""

    email: str
    usage_percent: Optional[float] = None
    rate_limit: Optional[Dict[str, Any]] = None

    model_config = {"extra": "allow"}


class HealthResponse(BaseModel):
    """Response from GET /health."""

    status: str = "ok"
    version: Optional[str] = None