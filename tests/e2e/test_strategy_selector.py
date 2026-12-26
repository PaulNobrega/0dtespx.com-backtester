"""Sweep Builder strategy selection: the "1. Strategies" card and its picker modal.

Runs the real frontend in headless Chromium against a private mock-mode
backend (see ui_harness.py: ``USE_MOCK=true``, temporary database, free port
or UI_TEST_PORT), seeded with the strategy library plus long-name strategies.

Covers: the modal opens/closes (Esc, backdrop, x, Cancel) and gives focus
back; Esc in a non-empty search box clears it first; a backdrop click with
unapplied edits asks before discarding; Cancel discards staged edits and
Apply commits them; full names in the modal and on the card (no ellipsis,
nothing clipped; ids break only after "_"); search; the Filters disclosure;
chips (OR within a group, AND across groups, faceted counts, dead ends
aria-disabled, no width change when pressed); sorting (idle arrows on sortable
headers); Select visible / Clear visible / Clear all (aria-disabled, so
keyboard focus never drops to <body>); a toolbar that keeps its geometry while
typing and filtering; shift-click ranges over the visible rows; keyboard
toggling; Show selected only; the card's x and Clear with one Undo for the
whole run, in a header notice that never moves the list (clicking the same
spot removes the next row), announced through an always-rendered live region;
one row per strategy with separators that never end or start a line; "Show
all N" / "Show fewer" (the toggle stays put); library reloads (dropped names
announced; focus kept when the picker is open); empty states (one primary
action); the skip link; text contrast >= 4.5:1; list density (visible rows per
viewport, also with the filters open on a 1024x600 window); the POST
/api/sweeps body carries exactly the committed ids (a real mock sweep, whose
backend plan covers the same strategies); entry-model and structure labels
from /api/signals; no console errors. No backend endpoint is stubbed: the
empty library is a real one (the rows are restored afterwards, same UUIDs).

Screenshots of the card and the modal go to $UI_SHOTS_DIR when it is set.

Run explicitly (the default suite ignores tests/e2e):
    python -m pytest tests/e2e/test_strategy_selector.py -q -p no:cacheprovider

Skips cleanly when Playwright or its Chromium build is not installed.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ui_harness import (  # noqa: E402,F401  (fixtures are used by name)
    Seed,
    browser,
    http,
    make_ui,
    pick_strategies,
    plotly,
    server,
)

XSS_NAME = "<img src=x onerror=\"window.__f3xss=1\"> Fixed time <b>PCS</b> & \"quoted\" 'name'"
UNBROKEN_NAME = "OpeningRangeBreakoutWithPaddingAndTrailingProfitAfterFortyPercentArm_PutCreditSpread_VariantA_NoSpaces"
LONG_NAME = ("Iron condor 0DTE, VIX 14-22 regime, 10-delta short strikes, 50% profit target, "
             "200% stop loss, Monday / Wednesday / Friday sessions only, no entries after the FOMC minutes")

#: Long names (one without any break opportunity, one with markup) on top of the library.
LONG_STRATEGIES = [
    {"name": LONG_NAME, "strategy_id": "f3_long_ic_vix_regime", "signal_type": "iv",
     "parameters": {"STRUCTURE": "ic", "VIX_MIN": 14, "VIX_MAX": 22, "SHORT_PUT_DELTA": 0.1,
                    "SHORT_CALL_DELTA": 0.1, "PROFIT_TARGET_PCT": 50, "STOP_LOSS_PCT": 200}},
    {"name": UNBROKEN_NAME, "strategy_id": "f3_long_orb_unbroken_token_identifier_that_is_also_rather_long",
     "signal_type": "orb",
     "parameters": {"STRUCTURE": "pcs", "ORB_RANGE_END": "10:15", "ORB_DIRECTION": "UP",
                    "ORB_PADDING_PCT": 0.05, "SHORT_PUT_DELTA": 0.2, "STOP_LOSS_PCT": 290}},
    {"name": XSS_NAME, "strategy_id": "f3_xss_probe", "signal_type": "time",
     "parameters": {"STRUCTURE": "pcs", "ENTRY_TIME_START": "09:31", "ENTRY_TIME_END": "09:36",
                    "SHORT_PUT_DELTA": 0.1, "SPREAD_WIDTH": 5.0, "PROFIT_TARGET_PCT": 50, "STOP_LOSS_PCT": 200}},
    {"name": ("Trend-following call credit spread when SPX trades above the 34-period EMA on the "
              "5-minute chart, 0.12-delta short call, managed at 50% of credit"),
     "strategy_id": "f3_long_trend_ccs_ema34", "signal_type": "trend",
     "parameters": {"STRUCTURE": "ccs", "EMA_ENABLED": True, "EMA_LENGTH": 34,
                    "EMA_PRICE_MODE": "PRICE_ABOVE_EMA", "SHORT_CALL_DELTA": 0.12}},
    {"name": ("Fixed-time iron condor at 10:30 with a 25% profit target and a 150% stop loss on "
              "Tuesday and Thursday sessions (WhisperTrades compatible)"),
     "strategy_id": "f3_long_time_ic_1030", "signal_type": "time",
     "parameters": {"STRUCTURE": "ic", "ENTRY_TIME_START": "10:30", "ENTRY_TIME_END": "10:35",
                    "SHORT_PUT_DELTA": 0.1, "SHORT_CALL_DELTA": 0.1, "PROFIT_TARGET_PCT": 25, "STOP_LOSS_PCT": 150}},
    {"name": ("Opening range breakout call credit spread after a downside break of the 30-minute "
              "range with 0.05% padding and VIX between 12 and 20"),
     "strategy_id": "f3_long_orb_ccs_down", "signal_type": "orb",
     "parameters": {"STRUCTURE": "ccs", "ORB_RANGE_END": "10:00", "ORB_DIRECTION": "DOWN",
                    "ORB_PADDING_PCT": 0.05, "VIX_MIN": 12, "VIX_MAX": 20, "SHORT_CALL_DELTA": 0.15,
                    "STOP_LOSS_PCT": 200}},
]

#: 25 more long names: the module holds 30 strategies with 100+ character names (126 with the library).
GENERATED_LONG = [
    {"name": (f"Generated long-name strategy {i:02d}: fixed-time put credit spread entered at 10:{i:02d} "
              f"with a 0.{10 + i:02d}-delta short put, 50% profit target and 200% stop loss, every session"),
     "strategy_id": f"f3gen_long_name_{i:02d}", "signal_type": "time",
     "parameters": {"STRUCTURE": "pcs", "ENTRY_TIME_START": f"10:{i:02d}", "ENTRY_TIME_END": f"10:{i + 5:02d}",
                    "SHORT_PUT_DELTA": round(0.10 + i / 100, 2), "SPREAD_WIDTH": 5.0,
                    "PROFIT_TARGET_PCT": 50, "STOP_LOSS_PCT": 200}}
    for i in range(25)
]

MODAL = "strategyPickerModal"
BODY = "#pickerTableBody"
CHOOSE = "#chooseStrategiesBtn"

#: Elements whose text must never be clipped or ellipsised.
NO_CLIP_JS = """(sel) => [...document.querySelectorAll(sel)].filter(e => e.getClientRects().length).map(e => {
    const cs = getComputedStyle(e);
    return {text: e.textContent, ok: e.scrollWidth <= e.clientWidth + 0.5 && cs.textOverflow !== 'ellipsis'
        && cs.whiteSpace !== 'nowrap' && e.scrollHeight <= e.clientHeight + 1,
        sw: e.scrollWidth, cw: e.clientWidth};
})"""


@pytest.fixture(scope="module")
def library(server):
    seeded = LONG_STRATEGIES + GENERATED_LONG
    result = http("POST", server["base"] + "/api/strategies/import", {"strategies": seeded})
    assert result["imported"] == len(seeded) and not result["errors"], result
    rows = http("GET", server["base"] + "/api/strategies")
    assert len(rows) >= 30 and sum(len(s["name"]) >= 100 for s in rows) >= 30
    return {s["strategy_id"]: s for s in rows}


def _open_ui(browser, server, plotly, width=1366, height=900):
    context, ui = make_ui(browser, server, plotly, width=width, height=height)
    ui.load()
    return context, ui


@pytest.fixture
def ui(server, browser, plotly, library):
    context, wrapper = _open_ui(browser, server, plotly)
    yield wrapper
    context.close()
    assert not wrapper.errors, f"console errors: {wrapper.errors}"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def is_open(page) -> bool:
    return page.evaluate(f"modalManager.isOpen('{MODAL}')")


def open_picker(ui, opener=CHOOSE):
    ui.page.click(opener)
    ui.wait_open(MODAL)
    # The dialog fades in; screenshots and geometry wait for the end state.
    ui.page.wait_for_function(
        f"document.querySelector('#{MODAL} .modal-content').getAnimations().every(a => a.playState === 'finished')")


def row(uuid: str) -> str:
    return f"{BODY} tr[data-id='{uuid}']"


def visible_ids(page) -> list[str]:
    return page.evaluate(f"[...document.querySelectorAll('{BODY} tr:not([hidden])')].map(r => r.dataset.id)")


def staged(page) -> set[str]:
    return set(page.evaluate("[...strategyUI.picker.staged]"))


def committed(page) -> set[str]:
    return set(page.evaluate("[...strategyUI.selectedIds]"))


def card_ids(page) -> list[str]:
    return page.evaluate("[...document.querySelectorAll('#strategySelectedList li')].map(li => li.dataset.id)")


def search(page, text: str):
    page.fill("#pickerSearch", text)
    page.wait_for_function("(q) => strategyUI.picker.query === q", arg=text.strip().lower())


def metas(page) -> list[dict]:
    return page.evaluate("strategyUI.picker.metas.map(m => ({id: m.id, name: m.name, model: m.modelKey, "
                         "modelLabel: m.modelLabel, structure: m.structureKey, structureLabel: m.structureLabel, "
                         "tag: m.tag, haystack: m.haystack}))")


def chip(group: str, value: str) -> str:
    return f"#pickerChips button.chip[data-group='{group}'][data-value='{value}']"


def open_filters(page):
    """Expand the Filters disclosure (its default depends on the window height)."""
    if page.get_attribute("#pickerFiltersToggle", "aria-expanded") != "true":
        page.click("#pickerFiltersToggle")
    assert page.get_attribute("#pickerFiltersToggle", "aria-expanded") == "true"
    assert page.is_visible("#pickerChips")


def chip_state(page) -> dict:
    return {(c["group"], c["value"]): c for c in page.evaluate(
        "[...document.querySelectorAll('#pickerChips .chip')].map(c => ({group: c.dataset.group, "
        "value: c.dataset.value, count: +c.querySelector('.chip-count').textContent, "
        "disabled: c.getAttribute('aria-disabled') === 'true', pressed: c.getAttribute('aria-pressed') === 'true', "
        "label: c.getAttribute('aria-label')}))")}


def chip_boxes(page) -> list:
    return page.evaluate("[...document.querySelectorAll('#pickerChips .chip')].map(c => { const b = c.getBoundingClientRect();"
                         " return [c.dataset.group, c.dataset.value, Math.round(b.x * 10) / 10, Math.round(b.y * 10) / 10,"
                         " Math.round(b.width * 10) / 10]; })")


def expected_facets(everything: list[dict], query: str = "", active: dict | None = None,
                    only: set | None = None) -> dict:
    """Faceted chip counts: search + selected-only + the OTHER groups' pressed chips."""
    active = active or {}
    counts: dict = {}
    for m in everything:
        if query and query not in m["haystack"]:
            continue
        if only is not None and m["id"] not in only:
            continue
        failing = [g for g, values in active.items() if values and m[g] not in values]
        for g in ("model", "structure", "tag"):
            if not failing or failing == [g]:
                counts[(g, m[g])] = counts.get((g, m[g]), 0) + 1
    return counts


