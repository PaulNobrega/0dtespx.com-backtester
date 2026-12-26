"""Unit tests for backend/metrics.py.

Every expected value is computed by hand in the test (or pinned from the
platform), never by calling the code under test. Fixture A is the audit's
six-session account: $100,000 starting capital, session net P&L
+100, -50, 0 (unfilled), +200, -300, +150.
"""

import json
import math
import statistics
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from backend.metrics import (
    METRIC_DEFINITIONS,
    METRIC_DIRECTIONS,
    OBJECTIVE_METRICS,
    calculate_all_metrics,
    calculate_avg_holding_time_minutes,
    calculate_avg_trade_pnl,
    calculate_cagr,
    calculate_calmar_ratio,
    calculate_consecutive_losses,
    calculate_consecutive_wins,
    calculate_gross_pnl,
    calculate_largest_loss,
    calculate_largest_win,
    calculate_max_drawdown,
    calculate_max_drawdown_pct,
    calculate_net_pnl,
    calculate_profit_factor,
    calculate_seasonality_hourly,
    calculate_sharpe_ratio,
    calculate_sortino_ratio,
    calculate_total_commissions,
    calculate_total_pnl,
    calculate_trade_count,
    calculate_win_rate,
    compute_run_metrics,
    fraction_to_pct,
    map_platform_metrics,
    parse_decimal,
)

START = 100_000.0
A_DAYS = [  # date, net, gross, fills, nlv
    ("2024-01-02", "100", "103", 2, "100100"),
    ("2024-01-03", "-50", "-47", 2, "100050"),
    ("2024-01-04", "0", "0", 0, "100050"),
    ("2024-01-05", "200", "203", 2, "100250"),
    ("2024-01-08", "-300", "-297", 2, "99950"),
    ("2024-01-09", "150", "151.5", 1, "100100"),
]
A_PNL = [float(n) for _, n, _, _, _ in A_DAYS]


def a_days(**overrides):
    rows = []
    for d, net, gross, fills, nlv in A_DAYS:
        row = {"date": d, "net_pnl": net, "gross_pnl": gross, "num_filled": fills,
               "num_orders": fills, "nlv": nlv}
        row.update(overrides)
        rows.append(row)
    return rows


def ref_equity(pnls, start=START):
    eq = [start]
    for p in pnls:
        eq.append(eq[-1] + p)
    return eq


def ref_returns(pnls, start=START):
    eq = ref_equity(pnls, start)
    return [pnls[i] / eq[i] for i in range(len(pnls))]


def ref_drawdown(pnls, start=START):
    peak, usd, pct = start, 0.0, 0.0
    for e in ref_equity(pnls, start):
        peak = max(peak, e)
        usd = max(usd, peak - e)
        pct = max(pct, (peak - e) / peak * 100)
    return usd, pct


def make_trades(*pnls, **kwargs):
    trades = []
    for i, p in enumerate(pnls):
        trade = {"pnl": p, "entry_time": f"2024-01-{i + 2:02d}T10:00:00"}
        trade.update(kwargs)
        trades.append(trade)
    return trades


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

    def test_nan_and_inf_return_default(self):
        assert parse_decimal(float("nan")) is None
        assert parse_decimal(float("nan"), Decimal("-1")) == Decimal("-1")
        assert parse_decimal(float("inf")) is None
        assert parse_decimal("NaN") is None
        assert parse_decimal("Infinity") is None

    def test_invalid_values_return_default(self):
        assert parse_decimal("not a number") is None
        assert parse_decimal("   ") is None
        assert parse_decimal({"nested": 1}) is None
        assert parse_decimal(True) is None


# ---------------------------------------------------------------------------
# Per-trade statistics
# ---------------------------------------------------------------------------


