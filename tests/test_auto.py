"""Unit tests for healer.auto proxies with mocked AI diagnosis."""

from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from healer import (
    enable_self_healing,
    format_heal_summary,
    get_heal_history,
    get_heal_stats,
)
from healer.auto import _run_sync, clean_dom
from healer.core import HealResponse, SelectorStore

# ---------------------------------------------------------------------------
# Fake driver helpers with matching __module__ prefixes
# ---------------------------------------------------------------------------


def _make_fake_async_page(failing: set[str], modal_open: bool = False):
    mod_name = "playwright.async_api._fake"
    state = {"clicked": [], "modal_open": modal_open}

    class FakeLocator:
        def __init__(self, selector: str) -> None:
            self.selector = selector

        @property
        def first(self) -> FakeLocator:
            return self

        async def click(self, **kwargs) -> None:
            if self.selector == '[data-testid="close-notice-btn"]':
                state["modal_open"] = False
                return
            if state["modal_open"]:
                raise RuntimeError("Element intercepted by modal")
            if self.selector in failing:
                raise RuntimeError(f"Locator {self.selector} not found")
            state["clicked"].append(self.selector)

    FakePage = type(
        "Page",
        (),
        {
            "__module__": mod_name,
            "locator": lambda self, selector, **kw: FakeLocator(selector),
            "content": AsyncMock(
                return_value="<html><body><button id='v2'>Go</button></body></html>"
            ),
            "screenshot": AsyncMock(return_value=b"\x89PNG"),
            "title": AsyncMock(return_value="Portal"),
        },
    )
    return FakePage(), state


def _make_fake_sync_page(failing: set[str]):
    mod_name = "playwright.sync_api._fake"
    state = {"clicked": []}

    class FakeLocator:
        def __init__(self, selector: str) -> None:
            self.selector = selector

        @property
        def first(self) -> FakeLocator:
            return self

        def click(self, **kwargs) -> None:
            if self.selector in failing:
                raise RuntimeError(f"Locator {self.selector} not found")
            state["clicked"].append(self.selector)

    FakePage = type(
        "Page",
        (),
        {
            "__module__": mod_name,
            "locator": lambda self, selector, **kw: FakeLocator(selector),
            "content": lambda self: "<html><body><button id='v2'>Go</button></body></html>",
            "screenshot": lambda self, **kw: b"\x89PNG",
        },
    )
    return FakePage(), state


def _install_fake_selenium_module(monkeypatch: pytest.MonkeyPatch):
    sel = types.ModuleType("selenium")
    common = types.ModuleType("selenium.common")
    exceptions = types.ModuleType("selenium.common.exceptions")
    webdriver = types.ModuleType("selenium.webdriver")
    wd_common = types.ModuleType("selenium.webdriver.common")
    by_mod = types.ModuleType("selenium.webdriver.common.by")

    class NoSuchElementException(Exception):
        pass

    class ElementClickInterceptedException(Exception):
        pass

    class StaleElementReferenceException(Exception):
        pass

    class By:
        ID = "id"
        CSS_SELECTOR = "css selector"
        XPATH = "xpath"

    exceptions.NoSuchElementException = NoSuchElementException
    exceptions.ElementClickInterceptedException = ElementClickInterceptedException
    exceptions.StaleElementReferenceException = StaleElementReferenceException
    by_mod.By = By

    monkeypatch.setitem(sys.modules, "selenium", sel)
    monkeypatch.setitem(sys.modules, "selenium.common", common)
    monkeypatch.setitem(sys.modules, "selenium.common.exceptions", exceptions)
    monkeypatch.setitem(sys.modules, "selenium.webdriver", webdriver)
    monkeypatch.setitem(sys.modules, "selenium.webdriver.common", wd_common)
    monkeypatch.setitem(sys.modules, "selenium.webdriver.common.by", by_mod)
    return exceptions, By


# ---------------------------------------------------------------------------
# Helper tests
# ---------------------------------------------------------------------------


def test_clean_dom_strips_noise_and_trims() -> None:
    html = (
        "<html><head><meta charset='utf-8'><link rel='stylesheet' href='a.css'>"
        "<style>.x{color:red}</style><script>alert(1)</script></head>"
        "<body><svg><path d='M0 0'/></svg><noscript>no js</noscript>"
        "<button id='ok'>Submit</button></body></html>"
    )
    cleaned = clean_dom(html)
    for forbidden in ("<script", "<style", "<svg", "<noscript", "<meta", "<link"):
        assert forbidden not in cleaned
    assert 'id="ok"' in cleaned

    assert len(clean_dom("<div>" + "a" * 500 + "</div>", max_chars=50)) == 50


