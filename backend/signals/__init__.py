"""Signal providers and supporting signals for 0DTE SPX strategies.

* :mod:`entrymodels` — selectable entry models + structure catalogue; the
  generator reads these so the UI, catalog and code never drift apart.
* :mod:`filters` — gate emitters shared by every model.
* :mod:`economic_calendar` — WhisperTrades economic-event / OpEx blackout dates
  (the platform has no equivalent ctx member).
* :mod:`registry` — provider registry kept for pluggable external signals.
"""

from .base import SignalProvider
from .economic_calendar import (
    EconomicCalendar,
    TradingDayClassifier,
    load_calendar_from_csv,
)
from .entrymodels import (
    ENTRY_MODELS,
    PARAM_SPECS,
    VALID_MODEL_STRUCTURES,
    Structure,
    get_model,
)
from .filters import (
    emit_beta_weight_gate,
    emit_gex_gate,
    emit_orb_fade_gate,
    emit_orb_range_tracking,
    emit_orb_streak,
    emit_price_move_gate,
    emit_trend_filter,
    emit_volatility_gate,
)
from .orb_signal import ORBSignalProvider
from .registry import (
    get_signal_provider,
    list_signal_types,
    register_signal_provider,
)

__all__ = [
    "SignalProvider",
    "ORBSignalProvider",
    "get_signal_provider",
    "list_signal_types",
    "register_signal_provider",
    "EconomicCalendar",
    "TradingDayClassifier",
    "load_calendar_from_csv",
    "ENTRY_MODELS",
    "PARAM_SPECS",
    "VALID_MODEL_STRUCTURES",
    "Structure",
    "get_model",
    "emit_volatility_gate",
    "emit_price_move_gate",
    "emit_trend_filter",
    "emit_orb_range_tracking",
    "emit_orb_streak",
    "emit_orb_fade_gate",
    "emit_gex_gate",
    "emit_beta_weight_gate",
]