class TestTradeStatistics:
    def test_total_pnl(self):
        assert calculate_total_pnl([]) is None
        assert calculate_total_pnl(make_trades(10.5, -3.25, 7.0)) == Decimal("14.25")
        assert calculate_total_pnl([{"pnl": None}, {"pnl": 5}, {"pnl": float("nan")}]) == Decimal("5")

    def test_rows_without_pnl_give_none_not_zero(self):
        # Order fills carry no realized P&L: "unknown", never $0 (MET-12).
        assert calculate_total_pnl([{"side": "buy"}, {"side": "sell"}]) is None

    def test_gross_net_commissions_present(self):
        trades = [
            {"gross_pnl": 10, "net_pnl": 8, "commission": -2},
            {"gross_pnl": 5, "net_pnl": 4, "commission": -1},
        ]
        assert calculate_gross_pnl(trades) == Decimal("15")
        assert calculate_net_pnl(trades) == Decimal("12")
        assert calculate_total_commissions(trades) == Decimal("3")

    def test_gross_net_commissions_absent_are_none(self):
        # MET-6: absent fields must not sum to a fabricated $0.
        trades = make_trades(100, -50)
        assert calculate_gross_pnl(trades) is None
        assert calculate_net_pnl(trades) is None
        assert calculate_total_commissions(trades) is None

    def test_counts_are_consistent(self):
        trades = make_trades(5, -2, 3, 0, -1)
        m = calculate_all_metrics(trades)
        assert m["trade_count"] == calculate_trade_count(trades) == 5
        assert (m["winning_trades"], m["losing_trades"], m["breakeven_trades"]) == (2, 2, 1)
        assert m["winning_trades"] + m["losing_trades"] + m["breakeven_trades"] == m["trade_count"]
        assert m["stats_basis"] == "trade"
        assert m["win_rate"] == pytest.approx(40.0)

    def test_win_rate_percent(self):
        assert calculate_win_rate([]) is None
        assert calculate_win_rate(make_trades(1, 1, -1, -1)) == pytest.approx(50.0)

    @pytest.mark.parametrize("wins,total,expected", [(1, 100, 1.0), (1, 200, 0.5), (3, 4, 75.0)])
    def test_low_win_rates_are_not_rescaled(self, wins, total, expected):
        trades = make_trades(*([10] * wins + [-1] * (total - wins)))
        assert calculate_win_rate(trades) == pytest.approx(expected)

    def test_avg_trade_pnl_and_expectancy(self):
        m = calculate_all_metrics(make_trades(10, 20, -6))
        assert calculate_avg_trade_pnl(make_trades(10, 20)) == Decimal("15")
        assert m["avg_trade_pnl"] == Decimal("8")
        assert m["expectancy"] == pytest.approx(8.0)
        assert m["avg_winning_trade"] == Decimal("15")
        assert m["avg_losing_trade"] == Decimal("-6")

    def test_largest_win_loss(self):
        trades = make_trades(10, -50, 20, -30)
        assert calculate_largest_win(trades) == Decimal("20")
        assert calculate_largest_loss(trades) == Decimal("-50")

    def test_largest_win_is_none_without_winners(self):
        assert calculate_largest_win(make_trades(-10, -20)) is None
        assert calculate_largest_loss(make_trades(10, 20)) is None

    def test_profit_factor(self):
        assert calculate_profit_factor([]) is None
        assert calculate_profit_factor(make_trades(100, -50)) == pytest.approx(2.0)
        assert calculate_profit_factor(make_trades(-100, -50)) == pytest.approx(0.0)

    def test_profit_factor_without_losses_is_unavailable(self):
        # No losing trade: the ratio is undefined. A stand-in such as 999 would
        # rank a single lucky +$5 trade above +$5000/-$100 (MET-6).
        assert calculate_profit_factor(make_trades(10, 20)) is None
        assert calculate_profit_factor(make_trades(5)) is None

    def test_streaks(self):
        trades = make_trades(1, 1, 1, -1, -1, -1, -1, 1)
        assert calculate_consecutive_wins(trades) == 3
        assert calculate_consecutive_losses(trades) == 4

    def test_holding_time_requires_real_timestamps(self):
        assert calculate_avg_holding_time_minutes(make_trades(1, 2)) is None
        trades = [
            {"pnl": 1, "entry_time": "2024-01-02T09:35:00", "exit_time": "2024-01-02T10:15:00"},
            {"pnl": 1, "entry_time": "11:20:00", "exit_time": "12:00:00"},
        ]
        assert calculate_avg_holding_time_minutes(trades) == pytest.approx(40.0)

    def test_hourly_seasonality_requires_intraday_timestamps(self):
        assert calculate_seasonality_hourly([{"pnl": 5, "session_date": "2024-01-02"}]) is None
        hourly = calculate_seasonality_hourly([
            {"pnl": 5, "entry_time": "2024-01-02T09:35:00"},
            {"pnl": -2, "entry_time": "2024-01-03T09:50:00"},
            {"pnl": 4, "entry_time": "14:05:00"},
        ])
        assert hourly == {"09:00": 3.0, "14:00": 4.0}


