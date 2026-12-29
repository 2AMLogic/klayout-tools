"""The corner-report fields that say which unit a row measured (issue #11633).

One definition for both writers -- a corner that ran (:mod:`sim`) and one that
never did (:mod:`sim_remote`) -- and for the reader that compares them on a
direct ``--attach`` (:mod:`sim_batch_attach_scope`), so a field cannot be
written without also being compared.
"""

from __future__ import annotations

import contextvars
import copy
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .sim_corner_point import CornerPoint

#: The report fields, beside the PVT triple, ``variant`` and the Monte Carlo
#: sample, that change what a unit measures. Each is the ``CornerPoint``
#: attribute of the same name, reported only when non-empty; none but
#: ``params`` and ``options`` shows in the ``corner_id``. A new one belongs here.
UNIT_FIELDS = (
    "params",
    "nodeset",
    "initial_conditions",
    "analysis_args",
    "options",
)


#: ``id(row) -> (row, requested corner_id)`` for the rows the latest direct
#: ``--attach`` matched to a unit under a worker's own ID.
_ROW_UNITS: contextvars.ContextVar[dict[int, tuple[dict[str, Any], str]] | None] = (
    contextvars.ContextVar("klt_report_row_units", default=None)
)


def note_row_units(pairs: list[tuple[dict[str, Any], str]]) -> None:
    """Replace the recorded row-to-unit associations with ``pairs``."""
    _ROW_UNITS.set({id(row): (row, corner_id) for row, corner_id in pairs})


def carry_row_unit(row: dict[str, Any], copied: dict[str, Any]) -> dict[str, Any]:
    """``copied``, the row that replaces ``row`` in a report, holding the same
    recorded unit."""
    units = _ROW_UNITS.get() or {}
    held = units.get(id(row))
    if held is not None and held[0] is row:
        units[id(copied)] = (copied, held[1])
    return copied


def requested_corner_id(corner: dict[str, Any]) -> Any:
    """The requested unit ``corner`` measured, to join it to the request on.
    The row keeps its own ``corner_id`` in the report."""
    held = (_ROW_UNITS.get() or {}).get(id(corner))
    if held is not None and held[0] is corner:
        return held[1]
    return corner.get("corner_id")


def unit_report_fields(point: CornerPoint) -> dict[str, Any]:
    """``point``'s :data:`UNIT_FIELDS` as its corner report spells them."""
    return {
        name: copy.copy(value)
        for name in UNIT_FIELDS
        if (value := getattr(point, name))
    }


def monte_carlo_report(point: CornerPoint) -> dict[str, Any] | None:
    """The ``monte_carlo`` block of ``point``'s corner report; ``None`` for a
    point that is not a sample."""
    if point.sample_index is None:
        return None
    assert point.mc_seed is not None  # every sampled point carries one
    block = {
        "sample_index": point.sample_index,
        "seed": point.mc_seed["rndseed"],
        "process_seed": point.mc_seed["process_seed"],
        "mismatch_seed": point.mc_seed["mismatch_seed"],
    }
    # Echoed only when the request declared them: ``seed_scope`` (issue
    # #2899), ``seed_mode`` (issue #4173), ``mismatch_scale`` (issue #3942).
    for key in ("seed_scope", "seed_mode", "mismatch_scale"):
        if key in point.mc_seed:
            block[key] = point.mc_seed[key]
    if point.mc_injected is not None:
        block["injected"] = [
            {k: v for k, v in item.items() if k not in ("param", "scale")}
            for item in point.mc_injected
        ]
    return block
