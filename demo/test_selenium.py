"""5-scenario demo for Selenium self-healing (including modal & decoy checks)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By

from healer import enable_self_healing, format_heal_summary, get_heal_stats

DEMO_DIR = Path(__file__).resolve().parent
PORTAL_URL = (DEMO_DIR / "mock_portal.html").as_uri()
STORE_PATH = DEMO_DIR / "selectors_selenium.json"
AUDIT_PATH = DEMO_DIR / "heal_audit_selenium.jsonl"
REMOVED_STORE_PATH = DEMO_DIR / "selectors_selenium_removed.json"


def create_driver() -> webdriver.Chrome:
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--window-size=1280,800")
    return webdriver.Chrome(options=options)


def run_scenario(label: str, query: str) -> int:
    raw_driver = create_driver()
    driver = enable_self_healing(
        raw_driver,
        store_path=STORE_PATH,
        min_confidence=0.75,
        max_heals=10,
        audit_path=AUDIT_PATH,
    )
    try:
        driver.get(f"{PORTAL_URL}{query}")
        btn = driver.find_element(By.CSS_SELECTOR, "#submit-btn")
        btn.click()

        status = driver.find_element(By.ID, "status").text
        assert "submitted successfully" in status.lower(), f"Unexpected status: {status!r}"

        ai_calls = get_heal_stats(driver)["ai_calls"]
        print(f"[{label}] PASS | status={status!r} | ai_calls={ai_calls}")
        if ai_calls:
            print(format_heal_summary(driver))
        return ai_calls
    finally:
        driver.quit()


def run_removed_scenario() -> None:
    if REMOVED_STORE_PATH.exists():
        REMOVED_STORE_PATH.unlink()
    raw_driver = create_driver()
    driver = enable_self_healing(
        raw_driver,
        store_path=REMOVED_STORE_PATH,
        min_confidence=0.75,
        max_heals=10,
        audit_path=AUDIT_PATH,
    )
    try:
        driver.get(f"{PORTAL_URL}?removed=1")
        aborted = False
        try:
            btn = driver.find_element(By.CSS_SELECTOR, "#submit-btn")
            btn.click()
        except Exception:
            aborted = True

        status_text = raw_driver.find_element(By.ID, "status").text.strip()
        assert "draft saved" not in status_text.lower(), (
            f"False-positive heal clicked decoy button! status={status_text!r}"
        )
        assert aborted, "Expected removed feature to abort rather than pass!"
        print("[5. Removed feature + decoy neighbor] PASS | aborted cleanly (decoy not clicked)")
        print(format_heal_summary(driver))
    finally:
        driver.quit()


def main() -> None:
    if STORE_PATH.exists():
        STORE_PATH.unlink()

    c1 = run_scenario("1. Normal portal", "")
    assert c1 == 0, f"Expected 0 AI calls on happy path, got {c1}"

    c2 = run_scenario("2. Broken selector (first run)", "?broken=1")
    assert c2 >= 1, f"Expected >=1 AI call to heal broken selector, got {c2}"

    c3 = run_scenario("3. Broken selector (cached run)", "?broken=1")
    assert c3 == 0, f"Expected 0 AI calls using persisted selector, got {c3}"

    c4 = run_scenario("4. Broken + blocking modal", "?broken=1&modal=1")
    assert c4 >= 1, f"Expected >=1 AI call to dismiss blocking modal, got {c4}"

    run_removed_scenario()

    print(f"\nAll 5 Selenium scenarios passed! Store: {STORE_PATH}")


if __name__ == "__main__":
    main()
