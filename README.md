# self-healer

Plug-and-play, deterministic-first AI self-healing for **Playwright (async & sync)** and **Selenium**, powered by **Google Antigravity**.

Wrap your existing `page` or `driver` with a single line:

```python
from healer import enable_self_healing

page = enable_self_healing(page)    # Playwright (async or sync)
driver = enable_self_healing(driver)  # Selenium WebDriver
```

## Features
- **Deterministic-first**: Zero AI calls on the happy path. AI is invoked only when a selector lookup or UI action raises an exception.
- **Framework-agnostic core**: `healer/core.py` has zero Playwright or Selenium imports.
- **Read-only security guardrail**: The Antigravity agent is locked down with `policies=[deny("*"), allow("finish")]` so it cannot execute shell commands or modify files.
- **Safety budget & confidence gate**: Configurable `max_heals` (default `10`) and `min_confidence` (default `0.75`).
- **Atomic selector persistence**: Verified `original -> healed` mappings are persisted atomically to `selectors.json` only after the healed retry succeeds.
- **Audit trail**: Appends structured JSONL records to `heal_audit.jsonl` for every heal attempt.
- **Blocking modal recovery**: Detects click interception/overlays and dismisses the modal before retrying the target action.

## Installation

Install only the automation backend you need:

```bash
pip install "self-healer[playwright]"
pip install "self-healer[selenium]"
pip install "self-healer[all]"
```

For local development:

```bash
pip install -e ".[all,dev]"
playwright install chromium
```

Set your API key:

```powershell
$env:GEMINI_API_KEY = "your-api-key"
```

```bash
export GEMINI_API_KEY="your-api-key"
```

## Usage

### Async Playwright
```python
from playwright.async_api import async_playwright
from healer import enable_self_healing, get_heal_stats

async with async_playwright() as p:
    browser = await p.chromium.launch()
    page = enable_self_healing(await browser.new_page())
    await page.goto("https://example.com")
    await page.locator("#submit-btn").click()
    print(get_heal_stats(page))
```

### Sync Playwright
```python
from playwright.sync_api import sync_playwright
from healer import enable_self_healing

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = enable_self_healing(browser.new_page())
    page.goto("https://example.com")
    page.locator("#submit-btn").click()
```

### Selenium
```python
from selenium import webdriver
from selenium.webdriver.common.by import By
from healer import enable_self_healing

driver = enable_self_healing(webdriver.Chrome())
driver.get("https://example.com")
driver.find_element(By.CSS_SELECTOR, "#submit-btn").click()
```

### Configuration
```python
enable_self_healing(
    target,
    store_path="selectors.json",
    min_confidence=0.75,
    max_heals=10,
    api_key=None,                    # Falls back to GEMINI_API_KEY env var
    audit_path="heal_audit.jsonl",
)
```

## Development & Testing

```bash
ruff check healer tests
pytest
```

## Demos (Test Project Run Guide)

From the repository root directory:

```powershell
# 1. Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install library dependencies and Playwright Chromium browser
pip install --upgrade pip
pip install -e ".[all]"
playwright install chromium

# 3. Set your Gemini API key
$env:GEMINI_API_KEY = "YOUR_GEMINI_API_KEY"

# 4. Run all three 4-scenario demo scripts
python demo/test_async_pw.py
python demo/test_sync_pw.py
python demo/test_selenium.py
```

## License

MIT — see [LICENSE](LICENSE).
