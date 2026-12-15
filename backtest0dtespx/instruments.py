"""Option symbol, order-leg and timestamp helpers."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Dict, Tuple, Union

BUY_TO_OPEN = "buy to open"
SELL_TO_OPEN = "sell to open"
BUY_TO_CLOSE = "buy to close"
SELL_TO_CLOSE = "sell to close"

_ROOT = "SPXW"


def osi_symbol(expiry: Union[date, str], side: str, strike: Union[int, float]) -> str:
    """OSI symbol, e.g. ``SPXW  250115C05950000``. ``side`` is call/put (or C/P)."""
    if isinstance(expiry, str):
        expiry = date.fromisoformat(expiry)
    cp = side[0].upper()
    if cp not in "CP":
        raise ValueError(f"side must be call or put, got {side!r}")
    return f"{_ROOT:<6}{expiry:%y%m%d}{cp}{int(round(strike * 1000)):08d}"


def parse_osi(symbol: str) -> Tuple[date, str, float]:
    """Inverse of :func:`osi_symbol`: returns (expiry, 'call'|'put', strike)."""
    tail = symbol[6:]
    expiry = datetime.strptime(tail[:6], "%y%m%d").date()
    side = "call" if tail[6] == "C" else "put"
    return expiry, side, int(tail[7:]) / 1000


def leg(instrument: str, action: str, quantity: Union[int, str] = 1) -> Dict[str, Any]:
    return {"instrument": instrument, "action": action, "quantity": str(quantity)}


def to_utc(value: Union[datetime, str]) -> datetime:
    """Parse to an aware UTC datetime; naive values are taken as UTC."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def rfc3339(value: Union[datetime, str]) -> str:
    return to_utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")


def snapshot_ts(value: Union[datetime, str]) -> str:
    """Path timestamp for option-chain snapshots: UTC ``YYYY-MM-DDTHH:MM:SS``."""
    return to_utc(value).strftime("%Y-%m-%dT%H:%M:%S")
