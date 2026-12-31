"""Primitives the ``klt chip`` request-driven modules share (issue #11568):
the :class:`ChipError` application error, exact micrometre to nanometre
conversion, the DEF orientation transforms and the strict-object check the die
and request loaders validate with.

Every coordinate of a chip document is held as an integer number of
nanometres, so a gap "equals its fillers' widths exactly" is an integer
comparison, never a float tolerance.

A leaf of the ``klt chip`` verb group: no file is opened, no ``klayout.db``.
"""

from __future__ import annotations

import re
from typing import Any

from ._jsonnum import is_finite_number, is_number

Box = tuple[int, int, int, int]
Point = tuple[int, int]

#: DEF orientation token to ``klayout.db.Trans`` ``(rotation, mirror)``: mirror
#: about the x axis first, then rotate counter-clockwise by ``rotation * 90``.
ORIENTATIONS: dict[str, tuple[int, bool]] = {
    "N": (0, False),
    "W": (1, False),
    "S": (2, False),
    "E": (3, False),
    "FN": (2, True),
    "FW": (3, True),
    "FS": (0, True),
    "FE": (1, True),
}

#: Names that become DEF, Verilog and SPICE identifiers.
IDENTIFIER_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*$"
HASH_PATTERN = r"^sha256:[0-9a-f]{64}$"


class ChipError(Exception):
    """A chip stage cannot run: an unreadable or structurally invalid die or
    request, a library the stage cannot use, or an unwritable output. The CLI
    turns this into the shared error envelope and exit code 1; a claim the
    documents contradict is a finding instead."""


def to_nm(value: Any, where: str) -> int:
    """``value`` micrometres as an exact integer of nanometres."""
    if not is_number(value):
        raise ChipError(f"{where}: expected a number, got {value!r}")
    if not is_finite_number(value):
        raise ChipError(f"{where}: expected a finite number, got {value!r}")
    scaled = value * 1000
    nm = round(scaled)
    if abs(scaled - nm) > 1e-6:
        raise ChipError(f"{where}: {value} um is not a whole number of nanometres")
    return nm


def um(nm: int) -> float:
    """Nanometres back to the micrometres an envelope reports."""
    return nm / 1000


def um_box(box: Box) -> list[float]:
    return [um(v) for v in box]


def um_text(nm: int) -> str:
    return f"{nm / 1000:.3f}".rstrip("0").rstrip(".")


def orient_point(x: int, y: int, orientation: str) -> Point:
    """``(x, y)`` under a DEF orientation, about the origin."""
    rotation, mirror = ORIENTATIONS[orientation]
    if mirror:
        y = -y
    for _ in range(rotation):
        x, y = -y, x
    return x, y


def orient_box(box: Box, orientation: str) -> Box:
    ax, ay = orient_point(box[0], box[1], orientation)
    bx, by = orient_point(box[2], box[3], orientation)
    return min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)


def displacement(size: Point, orientation: str, origin: Point) -> Point:
    """The instance displacement that puts the lower-left corner of the
    oriented ``(0, 0)-size`` footprint at ``origin`` -- DEF's placement point."""
    footprint = orient_box((0, 0, size[0], size[1]), orientation)
    return origin[0] - footprint[0], origin[1] - footprint[1]


def placed_box(box: Box, size: Point, orientation: str, origin: Point) -> Box:
    """``box``, in the cell's frame, in die coordinates for a cell of ``size``
    placed at ``origin`` with ``orientation``."""
    dx, dy = displacement(size, orientation, origin)
    x0, y0, x1, y1 = orient_box(box, orientation)
    return x0 + dx, y0 + dy, x1 + dx, y1 + dy


def strict_object(
    value: Any, where: str, required: tuple[str, ...], optional: tuple[str, ...] = ()
) -> dict[str, Any]:
    """``value`` as an object carrying every ``required`` key and no key
    outside ``required`` and ``optional`` (the schemas'
    ``additionalProperties: false``)."""
    if not isinstance(value, dict):
        raise ChipError(f"{where}: expected an object")
    missing = [key for key in required if key not in value]
    if missing:
        raise ChipError(f"{where}: missing required field(s): {', '.join(missing)}")
    unknown = sorted(set(value) - set(required) - set(optional))
    if unknown:
        raise ChipError(f"{where}: unknown field(s): {', '.join(unknown)}")
    return value


def text(value: Any, where: str, pattern: str | None = None) -> str:
    if not isinstance(value, str) or not value:
        raise ChipError(f"{where}: expected a non-empty string")
    if pattern is not None and not re.match(pattern, value):
        raise ChipError(f"{where}: {value!r} does not match {pattern}")
    return value


def array(value: Any, where: str, *, minimum: int = 0) -> list[Any]:
    if not isinstance(value, list):
        raise ChipError(f"{where}: expected an array")
    if len(value) < minimum:
        raise ChipError(f"{where}: needs at least {minimum} item(s)")
    return value


__all__ = [
    "HASH_PATTERN",
    "IDENTIFIER_PATTERN",
    "ORIENTATIONS",
    "Box",
    "ChipError",
    "Point",
    "array",
    "displacement",
    "orient_box",
    "orient_point",
    "placed_box",
    "strict_object",
    "text",
    "to_nm",
    "um",
    "um_box",
    "um_text",
]
