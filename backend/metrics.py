"""Decimal-safe metrics for backtest results.

This module is the single place where run metrics are defined and computed.
It follows the cross-lane metrics contract (.audit/contracts/CONTRACT.md):

* USD values (``total_pnl``, ``net_pnl``, ``gross_pnl``, ``total_commissions``,
  ``avg_trade_pnl``, ``expectancy``, ``largest_win``, ``largest_loss``,
  ``avg_winning_trade``, ``avg_losing_trade``, ``best_day``, ``worst_day``,
  ``starting_capital``, ``final_equity``) are Decimal dollars.
* ``max_drawdown`` is the USD **magnitude** (>= 0) of the deepest peak-to-trough
  fall of the equity curve ``starting_capital + cumulative P&L``; the starting
  capital is part of the running peak. ``max_drawdown_pct`` is the same fall as a
  percent (0-100, >= 0) of the running equity peak. ``0`` means "no drawdown".
* Percent values use the 0-100 scale: ``win_rate``, ``cagr_pct``,
  ``volatility`` (annualised), ``total_return_pct``, ``max_drawdown_pct``,
  ``largest_trade_pct``. Platform fractions are converted exactly once with
  :func:`fraction_to_pct`; nothing rescales by magnitude.
* Sharpe, Sortino and volatility use daily returns on equity
  ``r_t = pnl_t / equity_{t-1}`` over every backtest session (filled or not),
  annualised with ``sqrt(252)``.
* CAGR (local) annualises over the full calendar span of the backtest
  (first..last session, 365.25-day years) on the platform's starting capital.
* Counts (``trade_count``, ``winning_trades``, ``losing_trades``,
  ``breakeven_trades``) are mutually consistent: wins + losses + breakeven ==
  trade_count. ``stats_basis`` says whether they count per-trade records
  (``"trade"``) or traded sessions (``"session"``).
* ``None`` means "unavailable"; it is never replaced by an invented value.

Precedence when the platform reports a metric itself: the platform value wins for
Sharpe, Sortino, CAGR, Calmar, best/worst day and fees, and for the per-session
win rate / profit factor / streaks when ``stats_basis == "session"``. Drawdown
is always computed from the per-session equity series (the contract's
definition); the platform's drawdown figures are only a fallback when no complete
series exists. Every raw platform payload is persisted separately for audit.

The MAR ratio (``mar_ratio``) is never taken from the platform: it is always
``cagr_pct / max_drawdown_pct`` of the run itself (see :func:`mar_ratio_from`),
so it stays consistent with the two figures the run displays.
"""

from __future__ import annotations

import math
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Optional, Sequence

#: Bumped whenever a formula or the platform mapping changes meaning. Rows saved
#: with an older (or no) version are flagged as legacy by the API, and the sweep
#: cache refuses them (the candidate is backtested again on the platform).
#:
#: Adding ``mar_ratio`` did NOT bump it: MAR is derived purely from two stored
#: columns (``cagr_pct`` / ``max_drawdown_pct``), so the database migration
#: backfills it for existing rows (``Database.initialize``) and every save
#: derives it again. A bump would only have forced live re-runs of results whose
#: other metrics are unchanged.
METRICS_VERSION = 2

#: Used only when the platform payload gives no way to know the account size;
#: every run that relies on it carries a warning.
DEFAULT_STARTING_CAPITAL = Decimal("100000")

TRADING_DAYS_PER_YEAR = 252
_DAYS_PER_YEAR = 365.25
_CENT = Decimal("0.01")


# ---------------------------------------------------------------------------
# Metric definitions (served by GET /api/metrics)
# ---------------------------------------------------------------------------

#: key, label, unit (usd|percent|ratio|count|minutes), direction, objective;
#: optional ``description`` (plain-text definition, e.g. for a tooltip).
METRIC_DEFINITIONS: list[dict[str, Any]] = [
    {"key": "total_pnl", "label": "Total P&L", "unit": "usd", "direction": "maximize", "objective": True},
    {"key": "net_pnl", "label": "Net P&L", "unit": "usd", "direction": "maximize", "objective": True},
    {"key": "gross_pnl", "label": "Gross P&L", "unit": "usd", "direction": "maximize", "objective": False},
    {"key": "total_commissions", "label": "Fees & commissions", "unit": "usd", "direction": "minimize", "objective": False},
    {"key": "cagr_pct", "label": "CAGR", "unit": "percent", "direction": "maximize", "objective": True},
    {"key": "total_return_pct", "label": "Total return", "unit": "percent", "direction": "maximize", "objective": True},
    {"key": "win_rate", "label": "Win rate", "unit": "percent", "direction": "maximize", "objective": True},
    {"key": "sharpe_ratio", "label": "Sharpe ratio", "unit": "ratio", "direction": "maximize", "objective": True},
    {"key": "sortino_ratio", "label": "Sortino ratio", "unit": "ratio", "direction": "maximize", "objective": True},
    {"key": "calmar_ratio", "label": "Calmar ratio", "unit": "ratio", "direction": "maximize", "objective": True,
     "description": "CAGR % / max drawdown %. The platform's own Calmar figure is used when it reports "
                    "one (Calmar is traditionally measured over a trailing 36-month window); otherwise "
                    "it is computed over the whole backtest, like MAR."},
    {"key": "mar_ratio", "label": "MAR ratio", "unit": "ratio", "direction": "maximize", "objective": True,
     "description": "MAR ratio = CAGR % / max drawdown %, both over the whole backtest period (since "
                    "the first session): the run's CAGR divided by its max drawdown %. Always computed "
                    "by the backtester, never taken from the platform. Unavailable when either value "
                    "is unknown or the run has no drawdown; negative when CAGR is negative."},
    {"key": "recovery_factor", "label": "Recovery factor", "unit": "ratio", "direction": "maximize", "objective": True},
    {"key": "profit_factor", "label": "Profit factor", "unit": "ratio", "direction": "maximize", "objective": True},
    {"key": "max_drawdown", "label": "Max drawdown ($)", "unit": "usd", "direction": "minimize", "objective": True},
    {"key": "max_drawdown_pct", "label": "Max drawdown (%)", "unit": "percent", "direction": "minimize", "objective": True},
    {"key": "volatility", "label": "Volatility (annualised)", "unit": "percent", "direction": "minimize", "objective": True},
    {"key": "avg_trade_pnl", "label": "Average P&L per trade", "unit": "usd", "direction": "maximize", "objective": True},
    {"key": "expectancy", "label": "Expectancy", "unit": "usd", "direction": "maximize", "objective": True},
    {"key": "largest_win", "label": "Largest win", "unit": "usd", "direction": "maximize", "objective": False},
    {"key": "largest_loss", "label": "Largest loss", "unit": "usd", "direction": "maximize", "objective": False},
    {"key": "avg_winning_trade", "label": "Average win", "unit": "usd", "direction": "maximize", "objective": False},
    {"key": "avg_losing_trade", "label": "Average loss", "unit": "usd", "direction": "maximize", "objective": False},
    {"key": "best_day", "label": "Best session", "unit": "usd", "direction": "maximize", "objective": False},
    {"key": "worst_day", "label": "Worst session", "unit": "usd", "direction": "maximize", "objective": False},
    {"key": "starting_capital", "label": "Starting capital", "unit": "usd", "direction": "maximize", "objective": False},
    {"key": "final_equity", "label": "Final equity", "unit": "usd", "direction": "maximize", "objective": False},
    {"key": "largest_trade_pct", "label": "Largest trade (% of capital)", "unit": "percent", "direction": "minimize", "objective": False},
    {"key": "trade_count", "label": "Trades", "unit": "count", "direction": "maximize", "objective": False},
    {"key": "winning_trades", "label": "Winning trades", "unit": "count", "direction": "maximize", "objective": False},
    {"key": "losing_trades", "label": "Losing trades", "unit": "count", "direction": "minimize", "objective": False},
    {"key": "breakeven_trades", "label": "Breakeven trades", "unit": "count", "direction": "minimize", "objective": False},
    {"key": "fills_count", "label": "Order fills", "unit": "count", "direction": "maximize", "objective": False},
    {"key": "session_count", "label": "Backtest sessions", "unit": "count", "direction": "maximize", "objective": False},
    {"key": "consecutive_wins", "label": "Longest win streak", "unit": "count", "direction": "maximize", "objective": False},
    {"key": "consecutive_losses", "label": "Longest loss streak", "unit": "count", "direction": "minimize", "objective": False},
    {"key": "avg_holding_time_minutes", "label": "Average holding time", "unit": "minutes", "direction": "minimize", "objective": False},
]

