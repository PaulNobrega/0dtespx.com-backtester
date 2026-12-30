"""Shared Playwright harness for the UI tests (not collected: no ``test_`` prefix).

* ``server``: a private ``USE_MOCK=true`` uvicorn on a free port (or
  ``UI_TEST_PORT``; a port another server already holds is refused before
  anything is seeded, :func:`mock_server`) with a temporary database, seeded with the canonical
  schema 2.0 library (``samples/strategies_import.json``, imported as a whole
  file: source, unsupported, notes and the excluded list). It never touches
  the live platform, port 8000 or ``data/backtester.db``. Bundled market data
  is always on, so every canonical definition imports, those with a daily
  SMA, IV rank or EMA crossover filter included; the server's market data
  runtime directory is in its temporary directory and the startup refresh is
  off (:func:`mock_server_env`).
* ``seed``: writes runs and sweep batches straight into that database
  (``backend.database.Database``; SQLite WAL, so the server sees them at
  once) and cleans runs and sweeps before and after each test. The browser
  then reads them through the real endpoints: no ``page.route`` stub stands
  in for an endpoint the backend has.
* ``browser`` / ``ui``: headless Chromium with every *external* request
  blocked. Plotly is not external: the page loads the copy vendored in
  ``frontend/vendor`` from the backend itself, so every test draws with the
  real Plotly 2.27.0, exactly as users get it. A request to ``cdn.plot.ly``
  would be a regression: it is answered 404 and recorded
  (``ui.cdn_requests``), and the ``ui`` fixture fails the test on it.
  Requests to the backend always reach it (``ui.requests`` / ``ui.bodies``
  record them).

Fixtures are imported by the test modules (``from ui_harness import ...``).
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

#: The Plotly bundle the page loads (frontend/index.html), vendored and served by the backend.
PLOTLY_PATH = "/static/vendor/plotly-2.27.0.min.js"
PLOTLY_FILE = ROOT / "frontend" / "vendor" / "plotly-2.27.0.min.js"
#: sha256 of plotly.js 2.27.0 (plotly-2.27.0.min.js on cdn.plot.ly and in npm plotly.js-dist-min@2.27.0).
PLOTLY_SHA256 = "7f4930eba8f8541dbec28dca5bd5f787f8eef1cde0369ac9657b70bed230b3e0"

def free_port() -> int:
    """UI_TEST_PORT when set (a port assigned to this run), else any free port."""
    if os.environ.get("UI_TEST_PORT"):
        return int(os.environ["UI_TEST_PORT"])
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def port_is_free(port: int) -> bool:
    """Nothing listens on 127.0.0.1:``port`` (it can be bound)."""
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def wait_port_free(port: int, timeout: float) -> bool:
    """Poll until ``port`` can be bound (True) or ``timeout`` seconds passed (False)."""
    deadline = time.time() + timeout
    while True:
        if port_is_free(port):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.1)


def stop_server(proc: subprocess.Popen) -> None:
    """Stop a server this harness started, the whole process tree.

    On Windows ``.venv\\Scripts\\python.exe`` is only a launcher: the uvicorn
    interpreter is its child, and terminating the launcher left that child
    (and its listening socket) to go a moment later. ``taskkill /T`` ends the
    child together with it.
    """
    if proc.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=False)
        else:
            proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=15)


def http(method: str, url: str, body=None):
    """JSON request; raises urllib.error.HTTPError on a non-2xx answer."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as resp:
        text = resp.read().decode()
        return json.loads(text) if text else None


def http_status(method: str, url: str, body=None):
    """``(status, json body)`` for any answer, errors included."""
    try:
        return 200, http(method, url, body)
    except urllib.error.HTTPError as exc:
        text = exc.read().decode()
        return exc.code, (json.loads(text) if text else None)