# ---------------------------------------------------------------------------
# Equity-based metrics on the trade-list API
# ---------------------------------------------------------------------------


class TestDrawdown:
    def test_no_drawdown_is_zero_not_none(self):
        trades = make_trades(10, 20, 30)
        assert calculate_max_drawdown(trades) == Decimal("0")
        assert calculate_max_drawdown_pct(trades) == 0.0

    def test_drawdown_is_a_magnitude(self):
        assert calculate_max_drawdown(make_trades(10, -30, 5)) == Decimal("30")

    def test_drawdown_pct_is_relative_to_equity_peak(self):
        # Peak 100,250 -> trough 99,950 on a $100k account = 0.299252 %.
        trades = make_trades(100, -50, 200, -300, 150)
        assert calculate_max_drawdown(trades) == Decimal("300")
        assert calculate_max_drawdown_pct(trades) == pytest.approx(300 / 100_250 * 100, rel=1e-9)

    def test_loss_from_the_first_session_counts(self):
        # Starting capital is part of the peak (MET-1 / OPT-DESIGN-2).
        trades = make_trades(-500, 100)
        assert calculate_max_drawdown(trades) == Decimal("500")
        assert calculate_max_drawdown_pct(trades) == pytest.approx(0.5)

    def test_order_follows_timestamps_not_input(self):
        trades = make_trades(100, -300, 50)
        assert calculate_max_drawdown(list(reversed(trades))) == Decimal("300")


class TestRatios:
    TRADES = make_trades(100.0, -50.0, 200.0, -300.0, 150.0)
    PNL = [100.0, -50.0, 200.0, -300.0, 150.0]

    def test_sharpe_uses_daily_returns_on_equity(self):
        r = ref_returns(self.PNL)
        ref = statistics.mean(r) / statistics.stdev(r) * math.sqrt(252)
        assert calculate_sharpe_ratio(self.TRADES) == pytest.approx(ref, rel=1e-9)

    def test_sharpe_does_not_depend_on_trade_order_quirks(self):
        # The old formula (relative change between consecutive trade P&Ls) gave
        # -3647 for a strategy that never loses; daily equity returns are positive.
        trades = make_trades(133, 121, 110, 100)
        assert calculate_sharpe_ratio(trades) > 0

    def test_sharpe_zero_variance_is_none(self):
        assert calculate_sharpe_ratio(make_trades(0, 0, 0)) is None
        assert calculate_sharpe_ratio(make_trades(50)) is None  # one return: undefined

    def test_sortino_uses_target_downside_deviation(self):
        r = ref_returns(self.PNL)
        downside = math.sqrt(sum(min(0.0, x) ** 2 for x in r) / len(r))
        ref = statistics.mean(r) / downside * math.sqrt(252)
        assert calculate_sortino_ratio(self.TRADES) == pytest.approx(ref, rel=1e-9)

    def test_sortino_without_downside_is_none(self):
        assert calculate_sortino_ratio(make_trades(10, 20, 30)) is None

    def test_cagr_is_order_independent_and_calendar_based(self):
        cagr = calculate_cagr(self.TRADES)
        days = (date(2024, 1, 6) - date(2024, 1, 2)).days
        ref = ((START + 100) / START) ** (365.25 / days) - 1
        assert cagr == pytest.approx(ref * 100, rel=1e-9)
        assert calculate_cagr(list(reversed(self.TRADES))) == pytest.approx(cagr)

    def test_calmar_is_cagr_pct_over_max_dd_pct(self):
        ref = calculate_cagr(self.TRADES) / (300 / 100_250 * 100)
        assert calculate_calmar_ratio(self.TRADES) == pytest.approx(ref, rel=1e-9)

    def test_calmar_without_drawdown_is_none(self):
        assert calculate_calmar_ratio(make_trades(10, 20)) is None


class TestAllMetrics:
    def test_no_nan_or_inf_anywhere(self):
        metrics = calculate_all_metrics(make_trades(10.0, -5.0, 3.0))
        assert metrics["trade_count"] == 3
        for key, value in metrics.items():
            if isinstance(value, float):
                assert math.isfinite(value), key