#: metric key -> "maximize" | "minimize" for every defined metric.
METRIC_DIRECTIONS: dict[str, str] = {m["key"]: m["direction"] for m in METRIC_DEFINITIONS}

#: Metrics that may be used as optimizer / Pareto objectives.
OBJECTIVE_METRICS: tuple[str, ...] = tuple(m["key"] for m in METRIC_DEFINITIONS if m["objective"])


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def parse_decimal(value: Any, default: Optional[Decimal] = None) -> Optional[Decimal]:
    """Parse a value to Decimal safely.

    Returns ``default`` for None, booleans, NaN, Infinity or unparseable values.
    """
    if value is None or isinstance(value, bool):
        return default
    try:
        if isinstance(value, Decimal):
            if value.is_nan() or value.is_infinite():
                return default
            return value
        if isinstance(value, (int, float)):
            if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
                return default
            return Decimal(str(value))
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return default
            parsed = Decimal(text)
            if parsed.is_nan() or parsed.is_infinite():
                return default
            return parsed
        return default
    except (InvalidOperation, ValueError, TypeError):
        return default


def _to_float(value: Any) -> Optional[float]:
    parsed = parse_decimal(value)
    return float(parsed) if parsed is not None else None


def _to_int(value: Any) -> Optional[int]:
    parsed = parse_decimal(value)
    if parsed is None:
        return None
    try:
        return int(parsed)
    except (ValueError, OverflowError):
        return None


def fraction_to_pct(value: Any) -> Optional[float]:
    """The one fraction -> percent conversion (0.362 -> 36.2). No magnitude guessing."""
    parsed = parse_decimal(value)
    return float(parsed * 100) if parsed is not None else None


def _finite(value: Optional[float]) -> Optional[float]:
    if value is None or math.isnan(value) or math.isinf(value):
        return None
    return value


def _parse_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if len(text) < 10:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _parse_datetime(value: Any) -> Optional[datetime]:
    """Parse a full ISO timestamp (date and time); date-only or time-only -> None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    text = str(value).strip()
    if len(text) <= 10 or "T" not in text and " " not in text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _parse_clock(value: Any) -> Optional[time]:
    """Parse a bare intraday clock time such as ``"09:35:00"``."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or len(text) > 15 or ":" not in text or "-" in text:
        return None
    try:
        return time.fromisoformat(text)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Per-trade statistics (rows carrying a realized ``pnl``)
# ---------------------------------------------------------------------------


def _pnls(trades: Iterable[dict[str, Any]], key: str = "pnl") -> list[Decimal]:
    out = []
    for trade in trades or []:
        value = parse_decimal(trade.get(key)) if isinstance(trade, dict) else None
        if value is not None:
            out.append(value)
    return out


def _sum_field(trades: Sequence[dict[str, Any]], key: str, absolute: bool = False) -> Optional[Decimal]:
    """Sum ``key`` over trades; None when no trade carries the field."""
    values = _pnls(trades, key)
    if not values:
        return None
    return sum((abs(v) if absolute else v for v in values), Decimal("0"))