def assert_facets(page, everything, **kw):
    expected = expected_facets(everything, **kw)
    state = chip_state(page)
    assert state, "chips are rendered"
    for key, c in state.items():
        assert c["count"] == expected.get(key, 0), (key, c, expected.get(key, 0))
        assert c["disabled"] == (c["count"] == 0 and not c["pressed"]), (key, c)
        assert c["label"].endswith(f"{c['count']} matching strateg{'y' if c['count'] == 1 else 'ies'}"), c


#: WCAG contrast of the first visible match of each selector (alpha backgrounds composited).
CONTRAST_JS = """(sels) => {
  const parse = s => { const m = String(s).match(/rgba?\\(([^)]+)\\)/); if (!m) return null;
    const p = m[1].split(/[\\s,\\/]+/).filter(Boolean).map(Number);
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1}; };
  const over = (t, b) => ({r: t.r * t.a + b.r * (1 - t.a), g: t.g * t.a + b.g * (1 - t.a), b: t.b * t.a + b.b * (1 - t.a), a: 1});
  const bgOf = el => { const layers = [];
    for (let e = el; e; e = e.parentElement) { const c = parse(getComputedStyle(e).backgroundColor);
      if (c && c.a > 0) { layers.push(c); if (c.a >= 1) break; } }
    let acc = {r: 11, g: 14, b: 19, a: 1};
    for (let i = layers.length - 1; i >= 0; i--) acc = over(layers[i], acc);
    return acc; };
  const lum = c => { const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b); };
  return sels.map(sel => { const pseudo = sel.endsWith('::placeholder') ? '::placeholder' : null;
    const base = pseudo ? sel.slice(0, -pseudo.length) : sel;
    const el = [...document.querySelectorAll(base)].find(e => e.getClientRects().length);
    if (!el) return {sel, missing: true};
    const cs = getComputedStyle(el, pseudo);
    const bg = bgOf(el); const fg = over(parse(cs.color), bg);
    const a = lum(fg), b = lum(bg);
    return {sel, ratio: Math.round((Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05) * 100) / 100,
            size: parseFloat(cs.fontSize)}; });
}"""

#: Picker geometry: dialog box, list area and the rows fully visible below the sticky header.
GEOMETRY_JS = f"""() => {{ const c = document.querySelector('#{MODAL} .modal-content').getBoundingClientRect();
    const f = document.querySelector('#{MODAL} .picker-footer').getBoundingClientRect();
    const l = document.getElementById('pickerListArea'); const lb = l.getBoundingClientRect();
    const head = document.querySelector('#{MODAL} .picker-table thead').getBoundingClientRect();
    const rows = [...document.querySelectorAll('#pickerTableBody tr:not([hidden])')];
    const full = rows.filter(r => {{ const b = r.getBoundingClientRect(); return b.top >= head.bottom - 0.5 && b.bottom <= lb.bottom + 0.5; }});
    const kids = [...document.getElementById('pickerToolbar').children].filter(e => e.getClientRects().length);
    const tallest = Math.max(...kids.map(e => e.getBoundingClientRect().height));
    const spread = Math.max(...kids.map(e => e.getBoundingClientRect().bottom)) - Math.min(...kids.map(e => e.getBoundingClientRect().top));
    return {{w: c.width, h: c.height, top: c.top, bottom: c.bottom, left: c.left, right: c.right,
            footer: f.bottom, scrolls: l.scrollHeight > l.clientHeight, listH: lb.height,
            fullRows: full.length, toolbarOneLine: spread < 1.5 * tallest,
            rowH: rows.slice(0, 30).map(r => r.getBoundingClientRect().height).sort((a, b) => a - b)[15]}}; }}"""


def status(page) -> str:
    return page.inner_text("#pickerStatus")


def focus_in(page, selector: str) -> bool:
    return page.evaluate("(s) => document.activeElement === document.querySelector(s)", selector)


def unavailable(page, selector: str) -> bool:
    """A bulk button with nothing to do: aria-disabled, never the disabled attribute."""
    state = page.evaluate("(s) => { const b = document.querySelector(s); "
                          "return [b.getAttribute('aria-disabled'), b.disabled]; }", selector)
    assert state[1] is False, (selector, state)
    return state[0] == "true"


def announced(page) -> str:
    """The card's live region (always rendered, never inside a hidden box)."""
    return page.text_content("#selectionAnnounce").replace("\u00a0", "").strip()


#: Each meta line of the card: whether a line (wrapped or not) starts with a visible separator.
META_LINES_JS = """() => [...document.querySelectorAll('#strategySelectedList .selected-strategy-meta')].map(m => {
    const box = m.getBoundingClientRect();
    const items = [...m.querySelectorAll('.meta-item')];
    const sep = parseFloat(getComputedStyle(items[1], '::before').width);
    const starts = [0];
    items.forEach((it, i) => { if (i && it.getBoundingClientRect().left < items[i - 1].getBoundingClientRect().right - 1) starts.push(i); });
    return {lines: starts.length, items: items.length, sep, sepText: getComputedStyle(items[1], '::before').content,
            firstText: Math.round(items[0].querySelector('code').getBoundingClientRect().left - box.left),
            visibleSepAtStart: starts.filter(i => i > 0 && items[i].getBoundingClientRect().left > box.left - sep + 1.5)}; })"""


def card_to_top(page):
    """Scroll the "1. Strategies" card's top just below the sticky top bar."""
    page.evaluate("""() => { const bar = document.querySelector('.top-bar').getBoundingClientRect().height;
        const card = document.getElementById('strategySelection');
        window.scrollBy(0, card.getBoundingClientRect().top - bar - 8); }""")


def assert_no_clip(page, selector: str, minimum: int = 1):
    found = page.evaluate(NO_CLIP_JS, selector)
    assert len(found) >= minimum, (selector, found)
    bad = [f for f in found if not f["ok"]]
    assert not bad, bad