# ---------------------------------------------------------------------------
# compute_run_metrics: platform payload -> persisted metric set
# ---------------------------------------------------------------------------

LIVE_KEYS = {"ending_nlv": "100100", "total_return": "0.001", "win_rate": "0.6", "fees": "18",
             "n_trading_days": 6}


class TestSessionPipeline:
    """Fixture A through the platform path (key set of data/live_probe.json)."""

    def setup_method(self):
        self.m = compute_run_metrics(platform_metrics=LIVE_KEYS, days=a_days())

    def test_totals(self):
        m = self.m
        assert m["total_pnl"] == Decimal("100")
        assert m["net_pnl"] == Decimal("100")          # sum of day net_pnl, not $0 (B-10)
        assert m["gross_pnl"] == Decimal("113.5")      # sum of day gross_pnl
        assert m["total_commissions"] == Decimal("18")  # platform fees
        assert m["starting_capital"] == Decimal("100000")
        assert m["final_equity"] == Decimal("100100")
        assert m["total_return_pct"] == pytest.approx(0.1)

    def test_drawdown_on_equity(self):
        usd, pct = ref_drawdown(A_PNL)
        assert self.m["max_drawdown"] == Decimal(str(int(usd)))
        assert self.m["max_drawdown_pct"] == pytest.approx(pct, rel=1e-9)
        assert self.m["max_drawdown_pct"] == pytest.approx(0.299252, abs=1e-6)

    def test_ratios_over_all_sessions(self):
        r = ref_returns(A_PNL)  # includes the unfilled session's 0 return
        sharpe = statistics.mean(r) / statistics.stdev(r) * math.sqrt(252)
        downside = math.sqrt(sum(min(0.0, x) ** 2 for x in r) / len(r))
        sortino = statistics.mean(r) / downside * math.sqrt(252)
        vol = statistics.stdev(r) * math.sqrt(252) * 100
        assert self.m["sharpe_ratio"] == pytest.approx(sharpe, rel=1e-9)
        assert self.m["sharpe_ratio"] == pytest.approx(1.477416, abs=1e-6)
        assert self.m["sortino_ratio"] == pytest.approx(sortino, rel=1e-9)
        assert self.m["sortino_ratio"] == pytest.approx(2.152611, abs=1e-6)
        assert self.m["volatility"] == pytest.approx(vol, rel=1e-9)

    def test_cagr_calmar_recovery(self):
        days = (date(2024, 1, 9) - date(2024, 1, 2)).days
        cagr = (((START + 100) / START) ** (365.25 / days) - 1) * 100
        usd, pct = ref_drawdown(A_PNL)
        assert self.m["cagr_pct"] == pytest.approx(cagr, rel=1e-9)
        assert self.m["calmar_ratio"] == pytest.approx(cagr / pct, rel=1e-9)
        assert self.m["calmar_ratio"] == pytest.approx(17.890078, abs=1e-5)
        assert self.m["mar_ratio"] == pytest.approx(cagr / pct, rel=1e-9)  # whole period, local
        assert self.m["recovery_factor"] == pytest.approx(100 / 300)

    def test_counts_are_traded_sessions(self):
        m = self.m
        assert m["stats_basis"] == "session"
        assert m["trade_count"] == 5                 # sessions with fills, not 9 fills (MET-5)
        assert m["fills_count"] == 9
        assert m["session_count"] == 6
        assert (m["winning_trades"], m["losing_trades"], m["breakeven_trades"]) == (3, 2, 0)
        assert m["avg_trade_pnl"] * m["trade_count"] == m["total_pnl"]
        assert m["win_rate"] == pytest.approx(60.0)  # platform 0.6 -> 60 exactly once
        assert m["profit_factor"] == pytest.approx(450 / 350)
        assert m["largest_win"] == Decimal("200") and m["largest_loss"] == Decimal("-300")
        assert m["best_day"] == Decimal("200") and m["worst_day"] == Decimal("-300")

    def test_no_fabricated_intraday_metrics(self):
        assert self.m["avg_holding_time_minutes"] is None
        assert self.m["seasonality_hourly"] is None
        assert self.m["seasonality_weekday"]["Monday"] == pytest.approx(-300.0)

    def test_equity_curve_starts_from_capital_and_includes_day_one(self):
        curve = self.m["equity_curve"]
        assert len(curve) == 6
        assert curve[0] == {"date": "2024-01-02", "pnl": 100.0, "cum_pnl": 100.0,
                            "equity": 100100.0, "num_filled": 2}
        assert curve[-1]["cum_pnl"] == pytest.approx(float(self.m["total_pnl"]))
        assert [p["equity"] for p in curve] == ref_equity(A_PNL)[1:]

    def test_starting_capital_derivation_is_flagged(self):
        assert any("starting_capital" in w for w in self.m["warnings"])
        explicit = compute_run_metrics(platform_metrics={**LIVE_KEYS, "starting_capital": "100000"},
                                       days=a_days())
        assert explicit["warnings"] == []


