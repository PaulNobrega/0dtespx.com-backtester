"""Headless UI tests for the strategy builder, code view and sweep ranges.

Runs the real frontend in Chromium against a private mock-mode backend
(``USE_MOCK=true``, temporary database, free port or ``UI_TEST_PORT``), so
nothing touches the live platform or the main database. The library is the
canonical schema 2.0 file imported as a whole (provenance included) plus a
few hand-made rows; every request reaches the real backend.

Rows the import would refuse or canonicalise (stored before STRUCTURE was
mandatory, the legacy USE_TRAILING_STOP toggle, off-list enum spellings) are
written straight into the server's database by the test that needs them
(:func:`legacy_rows`) and removed again afterwards.

Two ``page.route`` stubs remain: ``test_structure_dropdown_uses_stubbed_map``
answers /api/signals with a narrower ``model_structures`` map, because in the
merged backend every offered entry model allows every structure; and
``test_backend_answers_are_mapped_to_the_fields`` answers the builder's
duplicate pre-check (GET /api/strategies) with an empty list once, so the
real POST reaches the backend's 409 (another tab saving the same ID between
the check and the save cannot be timed otherwise).

Run explicitly (the default suite ignores tests/e2e):
    python -m pytest tests/e2e/test_ui_builder.py -q -p no:cacheprovider

Skips cleanly when Playwright or its Chromium build is not installed.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import sqlite3
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ui_harness import CALENDAR_HEADS_UP_DAYS_LEFT  # noqa: E402
from ui_harness import Seed, mock_server, mock_server_env, pick_strategies  # noqa: E402,F401

READY = (
    "strategyUI.strategies.length > 0"
    " && document.getElementById('sbSignalType').options.length > 1"
)


# ---------------------------------------------------------------------------
# Fixtures: private mock server + browser
# ---------------------------------------------------------------------------


def _free_port() -> int:
    """UI_TEST_PORT when set (a port assigned to this run), else any free port."""
    if os.environ.get("UI_TEST_PORT"):
        return int(os.environ["UI_TEST_PORT"])
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _http(method: str, url: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as resp:
        text = resp.read().decode()
        return json.loads(text) if text else None


#: Hand-made rows covering the open/save invariants. Each one must stay a valid
#: definition for the generator (it is imported, opened and re-saved), so they
#: use only entry models and gates the 0dtespx platform supports: no gex/beta
#: model and no IV-rank gate (rejected by the generator after the gen-lane fixes).
EXTRA_STRATEGIES = [
    {
        "name": "Fixture legacy trailing",
        "strategy_id": "fx_legacy_trail",
        "signal_type": "time",
        "parameters": {
            "STRUCTURE": "pcs", "ENTRY_TIME_START": "09:31", "ENTRY_TIME_END": "09:36",
            "SHORT_PUT_DELTA": 0.1, "LONG_PUT_VALUE": 5, "SPREAD_WIDTH": 5.0,
            "USE_TRAILING_STOP": True, "ARM_PCT": 40, "TRAIL_PCT": 50,
            "PROFIT_TARGET_PCT": 50, "STOP_LOSS_PCT": 290,
        },
    },
    {
        "name": "Fixture IV gates",
        "strategy_id": "fx_iv_gates",
        "signal_type": "iv",
        "parameters": {
            "STRUCTURE": "pcs", "VIX_MIN": 12, "VIX_MAX": 25,
            "SHORT_PUT_DELTA": 0.15, "PROFIT_TARGET_PCT": 50, "STOP_LOSS_PCT": 200,
        },
    },
    {
        "name": "Fixture trend gates",
        "strategy_id": "fx_trend_gates",
        "signal_type": "trend",
        "parameters": {
            "STRUCTURE": "ic", "EMA_ENABLED": True, "EMA_LENGTH": 34, "EMA_PRICE_MODE": "PRICE_ABOVE_EMA",
            "SHORT_PUT_DELTA": 0.1, "SHORT_CALL_DELTA": 0.1,
        },
    },
    {
        "name": "Fixture ORB custom",
        "strategy_id": "fx_orb_custom",
        "signal_type": "orb",
        "parameters": {
            "STRUCTURE": "pcs", "ORB_RANGE_END": "10:15", "ORB_DIRECTION": "UP",
            "ORB_PADDING_PCT": 0.05, "VIX_MIN": 12, "VIX_MAX": 20,
            "SHORT_PUT_DELTA": 0.2, "STOP_LOSS_PCT": 290, "DAYS_OF_WEEK": ["Monday", "Wednesday"],
        },
    },
]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    # mock client, temporary database and market data directory (mock_server_env); a port
    # another server already holds is refused before anything is imported (mock_server).
    with mock_server(tmp_path_factory.mktemp("ui_mock"), _free_port()) as srv:
        base = srv["base"]
        # The canonical file as a whole (schema_version, excluded, provenance),
        # the way the UI's Import button sends it, then the hand-made rows.
        library = json.loads((ROOT / "samples" / "strategies_import.json").read_text(encoding="utf-8"))
        result = _http("POST", base + "/api/strategies/import", library)
        assert result["failed"] == 0, result["errors"][:5]
        # Every canonical definition (81), the bundled-data ones included (bundled market data is always on).
        assert result["imported"] == len(library["strategies"]), result
        extra = _http("POST", base + "/api/strategies/import", {"strategies": EXTRA_STRATEGIES})
        stored = {s["strategy_id"] for s in _http("GET", base + "/api/strategies")}
        missing = [r["strategy_id"] for r in EXTRA_STRATEGIES if r["strategy_id"] not in stored]
        assert not missing, f"fixture rows rejected by the backend: {missing}: {extra['errors']}"
        yield {"base": base, "db": srv["db"], "import_errors": result["errors"] + extra["errors"]}


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch()
        except Exception as exc:  # Chromium build not installed
            pytest.skip(f"Chromium is not available for Playwright: {exc}")
        yield b
        b.close()


class Page:
    """A page plus the console errors it produced."""

    def __init__(self, page, errors):
        self.page = page
        self.errors = errors


@pytest.fixture
def ui(server, browser):
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))

    # No external network: CDN fonts get an empty answer (offline-like). Plotly
    # is vendored and comes from the backend, like every other request to it.
    def _external(route):
        url = route.request.url
        if url.startswith(server["base"]):
            route.continue_()
        else:
            route.fulfill(status=200, body="", content_type="text/plain")

    page.route("**/*", _external)
    wrapper = Page(page, errors)
    yield wrapper
    context.close()
    assert not errors, f"console errors: {errors}"


@contextlib.contextmanager
def legacy_rows(server, rows: list[dict]):
    """Store ``rows`` as they were saved by older versions (no import checks).

    Written with ``Database.save_strategies``, which neither validates nor
    canonicalises; yields ``{strategy_id: uuid}`` and deletes the rows after.
    """
    from backend.database import Database

    db = Database(Path(server["db"]))
    saved = db.save_strategies([{
        "strategy_id": r["strategy_id"], "name": r["name"], "signal_type": r["signal_type"],
        "signal_config": r["parameters"], "starlark_code": "", "source": r.get("source"),
        "unsupported": r.get("unsupported"), "notes": r.get("notes"),
    } for r in rows])
    ids = {r["strategy_id"]: uuid for r, (uuid, _created) in zip(rows, saved)}
    try:
        yield ids
    finally:
        for uuid in ids.values():
            try:
                _http("DELETE", server["base"] + f"/api/strategies/{uuid}")
            except urllib.error.HTTPError:
                pass
        db.close()


def load(ui: Page, server, path: str = "/"):
    ui.page.goto(server["base"] + path, wait_until="domcontentloaded")
    ui.page.wait_for_function(READY, timeout=30000)


def strategies(ui: Page) -> list[dict]:
    return ui.page.evaluate("strategyUI.strategies")


def stored_rows(db: Path) -> dict:
    con = sqlite3.connect(str(db))
    try:
        return {r[0]: r[1:] for r in con.execute(
            "select strategy_id, name, signal_type, signal_config_json from strategies")}
    finally:
        con.close()


def by_id(ui: Page, strategy_id: str) -> dict:
    return next(s for s in strategies(ui) if s["strategy_id"] == strategy_id)


def wait_closed(ui: Page, modal: str = "strategyBuilderModal"):
    ui.page.wait_for_function(
        f"document.getElementById('{modal}').style.display === 'none'", timeout=15000)


def alert_text(ui: Page) -> str:
    ui.page.wait_for_function("document.getElementById('alertModal').style.display === 'block'")
    text = ui.page.inner_text("#alertMessage")
    ui.page.click("#alertOkBtn")
    return text


# ---------------------------------------------------------------------------
# Opening / saving never changes a strategy (UI-1, UI-V1, ORB-9, UI-15, B-1)
# ---------------------------------------------------------------------------


def test_opening_every_strategy_keeps_every_saved_value(ui, server):
    load(ui, server)
    diffs = ui.page.evaluate("""() => {
        const out = [];
        for (const s of strategyUI.strategies) {
            strategyUI.openBuilder(s.id);
            const sent = strategyUI.collectBuilderParams();
            const a = JSON.stringify(Object.keys(sent).sort().map(k => [k, sent[k]]));
            const b = JSON.stringify(Object.keys(s.parameters).sort().map(k => [k, s.parameters[k]]));
            if (a !== b) out.push(s.strategy_id);
            strategyUI.closeBuilder();
        }
        return out;
    }""")
    assert diffs == []


def test_edit_shows_saved_values_not_model_defaults(ui, server):
    load(ui, server)
    row = by_id(ui, "fx_orb_custom")
    ui.page.evaluate("(u) => strategyUI.openBuilder(u)", row["id"])
    shown = ui.page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('#paramEditor .param-value')]
        .map(el => [el.dataset.param, el.value]))""")
    assert shown["ORB_RANGE_END"] == "10:15"
    assert shown["ORB_DIRECTION"] == "UP"
    assert shown["ORB_PADDING_PCT"] == "0.05"
    assert shown["VIX_MIN"] == "12" and shown["VIX_MAX"] == "20"
    assert "ORB_CANDLE_MINUTES" not in shown  # model default not injected
    # The saved entry model is shown and locked (the backend keeps it on update).
    assert ui.page.evaluate("document.getElementById('sbSignalType').value") == "orb"
    assert ui.page.evaluate("document.getElementById('sbSignalType').disabled") is True
    assert ui.page.evaluate("document.getElementById('sbStructure').value") == "pcs"


def test_every_select_displays_the_value_it_holds(ui, server):
    load(ui, server)
    bad = ui.page.evaluate("""() => {
        const out = [];
        for (const s of strategyUI.strategies) {
            strategyUI.openBuilder(s.id);
            document.querySelectorAll('#paramEditor select.param-value').forEach(sel => {
                const name = sel.dataset.param;
                if (!(name in strategyUI._builderValues)) return;   // legacy EXIT_METHOD row
                const held = strategyUI._builderValues[name];
                const shown = sel.value;
                const ok = typeof held === 'boolean'
                    ? shown === String(held)
                    : String(held).toLowerCase() === shown.toLowerCase();
                if (!ok) out.push([s.strategy_id, name, held, shown]);
            });
            strategyUI.closeBuilder();
        }
        return out;
    }""")
    assert bad == []


def test_unmodified_save_is_byte_identical_for_every_strategy(ui, server):
    load(ui, server)
    before = stored_rows(server["db"])
    rows = ui.page.evaluate("strategyUI.strategies.map(s => [s.id, s.strategy_id])")
    rejected = {}
    for uuid, sid in rows:
        ui.page.evaluate("(u) => strategyUI.openBuilder(u)", uuid)
        with ui.page.expect_response(lambda r: r.request.method == "PUT") as resp:
            ui.page.click("#strategyBuilderForm button[type=submit]")
        if resp.value.ok:
            wait_closed(ui)
        else:  # the backend refused the stored values; nothing may change either way
            rejected[sid] = alert_text(ui)
            ui.page.evaluate("strategyUI.closeBuilder()")
            ui.errors[:] = [e for e in ui.errors if "status of 4" not in e]
    ui.page.wait_for_timeout(300)
    after = stored_rows(server["db"])
    changed = {k: (before[k][2], after[k][2]) for k in before if before[k] != after[k]}
    assert not changed, list(changed.items())[:3]
    assert not rejected, rejected
    # Integral floats survive the JavaScript round trip (5.0 stays 5.0).
    assert '"SPREAD_WIDTH": 5.0' in after["fx_legacy_trail"][2]


def test_legacy_use_trailing_stop_loads_as_trailing_profit(ui, server):
    # The import canonicalises the toggle (backend): EXIT_METHOD replaces it.
    imported = next(r for r in _http("GET", server["base"] + "/api/strategies") if r["strategy_id"] == "fx_legacy_trail")
    assert imported["parameters"]["EXIT_METHOD"] == "trailing_profit"
    assert "USE_TRAILING_STOP" not in imported["parameters"]
    # A row stored before that still carries the toggle: the builder reads it.
    legacy = dict(EXTRA_STRATEGIES[0], strategy_id="fx_legacy_toggle", name="Fixture legacy toggle")
    with legacy_rows(server, [legacy]) as ids:
        load(ui, server)
        ui.page.evaluate("(u) => strategyUI.openBuilder(u)", ids["fx_legacy_toggle"])
        assert ui.page.evaluate(
            "document.querySelector('.param-row[data-param=EXIT_METHOD] select').value") == "trailing_profit"
        shown = ui.page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('#paramEditor .param-value')]
            .map(el => [el.dataset.param, el.value]))""")
        assert shown["ARM_PCT"] == "40" and shown["TRAIL_PCT"] == "50"
        assert shown["ENTRY_TIME_START"] == "09:31" and shown["ENTRY_TIME_END"] == "09:36"
        sent = ui.page.evaluate("strategyUI.collectBuilderParams()")
        assert sent["USE_TRAILING_STOP"] is True and sent["ARM_PCT"] == 40 and "EXIT_METHOD" not in sent
        # Choosing a method explicitly stores EXIT_METHOD and drops only the toggle.
        ui.page.select_option(".param-row[data-param=EXIT_METHOD] select", "trailing_profit")
        ui.page.select_option(".param-row[data-param=EXIT_METHOD] select", "trailing_stop")
        sent = ui.page.evaluate("strategyUI.collectBuilderParams()")
        assert sent["EXIT_METHOD"] == "trailing_stop" and "USE_TRAILING_STOP" not in sent
        assert "ARM_PCT" not in sent and sent["TRAIL_PCT"] == 50
        ui.page.evaluate("strategyUI.closeBuilder()")


def test_saved_entry_gates_survive_open_and_save(ui, server):
    load(ui, server)
    for sid, keys in (("fx_iv_gates", ["VIX_MIN", "VIX_MAX"]),
                      ("fx_trend_gates", ["EMA_ENABLED", "EMA_LENGTH", "EMA_PRICE_MODE"])):
        row = by_id(ui, sid)
        ui.page.evaluate("(u) => strategyUI.openBuilder(u)", row["id"])
        sent = ui.page.evaluate("strategyUI.collectBuilderParams()")
        for key in keys:
            assert sent[key] == row["parameters"][key], (sid, key)
        ui.page.click("#strategyBuilderForm button[type=submit]")
        wait_closed(ui)
        ui.page.wait_for_function("(id) => strategyUI.strategies.some(s => s.strategy_id === id)", arg=sid)
    code = _http("GET", server["base"] + f"/api/strategies/{by_id(ui, 'fx_iv_gates')['id']}")["starlark_code"]
    assert "VIX_MIN" in code


def test_row_without_structure_cannot_be_saved_silently_as_pcs(ui, server):
    row = {"name": "No structure", "strategy_id": "no_structure", "signal_type": "time_entry",
           "parameters": {"SHORT_PUT_DELTA": 0.2}}
    puts = []
    ui.page.on("request", lambda r: puts.append(r.post_data) if r.method == "PUT" else None)
    with legacy_rows(server, [row]) as ids:
        load(ui, server)
        ui.page.evaluate("(u) => strategyUI.openBuilder(u)", ids["no_structure"])
        assert ui.page.evaluate("document.getElementById('sbStructure').value") == ""
        # time_entry is shown as its alias target, and kept as saved.
        assert ui.page.evaluate("document.getElementById('sbSignalType').value") == "time"
        assert "alias" in ui.page.inner_text("#builderNotices")
        ui.page.click("#strategyBuilderForm button[type=submit]")
        assert "structure" in alert_text(ui).lower()
        assert puts == []
        ui.page.select_option("#sbStructure", "pcs")
        ui.page.click("#strategyBuilderForm button[type=submit]")
        wait_closed(ui)
        body = json.loads(puts[0])
        assert body["signal_type"] == "time_entry"
        assert body["parameters"]["STRUCTURE"] == "pcs" and body["parameters"]["SHORT_PUT_DELTA"] == 0.2
        stored = _http("GET", server["base"] + f"/api/strategies/{ids['no_structure']}")
        assert stored["parameters"]["STRUCTURE"] == "pcs" and stored["signal_type"] == "time_entry"


#: Parameters that size a wing for the whole structure (a saved one is never overridden).
SHARED_WING_PARAMS = {"SPREAD_WIDTH", "SPREAD_WIDTH_PCT", "WING_WIDTH", "STRANGLE_LONG_METHOD", "STRANGLE_LONG_VALUE"}


def _rows_without_structure() -> tuple[list[dict], dict]:
    """Library rows as stored before STRUCTURE was mandatory: STRUCTURE removed, nothing else changed.

    Returns the rows to store with :func:`legacy_rows` (IDs prefixed ``legacy_``
    so the imported library rows stay as they are) and each row's original
    STRUCTURE (None for the raw rows that never had one). Two hand-made raw
    rows (a short leg without its wing; a short leg sized by SPREAD_WIDTH) come
    first, so the check does not depend on the library still having
    incomplete rows.
    """
    library = json.loads((ROOT / "samples" / "strategies_import.json").read_text(encoding="utf-8"))
    rows = [
        {"name": "Fixture raw short put", "strategy_id": "fx_raw_short_put", "signal_type": "time",
         "parameters": {"ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "10:00", "SHORT_PUT_DELTA": 0.2,
                        "PROFIT_TARGET_PCT": 50}},
        {"name": "Fixture raw call width", "strategy_id": "fx_raw_call_width", "signal_type": "time",
         "parameters": {"ENTRY_TIME_START": "09:45", "ENTRY_TIME_END": "10:00", "SHORT_CALL_DELTA": 0.15,
                        "SPREAD_WIDTH": 10}},
    ] + list(library["strategies"] if isinstance(library, dict) else library)
    out, originals = [], {}
    for row in rows:
        params = dict(row.get("parameters") or {})
        sid = f"legacy_{row['strategy_id']}"
        originals[sid] = params.pop("STRUCTURE", None)
        out.append({"name": row["name"], "strategy_id": sid,
                    "signal_type": row.get("signal_type") or "time", "parameters": params})
    return out, originals


def _catalog_defs(server) -> dict:
    catalog = _http("GET", server["base"] + "/api/params/catalog")
    return catalog.get("builder_definitions") or catalog.get("definitions")


def test_choosing_a_structure_for_a_saved_row_adds_only_missing_legs(ui, server):
    """UI-1 / B-1 / CONTRACT 3: no exit or risk parameter appears, every addition is listed."""
    rows, originals = _rows_without_structure()
    puts = []
    ui.page.on("request", lambda r: puts.append(json.loads(r.post_data)) if r.method == "PUT" else None)
    with legacy_rows(server, rows) as ids:
        load(ui, server)
        defs = _catalog_defs(server)
        labels = ui.page.evaluate("(ns) => Object.fromEntries(ns.map(n => [n, strategyUI.messageLabel(n)]))", sorted(defs))
        report = ui.page.evaluate("""([originals, uuids]) => {
            const out = [];
            for (const s of strategyUI.strategies.filter(x => uuids.includes(x.id))) {
                strategyUI.openBuilder(s.id);
                const warned = document.getElementById('builderNotices').innerText;
                const sel = document.getElementById('sbStructure');
                const allowed = [...sel.options].map(o => o.value).filter(Boolean);
                const p = s.parameters;
                const guess = originals[s.strategy_id]
                    || ('SHORT_CALL_DELTA' in p && !('SHORT_PUT_DELTA' in p) ? 'ccs' : 'pcs');
                const pick = allowed.includes(guess) ? guess : allowed[0];
                sel.value = pick;
                sel.dispatchEvent(new Event('change'));
                out.push({ id: s.strategy_id, pick, before: p, sent: strategyUI.builderDefinition().parameters,
                           warned, notices: document.getElementById('builderNotices').innerText,
                           legs: StrategyUI.structureLegParams(pick) });
                strategyUI.closeBuilder();
            }
            return out;
        }""", [originals, list(ids.values())])
        assert len(report) == len(rows) >= 20
        raw = [r for r in report if originals[r["id"]] is None]
        with_additions = 0
        for r in report:
            before, sent = r["before"], r["sent"]
            assert "no option structure saved" in r["warned"], r["id"]
            assert "no option structure saved" not in r["notices"], (r["id"], r["notices"])  # UI-22
            assert sent["STRUCTURE"] == r["pick"]
            assert {k: sent.get(k) for k in before} == before, r["id"]  # every saved value kept
            added = set(sent) - set(before) - {"STRUCTURE"}
            assert added <= set(r["legs"]), (r["id"], added)
            exits = {k for k in added if (defs.get(k) or {}).get("group") == "exit"}
            assert not exits and not added & {"SHORT_DELTA_STOP", "MAX_SPREAD_WIDTH"}, (r["id"], added)
            if SHARED_WING_PARAMS & set(before):
                assert not {k for k in added if k.startswith("LONG_")}, (r["id"], added)  # saved width wins
            for k in added:
                # Listed by its catalog label (no NAME), with its value in words.
                assert f"{labels[k]} = " in r["notices"], (r["id"], k, r["notices"])
            assert not re.search(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", r["notices"]), r["notices"]
            assert "No exit or risk parameter was added" in r["notices"]
            with_additions += bool(added)
        assert raw or not any(v is None for v in originals.values())
        assert with_additions, "the check never saw a row with a missing leg"

        # The save path of such a row (real PUT): refused until a structure is
        # chosen, then exactly the saved values + STRUCTURE + the listed legs
        # are sent, and the backend stores them.
        sample = [r for r in report if r["id"] in {x["id"] for x in raw}][:3] or report[:3]
        # Each row once: a raw row can also be the shared-wing one (library order
        # varies), and a second pass would save a row that already has a structure.
        sample += [r for r in report if SHARED_WING_PARAMS & set(r["before"]) and r not in sample][:1]
        for r in sample:
            row = next(x for x in rows if x["strategy_id"] == r["id"])
            uuid = ids[r["id"]]
            ui.page.evaluate("(u) => strategyUI.openBuilder(u)", uuid)
            ui.page.click("#strategyBuilderForm button[type=submit]")
            assert "structure" in alert_text(ui).lower()
            assert puts == [], r["id"]
            ui.page.select_option("#sbStructure", r["pick"])
            with ui.page.expect_response(lambda resp: resp.request.method == "PUT") as resp:
                ui.page.click("#strategyBuilderForm button[type=submit]")
            assert resp.value.ok, (r["id"], resp.value.text())
            wait_closed(ui)
            body = puts.pop()
            assert body["signal_type"] == row["signal_type"]
            assert body["parameters"] == r["sent"], r["id"]
            stored = _http("GET", server["base"] + f"/api/strategies/{uuid}")["parameters"]
            assert stored["STRUCTURE"] == r["pick"], (r["id"], stored)


def test_structure_change_on_a_saved_row_is_listed_and_reversible(ui, server):
    load(ui, server)
    row = by_id(ui, "fx_legacy_trail")  # pcs, SHORT_PUT_DELTA 0.1, LONG_PUT_VALUE 5, SPREAD_WIDTH 5.0
    ui.page.evaluate("(u) => strategyUI.openBuilder(u)", row["id"])
    ui.page.select_option("#sbStructure", "ccs")
    values = ui.page.evaluate("strategyUI._builderValues")
    assert "SHORT_PUT_DELTA" not in values and "LONG_PUT_VALUE" not in values
    assert "SHORT_CALL_DELTA" in values
    # SPREAD_WIDTH already sizes the call wing: no per-leg value is added over it.
    assert "LONG_CALL_VALUE" not in values and "LONG_CALL_METHOD" not in values
    notice = ui.page.inner_text("#builderNotices")
    label = lambda n: ui.page.evaluate("(n) => strategyUI.messageLabel(n)", n)  # noqa: E731
    assert "Structure changed" in notice and f"Removed {label('SHORT_PUT_DELTA')}" in notice, notice
    assert f"{label('SHORT_CALL_DELTA')} = " in notice and "SHORT_" not in notice, notice
    # Back to the saved structure: the saved legs come back as saved, nothing else stays.
    ui.page.select_option("#sbStructure", "pcs")
    sent = ui.page.evaluate("strategyUI.builderDefinition().parameters")
    assert sent == row["parameters"]
    restored = ui.page.inner_text("#builderNotices")
    assert f"Restored the saved {label('SHORT_PUT_DELTA')} = 0.1" in restored, restored
    assert not ui.page.evaluate("strategyUI.hasUnsavedBuilderChanges()")


def test_new_strategy_structures_add_legs_but_no_exit_parameter(ui, server):
    load(ui, server)
    defs = _catalog_defs(server)
    _new(ui, "time")
    allowed = ui.page.evaluate("[...document.querySelectorAll('#sbStructure option')].map(o => o.value).filter(Boolean)")
    assert "pcs" in allowed
    base = set(ui.page.evaluate("Object.keys(strategyUI._builderValues)"))
    ui.page.evaluate("strategyUI.closeBuilder()")
    for structure in allowed:
        _new(ui, "time", structure)
        values = ui.page.evaluate("strategyUI._builderValues")
        legs = set(ui.page.evaluate("(s) => StrategyUI.structureLegParams(s)", structure))
        added = set(values) - base - {"STRUCTURE"}
        assert added <= legs, (structure, added)
        assert not {k for k in added if (defs.get(k) or {}).get("group") == "exit"}, structure
        assert "SHORT_DELTA_STOP" not in values and "MAX_SPREAD_WIDTH" not in values, structure
        ui.page.evaluate("strategyUI.closeBuilder()")
    _new(ui, "time", "pcs")
    values = ui.page.evaluate("strategyUI._builderValues")
    assert {"SHORT_PUT_DELTA", "LONG_PUT_METHOD", "LONG_PUT_VALUE"} <= set(values)
    # Switching structure drops the old legs and lists the change.
    ui.page.select_option("#sbStructure", "ccs")
    values = ui.page.evaluate("strategyUI._builderValues")
    assert "SHORT_PUT_DELTA" not in values and "LONG_PUT_VALUE" not in values and "SHORT_CALL_DELTA" in values
    notice = ui.page.inner_text("#builderNotices")
    put, call = ui.page.evaluate("['SHORT_PUT_DELTA', 'SHORT_CALL_DELTA'].map(n => strategyUI.messageLabel(n))")
    assert "Structure changed" in notice and f"Removed {put}" in notice and f"{call} = " in notice, notice
    assert "SHORT_PUT_DELTA" not in notice and "SHORT_CALL_DELTA" not in notice, notice


def test_case_variant_enum_is_displayed_and_kept(ui, server):
    row = {"name": "Enum case", "strategy_id": "enum_case", "signal_type": "trend",
           "parameters": {"STRUCTURE": "pcs", "TREND_DIRECTION": "BOTH", "EMA_PRICE_MODE": "SIDEWAYS"}}
    with legacy_rows(server, [row]) as ids:
        load(ui, server)
        ui.page.evaluate("(u) => strategyUI.openBuilder(u)", ids["enum_case"])
        trend = ui.page.locator(".param-row[data-param=TREND_DIRECTION] select")
        assert trend.input_value() == _catalog_option(server, "TREND_DIRECTION", "both")
        mode = ui.page.locator(".param-row[data-param=EMA_PRICE_MODE] select")
        # An off-list value is shown as itself (marked), never as the first option.
        assert mode.input_value() == "SIDEWAYS"
        assert "not a valid option" in mode.locator("option:checked").inner_text()
        sent = ui.page.evaluate("strategyUI.collectBuilderParams()")
        assert sent["TREND_DIRECTION"] == "BOTH" and sent["EMA_PRICE_MODE"] == "SIDEWAYS"
        ui.page.evaluate("strategyUI.closeBuilder()")


# ---------------------------------------------------------------------------
# New strategies: models, structures, gates, categories (UI-10/11/21/22, B-2/5/6)
# ---------------------------------------------------------------------------


def _new(ui: Page, model: str, structure: str | None = None):
    ui.page.evaluate("strategyUI.openBuilder(null)")
    ui.page.select_option("#sbSignalType", model)
    if structure:
        ui.page.select_option("#sbStructure", structure)


def _catalog_option(server, name: str, value: str) -> str:
    catalog = _http("GET", server["base"] + "/api/params/catalog")
    defs = catalog.get("builder_definitions") or catalog.get("definitions")
    return next(o for o in defs[name]["options"] if str(o).lower() == value.lower())


def _model_defaults(server, model: str) -> dict:
    signals = _http("GET", server["base"] + "/api/signals")
    return next(m for m in signals["entry_models"] if m["key"] == model)["defaults"]


def _is_flag(name: str, value) -> bool:
    """An entry model's enable flag (ORB_ENABLED, EMA_ENABLED, ENABLE_LOWER...)."""
    return isinstance(value, bool) and (name.endswith("_ENABLED") or name.startswith("ENABLE_"))


