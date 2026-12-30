"""Regression tests for the queue, results, run detail, Pareto and sweep-form UI.

The page is served by a private mock-mode backend (see ui_harness.py) and
every backend endpoint is the real one: runs and sweep batches are written
into the server's database by the ``seed`` fixture (or produced by real mock
sweeps), so progress, rate / ETA, batch membership, Pareto ranks, 409 and 422
answers all come from the merged backend.

Three ``page.route`` stubs remain, each for a situation mock mode cannot
produce (documented at the test):

* ``test_objectives_fall_back_to_the_builtin_list``: ``GET /api/metrics``
  answering 404 (the real backend always serves it; the fallback list is
  for older backends).
* ``test_header_health_uses_api_reachable``: a *live*-mode health answer
  (``api_reachable`` true / false) and an unreachable backend (503); in mock
  mode ``api_reachable`` is always null.
* ``test_health_chip_follows_the_socket_back_after_an_outage``: ``GET
  /api/health`` answering 503 while the socket is dropped. A real outage
  cannot be produced without stopping the shared test server, which every
  other test of the module uses.

Some tests replace a client function in the page (no request is stubbed):
``test_422_list_details_name_the_field`` switches off the form's own idle
check (``strategyUI.idleProblem``) to reach the backend's 422 list;
``test_a_plan_whose_every_combination_is_refused_is_red_and_blocks_start``
switches off the rows' own value check (``strategyUI.sweepValueRefusal``,
which marks a VIX minimum above the strategy's maximum on the row) to reach
the backend plan's refused counts;
``test_a_status_event_during_a_load_is_not_lost`` holds ``api.listSweeps``
answers (each request still reaches the backend) to order a status event
inside a load; ``test_plan_endpoint_is_found_after_a_failed_schema_read``
fails the page's first ``/openapi.json`` read (``api.request``) once, as a
backend restarting while the page opens would;
``test_plan_preview_uses_the_backend_plan_when_it_is_served`` answers
``api.planSweep`` with adaptive-mode bounds, which a mock grid plan never has;
``test_plan_and_start_say_while_they_wait_for_the_backend`` wraps
``api.planSweep`` / ``api.createSweep`` to hold their answers (each request
still reaches the real backend, or is failed on purpose with a 500 / 503 that
a healthy mock server never gives), so the waiting states can be seen.

Run explicitly (the default suite ignores tests/e2e):
    python -m pytest tests/e2e/test_ui_results.py -q -p no:cacheprovider
"""

from __future__ import annotations

import json
import random
import re
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ui_harness import (  # noqa: E402,F401  (fixtures are used by name)
    brute_force_front,
    browser,
    iso,
    make_ui,
    pick_strategies,
    plotly,
    seed,
    server,
    ui,
    window,
)

DASH = "\u2014"
OBJECTIVE = [{"metric": "total_pnl", "direction": "maximize"}]
PARETO_OBJECTIVES = [{"metric": "total_pnl", "direction": "maximize"},
                     {"metric": "max_drawdown_pct", "direction": "minimize"}]


@pytest.fixture(autouse=True)
def _fresh(seed):
    """Every test starts without runs or sweeps (the strategy library stays)."""
    yield


def drop_errors(ui, *fragments):
    ui.errors[:] = [e for e in ui.errors if not any(f in e for f in fragments)]


def card(ui, sid: int) -> str:
    return ui.page.inner_text(f"#sweepList [data-batch='{sid}']")


def card_buttons(ui, sid: int) -> list[str]:
    return ui.page.evaluate(
        "(id) => [...document.querySelectorAll(`#sweepList [data-batch='${id}'] button[data-action]`)]"
        ".map(b => b.dataset.action)", sid)


def control_buttons(ui, sid: int) -> list[str]:
    return [a for a in card_buttons(ui, sid) if a in ("pause", "resume", "cancel")]


def table_cells(ui, rid: int) -> dict:
    return ui.page.evaluate(
        """(id) => { const tr = document.querySelector(`#runsTableBody tr[data-run='${id}']`);
            const out = {}; tr.querySelectorAll('td').forEach(td => {
                const key = [...td.classList].find(c => c.startsWith('col-'));
                out[key.slice(4)] = td.innerText.trim(); }); return out; }""", rid)


def detail_metrics(ui) -> dict:
    return ui.page.evaluate(
        "Object.fromEntries([...document.querySelectorAll('#runDetailContent .metric-row')]"
        ".map(r => [r.querySelector('dt').innerText, r.querySelector('dd').innerText]))")


def run_rows(ui) -> int:
    return ui.page.evaluate("document.querySelectorAll('#runsTableBody tr[data-run]').length")


def long_grid(strategy: dict) -> dict:
    """POST /api/sweeps body of a 5,000-candidate grid (about 25 s in mock mode)."""
    return {
        "name": "long grid", "strategy_ids": [strategy["id"]], "sweep_mode": "grid",
        "objectives": OBJECTIVE,
        "grid_params": {"SHORT_PUT_DELTA": {"min": 0.2, "max": 0.449, "increment": 0.001},
                        "STOP_LOSS_PCT": {"min": 100, "max": 290, "increment": 10}},
    }


# ---------------------------------------------------------------------------
# Queue (UI-6, MET-16, OPT-15, B-13, UI-18, B-14, UI-3, B-18)
# ---------------------------------------------------------------------------


def test_errors_button_lists_the_failed_runs_of_the_batch(ui, seed):
    a = seed.sweep(status="completed", total=3, completed=1, failed=2)
    b = seed.sweep(status="failed", total=2, completed=0, error_message="Strategy not found")
    c = seed.sweep(status="completed")
    r1 = seed.run(a, status="failed", error_message="Backtest preview error: <b>bad</b> source")
    r2 = seed.run(a, status="failed", error_message="timeout after 3600s")
    seed.run(a)
    ui.load()
    assert "errors" in card_buttons(ui, a)
    assert "errors" in card_buttons(ui, b) and "cancel" not in card_buttons(ui, b)
    assert "errors" not in card_buttons(ui, c)

    ui.page.click(f"#sweepList [data-batch='{a}'] button[data-action=errors]")
    ui.wait_open("infoModal")
    assert any({"batch_id": str(a), "status": "failed"}.items() <= q.items() for q in ui.queries("/api/runs"))
    text = ui.page.inner_text("#infoModalContent")
    assert "Backtest preview error: <b>bad</b> source" in text  # shown as text, not markup
    assert "timeout after 3600s" in text and "2 failed runs" in text
    assert ui.page.evaluate("document.querySelector('#infoModalContent b')") is None
    # "Show in Results" filters the table by this batch and status.
    ui.page.click("#infoModalContent >> text=Show in Results")
    ui.wait_closed("infoModal")
    ui.page.wait_for_function(f"resultsUI.state === 'ready' && resultsUI.filters.batch_id === '{a}'")
    assert ui.page.input_value("#runsBatchFilter") == str(a)
    assert ui.page.input_value("#runsStatusFilter") == "failed"
    assert sorted(ui.page.evaluate("resultsUI.runs.map(r => r.id)")) == sorted([r1, r2])

    ui.page.click(f"#sweepList [data-batch='{b}'] button[data-action=errors]")
    ui.wait_open("infoModal")
    text = ui.page.inner_text("#infoModalContent")
    assert "Sweep error: Strategy not found" in text and "No failed runs" in text


def test_errors_dialog_trusts_the_servers_batch_membership(ui, seed):
    """A failed member run produced by an earlier batch is still a failure of this batch."""
    mine = seed.sweep(status="completed", total=2, completed=0, failed=2)
    earlier = seed.sweep(status="completed", total=2, completed=0, failed=2)
    own = seed.run(mine, status="failed", error_message="boom 1")
    # Re-run in this batch and updated in place: keeps the batch_id of the earlier batch.
    shared = seed.run(earlier, status="failed", error_message="boom 2")
    seed.link(mine, shared)
    seed.run(earlier, status="failed", error_message="not a member")
    ui.load()
    ui.page.click(f"#sweepList [data-batch='{mine}'] button[data-action=errors]")
    ui.wait_open("infoModal")
    text = ui.page.inner_text("#infoModalContent")
    assert "boom 1" in text and "boom 2" in text and "not a member" not in text
    assert "2 failed runs" in text and "Showing" not in text
    assert sorted(ui.page.evaluate(
        "[...document.querySelectorAll('#infoModalContent .error-list-head button')].map(b => b.innerText)"
    )) == sorted([f"Run #{own}", f"Run #{shared}"])


def _rate_eta(text: str):
    rate = re.search(r"Rate ([\d.]+) runs/s \(([\d.]+)/min\)", text)
    eta = re.search(r"ETA (?:(\d+)m )?(\d+)s", text)
    return (float(rate.group(1)) if rate else None,
            int(eta.group(1) or 0) * 60 + int(eta.group(2)) if eta else None)


def test_queue_card_shows_progress_rate_eta_and_times(ui, seed):
    """Rate and ETA are the backend's (GET /api/sweeps/{id}/progress): completed +
    failed per second of *active* time, ETA = remaining at that backtest rate (cache
    hits take no platform time, so they do not raise it)."""
    s1 = seed.sweep(status="running", total=10, completed=3, skipped=1, failed=1, started_ago=60)
    s2 = seed.sweep(status="running", total=4, completed=0, started_ago=20)
    s3 = seed.sweep(status="completed", total=2, completed=2, started_ago=600, ended_ago=480)
    # Started 10 min ago but paused for 580 s of it: 20 s of active time (UI-18).
    s4 = seed.sweep(status="running", total=10, completed=5, started_ago=600, paused_seconds=580)
    seeded = time.monotonic()
    progress = seed.get(f"/api/sweeps/{s4}/progress")
    assert abs(progress["requests_per_second"] - 0.25) < 0.01 and 15 <= progress["eta_seconds"] <= 21, progress
    ui.load()
    ui.page.wait_for_selector(f"#sweepList [data-batch='{s1}']")
    ui.page.wait_for_function(f"queueUI.progress[{s4}] && queueUI.progress[{s1}]")
    text = card(ui, s1)
    assert "5/10" in text and "Completed: 3" in text and "Skipped (cached): 1" in text and "Failed: 1" in text
    rate, eta = _rate_eta(text)
    lag = time.monotonic() - seeded  # active time that passed since seeding
    assert rate is not None and abs(rate - 4 / 60) < 0.01, text  # cache hits are not platform requests
    # 5 remaining at 4 backtests per 60 s (+ lag) of active time: 75 s (+ 1.25 x lag), counting
    # down from when the page fetched it (not the 60 s of 5 processed per minute).
    assert eta is not None and 75 - lag - 1 <= eta <= 75 + 1.25 * lag + 1, (lag, text)
    assert "Started" in text and "Elapsed" in text

    rate, eta = _rate_eta(card(ui, s4))
    # About 5 / 20 s, not the wall-clock 5 / 600. The active time grows while
    # the test runs: by the time the page fetched the progress it is 20 s plus
    # at most ``lag`` (seconds since seeding; a loaded machine needs a few to
    # load the page).
    lag = time.monotonic() - seeded
    assert rate is not None and 5 / (20 + lag) - 0.02 <= rate <= 0.27, (lag, card(ui, s4))
    assert eta is not None and 12 <= eta <= 23 + lag, (lag, card(ui, s4))  # not 10 min
    # The backend ETA counts down from when it was fetched; a paused sweep's does
    # not. Without backend values (older backend) both are estimated locally.
    counted = ui.page.evaluate("""() => {
        const now = Date.now();
        const p = { requests_per_second: 0.25, eta_seconds: 20, fetchedAt: now - 5000 };
        const c = { done: 5, total: 10 };
        const at = (status, prog, ago) => QueueUI.rateAndEta(
            { status, started_at: new Date(now - ago * 1000).toISOString() }, c, prog, now);
        const local = at('running', { requests_per_second: null, eta_seconds: null }, 100);
        return [at('running', p, 600).eta, at('paused', p, 600).eta, at('completed', p, 600).eta,
                at('running', p, 600).rate, Math.round(local.rate * 1000) / 1000, Math.round(local.eta)];
    }""")
    assert counted == [15, 20, None, 0.25, 0.05, 100]

    text2 = card(ui, s2)
    assert "ETA after the first result" in text2 and "Rate" not in text2
    assert ui.page.evaluate(f"document.querySelector(\"#sweepList [data-batch='{s2}'] .sweep-progress\")"
                            ".classList.contains('sweep-progress-live')")
    text3 = card(ui, s3)
    assert "Ended" in text3 and "Duration 2m 00s" in text3 and "ETA" not in text3
    # One verb for running and finished cards.
    assert "2/2 processed" in text3 and "5/10 processed" in card(ui, s1) and "evaluated" not in text3
    assert "Concurrency: 1" in text3

    # Aggregate bar: active sweeps only, labelled.
    label = ui.page.inner_text("#activeProgressLabel")
    assert label.startswith("Active sweeps (3): 10/24 processed"), label
    stats = ui.page.inner_text("#queueStats")
    assert "FAILED" in stats.upper() and "CANCELLED" in stats.upper()
    # The elapsed time ticks between refreshes.
    before = ui.page.inner_text(f"[data-timing='{s2}']")
    ui.page.wait_for_timeout(2100)
    assert ui.page.inner_text(f"[data-timing='{s2}']") != before


def test_queue_controls_follow_status_and_show_backend_answers(ui, seed):
    """Pause / resume / cancel a real running mock sweep; 409s are the backend's own."""
    foreign = seed.sweep(status="paused", total=4, completed=1)  # run by another server process
    done = seed.sweep(status="completed")
    ui.load()
    real = seed.start_sweep(long_grid(seed.strategy("SHORT_PUT_DELTA", "STOP_LOSS_PCT")))
    assert real["total"] == 5000 and real["search_space"] == 5000, real
    rid = real["batch_id"]
    ui.page.wait_for_selector(f"#sweepList [data-batch='{rid}'] button[data-action=pause]", timeout=15000)
    assert control_buttons(ui, rid) == ["pause", "cancel"] and "delete" not in card_buttons(ui, rid)
    assert control_buttons(ui, foreign) == ["resume", "cancel"] and "delete" not in card_buttons(ui, foreign)
    assert "cancel" not in card_buttons(ui, done) and "delete" in card_buttons(ui, done)

    ui.page.click(f"#sweepList [data-batch='{rid}'] button[data-action=pause]")
    ui.page.wait_for_selector(f"#sweepList [data-batch='{rid}'] button[data-action=resume]", timeout=10000)
    assert ui.posted(f"/api/sweeps/{rid}/control")[-1] == {"action": "pause"}
    assert seed.get(f"/api/sweeps/{rid}")["status"] == "paused"
    assert "ETA paused" in card(ui, rid)
    ui.page.click(f"#sweepList [data-batch='{rid}'] button[data-action=resume]")
    ui.page.wait_for_selector(f"#sweepList [data-batch='{rid}'] button[data-action=pause]", timeout=10000)
    assert seed.get(f"/api/sweeps/{rid}")["status"] == "running"

    # The paused sweep of another process cannot be resumed here (409, the backend's reason).
    ui.page.click(f"#sweepList [data-batch='{foreign}'] button[data-action=resume]")
    assert ui.alert_title() == f"Cannot resume sweep #{foreign}"
    assert "This sweep is not running in this server process; cancel it instead." in ui.alert_text()
    ui.page.wait_for_function("document.getElementById('alertModal').style.display !== 'block'")
    ui.page.evaluate(f"queueUI.controlSweep({done}, 'resume')")
    assert ui.alert_title() == f"Cannot resume sweep #{done}"
    assert "Only a paused sweep can be resumed; this one is completed." in ui.alert_text()
    drop_errors(ui, "status of 409")

    # Cancelling cannot be undone, so the card asks first; "Keep running" changes nothing.
    ui.page.click(f"#sweepList [data-batch='{rid}'] button[data-action=cancel]")
    ui.wait_open("confirmModal")
    message = ui.page.inner_text("#confirmMessage")
    assert f"Cancel sweep #{rid}" in message and "of 5,000 runs are done" in message, message
    assert "cannot be undone" in message and "btn-danger" in ui.page.get_attribute("#confirmOkBtn", "class")
    ui.page.click("#confirmCancelBtn")
    ui.wait_closed("confirmModal")
    assert {"action": "cancel"} not in ui.posted(f"/api/sweeps/{rid}/control")
    assert seed.get(f"/api/sweeps/{rid}")["status"] == "running"
    ui.page.click(f"#sweepList [data-batch='{rid}'] button[data-action=cancel]")
    ui.wait_open("confirmModal")
    ui.page.click("#confirmOkBtn")
    ui.page.wait_for_selector(f"#sweepList [data-batch='{rid}'] button[data-action=delete]", timeout=15000)
    assert seed.get(f"/api/sweeps/{rid}")["status"] == "cancelled"
    assert control_buttons(ui, rid) == []

    # "Delete Finished" leaves the paused sweep alone.
    ui.page.click("#deleteAllSweepsBtn")
    ui.wait_open("confirmModal")
    assert "Delete 2 finished sweeps (" in ui.page.inner_text("#confirmMessage")
    ui.page.click("#confirmOkBtn")
    ui.page.wait_for_function(f"document.querySelector(\"#sweepList [data-batch='{done}']\") === null"
                              f" && document.querySelector(\"#sweepList [data-batch='{rid}']\") === null")
    assert [s["id"] for s in seed.get("/api/sweeps")] == [foreign]


def test_deleting_a_sweep_refreshes_results(ui, seed):
    sid = seed.sweep()
    seed.run(sid)
    seed.run(sid)
    ui.load()
    assert run_rows(ui) == 2
    ui.page.click(f"#sweepList [data-batch='{sid}'] button[data-action=delete]")
    ui.wait_open("confirmModal")
    ui.page.click("#confirmOkBtn")
    ui.page.wait_for_function("document.querySelectorAll('#runsTableBody tr[data-run]').length === 0", timeout=10000)
    assert "No runs yet" in ui.page.inner_text("#runsTableBody")
    assert seed.get("/api/runs")["total"] == 0  # the backend deleted the batch's runs


def test_results_refresh_by_themselves_when_a_batch_finishes(ui, seed):
    """A real mock sweep: the WebSocket status events refresh queue and results."""
    strategy = seed.strategy("SHORT_PUT_DELTA")
    ui.load()
    ui.page.wait_for_function("sweepEvents.connected", timeout=10000)
    assert ui.page.evaluate("queueUI._pollMs") == 15000  # polling is only the fallback now
    assert "No runs yet" in ui.page.inner_text("#runsTableBody")
    res = seed.start_sweep({"name": "finishes", "strategy_ids": [strategy["id"]], "sweep_mode": "grid",
                            "objectives": OBJECTIVE, "grid_params": {"SHORT_PUT_DELTA": {"values": [0.2, 0.25]}}})
    assert res["total"] == 2
    # Well inside the 15 s fallback poll: driven by the sweep_status events.
    ui.page.wait_for_function("document.querySelectorAll('#runsTableBody tr[data-run]').length === 2", timeout=8000)
    ui.page.wait_for_function(
        f"queueUI.sweeps.some(s => s.id === {res['batch_id']} && s.status === 'completed')", timeout=8000)


def test_auto_reloads_refetch_the_chart_dataset_sparingly(ui, seed):
    """MET-V4 / UI-5: progress reloads the table page; the paged scatter dataset is
    refetched when a batch finishes, or PLOT_REFRESH_MS later (caught up by itself)."""
    batch = seed.sweep(total=5)
    for _ in range(5):
        seed.run(batch)
    ui.load()

    def plot_fetches() -> int:  # fetchAllRuns pages (limit 500); table pages use the page size
        return sum(1 for q in ui.queries("/api/runs") if q.get("limit") == "500")

    def changed(detail: dict):
        ui.page.evaluate("(d) => document.dispatchEvent(new CustomEvent('runs:changed', {detail: d}))", detail)

    base = plot_fetches()
    assert base >= 1

    # A running batch made progress: the new run is in the table, the dataset is not refetched.
    new = seed.run(batch)
    changed({"batchIds": [batch], "finished": []})
    ui.page.wait_for_selector(f"#runsTableBody tr[data-run='{new}']", timeout=10000)
    assert plot_fetches() == base
    assert ui.page.evaluate("resultsUI.plotRuns.length") == 5
    assert "chart data from" in ui.page.inner_text("#resultsUpdated")

    # The batch finished: the dataset is refetched at once.
    seed.run(batch)
    changed({"batchIds": [batch], "finished": [batch]})
    ui.page.wait_for_function("resultsUI.plotRuns.length === 7 && resultsUI.state === 'ready'", timeout=10000)
    assert plot_fetches() == base + 1
    assert "chart data from" not in ui.page.inner_text("#resultsUpdated")

    # Sorting and paging reload only the table page.
    ui.page.click("#runsTableHead button[data-sort=total_pnl]")
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.sort.field === 'total_pnl'")
    assert plot_fetches() == base + 1

    # A skipped refetch is caught up PLOT_REFRESH_MS after the last one, with no further event.
    ui.page.evaluate("ResultsUI.PLOT_REFRESH_MS = 8000")
    last = seed.run(batch, total_pnl=99999.0)  # sorts first by total_pnl desc
    changed({"batchIds": [batch]})
    ui.page.wait_for_selector(f"#runsTableBody tr[data-run='{last}']", timeout=10000)
    assert ui.page.evaluate("resultsUI.plotRuns.length") == 7
    ui.page.wait_for_function("resultsUI.plotRuns.length === 8 && resultsUI.state === 'ready'", timeout=15000)
    assert plot_fetches() == base + 2
    assert "chart data from" not in ui.page.inner_text("#resultsUpdated")


# ---------------------------------------------------------------------------
# Values: zero vs null, drawdown magnitudes, stats_basis, sources (UI-16,
# MET-20, B-9..B-11, B-18, UI-7)
# ---------------------------------------------------------------------------


def test_zero_and_null_render_distinctly_with_sources(ui, seed):
    zero = seed.run(total_pnl=0, net_pnl=0, cagr_pct=0, win_rate=0, sharpe_ratio=0, max_drawdown=0,
                    max_drawdown_pct=0, trade_count=0, winning_trades=0, losing_trades=0, data_source="live")
    null = seed.run(total_pnl=None, net_pnl=None, cagr_pct=None, win_rate=None, sharpe_ratio=None,
                    max_drawdown=None, max_drawdown_pct=None, trade_count=None, winning_trades=None,
                    losing_trades=None, stats_basis=None, data_source=None)  # a legacy untagged row
    mock = seed.run()
    stored = {r["id"]: r for r in seed.get("/api/runs")["runs"]}
    assert stored[zero]["total_pnl"] == 0 and stored[null]["total_pnl"] is None
    assert stored[null]["data_source"] == "unknown"
    ui.load()
    z = table_cells(ui, zero)
    assert z["total_pnl"] == "$0.00" and z["cagr_pct"] == "0.00%" and z["win_rate"] == "0.0%"
    assert z["sharpe_ratio"] == "0.00" and z["max_drawdown_pct"] == "0.00%"
    assert z["trade_count"].startswith("0") and "no fills" in z["trade_count"].lower()
    assert z["data_source"] == "LIVE"
    n = table_cells(ui, null)
    for key in ("total_pnl", "cagr_pct", "win_rate", "sharpe_ratio", "max_drawdown_pct", "trade_count"):
        assert n[key] == DASH, (key, n[key])
    assert n["data_source"] == "UNKNOWN" and table_cells(ui, mock)["data_source"] == "MOCK"

    ui.page.click(f"#runsTableBody button[data-action=view][data-id='{zero}']")
    ui.wait_open("runDetailModal")
    m = detail_metrics(ui)
    assert m["Win rate"] == "0.00%" and m["Trades"] == "0" and m["Sharpe ratio"] == "0.000"
    assert m["Net P&L"] == "$0.00" and m["Max drawdown"] == "$0.00 (0.00%)"
    assert "never filled an order" in ui.page.inner_text("#runDetailContent")
    assert "LIVE" in ui.page.inner_text("#runDetailContent .run-detail-head").upper()
    ui.page.keyboard.press("Escape")
    ui.page.click(f"#runsTableBody button[data-action=view][data-id='{null}']")
    ui.wait_open("runDetailModal")
    m = detail_metrics(ui)
    assert m["Win rate"] == DASH and m["Trades"] == DASH and m["Max drawdown"] == f"{DASH} ({DASH})"


def test_run_detail_follows_the_metrics_contract(ui, seed):
    r = seed.run(total_pnl=-12498.24, net_pnl=0, max_drawdown=12774.0, max_drawdown_pct=12.76,
                 stats_basis="session", trade_count=1046, winning_trades=379, losing_trades=667,
                 breakeven_trades=0, win_rate=36.2, warnings=["Starting capital assumed: $100,000."])
    # Stored before the metrics audit: signed drawdowns, no metrics_version.
    legacy = seed.run(max_drawdown=-456.78, max_drawdown_pct=-35.71, trade_count=2734,
                      winning_trades=500, losing_trades=533, stats_basis="trade", metrics_version=None)
    ui.load()
    assert "sessions" in table_cells(ui, r)["trade_count"]
    assert table_cells(ui, r)["max_drawdown_pct"] == "-12.76%"
    ui.page.click(f"#runsTableBody button[data-action=view][data-id='{r}']")
    ui.wait_open("runDetailModal")
    m = detail_metrics(ui)
    assert m["Max drawdown"] == "-$12,774.00 (-12.76%)"
    assert m["Total P&L"] == "-$12,498.24" and m["Net P&L"] == "$0.00"  # shown, not hidden (B-10)
    assert m["Traded sessions"] == "1,046" and m["Winning sessions"] == "379"
    assert "Trades" not in m
    content = ui.page.inner_text("#runDetailContent")
    assert "Starting capital assumed" in content
    assert "Counts disagree" not in content and "older backtester version" not in content
    ui.page.keyboard.press("Escape")
    ui.page.click(f"#runsTableBody button[data-action=view][data-id='{legacy}']")
    ui.wait_open("runDetailModal")
    m = detail_metrics(ui)
    assert m["Max drawdown"] == "-$456.78 (-35.71%)"  # legacy signed values render the same way
    content = ui.page.inner_text("#runDetailContent")
    assert "Counts disagree: wins + losses = 1033, but trades = 2734." in content
    assert "older backtester version" in content  # the backend's legacy-metrics warning


# ---------------------------------------------------------------------------
# Correlator (MET-7, UI-20) and Pareto front
# ---------------------------------------------------------------------------


