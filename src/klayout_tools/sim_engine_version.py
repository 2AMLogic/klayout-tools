"""The ``engine_version`` request pin: its value forms, and how a reported
engine version is compared with it (issues #3041, #11215).

The request's ``engine_version`` string takes one of two forms:

- ``"MAJOR"`` / ``"MAJOR.MINOR"`` is an *exact* pin: the reported version's
  leading components must equal the pinned ones (``"44"`` accepts ``44.2``).
  It parses to a plain ``tuple[int, ...]``.
- ``">=MAJOR"`` / ``">=MAJOR.MINOR"`` is a *minimum*: that version or a newer
  one. It parses to :class:`MinimumVersion`. Components are compared as
  numbers, the shorter side padded with zeros, so the bare ``47`` ngspice
  usually reports satisfies ``>=47`` and ``>=47.0`` but not ``>=47.1``.

Under either form a missing or unreadable version satisfies nothing, so every
caller fails closed. *When* the pin is checked is
:mod:`klayout_tools.sim_pin_settle`'s concern, not this module's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .sim_errors import SimError

#: ``SimError.code`` for a request whose ``engine_version`` pin the resolved
#: engine does not satisfy (issue #3041): the *tool* is unavailable at the
#: pinned build. Distinct from ``sim.UNSUPPORTED_ANALYSIS_CODE``.
ENGINE_VERSION_UNMET_CODE = "engine_version_unmet"

#: A pinned off-host run returned neither an engine version nor a pin refusal.
ENGINE_VERSION_UNREPORTED_CODE = "engine_version_unreported"


@dataclass(frozen=True)
class MinimumVersion:
    """A ``">=..."`` pin (issue #11215); ``components`` is the floor."""

    components: tuple[int, ...]


#: A parsed pin: an exact version's leading components, or a floor.
EngineVersionPin = tuple[int, ...] | MinimumVersion


def format_pin(pin: EngineVersionPin) -> str:
    """The pin as a message shows it: ``47``, or ``>=47.1`` for a floor."""
    if isinstance(pin, MinimumVersion):
        return f">={format_pin(pin.components)}"
    return ".".join(str(part) for part in pin)


def version_components(text: str) -> tuple[int, ...] | None:
    """Read leading dotted integers, including from versions with a suffix."""
    match = re.match(r"\s*(\d+(?:\.\d+)*)", text)
    return tuple(int(part) for part in match.group(1).split(".")) if match else None


def version_satisfies_pin(pin: EngineVersionPin, found: object) -> bool | None:
    """Compare ``found`` with the pin, returning None for an unreadable version.

    ``found`` can come straight from a collected report or a manifest, so any
    value that is not a string is unreadable too."""
    parsed = version_components(found) if isinstance(found, str) else None
    if parsed is None:
        return None
    if not isinstance(pin, MinimumVersion):
        return parsed[: len(pin)] == pin
    floor = pin.components
    width = max(len(parsed), len(floor))
    return parsed + (0,) * (width - len(parsed)) >= floor + (0,) * (width - len(floor))


def validate_engine_version_pin(request: dict[str, Any]) -> EngineVersionPin | None:
    """Parse an optional major or major.minor engine pin (issue #3041), exact
    or, prefixed with ``>=``, a minimum (issue #11215)."""
    pin = request.get("engine_version")
    if pin is None:
        return None
    match = (
        re.fullmatch(r"(>=)?(\d+(?:\.\d+)?)", pin.strip())
        if isinstance(pin, str)
        else None
    )
    if match is None:
        expected = (
            "a string of the form 'MAJOR' or 'MAJOR.MINOR' (exact), "
            "or '>=MAJOR' or '>=MAJOR.MINOR' (minimum)"
        )
        raise SimError(f"request.engine_version must be {expected} (got {pin!r})")
    components = tuple(int(part) for part in match.group(2).split("."))
    return MinimumVersion(components) if match.group(1) else components


def check_engine_version_pin(
    pin: EngineVersionPin, found: object, engine: str, *, where: str
) -> None:
    """Raise engine_version_unmet when the reported version cannot satisfy the pin."""
    matches = version_satisfies_pin(pin, found)
    if matches:
        return
    if found is None:
        detail = f"{where} reported no {engine} version"
    elif matches is None:
        detail = f"{where} reported an unparseable {engine} version {found!r}"
    else:
        detail = f"{where} found {engine} {found}"
    raise SimError(
        "pinned simulator unavailable: request requires "
        f"{engine} {format_pin(pin)}; {detail}",
        code=ENGINE_VERSION_UNMET_CODE,
    )