def test_trend_model_seeds_canonical_enum_and_validates(ui, server):
    load(ui, server)
    _new(ui, "trend", "pcs")
    defs = _catalog_defs(server)
    defaults = _model_defaults(server, "trend")
    enums = {k: v for k, v in defaults.items() if isinstance(v, str) and (defs.get(k) or {}).get("options")}
    assert enums, "the trend model seeds no enum parameter"
    values = ui.page.evaluate("strategyUI._builderValues")
    for key, default in enums.items():
        # Seeded in the catalog's canonical spelling, whatever case the model default uses.
        canonical = _catalog_option(server, key, default)
        assert values[key] == canonical, key
        assert ui.page.locator(f".param-row[data-param={key}] select").input_value() == canonical, key
    ui.page.click("#validateStrategyBtn")
    ui.page.wait_for_function("!/Validating/.test(document.getElementById('validationResult').innerText)")
    text = ui.page.inner_text("#validationResult")
    assert "invalid value" not in text.lower(), text
    assert "Mock check only" in text  # UI-27: mock validation is labelled as such


def test_changing_entry_model_handles_previous_params(ui, server):
    load(ui, server)
    _new(ui, "orb")
    ui.page.fill(".param-row[data-param=ORB_RANGE_END] input", "11:00")
    ui.page.dispatch_event(".param-row[data-param=ORB_RANGE_END] input", "change")
    ui.page.select_option("#sbSignalType", "orb_fade")
    values = ui.page.evaluate("strategyUI._builderValues")
    assert values["ORB_RANGE_END"] == "11:00"          # shared and edited: kept
    assert "ORB_FADE_PCT" in values                     # new model seeded
    assert "ORB_PADDING_PCT" not in values               # orb-only param removed
    ui.page.select_option("#sbSignalType", "time")
    values = ui.page.evaluate("strategyUI._builderValues")
    assert not [k for k in values if k.startswith("ORB_")]
    notice = ui.page.inner_text("#builderNotices")
    fade = ui.page.evaluate("strategyUI.messageLabel('ORB_FADE_PCT')")
    assert "Removed the previous model's settings" in notice and fade in notice, notice
    assert "ORB_FADE_PCT" not in notice, notice  # the label, not the name


def test_every_entry_model_seeds_exactly_its_backend_defaults(ui, server):
    """Expected rows come from /api/signals alone (models without defaults seed nothing)."""
    signals = _http("GET", server["base"] + "/api/signals")
    load(ui, server)
    offered = ui.page.evaluate("[...document.querySelectorAll('#sbSignalType option')].filter(o => !o.disabled).map(o => o.value)")
    # Models the platform cannot run (available=false) are listed but cannot be chosen.
    disabled = ui.page.evaluate("[...document.querySelectorAll('#sbSignalType option')].filter(o => o.disabled).map(o => o.value)")
    assert sorted(disabled) == sorted(m["key"] for m in signals["entry_models"] if m.get("available") is False), disabled
    # The base template every new strategy gets (fixed-time entry window included).
    _new(ui, "time")
    template = set(ui.page.evaluate("Object.keys(strategyUI._builderValues)"))
    ui.page.evaluate("strategyUI.closeBuilder()")
    seeded_models = 0
    for model in signals["entry_models"]:
        key, defaults = model["key"], model.get("defaults") or {}
        if key not in offered:
            continue
        _new(ui, key)
        rows = ui.page.evaluate("[...document.querySelectorAll('#paramEditor .param-row')].map(r => r.dataset.param)")
        values = ui.page.evaluate("strategyUI._builderValues")
        assert "STRUCTURE" not in values, key  # never a default structure
        assert set(values) - template - set(defaults) == set(), (key, set(values) - template - set(defaults))
        for name, default in defaults.items():
            assert name in rows, (key, name)
            if isinstance(default, (int, float)) and not isinstance(default, bool):
                assert values[name] == pytest.approx(default), (key, name)
            else:
                assert str(values[name]).lower() == str(default).lower(), (key, name)
        allowed = (signals.get("model_structures") or {}).get(key)
        if allowed == []:  # a model the platform cannot run offers no structure
            assert ui.page.evaluate(
                "[...document.querySelectorAll('#sbStructure option')].map(o => o.value).filter(Boolean)") == []
        seeded_models += bool(defaults)
        ui.page.evaluate("strategyUI.closeBuilder()")
    assert seeded_models >= 3


def test_inactive_gate_is_flagged(ui, server):
    load(ui, server)
    _new(ui, "iv")
    neutral = ui.page.evaluate("StrategyUI.NEUTRAL_GATE_VALUES")
    for key in _model_defaults(server, "iv"):
        if key in neutral:
            ui.page.fill(f".param-row[data-param={key}] input", str(neutral[key]))
            ui.page.dispatch_event(f".param-row[data-param={key}] input", "change")
    hint = ui.page.inner_text("#builderGateHint")
    assert "no-gate value" in hint
    # iv is defined by its gate (needs_gate in /api/signals): the backend refuses it like this.
    assert "backend refuses this definition" in hint, hint
    ui.page.fill(".param-row[data-param=VIX_MIN] input", "12")
    ui.page.dispatch_event(".param-row[data-param=VIX_MIN] input", "change")
    assert ui.page.inner_text("#builderGateHint").strip() == ""
    # A model with enable flags (from /api/signals): all flags off = switched off.
    signals = _http("GET", server["base"] + "/api/signals")
    model = next(m for m in signals["entry_models"] if m["key"] != "time"
                 and any(_is_flag(k, v) for k, v in (m.get("defaults") or {}).items()))
    flags = [k for k, v in model["defaults"].items() if _is_flag(k, v)]
    _new(ui, model["key"])
    assert ui.page.inner_text("#builderGateHint").strip() == ""
    for flag in flags:
        ui.page.select_option(f".param-row[data-param={flag}] select", "false")
    assert "switched off" in ui.page.inner_text("#builderGateHint"), model["key"]
    ui.page.select_option(f".param-row[data-param={flags[0]}] select", "true")
    assert ui.page.inner_text("#builderGateHint").strip() == ""


def test_structure_dropdown_follows_model_structures(ui, server):
    load(ui, server)
    signals = _http("GET", server["base"] + "/api/signals")
    catalog = _http("GET", server["base"] + "/api/params/catalog")
    defs = catalog.get("builder_definitions") or catalog.get("definitions")
    buildable = set(defs["STRUCTURE"]["options"])
    models = ui.page.evaluate("[...document.querySelectorAll('#sbSignalType option')].filter(o => !o.disabled).map(o => o.value)")
    checked = 0
    for model, allowed in signals["model_structures"].items():
        if model not in models:
            continue
        checked += 1
        ui.page.evaluate("strategyUI.openBuilder(null)")
        ui.page.select_option("#sbSignalType", model)
        offered = ui.page.evaluate("[...document.querySelectorAll('#sbStructure option')].map(o => o.value).filter(Boolean)")
        assert offered == [s for s in dict.fromkeys(allowed) if s in buildable], model
        ui.page.evaluate("strategyUI.closeBuilder()")
    assert checked >= 5
    # New strategies start without a structure (no silent put credit spread).
    ui.page.click("#addStrategyBtn")
    assert ui.page.evaluate("document.getElementById('sbStructure').value") == ""


def test_structure_dropdown_uses_stubbed_map(ui, server):
    """STUB (kept): a narrower model_structures map. In the merged backend every offered
    entry model allows every structure, so "structure not available for this model"
    cannot be produced with the real /api/signals."""
    real = _http("GET", server["base"] + "/api/signals")
    stub = dict(real)
    stub["model_structures"] = {"time": ["ic", "pcs"], "orb": ["ccs"]}
    ui.page.route("**/api/signals", lambda r: r.fulfill(json=stub))
    load(ui, server)
    _new(ui, "time", "pcs")
    assert ui.page.evaluate("[...document.querySelectorAll('#sbStructure option')].map(o => o.value)") == ["", "ic", "pcs"]
    ui.page.select_option("#sbSignalType", "orb")
    assert ui.page.evaluate("document.getElementById('sbStructure').value") == ""
    assert "not available" in ui.page.inner_text("#builderNotices")
    assert "STRUCTURE" not in ui.page.evaluate("strategyUI._builderValues")


def test_category_rows_stay_editable_when_all_params_are_used(ui, server):
    # The position settings the strategy reads (fees and slippage are the
    # platform's own models: informational, not offered by the menu).
    usable = sorted(n for n, d in _catalog_defs(server).items() if (d.get("group") or "entry") == "position"
                    and d.get("support") == "strategy" and not d.get("deprecated"))
    load(ui, server)
    _new(ui, "time", "pcs")
    while True:
        options = ui.page.evaluate(
            "[...document.querySelectorAll('section[data-category=position] .param-add-select option')].map(o => o.value).filter(Boolean)")
        if not options:
            break
        ui.page.select_option("section[data-category=position] .param-add-select", options[0])
    rows = ui.page.evaluate(
        "[...document.querySelectorAll('section[data-category=position] .param-row')].map(r => r.dataset.param)")
    assert "POSITION_SIZE" in rows and sorted(rows) == usable, (rows, usable)
    assert "in use" in ui.page.inner_text("section[data-category=position]")
    assert ui.page.locator("section[data-category=position] .param-add-select").count() == 0
    assert not ui.page.evaluate("[...document.querySelectorAll('section[data-category=position] .param-row .param-value')]"
                                ".some(c => c.disabled)")  # the rows stay editable
    hint = ui.page.inner_text("section[data-category=position] .param-add-hidden")
    assert "not offered here" in hint and "not used by the generator" in hint, hint


# ---------------------------------------------------------------------------
# IDs, duplicates, import (UI-14)
# ---------------------------------------------------------------------------


def test_new_strategy_with_existing_id_is_refused(ui, server):
    load(ui, server)
    posts = []
    ui.page.on("request", lambda r: posts.append(r.url) if r.method == "POST" and "/import" in r.url else None)
    before = stored_rows(server["db"])["fx_iv_gates"]
    _new(ui, "time", "pcs")
    ui.page.fill("#sbName", "Dup")
    ui.page.fill("#sbStrategyId", "FX_IV_GATES")
    ui.page.click("#strategyBuilderForm button[type=submit]")
    clash = ui.page.evaluate("strategyUI.strategies.find(s => s.strategy_id.toLowerCase() === 'fx_iv_gates')")
    text = alert_text(ui)
    # Names the strategy that holds the ID (no quoted API wording).
    assert text.startswith(f'That Strategy ID is already used by "{clash["name"]}" ({clash["strategy_id"]}).'), text
    assert "open that strategy with Edit" in text and "already exists" not in text, text
    ui.page.fill("#sbStrategyId", "bad id!")
    assert ui.page.evaluate("document.getElementById('sbStrategyId').classList.contains('input-invalid')")
    ui.page.click("#strategyBuilderForm button[type=submit]")
    assert "letters, digits" in alert_text(ui).lower()
    assert posts == []
    assert stored_rows(server["db"])["fx_iv_gates"] == before


def test_import_refuses_bad_ids_and_reports_new_vs_updated(ui, server):
    load(ui, server)
    rows = [
        {"name": "Imp new", "strategy_id": "fx_import_new", "signal_type": "time",
         "parameters": {"STRUCTURE": "pcs"}},
        {"name": "Imp bad", "strategy_id": "x\nINJECTED = 1 +", "signal_type": "time",
         "parameters": {"STRUCTURE": "pcs"}},
        {"name": "Fixture trend gates", "strategy_id": "fx_trend_gates", "signal_type": "trend",
         "parameters": by_id(ui, "fx_trend_gates")["parameters"]},
    ]
    sent = []
    ui.page.on("request", lambda r: sent.append(r.post_data) if r.method == "POST" and "/import" in r.url else None)
    ui.page.evaluate("(rows) => { strategyUI.importStrategyList(rows); }", rows)
    ui.page.wait_for_function("document.getElementById('confirmModal').style.display === 'block'")
    assert "fx_trend_gates" in ui.page.inner_text("#confirmMessage")
    ui.page.click("#confirmOkBtn")
    text = alert_text(ui)
    assert "1 new, 1 updated" in text and "invalid Strategy ID" in text
    body = json.loads(sent[0])
    assert [s["strategy_id"] for s in body["strategies"]] == ["fx_import_new", "fx_trend_gates"]


# ---------------------------------------------------------------------------
# Provenance (ENTRY-9: schema 2.0 source / unsupported / notes) and the import
# summary of the canonical file
# ---------------------------------------------------------------------------


def _canonical() -> dict:
    return json.loads((ROOT / "samples" / "strategies_import.json").read_text(encoding="utf-8"))


def test_library_cards_flag_unsupported_settings(ui, server):
    load(ui, server)
    rows = _http("GET", server["base"] + "/api/strategies")
    flagged = [r for r in rows if r.get("unsupported")]
    assert flagged, "the canonical file lists unsupported settings"
    assert ui.page.locator("#strategyList .badge-unsupported").count() == len(flagged)
    row = max(flagged, key=lambda r: len(r["unsupported"]))
    card = f"#strategyList [data-id='{row['id']}']"
    badge = ui.page.locator(f"{card} .badge-unsupported")
    assert badge.text_content() == f"{len(row['unsupported'])} unsupported"
    title = badge.get_attribute("title")
    assert all(item in title for item in row["unsupported"]), title  # hover lists them
    popover = ui.page.locator(f"{card} .unsupported-popover")
    assert popover.is_hidden() and badge.get_attribute("aria-expanded") == "false"
    badge.click()  # click (or Enter) opens the list as a popover
    assert popover.is_visible() and badge.get_attribute("aria-expanded") == "true"
    n = len(row["unsupported"])
    heading = f"Left out of this definition ({n}): source setting{'' if n == 1 else 's'} it cannot express"
    assert popover.inner_text().startswith(heading), popover.inner_text()
    # Every line, grouped by why it is left out (platform first, then generator).
    assert sorted(popover.locator("li").all_inner_texts()) == sorted(row["unsupported"])
    groups = popover.locator("ul").evaluate_all("uls => uls.map(u => u.dataset.group)")
    assert groups == [g for g in ("platform", "generator", "other")
                      if any((g == "platform" and "not available on the 0dtespx platform" in u)
                             or (g == "generator" and "not supported by this generator" in u)
                             or (g == "other" and "not available on the 0dtespx platform" not in u
                                 and "not supported by this generator" not in u) for u in row["unsupported"])], groups
    ui.page.keyboard.press("Escape")
    assert popover.is_hidden() and badge.get_attribute("aria-expanded") == "false"
    badge.focus()
    ui.page.keyboard.press("Enter")
    assert popover.is_visible()
    ui.page.mouse.click(5, 5)  # a click elsewhere closes it
    assert popover.is_hidden()
    # The card names the source document and section.
    source = row["source"]
    line = ui.page.inner_text(f"{card} .strategy-source")
    assert source["doc"].split("/")[-1] in line, line
    clean = [r for r in rows if not r.get("unsupported")]
    assert ui.page.locator(f"#strategyList [data-id='{clean[0]['id']}'] .badge-unsupported").count() == 0


def test_builder_and_code_view_show_the_source(ui, server):
    load(ui, server)
    rows = _http("GET", server["base"] + "/api/strategies")
    row = next(r for r in rows if r.get("unsupported") and r.get("notes") and isinstance(r.get("source"), dict))
    ui.page.evaluate("(u) => strategyUI.openBuilder(u)", row["id"])
    box = ui.page.locator("#builderProvenance")
    assert box.is_visible()
    text = box.inner_text()
    doc = row["source"]["doc"]
    name = doc.replace("\\", "/").split("/")[-1]
    assert text.startswith(f"Source: {name}"), text
    if name != doc:  # the folder path is only in the tooltip
        assert doc not in text and box.locator(".provenance-doc").get_attribute("title") == doc, text
    n = len(row["unsupported"])
    heading = f"Left out of this definition ({n}): source setting{'' if n == 1 else 's'} it cannot express"
    assert heading in text, text
    assert all(item in text for item in row["unsupported"]) and row["notes"].strip()[:40] in text
    ui.page.evaluate("strategyUI.closeBuilder()")
    # A hand-made row without provenance shows nothing.
    ui.page.evaluate("(u) => strategyUI.openBuilder(u)", by_id(ui, "fx_orb_custom")["id"])
    assert ui.page.locator("#builderProvenance").is_hidden()
    ui.page.evaluate("strategyUI.closeBuilder()")
    ui.page.evaluate("(u) => strategyUI.viewStrategy(u)", row["id"])
    ui.page.wait_for_function("document.getElementById('starlarkModal').style.display === 'block'")
    code_box = ui.page.locator("#starlarkProvenance")
    assert code_box.is_visible() and code_box.inner_text().startswith(f"Source: {name}"), code_box.inner_text()
    assert code_box.locator(".provenance-doc").get_attribute("title") == doc
    assert all(item in code_box.inner_text() for item in row["unsupported"])


def test_importing_the_canonical_file_reports_every_outcome(ui, server):
    """The Import button with samples/strategies_import.json: imported (new / updated),
    skipped, rejected with reasons and excluded by the file, by category, as
    sections; identical generator warnings are grouped and worded for users;
    OK stays in view at 1366x768."""
    data = _canonical()
    total, excluded = len(data["strategies"]), len(data["excluded"])
    load(ui, server)
    ui.page.set_viewport_size({"width": 1366, "height": 768})
    with ui.page.expect_file_chooser() as chooser:
        ui.page.click("#importStrategiesBtn")
    chooser.value.set_files(str(ROOT / "samples" / "strategies_import.json"))
    ui.page.wait_for_function("document.getElementById('confirmModal').style.display === 'block'")
    assert "Continue?" in ui.page.inner_text("#confirmMessage")  # they are already in the library
    with ui.page.expect_response("**/api/strategies/import") as resp:
        ui.page.click("#confirmOkBtn")
    result = resp.value.json()
    sent = json.loads(resp.value.request.post_data)
    assert sent["schema_version"] == data["schema_version"] and len(sent["excluded"]) == excluded
    assert all("source" in r and "parameters" in r for r in sent["strategies"])
    ui.page.wait_for_function("document.getElementById('alertModal').style.display === 'block'")
    # The OK button is in view without scrolling the dialog, however long the report.
    ok_box = ui.page.locator("#alertOkBtn").bounding_box()
    assert ok_box and ok_box["y"] + ok_box["height"] <= 768, ok_box
    sections = ui.page.evaluate(
        "[...document.querySelectorAll('#alertMessage .import-section')].map(d => ({key: d.dataset.section, open: d.open}))")
    text = alert_text(ui)
    assert text.startswith(f"Imported {total} of {total} strategies: {result['created']} new, "
                           f"{result['updated']} updated."), text
    assert result["updated"] == total and "Rejected" not in text and "Skipped" not in text
    cats: dict = {}
    for x in data["excluded"]:
        cats[x["category"]] = cats.get(x["category"], 0) + 1
    # Excluded: one collapsed section whose title carries the counts by category.
    assert {"key": "excluded", "open": False} in sections, sections
    assert f"Excluded by the file (not importable, never sent as strategies): {excluded} (" in text, text
    labels = ui.page.evaluate("Object.fromEntries(Object.keys(StrategyUI.EXCLUDED_CATEGORY_LABELS)"
                              ".map(k => [k, StrategyUI.excludedCategoryLabel(k)]))")
    for cat, n in cats.items():
        assert cat in labels, f"no readable label for the excluded category {cat}"
        assert f"{labels[cat]}: {n}" in text and f"{cat.replace('_', ' ')} {n}" not in text, (cat, text)
    # Generator warnings: one line per distinct warning, with its strategies.
    warned = [r for r in result["results"] if r.get("ok") and r.get("warnings")]
    report = ui.page.evaluate("strategyUI.lastImport")
    if warned:
        assert {"key": "warnings", "open": True} in sections, sections
        assert f"Warnings: {len(warned)} imported strateg" in text, text
        # One line per distinct worded warning; one event kind's calendar
        # heads-ups (each strategy's blackout ends the coverage on another
        # day) are one line that keeps the earliest end and its days left.
        calendar = re.compile(r"^The (.+?) blackout covers only the bundled event dates \((\d{4}-\d{2}-\d{2}) to "
                              r"(\d{4}-\d{2}-\d{2})\), which (?:end in \d+ days?|ended \d+ days? ago)(.*)$", re.S)
        groups: dict = {}
        for r in warned:
            worded = ui.page.evaluate("(ws) => ws.map(w => StrategyUI.userWarning(w))", r["warnings"])
            seen = set()
            for w in dict.fromkeys(worded):
                m = calendar.match(w)
                key = ("calendar", m.group(1), m.group(2), m.group(4)) if m else w
                g = groups.setdefault(key, {"text": w, "end": m.group(3) if m else None, "who": []})
                if m and m.group(3) < g["end"]:
                    g["text"], g["end"] = w, m.group(3)
                if key not in seen:
                    seen.add(key)
                    g["who"].append(f"{r['name']} ({r['strategy_id']})")
        assert len(report["warningGroups"]) == len(groups), report["warningGroups"]
        for g in groups.values():
            w, who = g["text"], g["who"]
            line = f"{w} ({who[0]})" if len(who) == 1 else f"{w} ({len(who)} strategies)"
            assert line in text, (line, text)
            assert text.count(w) == 1, (w, text)  # listed once, not once per strategy
            if g["end"]:  # the exact end and the days left are kept
                assert re.search(r"which (end in \d+ days?|ended \d+ days? ago)", w), w
        # No maintenance step that names a backend source file.
        assert "backend/" not in text and ".py" not in text, text
        # A setting the backend writes as "Label (KEY)" is shown by its label once.
        assert not _named_twice(ui, text), _named_twice(ui, text)
        chip = ui.page.locator(f"#strategyList [data-id='{warned[0]['id']}'] .badge-import-warning")
        first = ui.page.evaluate("(w) => StrategyUI.userWarning(w)", warned[0]["warnings"][0])
        assert chip.count() == 1 and first in chip.get_attribute("title")
        assert ui.page.locator("#strategyList .badge-import-warning").count() == len(warned)
    assert ui.page.evaluate("strategyUI.lastImport.excluded") == excluded
    notice = ui.page.inner_text("#libraryNotice")
    # A re-import says what it did: "N updated" (and "M new"), not "N imported".
    assert f"{result['updated']} updated" in notice and f"{excluded} excluded by the file" in notice, notice
    assert " imported" not in notice and (result["created"] == 0 or f"{result['created']} new" in notice), notice
    if warned:
        count = sum(len(r["warnings"]) for r in warned)
        strategies_word = "strategy" if len(warned) == 1 else "strategies"
        assert (f"{count} generator warning{'' if count == 1 else 's'} across {len(warned)} {strategies_word} "
                "(marked on their cards)") in notice, notice
    # The rewording, on the calendar warning the generator emits.
    assert ui.page.evaluate("StrategyUI.userWarning('Ends in 9 days. Add the new dates to "
                            "backend/signals/economic_calendar.py.')") == (
        "Ends in 9 days. Later sessions need an update of the backtester's bundled event calendar.")


