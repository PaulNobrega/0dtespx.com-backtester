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


def test_graduated_sweep_axis_fields_sweep_minutes_and_pct(ui, server, seed):
    uuid = _make_graduated_strategy(ui, server)
    ui.load()
    pick_strategies(ui.page, [uuid])
    row = "#sweepRanges .sweep-range-row[data-param=GRADUATED_SL]"
    ui.page.wait_for_selector(row, timeout=15000)
    # One axis group per catalog axis, with Min / Max / Increment and a Values
    # override, labelled with the catalog axis labels.
    minutes = f"{row} .sweep-graduated-axes[data-axis=minutes]"
    pct = f"{row} .sweep-graduated-axes[data-axis=pct]"
    ui.page.wait_for_selector(minutes, timeout=15000)
    assert ui.page.inner_text(f"{minutes} .sweep-graduated-axis-heading") == "Step minutes"
    assert ui.page.inner_text(f"{pct} .sweep-graduated-axis-heading") == "Loss % cut-off"
    # The catalog defaults are placeholders only: a fresh row stays in
    # schedule-list mode, so the axis fields start blank.
    assert ui.page.input_value(f"{minutes} .sweep-axis-min") == ""
    assert ui.page.input_value(f"{minutes} .sweep-axis-max") == ""
    assert ui.page.input_value(f"{minutes} .sweep-axis-increment") == ""
    assert ui.page.input_value(f"{minutes} .sweep-axis-min") == ""
    assert ui.page.get_attribute(f"{minutes} .sweep-axis-min", "placeholder") == "15"
    assert ui.page.get_attribute(f"{minutes} .sweep-axis-max", "placeholder") == "120"
    assert ui.page.get_attribute(f"{pct} .sweep-axis-min", "placeholder") == "-200"
    assert ui.page.get_attribute(f"{pct} .sweep-axis-max", "placeholder") == "-80"

    # The minutes axis alone: each value rewrites the first step's minute of
    # the catalog template (the other step stays).
    ui.page.fill(f"{minutes} .sweep-axis-min", "15")
    ui.page.fill(f"{minutes} .sweep-axis-max", "30")
    ui.page.fill(f"{minutes} .sweep-axis-increment", "15")
    # The minutes axis is prefilled from its catalog defaults once touched:
    # the test fills all three, so this re-checks the typed values.
    assert ui.page.input_value(f"{minutes} .sweep-axis-min") == "15"
    ui.page.wait_for_function(
        """() => { const row = document.querySelector('#sweepRanges .sweep-range-row[data-param=GRADUATED_SL]');
            return row && row.querySelector('.sweep-count').textContent.trim() === '× 2'; }""",
        timeout=15000)
    assert ui.page.evaluate("strategyUI.collectSweepRanges().ranges") == {
        "GRADUATED_SL": {"axes": [{"axis": "minutes", "min": 15, "max": 30, "increment": 15}]}}
    # The JS expansion mirrors the backend's.
    assert ui.page.evaluate(
        "StrategyUI.expandGraduatedAxes('GRADUATED_SL', [{axis: 'minutes', min: 15, max: 30, increment: 15}], strategyUI.catalogDefinitions().GRADUATED_SL).values.join('; ')") == "(15,-200),(60,-100); (30,-200),(60,-100)"

    # Both axes: the % axis rewrites the first step's cut-off too. The
    # % axis's range fields are blank until filled, so fill all three; the
    # Values list then overrides them.
    ui.page.fill(f"{pct} .sweep-axis-min", "-200")
    ui.page.fill(f"{pct} .sweep-axis-max", "-80")
    ui.page.fill(f"{pct} .sweep-axis-increment", "10")
    ui.page.fill(f"{pct} .sweep-axis-values", "-200, -150")
    # 3, not 4: (30,-200),(60,-100) is generated by both axes and is counted once.
    ui.page.wait_for_function(
        """() => { const row = document.querySelector('#sweepRanges .sweep-range-row[data-param=GRADUATED_SL]');
            return row && row.querySelector('.sweep-count').textContent.trim() === '× 3'; }""",
        timeout=15000)
    ranges = ui.page.evaluate("strategyUI.collectSweepRanges().ranges")
    assert ranges["GRADUATED_SL"] == {"axes": [
        {"axis": "minutes", "min": 15, "max": 30, "increment": 15},
        {"axis": "pct", "values": [-200, -150]},
    ]}
    # A wrong-sign % for a stop loss is refused in the row, before sending.
    ui.page.fill(f"{pct} .sweep-axis-values", "100")
    ui.page.wait_for_function(
        """() => { const row = document.querySelector('#sweepRanges .sweep-range-row[data-param=GRADUATED_SL]');
            return row && row.querySelector('.sweep-row-error').textContent.trim() !== ''; }""",
        timeout=15000)
    assert "GRADUATED_SL" not in ui.page.evaluate("strategyUI.collectSweepRanges().ranges")

    ui.page.screenshot(path="graduated_sweep_axes.png")