def sorted_like_js(page, names: list[str]) -> list[str]:
    return page.evaluate(
        "(n) => n.slice().sort((a, b) => a.localeCompare(b, undefined, {numeric: true, sensitivity: 'base'}))", names)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_modal_opens_closes_restores_focus_and_cancel_discards(ui, library):
    page = ui.page
    assert page.inner_text("#selectedEmpty").startswith("No strategies selected.")
    assert page.is_disabled("#clearStrategySelection")
    assert page.inner_text(CHOOSE) == "Choose strategies\u2026"
    assert page.inner_text("#selectionCount") == "0 selected"
    # One call to action: the header button (nothing clickable in the empty box) and a neutral badge.
    assert page.locator("#selectedEmpty button:visible").count() == 0
    assert page.locator("#strategySelection button:visible", has_text="Choose strategies").count() == 1
    assert page.evaluate("document.getElementById('selectionCount').classList.contains('is-empty')")

    # Opens as an accessible dialog with focus in the search box.
    open_picker(ui)
    dialog = page.locator(f"#{MODAL} .modal-content")
    assert dialog.get_attribute("role") == "dialog" and dialog.get_attribute("aria-modal") == "true"
    title_id = dialog.get_attribute("aria-labelledby")
    assert page.inner_text(f"#{title_id}") == "Choose strategies"
    assert focus_in(page, "#pickerSearch")
    assert page.get_attribute("#pickerSearch", "type") == "search"
    assert page.get_attribute("#pickerSearch", "placeholder").startswith("Search name, id, model, structure")
    assert page.evaluate("document.querySelector(\"label[for=pickerSearch]\").textContent") == "Filter strategies"
    assert page.get_attribute("#pickerStatus", "aria-live") == "polite"
    total = len(library)
    assert status(page) == f"0 selected \u00b7 {total} shown of {total}"

    # Focus is trapped: Shift+Tab from the first control wraps inside the dialog.
    for _ in range(3):
        page.keyboard.press("Shift+Tab")
        assert page.evaluate(f"document.getElementById('{MODAL}').contains(document.activeElement)")
    for _ in range(12):
        page.keyboard.press("Tab")
        assert page.evaluate(f"document.getElementById('{MODAL}').contains(document.activeElement)")

    first = visible_ids(page)[0]

    def backdrop_after_confirm():
        # With unapplied edits a backdrop click asks first; "Keep editing" (the
        # default) goes back to the picker with the edits and the focus intact.
        page.focus(f"{row(first)} .picker-check")
        page.mouse.click(8, 8)
        ui.wait_open("confirmModal")
        assert page.inner_text("#confirmTitle") == "Discard changes?"
        assert "1 strategy ticked" in page.inner_text("#confirmMessage")
        assert focus_in(page, "#confirmCancelBtn") and page.inner_text("#confirmCancelBtn") == "Keep editing"
        page.click("#confirmCancelBtn")
        ui.wait_closed("confirmModal")
        assert is_open(page) and staged(page) == {first}
        assert focus_in(page, f"{row(first)} .picker-check"), "focus goes back to where it was"
        page.mouse.click(8, 8)
        ui.wait_open("confirmModal")
        page.click("#confirmOkBtn")

    def escape_after_search():
        # Esc in a search box with text clears the text first (staged picks
        # and the dialog stay); the next Esc closes and discards.
        page.focus("#pickerSearch")
        page.keyboard.type("orb")
        page.wait_for_function("strategyUI.picker.query === 'orb'")
        page.keyboard.press("Escape")
        assert is_open(page) and page.input_value("#pickerSearch") == ""
        assert page.evaluate("strategyUI.picker.query") == "" and len(visible_ids(page)) == total
        assert staged(page) == {first} and focus_in(page, "#pickerSearch")
        page.keyboard.press("Escape")

    closers = [
        ("escape", lambda: page.keyboard.press("Escape")),
        ("escape after search", escape_after_search),
        ("cancel", lambda: page.click("#pickerCancel")),
        ("backdrop", backdrop_after_confirm),
        ("close button", lambda: page.click("#closeStrategyPicker")),
    ]
    for label, close in closers:
        if not is_open(page):
            open_picker(ui)
        # Staged edits start from the committed selection every time.
        assert not page.is_checked(f"{row(first)} .picker-check"), label
        page.click(f"{row(first)} td.col-name")
        assert staged(page) == {first}
        assert status(page).startswith("1 selected"), label
        assert page.inner_text("#pickerApply") == "Apply (1)"
        close()
        ui.wait_closed(MODAL)
        assert committed(page) == set(), f"{label} must discard the staged selection"
        assert focus_in(page, CHOOSE), f"{label}: focus goes back to the opener"
        assert card_ids(page) == []

    # Without edits a backdrop click closes at once.
    open_picker(ui)
    page.mouse.click(8, 8)
    ui.wait_closed(MODAL)
    assert not page.evaluate("modalManager.isOpen('confirmModal')") and focus_in(page, CHOOSE)

    # Apply commits and focus lands on the card's button.
    open_picker(ui)
    assert focus_in(page, "#pickerSearch")
    page.click(f"{row(first)} .picker-id")
    page.click("#pickerApply")
    ui.wait_closed(MODAL)
    assert committed(page) == {first}
    assert card_ids(page) == [first]
    assert focus_in(page, CHOOSE)
    assert page.inner_text(CHOOSE) == "Edit selection (1)"
    assert page.inner_text("#selectionCount") == "1 selected"
    assert not page.evaluate("document.getElementById('selectionCount').classList.contains('is-empty')")
    assert page.is_enabled("#clearStrategySelection")
    assert page.is_hidden("#selectedEmpty")

    # Clear empties the committed selection and the sweep ranges, with an Undo.
    page.click("#clearStrategySelection")
    assert committed(page) == set() and card_ids(page) == []
    assert page.is_disabled("#clearStrategySelection") and focus_in(page, CHOOSE)
    assert "Select strategies" in page.inner_text("#sweepRanges")
    assert page.inner_text("#selectionNoticeText") == "Cleared 1 strategy"
    # Screen readers hear the notice through a live region that is always in the
    # tree (a live region that appears already filled is often not announced).
    live = page.evaluate("""() => { const l = document.getElementById('selectionAnnounce');
        return {role: l.getAttribute('role'), polite: l.getAttribute('aria-live'), hiddenBox: !!l.closest('[hidden]'),
                insideNotice: !!l.closest('#selectionNotice'),
                statusInNotice: document.querySelectorAll('#selectionNotice [role=status], #selectionNotice [aria-live]').length}; }""")
    assert live == {"role": "status", "polite": "polite", "hiddenBox": False, "insideNotice": False,
                    "statusInNotice": 0}, live
    assert announced(page) == "Selection cleared: 1 strategy removed."
    assert page.get_attribute("#selectionUndo", "aria-describedby") == "selectionNoticeText"
    page.click("#selectionUndo")
    assert committed(page) == {first} and card_ids(page) == [first]
    assert page.is_hidden("#selectionNotice") and focus_in(page, CHOOSE)
    assert "Select strategies" not in page.inner_text("#sweepRanges")
    # The notice can be dismissed without undoing.
    page.click("#clearStrategySelection")
    page.click("#selectionNoticeDismiss")
    assert page.is_hidden("#selectionNotice") and committed(page) == set()
    assert focus_in(page, CHOOSE)


def test_full_names_are_visible_and_escaped(ui, library, server):
    page = ui.page
    ids = [library[s["strategy_id"]]["id"] for s in LONG_STRATEGIES]
    open_picker(ui)

    # Full names in the modal: wrapped, never clipped or ellipsised.
    assert_no_clip(page, f"{BODY} .picker-name", minimum=len(library))
    assert_no_clip(page, f"{BODY} td", minimum=len(library) * 5)
    for spec in LONG_STRATEGIES:
        uuid = library[spec["strategy_id"]]["id"]
        assert page.inner_text(f"{row(uuid)} .picker-name") == spec["name"]
        # The id is a muted second line under the name (no separate ID column).
        assert page.text_content(f"{row(uuid)} td.col-name .picker-id") == spec["strategy_id"]
    assert page.locator(f"#{MODAL} th.col-id").count() == 0
    long_row = page.locator(row(library["f3_long_ic_vix_regime"]["id"]))
    assert long_row.bounding_box()["height"] > 50, "a long name wraps onto several lines"

    # Ids break only after "_" (a <wbr> after each one), never inside a segment.
    long_id = library[LONG_STRATEGIES[1]["strategy_id"]]
    target = page.locator(row(long_id["id"]))
    # Squeeze the table so the id has to wrap.
    page.evaluate(f"document.querySelector('#{MODAL} .picker-table').style.width = '520px'")
    target.scroll_into_view_if_needed()
    breaks = page.evaluate("""(sel) => { const code = document.querySelector(sel);
        const parts = [...code.childNodes].filter(n => n.nodeType === 3);
        const split = parts.filter(n => { const r = document.createRange(); r.selectNodeContents(n);
            return r.getClientRects().length > 1; }).map(n => n.textContent);
        const lines = new Set(parts.map(n => { const r = document.createRange(); r.selectNodeContents(n);
            return Math.round(r.getBoundingClientRect().top); })).size;
        return {wbr: code.querySelectorAll('wbr').length, segments: parts.length, split, lines,
                wrap: getComputedStyle(code).overflowWrap}; }""", f"{row(long_id['id'])} .picker-id")
    assert breaks["wbr"] == long_id["strategy_id"].count("_") == breaks["segments"] - 1, breaks
    assert breaks["split"] == [] and breaks["lines"] > 1, breaks
    page.evaluate(f"document.querySelector('#{MODAL} .picker-table').style.width = ''")
    assert page.evaluate(f"document.querySelector(\"{row(long_id['id'])} .picker-check\").getAttribute('aria-describedby')"
                         f" === document.querySelector(\"{row(long_id['id'])} .picker-id\").id")

    for uuid in ids:
        page.check(f"{row(uuid)} .picker-check")
    page.click("#pickerApply")
    ui.wait_closed(MODAL)

    # The card lists every committed strategy, name A-Z, with its full text.
    assert set(card_ids(page)) == set(ids) == committed(page)
    names = page.evaluate("[...document.querySelectorAll('#strategySelectedList .selected-strategy-name')]"
                          ".map(e => e.textContent)")
    assert names == sorted_like_js(page, [s["name"] for s in LONG_STRATEGIES])
    assert_no_clip(page, "#strategySelectedList .selected-strategy-name", minimum=len(ids))
    assert_no_clip(page, "#strategySelectedList .selected-strategy-meta", minimum=len(ids))
    overflow = page.evaluate("""() => { const c = document.getElementById('strategySelection').getBoundingClientRect();
        return [...document.querySelectorAll('#strategySelectedList li, #strategySelectedList button')]
            .filter(e => { const r = e.getBoundingClientRect(); return r.right > c.right + 0.5 || r.left < c.left - 0.5; })
            .length; }""")
    assert overflow == 0

    # Secondary line: id, entry model label, structure label, tag badge.
    xss = library["f3_xss_probe"]["id"]
    meta = page.inner_text(f"#strategySelectedList li[data-id='{xss}'] .selected-strategy-meta")
    assert "f3_xss_probe" in meta and "Fixed time entry" in meta and "Put credit spread" in meta
    assert page.locator(f"#strategySelectedList li[data-id='{xss}'] .badge").count() == 1
    ic = library["f3_long_ic_vix_regime"]["id"]
    meta = page.inner_text(f"#strategySelectedList li[data-id='{ic}'] .selected-strategy-meta")
    # Labels come from /api/signals (entry model label, structure name).
    signals = http("GET", server["base"] + "/api/signals")
    iv_label = next(m["label"] for m in signals["entry_models"] if m["key"] == "iv")
    ic_label = next(s["name"] for s in signals["structures"] if s["value"] == "ic")
    assert iv_label in meta and ic_label in meta, (meta, iv_label, ic_label)
    remove_label = page.get_attribute(f"#strategySelectedList li[data-id='{ic}'] button", "aria-label")
    assert remove_label == f"Remove {LONG_NAME}"

    # Squeezed until the meta lines wrap: a wrapped line never starts with a
    # visible "·" (the leading separator is clipped) and none ends with one
    # (separators lead their item); the id still starts flush with the name.
    page.evaluate("document.getElementById('strategySelectedList').style.width = '380px'")
    lines = page.evaluate(META_LINES_JS)
    assert any(m["lines"] > 1 for m in lines), lines
    assert all(not m["visibleSepAtStart"] and abs(m["firstText"]) <= 1 for m in lines), lines
    assert lines[0]["sepText"].startswith('"\u00b7"'), lines[0]
    assert_no_clip(page, "#strategySelectedList .selected-strategy-meta", minimum=len(ids))
    page.evaluate("document.getElementById('strategySelectedList').style.width = ''")

    # Markup in a name is shown as text, never parsed.
    assert page.inner_text(f"#strategySelectedList li[data-id='{xss}'] .selected-strategy-name") == XSS_NAME
    assert page.evaluate("window.__f3xss === undefined")
    assert page.locator("#strategySelection img, #strategySelection b, #strategyPickerModal tbody img").count() == 0


