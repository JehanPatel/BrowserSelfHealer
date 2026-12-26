# Contributing to self-healer

Thank you for contributing to **self-healer**! Follow these guidelines to get started quickly and keep changes clean and consistent.

## Development Setup

```bash
git clone https://github.com/<YOUR_USER>/<YOUR_REPO>.git
cd self_healer

python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1

pip install --upgrade pip
pip install -e ".[all,dev]"
playwright install chromium
```

## Running Checks

Unit tests mock the AI engine and require **no API key or browser**:

```bash
ruff check healer tests
pytest -v
python -m build
```

To run the end-to-end demo scripts (requires `GEMINI_API_KEY`):

```bash
python demo/test_async_pw.py
python demo/test_sync_pw.py
python demo/test_selenium.py
```

## Architecture Rules
- **Strict separation**: Keep `healer/core.py` free of Playwright and Selenium imports (enforced by unit tests).
- **Deterministic-first**: Never invoke AI on the happy path.
- **Security guardrail**: Keep the Antigravity agent restricted to read-only diagnostics (`policies=[deny("*"), allow("finish")]`).
- **Atomic persistence**: Write selector mappings atomically and only after the healed retry succeeds.

## Pull Request Process
1. Fork the repository and create a branch from `main` (e.g., `feat/my-change` or `fix/issue-123`).
2. Add or update unit tests in `tests/` for any behavior change.
3. Ensure `ruff check healer tests` and `pytest -v` pass cleanly.
4. Keep commits focused and use clear messages (e.g., `feat:`, `fix:`, `docs:`, `test:`, `chore:`).
5. Open a pull request describing the change and how it was tested.

## Code of Conduct
All contributors are expected to follow our [Code of Conduct](CODE_OF_CONDUCT.md).
