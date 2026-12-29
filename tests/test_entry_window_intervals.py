"""Tests for 0DTE SPX entry time windows and scan intervals."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from backend.database import Database
from backend.optimizers.grid import expand_range
from backend.optimizers.params import identity_params, param_hash
from backend.optimizers.space import ParamSpace
from backend.param_catalog import canonicalise_definition, definition_warnings, validate_definition
from backend.signals.entry import analyse_entry
from backend.starlark_gen import generate_strategy_code


def _base_pcs(**overrides):
    params = {
        "STRUCTURE": "pcs",
        "SHORT_PUT_DELTA": 0.15,
        "SPREAD_WIDTH": 10,
        "ENTRY_TIME_START": "09:45",
        "ENTRY_TIME_END": "09:50",
        "PROFIT_TARGET_PCT": 50,
    }
    params.update(overrides)
    return params


# ---------------------------------------------------------------------------
# 1. Schema & Validation
# ---------------------------------------------------------------------------


def test_legacy_exact_time_remains_backward_compatible():
    params = _base_pcs()
    assert validate_definition(params) == []
    code = generate_strategy_code("legacy_pcs", params)
    assert "SCAN_INTERVAL_MINUTES" not in code
    assert "ENTRY_MODE" not in code
    assert 'PLATFORM_ENTRY_WINDOW = {"start": "09:45", "end": "09:50"}' in code


def test_snake_case_aliases_canonicalise_cleanly():
    raw = {
        "STRUCTURE": "pcs",
        "SHORT_PUT_DELTA": 0.15,
        "SPREAD_WIDTH": 10,
        "entry_mode": "window",
        "window_start": "09:45",
        "window_minutes": 10,
        "scan_interval_minutes": 5,
        "condition_policy": "first_match",
    }
    c = canonicalise_definition(raw)
    assert c["ENTRY_MODE"] == "window"
    assert c["ENTRY_TIME_START"] == "09:45"
    assert c["ENTRY_WINDOW_MINUTES"] == 10
    assert c["SCAN_INTERVAL_MINUTES"] == 5
    assert c["CONDITION_POLICY"] == "first_match"
    assert validate_definition(c) == []


def test_window_validation_errors():
    # End before start
    bad_order = _base_pcs(ENTRY_MODE="window", ENTRY_TIME_START="10:00", ENTRY_TIME_END="09:50")
    assert any("before" in p.lower() for p in validate_definition(bad_order))

    # Window extends past 16:00 EST
    past_close = _base_pcs(ENTRY_MODE="window", ENTRY_TIME_START="15:50", ENTRY_TIME_END=None, ENTRY_WINDOW_MINUTES=15)
    assert any("16:00" in p for p in validate_definition(past_close))

    # Conflicting ENTRY_TIME_END and ENTRY_WINDOW_MINUTES
    conflict = _base_pcs(ENTRY_MODE="window", ENTRY_TIME_START="09:45", ENTRY_TIME_END="10:00", ENTRY_WINDOW_MINUTES=5)
    assert any("conflicts" in p.lower() for p in validate_definition(conflict))

    # Scan interval larger than window duration
    too_big = _base_pcs(ENTRY_MODE="window", ENTRY_TIME_START="09:45", ENTRY_TIME_END="09:50", SCAN_INTERVAL_MINUTES=10)
    assert any("larger" in p.lower() for p in validate_definition(too_big))

    # Non-integer / zero scan interval
    zero_int = _base_pcs(ENTRY_MODE="window", ENTRY_TIME_START="09:45", ENTRY_TIME_END="09:50", SCAN_INTERVAL_MINUTES=0)
    assert validate_definition(zero_int)

    # Unsupported condition policy
    bad_pol = _base_pcs(ENTRY_MODE="window", ENTRY_TIME_START="09:45", ENTRY_TIME_END="09:50", CONDITION_POLICY="last_match")
    assert any("first_match" in p for p in validate_definition(bad_pol))


def test_window_warnings_for_non_divisible_and_exact_mode():
    non_div = _base_pcs(ENTRY_MODE="window", ENTRY_TIME_START="09:45", ENTRY_TIME_END="09:52", SCAN_INTERVAL_MINUTES=5)
    assert validate_definition(non_div) == []
    assert any("evenly divisible" in w for w in definition_warnings(non_div))

    exact_with_win = _base_pcs(ENTRY_MODE="exact", SCAN_INTERVAL_MINUTES=5)
    assert validate_definition(exact_with_win) == []
    assert any("exact" in w.lower() for w in definition_warnings(exact_with_win))


# ---------------------------------------------------------------------------
# 2. Starlark Codegen
# ---------------------------------------------------------------------------


def test_starlark_emits_window_scan_interval_and_parses():
    params = _base_pcs(
        ENTRY_MODE="window",
        ENTRY_TIME_START="09:45",
        ENTRY_TIME_END=None,
        ENTRY_WINDOW_MINUTES=15,
        SCAN_INTERVAL_MINUTES=5,
        CONDITION_POLICY="first_match",
    )
    code = generate_strategy_code("win_pcs_5m", params)
    ast.parse(code)
    assert 'PLATFORM_ENTRY_WINDOW = {"start": "09:45", "end": "10:00"}' in code
    assert 'ENTRY_MODE = "window"' in code
    assert "ENTRY_WINDOW_MINUTES = 15" in code
    assert "SCAN_INTERVAL_MINUTES = 5" in code
    assert 'CONDITION_POLICY = "first_match"' in code
    assert "def _min(ctx):" in code
    assert "_wm % SCAN_INTERVAL_MINUTES != 0:" in code
    assert "while " not in code


def test_starlark_keeps_sma_rsi_iv_rank_and_ema_cross_intact():
    # SMA + RSI + IV rank with window + 5m scan interval
    p1 = _base_pcs(
        signal_type="trend",
        ENTRY_MODE="window",
        ENTRY_TIME_START="09:45",
        ENTRY_TIME_END="10:15",
        SCAN_INTERVAL_MINUTES=5,
        SMA_ENABLED=True,
        SMA_LENGTH=10,
        SMA_PRICE_MODE="PRICE_ABOVE_SMA",
        RSI_ENABLED=True,
        RSI_PERIOD=14,
        RSI_LEVEL=50,
        RSI_MODE="ABOVE_LEVEL",
        IV_RANK_MIN=20,
        IV_RANK_MAX=80,
        EMA_ENABLED=False,
    )
    assert validate_definition(p1) == []
    c1 = generate_strategy_code("win_sma_rsi_ivr", p1)
    ast.parse(c1)
    assert "SCAN_INTERVAL_MINUTES = 5" in c1
    assert "_wm % SCAN_INTERVAL_MINUTES != 0:" in c1
    assert "def _bar(ctx, c):" in c1
    assert "ivr = (vix - lo) / (hi - lo) * 100.0" in c1

    # Bundled EMA crossover with window + 5m scan interval
    p2 = _base_pcs(
        signal_type="trend",
        ENTRY_MODE="window",
        ENTRY_TIME_START="09:45",
        ENTRY_TIME_END="10:15",
        SCAN_INTERVAL_MINUTES=5,
        EMA_CROSS_FAST=10,
        EMA_CROSS_SLOW=40,
        EMA_CROSS_DIRECTION="ABOVE",
        EMA_ENABLED=False,
    )
    assert validate_definition(p2) == []
    c2 = generate_strategy_code("win_ema_cross", p2)
    ast.parse(c2)
    assert "SCAN_INTERVAL_MINUTES = 5" in c2
    assert "_wm % SCAN_INTERVAL_MINUTES != 0:" in c2
    assert "def _xbar(ctx, c, b):" in c2


# ---------------------------------------------------------------------------
# 3. Sweep Engine & Deduplication
# ---------------------------------------------------------------------------


def test_expand_time_range_and_param_space_ordering():
    times = expand_range("ENTRY_TIME_START", {"min": "09:45", "max": "10:00", "increment": 5})
    assert times == ["09:45", "09:50", "09:55", "10:00"]

    with pytest.raises(ValueError):
        expand_range("ENTRY_TIME_START", {"min": "10:00", "max": "09:45", "increment": 5})
    with pytest.raises(ValueError):
        expand_range("ENTRY_TIME_START", {"min": "09:45", "max": "10:00", "increment": 0})

    space = ParamSpace({
        "ENTRY_TIME_START": ["10:00", "09:45", "09:50"],
        "ENTRY_WINDOW_MINUTES": [15, 5, 10],
        "SCAN_INTERVAL_MINUTES": [5, 1],
    })
    assert space.ordered["ENTRY_TIME_START"] is True
    assert space.values["ENTRY_TIME_START"] == ["09:45", "09:50", "10:00"]
    assert space.values["ENTRY_WINDOW_MINUTES"] == [5, 10, 15]
    assert space.values["SCAN_INTERVAL_MINUTES"] == [1, 5]
    assert space.size == 18


def test_identity_params_and_param_hash_deduplicate_equivalent_windows():
    a = {"ENTRY_MODE": "window", "ENTRY_TIME_START": "09:45", "ENTRY_WINDOW_MINUTES": 5, "SCAN_INTERVAL_MINUTES": 1}
    b = {"ENTRY_MODE": "window", "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "09:50"}
    assert identity_params(a) == identity_params(b)
    assert param_hash("s1", "time", a) == param_hash("s1", "time", b)

    c = {"ENTRY_MODE": "window", "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "09:50", "SCAN_INTERVAL_MINUTES": 5}
    assert param_hash("s1", "time", a) != param_hash("s1", "time", c)


# ---------------------------------------------------------------------------
# 4. Persistence & DB Filtering
# ---------------------------------------------------------------------------


def test_db_round_trip_and_filtering_for_window_metadata(tmp_path: Path):
    db = Database(db_path=tmp_path / "test_win.db")
    db.initialize()
    try:
        batch_id = db.create_sweep_batch(
            name="window sweep",
            strategy_ids=["s1"],
            sweep_mode="grid",
            objective_metric="total_pnl",
            objective_direction="maximize",
            budget_pct=100.0,
            overwrite_existing=False,
            concurrency=1,
            total_combinations=2,
            grid_params={
                "ENTRY_TIME_START": {"min": "09:45", "max": "09:50", "increment": 5},
                "SCAN_INTERVAL_MINUTES": {"values": [1, 5]},
            },
        )
        batch = db.get_sweep_batch(batch_id)
        assert batch is not None
        cfg = json.loads(batch["entry_window_config_json"])
        assert "ENTRY_TIME_START" in cfg
        assert "SCAN_INTERVAL_MINUTES" in cfg

        db.save_backtest_run(
            batch_id=batch_id,
            param_hash="hash_win_5m",
            strategy_id="s1",
            params={"ENTRY_MODE": "window", "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "09:50", "SCAN_INTERVAL_MINUTES": 5},
            starlark_code="# win",
            status="completed",
            metrics={"total_pnl": 100.0},
            data_source="mock",
        )
        db.save_backtest_run(
            batch_id=batch_id,
            param_hash="hash_exact",
            strategy_id="s1",
            params={"ENTRY_MODE": "exact", "ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "09:50"},
            starlark_code="# exact",
            status="completed",
            metrics={"total_pnl": 50.0},
            data_source="mock",
        )

        win_runs = db.get_backtest_runs(entry_mode="window")
        assert len(win_runs) == 1
        assert win_runs[0]["entry_window_minutes"] == 5
        assert win_runs[0]["scan_interval_minutes"] == 5
        assert win_runs[0]["condition_policy"] == "first_match"

        int_runs = db.get_backtest_runs(scan_interval_minutes=5)
        assert len(int_runs) == 1
        assert db.count_backtest_runs(entry_mode="exact") == 1
    finally:
        db.close()
