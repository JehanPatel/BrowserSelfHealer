"""Transparent self-healing proxies for Async Playwright, Sync Playwright, and Selenium."""

from __future__ import annotations

import asyncio
import concurrent.futures
import time
from pathlib import Path
from typing import Any, Optional

from bs4 import BeautifulSoup

from .core import (
    MAX_DOM_CHARS,
    AntigravityHealer,
    AuditLogger,
    HealRequest,
    HealResponse,
    SelectorStore,
)

_STRIP_TAGS = ("script", "style", "svg", "noscript", "meta", "link")

_PW_LOCATOR_ACTIONS = frozenset(
    {
        "click",
        "dblclick",
        "fill",
        "type",
        "press",
        "check",
        "uncheck",
        "select_option",
        "hover",
        "text_content",
        "inner_text",
        "wait_for",
    }
)

_PW_PAGE_SHORTHANDS = frozenset({"click", "fill", "check", "select_option"})

_SELENIUM_ELEMENT_ACTIONS = frozenset({"click", "send_keys", "clear", "submit"})


def clean_dom(html: str, max_chars: int = MAX_DOM_CHARS) -> str:
    """Strip noisy non-structural tags from HTML and trim to `max_chars`."""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(_STRIP_TAGS):
        tag.decompose()
    cleaned = str(soup)
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    compact = "\n".join(lines)
    return compact[:max_chars]


