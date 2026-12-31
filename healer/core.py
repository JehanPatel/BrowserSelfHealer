"""Framework-agnostic self-healing core powered by Google Antigravity.

This module intentionally contains zero Playwright or Selenium imports.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

MAX_DOM_CHARS = 12_000

SYSTEM_PROMPT = """You are a read-only web UI self-healing diagnostician.
Given a screenshot of the current page, a cleaned and trimmed DOM snippet, the
automation goal, the failed selector/target, the target syntax type, and the
raised error message, diagnose why the lookup or UI action failed and return a
structured HealResponse.

Rules:
1. Prefer stable, resilient selectors in this order:
   - `data-testid` attributes (e.g. `[data-testid="submit-btn"]`)
   - unique `id` attributes (e.g. `#v2-submit-filing-cta`)
   - `aria-label` attributes (e.g. `[aria-label="Submit GST Return"]`)
   - unique visible text (only when `target_type` supports it)
   Avoid brittle `nth-child`, deep structural chains, or dynamic hashed classes.
2. Match `target_type`:
   - `playwright_locator`: valid Playwright selector string (CSS, `text=...`, or `:has-text(...)`).
   - `css`: valid standard CSS selector ONLY (no Playwright pseudo-selectors like `:has-text`).
   - `xpath`: valid XPath expression.
3. Diagnose the root cause:
   - If a modal, dialog, banner, or overlay blocks interaction with the target element,
     set `issue_type="blocking_modal"`, `action="dismiss_then_retry"`, and set
     `dismiss_target` to the selector for the modal's close/dismiss button.
     If the underlying target element's selector ALSO changed compared to `failed_target`,
     set `new_target` to the updated selector for the underlying element; otherwise
     leave `new_target` null or equal to `failed_target`.
   - If the element simply moved or its attributes/ID changed, set
     `issue_type="selector_changed"`, `action="retry_with_new_target"`, and set
     `new_target` to the replacement selector.
   - If the page is clearly still loading or empty, set `issue_type="page_not_loaded"`
     and `action="abort"`.
   - If the element appears to have been **removed** (do NOT pick a neighboring
     or decoy button with a different action/intent, e.g. "Save Draft" or "Cancel"
     when the goal is "Submit"), set `issue_type="unrecoverable"`, `action="abort"`,
     and low confidence (< 0.5).
   - Otherwise, set `issue_type="unrecoverable"` and `action="abort"`.
4. Be honest about `confidence` (0.0 to 1.0). Only assign >= 0.75 when you can
   clearly verify the selector exists in the DOM snippet and matches the user's goal.
