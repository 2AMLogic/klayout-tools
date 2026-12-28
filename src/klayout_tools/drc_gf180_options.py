"""Effective settings echoed by the GF180 native DRC runset's Options.log_to."""

from __future__ import annotations

import re

from .pdk_native_drc import gf180_main_path

# The GF180 logger prefixes messages with a timestamp and memory usage.
_LOG_PREFIX = r"^(?:[^\n]*?Memory Usage \([^\n()]*\)[ \t]*:[ \t]*)?"
_OPTION_LABELS = {
    "workers": "Number of parallel workers",
    "threads": "Number of threads for DRC functions",
    "run_mode": "Run mode",
    "mim_option": "MIM Option selected",
    "metal_level": "metal_level selected",
    "metal_top": "metal_top selected",
}


def gf180_effective_options(deck_file: str, stdout: str | None) -> dict[str, int | str]:
    """Read the startup echo from the full verdict log, before tail truncation."""
    options: dict[str, int | str] = {}
    if not stdout or gf180_main_path(deck_file) is None:
        return options
    for key, label in _OPTION_LABELS.items():
        match = re.search(
            rf"{_LOG_PREFIX}{label}:[ \t]*(\S+)[ \t]*$", stdout, re.MULTILINE
        )
        if match:
            value = match[1]
            if key in ("workers", "threads"):
                try:
                    options[key] = int(value)
                except ValueError:
                    continue  # No resolved count in this echo.
            else:
                options[key] = value
    return options
