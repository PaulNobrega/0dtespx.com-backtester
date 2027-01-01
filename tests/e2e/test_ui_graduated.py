"""Graduated profit / loss stops in the Sweep Builder (Playwright).

A strategy whose EXIT_METHOD is graduated_sl used to offer no sweep row for
GRADUATED_SL at all (no catalog sweep metadata, no graduated kind), and a
comma split would have shredded a schedule into fragments. The row now takes
schedules separated by ``;``, validates each one with the builder's own
schedule checks, deduplicates by canonical text and sends them as values.

Run explicitly (the default suite ignores tests/e2e):
    python -m pytest tests/e2e/test_ui_graduated.py -q -p no:cacheprovider
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ui_harness import (  # noqa: E402,F401  (fixtures are used by name)
    browser,
    pick_strategies,
    plotly,
    seed,
    server,
    ui,
)


def _make_graduated_strategy(ui, server):
    """A pcs graduated_sl strategy written straight into the server database."""
    from backend.database import Database

    db = Database(server["db"])
    try:
        return db.save_strategy(
            strategy_id="e2e-graduated",
            name="e2e graduated",
            signal_type="time",
            signal_config={
                "STRUCTURE": "pcs",
                "SHORT_PUT_DELTA": 0.15,
                "LONG_PUT_METHOD": "WIDTH",
                "LONG_PUT_VALUE": 5,
                "ENTRY_TIME_START": "09:35",
                "ENTRY_TIME_END": "15:59",
                "EXIT_METHOD": "graduated_sl",
                "GRADUATED_SL": "(30,-200),(60,-100)",
                "PROFIT_TARGET_PCT": 50,
            },
            starlark_code="# seeded",
        )
    finally:
        db.close()


def test_graduated_sweep_row_parses_schedules_and_sends_values(ui, server, seed):
    uuid = _make_graduated_strategy(ui, server)
    ui.load()
    pick_strategies(ui.page, [uuid])
    row = "#sweepRanges .sweep-range-row[data-param=GRADUATED_SL]"
    ui.page.wait_for_selector(row, timeout=15000)
    assert ui.page.get_attribute(row, "data-kind") == "graduated"
    assert ui.page.is_disabled(f"{row} .sweep-min")
    assert ui.page.is_disabled(f"{row} .sweep-max")
    assert ui.page.is_disabled(f"{row} .sweep-increment")
    # Prefilled with the strategy's own schedule, canonically.
    assert ui.page.input_value(f"{row} .sweep-values") == "(30,-200),(60,-100)"

    ui.page.fill(f"{row} .sweep-values", "(30,-200),(60,-100); (30,-150),(60,-80); (60,-100),(30,-200)")
    ui.page.wait_for_function(
        """() => {
            const row = document.querySelector('#sweepRanges .sweep-range-row[data-param=GRADUATED_SL]');
            return row && row.querySelector('.sweep-count').textContent.trim() === '× 2'; }""",
        timeout=15000)
    assert ui.page.inner_text(f"{row} .sweep-row-error").strip() == ""
    ranges = ui.page.evaluate("strategyUI.collectSweepRanges().ranges")
    assert ranges["GRADUATED_SL"] == {"values": ["(30,-200),(60,-100)", "(30,-150),(60,-80)"]}

    # A wrong-sign step is refused in the row, before anything is sent.
    ui.page.fill(f"{row} .sweep-values", "(30,200),(60,-100)")
    ui.page.wait_for_function(
        """() => {
            const row = document.querySelector('#sweepRanges .sweep-range-row[data-param=GRADUATED_SL]');
            return row && row.querySelector('.sweep-row-error').textContent.trim() !== ''; }""",
        timeout=15000)
    assert "steps are losses and must be negative" in ui.page.inner_text(f"{row} .sweep-row-error")
    assert "GRADUATED_SL" not in ui.page.evaluate("strategyUI.collectSweepRanges().ranges")

    ui.page.screenshot(path="graduated_sweep_row.png")


def test_graduated_sweep_row_sweeps_a_range_per_step(ui, server, seed):
    uuid = _make_graduated_strategy(ui, server)
    ui.load()
    pick_strategies(ui.page, [uuid])
    row = "#sweepRanges .sweep-range-row[data-param=GRADUATED_SL]"
    ui.page.wait_for_selector(row, timeout=15000)
    # One group per step of the strategy's own schedule: a minutes range and a
    # % range, each "min, max, increment".
    step1 = f"{row} .sweep-graduated-axes[data-step='0']"
    step2 = f"{row} .sweep-graduated-axes[data-step='1']"
    ui.page.wait_for_selector(step1, timeout=15000)
    assert ui.page.inner_text(f"{step1} .sweep-graduated-axis-heading") == "Step 1: (30,-200)"
    assert ui.page.inner_text(f"{step2} .sweep-graduated-axis-heading") == "Step 2: (60,-100)"
    assert ui.page.get_attribute(f"{step1} input[data-axis=minutes]", "aria-label") == (
        "Graduated Stop Loss % Step minutes (min, max, increment) for step 1")
    assert ui.page.get_attribute(f"{step1} input[data-axis=pct]", "aria-label") == (
        "Graduated Stop Loss % Loss % (min, max, increment) for step 1")
    assert ui.page.input_value(f"{step1} input[data-axis=minutes]") == ""

    # One step swept: its minutes and % vary, the other step stays as written.
    ui.page.fill(f"{step1} input[data-axis=minutes]", "15, 45, 5")
    ui.page.fill(f"{step1} input[data-axis=pct]", "-200, -150, 10")
    ui.page.wait_for_function(
        """() => { const row = document.querySelector('#sweepRanges .sweep-range-row[data-param=GRADUATED_SL]');
            return row && row.querySelector('.sweep-count').textContent.trim() === '\u00d7 42'; }""",
        timeout=15000)
    assert ui.page.evaluate("strategyUI.collectSweepRanges().ranges") == {
        "GRADUATED_SL": {"ranges": "([15,45,5],[-200,-150,10])",
                         "base": "(30,-200),(60,-100)", "swept": [0]}}
    # The JS expansion mirrors the backend's.
    expansion = ui.page.evaluate(
        "StrategyUI.expandGraduatedStepRanges([[[15,45,5],[-200,-150,10]]], '(30,-200),(60,-100)', "
        "'GRADUATED_SL')")
    assert "error" not in expansion
    assert expansion["values"][0] == "(15,-200),(60,-100)"
    assert expansion["values"][-1] == "(45,-150),(60,-100)"
    assert len(expansion["values"]) == 42

    # A range whose minutes reach the other step's minute is refused in the row.
    ui.page.fill(f"{step1} input[data-axis=minutes]", "15, 60, 5")
    ui.page.wait_for_function(
        """() => { const row = document.querySelector('#sweepRanges .sweep-range-row[data-param=GRADUATED_SL]');
            return row && row.querySelector('.sweep-row-error').textContent.trim() !== ''; }""",
        timeout=15000)
    assert "two steps at one minute" in ui.page.inner_text(f"{row} .sweep-row-error")
    assert "GRADUATED_SL" not in ui.page.evaluate("strategyUI.collectSweepRanges().ranges")

    # The same ranges typed in the schedule box, against a one-step base.
    ui.page.fill(f"{row} .sweep-values", "([15,45,5],[-200,-150,10])")
    ui.page.fill(f"{step1} input[data-axis=minutes]", "")
    ui.page.fill(f"{step1} input[data-axis=pct]", "")
    ui.page.wait_for_function(
        """() => { const row = document.querySelector('#sweepRanges .sweep-range-row[data-param=GRADUATED_SL]');
            return row && row.querySelector('.sweep-count').textContent.trim() === '\u00d7 42'; }""",
        timeout=15000)
    ranges = ui.page.evaluate("strategyUI.collectSweepRanges().ranges")
    assert ranges["GRADUATED_SL"]["ranges"] == "([15,45,5],[-200,-150,10])"
    assert ranges["GRADUATED_SL"]["base"] == "(30,-200),(60,-100)"

    ui.page.screenshot(path="graduated_sweep_axes.png")