def test_run_sync_without_and_with_running_loop() -> None:
    async def add(a: int, b: int) -> int:
        await asyncio.sleep(0)
        return a + b

    assert _run_sync(add(2, 3)) == 5

    async def call_inside_loop() -> int:
        return _run_sync(add(4, 6))

    assert asyncio.run(call_inside_loop()) == 10


def test_enable_self_healing_rejects_unknown_target() -> None:
    with pytest.raises(TypeError, match="Unsupported target type"):
        enable_self_healing(object())


def test_get_heal_stats_rejects_unwrapped_target() -> None:
    with pytest.raises(TypeError, match="not wrapped"):
        get_heal_stats(object())


# ---------------------------------------------------------------------------
# Async Playwright proxy tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_async_pw_happy_path_uses_zero_ai_calls(tmp_path: Path) -> None:
    raw, state = _make_fake_async_page(failing=set())
    page = enable_self_healing(
        raw,
        store_path=tmp_path / "selectors.json",
        audit_path=tmp_path / "audit.jsonl",
    )
    await page.locator("#submit-btn").click()
    assert state["clicked"] == ["#submit-btn"]
    assert get_heal_stats(page)["ai_calls"] == 0
    assert await page.title() == "Portal"  # transparent forwarding


@pytest.mark.asyncio
async def test_async_pw_heals_persists_and_reuses_selector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_path = tmp_path / "selectors.json"
    audit_path = tmp_path / "audit.jsonl"

    raw, state = _make_fake_async_page(failing={"#submit-btn"})
    page = enable_self_healing(raw, store_path=store_path, audit_path=audit_path)

    mock_diagnose = AsyncMock(
        return_value=HealResponse(
            issue_type="selector_changed",
            action="retry_with_new_target",
            new_target="#v2-submit",
            confidence=0.92,
            reason="Button ID updated",
        )
    )
    monkeypatch.setattr(page._healer, "diagnose", mock_diagnose)

    await page.locator("#submit-btn").click()
    assert state["clicked"] == ["#v2-submit"]
    assert SelectorStore(store_path).get("#submit-btn") == "#v2-submit"
    assert mock_diagnose.await_count == 1
    assert audit_path.exists()

    # Second run loads persisted selector and performs 0 AI calls.
    raw2, state2 = _make_fake_async_page(failing={"#submit-btn"})
    page2 = enable_self_healing(raw2, store_path=store_path, audit_path=audit_path)
    await page2.locator("#submit-btn").click()
    assert state2["clicked"] == ["#v2-submit"]
    assert get_heal_stats(page2)["ai_calls"] == 0


@pytest.mark.asyncio
async def test_async_pw_dismisses_blocking_modal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw, state = _make_fake_async_page(failing=set(), modal_open=True)
    page = enable_self_healing(
        raw,
        store_path=tmp_path / "selectors.json",
        audit_path=tmp_path / "audit.jsonl",
    )
    monkeypatch.setattr(
        page._healer,
        "diagnose",
        AsyncMock(
            return_value=HealResponse(
                issue_type="blocking_modal",
                action="dismiss_then_retry",
                dismiss_target='[data-testid="close-notice-btn"]',
                new_target=None,
                confidence=0.96,
                reason="Maintenance modal intercepts click",
            )
        ),
    )

    await page.locator("#submit-btn").click()
    assert state["modal_open"] is False
    assert state["clicked"] == ["#submit-btn"]


@pytest.mark.asyncio
async def test_async_pw_low_confidence_does_not_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_path = tmp_path / "selectors.json"
    raw, _ = _make_fake_async_page(failing={"#submit-btn"})
    page = enable_self_healing(
        raw,
        store_path=store_path,
        min_confidence=0.75,
        audit_path=tmp_path / "audit.jsonl",
    )
    monkeypatch.setattr(
        page._healer,
        "diagnose",
        AsyncMock(
            return_value=HealResponse(
                issue_type="selector_changed",
                action="retry_with_new_target",
                new_target="#maybe-btn",
                confidence=0.40,
                reason="Low confidence guess",
            )
        ),
    )
    with pytest.raises(RuntimeError, match="not found"):
        await page.locator("#submit-btn").click()
    assert not store_path.exists()
    history = get_heal_history(page)
    assert len(history) == 1
    assert history[0]["applied"] is False
    summary = format_heal_summary(page)
    assert "[ABORTED]" in summary
    assert "Low confidence guess" in summary