def test_failed_and_metricless_runs_are_not_plotted(ui, seed):
    one = seed.run(cagr_pct=4.0, win_rate=65.0, total_pnl=1234.56)
    two = seed.run(cagr_pct=0, win_rate=0, total_pnl=0)
    seed.run(status="failed", error_message="boom")
    seed.run(cagr_pct=None, win_rate=66.7, total_pnl=250)
    five = seed.run(cagr_pct=12.5, win_rate=66.7, total_pnl=None)
    ui.load()
    ui.page.select_option("#xParam", "metric:cagr_pct")
    ui.page.select_option("#yParam", "metric:win_rate")
    ui.page.select_option("#colorMetric", "metric:total_pnl")
    # The point traces (the Pareto highlight repeats some of their points).
    traces = [t for t in ui.plot() if t["mode"] == "markers" and not (t["name"] or "").startswith("Pareto front")]
    ids = sorted(i for t in traces for i in t["customdata"])
    assert ids == sorted([one, two, five]), "the failed run and the null-CAGR run are not plotted; real zeros are"
    colored = next(t for t in traces if t["name"] == "Runs")
    assert sorted(colored["marker"]["color"]) == [0, 1234.56]
    grey = next(t for t in traces if t["name"].startswith("No "))
    assert grey["customdata"] == [five], "a missing colour value is not drawn as 0"
    note = ui.page.inner_text("#correlatorNote")
    assert "1 failed run not plotted" in note and "1 run without a value" in note


def test_client_pareto_front_matches_a_reference(ui):
    ui.load()
    rng = random.Random(7)
    for dx in ("maximize", "minimize"):
        for dy in ("maximize", "minimize"):
            for size in (1, 2, 7, 40, 200):
                pts = [(i, rng.randint(0, 9), rng.randint(0, 9)) for i in range(size)]
                got = ui.page.evaluate(
                    "([pts, dx, dy]) => ResultsUI.paretoFront(pts.map(([id, x, y]) => ({id, x, y})), dx, dy)"
                    ".map(p => [p.id, p.x, p.y])", [pts, dx, dy])
                assert sorted(g[0] for g in got) == sorted(brute_force_front(pts, dx, dy)), (dx, dy, size)
                # Staircase order: x moves monotonically towards worse, y towards better.
                xs = [g[1] for g in got]
                assert xs == sorted(xs, reverse=(dx == "maximize"))


def test_pareto_batch_uses_the_server_front(ui, seed):
    pid = seed.sweep(sweep_mode="pareto", objectives=PARETO_OBJECTIVES, total=5)
    a = seed.run(pid, max_drawdown_pct=10, total_pnl=100)
    b = seed.run(pid, max_drawdown_pct=5, total_pnl=50)
    c = seed.run(pid, max_drawdown_pct=20, total_pnl=200)
    d = seed.run(pid, max_drawdown_pct=25, total_pnl=20)
    seed.run(pid, max_drawdown_pct=None, total_pnl=500)  # no drawdown: left out of the front
    grid = seed.sweep(sweep_mode="grid")
    seed.run(grid)
    server_front = seed.get(f"/api/sweeps/{pid}/pareto")
    assert sorted(r["id"] for r in server_front["front"]) == sorted([a, b, c])
    assert server_front["ranks"][str(d)] == 1 and server_front["total"] == 5 and server_front["excluded_count"] == 1
    seed.db.set_batch_summary(pid, pareto_size=len(server_front["front"]))
    ui.load()
    assert "pareto" in card_buttons(ui, pid) and "pareto" not in card_buttons(ui, grid)
    assert "Pareto front: 3 runs" in card(ui, pid)
    ui.page.click(f"#sweepList [data-batch='{pid}'] button[data-action=pareto]")
    ui.page.wait_for_function(
        f"resultsUI.state === 'ready' && resultsUI.filters.batch_id === '{pid}' && resultsUI._frontSource")
    assert ui.page.input_value("#xParam") == "metric:max_drawdown_pct"
    assert ui.page.input_value("#yParam") == "metric:total_pnl"
    assert ui.queries(f"/api/sweeps/{pid}/pareto"), "the server front was requested"
    assert ui.page.evaluate("resultsUI._frontSource") == "server"
    traces = ui.plot()
    highlighted = next(t for t in traces if (t["name"] or "").startswith("Pareto front"))
    assert sorted(highlighted["customdata"]) == sorted([a, b, c])
    assert any(t["mode"] == "lines" for t in traces)
    status = ui.page.inner_text("#paretoStatus")
    # One sentence: the front out of the sweep's runs, its objectives and what was left out.
    # The objectives are worded as on the queue cards ("Max drawdown % (min)").
    assert status.startswith("Pareto front of the sweep: 3 of 5 runs (Total P&L (max), Max drawdown % (min))"), status
    assert "rank" not in status and status.count("3 of") == 1, status
    assert "; 1 without a value for every objective left out." in status, status
    # The hover says it in words (0-based ranks; no crowding distance).
    hovers = {cd: t for tr in traces for cd, t in zip(tr.get("customdata") or [], tr.get("text") or [])}
    assert "On the Pareto front" in hovers[a] and "crowding" not in hovers[a].lower(), hovers[a]
    assert "Behind the Pareto front (layer 2" in hovers[d], hovers[d]
    assert ui.page.evaluate(f"resultsUI.serverPareto.ranks['{d}']") == 1  # 0-based ranks
    assert ui.page.is_disabled("#paretoDirX")
    ui.click_point(c)
    ui.wait_open("runDetailModal")
    assert ui.page.inner_text("#runDetailTitle").startswith(f"Run #{c}")
    ui.page.keyboard.press("Escape")

    # Toggling the front off removes the highlight.
    ui.page.uncheck("#paretoToggle")
    assert not any((t["name"] or "").startswith("Pareto front") for t in ui.plot())


def test_server_front_failure_falls_back_to_the_browser(ui, seed):
    """A pareto batch stored without objectives: the backend answers 422."""
    pid = seed.sweep(sweep_mode="pareto", objectives=[])
    a = seed.run(pid, max_drawdown_pct=10, total_pnl=100)
    b = seed.run(pid, max_drawdown_pct=5, total_pnl=50)
    seed.run(pid, max_drawdown_pct=12, total_pnl=90)
    status, body = seed.call("GET", f"/api/sweeps/{pid}/pareto")
    assert status == 422 and "no stored objectives" in body["detail"], body
    ui.load()
    ui.page.evaluate(f"queueUI.showInResults({pid}, {{pareto: true}})")
    ui.page.wait_for_function(f"resultsUI.state === 'ready' && resultsUI.filters.batch_id === '{pid}'")
    ui.page.select_option("#xParam", "metric:max_drawdown_pct")
    ui.page.select_option("#yParam", "metric:total_pnl")
    ui.page.select_option("#paretoDirX", "minimize")
    ui.page.select_option("#paretoDirY", "maximize")
    ui.page.wait_for_function("resultsUI._frontSource === 'client'")
    highlighted = next(t for t in ui.plot() if (t["name"] or "").startswith("Pareto front"))
    assert sorted(highlighted["customdata"]) == sorted([a, b])
    text = ui.page.inner_text("#paretoStatus")
    assert "computed here instead" in text and "no stored objectives" in text, text
    drop_errors(ui, "status of 422")


# ---------------------------------------------------------------------------
# Table: sort, filter, pagination beyond 100, delete-all count (OPT-15, UI-5, UI-20)
# ---------------------------------------------------------------------------


def test_table_sorts_filters_and_pages_beyond_100(ui, seed):
    odd, even = seed.sweep(total=125), seed.sweep(total=125)
    pnl = {}
    for i in range(1, 251):
        rid = seed.run(odd if i % 2 else even, total_pnl=float(i * 7 % 251),
                       strategy_id="alpha" if i % 3 else "beta")
        pnl[rid] = float(i * 7 % 251)
    ui.load()
    assert ui.page.inner_text("#runsPageInfo") == "Showing 1\u2013100 of 250 runs"
    assert ui.page.evaluate("resultsUI.plotRuns.length") == 250, "the correlator sees every run"
    ui.page.click("#runsNextPage")
    ui.page.wait_for_function("document.getElementById('runsPageInfo').innerText.startsWith('Showing 101')")
    assert any(q.get("offset") == "100" and q.get("limit") == "100" for q in ui.queries("/api/runs"))

    ui.page.click("#runsTableHead button[data-sort=total_pnl]")
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.sort.field === 'total_pnl'")
    assert any(q.get("sort") == "total_pnl" and q.get("order") == "desc" and q.get("offset") == "0"
               for q in ui.queries("/api/runs"))
    shown = ui.page.evaluate("resultsUI.runs.map(r => r.total_pnl)")
    assert shown == sorted(shown, reverse=True) and shown[0] == max(pnl.values())
    assert ui.page.get_attribute("#runsTableHead th.col-total_pnl", "aria-sort") == "descending"
    # Drawdown sorts best (lowest) first on its first click.
    ui.page.click("#runsTableHead button[data-sort=max_drawdown_pct]")
    ui.page.wait_for_function("resultsUI.sort.field === 'max_drawdown_pct'")
    assert ui.page.evaluate("resultsUI.sort.order") == "asc"

    ui.page.select_option("#runsBatchFilter", str(odd))
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.total === 125")
    assert set(ui.page.evaluate("resultsUI.plotRuns.map(r => r.batch_id)")) == {odd}
    ui.page.select_option("#runsStrategyFilter", "beta")
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.filters.strategy_id === 'beta'")
    assert any({"batch_id": str(odd), "strategy_id": "beta"}.items() <= q.items() for q in ui.queries("/api/runs"))
    assert ui.page.evaluate("resultsUI.total") == seed.get(f"/api/runs?batch_id={odd}&strategy_id=beta&limit=1")["total"]
    ui.page.select_option("#runsPageSize", "250")
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.pageSize === 250")
    assert ui.page.is_disabled("#runsNextPage")

    # Delete All states the server total, not the loaded page.
    ui.page.click("#deleteAllRunsBtn")
    ui.wait_open("confirmModal")
    message = ui.page.inner_text("#confirmMessage")
    assert "Delete all 250 runs" in message and "not only the filtered ones" in message
    assert "btn-danger" in ui.page.get_attribute("#confirmOkBtn", "class")
    ui.page.click("#confirmCancelBtn")


# ---------------------------------------------------------------------------
# Run detail: equity from starting capital (B-15), charts (B-16, B-17),
# seasonality + comparison (UI-20)
# ---------------------------------------------------------------------------

DAYS = ("2024-01-02", "2024-01-03", "2024-01-04")
PNL = (-50, 30, -80)
CUM = (-50, -20, -100)
EQUITY = (99950, 99980, 99900)


def test_equity_curve_starts_from_starting_capital(ui, seed):
    """Every stored point shape (backend EquityPoint and older rows) gives the same curve."""
    full = seed.run(total_pnl=-90.0, starting_capital=100000.0, equity_curve=[
        {"date": d, "pnl": p, "cum_pnl": c, "equity": e, "num_filled": f}
        for d, p, c, e, f in zip(DAYS, PNL, CUM, EQUITY, (2, 0, 1))])
    no_cum = seed.run(total_pnl=-100.0, equity_curve=[  # starting capital = equity - pnl of day 1
        {"date": d, "pnl": p, "equity": e} for d, p, e in zip(DAYS, PNL, EQUITY)])
    pnl_only = seed.run(total_pnl=-100.0, starting_capital=100000.0, equity_curve=[
        {"date": d, "pnl": p} for d, p in zip(DAYS, PNL)])
    nlv = seed.run(total_pnl=-100.0, starting_capital=100000.0, equity_curve=[
        {"date": d, "nlv": e} for d, e in zip(DAYS, EQUITY)])
    nlv_no_cap = seed.run(total_pnl=-100.0, equity_curve=[{"date": d, "nlv": e} for d, e in zip(DAYS, EQUITY)])
    point = seed.get(f"/api/runs/{full}")["equity_curve"][0]
    assert {"date", "pnl", "cum_pnl", "equity", "num_filled"} <= set(point), point
    ui.load()
    for rid in (full, no_cum, pnl_only, nlv, nlv_no_cap):
        ui.page.evaluate(f"resultsUI.viewRun({rid})")
        ui.wait_open("runDetailModal")
        ui.page.wait_for_function("(() => { const g = document.getElementById('runEquityPlot'); return g && g.data; })()")
        trace = ui.plot("runEquityPlot")[0]
        assert trace["x"][0] == "2024-01-01"
        assert trace["y"] == [0, *CUM], (rid, trace["y"])  # day 1's -50 is included
        note = ui.page.inner_text("#runEquityNote")
        assert "starting capital of $100,000.00" in note, (rid, note)
        if rid == full:
            assert "ends at -$100.00, but the run's Total P&L is -$90.00" in note
            assert "1 of 3 sessions filled no order." in note
        if rid in (nlv, nlv_no_cap):
            assert "account value (nlv)" in note, note
        ui.page.select_option("#runEquityMode", "equity")
        assert ui.plot("runEquityPlot")[0]["y"] == [100000, *EQUITY]
        ui.page.keyboard.press("Escape")
        ui.wait_closed("runDetailModal")


def test_charts_use_the_dark_theme_with_unclipped_axes(ui, seed):
    if not ui.real_plotly:
        pytest.skip("needs the real Plotly bundle to measure rendered axes")
    ids = [seed.run(total_pnl=-12000.0 + i * 3000, max_drawdown_pct=5.0 + i,
                    equity_curve=[{"date": f"2024-0{m}-0{d}", "pnl": -400 * m + d}
                                  for m in range(1, 10) for d in range(1, 4)])
           for i in range(1, 7)]
    ui.load()
    ui.page.select_option("#xParam", "metric:max_drawdown_pct")
    ui.page.select_option("#yParam", "metric:total_pnl")

    def check(el_id):
        info = ui.page.evaluate(
            """(id) => { const gd = document.getElementById(id); const fl = gd._fullLayout;
                const box = gd.getBoundingClientRect();
                const rect = (sel) => [...gd.querySelectorAll(sel)].map(e => e.getBoundingClientRect())
                    .filter(r => r.width > 0);
                const yt = rect('.ytick text'), xt = rect('.xtick text');
                const xtitle = gd.querySelector('.g-xtitle text'), ytitle = gd.querySelector('.g-ytitle text');
                return {paper: fl.paper_bgcolor, plot: fl.plot_bgcolor, font: fl.font.color,
                        auto: [fl.xaxis.automargin, fl.yaxis.automargin],
                        box: [box.left, box.right, box.top, box.bottom],
                        ytickLeft: Math.min(...yt.map(r => r.left)), xtickBottom: Math.max(...xt.map(r => r.bottom)),
                        xtitleTop: xtitle ? xtitle.getBoundingClientRect().top : null,
                        ytitleRight: ytitle ? ytitle.getBoundingClientRect().right : null,
                        ytickMin: Math.min(...yt.map(r => r.left)),
                        yticks: [...gd.querySelectorAll('.ytick text')].map(e => e.textContent)}; }""", el_id)
        assert info["paper"] == "rgba(0, 0, 0, 0)" and info["plot"] == "#0e1218" and info["font"] == "#e6ebf2", info
        assert info["auto"] == [True, True]
        left, right, top, bottom = info["box"]
        assert info["ytickLeft"] >= left - 0.5, info  # tick labels (incl. the minus sign) are not clipped
        assert info["xtickBottom"] <= bottom + 0.5, info
        if info["xtitleTop"] is not None:
            assert info["xtitleTop"] >= info["xtickBottom"] - 1, info  # the title does not overlap the ticks
        if info["ytitleRight"] is not None:
            assert info["ytitleRight"] <= info["ytickMin"] + 1, info
        return info

    info = check("correlatorPlot")
    assert any(t.startswith("\u2212") or t.startswith("-") for t in info["yticks"]), info["yticks"]
    ui.page.evaluate(f"resultsUI.viewRun({ids[0]})")
    ui.wait_open("runDetailModal")
    ui.page.wait_for_function("(() => { const g = document.getElementById('runEquityPlot'); return g && g._fullLayout; })()")
    check("runEquityPlot")
    assert ui.page.evaluate("document.getElementById('runEquityPlot').layout.uirevision") == f"run-{ids[0]}-pnl"


def test_auto_refresh_keeps_zoom_and_axis_selects(ui, seed):
    """MET-V4: refreshes while a sweep runs keep the user's zoom and the axis dropdowns."""
    for i in range(1, 9):
        seed.run(total_pnl=100.0 * i, max_drawdown_pct=1.0 + i)
    ui.load()
    ui.page.select_option("#xParam", "metric:max_drawdown_pct")
    ui.page.select_option("#yParam", "metric:total_pnl")
    ui.page.evaluate("window.__xOptions = [...document.getElementById('xParam').options]")
    layout = lambda: ui.page.evaluate(  # noqa: E731
        "(() => { const l = document.getElementById('correlatorPlot').layout;"
        " return {ui: l.uirevision, x: l.xaxis.range || null, xa: l.xaxis.autorange, y: l.yaxis.range || null}; })()")
    first = layout()
    assert first["ui"], "the correlator layout carries a uirevision"

    if ui.real_plotly:
        # A real drag-zoom in the plot area (a GUI edit, which uirevision preserves).
        ui.page.locator("#correlatorPlot").scroll_into_view_if_needed()
        box = ui.page.evaluate(
            """() => { const gd = document.getElementById('correlatorPlot'); const r = gd.getBoundingClientRect();
                const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
                return {x0: r.left + xa._offset + xa._length * 0.2, x1: r.left + xa._offset + xa._length * 0.6,
                        y0: r.top + ya._offset + ya._length * 0.2, y1: r.top + ya._offset + ya._length * 0.7}; }""")
        ui.page.mouse.move(box["x0"], box["y0"])
        ui.page.mouse.down()
        ui.page.mouse.move(box["x1"], box["y1"], steps=8)
        ui.page.mouse.up()
        ui.page.wait_for_function("document.getElementById('correlatorPlot').layout.xaxis.autorange === false")
        zoomed = layout()
        assert zoomed["x"] and zoomed["y"]
    else:
        zoomed = None

    # The automatic reload (new runs arrived) keeps zoom and the select elements.
    seed.run(total_pnl=950.0, max_drawdown_pct=10.0)
    ui.page.evaluate("resultsUI.loadRuns()")
    ui.page.wait_for_function("resultsUI.plotRuns.length === 9 && resultsUI.state === 'ready'")
    after = layout()
    if zoomed:
        assert after["x"] == zoomed["x"] and after["y"] == zoomed["y"], (zoomed, after)
    assert after["ui"] == first["ui"]
    assert ui.page.evaluate(
        "[...document.getElementById('xParam').options].every((o, i) => o === window.__xOptions[i])"
        " && document.getElementById('xParam').options.length === window.__xOptions.length")
    assert ui.page.input_value("#xParam") == "metric:max_drawdown_pct"

    # A new parameter in the runs changes the option set: then the selects are rebuilt, choice kept.
    seed.run(params={"SHORT_PUT_DELTA": 0.1, "STOP_LOSS_PCT": 200})
    ui.page.evaluate("resultsUI.loadRuns()")
    ui.page.wait_for_function("resultsUI.plotRuns.length === 10 && resultsUI.state === 'ready'")
    assert "param:STOP_LOSS_PCT" in ui.page.evaluate("[...document.getElementById('xParam').options].map(o => o.value)")
    assert ui.page.input_value("#xParam") == "metric:max_drawdown_pct"

    # Choosing other axes is a new view: the zoom resets.
    ui.page.select_option("#xParam", "metric:sharpe_ratio")
    changed = layout()
    assert changed["ui"] != first["ui"]
    if zoomed:
        assert changed["xa"] is not False, changed


def test_seasonality_views_and_multi_run_overlay(ui, seed):
    a = seed.run(equity_curve=[{"date": "2024-01-01", "pnl": 10}, {"date": "2024-01-02", "pnl": -5},
                               {"date": "2024-02-05", "pnl": 20}],
                 seasonality_weekday={"Monday": 30, "Tuesday": -5, "Wednesday": 0, "Thursday": 0, "Friday": 0},
                 total_pnl=25)
    b = seed.run(equity_curve=[{"date": "2024-01-01", "pnl": -3}, {"date": "2024-01-02", "pnl": 8}],
                 total_pnl=5, params={"SHORT_PUT_DELTA": 0.2})
    c = seed.run(status="failed", error_message="x")
    ui.load()
    ui.page.evaluate(f"resultsUI.viewRun({a})")
    ui.wait_open("runDetailModal")
    ui.page.wait_for_function("(() => { const g = document.getElementById('runSeasonality1'); return g && g.data; })()")
    weekday = ui.plot("runSeasonality0")[0]
    assert weekday["x"] == ["Mon", "Tue", "Wed", "Thu", "Fri"] and weekday["y"][:2] == [30, -5]
    month = ui.plot("runSeasonality1")[0]
    assert month["x"] == ["2024-01", "2024-02"] and month["y"] == [5, 20]
    ui.page.keyboard.press("Escape")

    assert ui.page.is_disabled(f"#runsTableBody input[data-select='{c}']")
    ui.page.check(f"#runsTableBody input[data-select='{a}']")
    # Shift-click on a scatter point adds it to the selection instead of opening it.
    ui.page.select_option("#xParam", "metric:max_drawdown_pct")
    ui.page.select_option("#yParam", "metric:total_pnl")
    ui.page.keyboard.down("Shift")
    if ui.real_plotly:
        ui.click_point(b, "Runs")
    else:
        ui.page.evaluate("(id) => document.getElementById('correlatorPlot').emit('plotly_click', "
                         "{points: [{customdata: id}], event: {shiftKey: true}})", b)
    ui.page.keyboard.up("Shift")
    ui.page.wait_for_function(f"resultsUI.selected.has({b})")
    assert ui.page.evaluate("document.getElementById('runDetailModal').style.display") != "block"
    assert ui.page.inner_text("#compareRunsBtn") == "Compare selected (2)"
    ui.page.click("#compareRunsBtn")
    ui.wait_open("infoModal")
    ui.page.wait_for_function("(() => { const g = document.getElementById('compareEquityPlot'); return g && g.data; })()")
    traces = ui.plot("compareEquityPlot")
    assert sorted(t["y"][-1] for t in traces) == [5, 25]
    table = ui.page.inner_text("#infoModalContent .compare-table")
    # Only differing params are listed, with their catalog label (the name in the title).
    label = ui.page.evaluate("strategyUI.paramLabel('SHORT_PUT_DELTA')")
    assert label in table and "param SHORT_PUT_DELTA" not in table, table
    assert ui.page.get_attribute("#infoModalContent .compare-table tr[data-param=SHORT_PUT_DELTA] td", "title") \
        == "Parameter SHORT_PUT_DELTA"


# ---------------------------------------------------------------------------
# Export / import (streaming export, import summary, untagged rows)
# ---------------------------------------------------------------------------