def _run_sync(coro: Any) -> Any:
    """Safely execute an async coroutine from synchronous code.

    If an event loop is already running on the current thread (for example,
    inside Sync Playwright or Jupyter), executes the coroutine in a dedicated
    single-worker thread pool.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(asyncio.run, coro)
        return future.result()


def _detect_driver_type(target: Any) -> str:
    module = type(target).__module__
    if module.startswith("playwright.async_api"):
        return "playwright_async"
    if module.startswith("playwright.sync_api"):
        return "playwright_sync"
    if module.startswith("selenium"):
        return "selenium"
    raise TypeError(
        f"Unsupported target type {type(target).__name__!r} from module "
        f"{module!r}. Expected a Playwright async Page, Playwright sync Page, "
        "or Selenium WebDriver."
    )


def _should_apply(response: HealResponse, min_confidence: float) -> bool:
    return response.action != "abort" and response.confidence >= min_confidence


def _selenium_target_type(by: str) -> str:
    return "xpath" if str(by).lower() == "xpath" else "css"


def _selenium_by_for_healed(selector: str, original_by: str) -> str:
    """Pick the appropriate Selenium `By` strategy for an AI-generated selector."""
    from selenium.webdriver.common.by import By

    stripped = selector.strip()
    if stripped.startswith(("/", "(//", "./")):
        return By.XPATH
    if str(original_by).lower() == "xpath" and (
        "//" in stripped or stripped.startswith("@")
    ):
        return By.XPATH
    return By.CSS_SELECTOR


def _audit_response(
    audit_logger: AuditLogger,
    driver_name: str,
    original_selector: str,
    response: HealResponse,
    *,
    applied: bool,
) -> None:
    audit_logger.log(
        driver=driver_name,
        original_selector=original_selector,
        healed_selector=response.new_target,
        issue_type=response.issue_type,
        confidence=response.confidence,
        reason=response.reason,
        action=response.action,
        dismiss_target=response.dismiss_target,
        applied=applied,
    )


# ---------------------------------------------------------------------------
# Async Playwright proxies
# ---------------------------------------------------------------------------


class _AsyncHealingLocator:
    def __init__(
        self,
        page_proxy: _AsyncHealingPage,
        original_selector: str,
        active_selector: str,
        locator: Any,
        locator_kwargs: dict[str, Any],
    ) -> None:
        self._page_proxy = page_proxy
        self._original_selector = original_selector
        self._active_selector = active_selector
        self._locator = locator
        self._locator_kwargs = locator_kwargs

    def __getattr__(self, name: str) -> Any:
        if name in _PW_LOCATOR_ACTIONS:

            async def _wrapped(*args: Any, **kwargs: Any) -> Any:
                return await self._perform_action(name, args, kwargs)

            return _wrapped
        return getattr(self._locator, name)

    async def _perform_action(
        self, action_name: str, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> Any:
        # 1. Deterministic happy path (uses persisted selector if already loaded).
        try:
            method = getattr(self._locator, action_name)
            return await method(*args, **kwargs)
        except Exception as first_exc:
            # If we used a persisted selector and it broke (e.g. site reverted),
            # try the original selector once deterministically before calling AI.
            if self._active_selector != self._original_selector:
                try:
                    orig_loc = self._page_proxy._page.locator(
                        self._original_selector, **self._locator_kwargs
                    )
                    result = await getattr(orig_loc, action_name)(*args, **kwargs)
                    self._active_selector = self._original_selector
                    self._locator = orig_loc
                    return result
                except Exception:
                    pass

            return await self._heal_and_retry(
                action_name, args, kwargs, first_exc
            )

    async def _heal_and_retry(
        self,
        action_name: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        error: Exception,
    ) -> Any:
        response = await self._page_proxy._diagnose(
            goal=f"Perform `{action_name}` on element `{self._original_selector}`",
            failed_target=self._active_selector,
            error_message=str(error),
        )
        applied = _should_apply(response, self._page_proxy._min_confidence)
        _audit_response(
            self._page_proxy._audit_logger,
            "playwright_async",
            self._original_selector,
            response,
            applied=applied,
        )

        if not applied:
            raise error

        target_selector = response.new_target or self._active_selector

        if response.action == "dismiss_then_retry":
            if not response.dismiss_target:
                raise error
            dismiss_loc = self._page_proxy._page.locator(response.dismiss_target)
            await dismiss_loc.first.click()
            retry_loc = self._page_proxy._page.locator(
                target_selector, **self._locator_kwargs
            )
            result = await getattr(retry_loc, action_name)(*args, **kwargs)
            self._active_selector = target_selector
            self._locator = retry_loc
            if target_selector != self._original_selector:
                self._page_proxy._store.set(self._original_selector, target_selector)
            return result

        if response.action == "retry_with_new_target" and response.new_target:
            retry_loc = self._page_proxy._page.locator(
                response.new_target, **self._locator_kwargs
            )
            result = await getattr(retry_loc, action_name)(*args, **kwargs)
            self._active_selector = response.new_target
            self._locator = retry_loc
            self._page_proxy._store.set(self._original_selector, response.new_target)
            return result

        raise error


class _AsyncHealingPage:
    def __init__(
        self,
        page: Any,
        *,
        store: SelectorStore,
        healer: AntigravityHealer,
        audit_logger: AuditLogger,
        min_confidence: float,
    ) -> None:
        self._page = page
        self._store = store
        self._healer = healer
        self._audit_logger = audit_logger
        self._min_confidence = min_confidence

    def locator(self, selector: str, **kwargs: Any) -> _AsyncHealingLocator:
        persisted = self._store.get(selector)
        active = persisted or selector
        raw_locator = self._page.locator(active, **kwargs)
        return _AsyncHealingLocator(self, selector, active, raw_locator, kwargs)

    async def _shorthand(
        self, action_name: str, selector: str, *args: Any, **kwargs: Any
    ) -> Any:
        loc = self.locator(selector)
        return await getattr(loc, action_name)(*args, **kwargs)

    async def click(self, selector: str, *args: Any, **kwargs: Any) -> Any:
        return await self._shorthand("click", selector, *args, **kwargs)

    async def fill(self, selector: str, *args: Any, **kwargs: Any) -> Any:
        return await self._shorthand("fill", selector, *args, **kwargs)

    async def check(self, selector: str, *args: Any, **kwargs: Any) -> Any:
        return await self._shorthand("check", selector, *args, **kwargs)

    async def select_option(self, selector: str, *args: Any, **kwargs: Any) -> Any:
        return await self._shorthand("select_option", selector, *args, **kwargs)

    async def _diagnose(
        self, *, goal: str, failed_target: str, error_message: str
    ) -> HealResponse:
        html = ""
        screenshot: Optional[bytes] = None
        try:
            html = await self._page.content()
        except Exception:
            pass
        try:
            screenshot = await self._page.screenshot(type="png")
        except Exception:
            pass

        request = HealRequest(
            goal=goal,
            failed_target=failed_target,
            error_message=error_message,
            target_type="playwright_locator",
            context_snippet=clean_dom(html, self._healer.max_dom_chars),
            screenshot_bytes=screenshot,
        )
        return await self._healer.diagnose(request)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._page, name)


# ---------------------------------------------------------------------------
# Sync Playwright proxies
# ---------------------------------------------------------------------------


class _SyncHealingLocator:
    def __init__(
        self,
        page_proxy: _SyncHealingPage,
        original_selector: str,
        active_selector: str,
        locator: Any,
        locator_kwargs: dict[str, Any],
    ) -> None:
        self._page_proxy = page_proxy
        self._original_selector = original_selector
        self._active_selector = active_selector
        self._locator = locator
        self._locator_kwargs = locator_kwargs

    def __getattr__(self, name: str) -> Any:
        if name in _PW_LOCATOR_ACTIONS:

            def _wrapped(*args: Any, **kwargs: Any) -> Any:
                return self._perform_action(name, args, kwargs)

            return _wrapped
        return getattr(self._locator, name)

    def _perform_action(
        self, action_name: str, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> Any:
        try:
            method = getattr(self._locator, action_name)
            return method(*args, **kwargs)
        except Exception as first_exc:
            if self._active_selector != self._original_selector:
                try:
                    orig_loc = self._page_proxy._page.locator(
                        self._original_selector, **self._locator_kwargs
                    )
                    result = getattr(orig_loc, action_name)(*args, **kwargs)
                    self._active_selector = self._original_selector
                    self._locator = orig_loc
                    return result
                except Exception:
                    pass

            return self._heal_and_retry(action_name, args, kwargs, first_exc)

    def _heal_and_retry(
        self,
        action_name: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        error: Exception,
    ) -> Any:
        response = self._page_proxy._diagnose(
            goal=f"Perform `{action_name}` on element `{self._original_selector}`",
            failed_target=self._active_selector,
            error_message=str(error),
        )
        applied = _should_apply(response, self._page_proxy._min_confidence)
        _audit_response(
            self._page_proxy._audit_logger,
            "playwright_sync",
            self._original_selector,
            response,
            applied=applied,
        )

        if not applied:
            raise error

        target_selector = response.new_target or self._active_selector

        if response.action == "dismiss_then_retry":
            if not response.dismiss_target:
                raise error
            dismiss_loc = self._page_proxy._page.locator(response.dismiss_target)
            dismiss_loc.first.click()
            retry_loc = self._page_proxy._page.locator(
                target_selector, **self._locator_kwargs
            )
            result = getattr(retry_loc, action_name)(*args, **kwargs)
            self._active_selector = target_selector
            self._locator = retry_loc
            if target_selector != self._original_selector:
                self._page_proxy._store.set(self._original_selector, target_selector)
            return result

        if response.action == "retry_with_new_target" and response.new_target:
            retry_loc = self._page_proxy._page.locator(
                response.new_target, **self._locator_kwargs
            )
            result = getattr(retry_loc, action_name)(*args, **kwargs)
            self._active_selector = response.new_target
            self._locator = retry_loc
            self._page_proxy._store.set(self._original_selector, response.new_target)
            return result

        raise error


class _SyncHealingPage:
    def __init__(
        self,
        page: Any,
        *,
        store: SelectorStore,
        healer: AntigravityHealer,
        audit_logger: AuditLogger,
        min_confidence: float,
    ) -> None:
        self._page = page
        self._store = store
        self._healer = healer
        self._audit_logger = audit_logger
        self._min_confidence = min_confidence

    def locator(self, selector: str, **kwargs: Any) -> _SyncHealingLocator:
        persisted = self._store.get(selector)
        active = persisted or selector
        raw_locator = self._page.locator(active, **kwargs)
        return _SyncHealingLocator(self, selector, active, raw_locator, kwargs)

    def _shorthand(
        self, action_name: str, selector: str, *args: Any, **kwargs: Any
    ) -> Any:
        loc = self.locator(selector)
        return getattr(loc, action_name)(*args, **kwargs)

    def click(self, selector: str, *args: Any, **kwargs: Any) -> Any:
        return self._shorthand("click", selector, *args, **kwargs)

    def fill(self, selector: str, *args: Any, **kwargs: Any) -> Any:
        return self._shorthand("fill", selector, *args, **kwargs)

    def check(self, selector: str, *args: Any, **kwargs: Any) -> Any:
        return self._shorthand("check", selector, *args, **kwargs)

    def select_option(self, selector: str, *args: Any, **kwargs: Any) -> Any:
        return self._shorthand("select_option", selector, *args, **kwargs)

    def _diagnose(
        self, *, goal: str, failed_target: str, error_message: str
    ) -> HealResponse:
        html = ""
        screenshot: Optional[bytes] = None
        try:
            html = self._page.content()
        except Exception:
            pass
        try:
            screenshot = self._page.screenshot(type="png")
        except Exception:
            pass

        request = HealRequest(
            goal=goal,
            failed_target=failed_target,
            error_message=error_message,
            target_type="playwright_locator",
            context_snippet=clean_dom(html, self._healer.max_dom_chars),
            screenshot_bytes=screenshot,
        )
        return _run_sync(self._healer.diagnose(request))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._page, name)


# ---------------------------------------------------------------------------
# Selenium proxies
# ---------------------------------------------------------------------------


class _HealingWebElement:
    def __init__(
        self,
        driver_proxy: _HealingWebDriver,
        element: Any,
        original_by: str,
        original_value: str,
        active_by: str,
        active_value: str,
    ) -> None:
        self._driver_proxy = driver_proxy
        self._element = element
        self._original_by = original_by
        self._original_value = original_value
        self._active_by = active_by
        self._active_value = active_value

    def __getattr__(self, name: str) -> Any:
        if name in _SELENIUM_ELEMENT_ACTIONS:

            def _wrapped(*args: Any, **kwargs: Any) -> Any:
                return self._perform_action(name, args, kwargs)

            return _wrapped
        return getattr(self._element, name)

    def _perform_action(
        self, action_name: str, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> Any:
        from selenium.common.exceptions import (
            ElementClickInterceptedException,
            StaleElementReferenceException,
        )

        try:
            return getattr(self._element, action_name)(*args, **kwargs)
        except StaleElementReferenceException as stale_exc:
            # First try a quick deterministic re-find on the active locator.
            try:
                refound = self._driver_proxy._driver.find_element(
                    self._active_by, self._active_value
                )
                self._element = refound
                return getattr(self._element, action_name)(*args, **kwargs)
            except Exception:
                return self._heal_and_retry(action_name, args, kwargs, stale_exc)
        except ElementClickInterceptedException as intercept_exc:
            return self._heal_and_retry(action_name, args, kwargs, intercept_exc)

    def _heal_and_retry(
        self,
        action_name: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        error: Exception,
    ) -> Any:
        target_type = _selenium_target_type(self._active_by)
        response = self._driver_proxy._diagnose(
            goal=f"Perform `{action_name}` on element `{self._original_value}`",
            failed_target=self._active_value,
            error_message=str(error),
            target_type=target_type,
        )
        applied = _should_apply(response, self._driver_proxy._min_confidence)
        _audit_response(
            self._driver_proxy._audit_logger,
            "selenium",
            self._original_value,
            response,
            applied=applied,
        )

        if not applied:
            raise error

        target_value = response.new_target or self._active_value
        target_by = (
            _selenium_by_for_healed(response.new_target, self._original_by)
            if response.new_target
            else self._active_by
        )

        if response.action == "dismiss_then_retry":
            if not response.dismiss_target:
                raise error
            dismiss_by = _selenium_by_for_healed(
                response.dismiss_target, self._original_by
            )
            dismiss_el = self._driver_proxy._driver.find_element(
                dismiss_by, response.dismiss_target
            )
            dismiss_el.click()
            time.sleep(0.15)
            retry_el = self._driver_proxy._driver.find_element(
                target_by, target_value
            )
            result = getattr(retry_el, action_name)(*args, **kwargs)
            self._element = retry_el
            self._active_by = target_by
            self._active_value = target_value
            if target_value != self._original_value:
                self._driver_proxy._store.set(self._original_value, target_value)
            return result

        if response.action == "retry_with_new_target" and response.new_target:
            retry_el = self._driver_proxy._driver.find_element(
                target_by, response.new_target
            )
            result = getattr(retry_el, action_name)(*args, **kwargs)
            self._element = retry_el
            self._active_by = target_by
            self._active_value = response.new_target
            self._driver_proxy._store.set(self._original_value, response.new_target)
            return result

        raise error


class _HealingWebDriver:
    def __init__(
        self,
        driver: Any,
        *,
        store: SelectorStore,
        healer: AntigravityHealer,
        audit_logger: AuditLogger,
        min_confidence: float,
    ) -> None:
        self._driver = driver
        self._store = store
        self._healer = healer
        self._audit_logger = audit_logger
        self._min_confidence = min_confidence

    def find_element(self, by: str = "id", value: Optional[str] = None) -> _HealingWebElement:
        from selenium.common.exceptions import NoSuchElementException

        if value is None:
            raise ValueError("Selenium find_element requires a locator value.")

        persisted = self._store.get(value)
        if persisted:
            active_by = _selenium_by_for_healed(persisted, by)
            active_value = persisted
            try:
                el = self._driver.find_element(active_by, active_value)
                return _HealingWebElement(self, el, by, value, active_by, active_value)
            except NoSuchElementException:
                # Persisted selector no longer matches; fall back to original selector.
                pass

        try:
            el = self._driver.find_element(by, value)
            return _HealingWebElement(self, el, by, value, by, value)
        except NoSuchElementException as exc:
            target_type = _selenium_target_type(by)
            response = self._diagnose(
                goal=f"Locate element matching `{value}` (by={by})",
                failed_target=value,
                error_message=str(exc),
                target_type=target_type,
            )
            applied = _should_apply(response, self._min_confidence)
            _audit_response(
                self._audit_logger,
                "selenium",
                value,
                response,
                applied=applied,
            )

            if not applied:
                raise exc

            if response.action == "dismiss_then_retry" and response.dismiss_target:
                dismiss_by = _selenium_by_for_healed(response.dismiss_target, by)
                self._driver.find_element(
                    dismiss_by, response.dismiss_target
                ).click()
                time.sleep(0.15)
                retry_value = response.new_target or value
                retry_by = (
                    _selenium_by_for_healed(response.new_target, by)
                    if response.new_target
                    else by
                )
                el = self._driver.find_element(retry_by, retry_value)
                if retry_value != value:
                    self._store.set(value, retry_value)
                return _HealingWebElement(self, el, by, value, retry_by, retry_value)

            if response.action == "retry_with_new_target" and response.new_target:
                healed_by = _selenium_by_for_healed(response.new_target, by)
                el = self._driver.find_element(healed_by, response.new_target)
                self._store.set(value, response.new_target)
                return _HealingWebElement(
                    self, el, by, value, healed_by, response.new_target
                )

            raise exc

    def _diagnose(
        self,
        *,
        goal: str,
        failed_target: str,
        error_message: str,
        target_type: str,
    ) -> HealResponse:
        html = ""
        screenshot: Optional[bytes] = None
        try:
            html = self._driver.page_source
        except Exception:
            pass
        try:
            screenshot = self._driver.get_screenshot_as_png()
        except Exception:
            pass

        request = HealRequest(
            goal=goal,
            failed_target=failed_target,
            error_message=error_message,
            target_type=target_type,  # type: ignore[arg-type]
            context_snippet=clean_dom(html, self._healer.max_dom_chars),
            screenshot_bytes=screenshot,
        )
        return _run_sync(self._healer.diagnose(request))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._driver, name)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def get_heal_stats(target: Any) -> dict[str, int]:
    """Return healing counters for a wrapped Playwright page or Selenium driver."""
    healer = getattr(target, "_healer", None)
    if healer is None:
        raise TypeError("Target is not wrapped with enable_self_healing().")
    return {
        "ai_calls": healer.ai_calls,
        "heals_used": healer.heals_used,
        "max_heals": healer.max_heals,
    }


def get_heal_history(target: Any) -> list[dict[str, Any]]:
    """Return all heal events recorded during this wrapped session."""
    audit_logger = getattr(target, "_audit_logger", None)
    if audit_logger is None:
        raise TypeError("Target is not wrapped with enable_self_healing().")
    return audit_logger.records()


def format_heal_summary(target: Any) -> str:
    """Format a human-readable run summary of every heal event for this session."""
    audit_logger = getattr(target, "_audit_logger", None)
    if audit_logger is None:
        raise TypeError("Target is not wrapped with enable_self_healing().")
    return audit_logger.format_summary()


def enable_self_healing(
    target: Any,
    store_path: str | Path = "selectors.json",
    min_confidence: float = 0.75,
    max_heals: int = 10,
    api_key: Optional[str] = None,
    audit_path: str | Path = "heal_audit.jsonl",
) -> Any:
    """Wrap a Playwright Page (async or sync) or Selenium WebDriver with AI self-healing.

    Parameters
    ----------
    target:
        A `playwright.async_api.Page`, `playwright.sync_api.Page`, or
        `selenium.webdriver.*` instance.
    store_path:
        Path to the JSON file storing verified `original -> healed` selector mappings.
    min_confidence:
        Minimum confidence (0.0-1.0) required before applying an AI-suggested heal.
    max_heals:
        Maximum number of AI heal invocations permitted for this wrapped session.
    api_key:
        Optional Gemini API key. Defaults to the `GEMINI_API_KEY` environment variable.
    audit_path:
        Path to the JSONL audit log where every heal attempt is appended.
    """
    driver_type = _detect_driver_type(target)
    store = SelectorStore(store_path)
    healer = AntigravityHealer(
        api_key=api_key,
        max_heals=max_heals,
        min_confidence=min_confidence,
    )
    audit_logger = AuditLogger(audit_path)

    if driver_type == "playwright_async":
        return _AsyncHealingPage(
            target,
            store=store,
            healer=healer,
            audit_logger=audit_logger,
            min_confidence=min_confidence,
        )
    if driver_type == "playwright_sync":
        return _SyncHealingPage(
            target,
            store=store,
            healer=healer,
            audit_logger=audit_logger,
            min_confidence=min_confidence,
        )
    return _HealingWebDriver(
        target,
        store=store,
        healer=healer,
        audit_logger=audit_logger,
        min_confidence=min_confidence,
    )