@pytest.mark.asyncio
async def test_async_pw_removed_feature_aborts_without_clicking_decoy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_path = tmp_path / "selectors.json"
    raw, state = _make_fake_async_page(failing={"#submit-btn"})
    page = enable_self_healing(
        raw,
        store_path=store_path,
        audit_path=tmp_path / "audit.jsonl",
    )
    monkeypatch.setattr(
        page._healer,
        "diagnose",
        AsyncMock(
            return_value=HealResponse(
                issue_type="unrecoverable",
                action="abort",
                new_target=None,
                confidence=0.25,
                reason="Submit button removed; nearby Save Draft is a different action",
            )
        ),
    )
    with pytest.raises(RuntimeError, match="not found"):
        await page.locator("#submit-btn").click()
    assert state["clicked"] == []
    assert not store_path.exists()
    summary = format_heal_summary(page)
    assert "[ABORTED]" in summary
    assert "unrecoverable" in summary


# ---------------------------------------------------------------------------
# Sync Playwright proxy tests
# ---------------------------------------------------------------------------


def test_sync_pw_heals_selector(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store_path = tmp_path / "selectors.json"
    raw, state = _make_fake_sync_page(failing={"#submit-btn"})
    page = enable_self_healing(
        raw, store_path=store_path, audit_path=tmp_path / "audit.jsonl"
    )
    monkeypatch.setattr(
        page._healer,
        "diagnose",
        AsyncMock(
            return_value=HealResponse(
                issue_type="selector_changed",
                action="retry_with_new_target",
                new_target="#v2-submit",
                confidence=0.91,
                reason="Renamed button ID",
            )
        ),
    )
    page.click("#submit-btn")
    assert state["clicked"] == ["#v2-submit"]
    assert SelectorStore(store_path).get("#submit-btn") == "#v2-submit"


# ---------------------------------------------------------------------------
# Selenium proxy tests
# ---------------------------------------------------------------------------


def test_selenium_heals_no_such_element_and_modal_intercept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exceptions, By = _install_fake_selenium_module(monkeypatch)
    state = {"modal_open": True, "clicked": []}

    class FakeElement:
        def __init__(self, value: str) -> None:
            self.value = value

        def click(self) -> None:
            if self.value == '[data-testid="close-notice-btn"]':
                state["modal_open"] = False
                return
            if state["modal_open"]:
                raise exceptions.ElementClickInterceptedException("modal blocking")
            state["clicked"].append(self.value)

    def fake_find(self, by: str, value: str):
        if value == "#submit-btn":
            raise exceptions.NoSuchElementException(value)
        return FakeElement(value)

    FakeDriver = type(
        "WebDriver",
        (),
        {
            "__module__": "selenium.webdriver.chrome.webdriver",
            "find_element": fake_find,
            "page_source": "<html><body></body></html>",
            "get_screenshot_as_png": lambda self: b"\x89PNG",
        },
    )

    store_path = tmp_path / "selectors.json"
    driver = enable_self_healing(
        FakeDriver(), store_path=store_path, audit_path=tmp_path / "audit.jsonl"
    )
    responses = [
        HealResponse(
            issue_type="selector_changed",
            action="retry_with_new_target",
            new_target="#v2-submit",
            confidence=0.95,
            reason="ID changed",
        ),
        HealResponse(
            issue_type="blocking_modal",
            action="dismiss_then_retry",
            dismiss_target='[data-testid="close-notice-btn"]',
            new_target=None,
            confidence=0.93,
            reason="Modal blocking click",
        ),
    ]
    monkeypatch.setattr(driver._healer, "diagnose", AsyncMock(side_effect=responses))

    btn = driver.find_element(By.CSS_SELECTOR, "#submit-btn")
    assert SelectorStore(store_path).get("#submit-btn") == "#v2-submit"

    btn.click()
    assert state["modal_open"] is False
    assert state["clicked"] == ["#v2-submit"]
