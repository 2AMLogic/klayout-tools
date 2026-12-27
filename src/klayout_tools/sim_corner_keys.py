"""Corner key validation and dry-run warnings for unknown top-level keys."""

from __future__ import annotations

from collections.abc import Collection
from difflib import get_close_matches
from typing import Any

from .sim_errors import SimError

#: Keys accepted in the ``corners`` object across both forms of a sweep.
KNOWN_CORNER_KEYS = frozenset(
    {
        "options",
        "params",
        "process",
        "supply_v",
        "supply_waveforms",
        "temperature_c",
        "temperature_param",
        "units",
        "variants",
    }
)


def _unknown_corner_key_message(key: str) -> str:
    message = f"unknown key {key!r} under corners"
    if key == "exclude":
        return f"{message} ('exclude' belongs at the top level of the request)"
    matches = get_close_matches(key, KNOWN_CORNER_KEYS, n=1)
    if matches:
        return f"{message} (did you mean {matches[0]!r}?)"
    return message


def validate_corner_keys(corners: dict[str, Any]) -> None:
    """Refuse misspelled axes before they can silently select default points."""
    unknown = sorted(corners.keys() - KNOWN_CORNER_KEYS, key=str)
    if unknown:
        errors = ", ".join(_unknown_corner_key_message(str(key)) for key in unknown)
        supported = ", ".join(sorted(KNOWN_CORNER_KEYS))
        raise SimError(f"{errors}. Supported keys under corners are {supported}.")


def unknown_key_warnings(
    request: dict[str, Any], known_request_keys: Collection[str]
) -> list[str]:
    """Warnings for unknown top-level request keys."""
    return [
        f"unknown top-level request key '{key}' (ignored by klt sim)"
        for key in sorted(set(request) - set(known_request_keys))
    ]
