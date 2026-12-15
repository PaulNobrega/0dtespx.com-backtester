"""Python wrapper for the 0 DTE SPX Trading Simulator API."""

from .client import Client
from .errors import ApiError, RateLimitError
from .instruments import (
    BUY_TO_CLOSE,
    BUY_TO_OPEN,
    SELL_TO_CLOSE,
    SELL_TO_OPEN,
    leg,
    osi_symbol,
    parse_osi,
)

__all__ = [
    "Client", "ApiError", "RateLimitError", "leg", "osi_symbol", "parse_osi",
    "BUY_TO_OPEN", "SELL_TO_OPEN", "BUY_TO_CLOSE", "SELL_TO_CLOSE",
]
__version__ = "0.1.0"