def test_search_chips_and_sorting(ui, library):
    page = ui.page
    open_picker(ui)
    everything = metas(page)
    total = len(everything)
    assert len(visible_ids(page)) == total

    # Search: case-insensitive substring over name, id, model, structure, tag.
    search(page, "ORB")
    shown = visible_ids(page)
    expected = [m["id"] for m in everything if "orb" in m["haystack"]]
    assert shown == expected and 0 < len(shown) < total
    assert status(page) == f"0 selected \u00b7 {len(shown)} shown of {total}"
    assert page.is_visible("#pickerResetFilters")
    search(page, "iron condor")
    condors = [m["id"] for m in everything if "iron condor" in m["haystack"]]
    assert visible_ids(page) == condors and condors
    search(page, "f3_xss_PROBE")
    assert visible_ids(page) == [library["f3_xss_probe"]["id"]]
    search(page, "zzz-no-such-strategy")
    assert visible_ids(page) == []
    assert "No strategies match these filters" in page.inner_text("#pickerEmpty")
    page.click("#pickerEmpty button")
    assert len(visible_ids(page)) == total and page.input_value("#pickerSearch") == ""
    assert focus_in(page, "#pickerSearch")

    # The chips sit behind the Filters disclosure; their counts are faceted.
    open_filters(page)
    assert page.get_attribute("#pickerFiltersToggle", "aria-controls") == "pickerFilters"
    assert_facets(page, everything)
    boxes = chip_boxes(page)

    def matching(active, query=""):
        return [m["id"] for m in everything if (not query or query in m["haystack"])
                and all(not v or m[g] in v for g, v in active.items())]

    # Chips: OR within a group ...
    assert page.get_attribute(chip("model", "orb"), "aria-pressed") == "false"
    page.click(chip("model", "orb"))
    assert page.get_attribute(chip("model", "orb"), "aria-pressed") == "true"
    # Pressing a chip moves no chip: widths are fixed (tick slot, reserved count digits).
    assert chip_boxes(page) == boxes
    active = {"model": {"orb"}}
    assert visible_ids(page) == matching(active)
    assert_facets(page, everything, active=active)
    page.click(chip("model", "time"))
    active["model"].add("time")
    either = matching(active)
    assert visible_ids(page) == either and len(either) > len([m for m in everything if m["model"] == "orb"])
    assert_facets(page, everything, active=active)
    # ... AND across groups.
    page.click(chip("structure", "ic"))
    active["structure"] = {"ic"}
    both = matching(active)
    assert visible_ids(page) == both and both
    assert_facets(page, everything, active=active)
    assert chip_boxes(page) == boxes
    custom = chip_state(page)[("tag", "custom")]
    page.click(chip("tag", "custom"))
    if custom["count"]:
        active["tag"] = {"custom"}
    assert chip_state(page)[("tag", "custom")]["pressed"] == bool(custom["count"])
    assert visible_ids(page) == matching(active)
    # The toggle reports the active chips; collapsing keeps them applied.
    n_active = sum(len(v) for v in active.values())
    assert page.inner_text("#pickerFiltersCount") == str(n_active)
    assert page.get_attribute("#pickerFiltersToggle", "aria-label") == f"Filters, {n_active} chips active"
    page.click("#pickerFiltersToggle")
    assert page.is_hidden("#pickerFilters") and visible_ids(page) == matching(active)
    open_filters(page)
    # Search narrows the chip result further, and the counts follow it.
    search(page, "f3_")
    assert visible_ids(page) == matching(active, "f3_")
    assert_facets(page, everything, query="f3_", active=active)
    assert chip_boxes(page) == boxes
    page.click("#pickerResetFilters")
    assert len(visible_ids(page)) == total
    assert page.is_hidden("#pickerResetFilters") and page.is_hidden("#pickerFiltersCount")
    assert page.evaluate("[...document.querySelectorAll('#pickerChips .chip')].every(c => c.getAttribute('aria-pressed') === 'false')")
    assert_facets(page, everything)
    assert staged(page) == set(), "filters never select anything"

    # Dead ends show before a click: unpressed chips at 0 are aria-disabled and ignore clicks.
    xss = library["f3_xss_probe"]["id"]
    search(page, "f3_xss_probe")
    assert_facets(page, everything, query="f3_xss_probe")
    state = chip_state(page)
    dead = next(k for k, c in state.items() if c["count"] == 0)
    assert state[dead]["disabled"]
    page.click(chip(*dead), force=True)  # force: Playwright itself refuses aria-disabled targets
    assert not chip_state(page)[dead]["pressed"] and visible_ids(page) == [xss]
    # A pressed chip whose count drops to 0 stays enabled, so it can be released.
    page.click(chip("model", "time"))
    search(page, "f3_long_ic")
    held = chip_state(page)[("model", "time")]
    assert held["pressed"] and held["count"] == 0 and not held["disabled"]
    assert visible_ids(page) == []
    page.click(chip("model", "time"))
    assert visible_ids(page) == [library["f3_long_ic_vix_regime"]["id"]]
    page.click("#pickerResetFilters")

    # Sorting: Name A-Z by default, then Z-A; Entry model; Structure.
    def column(field):
        return page.evaluate(
            f"[...document.querySelectorAll('{BODY} tr:not([hidden])')].map(r => strategyUI.picker.rows.get(r.dataset.id).meta.{field})")

    def sort_state():
        return page.evaluate(
            f"[...document.querySelectorAll('#{MODAL} th[data-sort-col]')].map(th => [th.dataset.sortCol, th.getAttribute('aria-sort')])")

    assert sort_state() == [["name", "ascending"], ["model", "none"], ["structure", "none"]]
    names = column("name")
    assert names == sorted_like_js(page, names)
    page.click(f"#{MODAL} th[data-sort-col=name] button")
    assert sort_state()[0] == ["name", "descending"]
    assert column("name") == names[::-1]
    page.click(f"#{MODAL} th[data-sort-col=model] button")
    assert sort_state() == [["name", "none"], ["model", "ascending"], ["structure", "none"]]
    labels = column("modelLabel")
    assert labels == sorted_like_js(page, labels)
    page.click(f"#{MODAL} th[data-sort-col=structure] button")
    labels = column("structureLabel")
    assert labels == sorted_like_js(page, labels)
    page.click(f"#{MODAL} th[data-sort-col=structure] button")
    assert sort_state()[2] == ["structure", "descending"]
    assert column("structureLabel") == sorted_like_js(page, labels)[::-1]
    # Inactive sortable headers show a faint up/down arrow so they read as sortable.
    arrows = page.evaluate(f"[...document.querySelectorAll('#{MODAL} th[data-sort-col] .sort-arrow')]"
                           ".map(a => [a.textContent, a.classList.contains('is-idle'), a.getAttribute('aria-hidden')])")
    assert arrows == [["\u2195", True, "true"], ["\u2195", True, "true"], ["\u25bc", False, "true"]]

    # The card lists the committed strategies in the picker's order.
    picks = visible_ids(page)[:4]
    for uuid in picks:
        page.check(f"{row(uuid)} .picker-check")
    page.click("#pickerApply")
    ui.wait_closed(MODAL)
    assert card_ids(page) == picks


