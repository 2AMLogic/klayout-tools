"""The ngspice init settings two ``klt sim-replay`` reports drew under (#11959).

Equal seeds are equal draws only under equal ngspice init settings. A
compatibility mode changes the draws an unchanged seed produces: on ngspice
47, two seeded sky130 ``tt_mm`` devices read ``Id`` of 3.994e-05 and 4.092e-05
A with no init file and 4.030e-05 and 4.224e-05 A under ``set
ngbehavior=hsa``, while the nominal ``tt`` section agreed -- and the
per-sample seeds a report echoes are identical either way. So a replay pairs
samples by seed only when both reports drew under the same settings.

:func:`settings` reads a report's ``environment.ngspice_init`` -- the
``observed`` worker block of a corner-mode ``batch`` report when it has one
-- as one of four kinds. A ``set num_threads=N`` line is dropped first: klt's
own pin (:func:`~klayout_tools.sim_spiceinit.with_thread_pin`) follows the
host's load, not the request, and the thread count does not change draws. A
report that records only a digest (``source: "home"``) or nothing usable is
never presented as confirmed equal.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

#: What a report records about its effective init settings.
LINES = "lines"
NONE = "none"
DIGEST = "digest"
UNRECORDED = "unrecorded"

#: The init variable known to change seeded draws. The other lines are
#: compared verbatim: a difference refuses the replay as draws unknown.
NGBEHAVIOR = "ngbehavior"

_PIN = re.compile(r"^\s*set\s+num_threads\s*=\s*\d+\s*$")
_SET = re.compile(r"^\s*set\s")
_ASSIGNMENT = re.compile(r"(?<![\w.])([\w.]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|(\S*))")
_UNSET = re.compile(r"^\s*unset\s+(.+?)\s*$")


@dataclass(frozen=True)
class InitSettings:
    """One report's effective init settings.

    ``kind`` is one of the four above. ``identity`` is what two settings are
    compared on: the lines without klt's pin (``LINES``; empty for ``NONE``),
    the file's ``sha256:<hex>`` (``DIGEST``), or ``None`` when nothing is
    recorded. ``ngbehavior`` is the variable's last assignment in those lines,
    ``None`` when unset or unreadable.
    """

    kind: str
    identity: tuple[str, ...] | str | None
    ngbehavior: str | None


_UNRECORDED_SETTINGS = InitSettings(UNRECORDED, None, None)


def _ngbehavior(lines: tuple[str, ...]) -> str | None:
    """The last ``set``/``unset`` of the variable among ``lines``."""
    value = None
    for line in lines:
        if (unset := _UNSET.match(line)) and NGBEHAVIOR in unset.group(1).split():
            value = None
            continue
        if not _SET.match(line):
            continue
        for match in _ASSIGNMENT.finditer(line):
            if match.group(1) == NGBEHAVIOR:
                value = next(part for part in match.groups()[1:] if part is not None)
    return value


def settings(doc: Mapping[str, Any]) -> InitSettings:
    """The effective init settings ``doc`` records, or that it records none."""
    environment = doc.get("environment")
    environment = environment if isinstance(environment, Mapping) else {}
    block = environment.get("ngspice_init")
    if isinstance(block, Mapping) and block.get("source") == "runner":
        block = block.get("observed")
    if not isinstance(block, Mapping):
        return _UNRECORDED_SETTINGS
    source = block.get("source")
    if source in ("request", "thread_pin"):
        lines = block.get("lines")
        if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
            return _UNRECORDED_SETTINGS
        kept = tuple(line for line in lines if not _PIN.match(line))
        return InitSettings(LINES, kept, _ngbehavior(kept))
    if source == "none":
        return InitSettings(NONE, (), None)
    if source == "home" and isinstance(block.get("sha256"), str):
        return InitSettings(DIGEST, block["sha256"], None)
    return _UNRECORDED_SETTINGS


def _mode(init: InitSettings) -> str:
    value = init.ngbehavior
    return f"{NGBEHAVIOR}={value}" if value is not None else f"no {NGBEHAVIOR}"


def _line(lines: tuple[str, ...], index: int) -> str:
    return f"'{lines[index]}'" if index < len(lines) else "no such line"


def difference(a: InitSettings, b: InitSettings) -> str:
    """Why two settings known to differ refuse the comparison.

    Only called for two ``LINES``/``NONE`` settings or two ``DIGEST`` ones
    whose identities differ. Names the variable when it differs, since then
    the draws differ too; otherwise the first differing line.
    """
    if DIGEST in (a.kind, b.kind):
        return (
            "different ngspice init settings: report A and report B read "
            f"different init files from their home directories ({a.identity} "
            f"and {b.identity}); whether the same seed draws the same samples "
            "under them is not known. Declare the needed lines in "
            "options.ngspice_init to make each request self-contained"
        )
    if a.ngbehavior != b.ngbehavior:
        return (
            f"different draws: report A's ngspice init sets {_mode(a)} and "
            f"report B's sets {_mode(b)}; the same seed draws different "
            "samples under different compatibility settings"
        )
    lines_a = cast(tuple[str, ...], a.identity)
    lines_b = cast(tuple[str, ...], b.identity)
    index = next(
        i
        for i in range(max(len(lines_a), len(lines_b)))
        if lines_a[i : i + 1] != lines_b[i : i + 1]
    )
    return (
        "different ngspice init settings: report A's init reads "
        f"{_line(lines_a, index)} where report B's has {_line(lines_b, index)}; "
        "whether the same seed draws the same samples under them is not known"
    )
