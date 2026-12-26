"""Browser tests of the Market data panel (top bar; frontend/js/market_data_ui.js).

Each test starts its own private ``USE_MOCK=true`` server (temporary
database, key and market data runtime directory, startup refresh off), so
every test starts from the shipped data and no refresh state. The refresh
downloads are served from a synthetic source directory
(``MARKET_DATA_SOURCE_DIR``, tests/fixtures/market_source.py): no network.
The states: idle, running (slow downloads), succeeded, already up to date,
partial (Cboe's VIX file lags a day), failed (no Cboe SPX file), waiting for
a sweep (a paused mock sweep), a refresh already running (started
elsewhere) and a backend that does not answer.

The tests need at least one market day missing from the shipped data (the
normal case: the data runs through an earlier close than the latest
completed market day); they skip when it is current.

``MD_SHOTS_DIR``: when set, each state is also saved with the panel open at
1366x768 and 1920x1080 (``<state>_<w>x<h>.png``) into that directory.

Run explicitly (the default suite ignores tests/e2e):
    python -m pytest tests/e2e/test_ui_market_data.py -q -p no:cacheprovider
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ui_harness import (  # noqa: E402,F401  (fixtures are used by name)
    ROOT,
    Seed,
    browser,
    free_port,
    http,
    make_ui,
    mock_server_env,
    plotly,
)

for _path in (ROOT, ROOT / "tests"):  # backend, and tests/fixtures as the unit tests import it
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.signals import market_data as md  # noqa: E402
from fixtures.market_source import new_market_days, write_source  # noqa: E402

SHOTS = Path(os.environ["MD_SHOTS_DIR"]) if os.environ.get("MD_SHOTS_DIR") else None
SIZES = ((1366, 768), (1920, 1080))
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
#: Parameters whose definitions embed bundled market data (tests/test_strategy_sources.py).
BUNDLED_PARAMS = ("DAILY_SMA_DAYS", "IV_RANK_MIN", "IV_RANK_MAX", "EMA_CROSS_FAST")
OBJECTIVE = [{"metric": "total_pnl", "direction": "maximize"}]
#: Generous: the machine running these may be busy.
OUTCOME_MS = 120_000
#: Words a user-facing text must not contain (stack traces, internal names).
INTERNAL = re.compile(r"Traceback|Exception|Error:|RefreshError|MarketDataError|cboe_spx|cboe_vix|"
                      r"\.py\b|stopped_because|waiting_for_sweep|MARKET_DATA_SOURCE_DIR|None\b|undefined|NaN")


# ---------------------------------------------------------------------------
# Server (one per test) and page
# ---------------------------------------------------------------------------


def _port_free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _wait_port_free(port: int, timeout: float) -> bool:
    deadline = time.time() + timeout
    while not _port_free(port):
        if time.time() > deadline:
            return False
        time.sleep(0.2)
    return True


def _stop(proc: subprocess.Popen) -> None:
    """Stop the server's whole process tree (a venv python.exe on Windows is a launcher with a child)."""
    if proc.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
        else:
            proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


def _library_rows() -> list[dict]:
    """A small library: two definitions that embed bundled market data and one plain one."""
    rows = json.loads((ROOT / "samples" / "strategies_import.json").read_text(encoding="utf-8"))["strategies"]
    bundled = [r for r in rows if set(BUNDLED_PARAMS) & set(r["parameters"])][:2]
    plain = next(r for r in rows if not set(BUNDLED_PARAMS) & set(r["parameters"])
                 and {"SHORT_PUT_DELTA", "STOP_LOSS_PCT"} <= set(r["parameters"]))
    return bundled + [plain]


