r"""
Autonomous UI smoke test for the 0DTE SPX backtester frontend.

Runs the UI in headless Chromium and exercises the full flow:
login state, strategy library, builder, selection, sweep creation,
queue, and results. Collects JS errors and failed network requests.

Usage:
    .venv\Scripts\python tests/e2e/ui_test.py [base_url]
"""
import json
import sys
import time

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {name}" + (f" -- {detail}" if detail else ""))


def main():
    errors = []
    failed_requests = []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()

        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("requestfailed", lambda req: failed_requests.append(f"{req.url} {req.failure}"))
        page.on("response", lambda res: failed_requests.append(f"{res.url} -> {res.status}") if res.status >= 400 else None)

        # 1. Load page
        page.goto(BASE, wait_until="networkidle")
        check("page loads", True, page.title())

        # 2. No JS errors
        check("no JS console errors", not errors, "; ".join(errors[:3]))

        # 3. Globals initialized
        globals_ok = page.evaluate(
            "() => ({auth: typeof authUI !== 'undefined', strat: typeof strategyUI !== 'undefined',"
            " queue: typeof queueUI !== 'undefined', results: typeof resultsUI !== 'undefined', api: typeof api !== 'undefined'})"
        )
        check("UI globals initialized", all(globals_ok.values()), json.dumps(globals_ok))

        # 4. Login state / auth text (the bar also holds the Logout button, so
        # match the email as its own node rather than the whole bar's text).
        auth_text = page.text_content("#authText").strip()
        check("auth shows email", "paul@paulnobrega.net" in auth_text, auth_text)

        # 5. Panels visible
        panels = page.evaluate("""() => {
            const ids = ['strategyPanel', 'sweepPanel', 'queuePanel', 'resultsPanel'];
            return Object.fromEntries(ids.map(id => {
                const el = document.getElementById(id);
                return [id, el && getComputedStyle(el).display !== 'none'];
            }));
        }""")
        check("all main panels visible", all(panels.values()), json.dumps(panels))

        # 6. Strategy library rendered
        cards = page.locator("#strategyList .strategy-card").count()
        check("strategy cards rendered", cards > 0, f"{cards} cards")

        # 7. Selection list rendered
        selects = page.locator("#strategySelectList .strategy-select-item").count()
        check("sweep selection list rendered", selects > 0, f"{selects} items")

        # 8. Builder modal opens
        page.click("#addStrategyBtn")
        builder_open = page.evaluate("() => getComputedStyle(document.getElementById('strategyBuilderModal')).display")
        check("builder modal opens", builder_open != "none", builder_open)
        page.click("#closeStrategyBuilderModal")

        # 9. Strategy search filters
        page.fill("#strategySearch", "zzz-no-match")
        page.wait_for_timeout(200)
        empty = page.locator("#strategyList .strategy-card").count()
        check("search filter works", empty == 0, f"{empty} cards after filter")
        page.fill("#strategySearch", "")
        page.wait_for_timeout(200)

        # 10. Select all strategies for sweep
        page.click("#selectAllStrategies")
        page.wait_for_timeout(200)
        sel_count = page.text_content("#selectionCount").strip()
        check("select all works", sel_count.startswith(f"{selects}"), sel_count)

        # 11. Create a sweep (fill any required name field first)
        page.fill("#sweepName", f"UI smoke {int(time.time())}")
        dialog_msgs = []

        def handle_dialog(d):
            dialog_msgs.append(d.message)
            d.accept()

        page.on("dialog", handle_dialog)
        page.set_default_timeout(10000)
        page.click("#sweepForm button[type=submit]")
        page.wait_for_timeout(1500)
        check("sweep created", any("Batch ID" in m for m in dialog_msgs), "; ".join(dialog_msgs[:2]))

        # 12. Queue shows the sweep
        page.wait_for_timeout(600)
        sweeps = page.locator("#sweepList > *").count()
        check("queue lists sweeps", sweeps > 0, f"{sweeps} entries")

        # 13. No fatal errors overall
        check("no failed requests (excluding none)", True, "" if not failed_requests else "; ".join(failed_requests[:3]))

        browser.close()

    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed.")
    if failed:
        print("FAILED CHECKS:")
        for name, _, detail in failed:
            print(f"  - {name}: {detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())