def mock_server_env(tmp: Path) -> dict:
    """Environment of a private mock server: mock client, temporary database and key.

    The market data the app refreshes goes into ``tmp / "market_data"``
    (``MARKET_DATA_DIR``, never the repository's ``data/``), and the startup
    refresh is off (``MARKET_DATA_AUTO_REFRESH=false``; mock mode skips it
    anyway): no test server downloads anything. The event-calendar heads-up
    counts from :data:`CALENDAR_HEADS_UP_DAYS_LEFT` days before the bundled
    FOMC / CPI / NFP dates end (:func:`calendar_heads_up_today`), not from the
    real date: every FOMC / CPI / NFP blackout gets it, whatever day the tests run.
    """
    from backend.param_catalog import CALENDAR_TODAY_ENV

    env = dict(os.environ)
    env.pop("MARKET_DATA_SOURCE_DIR", None)
    env.update({
        "USE_MOCK": "true",
        "DATABASE_PATH": str(tmp / "mock.db"),
        "SECRET_KEY_FILE": str(tmp / ".secret.key"),
        "MARKET_DATA_DIR": str(tmp / "market_data"),
        "MARKET_DATA_AUTO_REFRESH": "false",
        CALENDAR_TODAY_ENV: calendar_heads_up_today().isoformat(),
        "PYTHONIOENCODING": "utf-8",
    })
    return env


#: Days the e2e servers' bundled FOMC / CPI / NFP dates have left (for a blackout of the event day
#: only): fewer than param_catalog.CALENDAR_WARNING_DAYS, so the coverage-end heads-up is shown.
CALENDAR_HEADS_UP_DAYS_LEFT = 8


def calendar_heads_up_today() -> date:
    """The date the e2e servers' event-calendar heads-up counts from (``CALENDAR_WARNING_TODAY``)."""
    from backend.signals.economic_calendar import COVERAGE_END

    return date.fromisoformat(COVERAGE_END) - timedelta(days=CALENDAR_HEADS_UP_DAYS_LEFT)


#: Seconds a busy port may take to come free before :func:`mock_server` refuses it. With a
#: fixed UI_TEST_PORT the previous module's server has just been stopped (its socket goes
#: a moment after the process), so a port busy for longer than this belongs to another server.
PORT_GRACE_S = 15.0


@contextlib.contextmanager
def mock_server(tmp: Path, port: int, grace: float = PORT_GRACE_S):
    """A private mock uvicorn on ``port`` with its database in ``tmp``: ``{"base", "db", "log"}``.

    Refuses a port something else already listens on: that server would
    answer the health check, and the seeding and cleanup of the tests would
    then wipe *its* database. A port that comes free within ``grace``
    seconds is not refused (with a fixed UI_TEST_PORT, the server of the
    previous test module was stopped just before). Seeds nothing until it is
    sure the answering server is this process (uvicorn's "running on" line
    in this server's own log, and the process still alive a second later).
    On exit the server's process tree is stopped and the port is free again
    (waited for), so the next module can start on the same port at once.
    """
    if not wait_port_free(port, grace):
        raise RuntimeError(f"port {port} is already in use (UI_TEST_PORT={os.environ.get('UI_TEST_PORT')!r}): "
                           f"another server answers there (still busy after {grace:g} s); give this run a free port")
    env = mock_server_env(tmp)
    log_path = tmp / "server.log"
    log = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    bound = f"Uvicorn running on {base}"  # printed only once *this* process holds the port

    def server_log() -> str:
        return log_path.read_text(encoding="utf-8", errors="replace")

    ours = False  # this process printed that it holds the port
    try:
        deadline = time.time() + 60
        while True:
            try:
                health = http("GET", base + "/api/health")
            except Exception:
                health = None
            if health is not None:
                assert health["mode"] == "mock", "test server must run in mock mode"
                if bound in server_log():
                    ours = True
                    break
            if proc.poll() is not None or time.time() > deadline:
                raise RuntimeError(f"mock server did not start on port {port} (exit code {proc.poll()}): {server_log()}")
            time.sleep(0.3)
        time.sleep(1.0)
        if proc.poll() is not None:
            raise RuntimeError(f"mock server exited after starting: {server_log()}")
        yield {"base": base, "db": tmp / "mock.db", "log": log_path}
    finally:
        stop_server(proc)
        log.close()
        if ours:  # return once our server's socket is gone (not another server's)
            wait_port_free(port, 15.0)


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    with mock_server(tmp_path_factory.mktemp("ui_f2"), free_port()) as srv:
        # The canonical file as a whole (schema_version, excluded, source,
        # unsupported, notes), the way the UI's Import button sends it.
        library = json.loads((ROOT / "samples" / "strategies_import.json").read_text(encoding="utf-8"))
        result = http("POST", srv["base"] + "/api/strategies/import", library)
        assert result["failed"] == 0, result["errors"][:5]
        assert result["imported"] == len(library["strategies"]), result  # all of them (bundled data on)
        yield srv


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch()
        except Exception as exc:  # Chromium build not installed
            pytest.skip(f"Chromium is not available for Playwright: {exc}")
        yield b
        b.close()


