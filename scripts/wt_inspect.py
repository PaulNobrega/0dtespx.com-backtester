"""Browser inspection of the WhisperTrades bot configuration UI.

Logs in with the stored credentials, opens a bot's overview page, then walks
the configuration tabs/sections (clicking dynamic dropdowns) and captures
screenshots + text dumps so the option organisation can be mirrored in our
strategy builder.

Usage:
    .venv\\Scripts\\python scripts/wt_inspect.py [bot_url]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BOT_URL = sys.argv[1] if len(sys.argv) > 1 else "https://whispertrades.com/bots/O9RMD3EHNO/overview"
OUT = Path("results/wt_ui")
CREDS = json.loads(Path("results/wt_ui/_creds.json").read_text())


def shot(page, name: str) -> None:
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
    print(f"[SHOT] {name}.png")


def dump_text(page, name: str) -> None:
    text = page.evaluate("() => document.body.innerText")
    (OUT / f"{name}.txt").write_text(text, encoding="utf-8")
    print(f"[TEXT] {name}.txt ({len(text)} chars)")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1600, "height": 1200})
        page = ctx.new_page()

        # ---- login -----------------------------------------------------------
        page.goto("https://whispertrades.com/", wait_until="networkidle", timeout=60000)
        shot(page, "00_home")
        dump_text(page, "00_home")

        # Try to find a sign-in path.
        for sel in [
            "a:has-text('Sign In')", "a:has-text('Login')", "a:has-text('Log in')",
            "a:has-text('Sign in')", "button:has-text('Sign In')",
        ]:
            try:
                page.click(sel, timeout=2000)
                break
            except Exception:
                continue
        page.wait_for_timeout(1500)
        shot(page, "01_login_page")
        dump_text(page, "01_login_page")

        # Fill credentials if a form appeared.
        email_input = page.locator("input[type='email'], input[name='email'], input#email").first
        pw_input = page.locator("input[type='password']").first
        if email_input.count() and pw_input.count():
            email_input.fill(CREDS.get("email", ""))
            pw_input.fill(CREDS.get("password", ""))
            page.keyboard.press("Enter")
            page.wait_for_timeout(3000)
            shot(page, "02_after_login")

        # ---- bot overview ----------------------------------------------------
        page.goto(BOT_URL, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2500)
        shot(page, "03_bot_overview")
        dump_text(page, "03_bot_overview")

        base = BOT_URL.rsplit("/", 1)[0]

        def capture(name: str) -> None:
            shot(page, name)
            dump_text(page, name)

        def open_section_and_options(tab: str, sec_names: list[str], prefix: str) -> None:
            """Open each section's Edit form on `tab` and capture its fields.

            The page is Alpine-driven: cards collapse and their Edit buttons
            are not reliably clickable via CSS locators. We find the smallest
            element that contains ONLY the section heading, then walk up to the
            card ancestor and click its Edit control with a JS click (which
            ignores visibility/animation quirks).
            """
            page.goto(f"{base}/{tab}", wait_until="networkidle", timeout=60000)
            page.wait_for_timeout(1500)

            def edit_js(sec: str) -> bool:
                return page.evaluate(
                    """(sec) => {
                        const norm = s => (s || '').replace(/\\s+/g, ' ').trim();
                        // Smallest element whose text is exactly the section name.
                        let head = null;
                        for (const el of document.querySelectorAll('*')) {
                            if (el.children.length === 0 && norm(el.textContent) === sec) { head = el; break; }
                        }
                        if (!head) return false;
                        // Walk up to the card that owns an Edit control.
                        let node = head;
                        for (let i = 0; i < 10 && node; i++) {
                            const btns = Array.from(node.querySelectorAll('button, a'));
                            const edit = btns.find(b => /edit/i.test(norm(b.textContent)));
                            if (edit) {
                                edit.scrollIntoView({block: 'center'});
                                edit.click();
                                return true;
                            }
                            node = node.parentElement;
                        }
                        return false;
                    }""",
                    sec,
                )

            def close_form() -> None:
                for label in ("Cancel", "Back", "Close"):
                    clicked = page.evaluate(
                        """(label) => {
                            const norm = s => (s || '').replace(/\\s+/g, ' ').trim();
                            for (const b of document.querySelectorAll('button, a')) {
                                if (norm(b.textContent).toLowerCase() === label.toLowerCase()) { b.click(); return true; }
                            }
                            return false;
                        }""",
                        label,
                    )
                    if clicked:
                        break
                page.wait_for_timeout(500)

            for sec in reversed(sec_names):
                try:
                    found = edit_js(sec)
                    if not found:
                        print(f"[SKIP] {tab}/{sec}: no Edit control found")
                        continue
                    page.wait_for_timeout(1200)
                    capture(f"{prefix}_{sec.lower().replace(' ', '_')}")
                    # Collect visible option texts (selects / custom dropdowns).
                    opts = page.locator("select option, [role=option]")
                    texts = []
                    for idx in range(min(opts.count(), 40)):
                        try:
                            t = (opts.nth(idx).inner_text() or "").strip()
                            if t and t not in texts:
                                texts.append(t)
                        except Exception:
                            continue
                    if texts:
                        print(f"[OPTIONS] {tab}/{sec}: {texts}")
                    close_form()
                except Exception as exc:  # noqa: BLE001
                    print(f"[SKIP] {tab}/{sec}: {exc}")

        open_section_and_options(
            "entry",
            ["Allocation", "Expiration", "Strike Selection", "Entry Filters", "Miscellaneous"],
            "14_entry",
        )
        open_section_and_options("exit", ["Profit", "Monitored Stops", "Trailing Stops", "Misc"], "15_exit")

        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())