class TestPlatformMapping:
    def test_win_rate_fraction_converted_once(self):
        # 0.5 % and 1 % win rates must stay 0.5 and 1 (MET-4).
        assert compute_run_metrics(platform_metrics={"win_rate": "0.005", "ending_nlv": "100000"})["win_rate"] == pytest.approx(0.5)
        assert compute_run_metrics(platform_metrics={"win_rate": "0.01", "ending_nlv": "100000"})["win_rate"] == pytest.approx(1.0)
        assert fraction_to_pct("0.362") == pytest.approx(36.2)

    def test_drawdown_keys_do_not_collide(self):
        # Platform max_drawdown is a fraction, max_drawdown_amount is dollars.
        payload = {"starting_capital": "100000", "ending_nlv": "98200",
                   "max_drawdown": "0.018", "max_drawdown_amount": "-1800"}
        m = compute_run_metrics(platform_metrics=payload)
        assert m["max_drawdown"] == Decimal("1800")
        assert m["max_drawdown_pct"] == pytest.approx(1.8)

    def test_drawdown_from_series_wins_over_platform_summary(self):
        m = compute_run_metrics(platform_metrics={**LIVE_KEYS, "max_drawdown": "0.0029925",
                                                  "max_drawdown_amount": "-300"}, days=a_days())
        assert m["max_drawdown"] == Decimal("300")
        assert m["max_drawdown_pct"] == pytest.approx(0.299252, abs=1e-6)

    def test_platform_ratios_preferred_when_reported(self):
        payload = {**LIVE_KEYS, "sharpe_annualized": "-2.609", "sortino_annualized": "-2.86",
                   "cagr": "-0.0315", "calmar": "-0.25", "profit_factor": "0.657"}
        m = compute_run_metrics(platform_metrics=payload, days=a_days())
        assert m["sharpe_ratio"] == pytest.approx(-2.609)
        assert m["sortino_ratio"] == pytest.approx(-2.86)
        assert m["cagr_pct"] == pytest.approx(-3.15)
        assert m["calmar_ratio"] == pytest.approx(-0.25)
        # MAR never takes the platform's Calmar: displayed CAGR / displayed MaxDD.
        _, pct = ref_drawdown(A_PNL)
        assert m["mar_ratio"] == pytest.approx(-3.15 / pct, rel=1e-9)
        assert m["profit_factor"] == pytest.approx(0.657)

    def test_null_and_nested_metrics_are_ignored(self):
        m = compute_run_metrics(platform_metrics={"ending_nlv": "100000", "sharpe_annualized": None,
                                                  "monthly": {"2024-01": "5"}, "label": "x"})
        assert m["total_pnl"] == Decimal("0")
        assert m["sharpe_ratio"] is None

    def test_unknown_keys_are_not_passed_through(self):
        out = map_platform_metrics({"max_drawdown": "0.5", "ending_nlv": "1", "weird": "2"})
        assert set(out) == {"max_drawdown_frac", "final_equity"}

    def test_total_pnl_is_exact_decimal(self):
        m = compute_run_metrics(platform_metrics={"starting_capital": "100000", "ending_nlv": "98403.52"})
        assert m["total_pnl"] == Decimal("-1596.48")

    def test_explicit_platform_total_pnl_is_kept(self):
        m = compute_run_metrics(platform_metrics={"total_pnl": 500.0, "ending_nlv": "100000"})
        assert m["total_pnl"] == Decimal("500.0")

    def test_reconciliation_mismatch_is_reported(self):
        m = compute_run_metrics(platform_metrics={"starting_capital": "100000", "ending_nlv": "100090"},
                                days=a_days())
        assert m["total_pnl"] == Decimal("90")
        assert any("reconciliation" in w for w in m["warnings"])

    def test_unknown_capital_is_assumed_and_flagged(self):
        m = compute_run_metrics(platform_metrics={}, days=[{"date": "2024-01-02", "num_filled": 1}])
        assert m["starting_capital"] == Decimal("100000")
        assert any("assumed" in w for w in m["warnings"])
        assert m["total_pnl"] is None


