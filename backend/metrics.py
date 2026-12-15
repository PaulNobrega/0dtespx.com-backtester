"""Decimal-safe metrics calculation for backtest results.

All monetary values use Decimal to avoid floating-point precision issues.
No NaN or Infinity values - use None instead.
"""

from __future__ import annotations

import math
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Optional


def parse_decimal(value: Any, default: Optional[Decimal] = None) -> Optional[Decimal]:
    """Parse a value to Decimal safely.
    
    Returns None for NaN, Infinity, or invalid values.
    """
    if value is None:
        return default
    
    try:
        # Handle float/int
        if isinstance(value, (int, float)):
            if math.isnan(value) or math.isinf(value):
                return default
            return Decimal(str(value))
        
        # Handle string
        if isinstance(value, str):
            value = value.strip()
            if not value:
                return default
            return Decimal(value)
        
        # Handle Decimal
        if isinstance(value, Decimal):
            if value.is_nan() or value.is_infinite():
                return default
            return value
        
        return default
        
    except (InvalidOperation, ValueError, TypeError):
        return default


def calculate_total_pnl(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Calculate total P&L from trade list."""
    if not trades:
        return None
    
    total = Decimal("0")
    for trade in trades:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is not None:
            total += pnl
    
    return total


def calculate_gross_pnl(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Calculate gross P&L (before commissions)."""
    if not trades:
        return None
    
    total = Decimal("0")
    for trade in trades:
        pnl = parse_decimal(trade.get("gross_pnl"))
        if pnl is not None:
            total += pnl
    
    return total


def calculate_net_pnl(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Calculate net P&L (after commissions)."""
    if not trades:
        return None
    
    total = Decimal("0")
    for trade in trades:
        pnl = parse_decimal(trade.get("net_pnl"))
        if pnl is not None:
            total += pnl
    
    return total


def calculate_total_commissions(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Calculate total commissions paid."""
    if not trades:
        return None
    
    total = Decimal("0")
    for trade in trades:
        commission = parse_decimal(trade.get("commission"))
        if commission is not None:
            total += abs(commission)  # Commissions are costs
    
    return total


def calculate_trade_count(trades: list[dict[str, Any]]) -> int:
    """Count total number of trades."""
    return len(trades)


def calculate_winning_trades(trades: list[dict[str, Any]]) -> int:
    """Count winning trades."""
    count = 0
    for trade in trades:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is not None and pnl > Decimal("0"):
            count += 1
    return count


def calculate_losing_trades(trades: list[dict[str, Any]]) -> int:
    """Count losing trades."""
    count = 0
    for trade in trades:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is not None and pnl < Decimal("0"):
            count += 1
    return count


def calculate_win_rate(trades: list[dict[str, Any]]) -> Optional[float]:
    """Calculate win rate as percentage (0-100)."""
    if not trades:
        return None
    
    wins = calculate_winning_trades(trades)
    total = len(trades)
    
    if total == 0:
        return None
    
    return (wins / total) * 100.0


def calculate_avg_trade_pnl(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Calculate average P&L per trade."""
    if not trades:
        return None
    
    total = calculate_total_pnl(trades)
    if total is None:
        return None
    
    count = len(trades)
    if count == 0:
        return None
    
    return total / Decimal(count)


def calculate_largest_win(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Find largest single trade profit."""
    largest = None
    
    for trade in trades:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is not None:
            if largest is None or pnl > largest:
                largest = pnl
    
    return largest


def calculate_largest_loss(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Find largest single trade loss."""
    largest = None
    
    for trade in trades:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is not None and pnl < Decimal("0"):
            if largest is None or pnl < largest:
                largest = pnl
    
    return largest


def calculate_profit_factor(trades: list[dict[str, Any]]) -> Optional[float]:
    """Calculate profit factor (gross wins / gross losses)."""
    if not trades:
        return None
    
    gross_wins = Decimal("0")
    gross_losses = Decimal("0")
    
    for trade in trades:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is None:
            continue
        
        if pnl > Decimal("0"):
            gross_wins += pnl
        elif pnl < Decimal("0"):
            gross_losses += abs(pnl)
    
    if gross_losses == Decimal("0"):
        # No losing trades: report a large finite factor (never Infinity, which
        # JSON serialization and the API reject).
        return 999.0 if gross_wins > Decimal("0") else None
    
    return float(gross_wins / gross_losses)


def calculate_expectancy(trades: list[dict[str, Any]]) -> Optional[float]:
    """Calculate expectancy per trade."""
    avg_pnl = calculate_avg_trade_pnl(trades)
    if avg_pnl is None:
        return None
    
    return float(avg_pnl)


def calculate_max_drawdown(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Calculate maximum drawdown in dollars."""
    if not trades:
        return None
    
    # Sort trades by time
    sorted_trades = sorted(trades, key=lambda t: t.get("entry_time", ""))
    
    cumulative = Decimal("0")
    peak = Decimal("0")
    max_dd = Decimal("0")
    
    for trade in sorted_trades:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is None:
            continue
        
        cumulative += pnl
        
        if cumulative > peak:
            peak = cumulative
        
        drawdown = peak - cumulative
        if drawdown > max_dd:
            max_dd = drawdown
    
    return -max_dd if max_dd > Decimal("0") else None


def calculate_max_drawdown_pct(trades: list[dict[str, Any]]) -> Optional[float]:
    """Calculate maximum drawdown as percentage."""
    if not trades:
        return None
    
    sorted_trades = sorted(trades, key=lambda t: t.get("entry_time", ""))
    
    cumulative = Decimal("0")
    peak = Decimal("0")
    max_dd_pct = Decimal("0")
    
    for trade in sorted_trades:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is None:
            continue
        
        cumulative += pnl
        
        if cumulative > peak:
            peak = cumulative
        
        if peak > Decimal("0"):
            drawdown_pct = (peak - cumulative) / peak * Decimal("100")
            if drawdown_pct > max_dd_pct:
                max_dd_pct = drawdown_pct
    
    return float(max_dd_pct) if max_dd_pct > Decimal("0") else None


def calculate_sharpe_ratio(trades: list[dict[str, Any]], risk_free_rate: float = 0.0) -> Optional[float]:
    """Calculate Sharpe ratio (annualized)."""
    if len(trades) < 2:
        return None
    
    pnls = []
    for trade in trades:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is not None:
            pnls.append(float(pnl))
    
    if len(pnls) < 2:
        return None
    
    # Calculate returns
    returns = []
    for i in range(1, len(pnls)):
        ret = (pnls[i] - pnls[i-1]) / abs(pnls[i-1]) if pnls[i-1] != 0 else 0
        returns.append(ret)

    if len(returns) < 2:
        return None

    mean_return = sum(returns) / len(returns)
    std_return = (sum((r - mean_return) ** 2 for r in returns) / (len(returns) - 1)) ** 0.5
    
    if std_return == 0:
        return None
    
    # Annualize (assuming daily returns, 252 trading days)
    sharpe = (mean_return - risk_free_rate / 252) / std_return * (252 ** 0.5)
    
    return sharpe


def calculate_sortino_ratio(trades: list[dict[str, Any]], risk_free_rate: float = 0.0) -> Optional[float]:
    """Calculate Sortino ratio (uses downside deviation)."""
    if len(trades) < 2:
        return None
    
    pnls = []
    for trade in trades:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is not None:
            pnls.append(float(pnl))
    
    if len(pnls) < 2:
        return None
    
    returns = []
    for i in range(1, len(pnls)):
        ret = (pnls[i] - pnls[i-1]) / abs(pnls[i-1]) if pnls[i-1] != 0 else 0
        returns.append(ret)
    
    if len(returns) < 2:
        return None

    mean_return = sum(returns) / len(returns)

    # Downside deviation (only negative returns)
    negative_returns = [r for r in returns if r < 0]
    if not negative_returns:
        return None
    
    downside_dev = (sum(r ** 2 for r in negative_returns) / len(negative_returns)) ** 0.5
    
    if downside_dev == 0:
        return None
    
    sortino = (mean_return - risk_free_rate / 252) / downside_dev * (252 ** 0.5)
    # A positive Sortino of infinity is unusable downstream (NaN/Inf guard).
    if math.isnan(sortino) or math.isinf(sortino):
        return None
    return sortino


def calculate_volatility(trades: list[dict[str, Any]]) -> Optional[float]:
    """Calculate volatility (standard deviation of returns)."""
    if len(trades) < 2:
        return None
    
    pnls = []
    for trade in trades:
        pnl = parse_decimal(trade.get("pnl"))
        if pnl is not None:
            pnls.append(float(pnl))
    
    if len(pnls) < 2:
        return None
    
    returns = []
    for i in range(1, len(pnls)):
        ret = (pnls[i] - pnls[i-1]) / abs(pnls[i-1]) if pnls[i-1] != 0 else 0
        returns.append(ret)
    
    if not returns:
        return None
    
    mean_return = sum(returns) / len(returns)
    variance = sum((r - mean_return) ** 2 for r in returns) / len(returns)
    
    return variance ** 0.5


def calculate_avg_holding_time_minutes(trades: list[dict[str, Any]]) -> Optional[float]:
    """Calculate average holding time in minutes."""
    if not trades:
        return None
    
    total_minutes = Decimal("0")
    count = 0
    
    for trade in trades:
        entry_time = trade.get("entry_time")
        exit_time = trade.get("exit_time")
        
        if entry_time and exit_time:
            try:
                entry = datetime.fromisoformat(entry_time)
                exit = datetime.fromisoformat(exit_time)
                minutes = (exit - entry).total_seconds() / 60
                total_minutes += Decimal(str(minutes))
                count += 1
            except (ValueError, TypeError):
                continue
    
    if count == 0:
        return None
    
    return float(total_minutes / Decimal(count))


def calculate_avg_winning_trade(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Calculate average winning trade P&L."""
    wins = [t for t in trades if (pnl := parse_decimal(t.get("pnl"))) is not None and pnl > Decimal("0")]
    
    if not wins:
        return None
    
    total = sum((pnl for t in wins if (pnl := parse_decimal(t.get("pnl"))) is not None))
    
    return total / Decimal(len(wins))


def calculate_avg_losing_trade(trades: list[dict[str, Any]]) -> Optional[Decimal]:
    """Calculate average losing trade P&L."""
    losses = [t for t in trades if (pnl := parse_decimal(t.get("pnl"))) is not None and pnl < Decimal("0")]
    
    if not losses:
        return None
    
    total = sum((pnl for t in losses if (pnl := parse_decimal(t.get("pnl"))) is not None))
    
    return total / Decimal(len(losses))


def calculate_consecutive_wins(trades: list[dict[str, Any]]) -> int:
    """Calculate longest streak of consecutive wins."""
    max_streak = 0
    current_streak = 0
    
    for trade in trades:
        pnl = parse_decimal(trade.get("pnl"))
        
        if pnl is not None and pnl > Decimal("0"):
            current_streak += 1
            max_streak = max(max_streak, current_streak)
        else:
            current_streak = 0
    
    return max_streak


def calculate_consecutive_losses(trades: list[dict[str, Any]]) -> int:
    """Calculate longest streak of consecutive losses."""
    max_streak = 0
    current_streak = 0
    
    for trade in trades:
        pnl = parse_decimal(trade.get("pnl"))
        
        if pnl is not None and pnl < Decimal("0"):
            current_streak += 1
            max_streak = max(max_streak, current_streak)
        else:
            current_streak = 0
    
    return max_streak


def calculate_largest_trade_pct(trades: list[dict[str, Any]]) -> Optional[float]:
    """Calculate largest single trade as percentage of account."""
    if not trades:
        return None
    
    # Assume account size of $100,000 (adjust as needed)
    account_size = Decimal("100000")
    
    largest = calculate_largest_win(trades)
    if largest is None:
        largest = calculate_largest_loss(trades)
    
    if largest is None:
        return None
    
    return float(abs(largest) / account_size * 100)


def calculate_calmar_ratio(trades: list[dict[str, Any]]) -> Optional[float]:
    """Calculate Calmar ratio (annual return / max drawdown)."""
    total_pnl = calculate_total_pnl(trades)
    max_dd = calculate_max_drawdown(trades)
    
    if total_pnl is None or max_dd is None or max_dd == Decimal("0"):
        return None
    
    # Assume annual return (adjust based on actual period)
    annual_return = total_pnl  # Simplified
    
    return float(annual_return / abs(max_dd))


def calculate_seasonality_hourly(trades: list[dict[str, Any]]) -> dict[str, float]:
    """Calculate P&L by hour of day."""
    hourly_pnl: dict[str, Decimal] = {}
    
    for trade in trades:
        entry_time = trade.get("entry_time")
        pnl = parse_decimal(trade.get("pnl"))
        
        if entry_time and pnl is not None:
            try:
                dt = datetime.fromisoformat(entry_time)
                hour_key = f"{dt.hour:02d}:00"
                
                if hour_key not in hourly_pnl:
                    hourly_pnl[hour_key] = Decimal("0")
                hourly_pnl[hour_key] += pnl
            except (ValueError, TypeError):
                continue
    
    return {k: float(v) for k, v in sorted(hourly_pnl.items())}


def calculate_seasonality_daily(trades: list[dict[str, Any]]) -> dict[str, float]:
    """Calculate P&L by day of month."""
    daily_pnl: dict[str, Decimal] = {}
    
    for trade in trades:
        entry_time = trade.get("entry_time")
        pnl = parse_decimal(trade.get("pnl"))
        
        if entry_time and pnl is not None:
            try:
                dt = datetime.fromisoformat(entry_time)
                day_key = dt.strftime("%Y-%m-%d")
                
                if day_key not in daily_pnl:
                    daily_pnl[day_key] = Decimal("0")
                daily_pnl[day_key] += pnl
            except (ValueError, TypeError):
                continue
    
    return {k: float(v) for k, v in sorted(daily_pnl.items())}


def calculate_seasonality_weekday(trades: list[dict[str, Any]]) -> dict[str, float]:
    """Calculate P&L by day of week."""
    weekday_pnl: dict[str, Decimal] = {
        "Monday": Decimal("0"),
        "Tuesday": Decimal("0"),
        "Wednesday": Decimal("0"),
        "Thursday": Decimal("0"),
        "Friday": Decimal("0"),
    }
    
    for trade in trades:
        entry_time = trade.get("entry_time")
        pnl = parse_decimal(trade.get("pnl"))
        
        if entry_time and pnl is not None:
            try:
                dt = datetime.fromisoformat(entry_time)
                day_name = dt.strftime("%A")
                
                if day_name in weekday_pnl:
                    weekday_pnl[day_name] += pnl
            except (ValueError, TypeError):
                continue
    
    return {k: float(v) for k, v in weekday_pnl.items()}


def calculate_cagr(trades: list[dict[str, Any]], initial_equity: float = 100_000.0) -> Optional[float]:
    """Annualised compound growth from the equity curve.

    Uses the first and last trade timestamps to measure elapsed time; falls back
    to a per-trade annualisation when timestamps are missing. Returns a percent.
    """
    if not trades or len(trades) < 2:
        return None

    timed = [t for t in trades if t.get("entry_time")]
    total = calculate_total_pnl(trades)
    if total is None or initial_equity <= 0:
        return None

    start = _parse_ts(trades[0].get("entry_time"))
    end = _parse_ts(trades[-1].get("entry_time"))
    years = None
    if start and end and end > start:
        years = (end - start).total_seconds() / (365.25 * 86400)

    if not years or years <= 0:
        # No usable clock span: assume ~250 trades per year for the net stance.
        years = max(len(trades), 1) / 250.0

    final = initial_equity + float(total)
    if final <= 0:
        return -100.0
    try:
        cagr = ((final / initial_equity) ** (1.0 / years)) - 1.0
    except (ZeroDivisionError, ValueError):
        return None
    if math.isnan(cagr) or math.isinf(cagr):
        return None
    return float(cagr) * 100.0


def _parse_ts(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    # Trades use "HH:MM:SS" strings while daily rows carry ISO dates.
    if len(text) <= 8 and ":" in text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(text[: len(fmt) + 2], fmt)
            except ValueError:
                continue
    return None


def calculate_all_metrics(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """Calculate all metrics from trade list."""
    return {
        "total_pnl": calculate_total_pnl(trades),
        "cagr_pct": calculate_cagr(trades),
        "gross_pnl": calculate_gross_pnl(trades),
        "net_pnl": calculate_net_pnl(trades),
        "total_commissions": calculate_total_commissions(trades),
        "trade_count": calculate_trade_count(trades),
        "winning_trades": calculate_winning_trades(trades),
        "losing_trades": calculate_losing_trades(trades),
        "win_rate": calculate_win_rate(trades),
        "avg_trade_pnl": calculate_avg_trade_pnl(trades),
        "largest_win": calculate_largest_win(trades),
        "largest_loss": calculate_largest_loss(trades),
        "profit_factor": calculate_profit_factor(trades),
        "expectancy": calculate_expectancy(trades),
        "max_drawdown": calculate_max_drawdown(trades),
        "max_drawdown_pct": calculate_max_drawdown_pct(trades),
        "sharpe_ratio": calculate_sharpe_ratio(trades),
        "sortino_ratio": calculate_sortino_ratio(trades),
        "volatility": calculate_volatility(trades),
        "calmar_ratio": calculate_calmar_ratio(trades),
        "avg_holding_time_minutes": calculate_avg_holding_time_minutes(trades),
        "avg_winning_trade": calculate_avg_winning_trade(trades),
        "avg_losing_trade": calculate_avg_losing_trade(trades),
        "consecutive_wins": calculate_consecutive_wins(trades),
        "consecutive_losses": calculate_consecutive_losses(trades),
        "largest_trade_pct": calculate_largest_trade_pct(trades),
        "seasonality_hourly": calculate_seasonality_hourly(trades),
        "seasonality_daily": calculate_seasonality_daily(trades),
        "seasonality_weekday": calculate_seasonality_weekday(trades),
    }