def test_bulk_actions_shift_ranges_keyboard_and_selected_only(ui, library):
    page = ui.page
    open_picker(ui)
    total = len(metas(page))
    long_ids = {library[s["strategy_id"]]["id"] for s in LONG_STRATEGIES}

    # Select visible touches only the filtered rows.
    search(page, "f3_")
    assert set(visible_ids(page)) == long_ids
    assert page.inner_text("#pickerSelectVisibleLabel") == f"Select visible ({len(long_ids)})"
    # The invisible width copy is not part of the button's accessible name.
    assert page.get_by_role("button", name=f"Select visible ({len(long_ids)})", exact=True).count() == 1
    page.click("#pickerSelectVisible")
    assert staged(page) == long_ids
    assert unavailable(page, "#pickerSelectVisible")
    # An unavailable bulk button ignores activation.
    page.click("#pickerSelectVisible", force=True)  # force: Playwright refuses aria-disabled targets
    assert staged(page) == long_ids
    search(page, "")
    assert staged(page) == long_ids
    assert status(page) == f"{len(long_ids)} selected \u00b7 {total} shown of {total}"

    # Clear visible clears only the filtered rows.
    search(page, "orb")
    orb_long = {i for i in visible_ids(page) if i in long_ids}
    assert orb_long
    page.click("#pickerClearVisible")
    assert staged(page) == long_ids - orb_long
    search(page, "")

    # Show selected only lists exactly the staged rows.
    page.check("#pickerSelectedOnly")
    assert set(visible_ids(page)) == long_ids - orb_long
    assert page.is_visible("#pickerResetFilters")
    page.uncheck("#pickerSelectedOnly")
    assert len(visible_ids(page)) == total

    page.click("#pickerClearAll")
    assert staged(page) == set() and unavailable(page, "#pickerClearAll")
    assert unavailable(page, "#pickerClearVisible") and not unavailable(page, "#pickerSelectVisible")

    # From the keyboard, a bulk button that its own press makes unavailable keeps
    # the focus (it never drops to <body>), and Tab goes on from the bulk group.
    search(page, "f3_")
    order = page.evaluate("""() => { const f = modalManager.focusables(document.getElementById('strategyPickerModal'));
        return f.map(e => e.id || null); }""")
    for button, key, after in [("#pickerSelectVisible", "Enter", "#pickerClearVisible"),
                               ("#pickerClearVisible", "Space", "#pickerClearAll"),
                               ("#pickerSelectVisible", "Enter", "#pickerClearVisible"),
                               ("#pickerClearAll", "Enter", None)]:
        page.focus(button)
        page.keyboard.press(key)
        page.wait_for_timeout(50)  # Chromium moves focus off a disabled button a frame later
        assert focus_in(page, button) and unavailable(page, button), (button, key)
        assert page.evaluate("document.activeElement !== document.body")
        page.keyboard.press("Tab")
        if after:
            assert focus_in(page, after), (button, after)
        else:
            # The control after the bulk group (never the dialog's first control, the x).
            nxt = page.evaluate("""() => { const a = document.activeElement;
                const bulk = document.querySelector('#strategyPickerModal .picker-bulk');
                return {after: !!(bulk.compareDocumentPosition(a) & Node.DOCUMENT_POSITION_FOLLOWING) && !bulk.contains(a),
                        id: a.id, cls: a.className}; }""")
            assert nxt["after"] and nxt["id"] != "closeStrategyPicker", (nxt, order)
    assert staged(page) == set()
    search(page, "")

    # Shift-click selects the range between the last clicked row and this one.
    shown = visible_ids(page)
    page.click(f"{row(shown[2])} td.col-name")
    page.click(f"{row(shown[7])} td.col-model", modifiers=["Shift"])
    assert staged(page) == set(shown[2:8])
    # ... and toggles it off again from the new anchor.
    page.click(f"{row(shown[4])} td.col-name", modifiers=["Shift"])
    assert staged(page) == {shown[2], shown[3]}
    page.click("#pickerClearAll")

    # Over the visible rows only: hidden rows between the two are left alone.
    open_filters(page)
    page.click(chip("model", "orb"))
    shown = visible_ids(page)
    assert len(shown) >= 4
    page.click(f"{row(shown[0])} .picker-check")
    page.click(f"{row(shown[3])} .picker-check", modifiers=["Shift"])
    assert staged(page) == set(shown[:4])
    page.click("#pickerResetFilters")
    page.click("#pickerClearAll")

    # Keyboard: one checkbox in the Tab order, arrows move, Space toggles.
    shown = visible_ids(page)
    page.focus(f"{row(shown[0])} .picker-check")
    assert page.evaluate(f"document.querySelectorAll('{BODY} .picker-check[tabindex=\"0\"]').length") == 1
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    assert focus_in(page, f"{row(shown[2])} .picker-check")
    page.keyboard.press("Space")
    assert staged(page) == {shown[2]}
    page.keyboard.press("End")
    assert focus_in(page, f"{row(shown[-1])} .picker-check")
    page.keyboard.press("Home")
    page.keyboard.press("Space")
    assert staged(page) == {shown[0], shown[2]}
    assert page.evaluate(f"document.querySelector(\"{row(shown[0])}\").classList.contains('is-selected')")
    page.keyboard.press("Tab")
    assert page.evaluate(f"!document.getElementById('pickerTableBody').contains(document.activeElement)")

    # Cancel: none of this reaches the committed selection.
    page.click("#pickerCancel")
    ui.wait_closed(MODAL)
    assert committed(page) == set()