def calculate_total_pnl(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Sum of realized P&L; None when no trade reports a P&L."""
    return _sum_field(trades, "pnl")


def calculate_gross_pnl(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Gross P&L (before fees); None unless trades report ``gross_pnl``."""
    return _sum_field(trades, "gross_pnl")


def calculate_net_pnl(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Net P&L (after fees); None unless trades report ``net_pnl``."""
    return _sum_field(trades, "net_pnl")


def calculate_total_commissions(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Total commissions (costs, as a positive amount); None when not reported."""
    return _sum_field(trades, "commission", absolute=True)


def calculate_trade_count(trades: list[dict[str, Any]]) -> int:
    """Number of trades with a realized P&L (the denominator of every per-trade stat)."""
    return len(_pnls(trades))


def calculate_winning_trades(trades: list[dict[str, Any]]) -> int:
    return sum(1 for p in _pnls(trades) if p > 0)


def calculate_losing_trades(trades: list[dict[str, Any]]) -> int:
    return sum(1 for p in _pnls(trades) if p < 0)


def calculate_breakeven_trades(trades: list[dict[str, Any]]) -> int:
    return sum(1 for p in _pnls(trades) if p == 0)


def calculate_win_rate(trades: list[dict[str, Any]]) -> Optional[float]:
    """Winning trades / trade_count, as a percentage (0-100)."""
    pnls = _pnls(trades)
    if not pnls:
        return None
    return sum(1 for p in pnls if p > 0) / len(pnls) * 100.0


def calculate_avg_trade_pnl(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    pnls = _pnls(trades)
    if not pnls:
        return None
    return sum(pnls, Decimal("0")) / Decimal(len(pnls))


def calculate_expectancy(trades: list[dict[str, Any]]) -> Optional[float]:
    """Expected dollars per trade: win% * avg win + loss% * avg loss == mean P&L."""
    avg = calculate_avg_trade_pnl(trades)
    return float(avg) if avg is not None else None


def calculate_largest_win(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Largest winning trade; None when there are no winners."""
    wins = [p for p in _pnls(trades) if p > 0]
    return max(wins) if wins else None


def calculate_largest_loss(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Largest losing trade (negative dollars); None when there are no losers."""
    losses = [p for p in _pnls(trades) if p < 0]
    return min(losses) if losses else None


def calculate_avg_winning_trade(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    wins = [p for p in _pnls(trades) if p > 0]
    return sum(wins, Decimal("0")) / Decimal(len(wins)) if wins else None


def calculate_avg_losing_trade(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    losses = [p for p in _pnls(trades) if p < 0]
    return sum(losses, Decimal("0")) / Decimal(len(losses)) if losses else None


def calculate_profit_factor(trades: list[dict[str, Any]]) -> Optional[float]:
    """Gross wins / gross losses.

    Undefined (None) without losing trades: an invented stand-in such as 999 would
    let a single lucky trade top every "maximize profit factor" sweep.
    """
    pnls = _pnls(trades)
    gross_wins = sum((p for p in pnls if p > 0), Decimal("0"))
    gross_losses = sum((-p for p in pnls if p < 0), Decimal("0"))
    if gross_losses == 0:
        return None
    return float(gross_wins / gross_losses)


def calculate_consecutive_wins(trades: list[dict[str, Any]]) -> int:
    """Longest run of consecutive winning trades (input order is chronological)."""
    best = current = 0
    for trade in trades or []:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is not None and pnl > 0:
            current += 1
            best = max(best, current)
        else:
            current = 0
    return best


def calculate_consecutive_losses(trades: list[dict[str, Any]]) -> int:
    best = current = 0
    for trade in trades or []:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is not None and pnl < 0:
            current += 1
            best = max(best, current)
        else:
            current = 0
    return best


def calculate_avg_holding_time_minutes(trades: list[dict[str, Any]]) -> Optional[float]:
    """Mean minutes between real entry and exit timestamps; None when unknown."""
    minutes: list[float] = []
    for trade in trades or []:
        entry, exit_ = trade.get("entry_time"), trade.get("exit_time")
        start, end = _parse_datetime(entry), _parse_datetime(exit_)
        if start is not None and end is not None:
            delta = (end - start).total_seconds() / 60.0
        else:
            t0, t1 = _parse_clock(entry), _parse_clock(exit_)
            if t0 is None or t1 is None:
                continue
            delta = (t1.hour * 60 + t1.minute + t1.second / 60.0) - (t0.hour * 60 + t0.minute + t0.second / 60.0)
        if delta >= 0:
            minutes.append(delta)
    return sum(minutes) / len(minutes) if minutes else None


def calculate_largest_trade_pct(
    trades: list[dict[str, Any]], starting_capital: Any = None
) -> Optional[float]:
    """Largest absolute trade P&L as a percent of the starting capital."""
    capital = parse_decimal(starting_capital)
    pnls = _pnls(trades)
    if not pnls or capital is None or capital <= 0:
        return None
    return float(max(abs(p) for p in pnls) / capital * 100)


def calculate_seasonality_hourly(trades: list[dict[str, Any]]) -> Optional[dict[str, float]]:
    """P&L by entry hour; None unless trades carry real intraday timestamps."""
    buckets: dict[str, Decimal] = {}
    for trade in trades or []:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is None:
            continue
        entry = trade.get("entry_time")
        stamp = _parse_datetime(entry)
        clock = stamp.time() if stamp is not None else _parse_clock(entry)
        if clock is None:
            continue
        key = f"{clock.hour:02d}:00"
        buckets[key] = buckets.get(key, Decimal("0")) + pnl
    return {k: float(v) for k, v in sorted(buckets.items())} if buckets else None


# ---------------------------------------------------------------------------
# Equity-series metrics (chronological per-session P&L)
# ---------------------------------------------------------------------------


def equity_series(pnls: Sequence[Any], starting_capital: Any) -> list[Decimal]:
    """``[start, start + p1, start + p1 + p2, ...]``."""
    capital = parse_decimal(starting_capital)
    if capital is None:
        return []
    out = [capital]
    for pnl in pnls:
        out.append(out[-1] + (parse_decimal(pnl) or Decimal("0")))
    return out


def max_drawdown_from_pnls(
    pnls: Sequence[Any], starting_capital: Any
) -> tuple[Optional[Decimal], Optional[float]]:
    """(USD magnitude, percent of running peak) of the deepest equity drawdown.

    The starting capital is the first point of the equity curve, so a run that
    loses from the first session has a drawdown. Both values are >= 0.
    """
    equity = equity_series(pnls, starting_capital)
    if len(equity) < 2:
        return None, None
    peak = equity[0]
    worst_usd = Decimal("0")
    worst_pct = Decimal("0")
    for value in equity:
        if value > peak:
            peak = value
        drop = peak - value
        if drop > worst_usd:
            worst_usd = drop
        if peak > 0 and drop > 0:
            pct = drop / peak * 100
            if pct > worst_pct:
                worst_pct = pct
    return worst_usd, float(worst_pct)


def daily_returns(pnls: Sequence[Any], starting_capital: Any) -> list[float]:
    """``r_t = pnl_t / equity_{t-1}``; stops if the account is wiped out."""
    equity = equity_series(pnls, starting_capital)
    returns: list[float] = []
    for i in range(1, len(equity)):
        prev = equity[i - 1]
        if prev <= 0:
            break
        returns.append(float((equity[i] - prev) / prev))
    return returns


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def _sample_stdev(values: Sequence[float]) -> Optional[float]:
    if len(values) < 2:
        return None
    mu = _mean(values)
    return math.sqrt(sum((v - mu) ** 2 for v in values) / (len(values) - 1))


def sharpe_from_returns(returns: Sequence[float], risk_free_rate: float = 0.0) -> Optional[float]:
    """mean(r - rf/252) / stdev(r) * sqrt(252) (sample stdev); None if undefined."""
    if len(returns) < 2:
        return None
    sd = _sample_stdev(returns)
    if not sd:
        return None
    excess = _mean(returns) - risk_free_rate / TRADING_DAYS_PER_YEAR
    return _finite(excess / sd * math.sqrt(TRADING_DAYS_PER_YEAR))


def sortino_from_returns(returns: Sequence[float], risk_free_rate: float = 0.0) -> Optional[float]:
    """mean(r - rf/252) / sqrt(sum(min(0, r - rf/252)^2) / N) * sqrt(252).

    Target downside deviation over all N sessions (not only the losing ones).
    None when there is no downside (undefined) or fewer than two returns.
    """
    if len(returns) < 2:
        return None
    target = risk_free_rate / TRADING_DAYS_PER_YEAR
    excess = [r - target for r in returns]
    downside = math.sqrt(sum(min(0.0, r) ** 2 for r in excess) / len(excess))
    if downside == 0:
        return None
    return _finite(_mean(excess) / downside * math.sqrt(TRADING_DAYS_PER_YEAR))


def volatility_from_returns(returns: Sequence[float]) -> Optional[float]:
    """Annualised volatility of daily returns, in percent (0-100 scale)."""
    sd = _sample_stdev(returns)
    if sd is None:
        return None
    return _finite(sd * math.sqrt(TRADING_DAYS_PER_YEAR) * 100.0)


def cagr_pct_from_span(
    starting_capital: Any, final_equity: Any, first_day: Any, last_day: Any
) -> Optional[float]:
    """Compound annual growth (percent) over the full calendar span of the backtest."""
    start = parse_decimal(starting_capital)
    final = parse_decimal(final_equity)
    d0, d1 = _parse_date(first_day), _parse_date(last_day)
    if start is None or final is None or start <= 0 or d0 is None or d1 is None:
        return None
    years = (d1 - d0).days / _DAYS_PER_YEAR
    if years <= 0:
        return None
    if final <= 0:
        return -100.0
    try:
        growth = (float(final) / float(start)) ** (1.0 / years) - 1.0
    except (OverflowError, ZeroDivisionError, ValueError):
        return None
    return _finite(growth * 100.0)


def calmar_from(cagr_pct: Optional[float], max_drawdown_pct: Optional[float]) -> Optional[float]:
    """CAGR% / MaxDD%; None when either is unknown or there is no drawdown."""
    if cagr_pct is None or not max_drawdown_pct:
        return None
    return _finite(cagr_pct / max_drawdown_pct)


def mar_ratio_from(cagr_pct: Any, max_drawdown_pct: Any) -> Optional[float]:
    """MAR ratio: CAGR % / max drawdown %, both over the whole backtest period.

    Exactly a run's ``cagr_pct`` divided by its ``max_drawdown_pct`` (Calmar's
    arithmetic, :func:`calmar_from`). Unlike ``calmar_ratio`` it never comes
    from the platform. Inputs may be floats, Decimals or numeric strings (stored
    or imported rows). None when either input is unknown or the drawdown is 0
    (no division by zero; never 0 as a stand-in). Drawdowns are magnitudes; a
    legacy negative value is read as its magnitude, so negative CAGR is the
    only source of a negative MAR.
    """
    drawdown = _to_float(max_drawdown_pct)
    return calmar_from(_to_float(cagr_pct), abs(drawdown) if drawdown is not None else None)


def recovery_factor_from(total_pnl: Any, max_drawdown_usd: Any) -> Optional[float]:
    """Net profit / max drawdown dollars; None when there is no drawdown."""
    total = parse_decimal(total_pnl)
    dd = parse_decimal(max_drawdown_usd)
    if total is None or dd is None or dd == 0:
        return None
    return float(total / dd)


# ---------------------------------------------------------------------------
# Trade-list convenience API (kept for callers that only have trades)
# ---------------------------------------------------------------------------


def _trade_day(trade: dict[str, Any]) -> Optional[date]:
    for key in ("session_date", "date", "exit_time", "entry_time"):
        day = _parse_date(trade.get(key))
        if day is not None:
            return day
    return None


def _daily_pnls_from_trades(trades: list[dict[str, Any]]) -> Optional[list[tuple[date, Decimal]]]:
    """Aggregate dated trades into chronological per-day P&L (None if undated)."""
    buckets: dict[date, Decimal] = {}
    for trade in trades or []:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is None:
            continue
        day = _trade_day(trade)
        if day is None:
            return None
        buckets[day] = buckets.get(day, Decimal("0")) + pnl
    return sorted(buckets.items()) if buckets else None


def _chronological(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort trades by their timestamps when every trade has one; else keep order."""
    def key(trade):
        for name in ("exit_time", "entry_time", "session_date", "date"):
            stamp = _parse_datetime(trade.get(name))
            if stamp is not None:
                return stamp
            day = _parse_date(trade.get(name))
            if day is not None:
                return datetime.combine(day, time())
        return None

    keys = [key(t) for t in trades or []]
    if trades and all(k is not None for k in keys):
        return [t for _, t in sorted(zip(keys, trades), key=lambda pair: pair[0])]
    return list(trades or [])


def calculate_max_drawdown(trades: list[dict[str, Any]], starting_capital: Any = DEFAULT_STARTING_CAPITAL) -> Optional[Decimal]:
    """USD magnitude (>= 0) of the deepest drawdown of the cumulative trade P&L."""
    ordered = _chronological(trades)
    pnls = _pnls(ordered)
    if not pnls:
        return None
    usd, _ = max_drawdown_from_pnls(pnls, starting_capital)
    return usd


def calculate_max_drawdown_pct(trades: list[dict[str, Any]], starting_capital: Any = DEFAULT_STARTING_CAPITAL) -> Optional[float]:
    """Max drawdown as a percent of the running equity peak (>= 0)."""
    ordered = _chronological(trades)
    pnls = _pnls(ordered)
    if not pnls:
        return None
    _, pct = max_drawdown_from_pnls(pnls, starting_capital)
    return pct


def calculate_sharpe_ratio(trades: list[dict[str, Any]], risk_free_rate: float = 0.0,
                           starting_capital: Any = DEFAULT_STARTING_CAPITAL) -> Optional[float]:
    """Annualised Sharpe of daily equity returns (trades grouped by session date)."""
    days = _daily_pnls_from_trades(trades)
    if not days:
        return None
    return sharpe_from_returns(daily_returns([p for _, p in days], starting_capital), risk_free_rate)


def calculate_sortino_ratio(trades: list[dict[str, Any]], risk_free_rate: float = 0.0,
                            starting_capital: Any = DEFAULT_STARTING_CAPITAL) -> Optional[float]:
    days = _daily_pnls_from_trades(trades)
    if not days:
        return None
    return sortino_from_returns(daily_returns([p for _, p in days], starting_capital), risk_free_rate)


def calculate_volatility(trades: list[dict[str, Any]], starting_capital: Any = DEFAULT_STARTING_CAPITAL) -> Optional[float]:
    days = _daily_pnls_from_trades(trades)
    if not days:
        return None
    return volatility_from_returns(daily_returns([p for _, p in days], starting_capital))


def calculate_cagr(trades: list[dict[str, Any]], initial_equity: Any = DEFAULT_STARTING_CAPITAL) -> Optional[float]:
    """CAGR (percent) over the dated span of the trades, independent of input order."""
    days = _daily_pnls_from_trades(trades)
    if not days:
        return None
    capital = parse_decimal(initial_equity)
    if capital is None:
        return None
    final = capital + sum((p for _, p in days), Decimal("0"))
    return cagr_pct_from_span(capital, final, days[0][0], days[-1][0])


def calculate_calmar_ratio(trades: list[dict[str, Any]], starting_capital: Any = DEFAULT_STARTING_CAPITAL) -> Optional[float]:
    """CAGR% / MaxDD% (a ratio of percentages, not dollars)."""
    return calmar_from(calculate_cagr(trades, starting_capital), calculate_max_drawdown_pct(trades, starting_capital))


def calculate_seasonality_daily(trades: list[dict[str, Any]]) -> Optional[dict[str, float]]:
    days = _daily_pnls_from_trades(trades)
    if not days:
        return None
    return {d.isoformat(): float(p) for d, p in days}


def calculate_seasonality_weekday(trades: list[dict[str, Any]]) -> Optional[dict[str, float]]:
    days = _daily_pnls_from_trades(trades)
    if not days:
        return None
    return _weekday_buckets(days)


def _weekday_buckets(days: Iterable[tuple[date, Decimal]]) -> Optional[dict[str, float]]:
    names = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
    buckets: dict[str, Decimal] = {n: Decimal("0") for n in names[:5]}
    seen = False
    for day, pnl in days:
        seen = True
        name = names[day.weekday()]
        buckets[name] = buckets.get(name, Decimal("0")) + pnl
    return {k: float(v) for k, v in buckets.items()} if seen else None


def _trade_statistics(rows: list[dict[str, Any]], starting_capital: Any) -> dict[str, Any]:
    """Count/average/extreme/streak statistics over chronological P&L rows."""
    count = calculate_trade_count(rows)
    return {
        "trade_count": count,
        "winning_trades": calculate_winning_trades(rows),
        "losing_trades": calculate_losing_trades(rows),
        "breakeven_trades": calculate_breakeven_trades(rows),
        "win_rate": calculate_win_rate(rows),
        "avg_trade_pnl": calculate_avg_trade_pnl(rows),
        "expectancy": calculate_expectancy(rows),
        "largest_win": calculate_largest_win(rows),
        "largest_loss": calculate_largest_loss(rows),
        "avg_winning_trade": calculate_avg_winning_trade(rows),
        "avg_losing_trade": calculate_avg_losing_trade(rows),
        "profit_factor": calculate_profit_factor(rows),
        "consecutive_wins": calculate_consecutive_wins(rows),
        "consecutive_losses": calculate_consecutive_losses(rows),
        "largest_trade_pct": calculate_largest_trade_pct(rows, starting_capital),
    }


def calculate_all_metrics(trades: list[dict[str, Any]], starting_capital: Any = None) -> dict[str, Any]:
    """Every metric derivable from a list of realized trades alone.

    Equity-based metrics group dated trades by session; without dates they are
    None. Prefer :func:`compute_run_metrics` when platform session rows exist.
    """
    return compute_run_metrics(platform_metrics={}, days=[], trades=trades,
                               starting_capital=starting_capital)


# ---------------------------------------------------------------------------
# Platform payload -> run metrics
# ---------------------------------------------------------------------------

_PLATFORM_KEYS: dict[str, tuple[str, ...]] = {
    "starting_capital": ("starting_capital", "initial_capital", "starting_nlv", "initial_nlv", "start_nlv"),
    "final_equity": ("ending_nlv", "final_nlv", "final_equity", "ending_equity"),
    "total_return": ("total_return",),
    "cagr": ("cagr",),
    "sharpe": ("sharpe_annualized", "sharpe_ratio", "sharpe"),
    "sortino": ("sortino_annualized", "sortino_ratio", "sortino"),
    "calmar": ("calmar", "calmar_ratio"),
    "win_rate": ("win_rate",),
    "profit_factor": ("profit_factor",),
    "max_drawdown_frac": ("max_drawdown",),
    "max_drawdown_amount": ("max_drawdown_amount",),
    "fees": ("fees", "total_fees", "commissions", "total_commissions"),
    "best_day": ("best_day",),
    "worst_day": ("worst_day",),
    "win_streak": ("longest_win_streak",),
    "loss_streak": ("longest_loss_streak",),
    "n_trading_days": ("n_trading_days",),
    "total_pnl": ("total_pnl",),
    "net_pnl": ("net_pnl",),
    "gross_pnl": ("gross_pnl",),
}


def map_platform_metrics(raw: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Pick the platform's metric fields by name into typed values.

    Unknown keys are not passed through (no collisions with our columns); the
    raw payload is persisted verbatim elsewhere. Null or nested values are skipped.
    Fractions stay fractions here; callers convert with :func:`fraction_to_pct`.
    """
    out: dict[str, Any] = {}
    if not isinstance(raw, dict):
        return out
    for name, keys in _PLATFORM_KEYS.items():
        for key in keys:
            if key in raw:
                value = parse_decimal(raw[key])
                if value is not None:
                    out[name] = value
                    break
    return out


# ---------------------------------------------------------------------------
# Platform payload -> backtest window (run metadata, not a metric)
# ---------------------------------------------------------------------------

#: Run columns describing the platform's backtest window, as stored per run
#: (``backtest_runs``) and served by the runs API:
#:
#: * ``window_from`` / ``window_to``: first / last session of the window the
#:   platform backtested (ISO dates). The app sends no date range, so this is
#:   "every session the platform had" on the day the run completed; the
#:   platform's window grows daily, so runs completed on different days can end
#:   on different sessions.
#: * ``window_label``: the platform's name for the window ("all trading sessions").
#: * ``window_sessions``: the platform's ``total_sessions``, i.e. sessions in
#:   the window. Not ``session_count``, which counts the day rows the
#:   metrics were computed from (normally equal).
#: * ``slippage_setting``: the platform's slippage setting, as sent ("0.05").
#:
#: Null means unknown (runs stored without a raw payload, payloads that carry
#: no window, failed runs).
WINDOW_COLUMNS: tuple[str, ...] = (
    "window_from", "window_to", "window_label", "window_sessions", "slippage_setting",
)


def _iso_day(value: Any) -> Optional[str]:
    day = _parse_date(value) if not isinstance(value, (bool, int, float, dict, list)) else None
    return day.isoformat() if day else None


def _short_text(value: Any, limit: int = 200) -> Optional[str]:
    if isinstance(value, bool) or value is None or isinstance(value, (dict, list)):
        return None
    text = str(value).strip()
    return text[:limit] or None


def normalise_window(fields: Optional[dict[str, Any]]) -> dict[str, Any]:
    """The :data:`WINDOW_COLUMNS` of ``fields``, typed (unusable values -> None).

    Dates become ``YYYY-MM-DD`` (a timestamp keeps its date part), the session
    count a non-negative int (a fractional count such as 10.7 is unusable, not
    truncated; 1049.0 is 1049), label and slippage short text.
    """
    fields = fields if isinstance(fields, dict) else {}
    sessions = fields.get("window_sessions")
    parsed = None if isinstance(sessions, bool) else parse_decimal(sessions)
    whole = parsed is not None and parsed >= 0 and parsed == parsed.to_integral_value()
    return {
        "window_from": _iso_day(fields.get("window_from")),
        "window_to": _iso_day(fields.get("window_to")),
        "window_label": _short_text(fields.get("window_label")),
        "window_sessions": int(parsed) if whole else None,
        "slippage_setting": _short_text(fields.get("slippage_setting"), 40),
    }


def backtest_window(raw: Any) -> dict[str, Any]:
    """The backtest window a raw results payload describes (:data:`WINDOW_COLUMNS`).

    Reads the snapshot (``{"snapshot": {...}}``) and falls back to the top
    level (the older flat shape), like ``parse_preview_payload``. Per field:
    ``window_from`` / ``window_to``, else the payload's ``date_from`` /
    ``date_to``, else the first / last of ``session_dates``;
    ``window_sessions`` is ``total_sessions``, else the number of
    ``session_dates``. Every field is None when the payload does not carry it.
    """
    body = raw if isinstance(raw, dict) else {}
    snapshot = body.get("snapshot") if isinstance(body.get("snapshot"), dict) else {}

    def pick(*keys: str) -> Any:
        for source in (snapshot, body):
            for key in keys:
                value = source.get(key)
                if value not in (None, ""):
                    return value
        return None

    dates = pick("session_dates")
    days = sorted(d for d in (_iso_day(v) for v in dates) if d) if isinstance(dates, list) else []
    window = normalise_window({
        "window_from": pick("window_from", "date_from"),
        "window_to": pick("window_to", "date_to"),
        "window_label": pick("window_label"),
        "window_sessions": pick("total_sessions"),
        "slippage_setting": pick("slippage_setting"),
    })
    if days:
        window["window_from"] = window["window_from"] or days[0]
        window["window_to"] = window["window_to"] or days[-1]
        if window["window_sessions"] is None:
            window["window_sessions"] = len(days)
    return window


def _resolve_session_pnl(row: dict[str, Any]) -> tuple[Optional[Decimal], Optional[str]]:
    net = parse_decimal(row.get("net_pnl"))
    if net is not None:
        return net, "net_pnl"
    pnl = parse_decimal(row.get("pnl"))
    if pnl is not None:
        return pnl, "pnl"
    gross = parse_decimal(row.get("gross_pnl"))
    fees = _first_decimal(row, ("fees", "commissions", "commission"))
    if gross is not None and fees is not None:
        return gross - abs(fees), "gross_pnl-fees"
    return None, None


def _first_decimal(row: dict[str, Any], keys: Sequence[str]) -> Optional[Decimal]:
    for key in keys:
        value = parse_decimal(row.get(key))
        if value is not None:
            return value
    return None


def extract_sessions(
    days: Optional[Sequence[dict[str, Any]]],
    equity_curve: Optional[Sequence[dict[str, Any]]] = None,
    starting_capital: Any = None,
) -> list[dict[str, Any]]:
    """Normalise platform day rows into chronological session records.

    Each record: ``date`` (ISO string or None), ``pnl`` (net Decimal or None),
    ``gross``, ``fees``, ``nlv``, ``num_filled``, ``num_orders``. Net P&L comes
    from ``net_pnl`` (or ``pnl``), else ``gross_pnl - fees``, else the change in
    the platform's end-of-session NLV. Gross P&L is never used as net.
    """
    sessions: list[dict[str, Any]] = []
    for row in days or []:
        if not isinstance(row, dict):
            continue
        pnl, _ = _resolve_session_pnl(row)
        day = _parse_date(row.get("date") or row.get("session_date") or row.get("day"))
        sessions.append({
            "date": day.isoformat() if day else None,
            "pnl": pnl,
            "gross": parse_decimal(row.get("gross_pnl")),
            "fees": _first_decimal(row, ("fees", "commissions", "commission")),
            "nlv": _first_decimal(row, ("nlv", "ending_nlv", "equity")),
            "num_filled": _to_int(row.get("num_filled")),
            "num_orders": _to_int(row.get("num_orders")),
        })

    curve_nlv: dict[str, Decimal] = {}
    for point in equity_curve or []:
        if not isinstance(point, dict):
            continue
        day = _parse_date(point.get("date") or point.get("session_date") or point.get("t"))
        nlv = _first_decimal(point, ("nlv", "equity", "value"))
        if day is not None and nlv is not None:
            curve_nlv[day.isoformat()] = nlv
    if curve_nlv:
        if sessions:
            for s in sessions:
                if s["nlv"] is None and s["date"] in curve_nlv:
                    s["nlv"] = curve_nlv[s["date"]]
        else:
            sessions = [
                {"date": d, "pnl": None, "gross": None, "fees": None, "nlv": v,
                 "num_filled": None, "num_orders": None}
                for d, v in curve_nlv.items()
            ]

    sessions.sort(key=lambda s: (s["date"] is None, s["date"] or ""))

    prev = parse_decimal(starting_capital)
    for s in sessions:
        if s["pnl"] is None and s["nlv"] is not None and prev is not None:
            s["pnl"] = s["nlv"] - prev
        if s["nlv"] is not None:
            prev = s["nlv"]
        elif prev is not None and s["pnl"] is not None:
            prev = prev + s["pnl"]
        else:
            prev = None
    return sessions


def _realized_trades(trades: Optional[Sequence[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Per-trade records with a realized P&L field (order fills are not trades)."""
    out = []
    for trade in trades or []:
        if not isinstance(trade, dict):
            continue
        pnl = _first_decimal(trade, ("pnl", "realized_pnl", "realized_pl", "net_pnl", "profit"))
        if pnl is None:
            continue
        row = dict(trade)
        row["pnl"] = pnl
        out.append(row)
    return out


def compute_run_metrics(
    *,
    platform_metrics: Optional[dict[str, Any]] = None,
    days: Optional[Sequence[dict[str, Any]]] = None,
    trades: Optional[Sequence[dict[str, Any]]] = None,
    equity_curve: Optional[Sequence[dict[str, Any]]] = None,
    starting_capital: Any = None,
) -> dict[str, Any]:
    """Compute the persisted metric set for one backtest.

    Args:
        platform_metrics: ``results.metrics`` from the platform snapshot.
        days: ``results.days`` rows (one per backtest session).
        trades: per-trade records; only rows with a realized P&L are used.
        equity_curve: ``results.equity_curve`` points (``date`` + ``nlv``), if any.
        starting_capital: explicit capital (overrides anything in the payload).

    Returns a dict keyed by DB column names plus ``equity_curve`` (per-session
    points, see :class:`backend.models.EquityPoint`), ``warnings`` (list of
    strings), ``stats_basis`` and ``metrics_version``.
    """
    pm = map_platform_metrics(platform_metrics)
    warnings: list[str] = []
    final_equity = pm.get("final_equity")
    total_return = pm.get("total_return")

    # --- starting capital --------------------------------------------------
    start = parse_decimal(starting_capital)
    if start is None:
        start = pm.get("starting_capital")
    if start is None:
        probe = extract_sessions(days, equity_curve, None)
        if probe and final_equity is not None and all(s["pnl"] is not None for s in probe):
            start = final_equity - sum((s["pnl"] for s in probe), Decimal("0"))
            warnings.append("starting_capital not reported by the platform; derived as ending NLV minus the sum of session P&L.")
        elif final_equity is not None and total_return is not None and total_return != -1:
            start = (final_equity / (1 + total_return)).quantize(Decimal("1"))
            warnings.append("starting_capital not reported by the platform; derived from ending NLV and total return.")
    if start is None:
        start = DEFAULT_STARTING_CAPITAL
        warnings.append("starting_capital unknown; assumed $100,000 for percentage and ratio metrics.")

    sessions = extract_sessions(days, equity_curve, start)
    complete = bool(sessions) and all(s["pnl"] is not None for s in sessions)
    if sessions and not complete:
        missing = sum(1 for s in sessions if s["pnl"] is None)
        warnings.append(f"{missing} of {len(sessions)} sessions have no net P&L; equity-based metrics are unavailable.")
    if complete and any(s["date"] is None for s in sessions):
        warnings.append("Some sessions have no date; CAGR and weekday seasonality are unavailable.")

    realized = _chronological(_realized_trades(trades))

    # Trade-only callers: aggregate dated trades into sessions for the equity metrics.
    if not sessions and realized:
        by_day = _daily_pnls_from_trades(realized)
        if by_day:
            sessions = [
                {"date": d.isoformat(), "pnl": p, "gross": None, "fees": None, "nlv": None,
                 "num_filled": None, "num_orders": None}
                for d, p in by_day
            ]
            complete = True

    session_pnls = [s["pnl"] for s in sessions] if complete else []
    session_sum = sum(session_pnls, Decimal("0")) if complete else None

    # --- totals ------------------------------------------------------------
    # total_pnl: the platform's own figure, else its account change (ending NLV
    # minus starting capital, exact Decimal), else the sum of session net P&L.
    total_pnl = pm.get("total_pnl")
    if total_pnl is None and final_equity is not None:
        total_pnl = final_equity - start
    if total_pnl is None and session_sum is not None:
        total_pnl = session_sum
    if total_pnl is None and pm.get("net_pnl") is not None:
        total_pnl = pm["net_pnl"]
    if total_pnl is None and realized:
        total_pnl = calculate_total_pnl(realized)
    if session_sum is not None and total_pnl is not None and abs(session_sum - total_pnl) > _CENT:
        warnings.append(
            f"P&L reconciliation mismatch: sum of session net P&L is {session_sum} "
            f"but the platform's total P&L is {total_pnl}."
        )

    all_gross = bool(sessions) and all(s["gross"] is not None for s in sessions)
    all_fees = bool(sessions) and all(s["fees"] is not None for s in sessions)

    fees = pm.get("fees")
    if fees is not None:
        fees = abs(fees)
    elif all_fees:
        fees = sum((abs(s["fees"]) for s in sessions), Decimal("0"))
    elif realized and calculate_total_commissions(realized) is not None:
        fees = calculate_total_commissions(realized)

    # Session P&L is net of fees whichever field it came from (net_pnl, gross
    # minus fees, or the change in NLV), so a complete series gives net P&L.
    net_pnl = pm.get("net_pnl")
    if net_pnl is None and session_sum is not None:
        net_pnl = session_sum
    if net_pnl is None and realized and calculate_net_pnl(realized) is not None:
        net_pnl = calculate_net_pnl(realized)
    if net_pnl is None and total_pnl is not None and fees is not None:
        # NLV-based P&L is after fees; with fees known the net figure is total_pnl.
        net_pnl = total_pnl

    gross_pnl = pm.get("gross_pnl")
    if gross_pnl is None and all_gross:
        gross_pnl = sum((s["gross"] for s in sessions), Decimal("0"))
    if gross_pnl is None and realized and calculate_gross_pnl(realized) is not None:
        gross_pnl = calculate_gross_pnl(realized)
    if gross_pnl is None and net_pnl is not None and fees is not None:
        gross_pnl = net_pnl + fees
    if fees is None and gross_pnl is not None and net_pnl is not None:
        fees = gross_pnl - net_pnl

    if final_equity is None and total_pnl is not None:
        final_equity = start + total_pnl

    # --- equity-based metrics ----------------------------------------------
    max_dd_usd: Optional[Decimal] = None
    max_dd_pct: Optional[float] = None
    returns: list[float] = []
    if complete:
        max_dd_usd, max_dd_pct = max_drawdown_from_pnls(session_pnls, start)
        returns = daily_returns(session_pnls, start)
    else:
        if pm.get("max_drawdown_amount") is not None:
            max_dd_usd = abs(pm["max_drawdown_amount"])
        if pm.get("max_drawdown_frac") is not None:
            max_dd_pct = float(abs(pm["max_drawdown_frac"]) * 100)
        if max_dd_usd is not None or max_dd_pct is not None:
            warnings.append("No complete per-session series; drawdown taken from the platform's summary figures.")

    sharpe = _to_float(pm.get("sharpe")) if pm.get("sharpe") is not None else sharpe_from_returns(returns)
    sortino = _to_float(pm.get("sortino")) if pm.get("sortino") is not None else sortino_from_returns(returns)
    volatility = volatility_from_returns(returns) if returns else None

    dated = [s for s in sessions if s["date"]] if complete else []
    if pm.get("cagr") is not None:
        cagr_pct = fraction_to_pct(pm["cagr"])
    elif dated and final_equity is not None:
        cagr_pct = cagr_pct_from_span(start, final_equity, dated[0]["date"], dated[-1]["date"])
    else:
        cagr_pct = None

    calmar = _to_float(pm.get("calmar")) if pm.get("calmar") is not None else calmar_from(cagr_pct, max_dd_pct)
    recovery = recovery_factor_from(total_pnl, max_dd_usd)

    if total_return is not None:
        total_return_pct = fraction_to_pct(total_return)
    elif total_pnl is not None and start:
        total_return_pct = float(total_pnl / start * 100)
    else:
        total_return_pct = None

    known_days = [s["pnl"] for s in sessions if s["pnl"] is not None]
    best_day = pm.get("best_day") if pm.get("best_day") is not None else (max(known_days) if known_days else None)
    worst_day = pm.get("worst_day") if pm.get("worst_day") is not None else (min(known_days) if known_days else None)

    # --- trade / session statistics ----------------------------------------
    if realized:
        stats_basis = "trade"
        rows = realized
    else:
        stats_basis = "session"
        rows = []
        for s in sessions:
            traded = (s["num_filled"] > 0) if s["num_filled"] is not None else (s["pnl"] is not None and s["pnl"] != 0)
            if traded:
                if s["pnl"] is None:
                    continue
                rows.append({"pnl": s["pnl"], "date": s["date"]})
        if any(s["num_filled"] is not None and s["num_filled"] > 0 and s["pnl"] is None for s in sessions):
            warnings.append("Some traded sessions have no net P&L and are excluded from trade statistics.")
    stats = _trade_statistics(rows, start)

    if stats_basis == "session":
        if pm.get("win_rate") is not None:
            stats["win_rate"] = fraction_to_pct(pm["win_rate"])
        if pm.get("profit_factor") is not None:
            stats["profit_factor"] = _to_float(pm["profit_factor"])
        if pm.get("win_streak") is not None:
            stats["consecutive_wins"] = _to_int(pm["win_streak"])
        if pm.get("loss_streak") is not None:
            stats["consecutive_losses"] = _to_int(pm["loss_streak"])

    fills = [s["num_filled"] for s in sessions if s["num_filled"] is not None]
    fills_count = sum(fills) if fills else None

    session_count = len(sessions) if sessions else _to_int(pm.get("n_trading_days"))

    # --- seasonality & equity curve ----------------------------------------
    seasonality_daily = None
    seasonality_weekday = None
    if complete:
        daily_pairs = [(_parse_date(s["date"]), s["pnl"]) for s in sessions if s["date"]]
        traded_pairs = [(d, p) for d, p in daily_pairs if d is not None and p != 0]
        seasonality_daily = {d.isoformat(): float(p) for d, p in traded_pairs} or None
        seasonality_weekday = _weekday_buckets((d, p) for d, p in daily_pairs if d is not None)
    curve = None
    if complete:
        curve = []
        cumulative = Decimal("0")
        for s in sessions:
            cumulative += s["pnl"]
            curve.append({
                "date": s["date"],
                "pnl": float(s["pnl"]),
                "cum_pnl": float(cumulative),
                "equity": float(start + cumulative),
                "num_filled": s["num_filled"],
            })

    return {
        "total_pnl": total_pnl,
        "net_pnl": net_pnl,
        "gross_pnl": gross_pnl,
        "total_commissions": fees,
        "starting_capital": start,
        "final_equity": final_equity,
        "total_return_pct": total_return_pct,
        "cagr_pct": cagr_pct,
        "max_drawdown": max_dd_usd,
        "max_drawdown_pct": max_dd_pct,
        "sharpe_ratio": sharpe,
        "sortino_ratio": sortino,
        "volatility": volatility,
        "calmar_ratio": calmar,
        "mar_ratio": mar_ratio_from(cagr_pct, max_dd_pct),
        "recovery_factor": recovery,
        "best_day": best_day,
        "worst_day": worst_day,
        **stats,
        "stats_basis": stats_basis,
        "fills_count": fills_count,
        "session_count": session_count,
        "avg_holding_time_minutes": calculate_avg_holding_time_minutes(realized) if realized else None,
        "seasonality_hourly": calculate_seasonality_hourly(realized) if realized else None,
        "seasonality_daily": seasonality_daily,
        "seasonality_weekday": seasonality_weekday,
        "equity_curve": curve,
        "warnings": warnings,
        "metrics_version": METRICS_VERSION,
    }