5. Keep `reason` concise and specific.
"""


class HealRequest(BaseModel):
    """Input payload sent to the AI diagnostician when a UI step fails."""

    goal: str
    failed_target: str
    error_message: str
    target_type: Literal["playwright_locator", "css", "xpath"]
    context_snippet: str
    screenshot_bytes: Optional[bytes] = None


class HealResponse(BaseModel):
    """Structured diagnosis returned by the AI diagnostician."""

    issue_type: Literal[
        "selector_changed",
        "blocking_modal",
        "page_not_loaded",
        "unrecoverable",
    ]
    action: Literal[
        "retry_with_new_target",
        "dismiss_then_retry",
        "abort",
    ]
    new_target: Optional[str] = None
    dismiss_target: Optional[str] = None
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str


class SelectorStore:
    """Persists verified `original_selector -> healed_selector` mappings to JSON."""

    def __init__(self, path: str | Path = "selectors.json") -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._data: dict[str, str] = self._load()

    def _load(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        try:
            content = self.path.read_text(encoding="utf-8").strip()
            if not content:
                return {}
            parsed = json.loads(content)
            if isinstance(parsed, dict):
                return {str(k): str(v) for k, v in parsed.items()}
        except (OSError, json.JSONDecodeError):
            pass
        return {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._data, indent=2, sort_keys=True) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent),
            prefix=f".{self.path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def get(self, original_selector: str) -> Optional[str]:
        with self._lock:
            return self._data.get(original_selector)

    def set(self, original_selector: str, healed_selector: str) -> None:
        with self._lock:
            self._data[original_selector] = healed_selector
            self._save()

    def all(self) -> dict[str, str]:
        with self._lock:
            return dict(self._data)


class AuditLogger:
    """Appends structured JSONL audit records for every healing invocation."""

    def __init__(self, path: str | Path = "heal_audit.jsonl") -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []

    def log(
        self,
        *,
        driver: str,
        original_selector: str,
        healed_selector: Optional[str],
        issue_type: str,
        confidence: float,
        reason: str,
        action: Optional[str] = None,
        dismiss_target: Optional[str] = None,
        applied: Optional[bool] = None,
    ) -> None:
        record: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "driver": driver,
            "original_selector": original_selector,
            "healed_selector": healed_selector,
            "issue_type": issue_type,
            "action": action,
            "dismiss_target": dismiss_target,
            "confidence": confidence,
            "reason": reason,
            "applied": applied,
        }
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self._lock:
            self._records.append(record)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()

    def records(self) -> list[dict[str, Any]]:
        """Return a copy of all heal events recorded during this session."""
        with self._lock:
            return [dict(r) for r in self._records]

    def format_summary(self) -> str:
        """Format every recorded heal event for human-readable run summaries."""
        events = self.records()
        if not events:
            return "Self-heal summary: 0 heals recorded."

        lines = [f"Self-heal summary ({len(events)} event(s)):"]
        for idx, ev in enumerate(events, start=1):
            applied = ev.get("applied")
            if applied is True:
                badge = "APPLIED"
            elif applied is False:
                badge = "ABORTED"
            else:
                badge = "RECORDED"

            orig = ev.get("original_selector", "")
            healed = ev.get("healed_selector")
            dismiss = ev.get("dismiss_target")
            target_desc = orig
            if healed and healed != orig:
                target_desc = f"{orig} -> {healed}"
            if dismiss:
                target_desc = f"{target_desc} (dismiss {dismiss})"

            conf = float(ev.get("confidence", 0.0))
            issue = ev.get("issue_type", "unknown")
            reason = ev.get("reason", "")
            lines.append(
                f"  {idx}. [{badge}] {target_desc} | {issue} | conf={conf:.2f} | {reason}"
            )
        return "\n".join(lines)


class AntigravityHealer:
    """Read-only AI self-healing diagnostician built on `google-antigravity`."""

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        max_heals: int = 10,
        min_confidence: float = 0.75,
        max_dom_chars: int = MAX_DOM_CHARS,
    ) -> None:
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY")
        self.max_heals = max_heals
        self.min_confidence = min_confidence
        self.max_dom_chars = max_dom_chars
        self.heals_used = 0
        self.ai_calls = 0

    def reset_budget(self) -> None:
        self.heals_used = 0
        self.ai_calls = 0

    async def diagnose(self, request: HealRequest) -> HealResponse:
        """Analyze a failed UI step and return a structured `HealResponse`."""
        if self.heals_used >= self.max_heals:
            return HealResponse(
                issue_type="unrecoverable",
                action="abort",
                confidence=0.0,
                reason=f"Self-healing budget exhausted ({self.max_heals} max heals).",
            )

        if self.api_key and not os.environ.get("GEMINI_API_KEY"):
            os.environ["GEMINI_API_KEY"] = self.api_key

        if not os.environ.get("GEMINI_API_KEY"):
            return HealResponse(
                issue_type="unrecoverable",
                action="abort",
                confidence=0.0,
                reason="GEMINI_API_KEY is not set in the environment.",
            )

        # Import SDK lazily so deterministic-only runs incur zero import overhead.
        from google.antigravity import Agent, LocalAgentConfig, from_bytes
        from google.antigravity.hooks.policy import allow, deny

        trimmed_dom = (request.context_snippet or "")[: self.max_dom_chars]
        prompt_text = (
            f"Goal: {request.goal}\n"
            f"Failed target: {request.failed_target}\n"
            f"Target type: {request.target_type}\n"
            f"Error message: {request.error_message}\n\n"
            f"Cleaned DOM snippet (max {self.max_dom_chars} chars):\n"
            f"```html\n{trimmed_dom}\n```\n\n"
            "Inspect the screenshot (if attached) and DOM snippet, then return a "
            "HealResponse via the finish tool."
        )

        message_parts: list[object] = [prompt_text]
        if request.screenshot_bytes:
            message_parts.append(from_bytes(request.screenshot_bytes, "image/png"))

        config = LocalAgentConfig(
            system_instructions=SYSTEM_PROMPT,
            response_schema=HealResponse,
            policies=[deny("*"), allow("finish")],
        )

        self.heals_used += 1
        self.ai_calls += 1

        async with Agent(config) as agent:
            response = await agent.chat(message_parts)
            return await self._parse_response(response)

    @staticmethod
    async def _parse_response(response: object) -> HealResponse:
        if hasattr(response, "structured_output"):
            structured = await response.structured_output()
            if isinstance(structured, HealResponse):
                return structured
            if isinstance(structured, dict):
                return HealResponse.model_validate(structured)

        raw_text = await response.text()
        if not raw_text:
            raise ValueError("Antigravity agent returned an empty response.")
        return HealResponse.model_validate_json(raw_text)