def test_card_remove_show_all_reload_and_sweep_post(ui, library, server):
    page = ui.page

    # 20 strategies that define SHORT_PUT_DELTA, via one shift-click range.
    open_picker(ui)
    search(page, "")
    # Only strategies whose own SHORT_PUT_DELTA bounds admit the swept 0.10 and 0.12 (the
    # builder refuses a target outside a strategy's MIN/MAX bounds before it posts).
    eligible = page.evaluate(
        "strategyUI.picker.metas.filter(m => { const p = strategyUI.strategies.find(s => s.id === m.id).parameters || {};"
        " return p.SHORT_PUT_DELTA !== undefined"
        " && (p.SHORT_PUT_DELTA_MIN === undefined || p.SHORT_PUT_DELTA_MIN <= 0.1)"
        " && (p.SHORT_PUT_DELTA_MAX === undefined || p.SHORT_PUT_DELTA_MAX >= 0.12); }).map(m => m.id)")
    assert len(eligible) >= 21
    page.check("#pickerSelectedOnly")  # nothing staged: empty list
    assert visible_ids(page) == []
    page.uncheck("#pickerSelectedOnly")
    picked = eligible[:20]
    for uuid in picked:
        page.check(f"{row(uuid)} .picker-check")
    page.click("#pickerApply")
    ui.wait_closed(MODAL)
    assert committed(page) == set(picked)
    assert page.inner_text(CHOOSE) == "Edit selection (20)"
    assert page.inner_text("#selectionCount") == "20 selected"

    # The first 12 rows, then "Show all 20".
    assert len(card_ids(page)) == 12
    toggle = page.locator("#selectedShowAll")
    assert toggle.inner_text() == "Show all 20" and toggle.get_attribute("aria-expanded") == "false"
    toggle.click()
    assert len(card_ids(page)) == 20 and set(card_ids(page)) == set(picked)
    assert toggle.inner_text() == "Show fewer" and toggle.get_attribute("aria-expanded") == "true"
    assert page.evaluate("getComputedStyle(document.getElementById('strategySelectedList')).overflowY") == "visible"
    # One row per strategy (a single column, top to bottom) across the card's
    # full width (UX review 2: no narrower cap that leaves the right side empty).
    layout = page.evaluate("""() => { const lis = [...document.querySelectorAll('#strategySelectedList li')];
        const tops = lis.map(li => li.getBoundingClientRect().top);
        const card = document.getElementById('strategySelection');
        const cs = getComputedStyle(card);
        return {cols: new Set(lis.map(li => Math.round(li.getBoundingClientRect().left))).size,
                downward: tops.every((t, i) => !i || t > tops[i - 1]),
                width: document.getElementById('strategySelectedList').getBoundingClientRect().width,
                header: card.querySelector('.sweep-select-header').getBoundingClientRect().width,
                inner: card.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight)}; }""")
    assert layout["cols"] == 1 and layout["downward"], layout
    assert abs(layout["width"] - layout["inner"]) <= 1 and abs(layout["header"] - layout["inner"]) <= 1, layout

    # "Show fewer" removes the rows above the toggle; the page scrolls with it so the
    # toggle (which keeps focus) stays where it was instead of the card leaving the view.
    toggle.scroll_into_view_if_needed()
    page.evaluate("window.scrollBy(0, 120)")
    before = page.evaluate("document.getElementById('selectedShowAll').getBoundingClientRect().top")
    toggle.focus()
    page.keyboard.press("Enter")
    assert len(card_ids(page)) == 12 and toggle.inner_text() == "Show all 20"
    after = page.evaluate("document.getElementById('selectedShowAll').getBoundingClientRect().top")
    assert abs(after - before) <= 1, (before, after)
    assert focus_in(page, "#selectedShowAll")
    assert page.evaluate("document.getElementById('strategySelection').getBoundingClientRect().bottom > 0")
    toggle.click()
    assert len(card_ids(page)) == 20

    # x removes one row (with an Undo); focus moves to the next row's x; ranges follow.
    order = card_ids(page)
    gone = order[0]
    gone_name = page.evaluate("(id) => strategyUI.strategies.find(s => s.id === id).name", gone)
    page.click(f"#strategySelectedList li[data-id='{gone}'] button")
    assert committed(page) == set(picked) - {gone}
    assert page.inner_text("#selectionNoticeText") == "Removed 1 strategy"
    assert announced(page) == f"Removed \u201c{gone_name}\u201d from the selection."
    assert page.get_attribute("#selectionNoticeText", "title") == f"Removed \u201c{gone_name}\u201d."
    page.click("#selectionUndo")
    assert committed(page) == set(picked) and card_ids(page) == order and page.is_hidden("#selectionNotice")

    # Clicking the same spot again and again removes the row that slid into the
    # removed one's place: the notice appears in the header line, so nothing
    # above the removed row moves. One Undo restores the whole run.
    card_to_top(page)
    geometry = """() => ({header: document.querySelector('#strategySelection .sweep-select-header').getBoundingClientRect().height,
        tops: [...document.querySelectorAll('#strategySelectedList li')].map(li => li.getBoundingClientRect().top)})"""
    before = page.evaluate(geometry)
    box = page.locator(f"#strategySelectedList li[data-id='{order[2]}'] button").bounding_box()
    spot = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    removed = []
    for i in range(3):
        was = committed(page)
        page.mouse.click(*spot)
        removed += list(was - committed(page))
        now = page.evaluate(geometry)
        assert now["header"] == before["header"], (i, before["header"], now["header"])
        assert now["tops"][:2] == before["tops"][:2], "rows above the removed one never move"
        assert now["tops"][2] == before["tops"][2], "the next row takes the removed row's place"
    assert removed == order[2:5]
    assert page.inner_text("#selectionNoticeText") == "Removed 3 strategies"
    notice_top = page.evaluate("document.getElementById('selectionNotice').getBoundingClientRect().top")
    header = page.evaluate("document.querySelector('#strategySelection .sweep-select-header').getBoundingClientRect()")
    assert header["top"] <= notice_top and notice_top < header["bottom"]
    page.click("#selectionUndo")
    assert committed(page) == set(picked) and card_ids(page) == order and page.is_hidden("#selectionNotice")
    # Clear after removals is part of the same run.
    page.click(f"#strategySelectedList li[data-id='{order[3]}'] button")
    page.click("#clearStrategySelection")
    assert committed(page) == set() and page.inner_text("#selectionNoticeText") == "Cleared 20 strategies"
    page.click("#selectionUndo")
    assert committed(page) == set(picked) and card_ids(page) == order[:12]
    page.click("#selectedShowAll")
    assert card_ids(page) == order
    page.click(f"#strategySelectedList li[data-id='{gone}'] button")
    assert committed(page) == set(picked) - {gone}
    assert card_ids(page) == order[1:]
    assert focus_in(page, f"#strategySelectedList li[data-id='{order[1]}'] button")
    assert page.inner_text("#selectionCount") == "19 selected"
    assert page.evaluate("strategyUI.getSelectedStrategies().length") == 19
    sweep_row = "#sweepRanges .sweep-range-row[data-param=SHORT_PUT_DELTA]"
    assert page.locator(sweep_row).count() == 1

    # A library reload keeps the selection; ids that disappeared are dropped with a notice.
    long_ids = {library[s["strategy_id"]]["id"] for s in LONG_STRATEGIES}
    deleted = next(i for i in order[1:] if i not in long_ids)
    deleted_name = page.evaluate("(id) => strategyUI.strategies.find(s => s.id === id).name", deleted)
    http("DELETE", server["base"] + f"/api/strategies/{deleted}")
    extra = {"name": "F3 added after the selection", "strategy_id": "f3_added_later", "signal_type": "time",
             "parameters": dict(LONG_STRATEGIES[2]["parameters"])}
    assert http("POST", server["base"] + "/api/strategies/import", {"strategies": [extra]})["imported"] == 1
    page.evaluate("strategyUI.loadStrategies()")
    page.wait_for_function("!document.getElementById('selectionNotice').hidden")
    # The notice counts the dropped strategy (the announcement and tooltip name it),
    # offers no Undo (it is gone) and can be dismissed.
    assert page.inner_text("#selectionNoticeText") == "Removed 1 deleted strategy"
    sentence = f"\u201c{deleted_name}\u201d is no longer in the library and was removed from the selection."
    assert announced(page) == sentence
    assert page.get_attribute("#selectionNoticeText", "title") == sentence
    assert page.is_hidden("#selectionUndo")
    expected = set(picked) - {gone, deleted}
    assert committed(page) == expected and set(card_ids(page)) == expected
    assert page.inner_text("#selectionCount") == "18 selected"
    page.click("#selectionNoticeDismiss")
    assert page.is_hidden("#selectionNotice") and focus_in(page, CHOOSE)

    # The sweep POST carries exactly the committed ids.
    page.fill(f"{sweep_row} .sweep-values", "0.1, 0.12")
    if not page.is_checked(f"{sweep_row} .sweep-include"):
        page.check(f"{sweep_row} .sweep-include")
    page.fill("#sweepName", "f3 selection")
    page.select_option("#sweepMode", "grid")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/sweeps")) as resp:
        page.click("#startSweepBtn")
    plan = resp.value.json()
    Seed(server).call("POST", f"/api/sweeps/{plan['batch_id']}/control", {"action": "cancel"})  # a real sweep
    assert f"Sweep #{plan['batch_id']} " in ui.alert_text()
    posts = ui.posted("/api/sweeps")
    assert len(posts) == 1
    # The backend planned one search per committed strategy.
    assert sorted(s["strategy_uuid"] for s in plan["strategies"]) == sorted(expected)
    assert sorted(posts[0]["strategy_ids"]) == sorted(expected) == sorted(committed(page))
    assert sorted(posts[0]["strategy_ids"]) == sorted(card_ids(page))

    # Clean up the library for the other tests in this module.
    http("DELETE", server["base"] + f"/api/strategies/{page.evaluate('strategyUI.strategies.find(s => s.strategy_id === \"f3_added_later\").id')}")


def test_reload_while_open_keeps_staged_edits_and_focus(ui, library, server):
    """A library reload while the picker is open rebuilds its rows; focus stays on the same row."""
    page = ui.page
    extra = [{"name": f"F3 reload probe {i}", "strategy_id": f"f3_reload_probe_{i}", "signal_type": "time",
              "parameters": dict(LONG_STRATEGIES[2]["parameters"])} for i in range(3)]
    assert http("POST", server["base"] + "/api/strategies/import", {"strategies": extra})["imported"] == 3
    page.evaluate("strategyUI.loadStrategies()")
    page.wait_for_function("strategyUI.strategies.filter(s => s.strategy_id.startsWith('f3_reload_probe_')).length === 3")
    ids = page.evaluate("Object.fromEntries(strategyUI.strategies.map(s => [s.strategy_id, s.id]))")
    keep, other, last = (ids[f"f3_reload_probe_{i}"] for i in range(3))

    open_picker(ui)
    search(page, "f3_reload_probe")
    assert visible_ids(page) == [keep, other, last]
    for uuid in (keep, other):
        page.click(f"{row(uuid)} td.col-name")
    page.focus(f"{row(keep)} .picker-check")

    # Another strategy disappears: staged edits are kept (minus the deleted id),
    # the dialog stays open and focus is still on the same row's checkbox.
    http("DELETE", server["base"] + f"/api/strategies/{other}")
    page.evaluate("strategyUI.loadStrategies()")
    page.wait_for_function(f"!strategyUI.picker.rows.has('{other}')")
    assert is_open(page) and staged(page) == {keep}
    assert focus_in(page, f"{row(keep)} .picker-check")
    assert page.get_attribute(f"{row(keep)} .picker-check", "tabindex") == "0"
    assert visible_ids(page) == [keep, last] and page.input_value("#pickerSearch") == "f3_reload_probe"

    # The focused row itself disappears: focus goes to the search box.
    http("DELETE", server["base"] + f"/api/strategies/{keep}")
    page.evaluate("strategyUI.loadStrategies()")
    page.wait_for_function(f"!strategyUI.picker.rows.has('{keep}')")
    assert is_open(page) and staged(page) == set() and focus_in(page, "#pickerSearch")

    # A focused chip is focused again after the rebuild.
    search(page, "")
    open_filters(page)
    page.focus(chip("model", "orb"))
    old_chip = page.evaluate_handle(f"document.querySelector(\"{chip('model', 'orb')}\")")
    page.evaluate("strategyUI.loadStrategies()")  # awaited: the rebuild is done when this returns
    assert not page.evaluate("(c) => c.isConnected", old_chip), "the chips were rebuilt"
    assert page.evaluate(f"document.activeElement === document.querySelector(\"{chip('model', 'orb')}\")")
    page.keyboard.press("Escape")
    ui.wait_closed(MODAL)
    http("DELETE", server["base"] + f"/api/strategies/{last}")