class TestSessionEdgeCases:
    def test_zero_pnl_strings_are_not_trades(self):
        days = [{"date": f"2024-01-0{i}", "net_pnl": v, "num_filled": 0}
                for i, v in zip((2, 3, 4), ("0.00", "-0", "0"))]
        m = compute_run_metrics(platform_metrics={"ending_nlv": "100000", "win_rate": "0"}, days=days)
        assert m["trade_count"] == 0
        assert (m["winning_trades"], m["losing_trades"]) == (0, 0)
        assert m["max_drawdown"] == Decimal("0") and m["max_drawdown_pct"] == 0.0
        assert m["win_rate"] == 0.0  # the platform's reported 0, a real value
        assert m["sharpe_ratio"] is None  # zero variance: undefined

    def test_zero_pnl_strings_without_fill_counts(self):
        days = [{"date": "2024-01-02", "net_pnl": "0.00"}, {"date": "2024-01-03", "net_pnl": "-0"},
                {"date": "2024-01-04", "net_pnl": "25"}]
        m = compute_run_metrics(platform_metrics={}, days=days)
        assert m["trade_count"] == 1

    def test_orders_are_not_trades(self):
        # Day rows with order fills (no realized P&L) keep the session basis and
        # the platform-derived totals (MET-12).
        days = a_days()
        orders = [{"session_date": d["date"], "side": "sell", "price": "1.2"} for d in days]
        m = compute_run_metrics(platform_metrics=LIVE_KEYS, days=days, trades=orders)
        assert m["stats_basis"] == "session"
        assert m["total_pnl"] == Decimal("100")
        assert m["sharpe_ratio"] == pytest.approx(1.477416, abs=1e-6)

    def test_realized_trades_switch_to_trade_basis(self):
        trades = [{"pnl": "60", "entry_time": "2024-01-02T09:35:00", "exit_time": "2024-01-02T10:05:00"},
                  {"pnl": "40", "entry_time": "2024-01-02T11:00:00", "exit_time": "2024-01-02T11:30:00"},
                  {"pnl": "-50", "entry_time": "2024-01-03T09:35:00", "exit_time": "2024-01-03T09:45:00"}]
        m = compute_run_metrics(platform_metrics=LIVE_KEYS, days=a_days(), trades=trades)
        assert m["stats_basis"] == "trade"
        assert (m["trade_count"], m["winning_trades"], m["losing_trades"]) == (3, 2, 1)
        assert m["win_rate"] == pytest.approx(200 / 3)  # per trade, not the platform's per-session 60
        assert m["avg_holding_time_minutes"] == pytest.approx((30 + 30 + 10) / 3)
        assert m["seasonality_hourly"] == {"09:00": 10.0, "11:00": 40.0}
        assert m["total_pnl"] == Decimal("100")  # account figure still from the platform

    def test_nlv_only_series(self):
        days = [{"date": d, "nlv": nlv, "num_filled": f} for d, _, _, f, nlv in A_DAYS]
        m = compute_run_metrics(platform_metrics={"starting_capital": "100000", "ending_nlv": "100100"},
                                days=days)
        assert [p["pnl"] for p in m["equity_curve"]] == A_PNL
        assert m["max_drawdown"] == Decimal("300")

    def test_platform_equity_curve_used_when_days_lack_pnl(self):
        curve = [{"date": d, "nlv": nlv} for d, _, _, _, nlv in A_DAYS]
        m = compute_run_metrics(platform_metrics={"starting_capital": "100000"}, days=[], equity_curve=curve)
        assert m["equity_curve"][0]["pnl"] == 100.0  # day 1 kept (B-15)
        assert m["total_pnl"] == Decimal("100")

    def test_gross_is_never_used_as_net(self):
        days = [{"date": "2024-01-02", "gross_pnl": "103", "num_filled": 2}]
        m = compute_run_metrics(platform_metrics={"starting_capital": "100000"}, days=days)
        assert m["equity_curve"] is None
        assert m["net_pnl"] is None
        assert any("no net P&L" in w for w in m["warnings"])

    def test_unsorted_days_are_ordered_by_date(self):
        m = compute_run_metrics(platform_metrics={"starting_capital": "100000"}, days=list(reversed(a_days())))
        assert [p["date"] for p in m["equity_curve"]] == [d for d, *_ in A_DAYS]
        assert m["max_drawdown"] == Decimal("300")

    def test_cagr_uses_full_backtest_span(self):
        # +$1,000 earned in two weeks of a 4.5-year backtest (MET-14).
        days = [{"date": "2022-06-16", "net_pnl": "500", "num_filled": 2},
                {"date": "2022-06-30", "net_pnl": "500", "num_filled": 2},
                {"date": "2026-12-11", "net_pnl": "0", "num_filled": 0}]
        m = compute_run_metrics(platform_metrics={"starting_capital": "100000"}, days=days)
        years = (date(2026, 12, 11) - date(2022, 6, 16)).days / 365.25
        assert m["cagr_pct"] == pytest.approx(((101_000 / 100_000) ** (1 / years) - 1) * 100, rel=1e-9)
        assert m["cagr_pct"] == pytest.approx(0.222, abs=1e-3)


