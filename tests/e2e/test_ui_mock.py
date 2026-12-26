"""End-to-end UI flow against a private mock-mode backend.

create strategy -> validate -> save -> edit + save round trip unchanged ->
launch a small grid sweep -> wait for completion (Results refresh by
themselves) -> results rows -> run detail with the equity curve -> scatter
with the Pareto front highlighted -> click a front point opens that run.
No console errors are allowed at any point.

Run explicitly (the default suite ignores tests/e2e):
    python -m pytest tests/e2e/test_ui_mock.py -q -p no:cacheprovider

Skips cleanly when Playwright or its Chromium build is not installed.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ui_harness import (  # noqa: E402,F401  (fixtures are used by name)
    brute_force_front,
    browser,
    http,
    pick_strategies,
    plotly,
    server,
    ui,
)

STRATEGY_ID = "e2e_mock_flow_pcs"
SEED_STRATEGY = "e2e_pareto_seed"


def _stored(db: Path, strategy_id: str):
    con = sqlite3.connect(str(db))
    try:
        return con.execute(
            "select name, signal_type, signal_config_json, starlark_code from strategies where strategy_id = ?",
            (strategy_id,),
        ).fetchone()
    finally:
        con.close()


def test_mock_flow_strategy_to_sweep_to_pareto(ui, server):
    page = ui.page
    ui.load()

    # --- create + validate + save ------------------------------------------
    page.click("#addStrategyBtn")
    ui.wait_open("strategyBuilderModal")
    assert page.evaluate("document.getElementById('strategyBuilderModal').contains(document.activeElement)")
    page.fill("#sbName", "E2E mock flow PCS")
    page.fill("#sbStrategyId", STRATEGY_ID)
    page.select_option("#sbSignalType", "time")
    page.select_option("#sbStructure", "pcs")
    page.click("#validateStrategyBtn")
    page.wait_for_function(
        "(() => { const t = document.getElementById('validationResult').innerText;"
        " return t.trim() && !/Validating/.test(t); })()")
    validation = page.inner_text("#validationResult")
    assert "Mock check only" in validation, validation
    page.click("#strategyBuilderForm button[type=submit]")
    ui.wait_closed("strategyBuilderModal")
    page.wait_for_function("(id) => strategyUI.strategies.some(s => s.strategy_id === id)", arg=STRATEGY_ID)
    saved = _stored(server["db"], STRATEGY_ID)
    assert saved is not None and saved[3], "saved strategy has generated Starlark"

    # --- edit + save without changes: the stored row is unchanged ----------
    uuid = page.evaluate("(id) => strategyUI.strategies.find(s => s.strategy_id === id).id", STRATEGY_ID)
    page.evaluate("(u) => strategyUI.openBuilder(u)", uuid)
    ui.wait_open("strategyBuilderModal")
    with page.expect_response(lambda r: r.request.method == "PUT" and uuid in r.url) as resp:
        page.click("#strategyBuilderForm button[type=submit]")
    assert resp.value.ok
    ui.wait_closed("strategyBuilderModal")
    after = _stored(server["db"], STRATEGY_ID)
    assert after[:3] == saved[:3], (saved[:3], after[:3])

    # --- launch a small grid sweep -------------------------------------------
    pick_strategies(page, [uuid])
    row = "#sweepRanges .sweep-range-row[data-param=SHORT_PUT_DELTA]"
    page.fill(f"{row} .sweep-values", "0.1, 0.12")
    assert page.inner_text("#totalCombinations") == "2"
    page.select_option("#sweepMode", "grid")
    page.fill("#sweepName", "e2e grid")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/sweeps")) as created:
        page.click("#startSweepBtn")
    body = created.value.request.post_data_json
    assert body["sweep_mode"] == "grid"
    assert body["objectives"] == [{"metric": "total_pnl", "direction": "maximize"}]
    assert body["grid_params"] == {"SHORT_PUT_DELTA": {"values": [0.1, 0.12]}}
    batch_id = created.value.json()["batch_id"]
    assert "queued" in ui.alert_text().lower()

    # --- wait for completion; Results refresh without a reload ---------------
    card = f"#sweepList [data-batch='{batch_id}']"
    page.wait_for_selector(card, timeout=15000)
    page.wait_for_function(
        "(id) => { const c = document.querySelector(`#sweepList [data-batch='${id}']`);"
        " return c && /completed/i.test(c.querySelector('.status-badge').innerText); }",
        arg=batch_id, timeout=120000)
    card_text = page.inner_text(card)
    assert "2/2" in card_text and "Duration" in card_text, card_text
    page.wait_for_function(
        "(id) => document.querySelectorAll('#runsTableBody tr[data-run]').length >= 2"
        " && resultsUI.runs.filter(r => r.batch_id === id).length >= 2",
        arg=batch_id, timeout=30000)
    rows = page.evaluate("resultsUI.runs.filter(r => r.batch_id === %d).map(r => r.id)" % batch_id)
    assert len(rows) == 2

    # The batch filter lists the sweep and narrows the table to it.
    page.select_option("#runsBatchFilter", str(batch_id))
    ui.wait_results_idle()
    page.wait_for_function("resultsUI.state === 'ready'")
    assert all(r == batch_id for r in page.evaluate("resultsUI.runs.map(r => r.batch_id)"))
    assert "of 2 runs" in page.inner_text("#runsPageInfo")

    # --- run detail with the equity curve ------------------------------------
    run_id = rows[0]
    page.click(f"#runsTableBody button[data-action=view][data-id='{run_id}']")
    ui.wait_open("runDetailModal")
    page.wait_for_function("(() => { const g = document.getElementById('runEquityPlot'); return g && g.data; })()")
    detail = http("GET", server["base"] + f"/api/runs/{run_id}")
    trace = ui.plot("runEquityPlot")[0]
    curve = detail["equity_curve"]
    assert trace["y"][0] == 0, "the curve starts from the starting capital (0 P&L)"
    first = curve[0].get("cum_pnl", curve[0].get("pnl"))
    assert abs(trace["y"][1] - float(first)) < 1e-6, "the first session's P&L is included"
    assert len(trace["x"]) == len(curve) + 1
    assert page.evaluate("document.getElementById('runDetailModal').contains(document.activeElement)")
    page.keyboard.press("Escape")
    ui.wait_closed("runDetailModal")

    # --- scatter with the Pareto front ---------------------------------------
    # Seed completed runs with distinct risk / return so the front is non-trivial
    # whatever the mock backend's sweep runs scored: every seeded P&L is above the
    # best existing one and every seeded drawdown at or above the lowest existing
    # one, so (low, top + 50) dominates every existing run and the front is
    # exactly the three seeded points marked below.
    existing = http("GET", server["base"] + "/api/runs?limit=500")["runs"]
    top = max([float(r["total_pnl"]) for r in existing if r.get("total_pnl") is not None] + [0.0])
    top = float(int(top) + 1)
    low = min([float(r["max_drawdown_pct"]) for r in existing if r.get("max_drawdown_pct") is not None] + [0.0])
    low = float(int(low) - (1 if low < 0 else 0))
    seeded = [
        {"strategy_id": SEED_STRATEGY, "params": {"SEED": i}, "status": "completed", "data_source": "mock",
         "total_pnl": top + pnl, "max_drawdown_pct": low + dd, "max_drawdown": (low + dd) * 100,
         "win_rate": 50.0, "sharpe_ratio": 1.0, "trade_count": 10}
        for i, (dd, pnl) in enumerate([(10, 200), (0, 50), (12, 90), (5, 100), (5, 40), (20, 150)])
    ]  # front: (+0, +50), (+5, +100), (+10, +200)
    result = http("POST", server["base"] + "/api/runs/import", {"runs": seeded, "default_data_source": "mock"})
    assert result["imported"] == len(seeded), result
    page.select_option("#runsBatchFilter", "")
    ui.wait_results_idle()
    page.click("#refreshRunsBtn")
    page.wait_for_function("resultsUI.state === 'ready' && resultsUI.plotRuns.length >= 8")
    page.select_option("#xParam", "metric:max_drawdown_pct")
    page.select_option("#yParam", "metric:total_pnl")
    assert page.is_checked("#paretoToggle")
    assert page.input_value("#paretoDirX") == "minimize"
    assert page.input_value("#paretoDirY") == "maximize"

    plotted = page.evaluate(
        "resultsUI.plotRuns.filter(r => r.status === 'completed' && r.max_drawdown_pct != null && r.total_pnl != null)"
        ".map(r => [r.id, Number(r.max_drawdown_pct), Number(r.total_pnl)])")
    expected = sorted(brute_force_front(plotted, "minimize", "maximize"))
    seeded_front = sorted(r[0] for r in plotted if (r[1] - low, r[2] - top) in {(0, 50), (5, 100), (10, 200)})
    assert expected == seeded_front and len(expected) == 3, plotted
    traces = ui.plot()
    front_trace = next(t for t in traces if (t["name"] or "").startswith("Pareto front"))
    assert sorted(front_trace["customdata"]) == expected
    stairs = [t for t in traces if t["mode"] == "lines"]
    assert stairs and stairs[0]["line"]["shape"] == "hv"
    assert "Pareto front of the two axes" in page.inner_text("#paretoStatus")

    # Clicking a front point opens that run.
    target = expected[0]
    ui.click_point(target)
    ui.wait_open("runDetailModal")
    assert page.inner_text("#runDetailTitle").startswith(f"Run #{target}")
    page.keyboard.press("Escape")
    ui.wait_closed("runDetailModal")
