"""Entry-side building blocks of generated 0DTE SPX strategies.

* :mod:`entrymodels` -- selectable entry models + structure catalogue (with
  each structure's market bias); the generator and the UI read these so they
  never drift apart.
* :mod:`entry` -- the one implementation of entry signals and gates: analysis
  of a definition's entry settings and the Starlark that tracks the opening
  range, candles and indicators and gates each entry.
* :mod:`schedule` -- the one parser for clock times and DAYS_OF_WEEK.
* :mod:`economic_calendar` -- FOMC / CPI / NFP / OpEx blackout dates (the
  platform has no equivalent ctx member).
"""

from .economic_calendar import (
    EconomicCalendar,
    TradingDayClassifier,
    load_calendar_from_csv,
)
from .entrymodels import (
    ENTRY_MODELS,
    STRUCTURES,
    VALID_MODEL_STRUCTURES,
    Structure,
    get_model,
)
from .schedule import parse_clock_time, parse_days_of_week

__all__ = [
    "EconomicCalendar",
    "TradingDayClassifier",
    "load_calendar_from_csv",
    "ENTRY_MODELS",
    "STRUCTURES",
    "VALID_MODEL_STRUCTURES",
    "Structure",
    "get_model",
    "parse_clock_time",
    "parse_days_of_week",
]