@pytest.fixture
def md_server(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    env = mock_server_env(tmp_path)
    env["MARKET_DATA_SOURCE_DIR"] = str(source)
    port = free_port()
    if not _wait_port_free(port, 30):
        raise RuntimeError(f"port {port} is already in use: give this run a free port (UI_TEST_PORT)")
    log_path = tmp_path / "server.log"
    log = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 90
        while True:
            try:
                health = http("GET", base + "/api/health")
            except Exception:
                health = None
            if health is not None and f"Uvicorn running on {base}" in log_path.read_text(encoding="utf-8",
                                                                                         errors="replace"):
                assert health["mode"] == "mock", "test server must run in mock mode"
                break
            if proc.poll() is not None or time.time() > deadline:
                raise RuntimeError(f"mock server did not start: {log_path.read_text(encoding='utf-8')}")
            time.sleep(0.3)
        rows = _library_rows()
        result = http("POST", base + "/api/strategies/import", {"strategies": rows})
        assert result["failed"] == 0 and result["imported"] == len(rows), result
        yield {"base": base, "db": tmp_path / "mock.db", "source": source, "log": log_path,
               "runtime": tmp_path / "market_data", "rows": rows}
    finally:
        _stop(proc)
        log.close()
        _wait_port_free(port, 30)


@pytest.fixture
def mdui(md_server, browser, plotly):
    context, ui = make_ui(browser, md_server, plotly, width=1366, height=768)
    yield ui
    context.close()
    assert not ui.errors, f"console errors: {ui.errors}"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def day(iso: str) -> str:
    """``2026-12-21`` -> ``Mon 2026-12-21`` (as the panel and the backend write a market day)."""
    return f"{WEEKDAYS[date.fromisoformat(iso).weekday()]} {iso}"


def behind(n: int) -> str:
    return f"{n} market day{'' if n == 1 else 's'} behind"


def status(server) -> dict:
    return http("GET", server["base"] + "/api/market-data")


def missing_days(server) -> list[str]:
    """The market days the server's data lacks through its latest completed day (skip when none)."""
    st = status(server)
    if st.get("calendar_note") or not st.get("days_behind"):
        pytest.skip("the market data is current (or past the holiday calendar): no market day to add")
    return new_market_days(st["coverage"]["last_close"], st["latest_completed_day"])


def write_days(server, **kw) -> list[str]:
    """Write the synthetic source for the days the server lacks (``write_source`` options: lag_vix, drop, delay).

    The closes always continue the shipped data, so a source written after a
    refresh agrees with the rows that refresh added (no revision is reported).
    """
    days = missing_days(server)
    shipped = md.load_bundle(md.DATA_DIR, "shipped")
    write_source(server["source"], days=new_market_days(shipped.last_close, days[-1]), **kw)
    return days


def open_panel(ui) -> None:
    if ui.page.get_attribute("#marketDataBtn", "aria-expanded") != "true":
        ui.page.click("#marketDataBtn")
    ui.page.wait_for_selector("#marketDataPanel:not([hidden])")


def chip(ui) -> str:
    return ui.page.inner_text("#marketDataChipState")


def text(ui, el_id: str) -> str:
    return ui.page.evaluate("(id) => { const e = document.getElementById(id); return e.hidden ? '' : e.innerText; }",
                            el_id).strip()


def wait_chip(ui, value: str, timeout: int = OUTCOME_MS) -> None:
    ui.page.wait_for_function("(v) => document.getElementById('marketDataChipState').textContent === v",
                              arg=value, timeout=timeout)


def wait_outcome(ui, title: str, timeout: int = OUTCOME_MS) -> None:
    ui.page.wait_for_function("(t) => document.getElementById('marketDataOutcomeTitle').textContent === t",
                              arg=title, timeout=timeout)


def wait_announced(ui, fragment: str, timeout: int = 15_000) -> str:
    ui.page.wait_for_function("(f) => document.getElementById('marketDataAnnounce').textContent.includes(f)",
                              arg=fragment, timeout=timeout)
    return ui.page.text_content("#marketDataAnnounce")


def gets(ui) -> int:
    """GET /api/market-data requests the page made so far."""
    return len(ui.queries("/api/market-data"))


def drop_errors(ui, *fragments) -> None:
    ui.errors[:] = [e for e in ui.errors if not any(f in e for f in fragments)]


def assert_plain(words: str) -> None:
    assert not INTERNAL.search(words), (INTERNAL.search(words).group(0), words)


def layout(ui) -> dict:
    return ui.page.evaluate("""() => {
        const r = (id) => document.getElementById(id).getBoundingClientRect();
        const p = r('marketDataPanel'), b = r('marketDataBtn'), a = r('apiStatus');
        const bar = document.querySelector('.top-bar').getBoundingClientRect();
        return {panel: [p.left, p.top, p.right, p.bottom], btn: [b.left, b.top, b.right, b.bottom],
                api: [a.left, a.top], bar: bar.bottom, w: window.innerWidth, h: window.innerHeight}; }""")


def assert_fits(ui) -> None:
    """The open panel lies inside the window, below the top bar; the chip sits on the API chip's line."""
    g = layout(ui)
    left, top, right, bottom = g["panel"]
    assert left >= 0 and right <= g["w"] and top >= g["bar"] - 1, g
    assert bottom <= g["h"] or ui.page.evaluate(
        "(() => { const p = document.getElementById('marketDataPanel'); return p.scrollHeight > p.clientHeight; })()"), g
    assert abs(g["btn"][1] - g["api"][1]) < 8 and g["btn"][3] - g["btn"][1] < 34, g  # one line, beside the API chip


def shoot(ui, state: str) -> None:
    """Check the open panel fits at both sizes; save screenshots when MD_SHOTS_DIR is set."""
    open_panel(ui)
    for w, h in SIZES:
        ui.page.set_viewport_size({"width": w, "height": h})
        ui.page.wait_for_timeout(150)
        assert_fits(ui)
        if SHOTS:
            SHOTS.mkdir(parents=True, exist_ok=True)
            ui.page.screenshot(path=str(SHOTS / f"{state}_{w}x{h}.png"))
    ui.page.set_viewport_size({"width": 1366, "height": 768})


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_idle_panel_shows_coverage_and_is_keyboard_friendly(mdui, md_server):
    """Found in the top bar, readable coverage, no refresh yet, keyboard and screen-reader
    friendly, and no polling while idle."""
    page = mdui.page
    mdui.load()
    st = status(md_server)
    cov, n = st["coverage"], st["days_behind"]
    assert st["refresh"]["state"] == "idle" and st["source"] == "shipped" and st["mock"] is True
    page.wait_for_function("document.getElementById('marketDataChipState').textContent !== 'checking'")
    expected_chip = "up to date" if n == 0 else f"{n} day{'' if n == 1 else 's'} behind"
    assert chip(mdui) == expected_chip
    assert page.inner_text("#marketDataBtn").split()[:2] == ["Market", "data"]
    assert page.get_attribute("#marketDataBtn", "aria-expanded") == "false"
    assert page.get_attribute("#marketDataBtn", "aria-controls") == "marketDataPanel"
    assert page.is_hidden("#marketDataPanel")
    coverage = f"SPX / VIX data through {day(cov['last_close'])}, " + ("up to date." if n == 0 else f"{behind(n)}.")
    assert page.get_attribute("#marketDataBtn", "title").startswith(coverage)
    # The live region is always rendered, outside the (hidden) panel.
    assert page.get_attribute("#marketDataAnnounce", "role") == "status"
    assert page.get_attribute("#marketDataAnnounce", "aria-live") == "polite"
    assert not page.evaluate("document.getElementById('marketDataPanel').contains("
                             "document.getElementById('marketDataAnnounce'))")

    # Keyboard: Enter opens it (focus stays on the button), Tab moves into it, Escape closes it.
    page.focus("#marketDataBtn")
    page.keyboard.press("Enter")
    page.wait_for_selector("#marketDataPanel:not([hidden])")
    assert page.get_attribute("#marketDataBtn", "aria-expanded") == "true"
    assert page.evaluate("document.activeElement.id") == "marketDataBtn"
    assert page.evaluate("document.getElementById('marketDataPanel').getAttribute('aria-labelledby')") == \
        "marketDataTitle"
    assert page.inner_text("#marketDataTitle") == "Market data"
    assert text(mdui, "marketDataCoverage") == coverage
    detail = text(mdui, "marketDataDetail")
    assert (f"work for sessions {cov['first_session']} to {cov['last_session']} ({cov['sessions']:,} market days; "
            "a session uses the closes before it)." in detail), detail
    assert f"The latest completed market day is {day(st['latest_completed_day'])}" in detail, detail
    assert "18:00 New York time" in detail
    assert text(mdui, "marketDataSource") == "Source: the data files that come with the app."
    assert text(mdui, "marketDataOutcomeTitle") == "No refresh yet"
    assert text(mdui, "marketDataOutcomeText") == "" and text(mdui, "marketDataOutcomeWhen") == ""
    assert page.get_attribute("#marketDataRefresh", "aria-disabled") == "false"
    assert page.inner_text("#marketDataRefresh") == "Refresh"
    hint = text(mdui, "marketDataHint")
    assert page.get_attribute("#marketDataRefresh", "aria-describedby") == "marketDataHint"
    assert "real SPX / VIX data" in hint and "also in mock mode" in hint and \
        "never contacts the backtesting platform" in hint, hint
    assert "(Cboe, FRED, Yahoo, CNBC, Dukascopy)" in hint, hint  # every source a refresh may contact
    assert text(mdui, "marketDataNote") == "Automatic refresh at startup is off in mock mode."
    assert_plain(page.inner_text("#marketDataPanel"))
    page.keyboard.press("Tab")
    assert page.evaluate("document.getElementById('marketDataPanel').contains(document.activeElement)")
    page.keyboard.press("Escape")
    page.wait_for_selector("#marketDataPanel", state="hidden")
    assert page.evaluate("document.activeElement.id") == "marketDataBtn"
    assert page.get_attribute("#marketDataBtn", "aria-expanded") == "false"

    # A click outside closes it (and still reaches its target); the close button returns focus.
    open_panel(mdui)
    page.click("h1")
    page.wait_for_selector("#marketDataPanel", state="hidden")
    open_panel(mdui)
    page.click("#marketDataClose")
    page.wait_for_selector("#marketDataPanel", state="hidden")
    assert page.evaluate("document.activeElement.id") == "marketDataBtn"

    # Idle: no polling (the status is read on load and on open only).
    before = gets(mdui)
    page.wait_for_timeout(4000)
    assert gets(mdui) == before
    shoot(mdui, "idle")
    # A narrow window: the panel still fits.
    page.set_viewport_size({"width": 700, "height": 700})
    open_panel(mdui)
    g = layout(mdui)
    assert g["panel"][0] >= 0 and g["panel"][2] <= g["w"], g
    page.set_viewport_size({"width": 1366, "height": 768})


def test_running_refresh_busy_button_reload_success_and_up_to_date(mdui, md_server):
    """Refresh: busy button and polling while it runs (also after a reload), the outcome in
    plain words and announced, everything derived follows, polling stops."""
    page = mdui.page
    days = write_days(md_server, delay=1.5)
    mdui.load()
    open_panel(mdui)
    page.click("#marketDataRefresh")
    wait_chip(mdui, "refreshing\u2026", timeout=15_000)
    assert page.get_attribute("#marketDataRefresh", "aria-disabled") == "true"
    assert page.is_disabled("#marketDataRefresh")
    assert page.inner_text("#marketDataRefresh") == "Refreshing\u2026"
    assert page.evaluate("document.activeElement.id") == "marketDataRefresh"  # focus is never lost
    assert text(mdui, "marketDataOutcomeTitle") == "Refreshing\u2026"
    assert text(mdui, "marketDataOutcomeWhen").startswith("started ")
    stage = text(mdui, "marketDataOutcomeText")
    assert stage in ("Starting the refresh.", "Downloading the latest SPX / VIX closes and intraday bars."), stage
    assert "Market data refresh started." in wait_announced(mdui, "refresh started")
    # The busy button ignores clicks: one POST only.
    page.evaluate("document.getElementById('marketDataRefresh').click()")
    assert len(mdui.posted("/api/market-data/refresh")) == 1
    # It polls while running.
    before = gets(mdui)
    page.wait_for_timeout(3500)
    assert gets(mdui) >= before + 2
    shoot(mdui, "running")

    # A reload during the refresh shows it running again (and keeps polling).
    assert status(md_server)["refresh"]["state"] == "running"
    mdui.load()
    version = page.evaluate("strategyUI._libraryVersion")
    open_panel(mdui)
    page.wait_for_function("['refreshing\u2026', 'up to date'].includes("
                           "document.getElementById('marketDataChipState').textContent)", timeout=15_000)

    wait_outcome(mdui, "Last refresh: updated")
    st = status(md_server)
    r = st["refresh"]
    assert r["state"] == "succeeded" and r["appended_days"] == days, r
    assert st["source"] == "runtime" and st["days_behind"] == 0 and st["coverage"]["last_close"] == days[-1]
    message = text(mdui, "marketDataOutcomeText")
    assert message == r["message"]
    assert message.startswith(f"Added {len(days)} market day{'' if len(days) == 1 else 's'} (")
    assert message.endswith(f"The data now runs through {day(days[-1])}.")
    assert text(mdui, "marketDataCoverage") == f"SPX / VIX data through {day(days[-1])}, up to date."
    assert text(mdui, "marketDataSource") == "Source: data this app refreshed."
    assert chip(mdui) == "up to date"
    assert r["strategies_updated"] == 2, r  # the two saved definitions that embed the data
    assert text(mdui, "marketDataOutcomeExtra") == (
        "2 saved strategies were updated to embed the new data. Strategies that use this data embed the new days "
        "from now on, so their runs and sweeps start afresh instead of reusing earlier results.")
    assert page.get_attribute("#marketDataRefresh", "aria-disabled") == "false"
    assert page.inner_text("#marketDataRefresh") == "Refresh"
    assert_plain(page.inner_text("#marketDataPanel"))
    wait_announced(mdui, "Market data: Last refresh: updated.")
    # The library is read again (saved code changed), and the stored code embeds the new range.
    page.wait_for_function("(v) => strategyUI._libraryVersion > v", arg=version, timeout=15_000)
    rows = http("GET", md_server["base"] + "/api/strategies")
    stored = [s for s in rows if md.BUNDLED_DATA_HEADER in (s.get("starlark_code") or "")]
    assert len(stored) == 2 and all(f'_MD_TO = "{st["coverage"]["last_session"]}"' in s["starlark_code"]
                                    for s in stored)
    # Idle again: polling stopped.
    before = gets(mdui)
    page.wait_for_timeout(4000)
    assert gets(mdui) == before
    shoot(mdui, "succeeded")

    # Nothing left to add: "already up to date".
    page.click("#marketDataRefresh")
    wait_outcome(mdui, "Last refresh: nothing new to add")
    assert text(mdui, "marketDataOutcomeText") == (
        f"Already up to date: the data runs through {day(days[-1])}, the latest completed market day.")
    assert chip(mdui) == "up to date"
    shoot(mdui, "already_up_to_date")


def test_partial_refresh_says_where_it_stopped(mdui, md_server):
    page = mdui.page
    days = write_days(md_server, lag_vix=True)  # Cboe's VIX file lacks the last missing day
    shipped_last = status(md_server)["coverage"]["last_close"]
    # Cboe's VIX file lagging the only missing day is the common case: nothing is added.
    title = "Last refresh: partly updated" if len(days) > 1 else "Last refresh: nothing added yet"
    mdui.load()
    open_panel(mdui)
    page.click("#marketDataRefresh")
    wait_outcome(mdui, title)
    st = status(md_server)
    r = st["refresh"]
    assert r["state"] == "partial" and r["stopped_at"] == days[-1] and r["appended_days"] == days[:-1], r
    message = text(mdui, "marketDataOutcomeText")
    assert message == r["message"]
    assert (f"Stopped at {day(days[-1])}: Cboe has not published the VIX close for that day yet." in message
            and message.endswith("Try again later.")), message
    if len(days) == 1:
        assert message.startswith("No new market day was added. ")
        assert text(mdui, "marketDataCoverage") == f"SPX / VIX data through {day(shipped_last)}, {behind(1)}."
        assert chip(mdui) == "1 day behind"
        assert text(mdui, "marketDataSource") == "Source: the data files that come with the app."
    else:
        assert message.startswith(f"Added {len(days) - 1} market day")
        assert text(mdui, "marketDataCoverage") == f"SPX / VIX data through {day(days[-2])}, {behind(1)}."
        assert text(mdui, "marketDataSource") == "Source: data this app refreshed."
    assert page.locator("#marketDataPanel .md-outcome-partial").count() == 1
    assert_plain(page.inner_text("#marketDataPanel"))
    wait_announced(mdui, f"Market data: {title}.")
    shoot(mdui, "partial")


def test_failed_refresh_keeps_the_previous_data(mdui, md_server):
    page = mdui.page
    write_days(md_server, drop=("cboe_spx",))  # the Cboe SPX download fails
    before = status(md_server)
    mdui.load()
    open_panel(mdui)
    page.focus("#marketDataRefresh")
    page.keyboard.press("Enter")  # the button works from the keyboard
    wait_outcome(mdui, "Last refresh failed")
    st = status(md_server)
    assert st["refresh"]["state"] == "failed" and st["coverage"] == before["coverage"] and st["source"] == "shipped"
    message = text(mdui, "marketDataOutcomeText")
    assert message == ("Could not download the daily SPX / VIX closes from Cboe (no internet connection, or the "
                       "site did not answer). The previous market data is kept."), message
    assert text(mdui, "marketDataCoverage").startswith(f"SPX / VIX data through {day(before['coverage']['last_close'])}")
    assert chip(mdui) == "refresh failed"
    assert page.get_attribute("#marketDataRefresh", "aria-disabled") == "false"
    assert page.evaluate("document.activeElement.id") == "marketDataRefresh"
    assert_plain(page.inner_text("#marketDataPanel"))
    wait_announced(mdui, "Market data: Last refresh failed. Could not download")
    shoot(mdui, "failed")


def test_waiting_for_a_sweep_then_applied(mdui, md_server):
    """A refresh never switches data under an active sweep: it says it waits, and applies when the sweep ends."""
    page = mdui.page
    seed = Seed(md_server)
    seed.ensure_login()
    plain = next(s for s in seed.get("/api/strategies") if s["strategy_id"] == md_server["rows"][-1]["strategy_id"])
    sweep = seed.start_sweep({
        "name": "holds the market data", "strategy_ids": [plain["id"]], "sweep_mode": "grid", "objectives": OBJECTIVE,
        "grid_params": {"SHORT_PUT_DELTA": {"min": 0.2, "max": 0.449, "increment": 0.001},
                        "STOP_LOSS_PCT": {"min": 100, "max": 290, "increment": 10}},
    })
    sid = sweep["batch_id"]
    try:
        seed.wait_sweep(sid, statuses=("running",), timeout=60)
        assert seed.call("POST", f"/api/sweeps/{sid}/control", {"action": "pause"})[0] == 200
        seed.wait_sweep(sid, statuses=("paused",), timeout=60)
        days = write_days(md_server)
        old = status(md_server)["coverage"]
        mdui.load()
        open_panel(mdui)
        page.click("#marketDataRefresh")
        wait_chip(mdui, "waiting for sweep")
        assert text(mdui, "marketDataOutcomeTitle") == "Refreshing\u2026"
        assert text(mdui, "marketDataOutcomeText") == (
            f"The new data is ready. It is applied when sweep #{sid} finishes or is cancelled, so that no sweep "
            "mixes old and new data.")
        assert text(mdui, "marketDataOutcomeExtra") == (
            "A paused sweep holds the update until it is resumed and finishes, or is cancelled.")
        assert page.get_attribute("#marketDataRefresh", "aria-disabled") == "true"
        assert status(md_server)["coverage"] == old  # not switched yet
        wait_announced(mdui, "The new data is ready.")
        assert_plain(page.inner_text("#marketDataPanel"))
        shoot(mdui, "waiting_for_sweep")
        assert seed.call("POST", f"/api/sweeps/{sid}/control", {"action": "cancel"})[0] == 200
        wait_outcome(mdui, "Last refresh: updated")
        assert status(md_server)["coverage"]["last_close"] == days[-1]
        assert text(mdui, "marketDataCoverage") == f"SPX / VIX data through {day(days[-1])}, up to date."
    finally:
        seed.clean()


def test_a_refresh_started_elsewhere_and_a_backend_that_does_not_answer(mdui, md_server):
    page = mdui.page
    days = write_days(md_server, delay=1.0)
    mdui.load()
    page.wait_for_function("document.getElementById('marketDataChipState').textContent !== 'checking'")
    with page.expect_response(lambda r: r.url.endswith("/api/market-data")) as answer:
        open_panel(mdui)  # it reads the status again: wait for that answer before the other tab acts
    assert answer.value.ok
    page.wait_for_timeout(200)
    assert text(mdui, "marketDataOutcomeTitle") == "No refresh yet"
    # Another tab starts a refresh; this page (idle, not polling) then presses Refresh.
    started = http("POST", md_server["base"] + "/api/market-data/refresh")
    assert started["started"] is True and started["refresh"]["state"] == "running"
    page.click("#marketDataRefresh")
    page.wait_for_function("document.getElementById('marketDataNotice').textContent.startsWith("
                           "'A refresh was already running (started ')", timeout=15_000)
    assert text(mdui, "marketDataNotice").endswith("); its progress is shown here.")
    assert "A market data refresh is already running." in wait_announced(mdui, "already running")
    assert page.get_attribute("#marketDataRefresh", "aria-disabled") == "true"
    wait_outcome(mdui, "Last refresh: updated")
    assert text(mdui, "marketDataNotice") == ""  # the outcome replaces the notice
    assert status(md_server)["refresh"]["appended_days"] == days

    # The status cannot be read: the last known state stays, with a plain note.
    page.route("**/api/market-data", lambda route: route.fulfill(status=503, body="{}",
                                                                 content_type="application/json"))
    page.evaluate("marketDataUI.load()")
    page.wait_for_function("document.getElementById('marketDataNotice').textContent !== ''")
    assert text(mdui, "marketDataNotice") == (
        "The market data status could not be read: the backend answered with an error (HTTP 503).")
    assert text(mdui, "marketDataCoverage").startswith(f"SPX / VIX data through {day(days[-1])}")
    # A page that never got an answer says so in the chip and the panel.
    mdui.load()
    page.wait_for_function("document.getElementById('marketDataChipState').textContent === 'unavailable'")
    open_panel(mdui)
    assert text(mdui, "marketDataCoverage") == (
        "The market data status could not be read: the backend answered with an error (HTTP 503).")
    assert page.is_hidden("#marketDataOutcome")
    shoot(mdui, "unavailable")
    page.unroute("**/api/market-data")
    # Starting a refresh fails: a plain sentence, the button works again.
    page.route("**/api/market-data/refresh", lambda route: route.abort())
    page.evaluate("marketDataUI.load()")
    wait_chip(mdui, "up to date")
    page.click("#marketDataRefresh")
    page.wait_for_function("document.getElementById('marketDataNotice').textContent !== ''")
    assert text(mdui, "marketDataNotice") == (
        "The refresh could not be started: the backend did not answer. Try again in a moment.")
    assert page.get_attribute("#marketDataRefresh", "aria-disabled") == "false"
    assert_plain(page.inner_text("#marketDataPanel"))
    page.unroute("**/api/market-data/refresh")
    drop_errors(mdui, "status of 503", "net::ERR_FAILED")