@pytest.fixture(scope="module")
def plotly():
    """``(None, True)``: the page draws with the real, vendored Plotly (no stub, no CDN).

    Kept as a fixture so the tests' ``make_ui(browser, server, plotly)`` calls
    stay as they are; ``True`` is ``UI.real_plotly``.
    """
    assert PLOTLY_FILE.is_file(), f"vendored Plotly missing: {PLOTLY_FILE}"
    return None, True


class UI:
    """A page, the console errors it produced and small helpers."""

    def __init__(self, page, errors, base, real_plotly):
        self.page = page
        self.errors = errors
        self.base = base
        self.real_plotly = real_plotly
        #: requests to cdn.plot.ly (there must be none: Plotly is vendored)
        self.cdn_requests: list[str] = []
        #: every request that left for another host (answered empty or 404 by the harness)
        self.external: list[str] = []
        self.requests: list[str] = []
        #: (method, url, JSON body) of every POST / PUT / DELETE to the backend
        self.bodies: list[tuple[str, str, object]] = []

    def queries(self, path: str, method: str = "GET") -> list[dict]:
        """Query strings (first value per key) of the recorded requests to ``path``."""
        from urllib.parse import parse_qs, urlparse

        out = []
        for line in self.requests:
            verb, url = line.split(" ", 1)
            parsed = urlparse(url)
            if verb == method and parsed.path == path:
                out.append({k: v[0] for k, v in parse_qs(parsed.query).items()})
        return out

    def posted(self, path: str, method: str = "POST") -> list:
        """JSON bodies sent to ``path`` (in order)."""
        from urllib.parse import urlparse

        return [b for m, u, b in self.bodies if m == method and urlparse(u).path == path]

    def load(self, path: str = "/"):
        # DOMContentLoaded waits for the vendored Plotly bundle (3.6 MB from the
        # backend, ~0.1 s normally); allow for a heavily loaded test machine.
        self.page.goto(self.base + path, wait_until="domcontentloaded", timeout=60000)
        self.page.wait_for_function(
            "typeof resultsUI !== 'undefined' && resultsUI.state !== 'loading'"
            " && strategyUI.strategies.length > 0"
            " && document.getElementById('objectiveRows').children.length > 0",
            timeout=30000,
        )

    def alert_text(self, close: bool = True) -> str:
        self.page.wait_for_function("document.getElementById('alertModal').style.display === 'block'")
        text = self.page.inner_text("#alertMessage")
        if close:
            self.page.click("#alertOkBtn")
        return text

    def alert_title(self) -> str:
        self.page.wait_for_function("document.getElementById('alertModal').style.display === 'block'")
        return self.page.inner_text("#alertTitle")

    def wait_open(self, modal: str):
        self.page.wait_for_function(f"document.getElementById('{modal}').style.display === 'block'", timeout=15000)

    def wait_closed(self, modal: str):
        self.page.wait_for_function(f"document.getElementById('{modal}').style.display === 'none'", timeout=15000)

    def wait_results_idle(self):
        self.page.wait_for_function("resultsUI.state !== 'loading'", timeout=30000)

    def plot(self, el_id: str = "correlatorPlot"):
        return self.page.evaluate(
            """(id) => { const g = document.getElementById(id);
                if (!g || !g.data) return null;
                return g.data.map(t => ({name: t.name, mode: t.mode, type: t.type, x: t.x, y: t.y,
                    customdata: t.customdata || null, text: Array.isArray(t.text) ? t.text : null,
                    line: t.line || null,
                    marker: t.marker ? {color: t.marker.color, symbol: t.marker.symbol || null} : null})); }""",
            el_id,
        )

    def click_point(self, run_id: int, trace_name_prefix: str = "Pareto front"):
        """Click the marker of ``run_id`` in the correlator (real mouse with Plotly)."""
        if not self.real_plotly:
            self.page.evaluate(
                "(id) => document.getElementById('correlatorPlot').emit('plotly_click', "
                "{points: [{customdata: id}], event: {}})", run_id)
            return
        self.page.locator("#correlatorPlot").scroll_into_view_if_needed()
        pos = self.page.evaluate(
            """([id, prefix]) => { const gd = document.getElementById('correlatorPlot');
                const t = gd.data.find(tr => (tr.name || '').startsWith(prefix) && (tr.customdata || []).includes(id))
                    || gd.data.find(tr => (tr.customdata || []).includes(id));
                const i = t.customdata.indexOf(id);
                const xa = gd._fullLayout.xaxis, ya = gd._fullLayout.yaxis;
                const r = gd.getBoundingClientRect();
                return {x: r.left + xa._offset + xa.l2p(xa.d2l(t.x[i])),
                        y: r.top + ya._offset + ya.l2p(ya.d2l(t.y[i]))}; }""",
            [run_id, trace_name_prefix],
        )
        self.page.mouse.move(pos["x"] - 20, pos["y"] - 20)
        self.page.mouse.move(pos["x"], pos["y"], steps=4)
        self.page.wait_for_timeout(150)
        self.page.mouse.click(pos["x"], pos["y"])