def test_runs_export_streams_and_import_reports_what_happened(ui, seed, tmp_path):
    batch = seed.sweep(total=2)
    seed.run(batch, total_pnl=111.0)
    seed.run(batch, total_pnl=222.0)
    seed.run(total_pnl=333.0, data_source=None)  # legacy row without a data source
    ui.load()
    with ui.page.expect_download() as info:
        ui.page.click("#exportRunsBtn")
    path = tmp_path / "runs.json"
    info.value.save_as(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["format_version"] == 2 and data["count"] == 3 and len(data["runs"]) == 3
    assert {r["data_source"] for r in data["runs"]} == {"mock", None}  # the legacy row is exported untagged
    ui.page.wait_for_function("resultsUI.lastExport && resultsUI.lastExport.total === 3")
    assert "Exported 3 runs to" in ui.page.inner_text("#resultsUpdated")

    seed.call("DELETE", "/api/runs")
    ui.page.evaluate("resultsUI.loadRuns()")
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.total === 0")

    def import_file(tag: bool) -> str:
        with ui.page.expect_file_chooser() as chooser:
            ui.page.click("#importRunsBtn")
        chooser.value.set_files(str(path))
        ui.wait_open("confirmModal")
        assert "1 of 3 runs in" in ui.page.inner_text("#confirmMessage")
        ui.page.click("#confirmOkBtn" if tag else "#confirmCancelBtn")
        return ui.alert_text()

    text = import_file(tag=False)  # untagged rows skipped: the backend refuses them
    assert "Imported 2 of 3 runs; skipped 0 already stored (same parameters and code); 1 rejected." in text, text
    text = import_file(tag=True)
    assert "Imported 1 of 3 runs; skipped 2 already stored (same parameters and code); 0 rejected." in text, text
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.total === 3")
    stored = seed.get("/api/runs")["runs"]
    assert sorted(r["total_pnl"] for r in stored) == [111.0, 222.0, 333.0]
    assert sorted(r["data_source"] for r in stored) == ["mock", "mock", "mock"]  # never relabelled live
    drop_errors(ui, "status of 422")


# ---------------------------------------------------------------------------
# XSS (UI-8)
# ---------------------------------------------------------------------------


def test_user_content_is_inserted_as_text(ui, seed):
    payload = "<img src=x onerror=window.__xss=1>"
    sid = seed.sweep(name=payload, failed=1, error_message=payload)
    evil = seed.run(strategy_id=payload, params={"NOTE": payload, payload: 1}, error_message=payload,
                    status="failed", warnings=[payload], starlark_code=f"# {payload}")
    seed.run(strategy_id=payload)
    ui.load()
    ui.page.click(f"#runsTableBody button[data-action=view][data-id='{evil}']")
    ui.wait_open("runDetailModal")
    ui.page.keyboard.press("Escape")
    ui.page.click(f"#runsTableBody button[data-action=why][data-id='{evil}']")
    ui.page.click("#alertOkBtn")
    ui.page.click(f"#sweepList [data-batch='{sid}'] button[data-action=errors]")
    ui.wait_open("infoModal")
    ui.page.keyboard.press("Escape")
    ui.page.select_option("#xParam", "metric:max_drawdown_pct")
    ui.page.wait_for_timeout(300)
    assert ui.page.evaluate("window.__xss") is None
    assert ui.page.evaluate("document.querySelectorAll('main img:not(.brand-logo), .modal img').length") == 0
    assert payload in ui.page.inner_text("#runDetailContent")
    assert ui.page.evaluate("document.querySelector('#sweepList h4').textContent") == payload


# ---------------------------------------------------------------------------
# Sweep form (UI-19, UI-13): real POST /api/sweeps against the mock backend
# ---------------------------------------------------------------------------


def _ready_sweep(ui):
    uuid = ui.page.evaluate("strategyUI.strategies.find(s => s.parameters && s.parameters.SHORT_PUT_DELTA !== undefined).id")
    pick_strategies(ui.page, [uuid])
    ui.page.fill("#sweepRanges .sweep-range-row[data-param=SHORT_PUT_DELTA] .sweep-values", "0.2, 0.22, 0.24")
    ui.page.fill("#sweepName", "form test")
    return uuid


def launch(ui, seed, name="form test") -> tuple[dict, str, dict]:
    """Start the sweep in the form, then cancel it at once (it is real).

    Returns (the POST body the form sent, the launch dialog text, the stored batch).
    """
    ui.page.fill("#sweepName", name)
    sent = len(ui.posted("/api/sweeps"))
    ui.page.click("#startSweepBtn")
    title = ui.alert_title()
    text = ui.alert_text()
    assert title == "Sweep Created", (title, text)
    match = re.search(r"Sweep #(\d+) ", text)
    assert match, text
    bid = int(match.group(1))
    seed.call("POST", f"/api/sweeps/{bid}/control", {"action": "cancel"})
    body = ui.posted("/api/sweeps")[sent]
    batch = seed.get(f"/api/sweeps/{bid}")
    # The dialog states the backend's plan (total, search space, per strategy).
    planned = batch["total_combinations"] if batch["status"] != "completed" else None
    if planned is not None:
        assert f"The backend planned {planned:,} backtest" in text, text
    assert "Per strategy:" in text, text
    last = ui.page.inner_text("#lastSweepPlan")
    assert last.startswith(f"Last launch: Sweep #{bid} ")
    assert "\nPer strategy:\n- " in last, last  # one line per item, not one paragraph
    labels = ui.page.evaluate("(names) => names.map(n => strategyUI.paramLabel(n))", list(body["grid_params"]))
    for name, label in zip(body["grid_params"], labels):
        assert name not in text and label in text, (name, label, text)  # catalog labels, not raw names
    return body, text, batch


def objective_rows(ui):
    return ui.page.evaluate("sweepForm.objectives()")


def test_sweep_form_takes_its_defaults_from_the_backend(ui, seed):
    defaults = seed.get("/api/settings/defaults")
    ui.load()
    assert ui.queries("/api/settings/defaults")
    assert ui.page.input_value("#concurrency") == str(defaults["default_concurrency"]) == "1"
    # Grid runs the full grid; the sampling modes take the backend's budget.
    assert ui.page.input_value("#sweepMode") == "grid" and ui.page.input_value("#budgetPct") == "100"
    for mode in ("optuna", "genetic", "pareto"):
        ui.page.select_option("#sweepMode", mode)
        assert float(ui.page.input_value("#budgetPct")) == defaults["default_budget_pct"], mode
    ui.page.select_option("#sweepMode", "genetic")
    hint = ui.page.inner_text("#budgetHint")  # genetic mode has no n_trials field
    assert "n_trials" not in hint and "population size \u00d7 generations" in hint, hint
    ui.page.select_option("#sweepMode", "optuna")
    assert "Trials (n_trials) is empty" in ui.page.inner_text("#budgetHint")
    ui.page.select_option("#sweepMode", "grid")
    assert ui.page.input_value("#budgetPct") == "100"
    assert ui.page.inner_text("#concurrencyHint") and ui.page.inner_text("#budgetHint")
    # A value the user typed is kept across mode changes.
    ui.page.fill("#budgetPct", "40")
    ui.page.select_option("#sweepMode", "optuna")
    assert ui.page.input_value("#budgetPct") == "40"


def test_sweep_form_modes_objectives_and_optimizer_settings(ui, seed):
    ui.load()
    uuid = _ready_sweep(ui)
    options = ui.page.evaluate("[...document.querySelectorAll('#objectiveMetric option')].map(o => o.value)")
    catalog = seed.get("/api/metrics")["metrics"]
    assert set(options) == {m["key"] for m in catalog if m["objective"]}  # from /api/metrics, objectives only
    assert "recovery_factor" in options and "gross_pnl" not in options
    assert objective_rows(ui) == [{"metric": "total_pnl", "direction": "maximize"}]
    assert ui.page.is_hidden("#addObjectiveBtn") and ui.page.is_hidden("#optunaKnobs") and ui.page.is_hidden("#geneticKnobs")

    # Pareto: two objectives (visible and editable), up to four.
    ui.page.select_option("#sweepMode", "pareto")
    assert objective_rows(ui) == PARETO_OBJECTIVES
    assert ui.page.is_visible("#optunaKnobs") and ui.page.is_visible("#optunaPopulation")
    assert ui.page.locator("#objectiveRows .objective-remove:visible").count() == 0
    ui.page.click("#addObjectiveBtn")
    ui.page.click("#addObjectiveBtn")
    assert len(objective_rows(ui)) == 4 and ui.page.is_hidden("#addObjectiveBtn")
    ui.page.locator("#objectiveRows .objective-remove").nth(3).click()
    ui.page.locator("#objectiveRows .objective-remove").nth(2).click()
    second = ui.page.locator("#objectiveRows .objective-metric").nth(1)
    second.select_option("total_pnl")
    assert "used twice" in ui.page.inner_text("#objectivesHint")
    ui.page.click("#startSweepBtn")
    assert "used twice" in ui.alert_text() and ui.posted("/api/sweeps") == []
    second.select_option("sharpe_ratio")
    assert ui.page.locator("#objectiveRows .objective-direction").nth(1).input_value() == "maximize"
    ui.page.locator("#objectiveRows .objective-direction").nth(1).select_option("minimize")

    ui.page.fill("#optunaTrials", "2")
    ui.page.fill("#optunaSeed", "7")
    ui.page.fill("#optunaTimeout", "600")
    ui.page.fill("#optunaPopulation", "10")
    # NSGA-II needs 2 x population trials unless the budget covers the space (backend rule):
    # the minimum is the smaller of the two (here the 3-combination space).
    assert ("needs at least 3 trials per strategy (the smaller of 2 \u00d7 population = 20"
            in ui.page.inner_text("#sweepPlan")), ui.page.inner_text("#sweepPlan")
    ui.page.click("#startSweepBtn")
    assert "Raise Trials" in ui.alert_text() and ui.posted("/api/sweeps") == []
    ui.page.fill("#optunaTrials", "3")
    assert "with 3 trials up to 3 backtests" in ui.page.inner_text("#sweepPlan")
    body, text, batch = launch(ui, seed, "pareto")
    assert body["sweep_mode"] == "pareto"
    assert body["objectives"] == [{"metric": "total_pnl", "direction": "maximize"},
                                  {"metric": "sharpe_ratio", "direction": "minimize"}]
    assert body["objective_metric"] == "total_pnl" and body["objective_direction"] == "maximize"
    assert body["optuna_params"] == {"n_trials": 3, "seed": 7, "timeout_s": 600, "population_size": 10}
    assert "genetic_params" not in body and body["strategy_ids"] == [uuid]
    assert body["grid_params"] == {"SHORT_PUT_DELTA": {"values": [0.2, 0.22, 0.24]}}
    assert body["concurrency"] == 1
    # The stored batch: objectives, resolved optimizer settings and the plan.
    assert batch["objectives"] == body["objectives"] and batch["sweep_mode"] == "pareto"
    assert batch["optimizer_params"]["optuna_params"]["seed"] == 7
    assert batch["optimizer_params"]["search_space"] == 3
    assert "over a search space of 3 combinations" in text, text

    # Optuna: the NSGA-II population field is not part of TPE.
    ui.page.select_option("#sweepMode", "optuna")
    assert len(objective_rows(ui)) == 1 and ui.page.is_hidden("#optunaPopulation")
    body, _, _ = launch(ui, seed, "optuna")
    assert body["optuna_params"] == {"n_trials": 3, "seed": 7, "timeout_s": 600}
    assert body["objectives"] == OBJECTIVE

    # Genetic: its own settings, validated.
    ui.page.select_option("#sweepMode", "genetic")
    assert ui.page.is_hidden("#optunaKnobs") and ui.page.is_visible("#geneticKnobs")
    for field, value in (("#gaPopulation", "20"), ("#gaGenerations", "5"), ("#gaMutation", "1.5"),
                         ("#gaCrossover", "0.7"), ("#gaElitism", "2"), ("#gaSeed", "3")):
        ui.page.fill(field, value)
    ui.page.fill("#sweepName", "ga")
    count = len(ui.posted("/api/sweeps"))
    ui.page.click("#startSweepBtn")
    assert "Mutation rate (0-1): must be at most 1." in ui.alert_text() and len(ui.posted("/api/sweeps")) == count
    ui.page.fill("#gaMutation", "0.2")
    ui.page.fill("#gaElitism", "20")
    ui.page.click("#startSweepBtn")
    assert "Elitism size must be smaller" in ui.alert_text()
    ui.page.fill("#gaElitism", "2")
    # At the backend's 10 % sampling budget, 1 of 3 candidates: too few for a population of 20.
    assert ui.page.input_value("#budgetPct") == "10"
    assert ("needs at least 3 trials per strategy (the smaller of 2 \u00d7 population = 40"
            in ui.page.inner_text("#sweepPlan")), ui.page.inner_text("#sweepPlan")
    ui.page.fill("#budgetPct", "100")
    body, _, batch = launch(ui, seed, "ga")
    assert body["genetic_params"] == {"population_size": 20, "generations": 5, "mutation_rate": 0.2,
                                      "crossover_rate": 0.7, "elitism_size": 2, "seed": 3}
    assert "optuna_params" not in body and body["sweep_mode"] == "genetic"
    assert batch["optimizer_params"]["genetic_params"]["seed"] == 3

    # Grid sends no optimizer settings.
    ui.page.select_option("#sweepMode", "grid")
    body, text, batch = launch(ui, seed, "grid")
    assert "optuna_params" not in body and "genetic_params" not in body
    assert batch["budget_pct"] == 100 and "The backend planned 3 backtests" in text


def _sweep_row(param: str) -> str:
    return f"#sweepRanges .sweep-range-row[data-param={param}]"


def test_sweep_budget_caps_backtests_not_the_search_space(ui, seed):
    """UI-12 / OPT-14: the 5,000 cap is on planned backtests (space x budget, summed over
    strategies); the form's estimate matches the backend's plan."""
    ui.load()
    # Strategies without put-delta bounds: the swept 0.200-0.249 targets must stay inside a
    # strategy's own Min / Max Delta (checked by test_sweep_target_delta_must_stay_inside_...).
    ids = ui.page.evaluate(
        "strategyUI.strategies.filter(s => s.parameters && s.parameters.SHORT_PUT_DELTA !== undefined"
        " && s.parameters.STOP_LOSS_PCT !== undefined && s.parameters.SHORT_PUT_DELTA_MIN === undefined"
        " && s.parameters.SHORT_PUT_DELTA_MAX === undefined).slice(0, 2).map(s => s.id)")
    assert len(ids) == 2
    pick_strategies(ui.page, [ids[0]])
    ui.page.fill(f"{_sweep_row('SHORT_PUT_DELTA')} .sweep-values", ", ".join(f"{0.2 + i / 1000:.3f}" for i in range(50)))
    ui.page.fill(f"{_sweep_row('STOP_LOSS_PCT')} .sweep-values", "")
    ui.page.fill(f"{_sweep_row('STOP_LOSS_PCT')} .sweep-min", "100")
    ui.page.fill(f"{_sweep_row('STOP_LOSS_PCT')} .sweep-max", "299")
    ui.page.fill(f"{_sweep_row('STOP_LOSS_PCT')} .sweep-increment", "1")
    if not ui.page.is_checked(f"{_sweep_row('STOP_LOSS_PCT')} .sweep-include"):
        ui.page.check(f"{_sweep_row('STOP_LOSS_PCT')} .sweep-include")
    ui.page.fill("#sweepName", "budget")
    assert ui.page.inner_text("#totalCombinations") == "10,000"
    plan = lambda: ui.page.inner_text("#sweepPlan")  # noqa: E731

    # Grid at 100 % runs the whole 10,000-combination space: over the cap.
    assert "would run 10,000 backtests" in plan() and "at most 5,000" in plan()
    ui.page.click("#startSweepBtn")
    assert "at most 5,000" in ui.alert_text() and ui.posted("/api/sweeps") == []

    # Grid at 10 %: floor(1,000) backtests, allowed although the space is 10,000.
    ui.page.fill("#budgetPct", "10")
    assert "1,000 backtests per strategy, 1,000 in total" in plan(), plan()
    body, text, batch = launch(ui, seed, "budget")
    assert body["budget_pct"] == 10 and body["sweep_mode"] == "grid"
    assert batch["total_combinations"] == 1000 and "search space of 10,000 combinations" in text, text
    assert "The form estimated" not in text

    # The same floor rounding in every mode (backend budget_from_pct): 0.15 % of 10,000 = 15.
    ui.page.fill("#budgetPct", "0.15")
    for mode in ("grid", "optuna", "genetic", "pareto"):
        ui.page.select_option("#sweepMode", mode)
        assert " 15 backtests per strategy" in plan(), (mode, plan())
    ui.page.select_option("#sweepMode", "optuna")
    _, text, batch = launch(ui, seed, "budget")
    assert batch["total_combinations"] == 15, batch

    # Optuna with n_trials 200 over the 10,000 space at 100 %: allowed.
    ui.page.fill("#budgetPct", "100")
    ui.page.fill("#optunaTrials", "200")
    assert "with 200 trials up to 200 backtests per strategy" in plan(), plan()
    body, text, batch = launch(ui, seed, "budget")
    assert body["optuna_params"] == {"n_trials": 200} and body["budget_pct"] == 100
    assert batch["total_combinations"] == 200 and "The form estimated" not in text

    # Genetic: population x generations bounds the backtests.
    ui.page.select_option("#sweepMode", "genetic")
    ui.page.fill("#gaPopulation", "20")
    ui.page.fill("#gaGenerations", "10")
    assert "up to 200 backtests per strategy" in plan(), plan()
    body, text, batch = launch(ui, seed, "budget")
    assert body["sweep_mode"] == "genetic" and batch["total_combinations"] == 200, batch
    # Generations alone: the backend sizes the population from the budget (10,000 / 4, at
    # most 50) and plans 50 x 10 = 500, so the form plans 500 too, not the uncapped 10,000
    # it would refuse as over the 5,000 cap.
    ui.page.fill("#gaPopulation", "")
    assert "would run" not in plan(), plan()
    assert "up to 500 backtests per strategy, up to 500 in total" in plan(), plan()
    body, text, batch = launch(ui, seed, "budget")
    assert "population_size" not in body["genetic_params"] and body["genetic_params"]["generations"] == 10, body
    assert batch["total_combinations"] == 500 and "The form estimated" not in text, (batch, text)

    # Two strategies x 3,000 trials = 6,000 backtests: over the cap, though each fits.
    pick_strategies(ui.page, [ids[1]], keep=True)
    ui.page.select_option("#sweepMode", "optuna")
    ui.page.fill("#optunaTrials", "3000")
    assert "would run 6,000 backtests over 2 strategies" in plan(), plan()
    count = len(ui.posted("/api/sweeps"))
    ui.page.click("#startSweepBtn")
    assert "at most 5,000" in ui.alert_text() and len(ui.posted("/api/sweeps")) == count
    ui.page.fill("#optunaTrials", "2500")
    assert "up to 2,500 backtests per strategy, up to 5,000 in total" in plan(), plan()

    # The per-parameter expansion limit still applies.
    ui.page.fill(f"{_sweep_row('STOP_LOSS_PCT')} .sweep-min", "10")
    ui.page.fill(f"{_sweep_row('STOP_LOSS_PCT')} .sweep-max", "2000")
    ui.page.fill(f"{_sweep_row('STOP_LOSS_PCT')} .sweep-increment", "0.1")
    assert "limit 10,000" in ui.page.inner_text(f"{_sweep_row('STOP_LOSS_PCT')} .sweep-row-error")


def test_optimizer_settings_follow_the_backend_bounds(ui, seed):
    """UI-19: values the backend request models refuse are caught in the form."""
    ui.load()
    _ready_sweep(ui)
    cases = [
        ("genetic", "#gaPopulation", "1", "Population size: must be at least 2."),
        ("genetic", "#gaPopulation", "1001", "Population size: must be at most 1000."),
        ("genetic", "#gaSeed", "4294967296", "Seed: must be at most 4294967295."),
        ("optuna", "#optunaTrials", "5001", "Trials (n_trials): must be at most 5000."),
        ("optuna", "#optunaSeed", "4294967296", "Seed: must be at most 4294967295."),
        ("pareto", "#optunaPopulation", "1001", "Population (NSGA-II): must be at most 1000."),
    ]
    for mode, field, value, message in cases:
        ui.page.select_option("#sweepMode", mode)
        ui.page.fill(field, value)
        ui.page.click("#startSweepBtn")
        assert message in ui.alert_text(), (field, value)
        ui.page.fill(field, "")
    assert ui.posted("/api/sweeps") == []
    # The bounds themselves are accepted by the backend.
    ui.page.select_option("#sweepMode", "genetic")
    ui.page.fill("#gaPopulation", "2")
    ui.page.fill("#gaSeed", "4294967295")
    ui.page.click("#startSweepBtn")  # 10 % of 3 candidates = 1 < 2 x 2
    assert ("The genetic search needs at least 3 trials per strategy (the smaller of 2 \u00d7 population = 4"
            in ui.alert_text())
    assert ui.posted("/api/sweeps") == []
    ui.page.fill("#budgetPct", "100")
    body, _, batch = launch(ui, seed, "bounds")
    assert body["genetic_params"] == {"population_size": 2, "seed": 4294967295}
    assert batch["optimizer_params"]["genetic_params"]["seed"] == 4294967295


def test_one_generation_with_a_population_names_the_generations_lever(ui, seed):
    """GG-5: a population with 1 generation plans population x 1 trials, always below the
    2 x population a genetic search needs, so a larger budget or a smaller population never
    helps. The form says what the backend says: set at least 2 generations, and raise the
    budget or lower the population size only when the budget is short too."""
    ui.load()
    _ready_sweep(ui)
    ui.page.fill(f"{_sweep_row('SHORT_PUT_DELTA')} .sweep-values", "0.2, 0.22, 0.24, 0.26, 0.28, 0.3")
    plan = lambda: ui.page.inner_text("#sweepPlan")  # noqa: E731
    ui.page.select_option("#sweepMode", "genetic")
    ui.page.fill("#budgetPct", "100")
    ui.page.fill("#gaPopulation", "2")
    ui.page.fill("#gaGenerations", "1")
    lever = "Set generations to at least 2 (generation 1 is only a random sample; breeding starts in generation 2)"
    assert "needs at least 4 trials per strategy" in plan() and f"{lever}." in plan(), plan()
    assert "lower the population size" not in plan(), plan()  # 6 trials would be enough for 2 x 2
    ui.page.click("#startSweepBtn")
    assert f"{lever}." in ui.alert_text() and ui.posted("/api/sweeps") == []
    # 50 % of 6 = 3 trials: short of 2 x 2 whatever the generations, so both levers.
    ui.page.fill("#budgetPct", "50")
    assert f"{lever}, and raise the budget or lower the population size." in plan(), plan()
    # Two generations at 100 %: 2 x 2 = 4 trials, which the backend accepts.
    ui.page.fill("#budgetPct", "100")
    ui.page.fill("#gaGenerations", "2")
    assert "needs at least" not in plan() and "up to 4 backtests per strategy" in plan(), plan()
    body, text, batch = launch(ui, seed, "two generations")
    assert body["genetic_params"] == {"population_size": 2, "generations": 2}, body
    assert batch["total_combinations"] == 4 and "The form estimated" not in text, (batch, text)


def test_objectives_fall_back_to_the_builtin_list(server, browser, plotly):
    """STUB (kept): GET /api/metrics answers 404. The merged backend always serves the
    catalog; this is the fallback for an older backend, which mock mode cannot be."""
    context, ui = make_ui(browser, server, plotly)
    try:
        ui.page.route(re.compile(r".*/api/metrics$"), lambda r: r.fulfill(status=404, json={"detail": "Not Found"}))
        ui.load()
        options = ui.page.evaluate("[...document.querySelectorAll('#objectiveMetric option')].map(o => o.value)")
        assert {"total_pnl", "sharpe_ratio", "max_drawdown_pct", "win_rate"} <= set(options)
        assert ui.page.evaluate("metricCatalog.source") == "fallback"
        # The built-in list knows the MAR ratio and the recovery factor, after Calmar.
        keys = ui.page.evaluate("FALLBACK_METRICS.map(m => m.key)")
        assert keys[keys.index("calmar_ratio") + 1:keys.index("calmar_ratio") + 3] == ["mar_ratio", "recovery_factor"]
        assert {"mar_ratio", "recovery_factor"} <= set(options)
        assert ui.page.evaluate("metricCatalog.label('mar_ratio')") == "MAR ratio"
        assert "CAGR" in ui.page.evaluate("metricCatalog.description('mar_ratio')")
        drop_errors(ui, "status of 404")
        assert not ui.errors, ui.errors
    finally:
        context.close()


def test_422_list_details_name_the_field(ui, seed):
    """One selected strategy defines none of the swept parameters: the plan says so in red
    and Start refuses with the same words, before anything is sent. The backend's own 422
    list (reached with that client check switched off) is formatted with its field."""
    ui.load()
    put = seed.strategy("SHORT_PUT_DELTA")
    call = next(s for s in seed.get("/api/strategies")
                if "SHORT_PUT_DELTA" not in s["parameters"] and "SHORT_CALL_DELTA" in s["parameters"])
    pick_strategies(ui.page, [put["id"], call["id"]])
    ui.page.evaluate("""() => document.querySelectorAll('#sweepRanges .sweep-range-row').forEach(row => {
        const box = row.querySelector('.sweep-include');
        if (box && row.dataset.param !== 'SHORT_PUT_DELTA' && box.checked) box.click(); })""")
    ui.page.fill(f"{_sweep_row('SHORT_PUT_DELTA')} .sweep-values", "0.2, 0.22")
    ui.page.fill("#sweepName", "rejected")
    idle = f"{call['name']} defines none of the ticked parameters"
    plan = ui.page.inner_text("#sweepPlan")
    assert idle in plan and ui.page.evaluate("document.getElementById('sweepPlan').classList.contains('hint-error')"), plan
    ui.page.click("#startSweepBtn")
    assert idle in ui.alert_text()
    assert ui.posted("/api/sweeps") == [] and seed.get("/api/sweeps") == []

    # The backend refuses the same request with a 422 list naming strategy_ids.
    ui.page.evaluate("strategyUI.idleProblem = () => null")
    ui.page.click("#startSweepBtn")
    text = ui.alert_text(close=False)
    assert ui.alert_title() == "Sweep rejected by the backend"
    assert "[object Object]" not in text
    assert f"strategy_ids: Strategy '{call['name']}' defines none of the swept parameters (SHORT_PUT_DELTA)" in text, text
    assert seed.get("/api/sweeps") == []  # nothing was queued
    ui.page.click("#alertOkBtn")
    drop_errors(ui, "status of 422")


def test_401_string_detail_is_shown_when_logged_out(ui, seed):
    """A real string detail: the backend holds no platform session (401)."""
    ui.load()
    _ready_sweep(ui)
    seed.call("POST", "/api/auth/logout")
    try:
        ui.page.click("#startSweepBtn")
        text = ui.alert_text(close=False)
        assert ui.alert_title() == "Not logged in to the platform"
        assert "Not logged in to the backtest platform. Log in before starting a sweep." in text, text
        assert "[object Object]" not in text
    finally:
        seed.ensure_login()
    assert seed.get("/api/sweeps") == []
    drop_errors(ui, "status of 401")


def test_error_details_are_formatted_as_text(ui):
    """formatErrorDetail: FastAPI lists (loc without body/query) and plain strings."""
    ui.load()
    out = ui.page.evaluate("""() => [
        ApiClient.formatErrorDetail([
            {loc: ['body', 'objectives'], msg: 'pareto requires at least 2 objectives', type: 'value_error'},
            {loc: ['body', 'optuna_params', 'n_trials'], msg: 'Input should be greater than 0'},
            {loc: ['query', 'sort'], msg: 'bad'}], 422),
        ApiClient.formatErrorDetail('pareto requires >= 2 objectives', 422),
        ApiClient.formatErrorDetail([{loc: ['body', 'grid_params', 'STOP_LOSS_PCT'], msg: 'out of range'}], 422,
            {fieldLabel: () => 'Stop loss %'})]""")
    assert "objectives: pareto requires at least 2 objectives" in out[0]
    assert "optuna_params.n_trials: Input should be greater than 0" in out[0] and "sort: bad" in out[0]
    assert "[object Object]" not in out[0] and "body" not in out[0]
    assert out[1] == "pareto requires >= 2 objectives"
    assert "grid_params.STOP_LOSS_PCT (Stop loss %): out of range" in out[2], out[2]


# ---------------------------------------------------------------------------
# Accessibility (UI-17)
# ---------------------------------------------------------------------------


def test_modals_are_dialogs_with_focus_esc_and_backdrop(ui, seed):
    seed.run()
    second = seed.run()
    ui.load()
    semantics = ui.page.evaluate(
        """[...document.querySelectorAll('.modal')].map(m => { const c = m.querySelector('.modal-content');
            const label = document.getElementById(c.getAttribute('aria-labelledby'));
            return [m.id, c.getAttribute('role'), c.getAttribute('aria-modal'), !!label,
                    [...m.querySelectorAll('.modal-close')].every(b => b.getAttribute('aria-label'))]; })""")
    for mid, role, modal, labelled, closes in semantics:
        assert role in ("dialog", "alertdialog") and modal == "true" and labelled and closes, mid

    view = f"#runsTableBody button[data-action=view][data-id='{second}']"
    ui.page.focus(view)
    ui.page.keyboard.press("Enter")
    ui.wait_open("runDetailModal")
    inside = "document.getElementById('runDetailModal').contains(document.activeElement)"
    assert ui.page.evaluate(inside)
    assert ui.page.evaluate("document.body.classList.contains('modal-open')")
    for _ in range(25):
        ui.page.keyboard.press("Tab")
        assert ui.page.evaluate(inside)
    for _ in range(5):
        ui.page.keyboard.press("Shift+Tab")
        assert ui.page.evaluate(inside)
    ui.page.keyboard.press("Escape")
    ui.wait_closed("runDetailModal")
    assert ui.page.evaluate(f"document.activeElement.matches(\"button[data-action=view][data-id='{second}']\")")
    assert not ui.page.evaluate("document.body.classList.contains('modal-open')")

    # Backdrop click closes; a click inside the content does not.
    ui.page.evaluate("alertModal.show('Hello', 'line 1\\nline 2')")
    ui.wait_open("alertModal")
    ui.page.click("#alertMessage")
    assert ui.page.evaluate("document.getElementById('alertModal').style.display") == "block"
    ui.page.mouse.click(5, 300)
    ui.wait_closed("alertModal")

    # Confirm: neutral Cancel (focused) and a danger OK; Esc answers "no".
    # Not awaited: evaluate() would otherwise wait for the answer it is about to give.
    ui.page.evaluate("() => { window.__answer = 'pending'; alertModal.confirm('Delete', 'Sure?', {danger: true})"
                     ".then(v => { window.__answer = v; }); }")
    ui.wait_open("confirmModal")
    assert ui.page.get_attribute("#confirmCancelBtn", "class") == "btn btn-secondary"
    assert ui.page.get_attribute("#confirmOkBtn", "class") == "btn btn-danger"
    assert ui.page.evaluate("document.activeElement.id") == "confirmCancelBtn"
    ui.page.keyboard.press("Escape")
    ui.wait_closed("confirmModal")
    assert ui.page.evaluate("window.__answer") is False


def test_builder_close_asks_before_discarding_edits(ui):
    ui.load()
    ui.page.click("#addStrategyBtn")
    ui.wait_open("strategyBuilderModal")
    ui.page.keyboard.press("Escape")  # nothing typed: closes at once
    ui.wait_closed("strategyBuilderModal")
    ui.page.click("#addStrategyBtn")
    ui.wait_open("strategyBuilderModal")
    ui.page.fill("#sbName", "half typed")
    ui.page.keyboard.press("Escape")
    ui.wait_open("confirmModal")
    assert "unsaved changes" in ui.page.inner_text("#confirmMessage")
    ui.page.click("#confirmCancelBtn")  # keep editing
    ui.wait_closed("confirmModal")
    assert ui.page.evaluate("document.getElementById('strategyBuilderModal').style.display") == "block"
    assert ui.page.input_value("#sbName") == "half typed"
    ui.page.click("#closeStrategyBuilderModal")
    ui.wait_open("confirmModal")
    ui.page.click("#confirmOkBtn")
    ui.wait_closed("strategyBuilderModal")


# ---------------------------------------------------------------------------
# Header health (UI-23)
# ---------------------------------------------------------------------------


def test_header_health_in_mock_mode(ui, seed):
    """The real mock-mode health: api_reachable null, authenticated true."""
    health = seed.get("/api/health")
    assert health["mode"] == "mock" and health["api_reachable"] is None and health["authenticated"] is True
    ui.load()
    ui.page.wait_for_function("document.getElementById('apiStatus').innerText === 'Mock API'")
    assert ui.page.is_visible("#mockBanner")
    assert "The backend holds a platform session." in ui.page.get_attribute("#apiStatus", "title")


def test_header_health_uses_api_reachable(ui):
    """STUB (kept): live-mode health answers (api_reachable true / false) and a 503.
    Mock mode always reports api_reachable null, so these states need a stub."""
    state = {"health": {"status": "ok", "version": "1", "api_reachable": False, "mode": "live",
                        "authenticated": False}}
    ui.page.route(re.compile(r".*/api/health$"),
                  lambda r: r.fulfill(json=state["health"]) if state["health"] else r.fulfill(status=503, json={"detail": "down"}))
    ui.load()
    ui.page.wait_for_function("document.getElementById('apiStatus').innerText !== 'API: checking'")
    assert ui.page.inner_text("#apiStatus") == "Platform unreachable"
    assert "status-degraded" in ui.page.get_attribute("#statusIndicator", "class")
    assert ui.page.is_hidden("#mockBanner")
    assert "no platform session" in ui.page.get_attribute("#apiStatus", "title")
    state["health"] = dict(state["health"], api_reachable=True, authenticated=True)
    ui.page.evaluate("refreshHealth()")
    ui.page.wait_for_function("document.getElementById('apiStatus').innerText === 'Platform reachable'")
    assert "status-connected" in ui.page.get_attribute("#statusIndicator", "class")
    state["health"] = None
    ui.page.evaluate("refreshHealth()")
    ui.page.wait_for_function("document.getElementById('apiStatus').innerText === 'Backend unreachable'")
    drop_errors(ui, "status of 503")


# ---------------------------------------------------------------------------
# Layout and states (UI-24)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("width", [1920, 1366, 1024])
def test_layout_has_no_clipped_actions_at_common_widths(server, browser, plotly, seed, width):
    long_id = "whisper_iron_condor_narrow_135pm_with_a_much_longer_identifier"
    sid = seed.sweep(name="A very long sweep name " * 6, strategy_ids=["x"] * 3, total=8, completed=4, failed=4)
    for i in range(1, 9):
        if i % 2:
            seed.run(sid, strategy_id=long_id, status="failed", error_message="x")
        else:
            seed.run(sid, strategy_id=long_id)
    context, ui = make_ui(browser, server, plotly, width=width, height=900)
    try:
        ui.load()
        assert ui.page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), width
        boxes = ui.page.evaluate(
            """(() => { const c = document.querySelector('.runs-table-container').getBoundingClientRect();
                return [...document.querySelectorAll('#runsTableBody button[data-action=delete]')].map(b => {
                    const r = b.getBoundingClientRect(); return [r.left, r.right, c.left, c.right]; }); })()""")
        assert boxes and all(l >= cl - 0.5 and r <= cr + 0.5 for l, r, cl, cr in boxes), (width, boxes[:2])
        titled = ui.page.evaluate(
            "[...document.querySelectorAll('#runsTableBody .cell-strategy')].every(e => e.title.length > 0)")
        assert titled
        name = ui.page.locator("#sweepList h4").first
        assert name.get_attribute("title").startswith("A very long sweep name")
        selection_fits = ui.page.evaluate(
            """(() => { const c = document.getElementById('strategySelection').getBoundingClientRect();
                return [...document.querySelectorAll('#strategySelection button')].filter(b => b.getClientRects().length)
                    .every(b => { const r = b.getBoundingClientRect();
                        return r.left >= c.left - 0.5 && r.right <= c.right + 0.5; }); })()""")
        assert selection_fits, width
        plot_ok = ui.page.evaluate(
            """(() => { const p = document.getElementById('correlatorPlot').getBoundingClientRect();
                const c = document.getElementById('resultsPanel').getBoundingClientRect();
                return p.right <= c.right + 0.5 && p.left >= c.left - 0.5; })()""")
        assert plot_ok
        assert not ui.errors, ui.errors
    finally:
        context.close()


