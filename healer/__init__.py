"""Plug-and-play AI self-healing for Playwright and Selenium."""

from .auto import (
    enable_self_healing,
    format_heal_summary,
    get_heal_history,
    get_heal_stats,
)

__all__ = [
    "enable_self_healing",
    "format_heal_summary",
    "get_heal_history",
    "get_heal_stats",
]