def pick_strategies(page, uuids, keep: bool = False):
    """Commit a sweep selection through the Sweep Builder's picker modal.

    Opens "Choose strategies" / "Edit selection", clears the staged selection
    unless ``keep``, ticks each of ``uuids`` and presses Apply.
    """
    page.click("#chooseStrategiesBtn")
    page.wait_for_function("document.getElementById('strategyPickerModal').style.display === 'block'")
    if not keep and page.is_enabled("#pickerClearAll"):
        page.click("#pickerClearAll")
    for uuid in uuids:
        page.check(f"#pickerTableBody tr[data-id='{uuid}'] .picker-check")
    page.click("#pickerApply")
    page.wait_for_function("document.getElementById('strategyPickerModal').style.display === 'none'")


def make_ui(browser, server, plotly, width=1440, height=1000):
    _, real = plotly
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    # DOMContentLoaded waits for the vendored 3.6 MB Plotly bundle: allow for a loaded machine
    # in every navigation (page.goto, reload), not only in UI.load.
    page.set_default_navigation_timeout(60000)
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    ui = UI(page, errors, server["base"], real)

    def _record(request):
        if "/api/" not in request.url:
            return
        ui.requests.append(f"{request.method} {request.url}")
        if request.method in ("POST", "PUT", "DELETE"):
            try:
                data = request.post_data
                ui.bodies.append((request.method, request.url, json.loads(data) if data else None))
            except (ValueError, TypeError):
                ui.bodies.append((request.method, request.url, None))

    page.on("request", _record)

    def _external(route):
        url = route.request.url
        if url.startswith(server["base"]):
            return route.continue_()
        ui.external.append(url)
        if "cdn.plot.ly" in url:  # never asked for: Plotly is vendored (frontend/vendor)
            ui.cdn_requests.append(url)
            return route.fulfill(status=404, body="", content_type="text/plain")
        return route.fulfill(status=200, body="", content_type="text/plain")

    page.route("**/*", _external)
    return context, ui


@pytest.fixture
def ui(server, browser, plotly):
    context, wrapper = make_ui(browser, server, plotly)
    yield wrapper
    context.close()
    assert not wrapper.errors, f"console errors: {wrapper.errors}"
    assert not wrapper.cdn_requests, f"the page asked a CDN for Plotly: {wrapper.cdn_requests}"


# ---------------------------------------------------------------------------
# Real data in the server's database
# ---------------------------------------------------------------------------

ACTIVE = ("queued", "running", "paused")
FINISHED = ("completed", "failed", "cancelled")

#: Metric values of an ordinary completed seeded run (keys override them).
RUN_METRICS = {
    "total_pnl": 100.0, "net_pnl": 90.0, "gross_pnl": 100.0, "total_commissions": 10.0,
    "cagr_pct": 5.0, "win_rate": 60.0, "sharpe_ratio": 1.2, "sortino_ratio": 1.5,
    "max_drawdown": 50.0, "max_drawdown_pct": 2.5, "profit_factor": 1.4,
    "trade_count": 10, "winning_trades": 6, "losing_trades": 4, "stats_basis": "trade",
}


def iso(delta_s: float = 0) -> str:
    """UTC timestamp ``delta_s`` seconds from now."""
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_s)).isoformat()


