"""Request validation shared by the array-check modes."""

from __future__ import annotations

import math
from typing import Any

from ._jsonnum import is_int, is_number
from ._layout import validate_cells


class ArrayCheckError(Exception):
    """Raised when an array check cannot even be attempted: a missing or
    unreadable layout, a request selecting no check, an empty layer set, a bad
    pitch/count/tolerance, or an unknown cell. The CLI turns this into a clean
    stderr message plus exit code 1. Distinct from a documented
    ``status: "violated"`` response, which is a trustworthy verdict."""


def _finite(value: Any, flag: str) -> float:
    if not is_number(value):
        raise ArrayCheckError(f"{flag} must be a number, got {value!r}")
    if not math.isfinite(value):
        raise ArrayCheckError(f"{flag} must be finite, got {value!r}")
    return float(value)


def _validate_symmetry(
    layers: list[tuple[int, int]] | None,
    mirror_axis: str | None,
    at_um: float | None,
    translate_um: tuple[float, float] | None,
) -> None:
    if mirror_axis is not None and translate_um is not None:
        raise ArrayCheckError("--mirror-axis and --translate are exclusive")
    if not layers:
        raise ArrayCheckError("layer set is empty: at least one layer required")
    if mirror_axis is None:
        if at_um is not None:
            raise ArrayCheckError("--at is only valid with --mirror-axis")
        dx, dy = translate_um  # type: ignore[misc]
        _finite(dx, "--translate")
        _finite(dy, "--translate")
        if dx == 0 and dy == 0:
            raise ArrayCheckError("--translate must be a non-zero vector")
        return
    if mirror_axis not in ("x", "y"):
        raise ArrayCheckError(f"--mirror-axis must be 'x' or 'y', got {mirror_axis!r}")
    if at_um is None:
        raise ArrayCheckError("--mirror-axis requires --at <um>")
    _finite(at_um, "--at")


def _validate_pitch(pitch_um: float, direction: str) -> None:
    if _finite(pitch_um, "--pitch") <= 0:
        raise ArrayCheckError(f"--pitch must be > 0 um, got {pitch_um}")
    if direction not in ("x", "y"):
        raise ArrayCheckError(f"--direction must be 'x' or 'y', got {direction!r}")


def _validate_row(
    cells: list[str],
    cell: str | None,
    pitch_um: float | None,
    count: int | None,
    direction: str,
    orientation: str | None,
) -> None:
    validate_cells(
        cells, ArrayCheckError
    )  # Keep the original list of slots, including repeats.
    if cell is not None or count is not None:
        raise ArrayCheckError("--cells cannot be combined with --cell or --count")
    if pitch_um is None:
        raise ArrayCheckError("--cells requires --pitch")
    _validate_pitch(pitch_um, direction)
    if orientation not in (None, "r0", "same"):
        raise ArrayCheckError("--orientation must be 'r0' or 'same'")


def _validate_abutment(
    pitch_um: float | None, count: int | None, direction: str, cell: str | None
) -> None:
    if pitch_um is None or count is None:
        raise ArrayCheckError("abutment needs both --pitch and --count")
    _validate_pitch(pitch_um, direction)
    if not is_int(count) or count < 1:
        raise ArrayCheckError(f"--count must be an integer >= 1, got {count!r}")
    if not cell:
        raise ArrayCheckError("abutment needs --cell (the unit cell)")


def validate_request(
    layers: list[tuple[int, int]] | None,
    mirror_axis: str | None,
    at_um: float | None,
    translate_um: tuple[float, float] | None,
    tolerance_um: float,
    pitch_um: float | None,
    count: int | None,
    direction: str,
    cell: str | None,
    cells: list[str] | None,
    orientation: str | None,
) -> None:
    symmetry = mirror_axis is not None or translate_um is not None
    abutment = pitch_um is not None or count is not None
    if orientation is not None and cells is None:
        raise ArrayCheckError("--orientation is only valid with --cells")
    if not symmetry and not abutment and cells is None:
        raise ArrayCheckError(
            "no check requested: pass --mirror-axis/--at, --translate and/or "
            "--pitch with --count or --cells"
        )
    if _finite(tolerance_um, "--tolerance") < 0:
        raise ArrayCheckError(f"--tolerance must be >= 0 um, got {tolerance_um}")
    if symmetry:
        _validate_symmetry(layers, mirror_axis, at_um, translate_um)
    if cells is not None:
        _validate_row(cells, cell, pitch_um, count, direction, orientation)
    elif abutment:
        _validate_abutment(pitch_um, count, direction, cell)
