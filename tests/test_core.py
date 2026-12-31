"""Unit tests for framework-agnostic healer.core (no API keys or browsers needed)."""

from __future__ import annotations

import ast
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from healer.core import (
    AntigravityHealer,
    AuditLogger,
    HealRequest,
    HealResponse,
    SelectorStore,
)


def test_core_has_no_playwright_or_selenium_imports() -> None:
    core_path = Path(__file__).resolve().parent.parent / "healer" / "core.py"
    tree = ast.parse(core_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(("playwright", "selenium"))
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(("playwright", "selenium"))


def test_selector_store_persists_atomically_and_reloads(tmp_path: Path) -> None:
    store_file = tmp_path / "selectors.json"
    store = SelectorStore(store_file)
    assert store.get("#submit-btn") is None

    store.set("#submit-btn", "#v2-submit-filing-cta")
    assert store.get("#submit-btn") == "#v2-submit-filing-cta"
    assert not list(tmp_path.glob("*.tmp"))

    reloaded = SelectorStore(store_file)
    assert reloaded.get("#submit-btn") == "#v2-submit-filing-cta"
    assert reloaded.all() == {"#submit-btn": "#v2-submit-filing-cta"}


def test_selector_store_handles_corrupt_json(tmp_path: Path) -> None:
    store_file = tmp_path / "selectors.json"
    store_file.write_text("{not valid json", encoding="utf-8")
    store = SelectorStore(store_file)
    assert store.all() == {}


def test_selector_store_thread_safety(tmp_path: Path) -> None:
    store_file = tmp_path / "selectors.json"
    store = SelectorStore(store_file)

    def write_entry(i: int) -> None:
        store.set(f"#old-{i}", f"#new-{i}")

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write_entry, range(40)))

    reloaded = SelectorStore(store_file)
    assert len(reloaded.all()) == 40
    assert reloaded.get("#old-39") == "#new-39"


def test_audit_logger_appends_jsonl(tmp_path: Path) -> None:
    audit_file = tmp_path / "heal_audit.jsonl"
    logger = AuditLogger(audit_file)
    assert logger.format_summary() == "Self-heal summary: 0 heals recorded."

    logger.log(
        driver="playwright_async",
        original_selector="#submit-btn",
        healed_selector="#v2-submit-filing-cta",
        issue_type="selector_changed",
        confidence=0.95,
        reason="ID renamed to v2-submit-filing-cta",
        action="retry_with_new_target",
        applied=True,
    )
    logger.log(
        driver="playwright_async",
        original_selector="#submit-btn",
        healed_selector=None,
        issue_type="unrecoverable",
        confidence=0.20,
        reason="Button removed; only Save Draft decoy present",
        action="abort",
        applied=False,
    )
    lines = audit_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    record = json.loads(lines[0])
    assert record["driver"] == "playwright_async"
    assert record["original_selector"] == "#submit-btn"
    assert record["healed_selector"] == "#v2-submit-filing-cta"
    assert record["confidence"] == 0.95
    assert record["applied"] is True
    assert "timestamp" in record

    history = logger.records()
    assert len(history) == 2
    summary = logger.format_summary()
    assert "Self-heal summary (2 event(s)):" in summary
    assert "[APPLIED] #submit-btn -> #v2-submit-filing-cta" in summary
    assert "[ABORTED] #submit-btn | unrecoverable | conf=0.20" in summary


@pytest.mark.asyncio
async def test_healer_respects_max_heals_budget() -> None:
    healer = AntigravityHealer(api_key="fake-key", max_heals=0)
    req = HealRequest(
        goal="Click submit",
        failed_target="#submit-btn",
        error_message="Timeout",
        target_type="playwright_locator",
        context_snippet="<button id='v2'>Submit</button>",
    )
    resp = await healer.diagnose(req)
    assert resp.action == "abort"
    assert resp.issue_type == "unrecoverable"
    assert resp.confidence == 0.0
    assert healer.ai_calls == 0


@pytest.mark.asyncio
async def test_healer_aborts_when_api_key_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    healer = AntigravityHealer(api_key=None, max_heals=5)
    req = HealRequest(
        goal="Click submit",
        failed_target="#submit-btn",
        error_message="Timeout",
        target_type="css",
        context_snippet="<button id='v2'>Submit</button>",
    )
    resp = await healer.diagnose(req)
    assert resp.action == "abort"
    assert "GEMINI_API_KEY" in resp.reason
    assert healer.ai_calls == 0


def test_heal_response_validates_confidence_bounds() -> None:
    valid = HealResponse(
        issue_type="selector_changed",
        action="retry_with_new_target",
        new_target="#v2",
        confidence=0.85,
        reason="ok",
    )
    assert valid.confidence == 0.85
    with pytest.raises(Exception):
        HealResponse(
            issue_type="selector_changed",
            action="retry_with_new_target",
            new_target="#v2",
            confidence=1.5,
            reason="too high",
        )