def test_empty_loading_and_error_states(ui, seed):
    ui.load()
    assert "No runs yet" in ui.page.inner_text("#runsTableBody")
    assert "No sweeps yet" in ui.page.inner_text("#sweepList")
    assert "No runs to plot yet" in ui.page.inner_text("#correlatorPlot")
    ui.page.fill("#strategySearch", "zzzz-no-such-strategy")
    assert 'No strategies match "zzzz-no-such-strategy"' in ui.page.inner_text("#strategyList")
    ui.page.select_option("#runsStatusFilter", "failed")
    ui.page.wait_for_function("resultsUI.state === 'ready'")
    assert "No runs match these filters" in ui.page.inner_text("#runsTableBody")
    # A real error answer: the backend refuses an unknown sort field (422).
    ui.page.evaluate("resultsUI.sort = {field: 'no_such_field', order: 'desc'}")
    ui.page.click("#refreshRunsBtn")
    ui.page.wait_for_function("resultsUI.state === 'error'")
    text = ui.page.inner_text("#runsTableBody")
    assert "Could not load runs: Unknown sort field 'no_such_field'" in text, text
    drop_errors(ui, "status of 422")


def test_delete_all_runs_warns_about_active_sweeps_and_reports_the_count(ui, seed):
    active = seed.sweep(status="running", total=10, completed=3, name="still going")
    for _ in range(3):
        seed.run(active)
    seed.run()
    ui.load()
    ui.page.click("#deleteAllRunsBtn")
    ui.wait_open("confirmModal")
    message = ui.page.inner_text("#confirmMessage")
    assert "Delete all 4 runs in the database" in message, message
    assert f"1 sweep is still active (#{active} still going (running))" in message, message
    assert "keeps running" in message, message
    ui.page.click("#confirmOkBtn")
    assert ui.alert_title() == "Delete All Runs"
    text = ui.alert_text()
    assert text.startswith("Deleted 4 runs.") and "Active sweeps keep adding new runs." in text, text
    assert ui.page.evaluate("resultsUI.lastDelete") == {"deleted": 4, "asked": 4}
    assert seed.get("/api/runs")["total"] == 0


def test_run_detail_names_the_strategy_and_words_warnings_plainly(ui, seed):
    lib = seed.strategy("SHORT_PUT_DELTA")
    rid = seed.run(strategy_id=lib["strategy_id"], warnings=[
        "starting_capital not reported by the platform; derived as ending NLV minus the sum of session P&L.",
        "Something the UI has no wording for."])
    ui.load()
    ui.page.evaluate(f"resultsUI.viewRun({rid})")
    ui.wait_open("runDetailModal")
    assert ui.page.inner_text("#runDetailTitle") == f"Run #{rid} \u2014 {lib['name']}"
    assert f"(ID {lib['strategy_id']})" in ui.page.inner_text("#runDetailContent .run-detail-meta")
    notes = ui.page.locator("#runDetailContent .run-warnings li").all_inner_texts()
    assert notes[0].startswith("The platform did not report the starting capital.") and "NLV" not in notes[0], notes
    assert "starting_capital" not in notes[0] and notes[1] == "Something the UI has no wording for.", notes
    counted = ui.page.locator("#runDetailContent dd.metric-text")
    assert counted.count() == 1 and counted.inner_text() == "individual trades"
    # The P&L note describes the view on screen.
    note = ui.page.inner_text("#runEquityNote")
    if note:
        assert not note.startswith("Starts from the starting capital"), note
    ui.page.keyboard.press("Escape")
    ui.wait_closed("runDetailModal")


def test_runs_import_errors_count_rows_from_one(ui, seed):
    ui.load()
    ui.page.evaluate("resultsUI.importRunData({runs: [{data_source: 'mock', params: {}}]}, 'bad.json')")
    text = ui.alert_text()
    assert "Row 1: status must be one of completed, failed (it is missing)" in text, text
    assert "None" not in text and "row 0" not in text, text


def test_one_sweep_export_names_its_sweep(ui, seed):
    sid = seed.sweep(total=1)
    seed.run(sid)
    ui.load()
    ui.page.select_option("#runsBatchFilter", str(sid))
    ui.page.wait_for_function(f"resultsUI.state === 'ready' && resultsUI.filters.batch_id === '{sid}'")
    with ui.page.expect_download() as info:
        ui.page.click("#exportRunsBtn")
    name = info.value.suggested_filename
    assert re.fullmatch(rf"runs_sweep{sid}_\w+\.json", name), name
    assert f"of sweep #{sid} to {name}" in ui.page.inner_text("#resultsUpdated")


def test_drawdown_sort_and_axes_are_named_by_size(ui, seed):
    seed.run(max_drawdown_pct=0.5)
    seed.run(max_drawdown_pct=4.0)
    ui.load()
    ui.page.click("#runsTableHead button[data-sort=max_drawdown_pct]")
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.sort.field === 'max_drawdown_pct'")
    head = ui.page.locator("#runsTableHead button[data-sort=max_drawdown_pct]")
    assert "smallest first" in head.inner_text() and "smallest drawdown first" in head.get_attribute("title")
    assert ui.page.evaluate("resultsUI.runs.map(r => r.max_drawdown_pct)") == [0.5, 4.0]
    head.click()
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.sort.order === 'desc'")
    assert "largest first" in ui.page.locator("#runsTableHead button[data-sort=max_drawdown_pct]").inner_text()
    ui.page.select_option("#xParam", "metric:max_drawdown_pct")
    assert ui.page.evaluate("resultsUI.axisTitle(ResultsUI.parseAxis('metric:max_drawdown_pct'))").endswith("as a loss")
    words = ui.page.evaluate("[...document.getElementById('paretoDirX').options].map(o => o.textContent)")
    assert words == ["larger drawdown is better", "smaller drawdown is better"], words
    assert ui.page.input_value("#paretoDirX") == "minimize"
    # Parameter axes use catalog labels.
    label = ui.page.evaluate("strategyUI.paramLabel('SHORT_PUT_DELTA')")
    options = ui.page.evaluate("[...document.querySelectorAll('#xParam option')].map(o => [o.value, o.textContent])")
    assert ["param:SHORT_PUT_DELTA", label] in options and label != "SHORT_PUT_DELTA", options


def test_finished_card_rate_has_the_live_basis(ui, seed):
    """A finished sweep's rate is the backend's (active time), labelled runs/s; no rate
    for a sweep that ran under a second or took every candidate from the cache."""
    done = seed.sweep(status="completed", total=2, completed=2, started_ago=600, ended_ago=480)
    cached = seed.sweep(status="completed", total=3, completed=0, skipped=3, started_ago=60, ended_ago=30)
    instant = seed.sweep(status="completed", total=2, completed=2, started_ago=0.4, ended_ago=0.0)
    ui.load()
    ui.page.wait_for_function(f"queueUI.finalProgress[{done}] !== undefined && queueUI.finalProgress[{cached}] !== undefined")
    final = seed.get(f"/api/sweeps/{done}/progress")
    rate, _ = _rate_eta(card(ui, done))
    assert rate is not None and abs(rate - final["requests_per_second"]) < 0.002, card(ui, done)
    assert "req/s" not in card(ui, done)
    assert "Rate" not in card(ui, cached), card(ui, cached)
    assert "Rate" not in card(ui, instant), card(ui, instant)
    # A finished bar takes the success colour.
    assert ui.page.evaluate(f"document.querySelector(\"#sweepList [data-batch='{done}'] .sweep-progress-bar\")"
                            ".classList.contains('is-done')")


def test_plot_empty_message_goes_when_a_filter_is_cleared(ui, seed):
    """A filter without runs says so in the chart; clearing it redraws the plot and the
    old message does not stay under it (Plotly.purge keeps the js-plotly-plot class)."""
    ids = [seed.run(total_pnl=100.0 * (i + 1), max_drawdown_pct=1.0 + i) for i in range(3)]
    drawn = "(() => { const g = document.getElementById('correlatorPlot'); return !!(g && g.data && g.data.length); })()"
    ui.load()
    ui.page.wait_for_function(drawn)
    assert ui.page.locator("#correlatorPlot .plot-empty").count() == 0
    ui.page.select_option("#runsStatusFilter", "failed")
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.filters.status === 'failed'"
                              " && resultsUI.plotRuns.length === 0")
    assert ui.page.inner_text("#correlatorPlot > .plot-empty") == "No runs match these filters."
    assert ui.page.locator("#correlatorPlot .plot-empty").count() == 1
    ui.page.select_option("#runsStatusFilter", "")
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.filters.status === ''"
                              " && resultsUI.plotRuns.length === 3")
    ui.page.wait_for_function(drawn)
    assert ui.page.locator("#correlatorPlot .plot-empty").count() == 0, ui.page.inner_text("#correlatorPlot")
    assert "No runs" not in ui.page.inner_text("#correlatorPlot")
    assert sorted({i for t in ui.plot() if t["mode"] == "markers" for i in (t["customdata"] or [])}) == sorted(ids)
    # Drawdowns are plotted as losses (negative), the way the table shows them.
    runs = next(t for t in ui.plot() if t["name"] == "Runs")
    assert all(v < 0 for v in runs["x"]) and sorted(runs["x"]) == [-3.0, -2.0, -1.0], runs["x"]


# ---------------------------------------------------------------------------
# Dead code, unhandled rejections, graduated defaults, exit badges (UI-26)
# ---------------------------------------------------------------------------


def test_dead_code_is_gone_and_failures_are_handled(ui):
    ui.load()
    gone = ui.page.evaluate(
        """[typeof strategyUI.openParamPicker, typeof strategyUI.openParamPickerDialog,
            typeof strategyUI.renderParamEditor, typeof strategyUI.switchBuilderTab,
            typeof strategyUI.unusedParamsInGroup, typeof api.systemStatus, typeof api.validateStrategy,
            typeof fmt.isMissing, typeof resultsUI.countLabel, typeof strategyUI.getSweepRanges,
            typeof queueUI.destroy,
            typeof queueUI.showErrors, typeof api.getSweepProgress, typeof strategyUI.collectSweepRanges]""")
    assert gone == ["undefined"] * 11 + ["function"] * 3
    assert ui.page.evaluate("document.getElementById('addParamBtn')") is None

    # Unknown run: a readable message, no unhandled rejection.
    ui.page.evaluate("resultsUI.showError(424242)")
    assert "Could not load the run: Run not found" in ui.alert_text()
    drop_errors(ui, "status of 404")

    # Graduated schedules start empty (placeholder visible); badges follow the method.
    ui.page.click("#addStrategyBtn")
    ui.wait_open("strategyBuilderModal")
    ui.page.evaluate("strategyUI.applyExitMethod('graduated_tp')")
    grad = ui.page.locator("#paramEditor .param-value[data-param=GRADUATED_TP]")
    # No structure chosen yet: the example fits sold and bought premium alike.
    assert grad.input_value() == "" and grad.get_attribute("placeholder") == "(30,50),(60,25)"
    assert "GRADUATED_TP" not in ui.page.evaluate("strategyUI.collectBuilderParams()")
    badge = "#paramEditor .param-row[data-param=EXIT_METHOD] .badge"
    assert ui.page.text_content(badge) == "Custom"
    ui.page.evaluate("strategyUI.applyExitMethod('trailing_stop')")
    assert ui.page.text_content(badge) == "Custom"
    ui.page.evaluate("strategyUI.applyExitMethod('trailing_profit')")
    assert ui.page.text_content(badge) == "WT"
    assert ui.page.evaluate(
        "strategyUI.getStrategyBadges({signal_type: 'time', parameters: {EXIT_METHOD: 'trailing_stop'}})"
    ).count("Custom") == 1
    ui.page.evaluate("strategyUI.closeBuilder()")


# ---------------------------------------------------------------------------
# UX review 2: queue bulk actions, health chip, seasonality layout, sweep form
# feedback, consistent wording
# ---------------------------------------------------------------------------


def test_pause_all_leaves_queued_sweeps_and_bulk_buttons_follow_the_queue(ui, seed):
    """The backend pauses only a running sweep: Pause All targets those and says
    what happens to the queued ones; bulk buttons are off with nothing to act on."""
    ui.load()
    for btn in ("#pauseBtn", "#resumeBtn", "#cancelBtn", "#deleteAllSweepsBtn"):
        assert ui.page.is_disabled(btn), btn
    running = seed.sweep(status="running", total=10, completed=2, name="probe running")
    queued = seed.sweep(status="queued", total=5, name="probe queued")
    ui.page.evaluate("queueUI.loadSweeps()")
    ui.page.wait_for_selector(f"#sweepList [data-batch='{queued}']")
    ui.page.wait_for_function("!document.getElementById('pauseBtn').disabled")
    assert ui.page.is_enabled("#cancelBtn")
    assert ui.page.is_disabled("#resumeBtn") and ui.page.is_disabled("#deleteAllSweepsBtn")
    assert ui.page.evaluate("queueUI.bulkTargets('pause').map(s => s.id)") == [running]
    assert sorted(ui.page.evaluate("queueUI.bulkTargets('cancel').map(s => s.id)")) == sorted([running, queued])
    ui.page.click("#pauseBtn")
    ui.wait_open("confirmModal")
    message = ui.page.inner_text("#confirmMessage")
    assert message.startswith("Pause 1 sweep?") and "1 queued sweep is left queued" in message, message
    ui.page.click("#confirmCancelBtn")
    ui.wait_closed("confirmModal")
    assert ui.posted(f"/api/sweeps/{queued}/control") == [] and ui.posted(f"/api/sweeps/{running}/control") == []


def test_an_interrupted_sweep_offers_a_resume(ui, seed):
    """A sweep the server stopped (not one cancelled by a person) has a Resume
    button, notes what it reuses, and Restart targets exactly those sweeps."""
    ui.load()
    strategy = seed.strategy("SHORT_PUT_DELTA")
    request = {  # what POST /api/sweeps stores, so the restart has a plan
        "strategy_ids": [strategy["id"]], "sweep_mode": "grid",
        "objectives": [{"metric": "total_pnl", "direction": "maximize"}],
        "grid_params": {"SHORT_PUT_DELTA": {"values": [0.1, 0.2]}},
    }
    interrupted = seed.sweep(status="cancelled", total=2, completed=1, name="crashed",
                             strategy_ids=[strategy["id"]], request=request,
                             interrupt_reason="shutdown",
                             error_message="Stopped because the server shut down; resume the sweep to continue it.")
    plain = seed.sweep(status="cancelled", total=4, name="cancelled by hand",
                       error_message="Cancelled.")
    ui.page.evaluate("queueUI.loadSweeps()")
    ui.page.wait_for_selector(f"#sweepList [data-batch='{interrupted}']")
    assert card_buttons(ui, interrupted) == ["restart", "runs", "delete"]
    assert "Resume" in ui.page.inner_text(f"#sweepList [data-batch='{interrupted}']")
    assert "1 of 2 candidates are already stored" in ui.page.inner_text(
        f"#sweepList [data-batch='{interrupted}']")
    assert "restart" not in card_buttons(ui, plain)
    # An older batch the flag predates: its message says the server shut it down.
    legacy = seed.sweep(status="cancelled", total=4, name="old crash",
                        error_message="Stopped because the server shut down. Results so far are kept; resume it.")
    ui.page.evaluate("queueUI.loadSweeps()")
    ui.page.wait_for_selector(f"#sweepList [data-batch='{legacy}']")
    assert card_buttons(ui, legacy) == ["restart", "runs", "delete"]
    assert sorted(ui.page.evaluate("queueUI.bulkTargets('restart').map(s => s.id)")) == sorted(
        [interrupted, legacy])
    assert ui.page.is_enabled("#resumeInterruptedBtn")
    ui.page.click(f"#sweepList [data-batch='{interrupted}'] button[data-action=restart]")
    assert ui.posted(f"/api/sweeps/{interrupted}/control") == [{"action": "restart"}]


def test_health_chip_follows_the_socket_back_after_an_outage(ui):
    """A lost /ws re-checks health (outage shown at once) and a reconnect re-checks
    again, so the chip never contradicts a page that loads normally."""
    ui.load()
    ui.page.wait_for_function("sweepEvents.connected", timeout=10000)
    ui.page.wait_for_function("document.getElementById('apiStatus').textContent === 'Mock API'")
    ui.page.route("**/api/health", lambda route: route.fulfill(status=503, body="{}", content_type="application/json"))
    ui.page.evaluate("sweepEvents.socket.close()")
    ui.page.wait_for_function("document.getElementById('apiStatus').textContent === 'Backend unreachable'",
                              timeout=5000)
    ui.page.unroute("**/api/health")
    # The socket comes back within its 1 s retry: the chip follows, long before the 60 s poll.
    ui.page.wait_for_function("sweepEvents.connected", timeout=10000)
    ui.page.wait_for_function("document.getElementById('apiStatus').textContent === 'Mock API'", timeout=5000)
    drop_errors(ui, "status of 503")


@pytest.mark.parametrize("width,height", [(1366, 768), (1920, 1080)])
def test_seasonality_charts_are_drawn_at_their_box_width(server, browser, plotly, seed, width, height):
    """Every seasonality chart is plotted after the grid is laid out: Plotly's
    width equals its box (the weekday chart used to keep the full width it was
    drawn at and lose Tue-Fri)."""
    if not plotly[1]:
        pytest.skip("needs the real Plotly bundle (layout widths)")
    from datetime import date, timedelta
    days = [d.isoformat() for d in (date(2024, 1, 1) + timedelta(days=i) for i in range(80)) if d.weekday() < 5]
    curve = [{"date": d, "pnl": (i % 5) * 10 - 15} for i, d in enumerate(days)]
    with_hours = seed.run(equity_curve=curve, seasonality_hourly={"10": 5.0, "11": -3.0, "14": 8.0})
    without = seed.run(equity_curve=curve)
    context, ui = make_ui(browser, server, plotly, width=width, height=height)
    try:
        ui.load()
        for rid, expect in ((without, {"weekday": True, "month": True}),
                            (with_hours, {"weekday": False, "hour": False, "month": True})):
            ui.page.evaluate(f"resultsUI.viewRun({rid})")
            ui.wait_open("runDetailModal")
            ui.page.wait_for_function(
                "[...document.querySelectorAll('#runSeasonality .seasonality-chart')].length > 1"
                " && [...document.querySelectorAll('#runSeasonality .seasonality-chart')]"
                ".every(g => g._fullLayout && g._fullLayout.width)")
            ui.page.wait_for_timeout(150)  # the next-frame resize
            boxes = ui.page.evaluate(
                """[...document.querySelectorAll('#runSeasonality .seasonality-chart')].map(g => ({
                    key: g.dataset.chart, wide: g.classList.contains('wide'),
                    box: g.clientWidth, plot: g._fullLayout.width,
                    x: (g.data[0] || {}).x }))""")
            grid = ui.page.evaluate("document.getElementById('runSeasonality').clientWidth")
            assert {b["key"]: b["wide"] for b in boxes} == expect, boxes
            for b in boxes:
                assert abs(b["plot"] - b["box"]) <= 3, (width, b)
                assert b["box"] >= (grid - 20 if b["wide"] else grid / 2 - 20), (width, grid, b)
            weekday = next(b for b in boxes if b["key"] == "weekday")
            assert weekday["x"] == ["Mon", "Tue", "Wed", "Thu", "Fri"], weekday
            ui.page.keyboard.press("Escape")
            ui.wait_closed("runDetailModal")
        assert not ui.errors, ui.errors
    finally:
        context.close()


def _red_token(ui) -> str:
    return ui.page.evaluate("""(() => { const t = document.createElement('span'); t.style.color = 'var(--red)';
        document.body.appendChild(t); const c = getComputedStyle(t).color; t.remove(); return c; })()""")


