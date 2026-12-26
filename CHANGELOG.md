# Changelog

All notable changes to **self-healer** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-26

### Added
- `enable_self_healing()` transparent proxy for Async Playwright, Sync Playwright, and Selenium WebDriver.
- `get_heal_stats()` helper for inspecting AI call and heal budget counters.
- Framework-agnostic `healer/core.py` with `HealRequest`, `HealResponse`, `SelectorStore`, `AuditLogger`, and `AntigravityHealer`.
- Read-only Antigravity policy guardrail (`deny("*")`, `allow("finish")`).
- Thread-safe atomic writes for `SelectorStore` (`selectors.json`) and locked appends for `AuditLogger` (`heal_audit.jsonl`).
- Blocking modal dismissal and recovery (`dismiss_then_retry`) plus configurable `max_heals` and `min_confidence`.
- Optional dependency extras (`[playwright]`, `[selenium]`, `[all]`, `[dev]`) and PEP 561 `py.typed` marker.
- Mocked `pytest` test suite and GitHub Actions CI workflow (Python 3.10–3.12).
- 4-scenario demo scripts for Async Playwright, Sync Playwright, and Selenium with `mock_portal.html`.
