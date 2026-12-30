"""Options and Tcl shared by ``klt``'s two SDF exports: ``klt sta``'s ``sdf``
and ``klt place-and-route``'s ``post_route_sdf``.

**Asynchronous set/reset arcs (issue #12089).** OpenSTA disables preset/clear
arcs unless ``sta_preset_clear_arcs_enabled`` is set, so ``write_sdf`` writes
``IOPATH RESET_B Q`` and its like as zero, and a simulation annotated from that
file applies no set/reset delay. ``<export>_preset_clear_arcs`` opts in to the
characterised values. Enabling the arcs also adds timing paths through them, so
an opted-in export moves behind every report of its session and the arcs are
enabled only around it: no report command ever runs with them on.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, NamedTuple

from ._openroad_engine import write_sdf_line
from ._tcl import tcl_literal
from .sdf_time_unit import validate_unit

_PRESET_CLEAR_VARIABLE = "sta_preset_clear_arcs_enabled"


class SdfExportOptions(NamedTuple):
    """The validated options of one SDF export; the defaults change nothing."""

    sdf_time_unit: str | None = None
    sdf_preset_clear_arcs: bool = False


def validate_options(
    request: dict[str, Any], export: str, enabled: bool, error_cls: type[Exception]
) -> SdfExportOptions:
    """``<export>_time_unit`` (:func:`.sdf_time_unit.validate_unit`) and
    ``<export>_preset_clear_arcs``. ``export`` is ``request.sdf`` or
    ``request.post_route_sdf``; ``enabled`` says whether it is on. Raises
    ``error_cls`` for a non-boolean, or for ``true`` with the export off."""
    key = export.removeprefix("request.")
    unit = validate_unit(request.get(f"{key}_time_unit"), export, enabled, error_cls)
    field = f"{export}_preset_clear_arcs"
    arcs = request.get(f"{key}_preset_clear_arcs")
    if arcs is None:
        arcs = False
    if not isinstance(arcs, bool):
        raise error_cls(
            f"{field} must be a boolean (got {arcs!r}); omit it to keep the "
            "SDF's set/reset arcs written as zero"
        )
    if arcs and not enabled:
        raise error_cls(
            f"{field} requires {export}: true -- it selects what the exported "
            "SDF carries, and none is exported"
        )
    return SdfExportOptions(unit, arcs)


def export_lines(sdf_path: str, markers: tuple[str, str] | None = None) -> list[str]:
    """The ``write_sdf`` command, between the two marker files of issue #11743
    when given (``catch``: failing to make one must not fail the write)."""
    if markers is None:
        return [write_sdf_line(sdf_path)]
    before, after = (
        f"catch {{close [open {tcl_literal(marker)} w]}}" for marker in markers
    )
    return [before, write_sdf_line(sdf_path), after]


def arcs_enabled(export: Sequence[str]) -> list[str]:
    """``export`` with preset/clear arcs enabled around it, and off again after."""
    return [
        f"set {_PRESET_CLEAR_VARIABLE} 1",
        *export,
        f"set {_PRESET_CLEAR_VARIABLE} 0",
    ]


def place_export(
    export: Sequence[str], reports: Sequence[str], *, preset_clear_arcs: bool
) -> list[str]:
    """A session's tail: ``export`` ahead of ``reports``, or, with preset/clear
    arcs, behind all of them with the arcs enabled."""
    if preset_clear_arcs and export:
        return [*reports, *arcs_enabled(export)]
    return [*export, *reports]


def is_export_line(line: str) -> bool:
    """Is ``line`` a ``write_sdf`` or the arc toggle around one?"""
    return line.startswith(("write_sdf ", f"set {_PRESET_CLEAR_VARIABLE} "))