def test_sweep_form_flags_blocking_plans_and_optimizer_errors_inline(ui, seed):
    ui.load()
    _ready_sweep(ui)
    plan = lambda: ui.page.inner_text("#sweepPlan")  # noqa: E731
    color = lambda: ui.page.evaluate("getComputedStyle(document.getElementById('sweepPlan')).color")  # noqa: E731
    # Not blocking: neutral text, and what happens to combinations already backtested.
    assert "reused from the cache" in plan() and "Overwrite existing runs" in plan(), plan()
    ui.page.check("#overwriteExisting")
    assert "Overwrite is on" in plan() and "reused from the cache" not in plan(), plan()
    ui.page.uncheck("#overwriteExisting")
    assert color() != _red_token(ui)

    # Genetic population 20 at 10 % of 3: blocked, and shown in the red token.
    ui.page.select_option("#sweepMode", "genetic")
    ui.page.fill("#gaPopulation", "20")
    assert ui.page.evaluate("document.getElementById('sweepPlan').classList.contains('hint-error')")
    assert "needs at least 3 trials per strategy" in plan(), plan()
    assert color() == _red_token(ui), (color(), _red_token(ui))
    assert ui.page.evaluate("getComputedStyle(document.getElementById('sweepPlan'), '::before').content").startswith('"')

    # Optimizer settings are checked while typing, under the field and in the plan.
    ui.page.fill("#budgetPct", "100")
    ui.page.fill("#gaMutation", "1.5")
    assert ui.page.is_visible("#gaMutationError") and ui.page.inner_text("#gaMutationError") == "Must be at most 1."
    assert "#gaMutationError" in "#" + (ui.page.get_attribute("#gaMutation", "aria-describedby") or "")
    assert plan().startswith("Optimizer settings:") and "Mutation rate (0-1): must be at most 1." in plan()
    prefix = ui.page.evaluate("getComputedStyle(document.getElementById('sweepPlan'), '::before').content")
    assert "Fix before starting" in prefix, prefix
    assert color() == _red_token(ui)
    ui.page.fill("#gaMutation", "0.2")
    assert ui.page.is_hidden("#gaMutationError") and "Optimizer settings" not in plan()
    ui.page.fill("#gaElitism", "20")
    assert ui.page.inner_text("#gaElitismError") == "Must be smaller than the population size (20)."
    assert "Elitism size must be smaller than the population size." in plan()
    ui.page.fill("#gaElitism", "2")
    assert ui.page.is_hidden("#gaElitismError")
    assert not ui.page.evaluate("document.getElementById('sweepPlan').classList.contains('hint-error')"), plan()
    assert ui.posted("/api/sweeps") == []


def test_sweep_rows_say_when_they_send_one_value_or_a_values_list(ui, seed):
    ui.load()
    uuid = ui.page.evaluate("strategyUI.strategies.find(s => s.parameters && s.parameters.STOP_LOSS_PCT !== undefined"
                            " && s.parameters.SHORT_PUT_DELTA !== undefined).id")
    pick_strategies(ui.page, [uuid])
    row = _sweep_row("STOP_LOSS_PCT")
    catalog = ui.page.evaluate("strategyUI.catalogDefinitions().STOP_LOSS_PCT")
    label = ui.page.evaluate("strategyUI.paramLabel('STOP_LOSS_PCT')")
    assert ui.page.is_hidden(f"{row} .sweep-row-note")  # unticked rows say nothing
    ui.page.check(f"{row} .sweep-include")
    # Ticked as prefilled (the strategy's own value): one value, flagged in the row and the plan.
    assert ui.page.input_value(f"{row} .sweep-min") == ui.page.input_value(f"{row} .sweep-max")
    note = ui.page.inner_text(f"{row} .sweep-row-note")
    assert "Only 1 value" in note and "does not vary" in note, note
    plan = ui.page.inner_text("#sweepPlan")
    assert f"Not varied (1 value each): {label}" in plan, plan
    assert ui.page.evaluate("document.getElementById('sweepPlan').classList.contains('hint-warn')")
    # The catalog suggestion is one click away.
    apply = ui.page.locator(f"{row} .sweep-apply-catalog")
    assert apply.is_visible() and str(catalog["sweep_min"]) in apply.inner_text()
    apply.click()
    assert ui.page.input_value(f"{row} .sweep-min") == str(catalog["sweep_min"])
    assert ui.page.input_value(f"{row} .sweep-max") == str(catalog["sweep_max"])
    assert ui.page.is_hidden(f"{row} .sweep-row-note") and "Not varied" not in ui.page.inner_text("#sweepPlan")
    assert ui.page.inner_text(f"{row} .sweep-count") != "\u00d7 1"

    # A Values list replaces the range: the range inputs are off and the row says so.
    ui.page.fill(f"{row} .sweep-values", "100, 200, 300")
    for cls in (".sweep-min", ".sweep-max", ".sweep-increment"):
        assert ui.page.is_disabled(f"{row} {cls}")
        assert float(ui.page.evaluate(f"getComputedStyle(document.querySelector('{row} {cls}')).opacity")) < 0.6
    assert ui.page.inner_text(f"{row} .sweep-row-note") == "Using the 3 listed values; Min, Max and Increment are ignored."
    ui.page.fill(f"{row} .sweep-values", "")
    assert ui.page.is_enabled(f"{row} .sweep-min") and ui.page.is_hidden(f"{row} .sweep-row-note")


def test_queue_cards_use_the_form_wording_and_say_when_everything_was_cached(ui, seed):
    trials = seed.sweep(status="completed", sweep_mode="optuna", total=1234, completed=1234,
                        request={"optuna_params": {"n_trials": 1234}}, budget_pct=10.0)
    cached = seed.sweep(status="completed", total=15, completed=0, skipped=15)
    grid = seed.sweep(status="running", total=5000, completed=344, started_ago=60)
    ui.load()
    ui.page.wait_for_selector(f"#sweepList [data-batch='{grid}']")
    text = card(ui, trials)
    # Short mode names on the cards (the builder's option says more, in the title).
    mode = ui.page.evaluate(f"document.querySelector(\"#sweepList [data-batch='{trials}'] .sweep-meta strong\").textContent")
    assert mode == "Optuna TPE" and "(single objective)" not in text, (mode, text)
    assert "Trials: 1,234 per strategy" in text, text
    assert "Budget:" not in text and "1,234/1,234 processed" in text, text
    text = card(ui, grid)
    assert "Mode: Grid search" in text and "Budget: 100%" in text and "344/5,000 processed" in text, text
    assert "Active sweeps (1): 344/5,000 processed" in ui.page.inner_text("#activeProgressLabel")
    text = card(ui, cached)
    assert "Every combination was already backtested" in text and "Overwrite existing runs" in text, text
    assert "already backtested" not in card(ui, trials)


def test_run_detail_and_table_use_catalog_labels_and_strategy_names(ui, seed):
    lib = seed.strategy("SHORT_PUT_DELTA", "STOP_LOSS_PCT")
    rid = seed.run(strategy_id=lib["strategy_id"], stats_basis="session", trade_count=36, params={
        "SHORT_PUT_DELTA": 0.34, "STOP_LOSS_PCT": 300, "DAYS_OF_WEEK": ["Monday", "Wednesday", "Friday"],
        "EXIT_METHOD": "trailing_profit", "STRUCTURE": "pcs"})
    other = seed.run(strategy_id="not_in_library_xyz")
    ui.load()
    cells = table_cells(ui, rid)
    assert lib["name"] in cells["strategy_id"] and lib["strategy_id"] in cells["strategy_id"], cells
    assert "sessions" in cells["trade_count"] and "sess." not in cells["trade_count"]
    assert table_cells(ui, other)["strategy_id"] == "not_in_library_xyz"
    ui.page.evaluate(f"resultsUI.viewRun({rid})")
    ui.wait_open("runDetailModal")
    rows = ui.page.evaluate(
        "Object.fromEntries([...document.querySelectorAll('#runDetailContent .params-table tr')]"
        ".map(tr => [tr.dataset.param, [tr.querySelector('.param-label').innerText, tr.cells[1].innerText]]))")
    labels = ui.page.evaluate("(ks) => ks.map(k => strategyUI.paramLabel(k))", ["SHORT_PUT_DELTA", "STOP_LOSS_PCT"])
    assert rows["SHORT_PUT_DELTA"][0] == labels[0] != "SHORT_PUT_DELTA", rows
    assert rows["STOP_LOSS_PCT"] == [labels[1], "300 %"], rows
    assert rows["DAYS_OF_WEEK"][1] == "Mon, Wed, Fri", rows
    assert rows["EXIT_METHOD"][1].startswith("Trailing profit"), rows
    assert rows["STRUCTURE"][1] == ui.page.evaluate("strategyUI.structureLabel('pcs')"), rows
    counted = ui.page.locator("#runDetailContent .metric-row-text")
    assert counted.locator("dd").inner_text() == "traded sessions"
    box = counted.locator("dt").bounding_box()
    assert box and box["height"] < 30, box  # "Counted as" on one line


def test_graduated_values_read_as_written_in_run_detail_and_compare(ui, seed):
    """Negative stop steps and the list form are shown as "(30,-200),(60,-100)" (never as
    JSON pairs or with a lost sign), with the exit method's label, in the run detail and in
    the compare table."""
    text = seed.run(strategy_id="grad_detail", params={
        "STRUCTURE": "pcs", "EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(30,-200),(60,-100)"})
    listed = seed.run(strategy_id="grad_detail", params={
        "STRUCTURE": "pcs", "EXIT_METHOD": "graduated_sl", "GRADUATED_SL": [[30, -150], [60.5, -100]]})
    ui.load()
    shown = {}
    for rid in (text, listed):
        ui.page.evaluate(f"resultsUI.viewRun({rid})")
        ui.wait_open("runDetailModal")
        rows = ui.page.evaluate(
            "Object.fromEntries([...document.querySelectorAll('#runDetailContent .params-table tr')]"
            ".map(tr => [tr.dataset.param, tr.cells[1].innerText]))")
        assert rows["EXIT_METHOD"] == "Graduated stop loss % (up to minute, negative loss % steps)", rows
        shown[rid] = rows["GRADUATED_SL"]
        ui.page.keyboard.press("Escape")
        ui.wait_closed("runDetailModal")
    assert shown == {text: "(30,-200),(60,-100)", listed: "(30,-150),(60.5,-100)"}, shown
    ui.page.check(f"#runsTableBody input[data-select='{text}']")
    ui.page.check(f"#runsTableBody input[data-select='{listed}']")
    ui.page.click("#compareRunsBtn")
    ui.wait_open("infoModal")
    row = ui.page.inner_text("#infoModalContent .compare-table tr[data-param=GRADUATED_SL]")
    assert "(30,-200),(60,-100)" in row and "(30,-150),(60.5,-100)" in row and "[" not in row, row


def test_export_status_gives_a_readable_size(ui):
    ui.load()
    got = ui.page.evaluate("[812, 1, 2048, 3038106, 5 * 1024 ** 3].map(n => fmt.bytes(n))")
    assert got == ["812 bytes", "1 byte", "2 KB", "2.9 MB", "5 GB"], got


def test_picker_rows_match_the_library_tags_and_show_unsupported(ui, seed):
    ui.load()
    lib = ui.page.evaluate("strategyUI.strategies.map(s => ({id: s.id, n: strategyUI.provenanceOf(s).unsupported.length,"
                           " tag: strategyUI.strategyTag(s)}))")
    flagged = next(s for s in lib if s["n"])
    plain_wt = next(s for s in lib if not s["n"] and s["tag"] == "whispertrades")
    ui.page.click("#chooseStrategiesBtn")
    ui.wait_open("strategyPickerModal")
    chip = ui.page.locator(f"#pickerTableBody tr[data-id='{flagged['id']}'] .badge-unsupported-chip")
    assert chip.count() == 1 and chip.inner_text().lower() == f"{flagged['n']} unsupported"
    assert "cannot express" in chip.get_attribute("title")
    assert ui.page.locator(f"#pickerTableBody tr[data-id='{plain_wt['id']}'] .badge-unsupported-chip").count() == 0
    tag = ui.page.inner_text(f"#pickerTableBody tr[data-id='{plain_wt['id']}'] .badge-whispertrades")
    library_tag = ui.page.evaluate("document.querySelector('#strategyList .badge-whispertrades').innerText")
    assert tag == library_tag, (tag, library_tag)
    # Structure chips carry the same label as the rows.
    chips = ui.page.evaluate("[...document.querySelectorAll('#pickerChips .chip[data-group=structure]')]"
                             ".map(c => [c.dataset.value, c.querySelector('.chip-label').textContent])")
    for value, text in chips:
        assert text == ui.page.evaluate("(v) => strategyUI.structureLabel(v)", value), (value, text)
    ui.page.keyboard.press("Escape")


# ---------------------------------------------------------------------------
# Round 3: MAR ratio, cached rows, queue wording, budget / concurrency checks,
# blocking plans, deleted strategies and the backend plan preview
# ---------------------------------------------------------------------------


def test_mar_ratio_in_the_table_detail_and_compare(ui, seed):
    curve = [{"date": "2024-01-02", "pnl": 20}, {"date": "2024-01-03", "pnl": 30}]
    a = seed.run(cagr_pct=6.0, max_drawdown_pct=2.4, total_pnl=50, equity_curve=curve)  # MAR 2.5
    flat = seed.run(cagr_pct=5.0, max_drawdown_pct=0, total_pnl=70, params={"SHORT_PUT_DELTA": 0.2},
                    equity_curve=curve)
    stored = {r["id"]: r for r in seed.get("/api/runs")["runs"]}
    assert stored[a]["mar_ratio"] == pytest.approx(2.5) and stored[flat]["mar_ratio"] is None
    described = next(m for m in seed.get("/api/metrics")["metrics"] if m["key"] == "mar_ratio")["description"]
    ui.load()
    assert table_cells(ui, a)["mar_ratio"] == "2.50"
    assert table_cells(ui, flat)["mar_ratio"] == DASH  # no drawdown: unavailable, not 0
    # Unavailable is not a failure: the run stays a completed one.
    row = ui.page.locator(f"#runsTableBody tr[data-run='{flat}']")
    assert row.locator(".status-badge").inner_text().lower() == "completed" and row.locator(".run-error").count() == 0
    head = ui.page.locator("#runsTableHead button[data-sort=mar_ratio]")
    assert head.inner_text().startswith("MAR") and described in head.get_attribute("title")
    head.click()
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.sort.field === 'mar_ratio'")
    assert any(q.get("sort") == "mar_ratio" or q.get("sort_by") == "mar_ratio" for q in ui.queries("/api/runs"))

    ui.page.evaluate(f"resultsUI.viewRun({a})")
    ui.wait_open("runDetailModal")
    m = detail_metrics(ui)
    assert m["MAR ratio"] == "2.500"
    # MAR vs Calmar: each label explains itself (the catalog description).
    titles = ui.page.evaluate("Object.fromEntries([...document.querySelectorAll('#runDetailContent .metric-row dt')]"
                              ".map(d => [d.innerText, d.title]))")
    assert titles["MAR ratio"] == described and "trailing 36-month" in titles["Calmar ratio"], titles
    names = list(m)
    assert names.index("MAR ratio") == names.index("Calmar ratio") + 1, names
    ui.page.keyboard.press("Escape")
    ui.page.evaluate(f"resultsUI.viewRun({flat})")
    ui.wait_open("runDetailModal")
    assert detail_metrics(ui)["MAR ratio"] == DASH
    ui.page.keyboard.press("Escape")

    ui.page.check(f"#runsTableBody input[data-select='{a}']")
    ui.page.check(f"#runsTableBody input[data-select='{flat}']")
    ui.page.click("#compareRunsBtn")
    ui.wait_open("infoModal")
    table = ui.page.inner_text("#infoModalContent .compare-table")
    mar = next(line for line in table.splitlines() if line.startswith("MAR ratio"))
    assert "2.500" in mar and DASH in mar, mar
    assert ui.page.evaluate("[...document.querySelectorAll('#infoModalContent .compare-table td')]"
                            ".find(td => td.innerText === 'MAR ratio').title") == described
    # Strategy as name and ID, the source as a badge, and a legend that is more than an ID.
    assert ui.page.locator("#infoModalContent .compare-table .source-badge").count() == 2
    ui.page.wait_for_function("(() => { const g = document.getElementById('compareEquityPlot'); return g && g.data; })()")
    shown = ui.page.evaluate("[0.1, 0.2].map(v => { const d = strategyUI.paramDisplay('SHORT_PUT_DELTA', v); "
                             "return `${d.label} ${d.text}`; })")
    legend = sorted(t["name"] for t in ui.plot("compareEquityPlot"))
    assert legend == sorted([f"#{a} {shown[0]}", f"#{flat} {shown[1]}"]), legend  # the run and what sets it apart


def test_pareto_on_mar_counts_runs_without_mar_and_needs_metric_axes(ui, seed):
    for i in range(3):
        seed.run(cagr_pct=4.0 + i, max_drawdown_pct=1.0 + i, total_pnl=100.0 * (i + 1),
                 params={"SHORT_PUT_DELTA": 0.1 + i / 100})
    seed.run(cagr_pct=3.0, max_drawdown_pct=0, total_pnl=10)  # no drawdown: no MAR
    ui.load()
    options = ui.page.evaluate("[...document.querySelectorAll('#xParam option')].map(o => o.value)")
    assert "metric:mar_ratio" in options
    ui.page.select_option("#xParam", "metric:mar_ratio")
    ui.page.select_option("#yParam", "metric:total_pnl")
    ui.page.wait_for_function("/run without MAR/.test(document.getElementById('paretoStatus').innerText)")
    status = ui.page.inner_text("#paretoStatus")
    assert "1 run without MAR (no drawdown or unknown CAGR) not ranked" in status, status
    assert "failed" not in ui.page.inner_text("#correlatorNote")
    # A parameter axis has no front: the checkbox and the directions are dimmed.
    ui.page.select_option("#xParam", "param:SHORT_PUT_DELTA")
    assert ui.page.is_disabled("#paretoToggle") and ui.page.is_disabled("#paretoDirX")
    label = ui.page.locator("label:has(#paretoToggle)")
    assert "is-disabled" in label.get_attribute("class") and "two metric axes" in label.get_attribute("title")
    assert ui.page.is_checked("#paretoToggle")  # the choice is kept for metric axes
    # It looks off too: a grey box (not the amber "on" fill) and a muted label, like the dimmed selects.
    ui.page.wait_for_timeout(400)  # the box's colour change is a short transition
    look = ui.page.evaluate("""() => { const box = document.getElementById('paretoToggle');
        const label = box.closest('label'); const muted = getComputedStyle(document.documentElement)
            .getPropertyValue('--text-muted').trim(); const accent = getComputedStyle(document.documentElement)
            .getPropertyValue('--accent').trim();
        const rgb = (hex) => { const d = document.createElement('i'); d.style.color = hex; document.body.appendChild(d);
            const c = getComputedStyle(d).color; d.remove(); return c; };
        return {fill: getComputedStyle(box).backgroundColor, accent: rgb(accent), muted: rgb(muted),
                text: getComputedStyle(label).color, cursor: getComputedStyle(box).cursor}; }""")
    assert look["fill"] != look["accent"] and look["fill"] == look["muted"], look
    assert look["text"] == look["muted"] and look["cursor"] == "not-allowed", look
    ui.page.select_option("#xParam", "metric:mar_ratio")
    assert ui.page.is_enabled("#paretoToggle") and "is-disabled" not in (label.get_attribute("class") or "")
    # Nothing plotted: no status line at all.
    ui.page.select_option("#runsStatusFilter", "failed")
    ui.page.wait_for_function("resultsUI.state === 'ready' && resultsUI.plotRuns.length === 0")
    assert ui.page.is_hidden("#paretoStatus")


def test_cached_rows_name_the_sweep_that_backtested_them(ui, seed):
    first = seed.sweep(name="first sweep", total=1)
    shared = seed.run(first)
    second = seed.sweep(name="second sweep", total=1, completed=0, skipped=1)
    seed.link(second, shared, cached=True)
    own = seed.run(second)
    ui.load()
    ui.page.select_option("#runsBatchFilter", str(second))
    ui.page.wait_for_function(f"resultsUI.state === 'ready' && resultsUI.filters.batch_id === '{second}'")
    assert " ".join(table_cells(ui, shared)["batch_id"].split()) == f"#{first} (cached)"  # the note under the number
    title = ui.page.get_attribute(f"#runsTableBody tr[data-run='{shared}'] .cell-cached", "title")
    assert title.startswith(f"Result reused from sweep #{first} first sweep"), title
    assert table_cells(ui, own)["batch_id"] == f"#{second}"
    # Deleting a sweep keeps the runs another sweep also uses, and says so first.
    ui.page.click(f"#sweepList [data-batch='{first}'] button[data-action=delete]")
    ui.wait_open("confirmModal")
    text = ui.page.inner_text("#confirmMessage")
    assert "runs used only by this sweep are deleted" in text and "are kept" in text, text
    ui.page.click("#confirmOkBtn")
    ui.page.wait_for_function(f"!document.querySelector(\"#sweepList [data-batch='{first}']\")", timeout=10000)
    assert shared in {r["id"] for r in seed.get(f"/api/runs?batch_id={second}")["runs"]}


def test_queue_cards_use_short_labels_grey_cancelled_bars_and_a_finished_list(ui, seed):
    cancelled = seed.sweep(status="cancelled", total=4, completed=1, sweep_mode="pareto",
                           objectives=PARETO_OBJECTIVES, ended_ago=100)
    done = seed.sweep(status="completed", total=2)
    running = seed.sweep(status="running", total=5, completed=1, ended_ago=None)
    ui.load()
    ui.page.wait_for_function(f"!!document.querySelector(\"#sweepList [data-batch='{cancelled}']\")")
    text = card(ui, cancelled)
    assert "Pareto (NSGA-II)" in text and "Optuna NSGA-II, 2-4" not in text, text
    assert "Max drawdown % (min)" in text and "(%) (min)" not in text, text
    bar = f"#sweepList [data-batch='{cancelled}'] .sweep-progress-bar"
    assert ui.page.evaluate(f"document.querySelector(\"{bar}\").classList.contains('is-cancelled')")
    colors = ui.page.evaluate(f"""[getComputedStyle(document.querySelector("{bar}")).backgroundColor,
        getComputedStyle(document.querySelector("#sweepList [data-batch='{done}'] .sweep-progress-bar")).backgroundColor]""")
    assert colors[0] != colors[1], colors  # grey, not the success colour
    # Finished sweeps are grouped in a list that can be folded; active ones stay outside it.
    summary = ui.page.inner_text("#sweepList details.finished-sweeps > summary")
    assert summary.startswith("Finished sweeps (2)"), summary
    inside = ui.page.evaluate("[...document.querySelectorAll('#sweepList details.finished-sweeps [data-batch]')].map(c => +c.dataset.batch)")
    assert sorted(inside) == sorted([cancelled, done]) and running not in inside
    ui.page.click("#sweepList details.finished-sweeps > summary")
    assert not ui.page.evaluate("document.querySelector('#sweepList details.finished-sweeps').open")
    ui.page.evaluate("queueUI.renderSweeps()")
    assert not ui.page.evaluate("document.querySelector('#sweepList details.finished-sweeps').open")  # kept folded
    # Rate is shown the same way on every card that ran backtests (backend rate, else measured).
    rate = ui.page.evaluate("""QueueUI.rateAndEta({status: 'completed', started_at: new Date(Date.now() - 100000).toISOString(),
        completed_at: new Date().toISOString(), paused_seconds: 0}, {completed: 10, failed: 0, done: 10, total: 10},
        {requests_per_second: 0}).rate""")
    assert rate == pytest.approx(0.1, rel=0.05)


def test_budget_and_concurrency_are_checked_inline_and_block_the_plan(ui, seed):
    ui.load()
    _ready_sweep(ui)
    plan = lambda: ui.page.inner_text("#sweepPlan")  # noqa: E731
    red = lambda: ui.page.evaluate("document.getElementById('sweepPlan').classList.contains('hint-error')")  # noqa: E731
    assert not red()
    for value in ("0", "150", "", "1e"):
        if value == "1e":  # text the number field cannot parse (badInput): not reported as empty
            ui.page.fill("#budgetPct", "")
            ui.page.focus("#budgetPct")
            ui.page.keyboard.type("1e")
        else:
            ui.page.fill("#budgetPct", value)
        assert ui.page.is_visible("#budgetPctError"), value
        error = ui.page.inner_text("#budgetPctError")
        assert error.startswith("Must be a number from 0.1 to 100 %"), (value, error)
        assert ("(the field is empty)" in error) == (value == ""), (value, error)
        assert ("does not hold a number" in error) == (value == "1e"), (value, error)
        assert ui.page.get_attribute("#budgetPct", "aria-invalid") == "true", value
        assert plan().startswith("Budget must be a number from 0.1 to 100 %"), (value, plan())
        assert "Budget invalid" not in plan() and "Budget must be a number from 0.1 to 100 %" in plan(), plan()
        assert "100% budget" not in plan() and red(), (value, plan())
    ui.page.click("#startSweepBtn")
    assert "Budget must be a number from 0.1 to 100 %" in ui.alert_text()
    ui.page.fill("#budgetPct", "50")
    assert ui.page.is_hidden("#budgetPctError") and not red(), plan()
    assert ui.page.get_attribute("#budgetPct", "aria-invalid") != "true"
    for value in ("0", "17", "2.5", ""):
        ui.page.fill("#concurrency", value)
        assert ui.page.is_visible("#concurrencyError"), value
        assert "whole number from 1 to 16" in ui.page.inner_text("#concurrencyError"), value
        assert plan().startswith("Concurrent backtests must be a whole number from 1 to 16") and red(), (value, plan())
    ui.page.click("#startSweepBtn")
    assert "Concurrent backtests must be a whole number from 1 to 16" in ui.alert_text()
    ui.page.fill("#concurrency", "2")
    assert ui.page.is_hidden("#concurrencyError") and not red(), plan()
    assert ui.posted("/api/sweeps") == []


def test_duplicate_objective_turns_the_plan_red(ui, seed):
    ui.load()
    _ready_sweep(ui)
    ui.page.select_option("#sweepMode", "pareto")
    ui.page.locator("#objectiveRows .objective-metric").nth(1).select_option("total_pnl")
    assert "used twice" in ui.page.inner_text("#objectivesHint")
    plan = ui.page.inner_text("#sweepPlan")
    assert plan.startswith("Objectives:") and "used twice" in plan, plan
    assert ui.page.evaluate("document.getElementById('sweepPlan').classList.contains('hint-error')")
    ui.page.locator("#objectiveRows .objective-metric").nth(1).select_option("mar_ratio")
    assert not ui.page.evaluate("document.getElementById('sweepPlan').classList.contains('hint-error')"), \
        ui.page.inner_text("#sweepPlan")


