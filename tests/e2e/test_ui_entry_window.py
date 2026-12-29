"""Playwright E2E test for Entry Window + Scan Interval UI flow."""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ui_harness import http, mock_server  # noqa: E402


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_entry_window_toggle_sweep_rows_and_bounds(tmp_path: Path):
    with mock_server(tmp_path, _free_port()) as server:
        base_url = server["base"]
        # Seed one strategy so Sweep Builder lists its sweepable rows
        http("POST", f"{base_url}/api/strategies", {
            "strategy_id": "win_e2e_pcs",
            "name": "Window E2E PCS",
            "signal_type": "time",
            "parameters": {
                "STRUCTURE": "pcs",
                "SHORT_PUT_DELTA": 0.2,
                "SPREAD_WIDTH": 15,
                "STOP_LOSS_PCT": 300,
                "ENTRY_TIME_START": "09:45",
                "ENTRY_TIME_END": "15:59",
            },
        })

        console_errors: list[str] = []
        with sync_api.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

                page.goto(base_url, wait_until="domcontentloaded")
                sync_api.expect(page.locator("#strategyPanel")).to_be_visible()
                page.wait_for_function("document.getElementById('sbSignalType').options.length > 1 && strategyUI.strategies.length === 1")

                # Results filters expose entry_mode (no scan interval clutter)
                sync_api.expect(page.locator("#runsEntryModeFilter")).to_be_visible()
                sync_api.expect(page.locator("#runsScanIntervalFilter")).to_have_count(0)

                # Select the seeded strategy in Sweep Builder via UI state
                page.evaluate("strategyUI.selectedIds.add(strategyUI.strategies[0].id); strategyUI.renderSelectionList(); strategyUI.refreshSweepRanges();")

                # Earliest Entry Window Time + Entry Window Duration appear under Entry Timing;
                # Entry Scan Interval is omitted (always 1-min scan).
                start_row = page.locator(".sweep-range-row[data-param='ENTRY_TIME_START']")
                dur_row = page.locator(".sweep-range-row[data-param='ENTRY_WINDOW_MINUTES']")
                step_row = page.locator(".sweep-range-row[data-param='SCAN_INTERVAL_MINUTES']")
                sync_api.expect(start_row).to_be_visible()
                sync_api.expect(dur_row).to_be_visible()
                sync_api.expect(step_row).to_have_count(0)
                sync_api.expect(start_row).to_contain_text("Earliest Entry Window Time")
                sync_api.expect(dur_row).to_contain_text("Entry Window Duration (min)")
                sync_api.expect(page.locator(".sweep-section-heading", has_text="Entry Timing")).to_be_visible()

                # Sweep past 16:00 EST -> blocked with clear error
                start_row.locator(".sweep-include").check()
                start_row.locator(".sweep-min").fill("15:50")
                start_row.locator(".sweep-max").fill("15:58")
                start_row.locator(".sweep-increment").fill("2")
                dur_row.locator(".sweep-include").check()
                dur_row.locator(".sweep-min").fill("5")
                dur_row.locator(".sweep-max").fill("10")
                dur_row.locator(".sweep-increment").fill("5")
                sync_api.expect(page.locator("#sweepPlan")).to_contain_text("exceeds 16:00 EST")

                # Fix max start time to 15:50 (+10m = 16:00 EST exact) -> valid!
                start_row.locator(".sweep-min").fill("15:40")
                start_row.locator(".sweep-max").fill("15:50")
                start_row.locator(".sweep-increment").fill("5")
                sync_api.expect(page.locator("#sweepPlan")).not_to_contain_text("exceeds 16:00 EST")

                # Open Strategy Builder modal and toggle Exact Time -> Entry Window + Interval
                page.click("#addStrategyBtn")
                sync_api.expect(page.locator("#strategyBuilderModal")).to_be_visible()
                sync_api.expect(page.locator("#entryModeExactBtn")).to_have_attribute("aria-pressed", "true")
                page.click("#entryModeWindowBtn")
                sync_api.expect(page.locator("#entryModeWindowBtn")).to_have_attribute("aria-pressed", "true")
                sync_api.expect(page.locator("#entryModeHint")).to_contain_text("1-min scan")

                assert console_errors == []
            finally:
                browser.close()