def test_keyboard_only_flow(ui, library):
    page = ui.page
    target = library["f3_long_ic_vix_regime"]["id"]

    # From the top of the page, the skip link is the first Tab stop and leads
    # past the Strategy Library (a Tab stop per strategy button) to the builder.
    page.keyboard.press("Tab")
    assert focus_in(page, "#skipToSweep")
    skip = page.evaluate("(() => { const r = document.getElementById('skipToSweep').getBoundingClientRect();"
                         " return {top: r.top, h: r.height, text: document.getElementById('skipToSweep').textContent}; })()")
    assert skip["top"] >= 0 and skip["h"] > 20 and skip["text"] == "Skip to Sweep Builder", skip
    page.keyboard.press("Enter")
    assert focus_in(page, "#sweepHeading")
    page.keyboard.press("Tab")
    assert focus_in(page, CHOOSE)
    # Off screen again once focus moves on.
    assert page.evaluate("document.getElementById('skipToSweep').getBoundingClientRect().bottom <= 0")

    # Open from the keyboard; type to filter; ArrowDown enters the list.
    page.focus(CHOOSE)
    page.keyboard.press("Enter")
    ui.wait_open(MODAL)
    assert focus_in(page, "#pickerSearch")
    page.keyboard.type("f3_long_ic")
    page.wait_for_function("strategyUI.picker.query === 'f3_long_ic'")
    assert visible_ids(page) == [target]
    page.keyboard.press("ArrowDown")
    assert focus_in(page, f"{row(target)} .picker-check")
    assert page.evaluate(f"document.querySelector(\"{row(target)} .picker-check\").matches(':focus-visible')")
    page.keyboard.press("Space")
    assert staged(page) == {target}
    assert status(page).startswith("1 selected \u00b7 1 shown of ")

    # Tab reaches Apply; Enter commits and focus returns to the card's button.
    for _ in range(4):
        if focus_in(page, "#pickerApply"):
            break
        page.keyboard.press("Tab")
    assert focus_in(page, "#pickerApply")
    page.keyboard.press("Enter")
    ui.wait_closed(MODAL)
    assert committed(page) == {target} and card_ids(page) == [target]
    assert focus_in(page, CHOOSE)

    # The card's x is reachable by Tab and removes the row from the keyboard.
    for _ in range(6):
        page.keyboard.press("Tab")
        if page.evaluate("document.activeElement.matches('#strategySelectedList button')"):
            break
    assert page.evaluate("document.activeElement.getAttribute('aria-label')") == f"Remove {LONG_NAME}"
    page.keyboard.press("Enter")
    assert committed(page) == set() and focus_in(page, CHOOSE)