def test_a_strategy_deleted_after_selection_is_named_and_dropped(ui, seed):
    base = seed.strategy("SHORT_PUT_DELTA", "STOP_LOSS_PCT")
    status, made = seed.call("POST", "/api/strategies", {
        "name": "Soon deleted", "strategy_id": "r3_soon_deleted", "signal_type": base["signal_type"],
        "parameters": base["parameters"]})
    assert status in (200, 201), made
    try:
        ui.load()
        pick_strategies(ui.page, [made["id"]])
        ui.page.fill("#sweepRanges .sweep-range-row[data-param=SHORT_PUT_DELTA] .sweep-values", "0.2, 0.22")
        ui.page.fill("#sweepName", "deleted meanwhile")
        assert seed.call("DELETE", f"/api/strategies/{made['id']}")[0] == 200  # e.g. in another tab
        ui.page.focus("#startSweepBtn")
        ui.page.keyboard.press("Enter")
        assert ui.alert_title() == "Sweep rejected by the backend"
        text = ui.alert_text()
        assert '"Soon deleted"' in text and "no longer exists" in text, text
        assert made["id"] not in text  # the display name, not the internal UUID
        # The keyboard user is back on Start Sweep, not at the top of the page.
        ui.page.wait_for_function("document.activeElement && document.activeElement.id === 'startSweepBtn'")
        ui.page.wait_for_function("strategyUI.getSelectedStrategies().length === 0")
        assert seed.get("/api/sweeps") == []
        drop_errors(ui, "status of 422")
    finally:
        seed.call("DELETE", f"/api/strategies/{made['id']}")


def test_plan_preview_uses_the_backend_plan_when_it_is_served(ui, seed):
    """POST /api/sweeps/plan: the form shows new vs cached backtests for exactly its body, and
    warns once a finished sweep has cached every combination. An older backend without the
    endpoint is detected from its API schema, never probed (no 404 / 405 in the console)."""
    served = "/api/sweeps/plan" in seed.get("/openapi.json")["paths"]
    ui.load()
    _ready_sweep(ui)
    plan = lambda: ui.page.inner_text("#sweepPlan")  # noqa: E731
    warn = "document.getElementById('sweepPlan').classList.contains('hint-warn')"
    if served:
        # (while it is asked the box says "Backend plan: checking the cache...")
        ui.page.wait_for_function("/Backend plan: (?!checking)/.test(document.getElementById('sweepPlan').innerText)",
                                  timeout=30000)
        body = ui.posted("/api/sweeps/plan")[-1]
        status, answer = seed.call("POST", "/api/sweeps/plan", body)
        assert status == 200 and (answer["new_total"], answer["cached_total"]) == (3, 0), answer
        assert "Backend plan: 3 new backtests, 0 reused from the cache." in plan(), plan()
        assert "reused from the cache (counted as" in plan()  # the cache rule stays explained
        assert not ui.page.evaluate(warn)
        # Backtest the same grid: once it finished, the plan says nothing new would run.
        done = seed.start_sweep(dict(body, name="fills the cache"))
        seed.wait_sweep(done["batch_id"], statuses=("completed",))
        ui.page.wait_for_function(
            "/Backend plan: 0 new backtests, 3 reused from the cache/.test(document.getElementById('sweepPlan').innerText)",
            timeout=30000)
        assert "No new backtests would run: every planned combination is already cached." in plan() \
            and ui.page.evaluate(warn), plan()
        # The launch answer says the same.
        _, text, _ = launch(ui, seed, "all cached")
        assert "0 new backtests, 3 reused from the cache. No new backtests would run" in text, text
    else:
        ui.page.wait_for_function("strategyUI._planEndpoint === false", timeout=10000)
        assert not [r for r in ui.requests if "/api/sweeps/plan" in r]
        assert "reused from the cache" in plan()
    # Adaptive modes: only bounds are known before the run (answer given in the page).
    ui.page.evaluate("""() => { api.planSweep = async () => ({total: 5, search_space: 9, new_total: null, cached_total: null,
        new_min_total: 1, new_max_total: 3, cached_min_total: 0, cached_max_total: 2, exact: false,
        warnings: ['Not logged in to the backtest platform: log in before starting this sweep.']});
        strategyUI._planEndpoint = true; strategyUI.invalidateServerPlan(); }""")
    ui.page.wait_for_function("/Backend plan: 1 to 3 new backtests, 0 to 2 reused from the cache/"
                              ".test(document.getElementById('sweepPlan').innerText)")
    assert "only these bounds are known" in plan() and "Not logged in to the backtest platform" in plan(), plan()
    assert "No new backtests would run" not in plan()


# ---------------------------------------------------------------------------
# Round 3 rework: the plan preview follows the cache, refused plans, user
# wording, busy states, and the results table / compare layout
# ---------------------------------------------------------------------------


def _plan_counts(new: int, cached: int) -> str:
    return f"Backend plan: {new} new backtest{'' if new == 1 else 's'}, {cached} reused from the cache"


_PLAN_IS_CURRENT = """() => { const p = strategyUI._serverPlan;
    if (!p || !p.result || strategyUI._planPending) return false;
    const {errors, payload} = sweepForm.buildPayload({forPlan: true});
    if (errors.length || !payload) return false;
    const body = Object.assign({}, payload); delete body.name;
    return p.key === JSON.stringify(body); }"""


def _wait_plan(ui, text: str, timeout: float = 30000):
    ui.page.wait_for_function("(t) => document.getElementById('sweepPlan').innerText.includes(t)", arg=text,
                              timeout=timeout)


def _wait_until(ui, check, timeout: float = 30.0, what: str = "condition"):
    """Poll a Python-side condition (e.g. the recorded requests) while the page runs."""
    deadline = time.time() + timeout
    while not check():
        if time.time() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        ui.page.wait_for_timeout(100)


def _copy_strategy(seed, strategy_id: str, name: str, *required: str) -> dict:
    """A private copy of a library strategy (the shared library stays untouched)."""
    base = seed.strategy(*required)
    status, made = seed.call("POST", "/api/strategies", {
        "name": name, "strategy_id": strategy_id, "signal_type": base["signal_type"],
        "parameters": base["parameters"]})
    assert status in (200, 201), made
    return made


def test_plan_preview_follows_the_cache_when_the_form_does_not_change(ui, seed, tmp_path):
    """The backend plan counts the cache, which changes while the form stays the same: a saved
    edit of a selected strategy (new code: nothing of it is cached), runs deleted or imported in
    Results. Each time the plan is asked again and its counts are the backend's for that body."""
    made = _copy_strategy(seed, "r3_plan_follows_cache", "Plan follows the cache", "SHORT_PUT_DELTA", "STOP_LOSS_PCT")
    try:
        ui.load()
        pick_strategies(ui.page, [made["id"]])
        ui.page.fill("#sweepRanges .sweep-range-row[data-param=SHORT_PUT_DELTA] .sweep-values", "0.2, 0.22, 0.24")
        _wait_plan(ui, _plan_counts(3, 0))
        body = ui.posted("/api/sweeps/plan")[-1]

        def backend():
            answer = seed.call("POST", "/api/sweeps/plan", body)[1]
            return answer["new_total"], answer["cached_total"]

        def fill_cache():
            done = seed.start_sweep(dict(body, name="fills the cache"))
            seed.wait_sweep(done["batch_id"], statuses=("completed",))
            _wait_plan(ui, _plan_counts(0, 3))
            assert "No new backtests would run: every planned combination is already cached." in \
                ui.page.inner_text("#sweepPlan")

        fill_cache()
        # 1. A saved edit of the strategy: its code changed, so nothing is cached for it.
        ui.page.evaluate("(u) => strategyUI.openBuilder(u)", made["id"])
        stop = "#paramEditor .param-row[data-param=STOP_LOSS_PCT] .param-value"
        ui.page.fill(stop, str(float(made["parameters"]["STOP_LOSS_PCT"]) + 7))
        ui.page.dispatch_event(stop, "change")
        with ui.page.expect_response(lambda r: r.request.method == "PUT" and "/api/strategies/" in r.url) as put:
            ui.page.click("#strategyBuilderForm button[type=submit]")
        assert put.value.ok
        _wait_plan(ui, _plan_counts(3, 0))
        assert backend() == (3, 0)
        # 2. Every run deleted in Results.
        fill_cache()
        with ui.page.expect_download() as info:
            ui.page.click("#exportRunsBtn")
        exported = tmp_path / "runs.json"
        info.value.save_as(exported)
        ui.page.click("#deleteAllRunsBtn")
        ui.wait_open("confirmModal")
        ui.page.click("#confirmOkBtn")
        assert ui.alert_text().startswith("Deleted ")
        _wait_plan(ui, _plan_counts(3, 0))
        assert backend() == (3, 0)
        # 3. Runs imported in Results: asked again, and the counts are the backend's.
        asked = len(ui.posted("/api/sweeps/plan"))
        with ui.page.expect_file_chooser() as chooser:
            ui.page.click("#importRunsBtn")
        chooser.value.set_files(str(exported))
        assert ui.alert_text().startswith("Imported ")
        _wait_until(ui, lambda: len(ui.posted("/api/sweeps/plan")) > asked, what="a new plan request")
        ui.page.wait_for_function("strategyUI._serverPlan && strategyUI._serverPlan.result && !strategyUI._planPending",
                                  timeout=30000)
        new, cached = backend()
        _wait_plan(ui, _plan_counts(new, cached))
    finally:
        seed.call("DELETE", f"/api/strategies/{made['id']}")


def test_a_plan_whose_every_combination_is_refused_is_red_and_blocks_start(ui, seed):
    """VIX Level Minimum swept above the strategy's own maximum: the definition check refuses
    every combination. The plan says so (not 'already cached'), is red, and Start sends nothing;
    a plan with some refused combinations names them, and the launch dialog gives the same split."""
    lib = seed.get("/api/strategies")
    vix = next(s for s in lib if "VIX_MAX" in s["parameters"] and "VIX_MIN" in s["parameters"]
               and float(s["parameters"]["VIX_MAX"]) <= 30)
    cap = float(vix["parameters"]["VIX_MAX"])
    ui.load()
    # The row's own value check marks these values first (see
    # test_swept_values_the_strategy_refuses_are_marked_on_the_row); it is
    # switched off here to reach what the backend plan says about them.
    ui.page.evaluate("strategyUI.sweepValueRefusal = () => null")
    pick_strategies(ui.page, [vix["id"]])
    row = "#sweepRanges .sweep-range-row[data-param=VIX_MIN]"
    ui.page.fill(f"{row} .sweep-values", f"{cap + 5:g}, {cap + 7:g}")
    _wait_plan(ui, _plan_counts(0, 0))
    plan = ui.page.inner_text("#sweepPlan")
    assert "2 refused by the definition check (recorded as failed, not backtested)" in plan, plan
    assert "Nothing would be backtested: every planned combination is refused" in plan, plan
    assert "already cached" not in plan, plan
    assert ui.page.evaluate("document.getElementById('sweepPlan').classList.contains('hint-error')")
    body = ui.posted("/api/sweeps/plan")[-1]
    answer = seed.call("POST", "/api/sweeps/plan", body)[1]
    assert (answer["new_total"], answer["cached_total"]) == (0, 0)
    assert sum(r["invalid"] for r in answer["strategies"]) == 2, answer
    ui.page.fill("#sweepName", "every combination refused")
    ui.page.click("#startSweepBtn")
    assert ui.alert_title() == "Sweep Builder"
    assert "Nothing would be backtested" in ui.alert_text()
    assert ui.posted("/api/sweeps") == [] and seed.get("/api/sweeps") == []
    # One fits, one is refused: an amber plan that names both, and Start runs it.
    ui.page.fill(f"{row} .sweep-values", f"{cap - 5:g}, {cap + 5:g}")
    _wait_plan(ui, _plan_counts(1, 0) + ", 1 refused by the definition check")
    assert ui.page.evaluate("document.getElementById('sweepPlan').classList.contains('hint-warn')")
    assert "Nothing would be backtested" not in ui.page.inner_text("#sweepPlan")
    _, text, _ = launch(ui, seed, "one refused")
    assert "1 new backtest, 0 reused from the cache, 1 refused by the definition check" in text, text
    assert "already cached" not in text, text


def _api_names(text: str, names=()) -> list[str]:
    """API spellings left in a plan text: snake_case names, quoted 'cached' / 'new', a..b ranges."""
    for name in names:
        text = text.replace(name, "")
    found = re.findall(r"\b[a-z0-9]+(?:_[a-z0-9]+)+(?:\.[a-z_]+)?\b", text)
    found += re.findall(r"'(?:cached|new|invalid|duplicates)'", text)
    found += re.findall(r"\w\.\.\w", text)
    return found


def test_plan_box_words_the_backend_warnings_for_users(ui, seed):
    """The backend plan's warnings name API fields (sweep_mode, overwrite_existing,
    optuna_params.timeout_s, 'cached' / 'new', cached_min..cached_max). The plan box rewords them
    or leaves out the ones it already says, for every mode and with overwrite on."""
    ui.load()
    uuid = _ready_sweep(ui)
    name = ui.page.evaluate("(u) => strategyUI.strategies.find(s => s.id === u).name", uuid)
    plan = lambda: ui.page.inner_text("#sweepPlan")  # noqa: E731
    _wait_plan(ui, _plan_counts(3, 0))
    body = ui.posted("/api/sweeps/plan")[-1]
    done = seed.start_sweep(dict(body, name="fills the cache"))
    seed.wait_sweep(done["batch_id"], statuses=("completed",))
    # Another sweep in the queue: its results may turn new backtests into cache hits.
    seed.sweep(status="running", total=5, completed=1, ended_ago=None)
    ui.page.fill("#sweepRanges .sweep-range-row[data-param=SHORT_PUT_DELTA] .sweep-values",
                 "0.2, 0.22, 0.24, 0.26, 0.28, 0.3")
    _wait_plan(ui, _plan_counts(3, 3))

    def check(case: str):
        ui.page.wait_for_function(_PLAN_IS_CURRENT, timeout=30000)  # the answer for the form as it is now
        ui.page.wait_for_function("/Backend plan: (?!checking)/.test(document.getElementById('sweepPlan').innerText)")
        text = plan()
        raw = ui.page.evaluate("strategyUI._serverPlan.result.warnings")
        assert not _api_names(text, [name]), (case, _api_names(text, [name]), text)
        return text, raw

    text, raw = check("grid")
    assert any("queued or running" in w for w in raw), raw
    assert "1 other sweep is queued or running: results it stores before this one starts can turn some of " \
           "the new backtests into cache hits." in text, text
    ui.page.select_option("#sweepMode", "optuna")
    ui.page.fill("#budgetPct", "50")
    ui.page.fill("#optunaTimeout", "60")
    text, raw = check("optuna")
    assert any(w.startswith("sweep_mode 'optuna'") for w in raw), raw  # left out: the counts line says it
    assert any("timeout_s" in w for w in raw), raw
    assert "only these bounds are known before it starts" in text and "The time limit (Timeout) may end" in text, text
    ui.page.fill("#optunaTimeout", "")
    ui.page.select_option("#sweepMode", "pareto")
    ui.page.fill("#budgetPct", "100")
    check("pareto")
    ui.page.select_option("#sweepMode", "genetic")
    ui.page.fill("#budgetPct", "100")
    # Generations set, population left to the backend (2 for a budget of 6): the search
    # stops before its budget (with both set the backend caps the budget at their product).
    # The form plans the same cap, so its counts line says 4 like the backend's note.
    ui.page.fill("#gaPopulation", "")
    ui.page.fill("#gaGenerations", "2")
    text, raw = check("genetic")
    assert any("genetic search stops" in w for w in raw), raw
    assert f'"{name}": the genetic search stops after 2 generations of 2 (population sized from the budget), ' \
           "so it runs 4 of the 6 trials the budget allows." in text, text
    assert "(capped at the auto population 2 \u00d7 2 generations = 4) up to 4 backtests per strategy, " \
           "up to 4 in total" in text, text
    assert "Strategy '" not in text and "generation(s)" not in text, text
    ui.page.select_option("#sweepMode", "grid")
    ui.page.check("#overwriteExisting")
    text, raw = check("overwrite")
    assert any(w.startswith("overwrite_existing is on") for w in raw), raw
    assert text.count("Overwrite is on") == 1 and "nothing is served from cache" not in text, text
    assert _plan_counts(6, 0) in text, text


def test_plan_and_start_say_while_they_wait_for_the_backend(ui, seed):
    """Large plans and launches take seconds. While POST /api/sweeps/plan is pending the box says
    the cache is being checked (aria-busy); a newer body cancels the older request; a failure
    that is not a refusal is asked again on the next change. Start says it is starting (button
    text, aria-busy, a status line) and is restored when the answer or an error arrives.
    The answers are held in the page by wrapping api.planSweep / api.createSweep; every request
    still reaches the real backend."""
    ui.load()
    _ready_sweep(ui)
    _wait_plan(ui, _plan_counts(3, 0))
    values = "#sweepRanges .sweep-range-row[data-param=SHORT_PUT_DELTA] .sweep-values"
    ui.page.evaluate("""() => { const real = api.planSweep.bind(api); window.__plans = [];
        api.planSweep = (body, opts) => new Promise((resolve, reject) => {
            window.__plans.push({signal: opts && opts.signal, go: () => real(body, opts).then(resolve, reject),
                fail: (e) => reject(e)}); }); }""")
    ui.page.fill(values, "0.2, 0.22")
    ui.page.wait_for_function("window.__plans.length === 1")
    assert "Backend plan: checking the cache\u2026" in ui.page.inner_text("#sweepPlan")
    assert ui.page.get_attribute("#sweepPlan", "aria-busy") == "true"
    ui.page.fill(values, "0.2, 0.22, 0.24, 0.26")
    ui.page.wait_for_function("window.__plans.length === 2")
    assert ui.page.evaluate("window.__plans[0].signal.aborted") is True  # the older request is cancelled
    ui.page.evaluate("window.__plans[1].go()")
    _wait_plan(ui, _plan_counts(4, 0))
    assert ui.page.get_attribute("#sweepPlan", "aria-busy") is None
    assert "checking the cache" not in ui.page.inner_text("#sweepPlan")
    # A server error is shown, not kept: the next change after the pause asks again.
    ui.page.fill(values, "0.2, 0.24")
    ui.page.wait_for_function("window.__plans.length === 3")
    ui.page.evaluate("window.__plans[2].fail(Object.assign(new Error('Internal Server Error'), {status: 500}))")
    _wait_plan(ui, "The backend plan could not be computed (Internal Server Error)")
    ui.page.evaluate("strategyUI.updateTotalCombinations()")  # within the pause: not asked again
    assert ui.page.evaluate("window.__plans.length") == 3
    ui.page.evaluate("strategyUI._serverPlan.retryAt = 0; strategyUI.updateTotalCombinations()")
    ui.page.wait_for_function("window.__plans.length === 4")
    ui.page.evaluate("window.__plans[3].go()")
    _wait_plan(ui, _plan_counts(2, 0))
    # Start Sweep while the backend queues the sweep.
    ui.page.evaluate("""() => { const real = api.createSweep.bind(api); window.__launch = null; window.__launches = 0;
        api.createSweep = (body) => new Promise((resolve, reject) => { window.__launches += 1;
            window.__launch = () => real(body).then(resolve, reject); }); }""")
    ui.page.fill("#sweepName", "busy start")
    ui.page.focus("#startSweepBtn")
    ui.page.keyboard.press("Enter")
    ui.page.wait_for_function("!!window.__launch")
    button = ui.page.locator("#startSweepBtn")
    # Busy, but never `disabled`: the keyboard focus stays on the button while the backend queues.
    assert button.inner_text() == "Starting sweep\u2026" and button.get_attribute("aria-disabled") == "true"
    assert button.get_attribute("aria-busy") == "true"
    assert ui.page.evaluate("document.activeElement.id") == "startSweepBtn"
    # A second press while it waits sends nothing more.
    ui.page.keyboard.press("Enter")
    # (Playwright will not click an aria-disabled button; the page's own click is what a mouse does.)
    ui.page.evaluate("document.getElementById('startSweepBtn').click()")
    assert ui.page.evaluate("window.__launches") == 1
    assert ui.page.is_visible("#sweepLaunchStatus")
    assert ui.page.inner_text("#sweepLaunchStatus").startswith("Queuing 2 backtests\u2026")
    assert ui.page.get_attribute("#sweepLaunchStatus", "role") == "status"
    ui.page.evaluate("window.__launch()")
    assert ui.alert_title() == "Sweep Created"
    text = ui.alert_text()
    bid = int(re.search(r"Sweep #(\d+) ", text).group(1))
    seed.call("POST", f"/api/sweeps/{bid}/control", {"action": "cancel"})
    assert len([s for s in seed.get("/api/sweeps") if s["name"] == "busy start"]) == 1  # one launch only
    assert button.inner_text() == "Start Sweep" and button.is_enabled() and button.get_attribute("aria-busy") is None
    assert button.get_attribute("aria-disabled") is None
    # The dialog gave the focus back to Start Sweep (not the page body).
    assert ui.page.evaluate("document.activeElement.id") == "startSweepBtn"
    assert ui.page.is_hidden("#sweepLaunchStatus")
    # An error restores the button too.
    ui.page.evaluate("() => { api.createSweep = () => Promise.reject(Object.assign(new Error('Backend down'), "
                     "{status: 503})); }")
    ui.page.fill("#sweepName", "fails")
    ui.page.click("#startSweepBtn")
    assert ui.alert_title() == "Create Sweep Failed" and "Backend down" in ui.alert_text()
    assert button.inner_text() == "Start Sweep" and button.is_enabled() and ui.page.is_hidden("#sweepLaunchStatus")
    assert button.get_attribute("aria-disabled") is None
    assert ui.page.evaluate("document.activeElement.id") == "startSweepBtn"  # back on Start after the error too


@pytest.mark.parametrize("width,height", [(1920, 1080), (1366, 768)])
def test_runs_table_and_compare_fit_with_the_mar_column(server, browser, plotly, seed, width, height):
    """Every column, MAR included, fits the container, so the sticky Actions column never covers
    a cell (failed rows have their "Why?" in the P&L cell; the cached / re-run note sits under the
    sweep number). Three runs compare side by side without sideways scrolling; premiums show cents."""
    lib = seed.get("/api/strategies")
    longest = max(lib, key=lambda s: len(s["name"]))
    first = seed.sweep(name="first sweep", total=4)
    later = seed.sweep(name="later overwrite sweep", total=4)
    runs = [seed.run(first, strategy_id=longest["strategy_id"], total_pnl=-12498.24 - i, cagr_pct=-12.34,
                     win_rate=55.5, sharpe_ratio=-1.23, max_drawdown_pct=55.55, trade_count=12345,
                     stats_basis="session", params={"SHORT_PUT_DELTA": 0.1 + i / 100, "PREMIUM_MIN": [0.5, 0.75, 1][i]})
            for i in range(3)]
    failed = seed.run(first, strategy_id=longest["strategy_id"], status="failed", error_message="boom")
    for r in runs + [failed]:
        seed.link(later, r, cached=True)  # later reused them: "#first (cached)" in its view
    rerun = seed.run(later, strategy_id=longest["strategy_id"])
    seed.link(first, rerun)  # first's result was backtested again by the later sweep
    context, ui = make_ui(browser, server, plotly, width=width, height=height)
    try:
        ui.load()
        layout = """() => { const t = document.querySelector('#runsTableBody').closest('table');
            const c = t.parentElement; const covered = [];
            document.querySelectorAll('#runsTableBody tr[data-run]').forEach((tr) => {
                const a = tr.querySelector('td.col-actions').getBoundingClientRect();
                tr.querySelectorAll('td:not(.col-actions)').forEach((td) => {
                    if (td.getBoundingClientRect().right > a.left + 0.5) covered.push(`${tr.dataset.run} ${td.className}`); }); });
            return {table: t.scrollWidth, box: c.clientWidth, covered}; }"""
        for batch in ("", str(later), str(first)):
            ui.page.select_option("#runsBatchFilter", batch)
            ui.page.wait_for_function(f"resultsUI.state === 'ready' && resultsUI.filters.batch_id === '{batch}'")
            got = ui.page.evaluate(layout)
            assert got["table"] <= got["box"] + 0.5 and got["covered"] == [], (width, batch, got)
        cell = f"#runsTableBody tr[data-run='{rerun}'] .cell-cached"
        assert " ".join(table_cells(ui, rerun)["batch_id"].split()) == f"#{later} (re-run)"
        title = ui.page.get_attribute(cell, "title")
        assert title.startswith(f"Result since re-run by the later sweep #{later} later overwrite sweep"), title
        ui.page.select_option("#runsBatchFilter", str(later))
        ui.page.wait_for_function(f"resultsUI.state === 'ready' && resultsUI.filters.batch_id === '{later}'")
        assert " ".join(table_cells(ui, runs[0])["batch_id"].split()) == f"#{first} (cached)"
        why = f"#runsTableBody tr[data-run='{failed}'] td.col-total_pnl button[data-action=why]"
        assert ui.page.locator(why).count() == 1
        assert ui.page.locator(f"#runsTableBody tr[data-run='{failed}'] td.col-actions [data-action=why]").count() == 0
        ui.page.click(why)
        assert "boom" in ui.alert_text()
        for r in runs:
            ui.page.check(f"#runsTableBody input[data-select='{r}']")
        ui.page.click("#compareRunsBtn")
        ui.page.wait_for_function("!!document.querySelector('#infoModalContent .compare-table')")
        fit = ui.page.evaluate("""() => { const t = document.querySelector('#infoModalContent .compare-table');
            return {table: t.scrollWidth, box: t.parentElement.clientWidth,
                    sticky: getComputedStyle(t.querySelector('tbody td')).position}; }""")
        assert fit["table"] <= fit["box"] + 0.5 and fit["sticky"] == "sticky", (width, fit)
        premium = ui.page.evaluate("""[...document.querySelectorAll('#infoModalContent tr[data-param=PREMIUM_MIN] td')]
            .slice(1).map(td => td.innerText)""")
        assert premium == ["$0.50", "$0.75", "$1.00"], premium
        # 0.1 + 2 / 100 is stored as 0.12000000000000001: shown without the float noise.
        delta = ui.page.evaluate("""[...document.querySelectorAll('#infoModalContent tr[data-param=SHORT_PUT_DELTA] td')]
            .slice(1).map(td => td.innerText)""")
        assert delta == ["0.1 \u0394", "0.11 \u0394", "0.12 \u0394"], delta
        strategy = ui.page.inner_text("#infoModalContent .compare-table tbody tr td:nth-child(2)")
        assert longest["name"] in strategy and longest["strategy_id"] in strategy, strategy
        assert not ui.errors, ui.errors
    finally:
        context.close()


