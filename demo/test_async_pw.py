"""5-scenario demo for Async Playwright self-healing."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.async_api import async_playwright

from healer import enable_self_healing, format_heal_summary, get_heal_stats

DEMO_DIR = Path(__file__).resolve().parent
PORTAL_URL = (DEMO_DIR / "mock_portal.html").as_uri()
STORE_PATH = DEMO_DIR / "selectors_async_pw.json"
AUDIT_PATH = DEMO_DIR / "heal_audit_async_pw.jsonl"
REMOVED_STORE_PATH = DEMO_DIR / "selectors_async_pw_removed.json"


async def run_scenario(browser, label: str, query: str) -> int:
    context = await browser.new_context()
    raw_page = await context.new_page()
    page = enable_self_healing(
        raw_page,
        store_path=STORE_PATH,
        min_confidence=0.75,
        max_heals=10,
        audit_path=AUDIT_PATH,
    )

    url = f"{PORTAL_URL}{query}"
    await page.goto(url)
    await page.locator("#submit-btn").click(timeout=4000)

    status = await page.locator("#status").inner_text(timeout=3000)
    assert "submitted successfully" in status.lower(), f"Unexpected status: {status!r}"

    ai_calls = get_heal_stats(page)["ai_calls"]
    print(f"[{label}] PASS | status={status!r} | ai_calls={ai_calls}")
    if ai_calls:
        print(format_heal_summary(page))
    await context.close()
    return ai_calls


async def run_removed_scenario(browser) -> None:
    if REMOVED_STORE_PATH.exists():
        REMOVED_STORE_PATH.unlink()
    context = await browser.new_context()
    raw_page = await context.new_page()
    page = enable_self_healing(
        raw_page,
        store_path=REMOVED_STORE_PATH,
        min_confidence=0.75,
        max_heals=10,
        audit_path=AUDIT_PATH,
    )
    await page.goto(f"{PORTAL_URL}?removed=1")
    aborted = False
    try:
        await page.locator("#submit-btn").click(timeout=4000)
    except Exception:
        aborted = True

    status_text = (await page.locator("#status").text_content() or "").strip()
    assert "draft saved" not in status_text.lower(), (
        f"False-positive heal clicked decoy button! status={status_text!r}"
    )
    assert aborted, "Expected removed feature to abort rather than pass!"
    print("[5. Removed feature + decoy neighbor] PASS | aborted cleanly (decoy not clicked)")
    print(format_heal_summary(page))
    await context.close()


async def main() -> None:
    if STORE_PATH.exists():
        STORE_PATH.unlink()

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            c1 = await run_scenario(browser, "1. Normal portal", "")
            assert c1 == 0, f"Expected 0 AI calls on happy path, got {c1}"

            c2 = await run_scenario(browser, "2. Broken selector (first run)", "?broken=1")
            assert c2 >= 1, f"Expected >=1 AI call to heal broken selector, got {c2}"

            c3 = await run_scenario(browser, "3. Broken selector (cached run)", "?broken=1")
            assert c3 == 0, f"Expected 0 AI calls using persisted selector, got {c3}"

            c4 = await run_scenario(browser, "4. Broken + blocking modal", "?broken=1&modal=1")
            assert c4 >= 1, f"Expected >=1 AI call to dismiss blocking modal, got {c4}"

            await run_removed_scenario(browser)
        finally:
            await browser.close()

    print(f"\nAll 5 Async Playwright scenarios passed! Store: {STORE_PATH}")


if __name__ == "__main__":
    asyncio.run(main())
