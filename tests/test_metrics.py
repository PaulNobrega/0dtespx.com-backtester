"""Unit tests for backend/metrics.py (Decimal-safe metrics)."""

import math
from decimal import Decimal

import pytest

from backend.metrics import (
    calculate_all_metrics,
    calculate_avg_trade_pnl,
    calculate_consecutive_losses,
    calculate_consecutive_wins,
    calculate_gross_pnl,
    calculate_largest_loss,
    calculate_largest_win,
    calculate_max_drawdown,
    calculate_net_pnl,
    calculate_profit_factor,
    calculate_total_commissions,
    calculate_total_pnl,
    calculate_trade_count,
    calculate_win_rate,
    parse_decimal,
)


# ---------------------------------------------------------------------------
# parse_decimal
# ---------------------------------------------------------------------------


class TestParseDecimal:
    def test_int_and_float(self):
        assert parse_decimal(5) == Decimal("5")
        assert parse_decimal(1.5) == Decimal("1.5")

    def test_string(self):
        assert parse_decimal("12.34") == Decimal("12.34")
        assert parse_decimal("  3  ") == Decimal("3")

    def test_none_returns_default(self):
        assert parse_decimal(None) is None
        assert parse_decimal(None, Decimal("0")) == Decimal("0")

    def test_nan_returns_default(self):
        assert parse_decimal(float("nan")) is None
        assert parse_decimal(float("nan"), Decimal("-1")) == Decimal("-1")

    def test_inf_returns_default(self):
        assert parse_decimal(float("inf")) is None
        assert parse_decimal(float("-inf")) is None

    def test_invalid_string_returns_default(self):
        assert parse_decimal("not a number") is None
        assert parse_decimal("") is None

    def test_empty_string_returns_default(self):
        assert parse_decimal("   ") is None


# ---------------------------------------------------------------------------
# PnL aggregation
# ---------------------------------------------------------------------------


def make_trades(*pnls, **kwargs):
    trades = []
    for i, p in enumerate(pnls):
        trade = {"pnl": p, "entry_time": f"2024-01-0{i % 9 + 1}T10:00:00"}
        trade.update(kwargs)
        trades.append(trade)
    return trades


class TestPnlAggregation:
    def test_total_pnl_empty(self):
        assert calculate_total_pnl([]) is None

    def test_total_pnl_sums(self):
        trades = make_trades(10.5, -3.25, 7.0)
        assert calculate_total_pnl(trades) == Decimal("14.25")

    def test_total_pnl_skips_invalid(self):
        trades = [{"pnl": None}, {"pnl": 5}, {"pnl": float("nan")}]
        assert calculate_total_pnl(trades) == Decimal("5")

    def test_gross_and_net(self):
        trades = [
            {"gross_pnl": 10, "net_pnl": 8, "commission": -2},
            {"gross_pnl": 5, "net_pnl": 4, "commission": -1},
        ]
        assert calculate_gross_pnl(trades) == Decimal("15")
        assert calculate_net_pnl(trades) == Decimal("12")
        assert calculate_total_commissions(trades) == Decimal("3")

    def test_trade_and_win_counts(self):
        trades = make_trades(5, -2, 3, 0, -1)
        assert calculate_trade_count(trades) == 5
        # wins: pnl > 0 -> 5, 3  (zero is neither win nor loss)
        assert calculate_consecutive_wins(trades) == 1


class TestWinRate:
    def test_empty_is_none(self):
        assert calculate_win_rate([]) is None

    def test_win_rate_percent(self):
        trades = make_trades(1, 1, -1, -1)
        assert calculate_win_rate(trades) == pytest.approx(50.0)

    def test_avg_trade_pnl(self):
        trades = make_trades(10, 20)
        assert calculate_avg_trade_pnl(trades) == Decimal("15")

    def test_largest_win_loss(self):
        trades = make_trades(10, -50, 20, -30)
        assert calculate_largest_win(trades) == Decimal("20")
        assert calculate_largest_loss(trades) == Decimal("-50")


class TestProfitFactor:
    def test_empty(self):
        assert calculate_profit_factor([]) is None

    def test_profit_factor(self):
        trades = make_trades(100, -50)
        assert calculate_profit_factor(trades) == pytest.approx(2.0)

    def test_all_wins_is_large_finite(self):
        """No losing trades: never Infinity (unserializable), use a stand-in."""
        pf = calculate_profit_factor(make_trades(10, 20))
        assert pf is not None and math.isfinite(pf) and pf > 0


class TestDrawdown:
    def test_no_drawdown(self):
        trades = make_trades(10, 20, 30)
        assert calculate_max_drawdown(trades) is None

    def test_drawdown_detected(self):
        trades = make_trades(10, -30, 5)
        dd = calculate_max_drawdown(trades)
        assert dd is not None
        assert dd <= Decimal("0")  # negative or None

    def test_streaks(self):
        trades = make_trades(1, 1, 1, -1, -1, -1, -1, 1)
        assert calculate_consecutive_wins(trades) == 3
        assert calculate_consecutive_losses(trades) == 4


class TestAllMetrics:
    def test_all_metrics_keys(self):
        trades = make_trades(10.0, -5.0, 3.0)
        metrics = calculate_all_metrics(trades)
        assert "total_pnl" in metrics
        assert "trade_count" in metrics
        assert metrics["trade_count"] == 3
        # No NaN/Inf values allowed anywhere in the dict
        for key, value in metrics.items():
            if isinstance(value, float):
                assert not math.isnan(value), f"{key} is NaN"
                assert not math.isinf(value), f"{key} is Inf"