def test_queue_settings_and_delete_use_the_form_words(ui, seed):
    sid = seed.sweep(status="completed", sweep_mode="optuna", total=8,
                     request={"search_space": 12, "optuna_params": {"n_trials": 8, "seed": 7, "timeout_s": 60}})
    gid = seed.sweep(status="completed", sweep_mode="genetic", total=6,
                     request={"genetic_params": {"population_size": 3, "generations": 2, "elitism_size": 1}})
    ui.load()
    ui.page.wait_for_selector(f"#sweepList [data-batch='{gid}']")
    text = card(ui, sid)
    assert "Settings: Search space 12 \u00b7 Trials 8 \u00b7 Seed 7 \u00b7 Timeout 60 s" in text, text
    assert "Population 3 \u00b7 Generations 2 \u00b7 Elitism size 1" in card(ui, gid), card(ui, gid)
    for raw in ("n_trials", "timeout_s", "population_size", "elitism_size"):
        assert raw not in text and raw not in card(ui, gid), raw
    title = ui.page.get_attribute(f"#sweepList [data-batch='{sid}'] button[data-action=delete]", "title")
    assert "runs only it uses" in title and "shared with other sweeps are kept" in title, title


# ---------------------------------------------------------------------------
# Round 3 rework 2: focus, the queue refresh race, failure wording, plan
# detection, repeated and refused swept values
# ---------------------------------------------------------------------------


def _focused_action(ui) -> tuple:
    """(batch id, data-action) of the focused sweep-card control, else (None, tag)."""
    return tuple(ui.page.evaluate("""() => { const a = document.activeElement;
        const card = a && a.closest ? a.closest('#sweepList [data-batch]') : null;
        return card ? [Number(card.dataset.batch), a.dataset.action || null] : [null, a ? a.tagName : null]; }"""))


def test_queue_pause_and_resume_keep_the_keyboard_focus(ui, seed):
    """Pause turns into Resume on the card (and back): the focus goes to the button that took its
    place, never to the page body. A plain refresh of the list (every poll and sweep event
    re-renders it) keeps the focus on the same control, the finished list's toggle included."""
    done = seed.sweep(status="completed", name="finished one")
    ui.load()
    real = seed.start_sweep(long_grid(seed.strategy("SHORT_PUT_DELTA", "STOP_LOSS_PCT")))
    rid = real["batch_id"]
    try:
        pause = f"#sweepList [data-batch='{rid}'] button[data-action=pause]"
        ui.page.wait_for_selector(pause, timeout=15000)
        ui.page.focus(pause)
        ui.page.keyboard.press("Enter")
        ui.page.wait_for_selector(f"#sweepList [data-batch='{rid}'] button[data-action=resume]", timeout=10000)
        ui.page.wait_for_function("(id) => { const a = document.activeElement; return !!a && a.dataset.action === 'resume'"
                                  " && a.closest('[data-batch]').dataset.batch === String(id); }", arg=rid, timeout=10000)
        assert seed.get(f"/api/sweeps/{rid}")["status"] == "paused"
        ui.page.evaluate("queueUI.loadSweeps()")  # a refresh of the whole list
        assert _focused_action(ui) == (rid, "resume")
        ui.page.keyboard.press("Enter")
        ui.page.wait_for_selector(pause, timeout=10000)
        ui.page.wait_for_function("(id) => { const a = document.activeElement; return !!a && a.dataset.action === 'pause'"
                                  " && a.closest('[data-batch]').dataset.batch === String(id); }", arg=rid, timeout=10000)
        assert seed.get(f"/api/sweeps/{rid}")["status"] == "running"
        # Another control of another card, and the finished list's toggle, survive a refresh too.
        ui.page.focus(f"#sweepList [data-batch='{done}'] button[data-action=runs]")
        ui.page.evaluate("queueUI.renderSweeps()")
        assert _focused_action(ui) == (done, "runs")
        ui.page.focus("#sweepList details.finished-sweeps > summary")
        ui.page.evaluate("queueUI.renderSweeps()")
        assert ui.page.evaluate("document.activeElement.matches('details.finished-sweeps > summary')")
    finally:
        seed.call("POST", f"/api/sweeps/{rid}/control", {"action": "cancel"})


def test_a_status_event_during_a_load_is_not_lost(ui, seed):
    """A sweep that finishes while the queue is loading (a fully cached sweep finishes within a
    fraction of a second) shows as finished without waiting for the next poll: the status event
    that arrives during a load starts one more load once it settles, instead of sharing the load
    that read the old status. The list answers are held in the page (each request still reaches
    the backend at once), and the poll is pushed out of the way, to order the two events."""
    sid = seed.sweep(status="running", total=4, completed=1, started_ago=5, ended_ago=None, name="finishes mid-load")
    ui.load()
    status = f"#sweepList [data-batch='{sid}'] .status-badge"
    ui.page.wait_for_selector(status)
    assert ui.page.inner_text(status).lower() == "running"
    ui.page.evaluate("""() => { queueUI.setPollInterval(600000); const real = api.listSweeps.bind(api);
        window.__lists = []; window.__answered = 0;
        api.listSweeps = (...a) => { const p = real(...a); p.then(() => { window.__answered += 1; }, () => {});
            return new Promise((resolve, reject) => { window.__lists.push(() => p.then(resolve, reject)); }); }; }""")
    # 1. "running" (say, the launch): a load starts and reads the list while the sweep still runs.
    ui.page.evaluate(f"queueUI.onSweepEvent({{type: 'sweep_status', batch_id: {sid}, status: 'running'}})")
    ui.page.wait_for_function("window.__lists.length === 1 && window.__answered === 1")
    # 2. The sweep finishes and its "completed" event arrives while that answer is still on its way.
    seed.update_sweep(sid, status="completed", completed_count=4, completed_at=iso())
    ui.page.evaluate(f"queueUI.onSweepEvent({{type: 'sweep_status', batch_id: {sid}, status: 'completed'}})")
    ui.page.evaluate("window.__lists[0]()")
    # One more load follows by itself (no poll: it was pushed out to 10 minutes).
    ui.page.wait_for_function("window.__lists.length === 2", timeout=5000)
    ui.page.evaluate("window.__lists.forEach(go => go())")
    ui.page.wait_for_function("(s) => document.querySelector(s).innerText.toLowerCase() === 'completed'", arg=status,
                              timeout=5000)
    assert ui.page.evaluate("window.__lists.length") == 2  # exactly one follow-up for the two events


def test_a_fully_cached_sweep_shows_finished_at_once(ui, seed):
    """Launched through the form, a sweep whose every combination is cached completes within a
    fraction of a second: its card says so within a few seconds (the poll is 15 s while the
    socket is up), and the plan preview follows."""
    ui.load()
    ui.page.wait_for_function("sweepEvents.connected", timeout=10000)
    _ready_sweep(ui)
    _wait_plan(ui, _plan_counts(3, 0))
    _, _, first = launch_and_keep(ui, "fills the cache")
    seed.wait_sweep(first, statuses=("completed",))
    _wait_plan(ui, _plan_counts(0, 3))
    ui.page.fill("#sweepName", "all cached")
    ui.page.click("#startSweepBtn")
    assert ui.alert_title() == "Sweep Created"
    text = ui.alert_text()
    bid = int(re.search(r"Sweep #(\d+) ", text).group(1))
    started = time.time()
    ui.page.wait_for_function(f"/completed/i.test((document.querySelector(\"#sweepList [data-batch='{bid}'] .status-badge\") || {{}}).innerText || '')",
                              timeout=6000)
    assert time.time() - started < 6
    assert seed.get(f"/api/sweeps/{bid}")["status"] == "completed"
    # The last-launch line says what the sweep was at launch, not what it is now.
    last = ui.page.inner_text("#lastSweepPlan")
    assert f"Last launch: Sweep #{bid} \"all cached\" was " in last and " is queued" not in last, last
    # The card's Mode tooltip is the form's option text, without the API name.
    title = ui.page.get_attribute(f"#sweepList [data-batch='{bid}'] .sweep-meta span", "title")
    assert "sweep_mode" not in title and title == ui.page.evaluate(
        "[...document.querySelectorAll('#sweepMode option')].find(o => o.value === 'grid').textContent.trim()"), title


def launch_and_keep(ui, name: str) -> tuple[dict, str, int]:
    """Start the form's sweep and let it run (unlike launch(), which cancels it)."""
    ui.page.fill("#sweepName", name)
    sent = len(ui.posted("/api/sweeps"))
    ui.page.click("#startSweepBtn")
    assert ui.alert_title() == "Sweep Created"
    text = ui.alert_text()
    bid = int(re.search(r"Sweep #(\d+) ", text).group(1))
    return ui.posted("/api/sweeps")[sent], text, bid