def test_empty_library_states(server, browser, plotly, library):
    from backend.database import Database

    # A really empty library: the rows are put back afterwards with their UUIDs.
    db = Database(Path(server["db"]))
    saved = [dict(r) for r in db.conn.execute("SELECT * FROM strategies").fetchall()]
    http("DELETE", server["base"] + "/api/strategies/all")
    assert http("GET", server["base"] + "/api/strategies") == []
    context, ui = make_ui(browser, server, plotly, width=1366, height=900)
    page = ui.page
    try:
        page.goto(server["base"] + "/", wait_until="domcontentloaded")
        page.wait_for_function("typeof resultsUI !== 'undefined' && resultsUI.state !== 'loading'"
                               " && document.getElementById('objectiveRows').children.length > 0")
        page.wait_for_function("document.getElementById('selectedEmpty').classList.contains('is-library-empty')")
        # The card says the library is empty and leads there; Choose is no longer the primary action.
        assert page.inner_text("#selectedEmptyText").startswith("Your strategy library is empty")
        assert page.is_visible("#openLibraryFromSelection")
        assert not page.evaluate("document.getElementById('chooseStrategiesBtn').classList.contains('btn-primary')")
        page.click("#openLibraryFromSelection")
        assert focus_in(page, "#addStrategyBtn")

        # The picker's empty state: no toolbar, the message and the same way out.
        open_picker(ui)
        empty = page.locator("#pickerEmpty")
        assert empty.locator("p").inner_text() == "No strategies yet \u2014 build one in the Strategy Library"
        assert page.is_hidden(f"#{MODAL} .picker-table")
        assert page.is_hidden("#pickerToolbar") and page.is_hidden("#pickerFilters") and page.is_hidden("#pickerHelp")
        assert focus_in(page, "#pickerEmpty button")
        assert empty.locator("button").inner_text() == "Open Strategy Library"
        # One primary action: no Apply, and the footer's only button is Close.
        assert page.is_hidden("#pickerApply") and page.inner_text("#pickerCancel") == "Close"
        assert page.locator(f"#{MODAL} .btn-primary:visible").count() == 1
        assert page.is_hidden("#pickerStatus")
        # A short dialog for a one-line message, still centred.
        box = page.evaluate(f"document.querySelector('#{MODAL} .modal-content').getBoundingClientRect().toJSON()")
        assert box["height"] < 360 and abs(box["top"] - (900 - box["height"]) / 2) <= 1, box
        shots = Path(os.environ["UI_SHOTS_DIR"]) if os.environ.get("UI_SHOTS_DIR") else None
        if shots:
            shots.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(shots / "modal_empty_library_1366x900.png"))
        page.click("#pickerEmpty button")
        ui.wait_closed(MODAL)
        assert focus_in(page, "#addStrategyBtn")
        assert committed(page) == set()
        if shots:
            page.locator("#strategySelection").scroll_into_view_if_needed()
            page.locator("#strategySelection").screenshot(path=str(shots / "card_empty_library_1366x900.png"))
        assert not ui.errors, ui.errors
    finally:
        context.close()
        cols = list(saved[0]) if saved else []
        db.conn.executemany(
            f"INSERT OR REPLACE INTO strategies ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            [tuple(r[c] for c in cols) for r in saved])
        db.conn.commit()
        db.close()
    assert len(http("GET", server["base"] + "/api/strategies")) == len(saved)


def test_text_contrast(ui, library):
    """Text on the card and in the picker meets WCAG AA (4.5:1); disabled chips are exempt."""
    page = ui.page
    # A WhisperTrades and a Custom strategy stay on the card after the first is removed.
    picks = [library["f3_long_ic_vix_regime"]["id"], library["f3_xss_probe"]["id"],
             library[LONG_STRATEGIES[1]["strategy_id"]]["id"]]
    pick_strategies(page, picks)
    page.click(f"#strategySelectedList li[data-id='{picks[0]}'] button")  # notice with Undo
    card = page.evaluate(CONTRAST_JS, [
        "#selectionCount", "#strategySelectedList .selected-strategy-name",
        "#strategySelectedList .selected-strategy-meta .meta-item:not(.meta-item-id):not(:has(.badge))",
        "#strategySelectedList .selected-strategy-meta code", "#selectionNoticeText", "#selectionUndo",
        ".sweep-select-title", "#strategySelectedList .badge-whispertrades",
        "#strategySelectedList .badge-non-whispertrades",
    ])
    page.click("#clearStrategySelection")
    page.click("#selectionNoticeDismiss")
    card += page.evaluate(CONTRAST_JS, ["#selectionCount.is-empty", "#selectedEmptyText", "#sweepRanges .empty-note"])

    open_picker(ui)
    # Tag badges on selected (amber-tinted) rows, both kinds.
    wt = page.evaluate("strategyUI.picker.metas.find(m => m.tag === 'whispertrades').id")
    custom = page.evaluate("strategyUI.picker.metas.find(m => m.tag !== 'whispertrades').id")
    for uuid in (wt, custom):
        page.click(f"{row(uuid)} td.col-name")
    page.hover("#pickerApply")  # no row hover tint
    badges = page.evaluate(CONTRAST_JS, [f"{row(wt)}.is-selected .badge-whispertrades",
                                         f"{row(custom)}.is-selected .badge-non-whispertrades",
                                         "#pickerTableBody tr:not(.is-selected) .badge-whispertrades",
                                         "#pickerTableBody tr:not(.is-selected) .badge-non-whispertrades"])
    page.click("#pickerClearAll")
    open_filters(page)
    page.click(chip("model", "orb"))
    modal = badges + page.evaluate(CONTRAST_JS, [
        "#pickerSearch::placeholder",
        "#pickerChips .chip[aria-pressed=false]:not([aria-disabled]) .chip-count",
        "#pickerChips .chip[aria-pressed=false]:not([aria-disabled]) .chip-label",
        "#pickerChips .chip[aria-pressed=true] .chip-count", "#pickerChips .chip[aria-pressed=true] .chip-label",
        ".chip-group-label", "#pickerTableBody tr:not([hidden]) .picker-name",
        "#pickerTableBody tr:not([hidden]) .picker-id", "#pickerTableBody tr:not([hidden]) td.col-model",
        "#pickerStatus", "#pickerHelp", "#pickerResetFilters", f"#{MODAL} thead th", ".picker-selected-only",
    ])
    found = card + modal
    assert not [f for f in found if f.get("missing")], found
    low = [f for f in found if f["ratio"] < 4.5]
    assert not low, low


@pytest.mark.parametrize("width,height", [(1920, 1080), (1366, 768), (1366, 640), (1024, 768), (1024, 600)])
def test_layout_and_screenshots(server, browser, plotly, library, width, height, tmp_path):
    shots = Path(os.environ["UI_SHOTS_DIR"]) if os.environ.get("UI_SHOTS_DIR") else tmp_path
    shots.mkdir(parents=True, exist_ok=True)
    context, ui = _open_ui(browser, server, plotly, width, height)
    page = ui.page
    try:
        live = page.evaluate("strategyUI.strategies.map(s => [s.strategy_id, s.id])")
        ids = dict(live)

        def fits_page():
            return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

        def shoot_card(name):
            # A page-coordinate clip of a full-page capture: an element shot of a
            # card taller than the window would put the sticky top bar over it.
            clip = page.evaluate("""() => { const r = document.getElementById('strategySelection').getBoundingClientRect();
                return {x: r.left + scrollX, y: r.top + scrollY, width: r.width, height: r.height}; }""")
            page.screenshot(path=str(shots / f"card_{name}_{width}x{height}.png"), full_page=True, clip=clip)

        assert fits_page()
        shoot_card("empty")

        three = [ids["f3_long_ic_vix_regime"], ids[LONG_STRATEGIES[1]["strategy_id"]], ids["f3_xss_probe"]]
        pick_strategies(page, three)
        assert set(card_ids(page)) == set(three)
        assert_no_clip(page, "#strategySelectedList .selected-strategy-name", minimum=3)
        assert fits_page()
        shoot_card("3_selected")

        twenty = [i for sid, i in sorted(live) if not sid.startswith("f3_")][:17] + three
        pick_strategies(page, twenty)
        assert len(card_ids(page)) == 12 and page.is_visible("#selectedShowAll")
        assert fits_page()
        # Compact rows: a one-line name plus the meta line stays under ~50 px;
        # one row per strategy at every width (a single column).
        dense = page.evaluate("""() => { const lis = [...document.querySelectorAll('#strategySelectedList li')];
            const own = lis.filter(l => { const n = l.querySelector('.selected-strategy-name');
                    return n.getBoundingClientRect().height < 1.5 * parseFloat(getComputedStyle(n).lineHeight); })
                .map(l => { const cs = getComputedStyle(l);
                    return l.querySelector('.selected-strategy-text').getBoundingClientRect().height
                        + parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom) + 2; }).sort((a, b) => a - b);
            return {oneLine: own.length, median: own[Math.floor(own.length / 2)],
                    cols: new Set(lis.map(l => Math.round(l.getBoundingClientRect().left))).size}; }""")
        shoot_card("20_selected")
        assert dense["oneLine"] >= 3 and dense["median"] <= 50, dense
        assert dense["cols"] == 1, dense
        page.click("#selectedShowAll")
        assert len(card_ids(page)) == 20
        assert_no_clip(page, "#strategySelectedList .selected-strategy-name", minimum=20)
        # The meta line (id · model · structure · tag): no line, wrapped or not,
        # starts with a visible separator, and the id starts flush with the name.
        lines = page.evaluate(META_LINES_JS)
        # id, model, structure, tag, plus the unsupported count where the definition has one.
        flagged = page.evaluate("[...document.querySelectorAll('#strategySelectedList .selected-strategy-meta')]"
                                ".map(m => !!m.querySelector('.badge-unsupported-chip'))")
        assert len(lines) == 20 and all(m["items"] == 4 + f and not m["visibleSepAtStart"]
                                        for m, f in zip(lines, flagged)), lines
        assert all(abs(m["firstText"]) <= 1 for m in lines), lines
        page.click("#selectedShowAll")
        # Three x clicks on one spot remove three consecutive rows; the notice sits
        # in the header line, so the header keeps its height and no row above moves.
        card_to_top(page)
        order = card_ids(page)
        header_h = page.evaluate("document.querySelector('#strategySelection .sweep-select-header').getBoundingClientRect().height")
        tops = page.evaluate("[...document.querySelectorAll('#strategySelectedList li')].map(li => li.getBoundingClientRect().top)")
        box = page.locator(f"#strategySelectedList li[data-id='{order[1]}'] button").bounding_box()
        for _ in range(3):
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        assert committed(page) == set(twenty) - set(order[1:4])
        assert page.inner_text("#selectionNoticeText") == "Removed 3 strategies"
        assert page.evaluate("document.querySelector('#strategySelection .sweep-select-header').getBoundingClientRect().height") == header_h
        assert page.evaluate("[...document.querySelectorAll('#strategySelectedList li')].map(li => li.getBoundingClientRect().top)")[:2] == tops[:2]
        assert fits_page()
        shoot_card("removed_undo")
        page.click("#selectionUndo")
        assert committed(page) == set(twenty)

        # The modal: min(1200px, 94vw) wide, min(760px, 100dvh - 2rem) high and
        # centred; header, one-line toolbar and footer in view; the list scrolls
        # and keeps most of the height.
        open_picker(ui)
        box = page.evaluate(GEOMETRY_JS)
        assert abs(box["w"] - min(1200, 0.94 * width)) <= 1, box
        assert abs(box["h"] - min(760, height - 32)) <= 1, box
        assert box["top"] >= 0 and box["bottom"] <= height and box["footer"] <= height, box
        assert abs(box["top"] - (height - box["h"]) / 2) <= 1, box
        assert box["left"] >= 0 and box["right"] <= width, box
        assert box["scrolls"], "the list area scrolls inside the dialog"
        assert box["toolbarOneLine"], box
        assert box["rowH"] <= 46, box
        # The Filters disclosure starts open only on tall windows.
        expanded = page.get_attribute("#pickerFiltersToggle", "aria-expanded") == "true"
        assert expanded == (height >= 900)
        # Open, the chip panel takes its share: the library (bundled market data
        # on) has nine structures, so the structure chips wrap to a second line
        # and the floor is the one checked below for open Filters; collapsed,
        # the list gets that space back.
        assert box["fullRows"] >= ((9 if expanded else 10) if height >= 1000 else 6 if height >= 640 else 5), box
        assert_no_clip(page, f"{BODY} td")
        page.screenshot(path=str(shots / f"modal_unfiltered_{width}x{height}.png"))
        if expanded:
            page.click("#pickerFiltersToggle")
            assert page.is_hidden("#pickerFilters")
            collapsed = page.evaluate(GEOMETRY_JS)
            assert collapsed["fullRows"] >= 12 and collapsed["listH"] > box["listH"], (collapsed, box)
            page.click("#pickerFiltersToggle")
            assert page.get_attribute("#pickerFiltersToggle", "aria-expanded") == "true"
            assert page.evaluate(GEOMETRY_JS)["fullRows"] == box["fullRows"]

        # The toolbar keeps its geometry while typing ("Select visible (N)" is as
        # wide as its widest count) and when the first chip is pressed (the
        # Filters badge keeps its slot).
        toolbar = ("() => ['pickerSearch', 'pickerFiltersToggle', 'pickerSelectedOnly', 'pickerSelectVisible', "
                   "'pickerClearVisible', 'pickerClearAll'].map(id => { const r = document.getElementById(id)"
                   ".getBoundingClientRect(); return [Math.round(r.x * 10) / 10, Math.round(r.width * 10) / 10]; })")
        still = page.evaluate(toolbar)
        for q in ["v", "vi", "vix 1", "zz", "orb", ""]:
            search(page, q)
            assert page.evaluate(toolbar) == still, q

        # Filters open: the chip panel never squeezes the list below five rows.
        open_filters(page)
        box = page.evaluate(GEOMETRY_JS)
        assert box["fullRows"] >= (9 if height >= 1000 else 5), box
        page.screenshot(path=str(shots / f"modal_filters_open_{width}x{height}.png"))

        page.click(chip("model", "orb"))
        assert page.evaluate(toolbar) == still, "pressing the first chip moves nothing in the toolbar"
        page.click(chip("structure", "pcs"))
        search(page, "spread")
        assert visible_ids(page)
        page.screenshot(path=str(shots / f"modal_filtered_{width}x{height}.png"))

        page.click("#pickerResetFilters")
        page.check("#pickerSelectedOnly")
        assert len(visible_ids(page)) == 20
        page.screenshot(path=str(shots / f"modal_selected_only_{width}x{height}.png"))
        page.uncheck("#pickerSelectedOnly")

        search(page, "f3_")
        target = page.locator(row(ids[LONG_STRATEGIES[1]["strategy_id"]]))
        target.scroll_into_view_if_needed()
        assert_no_clip(page, f"{BODY} tr:not([hidden]) .picker-name", minimum=len(LONG_STRATEGIES))
        page.screenshot(path=str(shots / f"modal_long_name_{width}x{height}.png"))
        # Esc in the search box clears it first; the second Esc closes.
        page.focus("#pickerSearch")
        page.keyboard.press("Escape")
        assert is_open(page) and page.input_value("#pickerSearch") == ""
        page.keyboard.press("Escape")
        ui.wait_closed(MODAL)
        assert not ui.errors, ui.errors
    finally:
        context.close()


@pytest.mark.parametrize("width,height", [(1920, 1080), (1366, 768)])
def test_picker_tag_chips_stay_on_one_line(server, browser, plotly, library, width, height):
    """The TAG column never wraps its chip ("FIXTURE", "SAMPLE", ...) at the common widths."""
    context, ui = _open_ui(browser, server, plotly, width, height)
    try:
        open_picker(ui)
        chips = ui.page.evaluate(f"""() => [...document.querySelectorAll('{BODY} td.col-tag')]
            .filter(td => td.offsetParent !== null).map(td => {{
                const b = td.querySelector('.badge') || td.firstElementChild;
                const cs = getComputedStyle(b);
                const lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.3;
                const pad = parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom)
                    + parseFloat(cs.borderTopWidth) + parseFloat(cs.borderBottomWidth);
                return {{text: b.textContent, sw: td.scrollWidth, cw: td.clientWidth, bsw: b.scrollWidth,
                        bcw: b.clientWidth, h: b.getBoundingClientRect().height - pad, lh,
                        ws: cs.whiteSpace}}; }})""")
        assert len(chips) >= 10, chips
        for c in chips:
            assert c["sw"] <= c["cw"] and c["bsw"] <= c["bcw"], (width, c)   # nothing cut off
            assert c["h"] < 1.5 * c["lh"] and c["ws"] == "nowrap", (width, c)  # a single line
        assert not ui.errors, ui.errors
    finally:
        context.close()
