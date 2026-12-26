# Security Policy

## Supported Versions

| Version | Supported |
| ------- | --------- |
| `0.1.x` | Yes       |

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues.

Instead, report them privately using **GitHub Security Advisories** (**Security** tab → **Report a vulnerability**).

Please include:
- A clear description of the vulnerability and its potential impact.
- Steps to reproduce (minimal code snippet if possible).
- Affected version (`self-healer`, Python, Playwright/Selenium versions).

## Security Design Notes
- Never commit `.env` files, `GEMINI_API_KEY`, or production screenshots/DOM dumps containing credentials or PII.
- The built-in Antigravity diagnostician runs strictly read-only with `policies=[deny("*"), allow("finish")]` so it cannot execute shell commands or modify local files.
- Audit logs (`heal_audit.jsonl`) and selector stores (`selectors.json`) may contain page selectors; review them before sharing publicly.