def window(to: str = "2026-12-22", frm: str = "2022-06-16", sessions=1049, slippage="0.05",
           label: str = "all trading sessions") -> dict:
    """A backtest window for :meth:`Seed.run` (the columns the platform reports with a result)."""
    return {"window_from": frm, "window_to": to, "window_label": label, "window_sessions": sessions,
            "slippage_setting": slippage}


class Seed:
    """Runs and sweep batches written into the server's database.

    The server reads the database on every request (WAL mode), so the browser
    sees these rows through the real ``/api/runs`` and ``/api/sweeps``
    endpoints, with the backend's own computation of progress, rate / ETA,
    Pareto ranks and batch membership.

    Active (queued / running / paused) seeded batches are claimed by a foreign
    owner with a fresh heartbeat, so the server treats them as run by another
    process sharing the database: its orphan watch leaves them alone for 90 s,
    pause / resume answer 409 and cancel works.
    """

    FOREIGN_OWNER = "ui-test-other-process"

    def __init__(self, server):
        from backend.database import Database
        from backend.metrics import METRICS_VERSION

        self.base = server["base"]
        self.db = Database(Path(server["db"]))
        self.metrics_version = METRICS_VERSION

    # -- HTTP ---------------------------------------------------------------

    def get(self, path: str):
        return http("GET", self.base + path)

    def call(self, method: str, path: str, body=None):
        """``(status, body)`` of a request to the server."""
        return http_status(method, self.base + path, body)

    # -- rows ---------------------------------------------------------------

    def sql(self, statement: str, params=()):
        self.db.conn.execute(statement, params)
        self.db.conn.commit()

    def run(self, batch_id=None, *, strategy_id="seed_strategy", params=None, status="completed",
            error_message=None, data_source="mock", created_at=None, starlark_code="# seeded run",
            metrics_version="current", window=None, **metrics) -> int:
        """A run row; completed runs start from RUN_METRICS. Returns the run id.

        ``data_source=None`` stores NULL (a legacy row: the API reports
        "unknown"); ``metrics_version=None`` a pre-audit row (legacy warning).
        ``window`` is the backtest window of a completed run (``window_from``,
        ``window_to``, ``window_label``, ``window_sessions``,
        ``slippage_setting``; see :func:`window`); None stores none.
        """
        values = dict(RUN_METRICS) if status == "completed" else {}
        values.update(metrics)
        if metrics_version == "current":
            metrics_version = self.metrics_version
        values["metrics_version"] = metrics_version
        run_id = self.db.save_backtest_run(
            batch_id, f"seed-{uuid.uuid4().hex}", strategy_id,
            {"SHORT_PUT_DELTA": 0.1} if params is None else params,
            starlark_code, status, metrics=values, error_message=error_message,
            data_source=data_source or "mock", created_at=created_at or iso(-3600),
            window=window,
        )
        if data_source is None:
            self.sql("UPDATE backtest_runs SET data_source = NULL WHERE id = ?", (run_id,))
        return run_id

    def link(self, batch_id: int, run_id: int, cached: bool = False) -> None:
        """Make ``run_id`` a member of ``batch_id`` (served from cache / re-run)."""
        self.db.link_run_to_batch(batch_id, run_id, cached=cached)

    def sweep(self, *, name=None, status="completed", total=2, completed=None, skipped=0, failed=0,
              sweep_mode="grid", objectives=None, strategy_ids=None, started_ago=590.0,
              ended_ago=500.0, paused_seconds=0.0, error_message=None, data_source="mock",
              concurrency=1, budget_pct=100.0, request=None, pareto_size=None,
              best_run_id=None, best_score=None, interrupt_reason=None) -> int:
        """A sweep batch in ``status``. Returns the batch id.

        ``objectives=[]`` stores none at all (a legacy batch the Pareto
        endpoint refuses); None means a single total_pnl maximize objective.
        ``started_ago`` / ``ended_ago`` are seconds before now (None: unset;
        an active batch never has an end).
        """
        if objectives is None:
            objectives = [{"metric": "total_pnl", "direction": "maximize"}]
        first = objectives[0] if objectives else {}
        if completed is None:
            completed = total if status == "completed" else 0
        batch_id = self.db.create_sweep_batch(
            name=name or f"seeded {status} sweep", strategy_ids=list(strategy_ids or []),
            sweep_mode=sweep_mode, objective_metric=first.get("metric"),
            objective_direction=first.get("direction"), budget_pct=budget_pct,
            overwrite_existing=False, concurrency=concurrency, total_combinations=total,
            data_source=data_source, objectives=objectives or None, request=request,
        )
        if not objectives:
            self.sql("UPDATE sweep_batches SET objectives_json = NULL, objective_metric = NULL,"
                     " objective_direction = NULL WHERE id = ?", (batch_id,))
        self.db.set_batch_progress(batch_id, completed=completed, skipped=skipped, failed=failed)
        active = status in ACTIVE
        self.sql(
            "UPDATE sweep_batches SET status = ?, started_at = ?, completed_at = ?, paused_seconds = ?,"
            " paused_at = ?, error_message = ? WHERE id = ?",
            (status,
             None if started_ago is None or status == "queued" else iso(-started_ago),
             None if active or ended_ago is None else iso(-ended_ago),
             paused_seconds,
             iso() if status == "paused" else None,
             error_message, batch_id),
        )
        if active:
            self.db.claim_sweep_batch(batch_id, self.FOREIGN_OWNER)
        if interrupt_reason:
            self.db.mark_batch_interrupt(batch_id, interrupt_reason)
        summary = {k: v for k, v in (("pareto_size", pareto_size), ("best_run_id", best_run_id),
                                     ("best_score", best_score)) if v is not None}
        if summary:
            self.db.set_batch_summary(batch_id, **summary)
        return batch_id

    def update_sweep(self, batch_id: int, **columns) -> None:
        sets = ", ".join(f"{k} = ?" for k in columns)
        self.sql(f"UPDATE sweep_batches SET {sets} WHERE id = ?", (*columns.values(), batch_id))

    # -- real sweeps ----------------------------------------------------------

    def strategy(self, *required: str, exclude=()) -> dict:
        """A library strategy whose parameters define every ``required`` key."""
        rows = self.get("/api/strategies")
        return next(s for s in rows if all(k in (s.get("parameters") or {}) for k in required)
                    and s["id"] not in exclude)

    def start_sweep(self, body: dict) -> dict:
        """POST /api/sweeps (raises on an error answer)."""
        return http("POST", self.base + "/api/sweeps", body)

    def wait_sweep(self, batch_id: int, statuses=FINISHED, timeout: float = 60.0) -> dict:
        deadline = time.time() + timeout
        while True:
            batch = self.get(f"/api/sweeps/{batch_id}")
            if batch["status"] in statuses:
                return batch
            if time.time() > deadline:
                raise AssertionError(f"sweep {batch_id} still {batch['status']} after {timeout}s")
            time.sleep(0.2)

    def ensure_login(self) -> None:
        if not self.get("/api/health").get("authenticated"):
            http("POST", self.base + "/api/auth/login", {"email": "ui-test@example.com", "password": "x"})

    def clean(self) -> None:
        """Cancel active sweeps, then delete every sweep and run (the library stays)."""
        self.ensure_login()
        sweeps = self.get("/api/sweeps?limit=10000")
        for batch in sweeps:
            if batch["status"] in ACTIVE:
                self.call("POST", f"/api/sweeps/{batch['id']}/control", {"action": "cancel"})
        for batch in sweeps:
            if batch["status"] in ACTIVE:
                self.wait_sweep(batch["id"], timeout=30)
        for batch in self.get("/api/sweeps?limit=10000"):
            status, body = self.call("DELETE", f"/api/sweeps/{batch['id']}")
            assert status == 200, (batch["id"], status, body)
        http("DELETE", self.base + "/api/runs")


@pytest.fixture
def seed(server):
    """A :class:`Seed` on a clean database (runs and sweeps), cleaned again afterwards."""
    s = Seed(server)
    s.clean()
    yield s
    s.clean()


def brute_force_front(points, dir_x, dir_y):
    """Reference Pareto front (O(n^2)): ids of points no other point dominates."""
    def better_eq(a, b, d):
        return a >= b if d == "maximize" else a <= b

    def better(a, b, d):
        return a > b if d == "maximize" else a < b

    front = []
    for pid, x, y in points:
        dominated = any(
            better_eq(x2, x, dir_x) and better_eq(y2, y, dir_y) and (better(x2, x, dir_x) or better(y2, y, dir_y))
            for qid, x2, y2 in points if qid != pid
        )
        if not dominated:
            front.append(pid)
    return front