def test_failed_run_reasons_use_the_builder_words(ui, seed):
    """The stored reason of a failed run is shown like Validate shows generator messages:
    catalog labels for NAME=value, structure names, no file paths. In the table's Why?, the run
    detail and the queue's Errors list."""
    raw = ("Invalid definition for these parameters (not sent to the platform): PROFIT_TARGET_PCT=150 is "
           "impossible on pcs, a credit structure: the most a credit position can keep is 100% of the credit. "
           "See backend/param_catalog.py.")
    lib = seed.get("/api/strategies")
    strategy = lib[0]
    bid = seed.sweep(status="completed", total=2, completed=1, failed=1)
    rid = seed.run(bid, status="failed", error_message=raw, strategy_id=strategy["strategy_id"])
    seed.run(bid)
    ui.load()
    label = ui.page.evaluate("strategyUI.messageLabel('PROFIT_TARGET_PCT')")
    pcs = ui.page.evaluate("strategyUI.structureLabel('pcs')")

    def check(text: str, where: str):
        assert f"{label} = 150" in text and pcs in text, (where, text)
        assert not re.search(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", text), (where, text)  # no NAME tokens
        assert not re.search(r"\bpcs\b", text) and ".py" not in text and "backend/" not in text, (where, text)

    ui.page.click(f"#runsTableBody button[data-action=why][data-id='{rid}']")
    check(ui.alert_text(), "why")
    check(ui.page.get_attribute(f"#runsTableBody tr[data-run='{rid}'] .run-error", "title"), "table title")
    ui.page.evaluate(f"resultsUI.viewRun({rid})")
    ui.wait_open("runDetailModal")
    check(ui.page.inner_text("#runDetailContent .run-error-detail"), "detail")
    ui.page.keyboard.press("Escape")
    ui.wait_closed("runDetailModal")
    ui.page.click(f"#sweepList [data-batch='{bid}'] button[data-action=errors]")
    ui.wait_open("infoModal")
    check(ui.page.inner_text("#infoModalContent .error-list-msg"), "errors list")
    # The strategy is named like everywhere else: display name and ID.
    who = ui.page.inner_text("#infoModalContent .error-list-strategy")
    assert strategy["name"] in who and strategy["strategy_id"] in who, who


def test_plan_endpoint_is_found_after_a_failed_schema_read(ui, seed):
    """One failed read of the backend's schema (it restarting as the page opens) is not kept for
    the session: the next plan asks again and the backend plan preview works. The page's own fetch
    is wrapped so that the first /openapi.json read fails as a dropped connection would."""
    ui.page.add_init_script("""(() => { const real = window.fetch.bind(window); let failed = false;
        window.__schemaReads = 0;
        window.fetch = (url, opts) => { if (String(url).endsWith('/openapi.json')) { window.__schemaReads += 1;
            if (!failed) { failed = true; return Promise.reject(new TypeError('Failed to fetch')); } }
            return real(url, opts); }; })();""")
    ui.load()
    _ready_sweep(ui)
    _wait_plan(ui, _plan_counts(3, 0))
    assert ui.page.evaluate("window.__schemaReads") >= 2  # read again after the failure
    assert ui.page.evaluate("strategyUI._planEndpoint") is True
    assert ui.posted("/api/sweeps/plan"), "no plan request after the failed schema read"
    # A large sweep waits longer before its (heavy) plan is asked than a small one.
    delays = ui.page.evaluate("[10, 500, 5000].map(n => StrategyUI.planDelay(n))")
    assert delays[0] < delays[1] < delays[2], delays


def test_swept_values_listed_twice_are_counted_once(ui, seed):
    """1500 and 1500.0 are one combination for the backend: the row counts it once, sends it
    once and says why, so the form's estimate and the backend plan agree."""
    ui.load()
    _ready_sweep(ui)
    row = _sweep_row("SHORT_PUT_DELTA")
    ui.page.fill(f"{row} .sweep-values", "0.2, 0.20, 0.22")
    assert ui.page.inner_text(f"{row} .sweep-count").strip() == "\u00d7 2"
    note = ui.page.inner_text(f"{row} .sweep-row-note")
    assert "0.20 repeats a value listed before: counted once" in note, note
    _wait_plan(ui, _plan_counts(2, 0))
    plan = ui.page.inner_text("#sweepPlan")
    assert plan.startswith("2 combinations"), plan
    body = ui.posted("/api/sweeps/plan")[-1]
    assert body["grid_params"]["SHORT_PUT_DELTA"] == {"values": [0.2, 0.22]}, body
    answer = seed.call("POST", "/api/sweeps/plan", body)[1]
    assert answer["total"] == 2 and answer["search_space"] == 2, answer


def test_swept_values_the_strategy_refuses_are_marked_on_the_row(ui, seed):
    """A swept value the builder would refuse for a selected strategy (a credit Profit Target %
    above 100, a VIX minimum at or above the strategy's maximum) is marked on its row with the
    reason, and Start lists it by the row's label (no API name) without sending anything."""
    lib = seed.get("/api/strategies")
    credit = next(s for s in lib if "PROFIT_TARGET_PCT" in s["parameters"]
                  and s["parameters"].get("STRUCTURE") in ("pcs", "ccs"))
    ui.load()
    pick_strategies(ui.page, [credit["id"]])
    row = _sweep_row("PROFIT_TARGET_PCT")
    label = ui.page.evaluate("strategyUI.messageLabel('PROFIT_TARGET_PCT')")
    ui.page.fill(f"{row} .sweep-values", "50, 150, 160")
    error = ui.page.inner_text(f"{row} .sweep-row-error")
    assert error.startswith(f'150, 160 are refused for "{credit["name"]}"'), error
    assert f"{label} 150 is impossible" in error and "credit structure" in error, error
    assert ui.page.evaluate("document.getElementById('sweepPlan').classList.contains('hint-error')")
    ui.page.fill("#sweepName", "refused values")
    ui.page.click("#startSweepBtn")
    assert ui.alert_title() == "Sweep Builder"
    text = ui.alert_text()
    row_label = ui.page.evaluate("strategyUI.paramLabel('PROFIT_TARGET_PCT')")
    assert f"{row_label}: 150, 160 are refused" in text, text
    assert "(PROFIT_TARGET_PCT)" not in text and "PROFIT_TARGET_PCT" not in text, text
    assert ui.posted("/api/sweeps") == []
    ui.page.fill(f"{row} .sweep-values", "50, 80")
    assert ui.page.inner_text(f"{row} .sweep-row-error").strip() == ""
    _wait_plan(ui, "Backend plan: 2 new backtests")
    # VIX: a minimum at or above the strategy's own maximum leaves no level inside the band.
    vix = next(s for s in lib if "VIX_MAX" in s["parameters"] and "VIX_MIN" in s["parameters"]
               and float(s["parameters"]["VIX_MAX"]) <= 30)
    cap = float(vix["parameters"]["VIX_MAX"])
    pick_strategies(ui.page, [vix["id"]])
    vrow = _sweep_row("VIX_MIN")
    ui.page.fill(f"{vrow} .sweep-values", f"{cap - 5:g}, {cap + 5:g}")
    error = ui.page.inner_text(f"{vrow} .sweep-row-error")
    assert error.startswith(f'{cap + 5:g} is refused for "{vix["name"]}"') and "must be below" in error, error
    # The backend agrees: that value is refused by its definition check.
    body = {"name": "probe", "strategy_ids": [vix["id"]], "sweep_mode": "grid", "objectives": OBJECTIVE,
            "grid_params": {"VIX_MIN": {"values": [cap + 5]}}}
    answer = seed.call("POST", "/api/sweeps/plan", body)[1]
    assert sum(r["invalid"] for r in answer["strategies"]) == 1, answer


# ---------------------------------------------------------------------------
# Every sweep reaches the Queue and the Results batch filter
# ---------------------------------------------------------------------------


def test_queue_and_batch_filter_list_every_sweep(ui, seed):
    """GET /api/sweeps has a limit (up to 10,000) but no offset: listSweeps() asks for 200 and
    doubles the limit while an answer comes back full, so the Queue and the Results batch filter
    list every sweep, an old sweep still running beyond the newest 200 included (a live pass
    creates about 90 sweeps; the old fixed 50 hid the rest). The next load starts at the size that
    reached them all; an explicit limit is one request."""
    assert seed.call("GET", "/api/sweeps?limit=10000")[0] == 200
    assert seed.call("GET", "/api/sweeps?limit=10001")[0] == 422
    oldest = seed.sweep(status="running", total=10, completed=2, started_ago=120, ended_ago=None, name="oldest, still running")
    finished = [seed.sweep(status="completed", name=f"finished {i}") for i in range(229)]
    seed.update_sweep(oldest, created_at=iso(-7200))  # the oldest of all (the list is newest first)
    total = 1 + len(finished)
    assert len(seed.get("/api/sweeps?limit=200")) == 200  # one full page leaves the oldest out
    ui.load()
    ui.page.wait_for_function(f"queueUI.sweeps.length === {total}", timeout=30000)
    limits = [q.get("limit") for q in ui.queries("/api/sweeps")]
    assert limits[:2] == ["200", "400"], limits
    # The oldest (an active sweep) has its card with its controls; the newest is there too.
    ui.page.wait_for_selector(f"#sweepList [data-batch='{oldest}']")
    assert "running" in card(ui, oldest).lower() and "cancel" in card_buttons(ui, oldest)
    assert ui.page.locator(f"#sweepList [data-batch='{finished[-1]}']").count() == 1
    stats = ui.page.evaluate("""Object.fromEntries([...document.querySelectorAll('#queueStats .stat-card')]
        .map(c => [c.querySelector('.stat-label').textContent, c.querySelector('.stat-value').textContent]))""")
    assert stats["Total sweeps"] == f"{total:,}" and stats["Completed"] == f"{len(finished):,}", stats
    assert ui.page.get_attribute("#deleteAllSweepsBtn", "title").startswith(f"Delete {len(finished):,} finished sweeps")
    assert ui.page.get_attribute("#cancelBtn", "title").startswith("Cancel 1 ")
    # Results: one batch filter option per sweep, the oldest included.
    options = ui.page.evaluate("[...document.querySelectorAll('#runsBatchFilter option')].map(o => o.value)")
    assert options[0] == "" and len(options) == total + 1 and str(oldest) in options, len(options)
    ui.page.select_option("#runsBatchFilter", str(oldest))
    ui.wait_results_idle()
    assert ui.page.evaluate("resultsUI.filters.batch_id") == str(oldest)
    # The next load asks for the size that reached every sweep at once.
    seen = len(ui.queries("/api/sweeps"))
    ui.page.evaluate("queueUI.loadSweeps()")  # resolves once that load settled
    nxt = [q.get("limit") for q in ui.queries("/api/sweeps")][seen:]
    assert nxt and nxt[0] == "400", nxt
    # An explicit limit is one request of that size.
    seen = len(ui.queries("/api/sweeps"))
    assert ui.page.evaluate("api.listSweeps(5).then(r => r.length)") == 5
    assert [q.get("limit") for q in ui.queries("/api/sweeps")][seen:] == ["5"]


# ---------------------------------------------------------------------------
# Backtest window: the platform sessions a result covers (it grows by one
# session each trading day, and the sweep cache does not look at it)
# ---------------------------------------------------------------------------

_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
DOT = "\u00b7"
NDASH = "\u2013"


def _day(iso_date: str, year: bool = True) -> str:
    """'2026-12-22' as the page writes it ("Dec 22, 2026")."""
    y, m, d = (int(x) for x in iso_date[:10].split("-"))
    return f"{_MONTHS[m - 1]} {d}" + (f", {y}" if year else "")


def _words(text: str) -> str:
    return " ".join(text.split())


def _window_marks(ui) -> dict:
    return {int(k): v for k, v in ui.page.evaluate("Object.fromEntries([...document.querySelectorAll('#runsTableBody tr[data-run]')]"
                            ".map(tr => [tr.dataset.run, tr.dataset.window || '']))").items()}


def _only_strategy(ui, strategy_id: str):
    """Results filtered to one strategy (the menu lists the strategies in view, so via All first)."""
    for value in ("", strategy_id):
        ui.page.select_option("#runsStrategyFilter", value)
        ui.page.wait_for_function("(v) => resultsUI.state === 'ready' && resultsUI.filters.strategy_id === v", arg=value)


def _seed_windows(seed):
    """A sweep whose runs cover different windows: the newest, one ending earlier, none recorded, failed."""
    b = seed.sweep(name="window sweep", total=4)
    runs = {
        "newest": seed.run(b, strategy_id="w_newest", window=window()),
        "older": seed.run(b, strategy_id="w_older", window=window(to="2026-12-18", sessions=1047)),
        "unknown": seed.run(b, strategy_id="w_unknown"),
        "failed": seed.run(b, strategy_id="w_failed", status="failed", error_message="boom"),
    }
    for r in runs.values():
        seed.link(b, r)
    return b, runs


def test_results_name_the_backtest_window_and_mark_runs_that_end_earlier(ui, seed):
    """One line above the chart says the window of the runs in view (range, sessions, slippage) and
    how many end earlier; those rows carry a short mark under their status (no extra column)."""
    _, runs = _seed_windows(seed)
    ui.load()
    ui.page.wait_for_function("!document.getElementById('resultsWindow').hidden")
    text = _words(ui.page.inner_text("#resultsWindow"))
    assert text.startswith(f"Backtest window: Jun 16, 2022 {NDASH} Dec 22, 2026 {DOT} 1,049 sessions {DOT} "
                           "slippage $0.05"), text
    assert ("Windows differ: 1 run ends before Dec 22, 2026 (on Dec 18, 2026); it is marked in the table."
            in text), text
    assert "1 run has no recorded window." in text, text
    assert _window_marks(ui) == {runs["newest"]: "", runs["older"]: "older", runs["unknown"]: "unknown",
                                 runs["failed"]: ""}
    assert "ends Dec 18" in table_cells(ui, runs["older"])["status"]
    assert "no window" in table_cells(ui, runs["unknown"])["status"]
    assert "ends" not in table_cells(ui, runs["newest"])["status"]
    note = f"#runsTableBody tr[data-run='{runs['older']}'] .window-note"
    title = ui.page.get_attribute(note, "title")
    assert "Dec 18, 2026" in title and "Dec 22, 2026" in title and "Overwrite existing runs" in title, title
    # The status badge is still the cell's first element, with its plain status.
    badge = ui.page.evaluate(f"""(() => {{ const td = document.querySelector("#runsTableBody tr[data-run='{runs['older']}'] td.col-status");
        return [td.firstElementChild.className, td.querySelector('.status-badge').textContent.trim()]; }})()""")
    assert badge == ["status-badge status-completed", "completed"], badge
    # Only the runs in view count: the older run alone ends before the newest window seen.
    _only_strategy(ui, "w_older")
    text = _words(ui.page.inner_text("#resultsWindow"))
    assert text.startswith(f"Backtest window: Jun 16, 2022 {NDASH} Dec 18, 2026 {DOT} 1,047 sessions"), text
    assert (f"This run ends before the newest window seen (Jun 16, 2022 {NDASH} Dec 22, 2026 {DOT} 1,049 sessions): "
            "it covers fewer sessions.") in text, text
    assert _window_marks(ui) == {runs["older"]: "older"}
    _only_strategy(ui, "w_newest")
    assert ui.page.locator("#resultsWindow .window-warn").count() == 0
    _only_strategy(ui, "w_unknown")
    assert "Backtest window: not recorded for this run" in _words(ui.page.inner_text("#resultsWindow"))
    _only_strategy(ui, "w_failed")
    assert ui.page.is_hidden("#resultsWindow")  # no completed run in view: nothing to say


def test_results_window_line_follows_new_runs_and_mixed_sources(ui, seed):
    """A run stored with a newer window (a later day) makes every earlier run "end earlier"; a view
    mixing live and mock runs has one line per source."""
    b = seed.sweep(name="day one", total=2)
    first = seed.run(b, strategy_id="w_day1", window=window(to="2026-12-21", sessions=1048))
    seed.link(b, first)
    ui.load()
    ui.page.wait_for_function("!document.getElementById('resultsWindow').hidden")
    assert ui.page.locator("#resultsWindow .window-warn").count() == 0
    later = seed.run(None, strategy_id="w_day2", window=window())
    live = seed.run(None, strategy_id="w_live", data_source="live", window=window(slippage="0.10"))
    ui.page.click("#refreshRunsBtn")
    ui.page.wait_for_function(f"!!document.querySelector(\"#runsTableBody tr[data-run='{live}']\")")
    ui.page.wait_for_function("document.querySelectorAll('#resultsWindow .window-line').length === 2")
    lines = ui.page.evaluate("[...document.querySelectorAll('#resultsWindow .window-line')]"
                             ".map(l => [l.dataset.source, l.innerText.replace(/\\s+/g, ' ').trim()])")
    assert [src for src, _ in lines] == ["live", "mock"], lines
    assert lines[0][1].startswith(f"Backtest window (live): Jun 16, 2022 {NDASH} Dec 22, 2026 {DOT} 1,049 sessions "
                                  f"{DOT} slippage $0.10"), lines
    assert "Windows differ: 1 run ends before Dec 22, 2026 (on Dec 21, 2026)" in lines[1][1], lines
    assert _window_marks(ui) == {first: "older", later: "", live: ""}


def test_run_detail_and_compare_show_the_window_and_slippage(ui, seed):
    """The run detail opens with its backtest window and slippage (outside the metrics list) and says
    when it ends before the newest window; compare lists both and marks the earlier window."""
    _, runs = _seed_windows(seed)
    ui.load()
    ui.page.click(f"#runsTableBody button[data-action=view][data-id='{runs['older']}']")
    ui.wait_open("runDetailModal")
    rows = ui.page.evaluate("""Object.fromEntries([...document.querySelectorAll('#runDetailContent .run-window-row')]
        .map(r => [r.dataset.row, [r.querySelector('dt').innerText, r.querySelector('dd').innerText,
                                   r.querySelector('dd').className]]))""")
    assert rows == {
        "window": ["Backtest window", f"Jun 16, 2022 {NDASH} Dec 18, 2026 {DOT} 1,047 sessions {DOT} all trading sessions", ""],
        "slippage": ["Slippage", "$0.05", ""],
    }, rows
    note = ui.page.inner_text("#runDetailContent .run-window-note")
    assert note.startswith(f"Ends before the newest window seen (Jun 16, 2022 {NDASH} Dec 22, 2026 {DOT} 1,049 sessions)"), note
    # Not one of the metric rows (their list is the metrics contract).
    assert "Backtest window" not in detail_metrics(ui) and "Slippage" not in detail_metrics(ui)
    order = ui.page.evaluate("[...document.querySelector('#runDetailContent .run-detail').children].map(c => c.className)")
    assert order.index("run-window") == order.index("run-detail-head") + 1, order
    ui.page.keyboard.press("Escape")
    ui.wait_closed("runDetailModal")
    ui.page.click(f"#runsTableBody button[data-action=view][data-id='{runs['unknown']}']")
    ui.wait_open("runDetailModal")
    dd = ui.page.locator("#runDetailContent .run-window-row[data-row=window] dd")
    assert dd.inner_text() == DASH and "metric-missing" in dd.get_attribute("class")
    assert "No backtest window is recorded" in dd.get_attribute("title")
    assert ui.page.locator("#runDetailContent .run-window-note").count() == 0
    ui.page.keyboard.press("Escape")
    ui.wait_closed("runDetailModal")
    for r in (runs["newest"], runs["older"]):
        ui.page.check(f"#runsTableBody input[data-select='{r}']")
    ui.page.click("#compareRunsBtn")
    ui.page.wait_for_function("!!document.querySelector('#infoModalContent .compare-table')")
    table = ui.page.evaluate("""Object.fromEntries([...document.querySelectorAll('#infoModalContent .compare-table tbody tr')]
        .map(tr => [tr.cells[0].innerText, [...tr.cells].slice(1).map(td => td.innerText)]))""")
    columns = ui.page.evaluate("[...document.querySelectorAll('#infoModalContent .compare-table thead th')].map(th => th.innerText)")
    newest_first = str(runs["newest"]) in columns[1]
    windows = table["Backtest window"] if newest_first else table["Backtest window"][::-1]
    assert windows == [f"Jun 16, 2022 {NDASH} Dec 22, 2026 {DOT} 1,049 sessions",
                       f"Jun 16, 2022 {NDASH} Dec 18, 2026 {DOT} 1,047 sessions"], (columns, table["Backtest window"])
    assert table["Slippage"] == ["$0.05", "$0.05"]
    older = ui.page.evaluate("[...document.querySelectorAll('#infoModalContent .compare-window')].map(c => c.classList.contains('is-older'))")
    assert older == ([False, True] if newest_first else [True, False]), older
    labels = list(table)
    assert labels.index("Backtest window") == labels.index("Source") + 1 and labels.index("Slippage") == labels.index("Source") + 2


def test_queue_card_and_sweep_builder_say_the_backtest_window(ui, seed):
    """The queue card names its runs' window (and that some end earlier); the Sweep Builder says that
    backtests cover the platform's full history, with the newest window seen."""
    ui.load()
    note = _words(ui.page.inner_text("#sweepWindowNote"))
    assert note == ("Backtests run over the platform's full history (all trading sessions), which grows by one "
                    "session each trading day. No completed backtest has reported its window yet."), note
    b, runs = _seed_windows(seed)
    same = seed.sweep(name="one window", total=1)
    seed.link(same, seed.run(same, strategy_id="w_same", window=window()))
    ui.page.evaluate("resultsUI.loadRuns()")  # stored runs changed (as after a sweep): asked again
    ui.page.wait_for_function("document.getElementById('sweepWindowNote').innerText.includes('Newest window seen')")
    note = _words(ui.page.inner_text("#sweepWindowNote"))
    assert note == ("Backtests run over the platform's full history (all trading sessions), which grows by one "
                    f"session each trading day. Newest window seen: Jun 16, 2022 {NDASH} Dec 22, 2026 {DOT} 1,049 "
                    f"sessions {DOT} slippage $0.05. 1 stored run ends earlier (fewer sessions)."), note
    ui.page.evaluate("queueUI.loadSweeps()")
    ui.page.wait_for_function(f"!!document.querySelector(\"#sweepList [data-batch='{b}'] .sweep-window\")")
    line = ui.page.locator(f"#sweepList [data-batch='{b}'] .sweep-window")
    assert _words(line.inner_text()) == (f"Window: Jun 16, 2022 {NDASH} Dec 22, 2026 {DOT} some runs end earlier "
                                         "(the earliest on Dec 18, 2026); 1 run without a recorded window"), line.inner_text()
    assert "is-stale" in line.get_attribute("class")
    plain = ui.page.locator(f"#sweepList [data-batch='{same}'] .sweep-window")
    assert _words(plain.inner_text()) == f"Window: Jun 16, 2022 {NDASH} Dec 22, 2026" and "is-stale" not in plain.get_attribute("class")
    # The settings line is still the card's first .sweep-meta (its "Concurrency:" is read there).
    meta = ui.page.inner_text(f"#sweepList [data-batch='{b}'] .sweep-meta")
    assert "Concurrency:" in meta and "Window:" not in meta, meta
    order = ui.page.evaluate(f"""[...document.querySelector("#sweepList [data-batch='{b}']").children]
        .map(c => c.className.split(' ')[0])""")
    assert order.index("sweep-window") == order.index("sweep-meta") + 1, order


def test_plan_warns_when_cached_runs_end_before_the_newest_window(ui, seed):
    """Cached results from an earlier day cover fewer sessions than a new backtest would: the plan box
    and the launch dialog say how many, until when, and that Overwrite re-runs them."""
    made = _copy_strategy(seed, "r4_stale_cache", "Stale cache", "SHORT_PUT_DELTA", "STOP_LOSS_PCT")
    try:
        ui.load()
        pick_strategies(ui.page, [made["id"]])
        ui.page.fill("#sweepRanges .sweep-range-row[data-param=SHORT_PUT_DELTA] .sweep-values", "0.2, 0.22")
        _wait_plan(ui, _plan_counts(2, 0))
        body = ui.posted("/api/sweeps/plan")[-1]
        done = seed.start_sweep(dict(body, name="cached earlier"))
        seed.wait_sweep(done["batch_id"], statuses=("completed",))
        _wait_plan(ui, _plan_counts(0, 2))
        assert "Older backtest window" not in ui.page.inner_text("#sweepPlan")
        # A later day: a run of another strategy reports a newer window.
        seed.run(None, strategy_id="w_today", window=window())
        answer = seed.call("POST", "/api/sweeps/plan", body)[1]
        stale = answer["stale_cache"]
        assert stale and stale["runs"] == 2 and stale["latest_window_to"] == "2026-12-22", answer
        ui.page.evaluate("resultsUI.loadRuns()")
        # The cache changed for the form (as after an import): the plan is asked again.
        ui.page.evaluate("document.dispatchEvent(new CustomEvent('cache:changed', {detail: {reason: 'test'}}))")
        expected = (f"Older backtest window: 2 cached runs end on {_day(stale['window_to_min'])}, before the newest "
                    f"window (Dec 22, 2026), so their metrics leave out the later sessions. Tick \"Overwrite "
                    "existing runs\" to re-run them over the full history.")
        _wait_plan(ui, expected)
        plan = ui.page.inner_text("#sweepPlan")
        assert "before the newest platform window ending" not in plan, plan  # said once, in the form's words
        assert plan.count("Older backtest window") == 1
        assert "hint-warn" in ui.page.get_attribute("#sweepPlan", "class")
        ui.page.check("#overwriteExisting")
        ui.page.wait_for_function("!document.getElementById('sweepPlan').innerText.includes('Older backtest window')"
                                  " && document.getElementById('sweepPlan').innerText.includes('Backend plan')",
                                  timeout=30000)
        ui.page.uncheck("#overwriteExisting")
        _wait_plan(ui, expected)
        ui.page.fill("#sweepName", "reuses stale runs")
        ui.page.click("#startSweepBtn")
        text = ui.alert_text()
        assert expected in text, text
        last = ui.page.inner_text("#lastSweepPlan")
        assert expected in last, last
        batch = max(s["id"] for s in seed.get("/api/sweeps"))
        ui.page.wait_for_function(f"!!document.querySelector(\"#sweepList [data-batch='{batch}']\")")
    finally:
        seed.call("DELETE", f"/api/strategies/{made['id']}")


def test_stale_cache_words_cover_bounds_and_unrecorded_windows(ui):
    """The adaptive modes only know an upper bound; runs without a window may end earlier too."""
    ui.load()
    words = ui.page.evaluate("""[
        StrategyUI.staleCacheText({runs: 1, exact: true, window_to_min: '2026-12-18', window_to_max: '2026-12-18',
                                   latest_window_to: '2026-12-22', unknown_window_runs: 0}),
        StrategyUI.staleCacheText({runs: 3, exact: false, window_to_min: '2026-11-02', window_to_max: '2026-12-18',
                                   latest_window_to: '2026-12-22', unknown_window_runs: 2}),
        StrategyUI.staleCacheText({runs: 0, exact: true, latest_window_to: '2026-12-22', unknown_window_runs: 0}),
        StrategyUI.planWarning("2 cached runs end on 2026-12-18, before the newest platform window ending 2026-12-22; tick Overwrite to re-run them."),
    ]""")
    assert words[0] == ("Older backtest window: 1 cached run ends on Dec 18, 2026, before the newest window "
                        "(Dec 22, 2026), so its metrics leave out the later sessions. Tick \"Overwrite existing runs\" "
                        "to re-run it over the full history."), words[0]
    assert words[1].startswith("Older backtest window: Up to 3 cached runs this sweep may reuse end between Nov 2, 2026 "
                               "and Dec 18, 2026, before the newest window (Dec 22, 2026)"), words[1]
    assert "up to 2 cached runs this sweep may reuse have no recorded backtest window and may end before Dec 22, 2026." \
        in words[1], words[1]
    assert words[2] is None
    assert words[3] == ("2 cached runs end on Dec 18, 2026, before the newest backtest window ending Dec 22, 2026; "
                        "tick \"Overwrite existing runs\" to re-run them."), words[3]


# ---------------------------------------------------------------------------
# The queue is its own scroll region (about three cards and a peek of the fourth)
# ---------------------------------------------------------------------------

_LIST_GEOMETRY = """() => { const l = document.getElementById('sweepList'); const lr = l.getBoundingClientRect();
    const cards = [...l.querySelectorAll('article.sweep-card')].filter(c => c.checkVisibility()).map(c => {
        const r = c.getBoundingClientRect(); return {id: +c.dataset.batch, top: r.top - lr.top, bottom: r.bottom - lr.top}; });
    return {client: l.clientHeight, scroll: l.scrollHeight, top: l.scrollTop, overflow: getComputedStyle(l).overflowY,
            scrollable: l.classList.contains('is-scrollable'), max: l.style.getPropertyValue('--queue-max-height'),
            page: window.scrollY, cards}; }"""


def _list(ui) -> dict:
    return ui.page.evaluate(_LIST_GEOMETRY)


def _in_view(geo: dict, batch: int) -> bool:
    card = next(c for c in geo["cards"] if c["id"] == batch)
    return card["top"] >= -0.5 and card["bottom"] <= geo["client"] + 0.5


def _seed_queue(seed, n: int = 8) -> list[int]:
    """``n`` finished sweeps, newest last (the queue lists the newest first)."""
    return [seed.sweep(name=f"finished sweep {i}", status="completed", total=2, ended_ago=500 - i) for i in range(n)]


def _wait_fitted(ui):
    ui.page.wait_for_function("document.getElementById('sweepList').classList.contains('is-scrollable')", timeout=15000)
    ui.page.wait_for_timeout(100)  # the fit runs after the layout pass


def test_queue_scrolls_in_its_own_region_with_three_cards_and_a_peek(ui, seed):
    ids = _seed_queue(seed)
    ui.load()
    _wait_fitted(ui)
    geo = _list(ui)
    assert geo["overflow"] == "auto" and geo["scroll"] > geo["client"], geo
    cards = geo["cards"]
    assert len(cards) == len(ids)
    # The first three in full, the fourth peeks in, the fifth is below the fold.
    assert all(c["bottom"] <= geo["client"] + 0.5 for c in cards[:3]), geo
    assert cards[3]["top"] < geo["client"] - 30 and cards[3]["bottom"] > geo["client"], geo
    assert cards[4]["top"] >= geo["client"], geo
    assert ui.page.get_attribute("#sweepList", "role") == "region" and ui.page.get_attribute("#sweepList", "aria-label") == "Sweeps"
    assert ui.page.get_attribute("#sweepList", "aria-live") is None
    assert ui.page.get_attribute("#queueAnnounce", "role") == "status"
    # Scrolling the list never scrolls the page.
    page_y = ui.page.evaluate("window.scrollY")
    ui.page.evaluate("document.getElementById('sweepList').scrollTop = 260")
    assert ui.page.evaluate("window.scrollY") == page_y
    # A refresh (every poll re-renders the list) keeps the place, even with a new sweep on top.
    first = next(c for c in _list(ui)["cards"] if c["bottom"] > 1)
    seed.sweep(name="newer finished sweep", status="completed", total=2, ended_ago=10)
    ui.page.evaluate("queueUI.loadSweeps()")
    ui.page.wait_for_function("document.querySelectorAll('#sweepList article.sweep-card').length === 9")
    ui.page.evaluate("queueUI.renderSweeps()")
    after = next(c for c in _list(ui)["cards"] if c["id"] == first["id"])
    assert abs(after["top"] - first["top"]) <= 1, (first, after)
    # At the top, the list stays at the top (new sweeps show).
    ui.page.evaluate("document.getElementById('sweepList').scrollTop = 0")
    ui.page.evaluate("queueUI.renderSweeps()")
    assert _list(ui)["top"] == 0
    # Folding the finished list keeps it folded across refreshes; the list is then not capped.
    ui.page.click("#sweepList details.finished-sweeps > summary")
    ui.page.wait_for_function("!document.getElementById('sweepList').classList.contains('is-scrollable')")
    ui.page.evaluate("queueUI.loadSweeps()")
    ui.page.evaluate("queueUI.renderSweeps()")
    assert not ui.page.evaluate("document.querySelector('#sweepList details.finished-sweeps').open")
    assert _list(ui)["max"] == "none"
    # Navigating to a folded card opens the list and scrolls the card into view inside it.
    oldest = ids[0]
    assert ui.page.evaluate(f"queueUI.revealCard({oldest}, {{highlight: true}})") is True
    ui.page.wait_for_function("document.getElementById('sweepList').classList.contains('is-scrollable')")
    ui.page.wait_for_timeout(100)
    ui.page.evaluate(f"queueUI.revealCard({oldest})")
    geo = _list(ui)
    assert _in_view(geo, oldest) and geo["top"] > 0, geo
    assert ui.page.evaluate("document.querySelector('#sweepList details.finished-sweeps').open")
    assert "is-revealed" in ui.page.get_attribute(f"#sweepList [data-batch='{oldest}']", "class")
    ui.page.wait_for_function(f"!document.querySelector(\"#sweepList [data-batch='{oldest}']\").classList.contains('is-revealed')",
                              timeout=5000)


def test_queue_view_runs_and_keyboard_focus_bring_the_card_into_view(ui, seed):
    ids = _seed_queue(seed, 7)
    ui.load()
    _wait_fitted(ui)
    # The fourth card peeks in: "View runs" on it shows the card in full inside the list.
    fourth = _list(ui)["cards"][3]["id"]
    ui.page.click(f"#sweepList [data-batch='{fourth}'] button[data-action=runs]")
    ui.page.wait_for_function(f"resultsUI.filters.batch_id === '{fourth}'")
    assert _in_view(_list(ui), fourth), _list(ui)
    # Tabbing from one card into the next scrolls the whole next card into view, not just its button.
    ui.page.evaluate("document.getElementById('sweepList').scrollTop = 0")
    ui.page.wait_for_timeout(50)
    cards = _list(ui)["cards"]
    third, nxt = cards[2]["id"], cards[3]["id"]
    last_button = f"#sweepList [data-batch='{third}'] button[data-action]:last-of-type"
    ui.page.focus(last_button)
    ui.page.keyboard.press("Tab")
    focused = ui.page.evaluate("document.activeElement.closest('article.sweep-card').dataset.batch")
    assert int(focused) == nxt
    ui.page.wait_for_timeout(50)
    assert _in_view(_list(ui), nxt), _list(ui)
    # The focus survives a refresh without moving the list.
    top = _list(ui)["top"]
    ui.page.evaluate("queueUI.renderSweeps()")
    assert ui.page.evaluate("document.activeElement.closest('article.sweep-card').dataset.batch") == str(nxt)
    assert abs(_list(ui)["top"] - top) <= 1
    assert ids  # (seeded)


def test_queue_announces_finished_sweeps_politely(ui, seed):
    """The list is not a live region (each poll re-renders it); a status line says what changed."""
    strategy = seed.strategy("SHORT_PUT_DELTA")
    ui.load()
    res = seed.start_sweep({"name": "announced", "strategy_ids": [strategy["id"]], "sweep_mode": "grid",
                            "objectives": OBJECTIVE, "grid_params": {"SHORT_PUT_DELTA": {"values": [0.2, 0.25]}}})
    ui.page.wait_for_function(
        "(id) => document.getElementById('queueAnnounce').textContent.includes(`Sweep #${id} \"announced\" completed`)",
        arg=res["batch_id"], timeout=30000)
    text = ui.page.inner_text("#queueAnnounce")
    assert f'Sweep #{res["batch_id"]} "announced" completed: 2 of 2 processed.' in text, text


@pytest.mark.parametrize("width,height", [(1920, 1080), (1366, 768)])
def test_window_lines_and_queue_region_fit_and_screenshots(server, browser, plotly, seed, width, height, tmp_path):
    """At both common widths the window marks keep the runs table inside its box (no column added, the
    Actions column covers nothing), the window line and the queue card lines do not overflow, and the
    queue region shows three cards and a peek. Screenshots go to $UI_SHOTS_DIR when it is set."""
    import os

    shots = Path(os.environ["UI_SHOTS_DIR"]) if os.environ.get("UI_SHOTS_DIR") else tmp_path
    shots.mkdir(parents=True, exist_ok=True)
    size = f"{width}x{height}"
    lib = seed.get("/api/strategies")
    longest = max(lib, key=lambda s: len(s["name"]))
    _seed_queue(seed, 6)
    b, runs = _seed_windows(seed)
    for i in range(3):
        r = seed.run(b, strategy_id=longest["strategy_id"], total_pnl=-12498.24 - i, trade_count=12345,
                     stats_basis="session", window=window(to=["2026-12-18", "2025-12-31", "2026-12-22"][i],
                                                          sessions=1047 - i * 200))
        seed.link(b, r)
    context, ui = make_ui(browser, server, plotly, width=width, height=height)
    try:
        ui.load()
        ui.page.wait_for_function("!document.getElementById('resultsWindow').hidden")
        fit = ui.page.evaluate("""() => { const t = document.querySelector('#runsTableBody').closest('table');
            const c = t.parentElement; const covered = []; const notes = [];
            document.querySelectorAll('#runsTableBody tr[data-run]').forEach((tr) => {
                const a = tr.querySelector('td.col-actions').getBoundingClientRect();
                tr.querySelectorAll('td:not(.col-actions)').forEach((td) => {
                    if (td.getBoundingClientRect().right > a.left + 0.5) covered.push(`${tr.dataset.run} ${td.className}`); });
                const n = tr.querySelector('.window-note'); const td = tr.querySelector('td.col-status');
                if (n && n.getBoundingClientRect().right > td.getBoundingClientRect().right + 0.5) notes.push(tr.dataset.run); });
            const w = document.getElementById('resultsWindow');
            return {table: t.scrollWidth, box: c.clientWidth, covered, notes, line: [w.scrollWidth, w.clientWidth],
                    columns: t.querySelectorAll('thead th').length}; }""")
        assert fit["table"] <= fit["box"] + 0.5 and not fit["covered"] and not fit["notes"], (size, fit)
        assert fit["line"][0] <= fit["line"][1] + 0.5, (size, fit)
        ui.page.locator("#resultsPanel").screenshot(path=str(shots / f"results_window_{size}.png"))
        ui.page.locator("#queuePanel").scroll_into_view_if_needed()
        _wait_fitted(ui)
        geo = _list(ui)
        assert all(c["bottom"] <= geo["client"] + 0.5 for c in geo["cards"][:3]), (size, geo)
        assert geo["cards"][3]["top"] < geo["client"] < geo["cards"][3]["bottom"], (size, geo)
        overflow = ui.page.evaluate("""[...document.querySelectorAll('#sweepList .sweep-window, #sweepList .sweep-meta')]
            .filter(p => p.checkVisibility() && p.scrollWidth > p.clientWidth + 0.5).map(p => p.innerText)""")
        assert not overflow, (size, overflow)
        ui.page.locator("#queuePanel").screenshot(path=str(shots / f"queue_region_{size}.png"))
        ui.page.evaluate("document.getElementById('sweepList').scrollTop = 220")
        ui.page.locator("#queuePanel").screenshot(path=str(shots / f"queue_region_scrolled_{size}.png"))
        ui.page.locator("#sweepPanel").screenshot(path=str(shots / f"sweep_builder_note_{size}.png"))
        ui.page.click(f"#runsTableBody button[data-action=view][data-id='{runs['older']}']")
        ui.wait_open("runDetailModal")
        ui.page.wait_for_timeout(300)
        ui.page.screenshot(path=str(shots / f"run_detail_window_{size}.png"))
        ui.page.keyboard.press("Escape")
        ui.wait_closed("runDetailModal")
        for r in (runs["newest"], runs["older"], runs["unknown"]):
            ui.page.check(f"#runsTableBody input[data-select='{r}']")
        ui.page.click("#compareRunsBtn")
        ui.page.wait_for_function("!!document.querySelector('#infoModalContent .compare-table')")
        cmp = ui.page.evaluate("""() => { const t = document.querySelector('#infoModalContent .compare-table');
            return [t.scrollWidth, t.parentElement.clientWidth]; }""")
        assert cmp[0] <= cmp[1] + 0.5, (size, cmp)
        ui.page.wait_for_timeout(300)
        ui.page.screenshot(path=str(shots / f"compare_window_{size}.png"))
        assert not ui.errors, ui.errors
    finally:
        context.close()


@pytest.mark.parametrize("width,height", [(1920, 1080), (1366, 768)])
def test_stale_plan_and_rsi_builder_screenshots(server, browser, plotly, seed, width, height, tmp_path):
    """The plan box with its stale-cache line, and the builder's daily RSI rows with their messages, fit
    at both widths (no clipped text). Screenshots go to $UI_SHOTS_DIR when it is set."""
    import os

    shots = Path(os.environ["UI_SHOTS_DIR"]) if os.environ.get("UI_SHOTS_DIR") else tmp_path
    shots.mkdir(parents=True, exist_ok=True)
    size = f"{width}x{height}"
    made = _copy_strategy(seed, f"r4_stale_shot_{width}", "Stale cache screenshot", "SHORT_PUT_DELTA", "STOP_LOSS_PCT")
    context, ui = make_ui(browser, server, plotly, width=width, height=height)
    try:
        ui.load()
        pick_strategies(ui.page, [made["id"]])
        ui.page.fill("#sweepRanges .sweep-range-row[data-param=SHORT_PUT_DELTA] .sweep-values", "0.2, 0.22")
        _wait_plan(ui, _plan_counts(2, 0))
        body = ui.posted("/api/sweeps/plan")[-1]
        done = seed.start_sweep(dict(body, name="cached earlier"))
        seed.wait_sweep(done["batch_id"], statuses=("completed",))
        seed.run(None, strategy_id="w_today", window=window())
        ui.page.evaluate("resultsUI.loadRuns()")
        ui.page.evaluate("document.dispatchEvent(new CustomEvent('cache:changed', {detail: {reason: 'test'}}))")
        _wait_plan(ui, "Older backtest window: 2 cached runs end on")
        clipped = ui.page.evaluate("""['sweepPlan', 'sweepWindowNote'].map(id => document.getElementById(id))
            .filter(e => e.scrollWidth > e.clientWidth + 0.5).map(e => e.id)""")
        assert not clipped, (size, clipped)
        ui.page.locator("#sweepPlan").scroll_into_view_if_needed()
        ui.page.locator("#sweepPanel").screenshot(path=str(shots / f"sweep_builder_stale_plan_{size}.png"))
        ui.page.evaluate("strategyUI.openBuilder(null)")
        ui.page.select_option("#sbSignalType", "trend")
        ui.page.select_option("#sbStructure", "pcs")
        ui.page.select_option("#paramEditor .param-row[data-param=EMA_ENABLED] .param-value", "false")
        for name in ("DAILY_RSI_PERIOD", "DAILY_RSI_LEVEL"):
            ui.page.locator(f".param-add-select:has(option[value='{name}'])").select_option(name)
        for name, value in (("DAILY_RSI_PERIOD", "14"), ("DAILY_RSI_LEVEL", "100")):
            control = f"#paramEditor .param-row[data-param={name}] .param-value"
            ui.page.fill(control, value)
            ui.page.dispatch_event(control, "change")
        ui.page.locator("#paramEditor .param-row[data-param=DAILY_RSI_PERIOD]").scroll_into_view_if_needed()
        ui.page.wait_for_timeout(200)
        ui.page.screenshot(path=str(shots / f"builder_rsi_rows_{size}.png"))
        ui.page.locator(".param-add-select:has(option[value='DAILY_RSI_MODE'])").select_option("DAILY_RSI_MODE")
        ui.page.select_option("#paramEditor .param-row[data-param=DAILY_RSI_MODE] .param-value", "BELOW")
        ui.page.fill("#paramEditor .param-row[data-param=DAILY_RSI_LEVEL] .param-value", "35")
        ui.page.dispatch_event("#paramEditor .param-row[data-param=DAILY_RSI_LEVEL] .param-value", "change")
        ui.page.wait_for_timeout(200)
        assert ui.page.inner_text("#builderGateHint").strip() == ""
        ui.page.screenshot(path=str(shots / f"builder_rsi_gate_{size}.png"))
        assert not ui.errors, ui.errors
    finally:
        context.close()
        seed.call("DELETE", f"/api/strategies/{made['id']}")