def test_import_lists_backend_rejections_with_reasons(ui, server):
    load(ui, server)
    rows = [
        {"name": "Imp ok", "strategy_id": "fx_import_ok", "signal_type": "time",
         "parameters": {"STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.2, "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5}},
        {"name": "Imp gex", "strategy_id": "fx_import_gex", "signal_type": "gex",
         "parameters": {"STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.2}},
    ]
    with ui.page.expect_response("**/api/strategies/import") as resp:
        ui.page.evaluate("(rows) => { strategyUI.importStrategyList(rows); }", rows)
    result = resp.value.json()
    bad = next(r for r in result["results"] if r["strategy_id"] == "fx_import_gex")
    assert not bad["ok"] and bad["errors"], result
    text = alert_text(ui)
    assert "Rejected by the backend: 1" in text and f"fx_import_gex: {bad['errors'][0]}" in text, text
    assert "Imported 1 of 2 strategies" in text
    ui.page.wait_for_function("strategyUI.strategies.some(s => s.strategy_id === 'fx_import_ok')")
    _http("DELETE", server["base"] + f"/api/strategies/{by_id(ui, 'fx_import_ok')['id']}")


def test_structure_labels_come_from_the_backend(ui, server):
    signals = _http("GET", server["base"] + "/api/signals")
    load(ui, server)
    for structure in signals["structures"]:
        if structure.get("name"):
            got = ui.page.evaluate("(v) => strategyUI.structureLabel(v)", structure["value"])
            assert got == structure["name"], (structure["value"], got)
    # A code /api/signals does not know falls back to the local table, then the code.
    assert ui.page.evaluate("strategyUI.structureLabel('no_such_structure')") == "no_such_structure"


# ---------------------------------------------------------------------------
# Code view: one source of truth (UI-9, EXIT-14, ORB-17, B-4, B-8)
# ---------------------------------------------------------------------------


def test_code_modal_shows_only_generated_code(ui, server):
    load(ui, server)
    row = by_id(ui, "fx_orb_custom")
    assert ui.page.locator("[data-code-tab]").count() == 0
    ui.page.evaluate("(u) => strategyUI.viewStrategy(u)", row["id"])
    ui.page.wait_for_function("document.getElementById('starlarkModal').style.display === 'block'")
    shown = ui.page.evaluate("document.getElementById('starlarkCode').textContent")
    stored = _http("GET", server["base"] + f"/api/strategies/{row['id']}")["starlark_code"]
    assert shown == stored and shown
    assert ui.page.get_attribute("#downloadStarlarkBtn", "download") == "fx_orb_custom.star"
    with ui.page.expect_download() as dl:
        ui.page.click("#downloadStarlarkBtn")
    path = dl.value.path()
    assert Path(path).read_text(encoding="utf-8") == stored
    assert ui.page.evaluate("typeof strategyUI.renderNativeStarlark") == "undefined"


def test_builder_preview_shows_validated_code(ui, server):
    load(ui, server)
    bodies = []
    ui.page.on("request", lambda r: bodies.append(r.post_data) if "validate-definition" in r.url else None)
    _new(ui, "orb", "ic")
    ui.page.fill("#sbStrategyId", "fx_preview")
    with ui.page.expect_response("**/validate-definition") as resp:
        ui.page.click("#previewStrategyCodeBtn")
    expected = resp.value.json()["starlark_code"]
    ui.page.wait_for_function("!document.getElementById('builderCodePanel').hidden")
    assert ui.page.evaluate("document.getElementById('builderCode').textContent") == expected
    sent = json.loads(bodies[0])
    assert sent["parameters"] == ui.page.evaluate("strategyUI.collectBuilderParams()") | {"STRUCTURE": "ic"}
    # Editing marks the preview out of date.
    ui.page.fill(".param-row[data-param=ORB_RANGE_END] input", "10:45")
    ui.page.dispatch_event(".param-row[data-param=ORB_RANGE_END] input", "change")
    assert "Out of date" in ui.page.inner_text("#builderCodeMeta")


def test_tooltips_have_no_mojibake(ui, server):
    load(ui, server)
    row = by_id(ui, "fx_orb_custom")
    ui.page.evaluate("(u) => strategyUI.openBuilder(u)", row["id"])
    titles = ui.page.evaluate("[...document.querySelectorAll('.param-label')].map(l => l.title)")
    assert titles and not [t for t in titles if "\u00e2\u20ac" in t or "\u00c3" in t]
    source = (ROOT / "frontend" / "js" / "strategy_ui.js").read_bytes()
    assert b"\xc3\xa2\xe2\x82\xac" not in source


#: aria_snapshot line of a form control without an accessible name (``- spinbutton: "0.35"``).
_UNNAMED_CONTROL = re.compile(r'^\s*- (combobox|spinbutton|textbox|checkbox|button)(:|$| \[)')


def _unnamed_controls(ui: Page, selector: str) -> list[str]:
    return [line for line in ui.page.locator(selector).aria_snapshot().splitlines()
            if _UNNAMED_CONTROL.match(line)]


def test_builder_and_sweep_inputs_have_accessible_names(ui, server):
    """UI-17: every parameter, remove and sweep-range control has a name for screen readers."""
    load(ui, server)
    ui.page.evaluate("(u) => strategyUI.openBuilder(u)", by_id(ui, "fx_orb_custom")["id"])
    controls = ui.page.evaluate("""() => [...document.querySelectorAll('#paramEditor .param-row')].map(r => {
        const input = r.querySelector('.param-value');
        const named = input.labels && input.labels.length ? input.labels[0].textContent : input.getAttribute('aria-label');
        const remove = r.querySelector('.param-remove');
        return {param: r.dataset.param, id: input.id, named, label: strategyUI.paramLabel(r.dataset.param),
                remove: remove ? remove.getAttribute('aria-label') : null}; })""")
    assert len(controls) >= 8
    assert len({c["id"] for c in controls}) == len(controls) and all(c["id"] for c in controls)
    for c in controls:
        assert c["named"] == c["label"], c
        assert c["remove"] == f"Remove {c['label']}", c
    # Chromium's computed names (the visible tab), not just the DOM links.
    assert _unnamed_controls(ui, "#paramEditor") == []
    first = next(c for c in controls if ui.page.locator(f"#{c['id']}").is_visible())
    ui.page.click(f"label[for='{first['id']}']")
    assert ui.page.evaluate("document.activeElement.id") == first["id"]
    ui.page.evaluate("strategyUI.closeBuilder()")

    _select_only(ui, "fx_orb_custom")
    assert ui.page.locator("#sweepRanges .sweep-range-row").count() >= 3
    assert _unnamed_controls(ui, "#sweepRanges") == []
    label = ui.page.evaluate("strategyUI.paramLabel('STOP_LOSS_PCT')")
    for suffix, cls in (("minimum", "sweep-min"), ("maximum", "sweep-max"), ("increment", "sweep-increment"),
                        ("values (comma-separated)", "sweep-values")):
        field = ui.page.get_by_label(f"{label} {suffix}", exact=True)
        assert field.count() == 1 and cls in field.get_attribute("class"), suffix
    assert ui.page.get_by_label(f"Sweep {label}", exact=True).count() == 1


def test_catalog_units_are_shown(ui, server):
    defs = _catalog_defs(server)  # the backend catalog declares a unit for every parameter
    assert defs["PROFIT_TARGET_PCT"]["unit"] == "percent" and defs["SHORT_PUT_DELTA"]["unit"] == "delta"
    load(ui, server)
    _new(ui, "time", "pcs")
    chip = ui.page.locator(".param-row[data-param=PROFIT_TARGET_PCT] .unit-chip")
    assert chip.inner_text() == "%" and "50 means 50" in chip.get_attribute("title")
    assert "0" in ui.page.locator(".param-row[data-param=SHORT_PUT_DELTA] .unit-chip").inner_text()
    assert ui.page.locator(".param-row[data-param=FREQUENCY] .unit-chip").count() == 0


def test_wing_value_unit_follows_its_method(ui, server):
    """LONG_PUT_VALUE is points with WIDTH, dollars with PREMIUM, a delta fraction with
    DELTA (catalog units_by_method); the chip and label follow the method select."""
    defs = _catalog_defs(server)
    assert defs["LONG_PUT_VALUE"]["unit_method_param"] == "LONG_PUT_METHOD"
    assert defs["LONG_PUT_VALUE"]["units_by_method"] == {"WIDTH": "points", "PREMIUM": "usd", "DELTA": "delta"}
    load(ui, server)
    row = by_id(ui, "pcs_25_55_1200")
    assert row["parameters"]["LONG_PUT_METHOD"] == "PREMIUM"
    ui.page.evaluate("(u) => strategyUI.openBuilder(u)", row["id"])
    value_row = ".param-row[data-param=LONG_PUT_VALUE]"
    chip = ui.page.locator(f"{value_row} .unit-chip")
    assert chip.inner_text() == "$" and "LONG_PUT_METHOD" not in chip.get_attribute("title")
    assert "Long Put Width Method = PREMIUM" in chip.get_attribute("title")
    assert "target premium" in ui.page.inner_text(f"{value_row} .param-label")
    method = "#paramEditor .param-value[data-param=LONG_PUT_METHOD]"
    for value, unit, word in (("DELTA", "delta", "target delta"), ("WIDTH", "points", "width in points"),
                              ("PREMIUM", "usd", "target premium")):
        ui.page.select_option(method, value)
        assert chip.get_attribute("data-unit") == unit, value
        assert word in ui.page.inner_text(f"{value_row} .param-label"), value
    # The label still names its control after the head is redrawn.
    assert ui.page.evaluate(
        "(() => { const l = document.querySelector('.param-row[data-param=LONG_PUT_VALUE] .param-label');"
        " return !!l.htmlFor && document.getElementById(l.htmlFor).dataset.param === 'LONG_PUT_VALUE'; })()")
    ui.page.evaluate("strategyUI.closeBuilder()")

    # Sweep rows: one strategy -> its unit; strategies with different methods -> "depends".
    _select_only(ui, "pcs_25_55_1200")
    assert ui.page.locator(f"{_row('LONG_PUT_VALUE')} .unit-chip").inner_text() == "$"
    width = next(r for r in strategies(ui)
                 if r["parameters"].get("LONG_PUT_VALUE") is not None
                 and r["parameters"].get("LONG_PUT_METHOD", "WIDTH") == "WIDTH")
    pick_strategies(ui.page, [width["id"]], keep=True)
    mixed = ui.page.locator(f"{_row('LONG_PUT_VALUE')} .unit-chip")
    assert mixed.inner_text() == "unit depends on method", mixed.inner_text()
    _select_only(ui, width["strategy_id"])
    assert ui.page.locator(f"{_row('LONG_PUT_VALUE')} .unit-chip").inner_text() == "pts"


def test_cards_name_the_entry_model_and_untraceable_sources(ui, server):
    load(ui, server)
    rows = strategies(ui)
    dual = next(r for r in rows if r["signal_type"] == "orb_dual_side")
    label = ui.page.evaluate("strategyUI.entryModelLabel('orb_dual_side')")
    text = ui.page.inner_text(f"#strategyList [data-id='{dual['id']}'] p")
    assert label in text and "| orb_dual_side |" not in text, text
    # The tag explains itself: it is about parameters, not the source document.
    custom = ui.page.locator("#strategyList .badge-non-whispertrades").first
    assert "beyond the WhisperTrades set" in custom.get_attribute("title")
    # A source object that is not traceable says so on the card and in both detail views.
    row = by_id(ui, "orb_vix_pcs_sweep")
    assert row["source"] == {"doc": None, "section": None, "traceable": False}, row["source"]
    line = ui.page.inner_text(f"#strategyList [data-id='{row['id']}'] .strategy-source")
    assert line == "Source: none (not traceable; see notes)", line
    ui.page.evaluate("(u) => strategyUI.openBuilder(u)", row["id"])
    box = ui.page.inner_text("#builderProvenance")
    assert box.startswith("Source: none (not traceable; see notes)"), box
    # Its notes name a sample file and NAME=value settings: developer text, kept
    # behind the "Technical notes" disclosure (closed until asked for).
    assert ui.page.evaluate("(n) => StrategyUI.isTechnicalText(n)", row["notes"])
    assert row["notes"][:30] not in box, box
    ui.page.click("#builderProvenance details.provenance-technical > summary")
    assert row["notes"][:30] in ui.page.inner_text("#builderProvenance details.provenance-technical")
    ui.page.evaluate("strategyUI.closeBuilder()")
    ui.page.evaluate("(u) => strategyUI.viewStrategy(u)", row["id"])
    ui.page.wait_for_function("document.getElementById('starlarkModal').style.display === 'block'")
    assert ui.page.inner_text("#starlarkProvenance").startswith("Source: none (not traceable; see notes)")


def test_unsupported_panel_never_covers_the_card_actions(ui, server):
    """The open panel sits in the card's flow: the card's own buttons stay clickable
    and a card in the last visible row scrolls the list so the panel is not cut off."""
    load(ui, server)
    rows = [r for r in strategies(ui) if r.get("unsupported")]
    card = f"#strategyList [data-id='{rows[-1]['id']}']"
    badge = ui.page.locator(f"{card} .badge-unsupported")
    badge.scroll_into_view_if_needed()
    badge.click()
    pop = ui.page.locator(f"{card} .unsupported-popover")
    assert pop.is_visible()
    geo = ui.page.evaluate(
        """(sel) => { const card = document.querySelector(sel);
            const r = (el) => el.getBoundingClientRect();
            const pop = r(card.querySelector('.unsupported-popover'));
            const list = r(document.getElementById('strategyList'));
            const overlaps = [...document.querySelectorAll('#strategyList .strategy-card-actions button')]
                .map(r).filter(b => b.width && !(b.right <= pop.left || b.left >= pop.right
                    || b.bottom <= pop.top || b.top >= pop.bottom)).length;
            return {overlaps, inside: pop.top >= list.top - 0.5 && pop.bottom <= list.bottom + 0.5}; }""", card)
    assert geo == {"overlaps": 0, "inside": True}, geo
    # A click on the card's Edit button works at once (and closes the panel).
    ui.page.click(f"{card} .strategy-card-actions button:has-text('Edit')", timeout=3000)
    ui.page.wait_for_function("document.getElementById('strategyBuilderModal').style.display === 'block'")
    assert pop.is_hidden()
    ui.page.evaluate("strategyUI.closeBuilder()")


def test_validation_error_list_detail_is_readable(ui, server):
    """A real 422 list from PUT: a graduated schedule with two steps at one minute.

    Written as a Python list literal (the trailing comma JSON cannot read), so
    the builder leaves it to the backend: the text form "(30,50),(30,80)" is
    refused before anything is sent (test_graduated_client_checks_match_the_backend).
    """
    load(ui, server)
    row = by_id(ui, "fx_orb_custom")
    before = stored_rows(server["db"])["fx_orb_custom"]
    ui.page.evaluate("(u) => strategyUI.openBuilder(u)", row["id"])
    ui.page.evaluate("strategyUI.applyExitMethod('graduated_tp')")
    grad = "#paramEditor .param-value[data-param=GRADUATED_TP]"
    ui.page.fill(grad, "[(30, 50), (30, 80),]")
    ui.page.dispatch_event(grad, "change")
    assert not ui.page.evaluate("strategyUI.builderChecks().some(c => c.fields.includes('GRADUATED_TP'))")
    assert ui.page.inner_text(f"{_param('GRADUATED_TP')} .graduated-reading") == (
        "Reads as: (checked by the backend on Validate)")
    with ui.page.expect_response(lambda r: r.request.method == "PUT") as resp:
        ui.page.click("#strategyBuilderForm button[type=submit]")
    assert resp.value.status == 422, resp.value.text()
    detail = resp.value.json()["detail"]
    assert isinstance(detail, list) and any("GRADUATED_TP" in json.dumps(d) for d in detail), detail
    ui.page.wait_for_function("document.getElementById('alertModal').style.display === 'block'")
    assert ui.page.inner_text("#alertTitle") == "Strategy rejected by the backend"
    text = alert_text(ui)
    # Worded with the field's label (the catalog name stays in the field's tooltip).
    label = ui.page.evaluate("strategyUI.messageLabel('GRADUATED_TP')")
    assert label in text and "two steps at minute 30" in text and "[object Object]" not in text, text
    assert "GRADUATED_TP" not in text and "parameters:" not in text, text
    assert stored_rows(server["db"])["fx_orb_custom"] == before  # nothing stored
    ui.page.evaluate("strategyUI.closeBuilder()")
    ui.errors[:] = [e for e in ui.errors if "status of 422" not in e]


def test_charts_report_missing_plotly(ui, server):
    """Plotly is vendored (served by the backend); if that file does not load, the chart says so."""
    ui.page.route("**/static/vendor/plotly-2.27.0.min.js", lambda route: route.abort())
    load(ui, server)
    assert ui.page.evaluate("typeof Plotly") == "undefined"
    # READY does not wait for the Results view (it starts last): wait for its message.
    ui.page.wait_for_selector("#correlatorPlot > .plot-unavailable", state="attached", timeout=30000)
    assert "Charts are unavailable" in ui.page.text_content("#correlatorPlot")
    ui.errors[:] = [e for e in ui.errors if "ERR_FAILED" not in e]


# ---------------------------------------------------------------------------
# Sweep ranges (UI-4, UI-12, OPT-14, B-3)
# ---------------------------------------------------------------------------


def _select_only(ui: Page, strategy_id: str):
    uuid = by_id(ui, strategy_id)["id"]
    pick_strategies(ui.page, [uuid])


def _row(param: str) -> str:
    return f"#sweepRanges .sweep-range-row[data-param={param}]"


def test_sweep_rows_prefill_from_strategy_and_send_nothing_untouched(ui, server):
    load(ui, server)
    posts = []
    ui.page.on("request", lambda r: posts.append(r.post_data)
               if r.method == "POST" and r.url.endswith("/api/sweeps") else None)
    _select_only(ui, "fx_orb_custom")
    assert ui.page.input_value(f"{_row('STOP_LOSS_PCT')} .sweep-min") == "290"
    assert ui.page.input_value(f"{_row('STOP_LOSS_PCT')} .sweep-max") == "290"
    assert ui.page.inner_text("#totalCombinations") == "0"
    ui.page.fill("#sweepName", "untouched")
    ui.page.click("#sweepForm button[type=submit]")
    assert "Tick at least one" in alert_text(ui)
    assert posts == []


def test_sweep_sends_exactly_the_ticked_rows(ui, server):
    load(ui, server)
    posts = []
    ui.page.on("request", lambda r: posts.append(r.post_data)
               if r.method == "POST" and r.url.endswith("/api/sweeps") else None)
    _select_only(ui, "fx_orb_custom")
    ui.page.fill(f"{_row('STOP_LOSS_PCT')} .sweep-min", "250")
    ui.page.fill(f"{_row('STOP_LOSS_PCT')} .sweep-increment", "20")
    assert ui.page.is_checked(f"{_row('STOP_LOSS_PCT')} .sweep-include")
    ui.page.fill(f"{_row('SHORT_PUT_DELTA')} .sweep-values", "0.1, 0.2")
    assert ui.page.is_disabled(f"{_row('SHORT_PUT_DELTA')} .sweep-min")
    ui.page.check(f"{_row('DAYS_OF_WEEK')} .sweep-include")
    ui.page.check(f"{_row('DAYS_OF_WEEK')} .sweep-day[value=MTWRF]")
    assert ui.page.inner_text("#totalCombinations") == str(3 * 2 * 2)
    ui.page.fill("#sweepName", "ticked")
    with ui.page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/sweeps")) as resp:
        ui.page.click("#sweepForm button[type=submit]")
    plan = resp.value.json()
    seed = Seed(server)
    seed.call("POST", f"/api/sweeps/{plan['batch_id']}/control", {"action": "cancel"})  # a real sweep
    ui.page.wait_for_function("document.getElementById('alertModal').style.display === 'block'")
    assert ui.page.inner_text("#alertTitle") == "Sweep Created"
    text = alert_text(ui)
    # The backend's plan (the whole grid) is what the form counted and shows.
    assert plan["total"] == plan["search_space"] == 12, plan
    assert "The backend planned 12 backtests over a search space of 12 combinations." in text, text
    assert "The form estimated" not in text
    body = json.loads(posts[0])
    assert body["grid_params"] == {
        "STOP_LOSS_PCT": {"min": 250, "max": 290, "increment": 20},
        "SHORT_PUT_DELTA": {"values": [0.1, 0.2]},
        "DAYS_OF_WEEK": {"values": ["MW", "MTWRF"]},
    }
    from backend.optimizers.grid import GridSearchOptimizer

    grid = GridSearchOptimizer(param_overrides=body["grid_params"], override_only=True)
    assert grid.estimate_total_combinations([]) == 12


def test_deselected_strategy_ranges_are_not_sent(ui, server):
    load(ui, server)
    _select_only(ui, "fx_orb_custom")
    ui.page.fill(f"{_row('ORB_PADDING_PCT')} .sweep-values", "0.05, 0.1")
    _select_only(ui, "fx_trend_gates")
    assert ui.page.locator(_row("ORB_PADDING_PCT")).count() == 0
    assert "ORB_PADDING_PCT" not in ui.page.evaluate("strategyUI.collectSweepRanges().ranges")
    # Re-selecting brings the user's row back as typed.
    _select_only(ui, "fx_orb_custom")
    assert ui.page.evaluate("strategyUI.collectSweepRanges().ranges")["ORB_PADDING_PCT"] == {"values": [0.05, 0.1]}


def test_sweep_row_validation_blocks_bad_input(ui, server):
    load(ui, server)
    _select_only(ui, "fx_orb_custom")
    cases = [
        ("values", "20, abc", "not a number"),
        ("min", "400", "Min must not be greater than Max"),
        ("increment", "0", "greater than 0"),
    ]
    minimum = (_catalog_defs(server).get("STOP_LOSS_PCT") or {}).get("min_value")
    # The catalog-minimum case always runs: STOP_LOSS_PCT has a catalog minimum
    # (the bound itself comes from the catalog, whatever it is).
    assert minimum is not None, "STOP_LOSS_PCT has no catalog min_value"
    cases.append(("values", f"{float(minimum) - 10:g}", "below the catalog minimum"))
    for field, value, message in cases:
        ui.page.fill(f"{_row('STOP_LOSS_PCT')} .sweep-values", "")
        ui.page.fill(f"{_row('STOP_LOSS_PCT')} .sweep-min", "250")
        ui.page.fill(f"{_row('STOP_LOSS_PCT')} .sweep-increment", "10")
        ui.page.fill(f"{_row('STOP_LOSS_PCT')} .sweep-{field}", value)
        assert message in ui.page.inner_text(f"{_row('STOP_LOSS_PCT')} .sweep-row-error"), (field, value)
        assert ui.page.inner_text("#totalCombinations") == "\u2014"


def test_range_counter_matches_backend_expansion(ui, server):
    from backend.optimizers.grid import GridSearchOptimizer

    load(ui, server)
    grid = GridSearchOptimizer()
    cases = [
        (0, 1, 0.4), (10, 20, 4), (0.1, 0.3, 0.07), (0.1, 0.4, 0.05), (10, 80, 5), (0.1, 0.3, 0.1),
        (50, 200, 10), (1, 1, 1), (0.01, 0.2, 0.01), (0, 0.5, 0.05), (2, 25, 1), (0.6, 1.0, 0.1),
        (30, 180, 15), (250, 290, 20), (0.0001, 2.0, 0.1), (5, 50, 7), (100, 2000, 300),
    ]
    for lo, hi, step in cases:
        expected = len(grid._values_for_param("X", {}, {"min": lo, "max": hi, "increment": step}))
        got = ui.page.evaluate("([a, b, c]) => StrategyUI.rangeCount(a, b, c).count", [lo, hi, step])
        assert got == expected, (lo, hi, step, got, expected)
    # Inverted ranges expand to nothing in the backend; the UI refuses them.
    assert grid._values_for_param("X", {}, {"min": 100, "max": 50, "increment": 1}) == []
    assert ui.page.evaluate("StrategyUI.rangeCount(100, 50, 1).error")


# ---------------------------------------------------------------------------
# Round 3: unavailable models, gates per bound, the new parameters, inline
# messages next to their fields and the backend's Save / Validate answers
# ---------------------------------------------------------------------------


def _param(name: str) -> str:
    return f"#paramEditor .param-row[data-param={name}]"


def _set(ui: Page, name: str, value: str):
    """Enter ``value`` in a parameter row and commit it (the row's change event)."""
    control = f"{_param(name)} .param-value"
    if ui.page.evaluate("(s) => document.querySelector(s).tagName", control) == "SELECT":
        ui.page.select_option(control, value)
    else:
        ui.page.fill(control, value)
        ui.page.dispatch_event(control, "change")


def _add(ui: Page, name: str):
    ui.page.locator(f".param-add-select:has(option[value='{name}'])").select_option(name)


def _addable(ui: Page) -> set:
    return set(ui.page.evaluate(
        "[...document.querySelectorAll('.param-add-select option')].map(o => o.value).filter(Boolean)"))


def _msgs(ui: Page, field: str) -> list[tuple[str, str]]:
    """(level, text) of the messages shown next to a field ('error' / 'warn')."""
    return [tuple(x) for x in ui.page.evaluate(
        """(f) => [...document.querySelectorAll(`.field-msgs[data-field="${f}"] .field-msg`)]
            .map(n => [n.classList.contains('field-msg-error') ? 'error' : 'warn', n.textContent])""", field)]


def _invalid(ui: Page, field: str) -> bool:
    return ui.page.evaluate("""(f) => { const c = strategyUI.fieldControl(f);
        return !!c && c.getAttribute('aria-invalid') === 'true' && c.classList.contains('input-invalid'); }""", field)


def _validate(ui: Page) -> str:
    ui.page.click("#validateStrategyBtn")
    ui.page.wait_for_function("!/Validating/.test(document.getElementById('validationResult').innerText)")
    return ui.page.inner_text("#validationResult")


def _named_new(ui: Page, model: str, structure: str, strategy_id: str):
    _new(ui, model, structure)
    ui.page.fill("#sbName", f"Round 3 {strategy_id}")
    ui.page.fill("#sbStrategyId", strategy_id)


def _save(ui: Page):
    ui.page.click("#strategyBuilderForm button[type=submit]")


def test_unavailable_models_are_greyed_out_with_the_reason(ui, server):
    signals = _http("GET", server["base"] + "/api/signals")
    off = sorted(m["key"] for m in signals["entry_models"] if m.get("available") is False)
    assert off, "no unavailable entry model to check"
    load(ui, server)
    ui.page.evaluate("strategyUI.openBuilder(null)")
    options = ui.page.evaluate("""[...document.querySelectorAll('#sbSignalType option')]
        .map(o => ({v: o.value, d: o.disabled, t: o.textContent, title: o.title}))""")
    assert sorted(o["v"] for o in options if o["d"]) == off
    for o in options:
        if o["v"] in off:
            # The reason once ("Not available on the 0dtespx platform: ..."), never "Not selectable: Not available".
            assert "not available" in o["t"] and re.match(r"Not (available|selectable)\b", o["title"]), o
            assert "Not selectable: Not available" not in o["title"], o
        # Descriptions name settings by their labels and structures by name.
        assert not re.search(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", o["title"]), o
        assert not re.search(r"\b(pcs|ccs|call_debit_spread|put_debit_spread)\b", o["title"]), o
    assert ui.page.input_value("#sbSignalType") not in off  # a new strategy starts on a usable model
    hint = ui.page.inner_text("#sbSignalTypeHint")
    labels = {m["key"]: re.sub(r"\s*\(not available[^)]*\)\s*$", "", m["label"], flags=re.I)
              for m in signals["entry_models"]}
    assert "0DTE SPX only" in hint and "Greyed out" in hint and all(labels[k] in hint for k in off), hint
    assert not re.search(r"Greyed out \([a-z_, ]+\)", hint), hint  # labels, not model keys
    for model in (m for m in signals["entry_models"] if m.get("needs_gate")):
        ui.page.select_option("#sbSignalType", model["key"])
        assert f"{model['label']} needs an active gate" in ui.page.inner_text("#sbSignalTypeHint"), model["key"]
    ui.page.select_option("#sbSignalType", "time")
    assert "needs an active gate" not in ui.page.inner_text("#sbSignalTypeHint")


def test_iv_gate_is_judged_per_bound_with_the_model_defaults(ui, server):
    load(ui, server)
    kinds = ui.page.evaluate("""() => {
        const s = v => { const r = strategyUI.modelGateStatus('iv', v); return r ? r.kind : null; };
        return {none: s({}), floor_off: s({VIX_MIN: 0}), cap_off: s({VIX_MAX: 100}),
                both_off: s({VIX_MIN: 0, VIX_MAX: 100}), other_gate: s({VIX_MIN: 0, VIX_MAX: 100, VOL_MOVE_PCT: 0.5})};
    }""")
    # A missing bound takes the model's default (VIX 15 / 35): only both at their no-gate value is off.
    assert kinds == {"none": None, "floor_off": None, "cap_off": None, "both_off": "thresholds", "other_gate": None}
    _named_new(ui, "iv", "pcs", "r3_iv_gate")
    # Removing a bound means the model default, not "no floor": the row says so.
    note = ui.page.inner_text(f"{_param('VIX_MIN')} .param-row-note")
    assert "default 15 applies" in note and "0 means no floor" in note, note
    assert "100 means no cap" in ui.page.inner_text(f"{_param('VIX_MAX')} .param-row-note")
    ui.page.click(f"{_param('VIX_MIN')} .param-remove")
    _set(ui, "VIX_MAX", "100")
    assert ui.page.inner_text("#builderGateHint").strip() == ""  # VIX_MIN 15 (the default) still gates
    _add(ui, "VIX_MIN")
    _set(ui, "VIX_MIN", "0")
    assert "no-gate value" in ui.page.inner_text("#builderGateHint")
    posted = []
    ui.page.on("request", lambda r: posted.append(r.url) if r.method == "POST" and r.url.endswith("/api/strategies") else None)
    _save(ui)
    ui.page.wait_for_function("document.getElementById('alertModal').style.display === 'block'")
    assert "needs an active gate" in ui.page.inner_text("#alertMessage")
    ui.page.click("#alertOkBtn")
    assert posted == []  # never sent with the gate off
    assert "needs an active gate" in ui.page.inner_text("#builderGateHint .notice-error")
    assert ui.page.evaluate("document.activeElement.id") == "sbSignalType"
    paragraphs = "[...document.querySelectorAll('#builderGateHint p')].map(p => [p.className, p.innerText])"
    models = {m["key"]: m["label"] for m in _http("GET", server["base"] + "/api/signals")["entry_models"]}
    # One message (red once refused), not an amber explanation plus a red copy;
    # fields are named by their catalog labels.
    shown = ui.page.evaluate(paragraphs)
    assert len(shown) == 1 and "notice-error" in shown[0][0], shown
    assert "VIX_MIN" not in shown[0][1] and "VIX_MAX" not in shown[0][1] and f"{models['iv']} needs" in shown[0][1], shown
    # The backend's own refusal is shown where the gate is explained, in the form's words.
    text = _validate(ui)
    assert f'The entry model "{models["iv"]}" needs an active' in text, text
    assert "signal_type" not in text and "Entry model iv" not in text, text
    assert f'choose the entry model "{models["time"]}"' in text, text
    shown = ui.page.evaluate(paragraphs)
    assert len(shown) == 1 and "notice-error" in shown[0][0], shown
    assert shown[0][1].startswith(f'Refused by the backend: The entry model "{models["iv"]}" needs an active'), shown
    # Fixed: the message goes at once (no stale red refusal, no amber left over).
    _set(ui, "VIX_MIN", "12")
    assert ui.page.evaluate(paragraphs) == [], ui.page.evaluate(paragraphs)
    assert ui.page.locator("#builderGateHint .notice-error").count() == 0
    # Off again: the amber explanation only (the refusal was for the old values).
    _set(ui, "VIX_MIN", "0")
    shown = ui.page.evaluate(paragraphs)
    assert len(shown) == 1 and "notice-warn" in shown[0][0] and "no-gate value" in shown[0][1], shown


def test_new_parameters_show_units_and_empty_means_off(ui, server):
    defs = _catalog_defs(server)
    load(ui, server)
    _new(ui, "time", "pcs")
    for name in ("MOVE_FROM_OPEN_MIN", "MOVE_FROM_PRIOR_CLOSE_MAX", "SHORT_PUT_DELTA_MIN", "SHORT_PUT_DELTA_MAX",
                 "EARLIEST_STOP_TIME", "LATEST_STOP_TIME", "EXIT_TIME", "AVOID_FOMC", "TRAIL_SENSITIVITY"):
        assert name in _addable(ui), name
    _add(ui, "MOVE_FROM_OPEN_MIN")
    control = f"{_param('MOVE_FROM_OPEN_MIN')} .param-value"
    assert ui.page.input_value(control) == "" and "empty = off" in ui.page.get_attribute(control, "placeholder")
    assert ui.page.inner_text(f"{_param('MOVE_FROM_OPEN_MIN')} .unit-chip") == "%"
    assert defs["MOVE_FROM_OPEN_MIN"]["label"] in ui.page.inner_text(_param("MOVE_FROM_OPEN_MIN"))
    assert "MOVE_FROM_OPEN_MIN" not in ui.page.evaluate("strategyUI.collectBuilderParams()")  # empty = off, not sent
    _set(ui, "MOVE_FROM_OPEN_MIN", "0")  # 0 is a real bound (no move down), sent as 0
    assert ui.page.evaluate("strategyUI.collectBuilderParams().MOVE_FROM_OPEN_MIN") == 0
    assert ui.page.input_value(control) == "0"
    _set(ui, "MOVE_FROM_OPEN_MIN", "")
    assert "MOVE_FROM_OPEN_MIN" not in ui.page.evaluate("strategyUI.collectBuilderParams()")
    _add(ui, "SHORT_PUT_DELTA_MIN")
    assert "0" in ui.page.inner_text(f"{_param('SHORT_PUT_DELTA_MIN')} .unit-chip")  # a delta fraction
    _add(ui, "EXIT_TIME")
    assert "09:32-15:59" in ui.page.get_attribute(f"{_param('EXIT_TIME')} .param-value", "placeholder")
    _add(ui, "TRAIL_SENSITIVITY")
    options = ui.page.evaluate(f"[...document.querySelectorAll('{_param('TRAIL_SENSITIVITY')} option')].map(o => o.value)")
    assert set(defs["TRAIL_SENSITIVITY"]["options"]) <= set(options)
    assert ui.page.evaluate("strategyUI._builderValues.TRAIL_SENSITIVITY") == defs["TRAIL_SENSITIVITY"]["default"]
    # No trail on this strategy: the sensitivity is a heads-up next to its row.
    assert any("no trail is active" in t for level, t in _msgs(ui, "TRAIL_SENSITIVITY") if level == "warn")


def test_deprecated_parameters_are_hidden_or_read_only(ui, server):
    defs = _catalog_defs(server)
    deprecated = {n for n, d in defs.items() if d.get("deprecated")}
    assert {"MOVE_FROM_OPEN", "MOVE_FROM_PRIOR_CLOSE"} <= deprecated
    load(ui, server)
    _new(ui, "time", "pcs")
    assert not (_addable(ui) & deprecated)  # never offered
    # A stored legacy value is shown read-only with what it becomes on save.
    ui.page.evaluate("strategyUI._builderValues.MOVE_FROM_OPEN = 0.3; strategyUI.renderBuilderTabs()")
    row = _param("MOVE_FROM_OPEN")
    assert ui.page.get_attribute(f"{row} .param-value", "readonly") is not None
    note = ui.page.inner_text(f"{row} .param-row-note")
    assert "read-only" in note and f"{defs['MOVE_FROM_OPEN_MIN']['label']} = 0.3" in note, note
    # Legacy next to the new bound it folds into: a conflict, marked on both rows.
    _add(ui, "MOVE_FROM_OPEN_MIN")
    _set(ui, "MOVE_FROM_OPEN_MIN", "0.5")
    assert any(level == "error" for level, _ in _msgs(ui, "MOVE_FROM_OPEN")), _msgs(ui, "MOVE_FROM_OPEN")
    assert _invalid(ui, "MOVE_FROM_OPEN_MIN")
    ui.page.click(f"{row} .param-remove")
    assert ui.page.locator(row).count() == 0 and _msgs(ui, "MOVE_FROM_OPEN_MIN") == []


def test_bound_conflicts_are_marked_next_to_both_fields(ui, server):
    load(ui, server)
    _new(ui, "time", "pcs")
    for name in ("MOVE_FROM_OPEN_MIN", "MOVE_FROM_OPEN_MAX"):
        _add(ui, name)
    _set(ui, "MOVE_FROM_OPEN_MIN", "0.5")
    _set(ui, "MOVE_FROM_OPEN_MAX", "0.2")
    for name in ("MOVE_FROM_OPEN_MIN", "MOVE_FROM_OPEN_MAX"):
        assert _invalid(ui, name), name
        assert any("no move can pass" in t for _, t in _msgs(ui, name)), name
    described = ui.page.get_attribute(f"{_param('MOVE_FROM_OPEN_MIN')} .param-value", "aria-describedby")
    assert described and ui.page.locator(f"#{described.split()[-1]}").count() == 1  # the message is linked
    _set(ui, "MOVE_FROM_OPEN_MAX", "0.6")
    assert not _invalid(ui, "MOVE_FROM_OPEN_MIN") and _msgs(ui, "MOVE_FROM_OPEN_MAX") == []
    # Delta bounds must contain the target delta.
    _add(ui, "SHORT_PUT_DELTA_MIN")
    _set(ui, "SHORT_PUT_DELTA", "0.2")
    _set(ui, "SHORT_PUT_DELTA_MIN", "0.3")
    assert any("must contain the target" in t for _, t in _msgs(ui, "SHORT_PUT_DELTA_MIN"))
    assert _invalid(ui, "SHORT_PUT_DELTA")
    # Outside the catalog range (the backend's "invalid value").
    _set(ui, "SHORT_PUT_DELTA_MIN", "1.5")
    assert any("outside the allowed range" in t for _, t in _msgs(ui, "SHORT_PUT_DELTA_MIN"))


def test_clock_times_and_credit_profit_target_are_checked_inline(ui, server):
    load(ui, server)
    _named_new(ui, "time", "pcs", "r3_clock")
    _add(ui, "EXIT_TIME")
    for bad in ("16:30", "9:31", "noon"):
        _set(ui, "EXIT_TIME", bad)
        assert _invalid(ui, "EXIT_TIME"), bad
    _set(ui, "EXIT_TIME", "3:30 PM")
    assert not _invalid(ui, "EXIT_TIME")
    _set(ui, "ENTRY_TIME_START", "15:40")
    _set(ui, "ENTRY_TIME_END", "15:50")
    assert any("at or after" in t for _, t in _msgs(ui, "ENTRY_TIME_START"))
    assert _invalid(ui, "EXIT_TIME")
    _set(ui, "ENTRY_TIME_START", "15:00")
    assert [level for level, _ in _msgs(ui, "ENTRY_TIME_END")] == ["warn"]  # the end after the exit: a heads-up
    for name in ("EARLIEST_STOP_TIME", "LATEST_STOP_TIME"):
        _add(ui, name)
    _set(ui, "EARLIEST_STOP_TIME", "14:00")
    _set(ui, "LATEST_STOP_TIME", "10:00")
    assert _invalid(ui, "EARLIEST_STOP_TIME") and _invalid(ui, "LATEST_STOP_TIME")
    _set(ui, "LATEST_STOP_TIME", "15:00")
    # A credit structure keeps at most 100% of its credit: blocked before anything is sent.
    _set(ui, "PROFIT_TARGET_PCT", "150")
    assert any("credit structure" in t for level, t in _msgs(ui, "PROFIT_TARGET_PCT") if level == "error")
    posted = []
    ui.page.on("request", lambda r: posted.append(r.url) if r.method == "POST" and r.url.endswith("/api/strategies") else None)
    _save(ui)
    assert "Profit Target %" in alert_text(ui)
    assert posted == []
    assert ui.page.evaluate("document.activeElement.dataset.param") == "PROFIT_TARGET_PCT"
    ui.page.select_option("#sbStructure", "put_debit_spread")  # a debit spread may target more than 100%
    assert not _invalid(ui, "PROFIT_TARGET_PCT")


def test_event_day_rows_follow_their_avoid_switch(ui, server):
    load(ui, server)
    _new(ui, "time", "pcs")
    assert "FOMC_DAYS_BEFORE" not in _addable(ui)  # only offered with the switch on
    _add(ui, "AVOID_FOMC")
    assert "need this switch on" in ui.page.inner_text(f"{_param('AVOID_FOMC')} .param-row-note")
    _set(ui, "AVOID_FOMC", "true")
    values = ui.page.evaluate("strategyUI._builderValues")
    assert values["FOMC_DAYS_BEFORE"] == 0 and values["FOMC_DAYS_AFTER"] == 0
    assert ui.page.locator(_param("FOMC_DAYS_BEFORE")).count() == 1
    assert "0 / 0 = the event day only" in ui.page.inner_text(f"{_param('AVOID_FOMC')} .param-row-note")
    _set(ui, "FOMC_DAYS_BEFORE", "2")
    _set(ui, "AVOID_FOMC", "false")
    values = ui.page.evaluate("strategyUI._builderValues")
    assert "FOMC_DAYS_AFTER" not in values  # untouched (0): hidden with the switch
    assert values["FOMC_DAYS_BEFORE"] == 2  # edited: kept, and flagged as having no effect
    assert any("no effect without" in t for level, t in _msgs(ui, "FOMC_DAYS_BEFORE") if level == "warn")


def test_side_deltas_follow_the_structure(ui, server):
    load(ui, server)
    _new(ui, "time", "pcs")
    menu = _addable(ui)
    assert "SHORT_PUT_DELTA_MIN" in menu
    assert not menu & {"SHORT_CALL_DELTA", "SHORT_CALL_DELTA_MIN", "SHORT_CALL_DELTA_MAX",
                       "CENTER_CALL_DELTA", "CENTER_PUT_DELTA"}
    # A side the structure does not trade is never sent with a new strategy.
    ui.page.evaluate("strategyUI._builderValues.SHORT_CALL_DELTA = 0.2; strategyUI.renderBuilderTabs()")
    assert any("has no effect" in t for _, t in _msgs(ui, "SHORT_CALL_DELTA"))
    assert "SHORT_CALL_DELTA" not in ui.page.evaluate("strategyUI.builderDefinition().parameters")
    ui.page.select_option("#sbStructure", "short_butterfly")
    params = ui.page.evaluate("strategyUI.builderDefinition().parameters")
    assert not [k for k in params if re.fullmatch(r"SHORT_(PUT|CALL)_DELTA(_MIN|_MAX)?", k)], params
    menu = _addable(ui)
    assert {"CENTER_CALL_DELTA", "CENTER_PUT_DELTA"} <= menu
    _add(ui, "CENTER_CALL_DELTA")
    _set(ui, "CENTER_CALL_DELTA", "0.3")
    assert "CENTER_PUT_DELTA" not in _addable(ui)  # one centre only
    ui.page.select_option("#sbStructure", "ic")
    assert "CENTER_CALL_DELTA" not in ui.page.evaluate("strategyUI._builderValues")


def test_minutes_between_positions_only_with_several_entries(ui, server):
    defs = _catalog_defs(server)
    load(ui, server)
    _new(ui, "time", "pcs")
    if "MAX_DAILY_TRADES" not in ui.page.evaluate("strategyUI._builderValues"):
        assert "MINUTES_BETWEEN_POSITIONS" not in _addable(ui)
        _add(ui, "MAX_DAILY_TRADES")
    assert "MINUTES_BETWEEN_POSITIONS" not in ui.page.evaluate("strategyUI._builderValues")
    _set(ui, "MAX_DAILY_TRADES", "2")
    assert ui.page.evaluate("strategyUI._builderValues.MINUTES_BETWEEN_POSITIONS") == defs["MINUTES_BETWEEN_POSITIONS"]["default"]
    _set(ui, "MAX_DAILY_TRADES", "1")
    assert any("only spaces a later entry" in t for level, t in _msgs(ui, "MINUTES_BETWEEN_POSITIONS") if level == "warn")


_IN_VIEW = """(id) => { const el = document.getElementById(id); const r = el.getBoundingClientRect();
    let box = el.parentElement;
    while (box && !(box.scrollHeight > box.clientHeight + 1 && /auto|scroll/.test(getComputedStyle(box).overflowY))) {
        box = box.parentElement; }
    const b = box ? box.getBoundingClientRect() : {top: 0, bottom: innerHeight};
    return r.top >= Math.max(b.top, 0) - 1 && r.bottom <= Math.min(b.bottom, innerHeight) + 1; }"""


def test_empty_save_marks_the_fields_and_focuses_the_first(ui, server):
    load(ui, server)
    ui.page.evaluate("strategyUI.openBuilder(null)")
    ui.page.fill("#sbName", "")
    ui.page.fill("#sbStrategyId", "")
    _save(ui)  # the Save button is at the bottom: the name field is scrolled out of view
    ui.page.wait_for_function("document.getElementById('alertModal').style.display === 'block'")
    assert not ui.page.evaluate(_IN_VIEW, "sbName")
    text = alert_text(ui)
    assert "marked next to the fields" in text and "Display name is required" in text, text
    assert ui.page.evaluate(_IN_VIEW, "sbName")  # the field to fix is brought back into view
    for field in ("_name", "_strategy_id", "_structure"):
        assert _invalid(ui, field), field
        assert _msgs(ui, field) and _msgs(ui, field)[0][0] == "error", field
    assert ui.page.evaluate("document.activeElement.id") == "sbName"
    ui.page.fill("#sbName", "Now named")  # editing a field clears its own mark only
    assert not _invalid(ui, "_name") and _invalid(ui, "_strategy_id")
    ui.page.fill("#sbStrategyId", "x" * 129)
    hint = ui.page.inner_text("#sbStrategyIdHint")
    assert "maximum is 128" in hint and ui.page.get_attribute("#sbStrategyId", "aria-invalid") == "true", hint
    ui.page.fill("#sbStrategyId", "x" * 128)
    assert ui.page.get_attribute("#sbStrategyId", "aria-invalid") != "true"


def test_backend_answers_are_mapped_to_the_fields(ui, server):
    load(ui, server)
    # 422 list: the backend refuses a parameter combination; the rows it names are marked.
    _named_new(ui, "time", "pcs", "r3_backend_422")
    _set(ui, "ENTRY_TIME_START", "11:00")
    _set(ui, "ENTRY_TIME_END", "10:30")
    with ui.page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/strategies")) as resp:
        _save(ui)
    assert resp.value.status == 422
    ui.page.wait_for_function("document.getElementById('alertModal').style.display === 'block'")
    assert ui.page.inner_text("#alertTitle") == "Strategy rejected by the backend"
    text = alert_text(ui)
    assert "must be before" in text and "fields concerned are marked" in text and "Value error" not in text, text
    for name in ("ENTRY_TIME_START", "ENTRY_TIME_END"):
        assert _invalid(ui, name), name
        assert ui.page.get_attribute(f"{_param(name)} .field-msg-error", "data-source") == "server"
    assert ui.page.evaluate("document.activeElement.dataset.param") == "ENTRY_TIME_START"
    ui.errors[:] = [e for e in ui.errors if "status of 422" not in e]  # the refused POST itself
    # 409: another tab saved the same ID after the pre-check (simulated: the list comes back empty).
    _set(ui, "ENTRY_TIME_START", "10:00")
    ui.page.fill("#sbStrategyId", "FX_IV_GATES")

    def _stale_list(route):
        if route.request.method == "GET":
            route.fulfill(status=200, body="[]", content_type="application/json")
        else:
            route.continue_()

    ui.page.route("**/api/strategies", _stale_list)
    with ui.page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/strategies")) as resp:
        _save(ui)
    assert resp.value.status == 409
    ui.page.wait_for_function("document.getElementById('alertModal').style.display === 'block'")
    assert ui.page.inner_text("#alertTitle") == "Strategy ID already in use"
    text = alert_text(ui)
    assert text.startswith("That Strategy ID is already used by \"") and "(fx_iv_gates)" in text.lower(), text
    ui.page.unroute("**/api/strategies", _stale_list)
    msg = _msgs(ui, "_strategy_id")[0][1]
    assert _invalid(ui, "_strategy_id") and msg.startswith("That Strategy ID is already used by \""), msg
    assert "A strategy with ID" not in msg, msg
    assert ui.page.evaluate("document.activeElement.id") == "sbStrategyId"
    ui.errors[:] = [e for e in ui.errors if "status of 409" not in e]
    # 201 with warnings: saved, and the warnings are worded for users.
    ui.page.fill("#sbStrategyId", "r3_backend_201")
    _add(ui, "TRAIL_SENSITIVITY")
    with ui.page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/strategies")) as resp:
        _save(ui)
    assert resp.value.status == 201 and resp.value.json()["warnings"]
    wait_closed(ui)
    ui.page.wait_for_function("/Saved/.test(document.getElementById('libraryNotice').innerText)")
    notice = ui.page.inner_text("#libraryNotice")
    assert "1 generator warning" in notice and "Trailing Stop Sensitivity has no effect" in notice, notice
    assert "TRAIL_SENSITIVITY" not in notice and "TRAIL_PCT" not in notice, notice
    # PUT 422 on an edit: mapped the same way.
    uuid = by_id(ui, "r3_backend_201")["id"]
    ui.page.evaluate("(u) => strategyUI.openBuilder(u)", uuid)
    _set(ui, "ENTRY_TIME_START", "11:00")
    with ui.page.expect_response(lambda r: r.request.method == "PUT") as resp:
        _save(ui)
    assert resp.value.status == 422
    alert_text(ui)
    assert _invalid(ui, "ENTRY_TIME_START")
    ui.errors[:] = [e for e in ui.errors if "status of 422" not in e]
    _http("DELETE", server["base"] + f"/api/strategies/{uuid}")


def test_validate_and_saved_notice_use_user_wording(ui, server):
    load(ui, server)
    _new(ui, "orb_dual_side", "pcs")  # every definition names a structure
    for name, value in (("LOWER_STRUCTURE", "pcs"), ("UPPER_STRUCTURE", "ccs")):
        if ui.page.locator(_param(name)).count() == 0:
            _add(ui, name)
        _set(ui, name, value)
    text = _validate(ui)
    assert "counter-trend" in text, text
    # The mock parses the Starlark (real syntax check) but is no platform validation.
    assert "parsed the Starlark" in text and "NOT a 0dtespx platform validation" in text, text
    for raw in ("LOWER_STRUCTURE=", "UPPER_STRUCTURE=", "structure pcs", "structure ccs"):
        assert raw not in text, (raw, text)
    assert "Put credit spread" in text or "put credit spread" in text.lower(), text
    lower = _msgs(ui, "LOWER_STRUCTURE")
    assert lower and lower[0][0] == "warn" and "counter-trend" in lower[0][1], lower
    # The calendar heads-up: no internal tokens, file paths or log keys.
    ui.page.evaluate("strategyUI.closeBuilder()")
    _new(ui, "time", "pcs")
    _add(ui, "AVOID_FOMC")
    _set(ui, "AVOID_FOMC", "true")
    with ui.page.expect_response(lambda r: r.url.endswith("/api/strategies/validate-definition")) as resp:
        text = _validate(ui)
    raw = resp.value.json()["warnings"]
    # The backend names a setting by its catalog label with the key in parentheses
    # (param_catalog.setting_text); the bundled calendar ends within 90 days: the e2e
    # server counts from a day CALENDAR_HEADS_UP_DAYS_LEFT days before it ends
    # (ui_harness.mock_server_env), whatever the real date.
    from backend.signals.economic_calendar import COVERAGE_END, COVERAGE_START

    label = ui.page.evaluate("strategyUI.paramLabel('OUTSIDE_EVENT_CALENDAR')")
    assert any("blackout covers only the bundled event dates" in w
               and f"({COVERAGE_START} to {COVERAGE_END}), which end in {CALENDAR_HEADS_UP_DAYS_LEFT} days" in w
               and f"as {label} (OUTSIDE_EVENT_CALENDAR) is set to Skip session" in w for w in raw), raw
    assert "FOMC blackout covers only the bundled event dates" in text, text
    for token in ("event_calendar_gap", "OUTSIDE_EVENT_CALENDAR", "SKIP_SESSION", ".py", "AVOID_FOMC", "backend/"):
        assert token not in text, (token, text)
    # Shown as the label once: never "Label (Label)".
    assert f"as {label} is set to Skip session" in text, text
    assert f"{label} ({label})" not in text and f"({label})" not in text, text
    shown = " ".join(t for _, t in _msgs(ui, "AVOID_FOMC"))
    assert "blackout" in shown and ".py" not in shown, shown
    words = ui.page.evaluate("""StrategyUI.userWarning("The FOMC blackout covers sessions 2022-01-01 to 2026-12-30 "
        + "(the bundled event dates) and ends in 8 days: sessions after it are skipped "
        + "(OUTSIDE_EVENT_CALENDAR=SKIP_SESSION), logged as 'event_calendar_gap'. Add the new dates to "
        + "backend/signals/economic_calendar.py.")""")
    assert words.startswith("The FOMC blackout covers only the bundled event dates (2022-01-01 to 2026-12-30), "
                            "which end in 8 days: sessions after it are skipped"), words
    assert "logged as an event-calendar gap" in words and "bundled event calendar" in words, words
    for token in ("event_calendar_gap", "OUTSIDE_EVENT_CALENDAR", "economic_calendar.py", "backend/"):
        assert token not in words, (token, words)
    # Calendar-gap warnings of one kind differing only in the end day / days left are listed once.
    # The earliest end (the fewest days left) is the one kept, whatever the order.
    grouped = ui.page.evaluate("""StrategyUI.userWarnings([31, 30].map(d => "The FOMC blackout covers sessions "
        + `2022-01-01 to 2026-12-${d} (the bundled event dates) and ends in ${d - 22} days: sessions after it are `
        + "skipped (OUTSIDE_EVENT_CALENDAR=SKIP_SESSION), logged as 'event_calendar_gap'."))""")
    assert len(grouped) == 1 and "(2022-01-01 to 2026-12-30), which end in 8 days" in grouped[0], grouped
    # The strategies' end days differ (each blackout window ends the coverage on its own day, and
    # the builder shows a strategy its own): the merged line names the span, so no date contradicts it.
    assert "depends on each strategy's blackout window: 2026-12-30 to 2026-12-31" in grouped[0], grouped
    same = ui.page.evaluate("""StrategyUI.userWarnings([1, 2].map(i => "The FOMC blackout covers sessions "
        + "2022-01-01 to 2026-12-31 (the bundled event dates) and ends in 9 days: sessions after it are skipped."))""")
    assert len(same) == 1 and "depends on each strategy" not in same[0], same  # one end day: nothing to add
    # An ended calendar says so with its day count; another event kind stays its own line.
    ended = ui.page.evaluate("""StrategyUI.userWarnings(["The FOMC blackout covers sessions 2022-01-01 to "
        + "2026-12-20 (the bundled event dates) and ended 2 days ago: sessions after it are skipped.",
        "The CPI blackout covers sessions 2022-01-01 to 2026-12-30 (the bundled event dates) and ends in 8 days: "
        + "sessions after it are skipped."])""")
    assert len(ended) == 2 and "(2022-01-01 to 2026-12-20), which ended 2 days ago" in ended[0], ended


def test_unsupported_lines_are_grouped_by_reason(ui, server):
    load(ui, server)
    rows = _http("GET", server["base"] + "/api/strategies")
    generator = next(r for r in rows if any("not supported by this generator" in u for u in r.get("unsupported") or []))
    ui.page.evaluate("(u) => strategyUI.openBuilder(u)", generator["id"])
    box = ui.page.locator("#builderProvenance")
    assert "Not supported by this generator" in box.inner_text()
    groups = ui.page.evaluate("[...document.querySelectorAll('#builderProvenance ul[data-group]')].map(u => u.dataset.group)")
    assert "generator" in groups and groups == [g for g in ("platform", "generator", "other") if g in groups]
    split = ui.page.evaluate("""StrategyUI.unsupportedGroups([
        "Indicator X: not available on the 0dtespx platform (no daily history).",
        "Adjustment Y: not supported by this generator.", "Something else."]).map(g => [g.key, g.items.length])""")
    assert split == [["platform", 1], ["generator", 1], ["other", 1]]


def test_code_preview_explains_its_header_blocks(ui, server):
    load(ui, server)
    _new(ui, "time", "pcs")
    ui.page.fill("#sbStrategyId", "r3_legend")
    with ui.page.expect_response("**/validate-definition") as resp:
        ui.page.click("#previewStrategyCodeBtn")
    code = resp.value.json()["starlark_code"]
    ui.page.wait_for_function("!document.getElementById('builderCodePanel').hidden")
    legend = ui.page.locator("#builderCodeLegend")
    assert legend.is_visible() and ui.page.is_hidden("#builderCodeLegend dl")  # folded until asked for
    ui.page.click("#builderCodeLegend > summary")
    terms = ui.page.evaluate("[...document.querySelectorAll('#builderCodeLegend dt')].map(d => d.innerText)")
    # Every header block the generated code starts with is explained.
    for block, term in (("# Auto-generated", "# Auto-generated"), ("PLATFORM_ENTRY_WINDOW", "PLATFORM_ENTRY_WINDOW"),
                        ("# Code shape (not read by it)", "# Code shape"), ("# Settings in effect", "# Settings in effect")):
        assert block in code, block
        assert any(t.startswith(term) for t in terms), (term, terms)
    assert ui.page.is_visible("#builderCodeLegend dd")


def test_sweep_target_delta_must_stay_inside_the_strategy_bounds(ui, server):
    load(ui, server)
    _select_only(ui, "whisper_monday_pcs")  # SHORT_PUT_DELTA 0.1 inside 0.05..0.12
    row = _row("SHORT_PUT_DELTA")
    ui.page.fill(f"{row} .sweep-values", "0.06, 0.1")
    assert ui.page.inner_text(f"{row} .sweep-row-error").strip() == ""
    assert "must stay inside" in ui.page.inner_text(row)
    ui.page.fill(f"{row} .sweep-values", "0.1, 0.2")
    error = ui.page.inner_text(f"{row} .sweep-row-error")
    assert "inside its strategy's bounds" in error, error
    assert ui.page.inner_text("#totalCombinations") == "\u2014"
    ui.page.fill("#sweepName", "outside the bounds")
    posted = []
    ui.page.on("request", lambda r: posted.append(r.url) if r.method == "POST" and r.url.endswith("/api/sweeps") else None)
    ui.page.click("#sweepForm button[type=submit]")
    alert_text(ui)
    assert posted == []


# ---------------------------------------------------------------------------
# Builder wording and menus (round 3 rework)
# ---------------------------------------------------------------------------


def test_add_menus_offer_only_settings_this_strategy_can_use(ui, server):
    defs = _catalog_defs(server)
    signals = _http("GET", server["base"] + "/api/signals")
    model_params = {m["key"]: set(m.get("params") or []) for m in signals["entry_models"]}
    platform = {n for n, d in defs.items() if d.get("support") in ("unsupported", "informational")}
    assert {"GEX_ENABLED", "BETA_WEIGHT_MIN", "DTE_MIN"} <= platform, "catalog support changed"
    # The IV rank is a generated filter now (bundled VIX closes), offered like any other.
    assert not {"IV_RANK_MIN", "IV_RANK_MAX"} & platform, "catalog support changed"
    load(ui, server)
    labels = ui.page.evaluate("(ns) => Object.fromEntries(ns.map(n => [n, strategyUI.paramLabel(n)]))", sorted(defs))
    _new(ui, "time", "pcs")
    menu = _addable(ui)
    # Not on the platform / not used by the generator; another entry model's
    # settings; legs and wings the structure does not have.
    assert not menu & platform, sorted(menu & platform)
    assert not menu & set().union(*model_params.values()), sorted(menu & set().union(*model_params.values()))
    assert not [n for n in menu if n.startswith("LONG_CALL_")], sorted(menu)
    assert "MOVE_FROM_OPEN_MIN" in menu and "AVOID_FOMC" in menu  # usable settings stay offered
    # Each menu says what it leaves out and why; the tooltip names them by label.
    hints = ui.page.evaluate("""[...document.querySelectorAll('#paramEditor .param-add-hidden')]
        .map(h => ({text: h.innerText, title: h.title}))""")
    assert hints, "no note on the settings the menus leave out"
    joined_text = " ".join(h["text"] for h in hints)
    joined_title = "\n".join(h["title"] for h in hints)
    assert "not offered here" in joined_text and "not available on the 0dtespx platform" in joined_text, hints
    assert "for another entry model, not Fixed time entry" in joined_text, hints
    assert "legs or wings Put credit spread does not have" in joined_text, hints
    for name in ("GEX_ENABLED", "ORB_FADE_PCT", "ENABLE_LOWER"):
        assert labels[name] in joined_title, (name, joined_title)
    assert not re.search(r"\b[A-Z]+_[A-Z_]+\b", joined_text + joined_title), hints  # labels, not API names
    for hint in hints:
        assert re.match(r"\d+ settings? (?:is|are) not offered here: ", hint["text"]), hint
    # ORB: its own settings are offered, the fade's and the dual-range's are not.
    ui.page.evaluate("strategyUI.closeBuilder()")
    _new(ui, "orb", "pcs")
    menu = _addable(ui) | set(ui.page.evaluate("Object.keys(strategyUI._builderValues)"))
    assert model_params["orb"] - platform <= menu | {n for n in model_params["orb"] if defs.get(n, {}).get("deprecated")}
    assert not menu & ((model_params["orb_fade"] | model_params["orb_dual_side"]) - model_params["orb"]), sorted(menu)
    # An iron condor has both wings; a long straddle has none.
    ui.page.select_option("#sbStructure", "ic")
    values = set(ui.page.evaluate("Object.keys(strategyUI._builderValues)"))
    assert any(n.startswith("LONG_CALL_") for n in _addable(ui) | values)
    ui.page.select_option("#sbStructure", "long_straddle")
    menu = _addable(ui)
    wing = set(ui.page.evaluate("StrategyUI.WING_SIZE_PARAMS"))
    assert not menu & wing and not [n for n in menu if n.startswith(("LONG_PUT_", "LONG_CALL_"))], sorted(menu)


def test_select_options_and_the_entry_model_field_use_words(ui, server):
    defs = _catalog_defs(server)
    load(ui, server)
    _new(ui, "orb_dual_side", "pcs")
    assert ui.page.text_content("label[for=sbSignalType]").strip() == "Entry Model"  # (shown in capitals by CSS)
    for name in ("LOWER_STRUCTURE", "UPPER_STRUCTURE"):
        if ui.page.locator(_param(name)).count() == 0:
            _add(ui, name)
        options = ui.page.evaluate(f"""[...document.querySelectorAll('{_param(name)} option')]
            .map(o => [o.value, o.textContent])""")
        shown = dict(options)
        for value in defs[name]["options"]:
            assert shown[value] == ui.page.evaluate("(v) => strategyUI.structureLabel(v)", value), (name, value, shown)
            assert shown[value] != value, (name, value)  # never the code ("pcs")
        assert shown["pcs"] == "Put credit spread" or "credit" in shown["pcs"].lower(), shown
    _add(ui, "TRAIL_SENSITIVITY")
    shown = dict(ui.page.evaluate(f"""[...document.querySelectorAll('{_param('TRAIL_SENSITIVITY')} option')]
        .map(o => [o.value, o.textContent])"""))
    assert shown["SUPER_AGGRESSIVE"] == "Super aggressive" and shown["SUPER_PATIENT"] == "Super patient", shown
    assert not [t for t in shown.values() if re.fullmatch(r"[A-Z_]+", t)], shown
    # Acronyms keep their case ("ORB", "VIX"), and the saved value keeps the catalog spelling.
    assert ui.page.evaluate("StrategyUI.humanizeEnum('ORB_HIGH_VIX')") == "ORB high VIX"
    _set(ui, "TRAIL_SENSITIVITY", "SUPER_AGGRESSIVE")
    assert ui.page.evaluate("strategyUI.builderDefinition().parameters.TRAIL_SENSITIVITY") == "SUPER_AGGRESSIVE"
    # The run detail reads a lower / upper structure by its name too.
    assert ui.page.evaluate("strategyUI.paramDisplay('LOWER_STRUCTURE', 'ccs').text") == \
        ui.page.evaluate("strategyUI.structureLabel('ccs')")
    # The trail warning names the exit methods and fields by their labels.
    warn = [t for level, t in _msgs(ui, "TRAIL_SENSITIVITY") if level == "warn"]
    assert warn and '"Trailing profit" or "Trailing stop"' in warn[0] and "trailing_profit" not in warn[0], warn


def test_warnings_are_shown_on_their_subject_field_only(ui, server):
    load(ui, server)
    _new(ui, "time", "pcs")
    _set(ui, "ENTRY_TIME_START", "10:00")
    _set(ui, "ENTRY_TIME_END", "15:30")
    if ui.page.locator(_param("EXIT_TIME")).count() == 0:
        _add(ui, "EXIT_TIME")
    _set(ui, "EXIT_TIME", "15:00")
    end = [t for level, t in _msgs(ui, "ENTRY_TIME_END") if level == "warn" and "has no effect after" in t]
    assert len(end) == 1, _msgs(ui, "ENTRY_TIME_END")
    assert not [t for _, t in _msgs(ui, "EXIT_TIME") if "has no effect after" in t], _msgs(ui, "EXIT_TIME")
    # Field names in running text drop their unit notes ("(clock)").
    label = ui.page.evaluate("strategyUI.messageLabel('ENTRY_TIME_END')")
    assert end[0].startswith(label) and "(clock)" not in end[0] and "ENTRY_TIME_END" not in end[0], end
    if ui.page.locator(_param("MAX_DAILY_TRADES")).count() == 0:
        _add(ui, "MAX_DAILY_TRADES")
    _set(ui, "MAX_DAILY_TRADES", "2")
    _set(ui, "MAX_DAILY_TRADES", "1")
    assert any("only spaces a later entry" in t for _, t in _msgs(ui, "MINUTES_BETWEEN_POSITIONS"))
    assert not [t for _, t in _msgs(ui, "MAX_DAILY_TRADES") if "only spaces a later entry" in t]
    # The backend's warnings (Validate), each marked on one field: its subject.
    ui.page.evaluate("strategyUI.closeBuilder()")
    _new(ui, "orb_dual_side", "pcs")
    for name, value in (("LOWER_STRUCTURE", "pcs"), ("UPPER_STRUCTURE", "ccs")):
        if ui.page.locator(_param(name)).count() == 0:
            _add(ui, name)
        _set(ui, name, value)
    with ui.page.expect_response(lambda r: r.url.endswith("/api/strategies/validate-definition")) as resp:
        _validate(ui)
    raw = resp.value.json()["warnings"]
    several = [w for w in raw if len(ui.page.evaluate("(t) => strategyUI.messageFields(t)", w)) > 1]
    assert several, raw  # a warning that names more than one field
    rows = ui.page.evaluate("[...document.querySelectorAll('.field-msgs[data-field]')].map(n => n.dataset.field)")
    for w in several:
        worded = ui.page.evaluate("(t) => StrategyUI.userWarning(t)", w)
        on = [f for f in rows if any(t == worded for _, t in _msgs(ui, f))]
        assert len(on) == 1, (w, on)
        subject = next(f for f in ui.page.evaluate("(t) => strategyUI.messageFields(t)", w)
                       if ui.page.evaluate("(f) => !!strategyUI.fieldControl(f)", f) and f != "_signal")
        assert on == [subject], (w, on, subject)


def test_saved_notice_lists_warnings_and_save_alert_uses_field_labels(ui, server):
    defs = _catalog_defs(server)
    load(ui, server)
    # The backend's 422 for a bound conflict, as it answers it (no stub).
    params = {"STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.2, "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5,
              "PREMIUM_MIN": 2, "PREMIUM_MAX": 1}
    try:
        _http("POST", server["base"] + "/api/strategies",
              {"name": "x", "strategy_id": "r3_prem_probe", "signal_type": "time", "parameters": params})
        raise AssertionError("the backend stored a refused definition")
    except urllib.error.HTTPError as e:
        assert e.code == 422
        detail = json.loads(e.read())["detail"]
    assert detail[0]["loc"] == ["body", "parameters"] and "PREMIUM_MIN" in detail[0]["msg"], detail
    lines = ui.page.evaluate("(d) => strategyUI.saveErrorLines({status: 422, detail: d})", detail)
    label = ui.page.evaluate("strategyUI.messageLabel('PREMIUM_MIN')")
    assert len(lines) == 1 and lines[0].startswith(label), lines
    assert not lines[0].startswith("parameters") and "PREMIUM_MIN" not in lines[0], lines
    # A named field leads its message by label; several problems are a list.
    lines = ui.page.evaluate("""strategyUI.saveErrorLines({status: 422, detail: [
        {loc: ['body', 'parameters', 'VIX_MAX'], msg: 'must be at most 100'},
        {loc: ['body', 'strategy_id'], msg: 'Value error, too long'}]})""")
    vix_max = ui.page.evaluate("strategyUI.messageLabel('VIX_MAX')")
    assert lines == [f"{vix_max}: must be at most 100", "Strategy ID: too long"], lines
    # The same through the form: whichever check refuses it, no API names.
    _named_new(ui, "time", "pcs", "r3_prem_ui")
    for name, value in (("PREMIUM_MIN", "2"), ("PREMIUM_MAX", "1")):
        if ui.page.locator(_param(name)).count() == 0:
            _add(ui, name)
        _set(ui, name, value)
    _save(ui)
    text = alert_text(ui)
    assert "parameters:" not in text and "PREMIUM_MIN" not in text and "PREMIUM_MAX" not in text, text
    ui.errors[:] = [e for e in ui.errors if "status of 422" not in e]
    ui.page.evaluate("strategyUI.closeBuilder()")
    # Saved with warnings: one list item per warning.
    _named_new(ui, "time", "pcs", "r3_notice_list")
    _add(ui, "TRAIL_SENSITIVITY")
    _add(ui, "AVOID_FOMC")
    _set(ui, "AVOID_FOMC", "true")
    with ui.page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/strategies")) as resp:
        _save(ui)
    if ui.page.evaluate("document.getElementById('alertModal').style.display === 'block'"):
        ui.page.click("#alertOkBtn")  # (no confirm is expected for a time strategy)
    raw = resp.value.json()["warnings"]
    assert len(raw) >= 2, raw
    wait_closed(ui)
    ui.page.wait_for_function("/Saved/.test(document.getElementById('libraryNotice').innerText)")
    items = ui.page.evaluate("[...document.querySelectorAll('#libraryNotice .library-notice-list li')].map(li => li.innerText)")
    worded = ui.page.evaluate("(ws) => StrategyUI.userWarnings(ws)", raw)
    assert items == worded and len(items) >= 2, (items, worded)
    lead = ui.page.inner_text("#libraryNotice").split("\n")[0]
    assert lead == f'Saved "Round 3 r3_notice_list" with {len(worded)} generator warnings:', lead
    for item in items:
        assert not re.search(r"\b[A-Z]+_[A-Z_]+\b", item), item
    _http("DELETE", server["base"] + f"/api/strategies/{by_id(ui, 'r3_notice_list')['id']}")


# ---------------------------------------------------------------------------
# Round 3 rework 2: filter modes, VIX / premium bands, side warnings, order,
# developer notes
# ---------------------------------------------------------------------------


def _gate_paragraphs(ui: Page) -> list:
    return ui.page.evaluate("[...document.querySelectorAll('#builderGateHint p')].map(p => [p.className, p.innerText])")


def test_trend_filter_needs_a_mode_to_gate(ui, server):
    """A trend strategy whose only filter is SMA (or RSI) switched on with its mode at None has no
    gate, as the backend reads it: the gate box says so, Save refuses it before sending, and
    switching the filter on brings its mode row (marked while it is None). A price mode makes it
    a gate and the backend stores it."""
    load(ui, server)
    _named_new(ui, "trend", "pcs", "r3_sma_gate")
    _set(ui, "EMA_ENABLED", "false")
    if ui.page.locator(_param("SMA_ENABLED")).count() == 0:
        _add(ui, "SMA_ENABLED")
    assert ui.page.locator(_param("SMA_PRICE_MODE")).count() == 0  # off: no mode row yet
    _set(ui, "SMA_ENABLED", "true")
    assert ui.page.locator(_param("SMA_PRICE_MODE")).count() == 1  # switched on: its mode row is shown
    assert ui.page.input_value(f"{_param('SMA_PRICE_MODE')} .param-value") == "NONE"
    sma, mode = ui.page.evaluate("['SMA_ENABLED', 'SMA_PRICE_MODE'].map(n => strategyUI.messageLabel(n))")
    warn = [t for level, t in _msgs(ui, "SMA_PRICE_MODE") if level == "warn"]
    assert warn and f"{sma} is on but {mode} is None" in warn[0], _msgs(ui, "SMA_PRICE_MODE")
    hint = ui.page.inner_text("#builderGateHint")
    assert f"{sma} is on but {mode} is None" in hint and "needs an active gate" in hint, hint
    # The backend agrees: refused.
    definition = ui.page.evaluate("strategyUI.builderDefinition()")
    verdict = _http("POST", server["base"] + "/api/strategies/validate-definition", {
        "strategy_id": "r3_sma_gate", "signal_type": "trend", "structure": "pcs", "parameters": definition["parameters"]})
    assert any("needs an active" in e for e in verdict["errors"]), verdict
    posted = []
    ui.page.on("request", lambda r: posted.append(r.url) if r.method == "POST" and r.url.endswith("/api/strategies") else None)
    _save(ui)
    assert "needs an active gate" in alert_text(ui)
    assert posted == []
    # A price mode makes the SMA filter the gate.
    _set(ui, "SMA_PRICE_MODE", "PRICE_ABOVE_SMA")
    assert ui.page.inner_text("#builderGateHint").strip() == ""
    assert not [m for m in _msgs(ui, "SMA_PRICE_MODE") if "is None" in m[1]]
    with ui.page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/strategies")) as resp:
        _save(ui)
    assert resp.value.status == 201, resp.value.text()
    wait_closed(ui)
    _http("DELETE", server["base"] + f"/api/strategies/{resp.value.json()['id']}")
    # The rule matches the backend for every case: SMA / RSI without a mode, the default EMA gate
    # dropped (another filter on, no EMA setting written) or kept (an EMA setting written).
    cases = {"sma_no_mode": {"SMA_ENABLED": True}, "rsi_no_mode": {"EMA_ENABLED": False, "RSI_ENABLED": True},
             "sma_mode": {"SMA_ENABLED": True, "SMA_PRICE_MODE": "PRICE_ABOVE_SMA"},
             "ema_kept": {"EMA_LENGTH": 30, "SMA_ENABLED": True}, "ema_mode_none": {"EMA_ENABLED": True, "EMA_PRICE_MODE": "NONE"},
             "bare": {}, "ema_off": {"EMA_ENABLED": False}}
    client = ui.page.evaluate("(cs) => Object.fromEntries(Object.entries(cs).map(([k, v]) => "
                              "[k, !!strategyUI.modelGateStatus('trend', v)]))", cases)
    for key, params in cases.items():
        verdict = _http("POST", server["base"] + "/api/strategies/validate-definition", {
            "strategy_id": "r3_gate_case", "signal_type": "trend", "structure": "pcs",
            "parameters": dict(params, STRUCTURE="pcs", SHORT_PUT_DELTA=0.2)})
        refused = any("needs an active" in e for e in verdict["errors"])
        assert client[key] == refused, (key, client[key], verdict["errors"])


def test_backend_gate_refusal_stays_until_the_values_change(ui, server):
    """The backend's gate refusal is the backend's reading of these exact values: it stays in the
    gate box even when the form reads a gate as active, until a value changes."""
    load(ui, server)
    _named_new(ui, "trend", "pcs", "r3_gate_kept")
    assert ui.page.inner_text("#builderGateHint").strip() == ""  # the default EMA gate is on
    ui.page.evaluate("""strategyUI.markProblems(strategyUI.serverChecks(['Entry model trend needs an active EMA / SMA '
        + '/ RSI filter; as written (no gate set) it would enter like the fixed-time model. Turn one on, or use '
        + 'signal_type time.'], []))""")
    shown = _gate_paragraphs(ui)
    assert len(shown) == 1 and "notice-error" in shown[0][0] and shown[0][1].startswith("Refused by the backend:"), shown
    _set(ui, "EMA_LENGTH", "30")  # any edit: the refusal was about the old values
    assert _gate_paragraphs(ui) == []


def test_vix_and_premium_bands_use_the_model_defaults(ui, server):
    """VIX Level Minimum must stay below the maximum, and for the VIX model an absent bound is its
    default (35 / 15): VIX_MIN 40 alone is refused against the cap of 35, as the backend refuses it.
    The premium band likewise. Each message is on its field and Save sends nothing."""
    load(ui, server)
    _named_new(ui, "iv", "pcs", "r3_vix_band")
    model = next(m for m in _http("GET", server["base"] + "/api/signals")["entry_models"] if m["key"] == "iv")
    cap = model["defaults"]["VIX_MAX"]
    ui.page.click(f"{_param('VIX_MAX')} .param-remove")
    _set(ui, "VIX_MIN", "40")
    errors = [t for level, t in _msgs(ui, "VIX_MIN") if level == "error"]
    assert errors and "must be below" in errors[0] and f"{cap:g}" in errors[0] and "default" in errors[0], errors
    assert _invalid(ui, "VIX_MIN")
    verdict = _http("POST", server["base"] + "/api/strategies/validate-definition", {
        "strategy_id": "r3_vix_band", "signal_type": "iv", "structure": "pcs",
        "parameters": ui.page.evaluate("strategyUI.builderDefinition().parameters")})
    assert any("must be below" in e for e in verdict["errors"]), verdict  # the backend refuses it too
    _add(ui, "VIX_MAX")
    _set(ui, "VIX_MAX", "20")
    _set(ui, "VIX_MIN", "30")
    assert _invalid(ui, "VIX_MIN") and _invalid(ui, "VIX_MAX")
    posted = []
    ui.page.on("request", lambda r: posted.append(r.url) if r.method == "POST" and r.url.endswith("/api/strategies") else None)
    _save(ui)
    assert "must be below" in alert_text(ui)
    assert posted == []
    _set(ui, "VIX_MAX", "100")  # no cap: any floor fits
    assert not _invalid(ui, "VIX_MIN") and not _invalid(ui, "VIX_MAX")
    # Premium band: the minimum must be below the maximum (0 / empty is off).
    for name, value in (("PREMIUM_MIN", "2"), ("PREMIUM_MAX", "1.5")):
        if ui.page.locator(_param(name)).count() == 0:
            _add(ui, name)
        _set(ui, name, value)
    assert _invalid(ui, "PREMIUM_MIN") and _invalid(ui, "PREMIUM_MAX")
    _set(ui, "PREMIUM_MIN", "0")
    assert not _invalid(ui, "PREMIUM_MIN") and not _invalid(ui, "PREMIUM_MAX")


def test_dual_orb_side_warning_sits_on_the_structure_field(ui, server):
    """A dual-range ORB trading one Option Structure on both sides has no Lower / Upper Structure
    row: the backend's counter-trend warning for a side is marked on the Option Structure field,
    and the Validate result only says "marked next to" for what is marked."""
    load(ui, server)
    row = by_id(ui, "orb_vix_pcs_v1")
    assert row["signal_type"] == "orb_dual_side" and "LOWER_STRUCTURE" not in row["parameters"]
    ui.page.evaluate("(u) => strategyUI.openBuilder(u)", row["id"])
    text = _validate(ui)
    side = [t for level, t in _msgs(ui, "_structure") if level == "warn"]
    assert side and re.match(r"(Lower|Upper) side:", side[0]), (side, text)
    count = len(ui.page.evaluate("[...document.querySelectorAll('#validationResult .validation-warn')]"
                                 ".map(n => n.innerText)")[0].split("\n- ")) - 1
    marked = ui.page.evaluate("document.querySelectorAll('#strategyBuilderForm .field-msg-warn[data-source=server]').length")
    assert marked >= 1, text
    if marked >= count:
        assert "marked next to" in text and "of them marked" not in text, text
    else:
        assert "of them marked next to" in text or "(not blocking)" in text, text


def test_rows_read_min_before_max_and_switches_as_yes_no(ui, server):
    """Within a section the two ends of a pair read in order (Minimum before Maximum, Days Before
    before Days After, VIX Level Minimum before Maximum) and switches read Yes / No."""
    load(ui, server)
    _new(ui, "iv", "pcs")
    _add(ui, "PREMIUM_MAX")
    _add(ui, "PREMIUM_MIN")
    _add(ui, "AVOID_FOMC")
    _set(ui, "AVOID_FOMC", "true")
    order = ui.page.evaluate("[...document.querySelectorAll('#paramEditor .param-row[data-param]')].map(r => r.dataset.param)")
    for first, second in (("PREMIUM_MIN", "PREMIUM_MAX"), ("VIX_MIN", "VIX_MAX"),
                          ("FOMC_DAYS_BEFORE", "FOMC_DAYS_AFTER")):
        assert order.index(first) < order.index(second), (first, second, order)
    menu = ui.page.evaluate("[...document.querySelectorAll('.param-add-select option')].map(o => o.value).filter(Boolean)")
    pairs = [(a, b) for a, b in (("MOVE_FROM_OPEN_MIN", "MOVE_FROM_OPEN_MAX"), ("EARLIEST_STOP_TIME", "LATEST_STOP_TIME"))
             if a in menu and b in menu]
    assert pairs, menu
    for first, second in pairs:
        assert menu.index(first) < menu.index(second), (first, second)
    options = ui.page.evaluate(f"[...document.querySelectorAll('{_param('AVOID_FOMC')} option')].map(o => [o.value, o.textContent])")
    assert options == [["true", "Yes"], ["false", "No"]], options
    assert ui.page.evaluate("strategyUI.builderDefinition().parameters.AVOID_FOMC") is True  # still saved as a boolean


def test_developer_notes_are_behind_a_technical_disclosure(ui, server):
    """Library notes written for developers (file paths, NAME=value, a quoted JSON line) are kept
    behind a closed "Technical notes" disclosure; notes written for users stay in view."""
    load(ui, server)
    rows = _http("GET", server["base"] + "/api/strategies")
    tech = by_id(ui, "orb_vix_pcs_v1")
    ui.page.evaluate("(u) => strategyUI.openBuilder(u)", tech["id"])
    box = ui.page.locator("#builderProvenance")
    visible = box.inner_text()
    assert "Technical notes" in visible, visible
    assert not re.search(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+=", visible), visible
    assert ".star" not in visible and '"id":' not in visible and "docs/" not in visible, visible
    details = box.locator("details.provenance-technical")
    assert details.get_attribute("open") is None
    box.locator("details.provenance-technical > summary").click()
    inside = details.inner_text()
    assert tech["notes"][:40] in inside and tech["source"]["quote"] in inside, inside
    ui.page.evaluate("strategyUI.closeBuilder()")
    plain = next(r for r in rows if r.get("notes")
                 and not ui.page.evaluate("(n) => StrategyUI.isTechnicalText(n)", r["notes"]))
    ui.page.evaluate("(u) => strategyUI.openBuilder(u)", plain["id"])
    text = ui.page.inner_text("#builderProvenance")
    assert f"Notes: {plain['notes'].strip()[:40]}" in text, text
    assert ui.page.locator("#builderProvenance details.provenance-technical").count() == 0


# ---------------------------------------------------------------------------
# Bundled market data and strike rules: backend wording, strike rules, the new
# settings, exact rebuilds of the canonical definitions
# ---------------------------------------------------------------------------

#: Settings added with the bundled market data (daily SMA, IV rank and level,
#: EMA crossover), the strike rules and the ITM % stop.
NEW_SETTINGS = (
    "DAILY_SMA_DAYS", "DAILY_SMA_MODE", "DAILY_SMA_PCT", "IV_RANK_MIN", "IV_RANK_MAX", "IV_MIN", "IV_MAX",
    "IV_SOURCE", "OUTSIDE_MARKET_DATA", "EMA_CROSS_FAST", "EMA_CROSS_SLOW", "EMA_CROSS_THRESHOLD_PCT",
    "EMA_CROSS_DIRECTION", "SHORT_EM_PCT", "SHORT_EM_RULE", "SHORT_PUT_OTM_PCT", "SHORT_CALL_OTM_PCT",
    "ITM_STOP_PCT",
)

PCS = {"STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.2, "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5}


def _named_twice(ui: Page, text: str) -> list[str]:
    """Settings a shown text names twice: "Label (Label)", or the label with its key ("Label (KEY)")."""
    return ui.page.evaluate("""(t) => Object.keys(strategyUI.catalogDefinitions()).filter((k) => {
        const words = strategyUI.messageLabel(k);
        const full = strategyUI.paramLabel(k);
        return [words, full].some(x => t.includes(`${x} (${words})`) || t.includes(`${x} (${full})`)
            || t.includes(`${x} (${k})`)); })""", text)


def _raw_keys(text: str) -> list[str]:
    return re.findall(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", text)


def _definition_warnings(server, params: dict, signal_type: str = "time") -> list[str]:
    result = _http("POST", server["base"] + "/api/strategies/validate-definition",
                   {"strategy_id": "fx_setting_text", "signal_type": signal_type, "parameters": params})
    assert not result["errors"], result
    return result["warnings"]


def test_backend_setting_texts_show_each_label_once(ui, server):
    """The backend writes a setting as its catalog label with the key in parentheses
    (param_catalog.setting_text: "Sessions Outside the Event Calendar (OUTSIDE_EVENT_CALENDAR)");
    the builder's wording shows the label once (never "Label (Label)"), before the NAME=value and
    bare-key rules run: the event-calendar, blackout-weekday, IV-rank never-binds and market-data
    stale texts, as the backend writes them today, and labels holding parentheses."""
    from datetime import date, timedelta

    from backend.param_catalog import canonicalise_definition, market_data_warnings
    from backend.signals import market_data as md

    load(ui, server)
    L = lambda n: ui.page.evaluate("(n) => strategyUI.messageLabel(n)", n)  # noqa: E731
    single = _definition_warnings(server, dict(PCS, DAYS_OF_WEEK="M", AVOID_FOMC=True, FOMC_DAYS_BEFORE=1))
    both = _definition_warnings(server, dict(PCS, DAYS_OF_WEEK="M", AVOID_FOMC=True, OPEX_AVOIDANCE_DAYS=1))
    caps = _definition_warnings(server, dict(PCS, VIX_MAX=35, IV_RANK_MAX=30))
    caps += _definition_warnings(server, dict(PCS, IV_MAX=60, IV_RANK_MAX=30))  # a label with parentheses
    floor = _definition_warnings(server, dict(PCS, VIX_MIN=5, IV_RANK_MIN=50))
    last = date.fromisoformat(md.coverage()[1])
    stale = []
    for extra in ({}, {"IV_RANK_MAX": 30, "EMA_CROSS_FAST": 20, "EMA_CROSS_SLOW": 40, "OUTSIDE_MARKET_DATA": "TRADE"}):
        p = canonicalise_definition(dict(PCS, DAILY_SMA_DAYS=20, DAILY_SMA_MODE="ABOVE", **extra))
        stale += [w for w in market_data_warnings(p, last + timedelta(days=30)) if "bundled market data" in w]
    raw = list(dict.fromkeys(single + both + caps + floor + stale))
    # The backend's own form of each kind (the texts this test is about).
    # (the e2e server's calendar heads-up counts from a pinned day, ui_harness.mock_server_env)
    calendar = [w for w in raw if "blackout covers only the bundled event dates" in w]
    weekday = [w for w in raw if "never falls on an allowed weekday" in w or "never fall on an allowed weekday" in w]
    binds = [w for w in raw if "never binds next to" in w]
    assert calendar and all("Sessions Outside the Event Calendar (OUTSIDE_EVENT_CALENDAR) is set to" in w
                            for w in calendar), calendar
    assert len(weekday) == 2 and all("(AVOID_FOMC)" in w for w in weekday), weekday
    assert len(binds) == 3 and any("IV Maximum (annualised %) (IV_MAX) 60" in w for w in binds), binds
    assert len(stale) == 2 and all("(OUTSIDE_MARKET_DATA) is set to" in w for w in stale), stale
    shown = ui.page.evaluate("(ws) => ws.map(w => StrategyUI.userWarning(w))", raw)
    for w, s in zip(raw, shown):
        assert not _named_twice(ui, s), (s, _named_twice(ui, s))
        assert not _raw_keys(s), (s, _raw_keys(s))
        for key in re.findall(r"\(([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)\)", w):
            assert L(key) in s, (key, s)
    by = dict(zip(raw, shown))
    oec = L("OUTSIDE_EVENT_CALENDAR")
    assert all(f"as {oec} is set to Skip session;" in by[w] for w in calendar), [by[w] for w in calendar]
    one = by[next(w for w in weekday if w in single)]
    assert one.startswith(f"{L('AVOID_FOMC')}, 1 day before / 0 after, never falls on an allowed weekday (Monday)"), one
    assert one.endswith(f"Outside those dates {oec} still decides whether a session trades."), one
    many = by[next(w for w in weekday if w in both)]
    assert f": {L('AVOID_FOMC')}, the event day only (" in many and f"; {L('OPEX_AVOIDANCE_DAYS')}, the monthly" in many, many
    texts = [by[w] for w in binds]
    assert any(t.startswith(f"{L('VIX_MAX')} 35 never binds next to {L('IV_RANK_MAX')} 30:") for t in texts), texts
    assert any(t.startswith(f"{L('VIX_MIN')} 5 never binds next to {L('IV_RANK_MIN')} 50:") for t in texts), texts
    assert any(t.startswith("IV Maximum (annualised %) 60 never binds") for t in texts), texts  # its own parentheses
    omd = L("OUTSIDE_MARKET_DATA")
    assert f"as {omd} is set to Skip session;" in by[stale[0]], by[stale[0]]
    assert (f"trade without the daily SMA filter ({L('DAILY_SMA_DAYS')}), the IV rank filter ({L('IV_RANK_MAX')}) "
            f"and the EMA crossover ({L('EMA_CROSS_FAST')} / {L('EMA_CROSS_SLOW')}), as {omd} is set to Trade") \
        in by[stale[1]], by[stale[1]]
    # The older forms keep their wording (NAME=value, a quoted log key).
    assert ui.page.evaluate("StrategyUI.userWarning('Later sessions are skipped (OUTSIDE_EVENT_CALENDAR=SKIP_SESSION), "
                            "logged as \\'event_calendar_gap\\'.')") == (
        f"Later sessions are skipped ({oec} = Skip session), logged as an event-calendar gap.")
    # Through the builder: Validate lists them, each field shows its own, all worded once.
    _new(ui, "time", "pcs")
    _set(ui, "DAYS_OF_WEEK", "Monday")
    for name, value in (("AVOID_FOMC", "true"), ("FOMC_DAYS_BEFORE", "1"), ("VIX_MAX", "35"), ("IV_RANK_MAX", "30")):
        if ui.page.locator(_param(name)).count() == 0:
            _add(ui, name)
        _set(ui, name, value)
    text = _validate(ui)
    assert "never falls on an allowed weekday" in text and "never binds next to" in text, text
    assert "blackout covers only the bundled event dates" in text, text
    assert not _named_twice(ui, text) and not _raw_keys(text), text
    for field, words in (("AVOID_FOMC", "never falls on an allowed weekday"), ("VIX_MAX", "never binds")):
        msgs = [t for level, t in _msgs(ui, field) if level == "warn" and words in t]
        assert msgs and not _named_twice(ui, msgs[0]), (field, _msgs(ui, field))


def _rows_values(ui: Page) -> dict:
    return ui.page.evaluate("strategyUI._builderValues")


def test_a_strike_rule_replaces_the_delta_of_its_side(ui, server):
    """Short Put OTM % on a put credit spread: offered, empty = by delta; given a value (0 is one:
    the strike nearest spot) it replaces Short Put Delta and its bounds, which the menu then no
    longer offers, so the definition never chooses the strike twice. Emptied or removed, the
    delta comes back with the value it had."""
    load(ui, server)
    _new(ui, "time", "pcs")
    assert _rows_values(ui)["SHORT_PUT_DELTA"] == 0.2  # the structure's leg at its catalog default
    menu = _addable(ui)
    assert "SHORT_PUT_OTM_PCT" in menu and "SHORT_EM_PCT" in menu
    assert "SHORT_CALL_OTM_PCT" not in menu and "SHORT_EM_RULE" not in menu  # no sold call; no rule without EM
    _set(ui, "SHORT_PUT_DELTA", "0.25")
    _add(ui, "SHORT_PUT_DELTA_MIN")
    _set(ui, "SHORT_PUT_DELTA_MIN", "0.1")
    _add(ui, "SHORT_PUT_OTM_PCT")
    control = f"{_param('SHORT_PUT_OTM_PCT')} .param-value"
    assert ui.page.input_value(control) == "" and ui.page.get_attribute(control, "placeholder") == "empty = by delta"
    assert ui.page.get_attribute(control, "min") == "0"
    assert "SHORT_PUT_DELTA" in _rows_values(ui)  # an empty rule chooses nothing yet
    _set(ui, "SHORT_PUT_OTM_PCT", "0")
    values = _rows_values(ui)
    assert values["SHORT_PUT_OTM_PCT"] == 0
    assert not {"SHORT_PUT_DELTA", "SHORT_PUT_DELTA_MIN"} & set(values), values
    assert not {"SHORT_PUT_DELTA", "SHORT_PUT_DELTA_MIN", "SHORT_PUT_DELTA_MAX"} & _addable(ui)
    notice = ui.page.inner_text("#builderNotices")
    label = ui.page.evaluate("strategyUI.messageLabel('SHORT_PUT_OTM_PCT')")
    assert f"{label} now places the put strike" in notice and "Short Put Delta" in notice, notice
    assert "SHORT_PUT" not in notice, notice
    params = ui.page.evaluate("strategyUI.builderDefinition().parameters")
    assert params["SHORT_PUT_OTM_PCT"] == 0 and "SHORT_PUT_DELTA" not in params, params
    assert not ui.page.evaluate("strategyUI.builderChecks().filter(c => c.level === 'error').map(c => c.text)")
    with ui.page.expect_response(lambda r: r.url.endswith("/api/strategies/validate-definition")) as resp:
        text = _validate(ui)
    answer = resp.value.json()
    assert answer["valid"] and not answer["errors"], answer
    assert "two ways" not in text and "Mock check only" in text, text
    # Emptied: chosen by delta again, at the value the rule replaced.
    _set(ui, "SHORT_PUT_OTM_PCT", "")
    values = _rows_values(ui)
    assert values["SHORT_PUT_DELTA"] == 0.25 and "SHORT_PUT_OTM_PCT" in values, values
    assert "chosen by delta again" in ui.page.inner_text("#builderNotices")
    # Removed with its button: the same.
    _set(ui, "SHORT_PUT_OTM_PCT", "1.5")
    assert "SHORT_PUT_DELTA" not in _rows_values(ui)
    ui.page.click(f"{_param('SHORT_PUT_OTM_PCT')} .param-remove")
    values = _rows_values(ui)
    assert values["SHORT_PUT_DELTA"] == 0.25 and "SHORT_PUT_OTM_PCT" not in values, values


def test_the_expected_move_places_both_strikes_and_brings_its_rule(ui, server):
    """Short Strikes at Expected Move % on an iron condor replaces both short deltas and every
    OTM %; Expected Move Rule is offered only with it and goes with it."""
    load(ui, server)
    _new(ui, "time", "ic")
    values = _rows_values(ui)
    assert values["SHORT_PUT_DELTA"] == 0.2 and values["SHORT_CALL_DELTA"] == 0.2, values
    _add(ui, "SHORT_PUT_OTM_PCT")
    _set(ui, "SHORT_PUT_OTM_PCT", "1")
    assert "SHORT_PUT_DELTA" not in _rows_values(ui) and "SHORT_CALL_DELTA" in _rows_values(ui)
    assert "SHORT_EM_RULE" not in _addable(ui)
    _add(ui, "SHORT_EM_PCT")
    assert "SHORT_EM_RULE" in _addable(ui)
    _set(ui, "SHORT_EM_PCT", "0")  # 0 = the strikes nearest spot: a value
    values = _rows_values(ui)
    assert values["SHORT_EM_PCT"] == 0, values
    assert not [k for k in values if re.fullmatch(r"SHORT_(PUT|CALL)_(DELTA(_MIN|_MAX)?|OTM_PCT)", k)], values
    menu = _addable(ui)
    assert not [k for k in menu if re.fullmatch(r"SHORT_(PUT|CALL)_(DELTA(_MIN|_MAX)?|OTM_PCT)", k)], sorted(menu)
    _add(ui, "SHORT_EM_RULE")
    defs = _catalog_defs(server)
    options = ui.page.evaluate(f"[...document.querySelectorAll('{_param('SHORT_EM_RULE')} option')].map(o => [o.value, o.textContent])")
    assert [o for o, _ in options] == defs["SHORT_EM_RULE"]["options"], options
    assert dict(options)["BREAKEVENS"] == "Breakevens", options
    assert _rows_values(ui)["SHORT_EM_RULE"] == defs["SHORT_EM_RULE"]["default"]
    _set(ui, "SHORT_EM_RULE", "BREAKEVENS")
    _set(ui, "SHORT_EM_PCT", "100")
    with ui.page.expect_response(lambda r: r.url.endswith("/api/strategies/validate-definition")) as resp:
        _validate(ui)
    assert resp.value.json()["valid"], resp.value.json()
    # Removing the expected move removes its rule and hands both strikes back to delta.
    ui.page.click(f"{_param('SHORT_EM_PCT')} .param-remove")
    values = _rows_values(ui)
    assert "SHORT_EM_RULE" not in values and values["SHORT_CALL_DELTA"] == 0.2, values
    assert values["SHORT_PUT_DELTA"] == 0.2, values  # the value the first rule replaced
    notice = ui.page.inner_text("#builderNotices")
    assert "Expected Move Rule went with it" in notice and "chosen by delta again" in notice, notice


def test_one_sided_otm_on_an_iron_condor_gets_a_heads_up(ui, server):
    """An iron condor with an OTM % on one side whose other side has no delta takes the catalog
    default delta there; the backend accepts it, the builder says so next to the OTM % field."""
    load(ui, server)
    _new(ui, "time", "ic")
    _add(ui, "SHORT_PUT_OTM_PCT")
    _set(ui, "SHORT_PUT_OTM_PCT", "1")
    heads_up = lambda: [t for level, t in _msgs(ui, "SHORT_PUT_OTM_PCT") if level == "warn" and "Only the put strike" in t]  # noqa: E731
    assert not heads_up()  # the call side has its own delta (0.2, written)
    ui.page.click(f"{_param('SHORT_CALL_DELTA')} .param-remove")
    (text,) = heads_up()
    assert ("the call strike is chosen by delta, and with Short Call Delta not set it takes the catalog default 0.2"
            in text), text
    assert "Short Call OTM %" in text and not _raw_keys(text), text
    assert not ui.page.evaluate("strategyUI.builderChecks().filter(c => c.level === 'error').length")
    with ui.page.expect_response(lambda r: r.url.endswith("/api/strategies/validate-definition")) as resp:
        _validate(ui)
    assert resp.value.json()["valid"], resp.value.json()  # the backend behaviour is unchanged
    assert heads_up(), _msgs(ui, "SHORT_PUT_OTM_PCT")
    _add(ui, "SHORT_CALL_OTM_PCT")
    _set(ui, "SHORT_CALL_OTM_PCT", "1")
    assert not heads_up()


def test_structure_changes_keep_strike_rules_consistent(ui, server):
    """A structure that sells no strike drops the strike rules (listed); one that sells the side
    keeps them and adds no delta for a ruled side."""
    load(ui, server)
    _new(ui, "time", "pcs")
    _add(ui, "SHORT_PUT_OTM_PCT")
    _set(ui, "SHORT_PUT_OTM_PCT", "1")
    ui.page.select_option("#sbStructure", "ic")
    values = _rows_values(ui)
    assert values["SHORT_PUT_OTM_PCT"] == 1 and "SHORT_PUT_DELTA" not in values, values
    assert values["SHORT_CALL_DELTA"] == 0.2, values  # the call leg is new: by delta at its default
    ui.page.select_option("#sbStructure", "put_debit_spread")
    values = _rows_values(ui)
    assert "SHORT_PUT_OTM_PCT" not in values and values["SHORT_PUT_DELTA"] == 0.2, values
    notice = ui.page.inner_text("#builderNotices")
    assert "Removed" in notice and "Short Put OTM %" in notice, notice
    assert not {"SHORT_PUT_OTM_PCT", "SHORT_EM_PCT", "SHORT_EM_RULE"} & _addable(ui)
    ui.page.select_option("#sbStructure", "short_strangle")
    _add(ui, "SHORT_EM_PCT")
    _set(ui, "SHORT_EM_PCT", "80")
    _add(ui, "SHORT_EM_RULE")
    ui.page.select_option("#sbStructure", "long_straddle")
    values = _rows_values(ui)
    assert not {"SHORT_EM_PCT", "SHORT_EM_RULE"} & set(values), values


def test_a_saved_row_choosing_a_strike_twice_is_marked(ui, server):
    """Stored before the check (no import refusal): both fields show the backend's refusal."""
    row = {"name": "Two ways", "strategy_id": "fx_two_ways", "signal_type": "time",
           "parameters": dict(PCS, SHORT_PUT_OTM_PCT=1.0)}
    with legacy_rows(server, [row]) as ids:
        load(ui, server)
        ui.page.evaluate("(u) => strategyUI.openBuilder(u)", ids["fx_two_ways"])
        assert ui.page.evaluate("strategyUI.collectBuilderParams()") == row["parameters"]  # shown as stored
        for field in ("SHORT_PUT_OTM_PCT", "SHORT_PUT_DELTA"):
            errors = [t for level, t in _msgs(ui, field) if level == "error"]
            assert errors and "choose the put strike in two ways" in errors[0], (field, _msgs(ui, field))
            assert _invalid(ui, field)
        ui.page.evaluate("strategyUI.closeBuilder()")


def test_new_settings_render_from_the_catalog(ui, server):
    """Each new setting comes from GET /api/params/catalog: offered by its category's add menu,
    shown in its section with its label, unit, help text and select options in words; empty means
    what the catalog says, and 0 is accepted where it is a value."""
    defs = _catalog_defs(server)
    for name in NEW_SETTINGS:
        assert name in defs and defs[name].get("support") not in ("unsupported", "informational"), name
    load(ui, server)
    _new(ui, "time", "ic")
    chips = ui.page.evaluate("Object.fromEntries(Object.entries(StrategyUI.UNIT_INFO).map(([k, v]) => [k, v.chip]))")
    for name in NEW_SETTINGS:
        d = defs[name]
        assert name in _addable(ui) or name in _rows_values(ui), name
        if name not in _rows_values(ui):
            menu = ui.page.locator(f"#paramEditor section[data-category={d['group']}] .param-add-select")
            assert menu.locator(f"option[value='{name}']").count() == 1, (name, d["group"])
            menu.select_option(name)
        row = ui.page.locator(_param(name))
        assert row.count() == 1, name
        info = ui.page.evaluate("""(n) => { const r = document.querySelector(`#paramEditor .param-row[data-param="${n}"]`);
            const sec = r.closest('.param-section'); const name = sec && sec.querySelector('.param-section-name');
            const chip = r.querySelector('.unit-chip'); const v = r.querySelector('.param-value');
            return {category: r.closest('section.param-category').dataset.category, section: name ? name.textContent : null,
                label: r.querySelector('.param-label').textContent, title: r.querySelector('.param-label').title,
                chip: chip ? chip.textContent : null, tag: v.tagName, type: v.type, min: v.getAttribute('min'),
                max: v.getAttribute('max'), placeholder: v.getAttribute('placeholder'),
                options: v.tagName === 'SELECT' ? [...v.options].map(o => [o.value, o.textContent]) : null}; }""", name)
        assert info["category"] == d["group"], (name, info)
        assert info["section"] in (None, d["section"]), (name, info)
        assert info["label"] == d["label"], (name, info)
        assert d["description"] in info["title"], (name, info)
        assert info["chip"] == chips.get(d.get("unit")), (name, info)
        if d["param_type"] == "select":
            assert [v for v, _ in info["options"] if v] == d["options"], (name, info)
            for value, words in info["options"]:
                assert words and not re.fullmatch(r"[A-Z0-9_]+", words) or words in ("VIX",), (name, words)
            expected = d["default"] if d["default"] is not None else d["options"][0]
            assert _rows_values(ui)[name] == expected, (name, _rows_values(ui)[name])
        else:
            assert info["tag"] == "INPUT" and info["type"] == "number", (name, info)
            assert float(info["min"]) == d["min_value"], (name, info)
            assert float(info["max"]) == d["max_value"], (name, info)
            if d["default"] is None:
                assert info["placeholder"].startswith("empty = "), (name, info)
    # Several sections are shown, so each row sits under its catalog section name.
    assert ui.page.locator("#paramEditor .param-section-name").count() > 1
    # Empty means what the catalog says.
    placeholder = lambda n: ui.page.get_attribute(f"{_param(n)} .param-value", "placeholder")  # noqa: E731
    assert placeholder("SHORT_CALL_OTM_PCT") == "empty = by delta" and placeholder("SHORT_EM_PCT") == "empty = by delta"
    assert placeholder("ITM_STOP_PCT") == "empty = off" and placeholder("IV_RANK_MIN") == "empty = off"
    assert placeholder("DAILY_SMA_PCT") == "empty = at or beyond the SMA", placeholder("DAILY_SMA_PCT")
    # 0 is a value where the catalog allows it: the strike nearest spot, the stop off.
    for name in ("SHORT_EM_PCT", "SHORT_CALL_OTM_PCT", "ITM_STOP_PCT"):
        assert defs[name]["min_value"] == 0, name
    ui.page.evaluate("strategyUI.closeBuilder()")
    _new(ui, "time", "pcs")
    for name in ("SHORT_PUT_OTM_PCT", "ITM_STOP_PCT"):
        _add(ui, name)
        _set(ui, name, "0")
    params = ui.page.evaluate("strategyUI.builderDefinition().parameters")
    assert params["SHORT_PUT_OTM_PCT"] == 0 and params["ITM_STOP_PCT"] == 0, params
    assert not ui.page.evaluate("strategyUI.builderChecks().filter(c => c.level === 'error').map(c => c.text)")
    with ui.page.expect_response(lambda r: r.url.endswith("/api/strategies/validate-definition")) as resp:
        _validate(ui)
    assert resp.value.json()["valid"], resp.value.json()
    _set(ui, "ITM_STOP_PCT", "")  # empty = off: not sent
    assert "ITM_STOP_PCT" not in ui.page.evaluate("strategyUI.builderDefinition().parameters")
    # A filter on bundled data needs its companion (the backend refuses it alone): marked at once.
    _add(ui, "DAILY_SMA_DAYS")
    _set(ui, "DAILY_SMA_DAYS", "20")
    errors = [t for level, t in _msgs(ui, "DAILY_SMA_DAYS") if level == "error"]
    assert errors and "needs Daily SMA Price Relationship" in errors[0] and "Above or Below" in errors[0], errors
    _add(ui, "DAILY_SMA_MODE")
    assert not [t for level, t in _msgs(ui, "DAILY_SMA_DAYS") if level == "error"]
    _add(ui, "EMA_CROSS_FAST")
    _set(ui, "EMA_CROSS_FAST", "20")
    errors = [t for level, t in _msgs(ui, "EMA_CROSS_FAST") if level == "error"]
    assert errors and "needs both periods" in errors[0], errors


def test_trend_gates_on_bundled_data_count_as_gates(ui, server):
    """trend's gate_params include Daily SMA Days and EMA Crossover Fast Period: either one set is
    an active gate (the default EMA gate switched off or not), so the builder neither warns that
    the gate is off nor blocks Save, as the backend accepts it."""
    load(ui, server)
    _new(ui, "trend", "pcs")
    _set(ui, "EMA_ENABLED", "false")
    assert ui.page.evaluate("strategyUI.modelGateStatus('trend', strategyUI._builderValues)") is not None
    for name, value in (("DAILY_SMA_DAYS", "20"), ("DAILY_SMA_MODE", "ABOVE")):
        _add(ui, name)
        _set(ui, name, value)
    assert ui.page.evaluate("strategyUI.modelGateStatus('trend', strategyUI._builderValues)") is None
    assert "needs an active gate" not in ui.page.inner_text("#builderGateHint")
    with ui.page.expect_response(lambda r: r.url.endswith("/api/strategies/validate-definition")) as resp:
        _validate(ui)
    assert resp.value.json()["valid"], resp.value.json()
    ui.page.evaluate("strategyUI.closeBuilder()")
    _new(ui, "trend", "long_straddle")
    for name in ("EMA_ENABLED", "EMA_LENGTH", "EMA_PRICE_MODE"):
        ui.page.click(f"{_param(name)} .param-remove")
    for name, value in (("EMA_CROSS_FAST", "20"), ("EMA_CROSS_SLOW", "40")):
        _add(ui, name)
        _set(ui, name, value)
    assert ui.page.evaluate("strategyUI.modelGateStatus('trend', strategyUI._builderValues)") is None


#: Rows set first when rebuilding: they bring or swap other rows (exit method,
#: blackout switches, entries per day) or decide how strikes are chosen.
_REBUILD_FIRST = ("EXIT_METHOD", "AVOID_FOMC", "AVOID_CPI", "AVOID_NFP", "MAX_DAILY_TRADES", "SHORT_EM_PCT",
                  "SHORT_PUT_OTM_PCT", "SHORT_CALL_OTM_PCT")


def _control_value(defs: dict, name: str, value) -> str:
    """What a user types or picks in a row's control for a stored value."""
    d = defs.get(name) or {}
    kind = d.get("param_type", "number")
    if kind == "boolean" or isinstance(value, bool):
        return "true" if value else "false"
    if kind == "list" or isinstance(value, list):
        return ", ".join(str(x) for x in value)
    if kind == "select":
        return next((o for o in d.get("options") or [] if str(o).lower() == str(value).lower()), str(value))
    return str(value)


def _rebuild(ui: Page, defs: dict, row: dict) -> dict:
    """Build a canonical definition through the builder as a user would: entry model, structure,
    each setting from its add menu and its own control, then the rows it does not have removed with
    their x button. Returns the builder's definition."""
    params = row["parameters"]
    _new(ui, row["signal_type"], params["STRUCTURE"])
    names = sorted((n for n in params if n != "STRUCTURE"),
                   key=lambda n: _REBUILD_FIRST.index(n) if n in _REBUILD_FIRST else len(_REBUILD_FIRST))
    for name in names:
        if name not in _rows_values(ui):
            assert name in _addable(ui), (row["strategy_id"], name, "not offered by the add menu")
            _add(ui, name)
        _set(ui, name, _control_value(defs, name, params[name]))
    # A strike placed by a rule was never given a delta as well (the backend refuses both).
    values = _rows_values(ui)
    for side in ("PUT", "CALL"):
        if params.get("SHORT_EM_PCT") is not None or params.get(f"SHORT_{side}_OTM_PCT") is not None:
            assert f"SHORT_{side}_DELTA" not in values, (row["strategy_id"], side, values)
    for _ in range(60):
        extra = [k for k in _rows_values(ui) if k != "STRUCTURE" and k not in params]
        if not extra:
            break
        ui.page.click(f"{_param(extra[0])} .param-remove")
    return ui.page.evaluate("strategyUI.builderDefinition()")


def test_bundled_and_strike_rule_definitions_rebuild_exactly(ui, server):
    """Every canonical definition that needs bundled market data (16) and every one with a new
    setting (strike rules, IV source, ITM stop) is reproduced exactly by building it in the
    builder: the same definition after the backend's canonicalisation, accepted, and the same
    generated code."""
    from backend.param_catalog import canonicalise_definition
    from backend.signals.market_data import BUNDLED_DATA_HEADER
    from backend.starlark_gen import generate_strategy_code

    defs = _catalog_defs(server)
    rows = _canonical()["strategies"]
    # Bundled market data is always on: the definitions that read it are those whose code embeds it.
    bundled = [r for r in rows if BUNDLED_DATA_HEADER in generate_strategy_code(
        r["strategy_id"], dict(r["parameters"], signal_type=r["signal_type"]))]
    assert len(bundled) == 16, [r["strategy_id"] for r in bundled]
    chosen = bundled + [r for r in rows if r not in bundled and set(r["parameters"]) & set(NEW_SETTINGS)]
    assert {"zero_dte_breakeven_ic", "ccs_iv_rank_breakout"} <= {r["strategy_id"] for r in chosen}
    load(ui, server)
    for row in chosen:
        built = _rebuild(ui, defs, row)
        sid = row["strategy_id"]
        assert built["problems"] == [] and built["signalType"] == row["signal_type"], (sid, built)
        assert built["structure"] == row["parameters"]["STRUCTURE"], (sid, built)
        assert canonicalise_definition(built["parameters"]) == canonicalise_definition(row["parameters"]), (
            sid, built["parameters"], row["parameters"])
        errors = ui.page.evaluate("strategyUI.builderChecks().filter(c => c.level === 'error').map(c => c.text)")
        assert not errors, (sid, errors)
        answers = [_http("POST", server["base"] + "/api/strategies/validate-definition",
                         {"strategy_id": sid, "signal_type": row["signal_type"], "parameters": p})
                   for p in (built["parameters"], row["parameters"])]
        assert all(a["valid"] and not a["errors"] for a in answers), (sid, answers)
        # The same code, up to the header's generation time and the spelling of whole numbers
        # (typed 50 is sent as 50, the file's 50.0 as 50.0).
        whole = lambda code: re.sub(r"\b(\d+)\.0\b", r"\1",  # noqa: E731
                                    re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z?", "<time>", code))
        assert whole(answers[0]["starlark_code"]) == whole(answers[1]["starlark_code"]), sid
        ui.page.evaluate("strategyUI.closeBuilder()")


# ---------------------------------------------------------------------------
# Daily RSI filter (DAILY_RSI_PERIOD / _LEVEL / _MODE, bundled market data)
# ---------------------------------------------------------------------------

DAILY_RSI = ("DAILY_RSI_PERIOD", "DAILY_RSI_LEVEL", "DAILY_RSI_MODE")


def _verdict(server, params: dict, signal_type: str = "time") -> dict:
    return _http("POST", server["base"] + "/api/strategies/validate-definition", {
        "strategy_id": "r4_rsi_case", "signal_type": signal_type, "structure": "pcs",
        "parameters": dict(params, STRUCTURE="pcs", SHORT_PUT_DELTA=0.2)})


def test_daily_rsi_rows_follow_the_catalog(ui, server):
    """The three daily RSI rows render from the catalog: label, unit chip (the level is RSI points,
    said in the chip's help), section, Custom badge, options in words, empty = off."""
    defs = _catalog_defs(server)
    assert all(n in defs for n in DAILY_RSI), "the catalog has no daily RSI filter"
    load(ui, server)
    _new(ui, "time", "pcs")
    assert set(DAILY_RSI) <= _addable(ui)
    menu = ui.page.evaluate("""[...document.querySelectorAll('.param-add-select')].find(s =>
        s.querySelector("option[value='DAILY_RSI_PERIOD']")).getAttribute('aria-label')""")
    assert menu == "Add Entry parameter", menu
    for name in DAILY_RSI:
        _add(ui, name)
    for name in DAILY_RSI:
        row = _param(name)
        assert ui.page.inner_text(f"{row} .param-label") == defs[name]["label"], name
        assert ui.page.text_content(f"{row} .badge") == "Custom", name
        section = ui.page.evaluate("""(s) => { const r = document.querySelector(s);
            const box = r.closest('.param-section'); const n = box && box.querySelector('.param-section-name');
            return n ? n.textContent : null; }""", row)
        assert section == defs[name]["section"] == "Entry Filters", (name, section)
    order = ui.page.evaluate("[...document.querySelectorAll('#paramEditor .param-row[data-param^=DAILY_RSI_]')].map(r => r.dataset.param)")
    assert order == ["DAILY_RSI_PERIOD", "DAILY_RSI_MODE", "DAILY_RSI_LEVEL"], order  # read as one rule
    period = ui.page.locator(f"{_param('DAILY_RSI_PERIOD')} .unit-chip")
    assert period.get_attribute("data-unit") == defs["DAILY_RSI_PERIOD"]["unit"] == "count" and period.inner_text() == "#"
    level = ui.page.locator(f"{_param('DAILY_RSI_LEVEL')} .unit-chip")
    # The catalog unit stays the chip's (data-unit, text); its help says which points.
    assert level.get_attribute("data-unit") == defs["DAILY_RSI_LEVEL"]["unit"] and level.inner_text() == "pts"
    assert "RSI points on its 0-100 scale" in level.get_attribute("title"), level.get_attribute("title")
    assert "SPX" not in level.get_attribute("title").replace("not SPX points", "")
    vix = ui.page.evaluate("(d) => strategyUI.unitChip(d, d.unit, '', 'VIX_MIN').title", defs["VIX_MIN"])
    assert "VIX index points" in vix, vix
    options = ui.page.evaluate(f"[...document.querySelectorAll('{_param('DAILY_RSI_MODE')} option')].map(o => [o.value, o.textContent])")
    assert options == [["ABOVE", "Above"], ["BELOW", "Below"]], options
    for name in ("DAILY_RSI_PERIOD", "DAILY_RSI_LEVEL"):
        control = f"{_param(name)} .param-value"
        assert ui.page.input_value(control) == "", name  # catalog default: empty = off
        bounds = [ui.page.get_attribute(control, a) for a in ("min", "max")]
        if bounds[0] is not None:
            assert [float(b) for b in bounds] == [defs[name]["min_value"], defs[name]["max_value"]], (name, bounds)
    assert not set(DAILY_RSI[:2]) & set(ui.page.evaluate("Object.keys(strategyUI.collectBuilderParams())"))


def test_daily_rsi_checks_match_the_backend(ui, server):
    """The builder's own checks of the daily RSI filter say what the backend says (refusals block
    Save before anything is sent, no-effect settings are heads-ups next to their field), and
    each case is checked against the backend's verdict for the same values."""
    load(ui, server)
    _named_new(ui, "time", "pcs", "r4_rsi_checks")
    labels = ui.page.evaluate("(ns) => ns.map(n => strategyUI.messageLabel(n))", list(DAILY_RSI))
    period, level, mode = labels
    _add(ui, "DAILY_RSI_PERIOD")
    _set(ui, "DAILY_RSI_PERIOD", "14")
    errors = [t for lvl, t in _msgs(ui, "DAILY_RSI_PERIOD") if lvl == "error"]
    assert any(f"{period} 14 needs {mode}" in t for t in errors), _msgs(ui, "DAILY_RSI_PERIOD")
    assert any(f"{period} 14 needs {level}" in t for t in errors), _msgs(ui, "DAILY_RSI_PERIOD")
    assert _invalid(ui, "DAILY_RSI_PERIOD")
    verdict = _verdict(server, {"DAILY_RSI_PERIOD": 14})
    assert any("needs DAILY_RSI_MODE" in e for e in verdict["errors"]), verdict
    assert any("needs DAILY_RSI_LEVEL" in e for e in verdict["errors"]), verdict
    posted = []
    ui.page.on("request", lambda r: posted.append(r.url) if r.method == "POST" and r.url.endswith("/api/strategies") else None)
    _save(ui)
    text = alert_text(ui)
    assert f"needs {mode}" in text and "DAILY_RSI" not in text, text
    assert posted == []
    _add(ui, "DAILY_RSI_MODE")
    assert ui.page.input_value(f"{_param('DAILY_RSI_MODE')} .param-value") == "ABOVE"  # the first option
    _add(ui, "DAILY_RSI_LEVEL")
    cases = [  # (mode, level, client level on DAILY_RSI_LEVEL, fragment, backend: 'error' / 'warn' / None)
        ("ABOVE", "0", "warn", "has no effect with", "warn"),
        ("BELOW", "100", "warn", "has no effect with", "warn"),
        ("ABOVE", "100", "error", "can never pass", "error"),
        ("BELOW", "0", "error", "can never pass", "error"),
        ("BELOW", "101", "error", "must be from 0 to 100", "error"),
        ("BELOW", "35", None, None, None),
    ]
    for m, x, want, fragment, backend in cases:
        _set(ui, "DAILY_RSI_MODE", m)
        _set(ui, "DAILY_RSI_LEVEL", x)
        shown = _msgs(ui, "DAILY_RSI_LEVEL")
        client = [(lvl, t) for lvl, t in shown if lvl == want and fragment in t] if want else shown
        assert (bool(client) if want else not [s for s in shown if s[0] == "error"]), (m, x, shown)
        verdict = _verdict(server, {"DAILY_RSI_PERIOD": 14, "DAILY_RSI_LEVEL": float(x), "DAILY_RSI_MODE": m})
        rsi_errors = [e for e in verdict["errors"] if "DAILY_RSI" in e]
        rsi_warns = [w for w in verdict["warnings"] if "DAILY_RSI_LEVEL" in w and "no effect" in w]
        if backend == "error":
            assert rsi_errors, (m, x, verdict)
        elif backend == "warn":
            assert rsi_warns and not rsi_errors, (m, x, verdict)
        else:
            assert not rsi_errors and not rsi_warns, (m, x, verdict)
        assert not [t for lvl, t in _msgs(ui, "DAILY_RSI_PERIOD") if lvl == "error"], (m, x)
    # Without the period the other two do nothing (a heads-up, as the backend says).
    ui.page.click(f"{_param('DAILY_RSI_PERIOD')} .param-remove")
    for name in ("DAILY_RSI_LEVEL", "DAILY_RSI_MODE"):
        warn = [t for lvl, t in _msgs(ui, name) if lvl == "warn"]
        assert any(f"no effect without {period}" in t for t in warn), (name, _msgs(ui, name))
    verdict = _verdict(server, {"DAILY_RSI_LEVEL": 35, "DAILY_RSI_MODE": "BELOW"})
    assert not verdict["errors"] and any("no effect without DAILY_RSI_PERIOD" in w for w in verdict["warnings"]), verdict


def test_an_rsi_gated_benchmark_is_built_exactly(ui, server):
    """whisper_benchmark_0931_pcs with a daily RSI(14) at or below 35, built from New Strategy row by
    row: the stored definition is exactly the intended one, and its code carries the RSI gate."""
    rows = _http("GET", server["base"] + "/api/strategies")
    ref = next(s for s in rows if s["strategy_id"] == "whisper_benchmark_0931_pcs")
    target = dict(ref["parameters"], DAILY_RSI_PERIOD=14, DAILY_RSI_LEVEL=35, DAILY_RSI_MODE="BELOW")
    load(ui, server)
    _named_new(ui, ref["signal_type"], target["STRUCTURE"], "r4_rsi_benchmark")
    for name in list(ui.page.evaluate("Object.keys(strategyUI._builderValues)")):
        if name != "STRUCTURE" and name not in target and ui.page.locator(_param(name)).count():
            ui.page.click(f"{_param(name)} .param-remove")
    for name, value in target.items():
        if name == "STRUCTURE":
            continue
        if ui.page.locator(_param(name)).count() == 0:
            _add(ui, name)
        if isinstance(value, list):
            assert ui.page.evaluate("(n) => strategyUI.collectBuilderParams()[n]", name) == value, name
            continue
        _set(ui, name, str(value))
    built = ui.page.evaluate("strategyUI.collectBuilderParams()")
    assert built == target, {k: (built.get(k), target.get(k)) for k in set(built) | set(target) if built.get(k) != target.get(k)}
    assert ui.page.inner_text("#builderGateHint").strip() == ""
    assert not [m for n in DAILY_RSI for m in _msgs(ui, n)], [(n, _msgs(ui, n)) for n in DAILY_RSI]
    with ui.page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/strategies")) as resp:
        _save(ui)
    assert resp.value.status == 201, resp.value.text()
    made = resp.value.json()
    try:
        wait_closed(ui)
        stored = next(s for s in _http("GET", server["base"] + "/api/strategies") if s["id"] == made["id"])
        assert stored["parameters"] == target, stored["parameters"]
        assert stored["signal_type"] == ref["signal_type"]
        code = _http("GET", server["base"] + f"/api/strategies/{made['id']}")["starlark_code"]
        assert "Daily RSI(14)" in code, code[:2000]
    finally:
        _http("DELETE", server["base"] + f"/api/strategies/{made['id']}")


def test_a_trend_strategy_gated_by_the_daily_rsi_alone_can_be_saved(ui, server):
    """trend with the EMA gate off and only the daily RSI on is a gated trend strategy (the backend's
    reading: DAILY_RSI_PERIOD is one of trend's gates): no "needs an active gate", Save stores it."""
    load(ui, server)
    _named_new(ui, "trend", "pcs", "r4_trend_rsi")
    _set(ui, "EMA_ENABLED", "false")
    hint = ui.page.inner_text("#builderGateHint")
    assert "needs an active gate" in hint and "Daily RSI Period" in hint, hint  # names the value gates too
    for name, value in (("DAILY_RSI_PERIOD", "14"), ("DAILY_RSI_MODE", "BELOW"), ("DAILY_RSI_LEVEL", "35")):
        _add(ui, name)
        _set(ui, name, value)
    assert ui.page.inner_text("#builderGateHint").strip() == ""
    with ui.page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/strategies")) as resp:
        _save(ui)
    assert resp.value.status == 201, resp.value.text()
    wait_closed(ui)
    _http("DELETE", server["base"] + f"/api/strategies/{resp.value.json()['id']}")
    rsi = {"DAILY_RSI_PERIOD": 14, "DAILY_RSI_LEVEL": 35, "DAILY_RSI_MODE": "BELOW"}
    cases = {"rsi_alone": dict(rsi, EMA_ENABLED=False), "rsi_and_ema": dict(rsi),
             "rsi_period_text": dict(rsi, EMA_ENABLED=False, DAILY_RSI_PERIOD="14"),
             "ema_off": {"EMA_ENABLED": False}}
    client = ui.page.evaluate("(cs) => Object.fromEntries(Object.entries(cs).map(([k, v]) => "
                              "[k, !!strategyUI.modelGateStatus('trend', v)]))", cases)
    for key, params in cases.items():
        verdict = _verdict(server, params, signal_type="trend")
        refused = any("needs an active" in e for e in verdict["errors"])
        assert client[key] == refused, (key, client[key], verdict["errors"])


# ---------------------------------------------------------------------------
# Graduated take profit / stop loss: the hint for the structure's premium, the
# placeholder, the "Reads as" line and client checks that match the backend's
# ---------------------------------------------------------------------------


def _grad(ui: Page, name: str) -> dict:
    """Placeholder, hint lines, the shown "Reads as" line (None when hidden) of a graduated row."""
    return ui.page.evaluate("""(n) => { const r = document.querySelector(`#paramEditor .param-row[data-param="${n}"]`);
        const input = r.querySelector('.param-value');
        const hint = r.querySelector('.graduated-hint');
        const reading = r.querySelector('.graduated-reading');
        const box = hint.getBoundingClientRect();
        return {placeholder: input.placeholder, value: input.value,
                hint: [...hint.querySelectorAll('.graduated-hint-line')].map(s => s.textContent),
                reading: reading.hidden ? null : reading.textContent,
                readingError: reading.classList.contains('graduated-reading-error'),
                linked: (input.getAttribute('aria-describedby') || '').split(' ').includes(hint.id)
                    && (input.getAttribute('aria-describedby') || '').split(' ').includes(reading.id),
                shown: box.height > 0 && getComputedStyle(hint).visibility === 'visible'}; }""", name)


#: (structure, method, value, extra parameters, expected: "ok" / "error" / "warn").
GRADUATED_CASES = [
    ("pcs", "graduated_tp", "(30,50),(60,25)", {}, "ok"),
    ("pcs", "graduated_tp", "(60,25),(30,50)", {}, "ok"),
    ("pcs", "graduated_tp", "(30,25),(60,50)", {}, "ok"),  # a rising target: one target per window
    ("pcs", "graduated_tp", "(30,100)", {}, "warn"),  # closes only at a $0 cost to close
    ("put_debit_spread", "graduated_tp", "(30,100)", {}, "ok"),
    ("pcs", "graduated_tp", "(30.5,50),(60,25)", {}, "ok"),
    ("pcs", "graduated_tp", "[[30, 50], [60, 25]]", {}, "ok"),
    ("pcs", "graduated_tp", [[30, 50], [60, 25]], {}, "ok"),
    ("pcs", "graduated_tp", "(30,150)", {}, "error"),
    ("ic", "graduated_tp", "(30,50),(60,101)", {}, "error"),
    ("short_straddle", "graduated_tp", "(30,120)", {}, "error"),
    ("pcs", "graduated_tp", "(30,0)", {}, "error"),
    ("pcs", "graduated_tp", "(30,-20),(60,150)", {}, "error"),
    ("put_debit_spread", "graduated_tp", "(30,150),(60,50)", {}, "ok"),
    ("call_debit_spread", "graduated_tp", "(30,250)", {}, "ok"),
    ("put_debit_spread", "graduated_tp", "(30,-5)", {}, "error"),
    ("pcs", "graduated_tp", "(30,50),(60,25)", {"PROFIT_TARGET_PCT": 40}, "warn"),
    ("pcs", "graduated_tp", "(30,50),(400,25)", {}, "warn"),
    ("pcs", "graduated_tp", "(30,50),(390,25),(400,10)", {}, "warn"),
    ("pcs", "graduated_tp", "(0,50),(30,25)", {}, "error"),
    ("pcs", "graduated_tp", "(30,50),(30,25)", {}, "error"),
    ("pcs", "graduated_tp", "(-5,50)", {}, "error"),
    ("pcs", "graduated_tp", "(30,50);(60,25)", {}, "error"),
    ("pcs", "graduated_tp", "abc", {}, "error"),
    ("pcs", "graduated_tp", "(30,-0)", {}, "error"),  # read as (30,0), as the backend stores it
    ("pcs", "graduated_tp", "[[30,1e999]]", {}, "error"),
    ("pcs", "graduated_tp", "[[true,50]]", {}, "error"),
    ("put_debit_spread", "graduated_tp", '[[30,"150"]]', {}, "error"),  # a number written as text
    ("pcs", "graduated_tp", "(30,50),(60,25)", {"PROFIT_TARGET_PCT": 25}, "warn"),
    ("pcs", "graduated_tp", "", {}, "error"),  # no schedule: the method's "needs" refusal
    ("pcs", "graduated_tp", "[]", {}, "error"),
    ("pcs", "graduated_sl", "(30,-200);(60,-100)", {}, "error"),
    ("put_debit_spread", "graduated_sl", "abc", {}, "error"),
    ("pcs", "graduated_sl", '[[30,"-150"]]', {}, "error"),
    ("put_debit_spread", "graduated_sl", "", {}, "error"),
    ("pcs", "graduated_sl", "(30,150),(60,100)", {"STOP_LOSS_PCT": 200}, "error"),  # the old meaning, translated
    ("put_debit_spread", "graduated_sl", "(0,150),(30,100)", {}, "error"),
    ("pcs", "graduated_sl", "(30,-200),(60,-100)", {"STOP_LOSS_PCT": 150}, "ok"),
    ("ic", "graduated_sl", "(30,-400)", {}, "ok"),
    ("pcs", "graduated_sl", [[30, -200], [60, -100]], {}, "ok"),
    ("pcs", "graduated_sl", "(30,150)", {}, "error"),
    ("pcs", "graduated_sl", "(30,0)", {}, "error"),
    ("pcs", "graduated_sl", "(30,-5)", {}, "warn"),
    ("pcs", "graduated_sl", "(30,-200),(390,-100)", {"STOP_LOSS_PCT": 150}, "warn"),
    ("pcs", "graduated_sl", "(0,-200),(30,-100)", {}, "error"),
    ("pcs", "graduated_sl", "(0,200),(30,100)", {}, "error"),
    ("put_debit_spread", "graduated_sl", "(30,-50),(60,-30)", {}, "ok"),
    ("call_debit_spread", "graduated_sl", "(30,-5)", {}, "ok"),  # no unit heads-up on a debit
    ("put_debit_spread", "graduated_sl", "(30,-150)", {}, "error"),
    ("put_debit_spread", "graduated_sl", "(30,-100)", {}, "warn"),
    ("put_debit_spread", "graduated_sl", "(30,-50),(60,30)", {}, "error"),
    ("long_straddle", "graduated_sl", "(30,-50),(400,-30)", {}, "warn"),
    ("put_debit_spread", "graduated_sl", "(30,-50),(390,-30)", {"STOP_LOSS_PCT": 150}, "ok"),
    # ASCII digits only on both sides (full-width / Arabic-Indic 30: the same shape refusal)
    ("pcs", "graduated_tp", "(\uff13\uff10,50)", {}, "error"),
    ("pcs", "graduated_sl", "(\u0663\u0660,-150)", {}, "error"),
    ("pcs", "graduated_sl", "(\uff13\uff10,50)", {}, "error"),
    # a wrong-sign debit stop and a step below -100: both refused at once
    ("put_debit_spread", "graduated_sl", "(30,-150),(60,150)", {}, "error"),
    # the old meaning translated, with the Stop Loss % it makes redundant
    ("put_debit_spread", "graduated_sl", "(30,50),(60,30)", {"STOP_LOSS_PCT": 80}, "error"),
]

#: A dual-range ORB's exits manage the structures its sides trade (Lower / Upper Structure,
#: else Option Structure), not an Option Structure no side trades: its steps are judged, and
#: their % read, by the sides' book (backend signals.entry.exit_structures).
_DEBIT_SIDES = {"LOWER_STRUCTURE": "put_debit_spread", "UPPER_STRUCTURE": "call_debit_spread"}
_CREDIT_SIDES = {"LOWER_STRUCTURE": "ccs", "UPPER_STRUCTURE": "pcs"}
DUAL_GRADUATED_CASES = [
    ("pcs", "graduated_tp", "(30,150)", _DEBIT_SIDES, "ok"),
    ("pcs", "graduated_sl", "(30,-150)", _DEBIT_SIDES, "error"),
    ("pcs", "graduated_sl", "(30,-100)", _DEBIT_SIDES, "warn"),
    ("pcs", "graduated_sl", "(30,-5)", _DEBIT_SIDES, "ok"),  # no credit unit heads-up on debit sides
    ("pcs", "graduated_sl", "abc", _DEBIT_SIDES, "error"),  # the debit example
    ("pcs", "graduated_sl", "(30,150)", _DEBIT_SIDES, "error"),
    ("put_debit_spread", "graduated_sl", "(30,-150)", _CREDIT_SIDES, "ok"),
    ("put_debit_spread", "graduated_tp", "(30,150)", _CREDIT_SIDES, "error"),
    ("put_debit_spread", "graduated_tp", "(30,100)", _CREDIT_SIDES, "warn"),
    ("put_debit_spread", "graduated_sl", "(30,-5)", _CREDIT_SIDES, "warn"),
    ("put_debit_spread", "graduated_sl", "", _CREDIT_SIDES, "error"),  # the credit example
    ("pcs", "graduated_sl", "(30,-150)", {"ENABLE_UPPER": False, "LOWER_STRUCTURE": "put_debit_spread"}, "error"),
    ("pcs", "graduated_tp", "(30,150)", {"ENABLE_LOWER": False, "LOWER_STRUCTURE": "ccs",
                                         "UPPER_STRUCTURE": "call_debit_spread"}, "ok"),
    ("pcs", "graduated_tp", "(30,150)", {"LOWER_STRUCTURE": "ccs"}, "error"),  # the upper side trades pcs
    # Mixed books (refused by the entry side): each side judges the steps.
    ("ccs", "graduated_sl", "(30,-150)", {"LOWER_STRUCTURE": "put_debit_spread"}, "error"),
    ("ccs", "graduated_tp", "(30,150)", {"LOWER_STRUCTURE": "put_debit_spread"}, "error"),
]


def test_graduated_client_checks_match_the_backend(ui, server):
    """The builder refuses exactly what the backend refuses, and every graduated message it
    shows is the backend's in the same words: positive or zero stop steps, a debit stop below
    -100, a take profit at or below 0, a credit take profit above 100, minute 0, two steps at
    one minute, a negative minute, an unreadable schedule (with the field's own example), a
    number written as text, no schedule at all; and the same heads-ups (a step a Profit
    Target % covers, steps after a full session, a 100 credit target, a -100 debit stop, a
    unit mistake)."""
    load(ui, server)
    base = {"DAYS_OF_WEEK": ["Monday", "Wednesday"], "ENTRY_TIME_START": "10:00", "ENTRY_TIME_END": "11:00",
            "POSITION_SIZE": 1}
    worded = "(l) => l.map(t => StrategyUI.userWarning(t))"
    # One round of fixes: a debit stop's wrong-sign step and its step below -100 are both refused,
    # and an old-meaning translation says the Stop Loss % it makes redundant can go.
    errors = """(p) => strategyUI.builderChecks(p, p.STRUCTURE, 'time')
        .filter(c => c.level === 'error' && /GRADUATED_/.test(c.text)).map(c => c.text)"""
    both = ui.page.evaluate(errors, {**base, "STRUCTURE": "put_debit_spread", "EXIT_METHOD": "graduated_sl",
                                     "GRADUATED_SL": "(30,-150),(60,150)"})
    assert len(both) == 2 and "(60,150) is refused." in both[0] and "step (30,-150) is impossible" in both[1], both
    (old,) = ui.page.evaluate(errors, {**base, "STRUCTURE": "pcs", "EXIT_METHOD": "graduated_sl",
                                       "GRADUATED_SL": "(30,150),(60,100)", "STOP_LOSS_PCT": 200})
    assert old.endswith("In today's form that is (30,-200),(60,-150),(390,-100), and STOP_LOSS_PCT can then be "
                        "removed (the last step lasts to the close)."), old
    cases = [(*c, "time") for c in GRADUATED_CASES] + [(*c, "orb_dual_side") for c in DUAL_GRADUATED_CASES]
    for structure, method, value, extra, expected, model in cases:
        name = "GRADUATED_TP" if method == "graduated_tp" else "GRADUATED_SL"
        params = {**base, "STRUCTURE": structure, "EXIT_METHOD": method, name: value, **extra}
        answer = _http("POST", server["base"] + "/api/strategies/validate-definition", {
            "strategy_id": "grad_probe", "signal_type": model, "structure": structure, "parameters": params})
        backend = {level: ui.page.evaluate(worded, [t for t in answer[key] if "GRADUATED_" in t])
                   for level, key in (("error", "errors"), ("warn", "warnings"))}
        client = ui.page.evaluate("""([p, s, m]) => strategyUI.builderChecks(p, s, m)
            .filter(c => /GRADUATED_/.test(c.text)).map(c => [c.level, StrategyUI.userWarning(c.text)])""",
                                  [params, structure, model])
        got = {level: [t for lv, t in client if lv == level] for level in ("error", "warn")}
        case = (model, structure, method, value, extra)
        assert bool(got["error"]) == bool(backend["error"]), (case, got, backend)
        assert set(got["error"]) <= set(backend["error"]), (case, got, backend)
        assert sorted(got["warn"]) == sorted(backend["warn"]), (case, got, backend)
        kind = "error" if got["error"] else ("warn" if got["warn"] else "ok")
        assert kind == expected, (case, got)
        # The "Reads as" line agrees: a reading for an accepted schedule, the refusal otherwise
        # (nothing for no schedule: the field message says what is missing).
        reading = ui.page.evaluate("""([n, p, s, m]) => strategyUI.graduatedReading(n, p,
            strategyUI.exitStructures(p, s, m))""", [name, params, structure, model])
        if value in ("", "[]"):
            assert reading is None and any(" needs " in t for t in got["error"]), (case, reading, got)
            continue
        assert reading["level"] == ("error" if kind == "error" else "ok"), (case, reading)
        if kind == "error":
            assert ui.page.evaluate(worded, [reading["text"]])[0] in got["error"], (case, reading)


def test_graduated_hint_and_placeholder_follow_structure_and_method(ui, server):
    """A visible hint under the field (linked to it) says what a step means for the chosen
    structure's premium, and the placeholder is an example that fits; both follow Option
    Structure and Exit Method as they change."""
    load(ui, server)
    _new(ui, "time")
    label = ui.page.evaluate("(s) => strategyUI.structureLabel(s)", "pcs")
    debit = ui.page.evaluate("(s) => strategyUI.structureLabel(s)", "put_debit_spread")
    tp_first = ("The next step covers the next window; after the last, the rule ends "
                "(Profit Target % still applies if set).")
    sl_first = "The next step covers the next window; after the last, the rule ends (Stop Loss % takes over if set)."
    ui.page.evaluate("strategyUI.applyExitMethod('graduated_tp')")
    shown = _grad(ui, "GRADUATED_TP")
    assert shown["shown"] and shown["linked"], shown
    assert shown["placeholder"] == "(30,50),(60,25)" and shown["value"] == "" and shown["reading"] is None, shown
    assert shown["hint"] == [
        f"(30,50) = from the entry fill through minute 30, close at 50% profit or more. {tp_first}",
        "Sold premium: % of the credit kept, 100 at most. Bought premium: % gain, can exceed 100.",
    ], shown
    ui.page.select_option("#sbStructure", "pcs")
    shown = _grad(ui, "GRADUATED_TP")
    assert shown["placeholder"] == "(30,50),(60,25)", shown
    assert shown["hint"][1] == f"{label} sells premium: % of the credit kept, 100 at most (= bought back for $0).", shown
    ui.page.select_option("#sbStructure", "put_debit_spread")
    shown = _grad(ui, "GRADUATED_TP")
    # (the example of the messages under the field too: one example per field and book)
    assert shown["placeholder"] == "(30,50),(60,25)", shown
    assert shown["hint"] == [
        f"(30,50) = from the entry fill through minute 30, close at 50% profit or more. {tp_first}",
        f"{debit} buys premium: % gain on the price paid; it can exceed 100.",
    ], shown
    # The method's label says what its steps are.
    method = f"{_param('EXIT_METHOD')} .param-value"
    assert ui.page.evaluate("(s) => document.querySelector(s).selectedOptions[0].textContent", method) == (
        "Graduated take profit % (up to minute, profit % steps)")
    _set(ui, "EXIT_METHOD", "graduated_sl")
    assert ui.page.locator(_param("GRADUATED_TP")).count() == 0
    assert ui.page.evaluate("(s) => document.querySelector(s).selectedOptions[0].textContent", method) == (
        "Graduated stop loss % (up to minute, negative loss % steps)")
    shown = _grad(ui, "GRADUATED_SL")
    assert shown["shown"] and shown["linked"] and shown["placeholder"] == "(30,-50),(60,-30)", shown
    assert shown["hint"] == [
        f"(30,-50) = from the entry fill through minute 30, close at a 50% loss or worse. {sl_first}",
        f"Negative steps. {debit} buys premium: % of the price paid, down to -100 (= $0).",
    ], shown
    ui.page.select_option("#sbStructure", "pcs")
    shown = _grad(ui, "GRADUATED_SL")
    assert shown["placeholder"] == "(30,-200),(60,-100)", shown
    assert shown["hint"] == [
        f"(30,-200) = from the entry fill through minute 30, close at a 200% loss or worse. {sl_first}",
        f"Negative steps. {label} sells premium: loss as a % of the credit received, any size.",
    ], shown
    ui.page.select_option("#sbStructure", "")
    shown = _grad(ui, "GRADUATED_SL")
    assert shown["placeholder"] == "(30,-50),(60,-30)", shown
    assert shown["hint"][1] == "Negative steps. Sold premium: % of the credit, any size. Bought premium: down to -100.", shown
    ui.page.evaluate("strategyUI.closeBuilder()")


def test_positive_graduated_stop_is_refused_inline_and_by_validate(ui, server):
    """A positive stop step: a field error (red, aria-invalid) worded like the backend's,
    Validate refuses it in those words, Save sends nothing; the "Reads as" line explains a
    refused value while it is typed and reads the windows once it is valid."""
    load(ui, server)
    _named_new(ui, "time", "put_debit_spread", "grad_sl_positive")
    _set(ui, "EXIT_METHOD", "graduated_sl")
    _set(ui, "GRADUATED_SL", "(30,-50),(60,30)")
    label = ui.page.evaluate("strategyUI.messageLabel('GRADUATED_SL')")
    refused = (f"{label} steps are losses and must be negative: (60,-30) closes at a 30% loss through minute 60. "
               "(60,30) is refused.")
    assert _msgs(ui, "GRADUATED_SL") == [("error", refused)]
    assert _invalid(ui, "GRADUATED_SL")
    assert _grad(ui, "GRADUATED_SL")["reading"] is None  # said once, under the field
    text = _validate(ui)
    assert refused in text and "Mock check" in text, text
    assert ui.page.evaluate("""[...document.querySelectorAll('.field-msgs[data-field="GRADUATED_SL"] .field-msg')]
        .map(n => [n.dataset.source, n.textContent])""") == [["server", refused]]
    posted = []
    ui.page.on("request", lambda r: posted.append(r.url) if r.method == "POST" and r.url.endswith("/api/strategies") else None)
    _save(ui)
    assert refused in alert_text(ui)
    assert posted == []
    # While typing, the line under the field says why the value is refused ...
    control = f"{_param('GRADUATED_SL')} .param-value"
    ui.page.fill(control, "(30,-50),(60,-130)")
    shown = _grad(ui, "GRADUATED_SL")
    debit = ui.page.evaluate("strategyUI.structureLabel('put_debit_spread')")
    assert shown["readingError"] and shown["reading"].startswith(
        f"{label} step (60,-130) is impossible on {debit}, a debit structure: a bought position can lose at most "
        "100% of the debit paid."), shown
    # ... and reads the windows once it is valid (Stop Loss % takes over after the last step).
    _set(ui, "STOP_LOSS_PCT", "60")
    _set(ui, "GRADUATED_SL", "(30,-50),(60,-30)")
    assert _msgs(ui, "GRADUATED_SL") == [] and not _invalid(ui, "GRADUATED_SL")
    shown = _grad(ui, "GRADUATED_SL")
    assert not shown["readingError"] and shown["reading"] == (
        "Reads as: 0\u201330 min: loss \u2265 50% \u00b7 30\u201360 min: loss \u2265 30% \u00b7 after 60 min: "
        "rule ends (Stop Loss % 60 takes over)"), shown
    text = _validate(ui)
    assert "Mock check only" in text and refused not in text, text
    ui.page.evaluate("strategyUI.closeBuilder()")


def test_graduated_take_profit_saves_and_reads_as_windows(ui, server):
    """A valid take-profit schedule typed in any order reads as its windows, saves in the
    canonical order and reads the same when opened again; the line follows Profit Target %
    (the new strategy's untouched default target is set aside by the method)."""
    load(ui, server)
    _named_new(ui, "time", "pcs", "grad_tp_windows")
    _set(ui, "EXIT_METHOD", "graduated_tp")
    assert ui.page.locator(_param("PROFIT_TARGET_PCT")).count() == 0
    _set(ui, "GRADUATED_TP", "(60,25),(30,50)")
    windows = ("Reads as: 0\u201330 min: profit \u2265 50% \u00b7 30\u201360 min: profit \u2265 25% \u00b7 "
               "after 60 min: rule ends")
    reading = f"{windows} (no % target)"
    assert _grad(ui, "GRADUATED_TP")["reading"] == reading
    assert _msgs(ui, "GRADUATED_TP") == []
    uuid = None
    try:
        with ui.page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/strategies")) as resp:
            _save(ui)
        assert resp.value.status == 201, resp.value.text()
        wait_closed(ui)
        ui.page.wait_for_function("strategyUI.strategies.some(s => s.strategy_id === 'grad_tp_windows')")
        saved = by_id(ui, "grad_tp_windows")
        uuid = saved["id"]
        params = saved["parameters"]
        assert params["EXIT_METHOD"] == "graduated_tp" and params["GRADUATED_TP"] == "(30,50),(60,25)", params
        assert "PROFIT_TARGET_PCT" not in params, params
        ui.page.evaluate("(u) => strategyUI.openBuilder(u)", uuid)
        shown = _grad(ui, "GRADUATED_TP")
        assert shown["value"] == "(30,50),(60,25)" and shown["reading"] == reading, shown
        _add(ui, "PROFIT_TARGET_PCT")
        _set(ui, "PROFIT_TARGET_PCT", "60")
        assert _grad(ui, "GRADUATED_TP")["reading"] == f"{windows} (Profit Target % 60 stays active)"
        assert _msgs(ui, "GRADUATED_TP") == []
        _set(ui, "PROFIT_TARGET_PCT", "40")  # covers the first window's 50: the backend's heads-up
        assert [level for level, _ in _msgs(ui, "GRADUATED_TP")] == ["warn"]
        ui.page.evaluate("strategyUI.closeBuilder()")
    finally:
        if uuid:
            _http("DELETE", server["base"] + f"/api/strategies/{uuid}")


def test_untouched_profit_target_is_set_aside_by_graduated_take_profit(ui, server):
    """A new strategy's starting Profit Target % (25) would close every position before any
    take-profit step of 25% or more: graduated take profit sets it aside with a notice and
    another method brings it back; a target the user set stays (the heads-up names it)."""
    load(ui, server)
    _new(ui, "time", "pcs")
    target = f"{_param('PROFIT_TARGET_PCT')} .param-value"
    assert ui.page.input_value(target) == "25"
    _set(ui, "EXIT_METHOD", "graduated_tp")
    assert ui.page.locator(_param("PROFIT_TARGET_PCT")).count() == 0
    notices = ui.page.inner_text("#builderNotices")
    assert ('Profit Target % 25 (the starting default) was removed: with Exit Method "Graduated take profit %" it '
            "is active the whole time, so it would close the position before any step of 25% or more could. Add it "
            "back to keep a target after the last step; choosing another exit method brings it back.") in notices, notices
    _set(ui, "GRADUATED_TP", "(30,50),(60,25)")
    assert _msgs(ui, "GRADUATED_TP") == []
    assert _grad(ui, "GRADUATED_TP")["reading"].endswith("after 60 min: rule ends (no % target)")
    assert "PROFIT_TARGET_PCT" not in ui.page.evaluate("strategyUI.collectBuilderParams()")
    _set(ui, "EXIT_METHOD", "standard")
    assert ui.page.input_value(target) == "25"
    assert "starting default" not in ui.page.inner_text("#builderNotices")
    # A target the user set is theirs: kept, and the backend's heads-up says which step it covers.
    _set(ui, "PROFIT_TARGET_PCT", "40")
    _set(ui, "EXIT_METHOD", "graduated_tp")
    assert ui.page.input_value(target) == "40"
    assert "starting default" not in ui.page.inner_text("#builderNotices")
    _set(ui, "GRADUATED_TP", "(30,50),(60,25)")
    label = ui.page.evaluate("strategyUI.messageLabel('GRADUATED_TP')")
    assert _msgs(ui, "GRADUATED_TP") == [("warn", f"{label} step (30,50) has no effect: Profit Target % = 40 is "
                                                  "active the whole time and closes the position first. Remove Profit "
                                                  "Target % or lower the step.")]
    ui.page.evaluate("strategyUI.closeBuilder()")


def test_empty_graduated_schedule_is_refused_before_anything_is_sent(ui, server):
    """No schedule under a graduated method: the new row shows only its hint and example at
    first; Save is refused in the backend's words with nothing sent, the field keeps the
    message until a schedule is entered, and a field emptied again (or removed) says it at once."""
    load(ui, server)
    _named_new(ui, "time", "pcs", "grad_sl_empty")
    _set(ui, "EXIT_METHOD", "graduated_sl")
    assert _msgs(ui, "GRADUATED_SL") == [] and not _invalid(ui, "GRADUATED_SL")
    method = ui.page.evaluate("strategyUI.messageLabel('EXIT_METHOD')")
    label = ui.page.evaluate("strategyUI.messageLabel('GRADUATED_SL')")
    said = (f"{method} = Graduated stop loss % needs {label}, a list of (minutes since the entry fill, %) steps, "
            "e.g. (30,-200),(60,-100).")
    assert ui.page.evaluate("""strategyUI.builderChecks().filter(c => c.fields.includes('GRADUATED_SL'))
        .map(c => [c.level, StrategyUI.userWarning(c.text)])""") == [["error", said]]
    posted = []
    ui.page.on("request", lambda r: posted.append(r.url) if r.method == "POST" and r.url.endswith("/api/strategies") else None)
    _save(ui)
    assert said in alert_text(ui)
    assert posted == []
    assert _msgs(ui, "GRADUATED_SL") == [("error", said)] and _invalid(ui, "GRADUATED_SL")
    # Another method and back: a fresh empty row (the Save attempt's message is out of date).
    _set(ui, "EXIT_METHOD", "standard")
    _set(ui, "EXIT_METHOD", "graduated_sl")
    assert _msgs(ui, "GRADUATED_SL") == [] and not _invalid(ui, "GRADUATED_SL")
    _save(ui)
    assert said in alert_text(ui)
    assert _msgs(ui, "GRADUATED_SL") == [("error", said)]
    _set(ui, "GRADUATED_SL", "(30,-200),(60,-100)")
    assert _msgs(ui, "GRADUATED_SL") == [] and not _invalid(ui, "GRADUATED_SL")
    _set(ui, "GRADUATED_SL", "")
    assert _msgs(ui, "GRADUATED_SL") == [("error", said)]
    # The schedule row removed: the refusal moves under Exit Method.
    ui.page.click(f"{_param('GRADUATED_SL')} .param-remove")
    assert ui.page.locator(_param("GRADUATED_SL")).count() == 0
    assert _msgs(ui, "EXIT_METHOD") == [("error", said)]
    text = _validate(ui)
    assert said in text and "Mock check" in text, text
    ui.page.evaluate("strategyUI.closeBuilder()")


def test_typing_a_schedule_waits_for_the_step_and_holds_back_the_entered_messages(ui, server):
    """While a schedule is typed the entered value's messages and red border wait (they come
    back when the field is left), a half-typed step is not called unreadable, and each
    complete step is judged on the "Reads as" line."""
    load(ui, server)
    _new(ui, "time", "pcs")
    _set(ui, "EXIT_METHOD", "graduated_tp")
    _set(ui, "GRADUATED_TP", "(30,150)")
    assert [level for level, _ in _msgs(ui, "GRADUATED_TP")] == ["error"] and _invalid(ui, "GRADUATED_TP")
    control = f"{_param('GRADUATED_TP')} .param-value"
    shows_msgs = """() => [...document.querySelectorAll('.field-msgs[data-field="GRADUATED_TP"]')]
        .some(n => n.getClientRects().length > 0)"""
    border = "(s) => getComputedStyle(document.querySelector(s)).borderTopColor"
    ui.page.wait_for_timeout(300)  # (the border colour transition)
    red = ui.page.evaluate(border, control)

    def border_is_red(expected: bool):
        ui.page.wait_for_function("([s, red, want]) => (getComputedStyle(document.querySelector(s)).borderTopColor "
                                  "=== red) === want", arg=[control, red, expected], timeout=5000)

    # What assistive technology is told: the description's targets and aria-invalid.
    aria = """() => { const r = document.querySelector('#paramEditor .param-row[data-param="GRADUATED_TP"]');
        const c = r.querySelector('.param-value');
        const ids = (c.getAttribute('aria-describedby') || '').split(' ').filter(Boolean);
        const msgs = r.querySelector(':scope > .field-msgs');
        return {invalid: c.getAttribute('aria-invalid'), msgs: !!msgs && ids.includes(msgs.id),
                targets: ids.map(id => (document.getElementById(id) || {}).className)}; }"""
    entered = ui.page.evaluate(aria)
    assert entered["invalid"] == "true" and entered["msgs"], entered
    label = ui.page.evaluate("strategyUI.messageLabel('GRADUATED_TP')")
    ui.page.fill(control, "(30,")
    assert _grad(ui, "GRADUATED_TP")["reading"] is None  # half a step: nothing to say yet
    assert not ui.page.evaluate(shows_msgs)
    border_is_red(False)
    typed = ui.page.evaluate(aria)
    assert typed["invalid"] is None and not typed["msgs"], typed  # the hidden entered refusal is not read out
    assert typed["targets"] == ["param-row-note graduated-hint", "param-row-note graduated-reading"], typed
    ui.page.fill(control, "(30,120)")
    shown = _grad(ui, "GRADUATED_TP")
    assert shown["readingError"] and shown["reading"].startswith(f"{label} step (30,120) is impossible on "), shown
    border_is_red(True)
    typed = ui.page.evaluate(aria)
    assert typed["invalid"] == "true" and not typed["msgs"], typed  # the typed refusal, on the reading line
    ui.page.fill(control, "(30,50)")
    shown = _grad(ui, "GRADUATED_TP")
    assert not shown["readingError"] and shown["reading"].startswith(
        "Reads as: 0\u201330 min: profit \u2265 50%"), shown
    assert not ui.page.evaluate(shows_msgs)
    border_is_red(False)
    typed = ui.page.evaluate(aria)
    assert typed["invalid"] is None and not typed["msgs"], typed
    # Left without a commit: the entered value's message and border are back.
    ui.page.fill(control, "(30,150)")
    ui.page.dispatch_event(control, "blur")
    assert ui.page.evaluate(shows_msgs)
    assert _grad(ui, "GRADUATED_TP")["reading"] is None  # said once, under the field
    border_is_red(True)
    assert ui.page.evaluate(aria) == entered
    # A valid value entered: no message, nothing invalid.
    _set(ui, "GRADUATED_TP", "(30,50)")
    left = ui.page.evaluate(aria)
    assert left["invalid"] is None and not left["msgs"] and _msgs(ui, "GRADUATED_TP") == [], left
    ui.page.evaluate("strategyUI.closeBuilder()")


def test_dual_side_graduated_exits_follow_the_structures_the_sides_trade(ui, server):
    """On a dual-range ORB the exits manage the structures its sides trade, not an Option
    Structure no side trades: the hint names the sides' structures and explains their book,
    the placeholder fits it, the checks are the backend's (a credit-side stop beyond -100 is
    accepted, a debit-side one refused) and Save is not blocked by a refusal the backend
    does not make. The help follows the side structures and switches as they change."""
    load(ui, server)
    _named_new(ui, "orb_dual_side", "put_debit_spread", "grad_dual_credit_sides")

    def label(structure: str) -> str:
        return ui.page.evaluate("(s) => strategyUI.structureLabel(s)", structure)

    _add(ui, "LOWER_STRUCTURE")
    _set(ui, "LOWER_STRUCTURE", "ccs")
    _add(ui, "UPPER_STRUCTURE")
    _set(ui, "UPPER_STRUCTURE", "pcs")
    _set(ui, "EXIT_METHOD", "graduated_sl")
    shown = _grad(ui, "GRADUATED_SL")
    sides = f"{label('ccs')} and {label('pcs')}"
    assert shown["placeholder"] == "(30,-200),(60,-100)", shown
    assert shown["hint"][1] == f"Negative steps. {sides} sell premium: loss as a % of the credit received, any size.", shown
    _set(ui, "GRADUATED_SL", "(30,-150)")
    assert _msgs(ui, "GRADUATED_SL") == [] and not _invalid(ui, "GRADUATED_SL")
    assert _grad(ui, "GRADUATED_SL")["reading"].startswith("Reads as: 0\u201330 min: loss \u2265 150%")
    # A Profit Target % above 100 is impossible on the credit sides (not on the debit STRUCTURE).
    if ui.page.locator(_param("PROFIT_TARGET_PCT")).count() == 0:
        _add(ui, "PROFIT_TARGET_PCT")
    _set(ui, "PROFIT_TARGET_PCT", "150")
    ptl = ui.page.evaluate("strategyUI.messageLabel('PROFIT_TARGET_PCT')")
    assert _msgs(ui, "PROFIT_TARGET_PCT") == [("error", (
        f"{ptl} 150 is impossible on {label('ccs')}, a credit structure: the most a credit position can keep is 100% "
        "of the credit (closing for $0). Use 100 or less (50 = buy back at half the credit)."))]
    _set(ui, "PROFIT_TARGET_PCT", "50")
    assert _msgs(ui, "PROFIT_TARGET_PCT") == []
    text = _validate(ui)
    assert "Mock check only" in text and "impossible" not in text, text
    uuid = None
    try:
        with ui.page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/strategies")) as resp:
            _save(ui)
        assert resp.value.status == 201, resp.value.text()
        wait_closed(ui)
        ui.page.wait_for_function("strategyUI.strategies.some(s => s.strategy_id === 'grad_dual_credit_sides')")
        saved = by_id(ui, "grad_dual_credit_sides")
        uuid = saved["id"]
        assert saved["parameters"]["GRADUATED_SL"] == "(30,-150)", saved["parameters"]
        # Opened again: the same judgement, and the side structures switch the book.
        ui.page.evaluate("(u) => strategyUI.openBuilder(u)", uuid)
        assert _msgs(ui, "GRADUATED_SL") == [] and not _invalid(ui, "GRADUATED_SL")
        _set(ui, "LOWER_STRUCTURE", "put_debit_spread")
        _set(ui, "UPPER_STRUCTURE", "call_debit_spread")
        shown = _grad(ui, "GRADUATED_SL")
        debit_sides = f"{label('put_debit_spread')} and {label('call_debit_spread')}"
        assert shown["placeholder"] == "(30,-50),(60,-30)", shown
        assert shown["hint"][1] == (f"Negative steps. {debit_sides} buy premium: % of the price paid, down to -100 "
                                    "(= $0)."), shown
        gl = ui.page.evaluate("strategyUI.messageLabel('GRADUATED_SL')")
        assert _msgs(ui, "GRADUATED_SL") == [("error", (
            f"{gl} step (30,-150) is impossible on {label('put_debit_spread')}, a debit structure: a bought position "
            "can lose at most 100% of the debit paid. Use steps from -100 up to just below 0 (-50 = close once the "
            "position is worth half the debit)."))]
        assert _invalid(ui, "GRADUATED_SL")
        # One side switched off: the other side's structure alone.
        _set(ui, "ENABLE_LOWER", "false")
        shown = _grad(ui, "GRADUATED_SL")
        assert shown["hint"][1] == (f"Negative steps. {label('call_debit_spread')} buys premium: % of the price "
                                    "paid, down to -100 (= $0)."), shown
        ui.page.evaluate("strategyUI.closeBuilder()")
    finally:
        if uuid:
            _http("DELETE", server["base"] + f"/api/strategies/{uuid}")