class TestLiveBaseline:
    """The live pcs_10_40_mf_am run (B-9 .. B-11, B-15)."""

    FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "live_baseline_sessions.json").read_text())

    def compute(self, **platform):
        days = [{"date": d, "net_pnl": p} for d, p in self.FIXTURE["sessions"]]
        metrics = {"starting_capital": self.FIXTURE["starting_capital"], "ending_nlv": "87501.76", **platform}
        return compute_run_metrics(platform_metrics=metrics, days=days)

    def test_drawdown_matches_equity_curve(self):
        m = self.compute()
        assert m["max_drawdown"] == Decimal("12774.00")          # not "$0.13"
        assert m["max_drawdown_pct"] == pytest.approx(12.7595, abs=1e-4)  # not 11232.85 %

    def test_local_formulas_reproduce_platform_figures(self):
        m = self.compute()
        reported = self.FIXTURE["platform_reported"]
        assert m["total_pnl"] == Decimal(reported["total_pnl"])
        assert m["net_pnl"] == Decimal(reported["total_pnl"])
        assert m["sharpe_ratio"] == pytest.approx(reported["sharpe"], abs=5e-4)
        assert m["win_rate"] == pytest.approx(reported["win_rate_pct"], abs=5e-3)
        assert m["profit_factor"] == pytest.approx(reported["profit_factor"], abs=5e-4)
        assert m["trade_count"] == m["winning_trades"] + m["losing_trades"] + m["breakeven_trades"]
        assert m["warnings"] == []

    def test_platform_cagr_wins(self):
        m = self.compute(cagr="-0.031505252051951316")
        assert m["cagr_pct"] == pytest.approx(self.FIXTURE["platform_reported"]["cagr_pct"])

    def test_equity_curve_includes_first_session(self):
        curve = self.compute()["equity_curve"]
        assert curve[0]["pnl"] == pytest.approx(-104.88)
        assert curve[-1]["cum_pnl"] == pytest.approx(-12498.24)
        assert curve[-1]["equity"] == pytest.approx(87501.76)


class TestMetricCatalog:
    def test_definitions_are_well_formed(self):
        keys = [m["key"] for m in METRIC_DEFINITIONS]
        assert len(keys) == len(set(keys))
        for m in METRIC_DEFINITIONS:
            assert m["unit"] in {"usd", "percent", "ratio", "count", "minutes"}
            assert m["direction"] in {"maximize", "minimize"}
            assert isinstance(m["objective"], bool)

    def test_drawdowns_minimise_and_are_objectives(self):
        assert METRIC_DIRECTIONS["max_drawdown"] == "minimize"
        assert METRIC_DIRECTIONS["max_drawdown_pct"] == "minimize"
        for key in ("total_pnl", "sharpe_ratio", "win_rate", "profit_factor", "max_drawdown_pct", "cagr_pct"):
            assert key in OBJECTIVE_METRICS

    def test_every_metric_is_produced(self):
        m = compute_run_metrics(platform_metrics=LIVE_KEYS, days=a_days())
        missing = [d["key"] for d in METRIC_DEFINITIONS if d["key"] not in m]
        assert missing == []
