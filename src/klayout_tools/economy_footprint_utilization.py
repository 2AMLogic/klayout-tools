"""Footprint utilization for ``klt economy --footprint-boundary`` /
``--footprint-select`` (issue #10496).

``utilization`` is drawn area over the top-cell bbox, and ``cell_footprint``
sums per-master abutment boxes by instance count. Neither answers "what
fraction of the region I reserved for these devices do their footprints
occupy": the first is diluted by wiring and whitespace inside every block,
the second double-counts overlapping instances and has no denominator but
the bbox. This block takes the union of the bounding boxes of the placements
the caller names -- every array member and nesting level composed into
top-cell coordinates -- and clips it to a boundary the caller declares
independently of the bbox, so a footprint outside the intended placement
region is visible instead of lost.

A request is a :class:`FootprintRequest`. Every instance under the top cell
is a placement, at every level of the hierarchy, named the way ``--attribute``
names its children (``LEAF[1]``, ``WRAP[0]/LEAF[2]``), with literal
``~`` and ``/`` in cell names escaped as ``~0`` and ``~1`` (see
:func:`klayout_tools.economy_leaves.collect_placements`). A selector is an
exact name, otherwise an ``fnmatch`` glob that selects every match; a
selector matching nothing is an error.

The block, in square micrometres::

    "footprint_utilization": {
      "boundary_um": {...}, "boundary_area_um2": 400.0,
      "selectors": ["WRAP[0]/LEAF[1]", "WRAP[0]/LEAF[2]"],
      "placement_count": 2,
      "union_area_um2": 150.0, "inside_area_um2": 120.0,
      "outside_area_um2": 30.0, "utilization": 0.3,
      "placements": [{"name": ..., "cell": ..., "bbox_um": {...},
                      "bbox_area_um2": 100.0, "inside_um2": 70.0,
                      "outside_um2": 30.0}]
    }

The three ``*_area_um2`` figures describe the merged boxes, so an overlap
between two selected placements counts once; each ``placements[]`` row
describes that placement's own box, so rows may overlap each other. Every
area is computed in integer dbu^2, where ``inside + outside == union``
holds exactly. Scaling each area to floating-point square micrometres
can introduce rounding differences in the reported sum.

Pure library: ``klayout.db`` arrives as ``kdb`` and the caller's
``EconomyError`` as ``error_cls``, so this module never imports
:mod:`klayout_tools.economy`, which imports it.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from typing import Any, NamedTuple

from ._jsonnum import is_finite_number
from ._layout import bbox_um_dict
from .economy_leaves import collect_placements

#: KLayout database coordinates are 32-bit integers, so a boundary edge
#: outside these limits cannot become a ``kdb.Box``.
_MIN_DBU_COORD = -(2**31)
_MAX_DBU_COORD = 2**31 - 1

#: Placement names listed when a selector matches nothing.
_MAX_NAMES_IN_ERROR = 10


class FootprintRequest(NamedTuple):
    """A ``footprint_utilization`` request: ``boundary`` is the
    ``(left, bottom, right, top)`` placement boundary in micrometres of
    top-cell coordinates, with ``right > left`` and ``top > bottom``;
    ``selectors`` names at least one placement (module doc)."""

    boundary: tuple[float, float, float, float]
    selectors: tuple[str, ...]


def _boundary_box(
    kdb: Any,
    boundary: tuple[float, float, float, float],
    dbu: float,
    error_cls: type[Exception],
) -> Any:
    """The boundary as a ``kdb.Box``, each edge rounded to the database
    grid; finite, positive-area and expressible in dbu, or ``error_cls``."""

    def refuse(message: str) -> Exception:
        return error_cls(f"--footprint-boundary {message}")

    for value in boundary:
        if not is_finite_number(value):
            raise refuse(f"must be finite, got {value!r}")
    left, bottom, right, top = boundary
    text = f"[{left}, {bottom}, {right}, {top}]"
    if right <= left or top <= bottom:
        raise refuse(f"must have right > left and top > bottom, got {text}")
    try:
        edges = [round(value / dbu) for value in boundary]
    except OverflowError:
        raise refuse(f"{text} is too large to express in the layout's dbu") from None
    if any(not _MIN_DBU_COORD <= edge <= _MAX_DBU_COORD for edge in edges):
        raise refuse(f"{text} is too large to express in the layout's dbu")
    box = kdb.Box(*edges)
    if not box.width() * box.height():
        raise refuse(f"{text} rounds to an empty rectangle at dbu {dbu} um")
    return box


def _known_names(placements: list[tuple[str, str, Any]]) -> str:
    """The names a failed selector could have meant, capped at
    ``_MAX_NAMES_IN_ERROR`` (a placed block can hold thousands)."""
    if not placements:
        return " (it has no child instances)"
    names = [name for name, _, _ in placements]
    shown = ", ".join(names[:_MAX_NAMES_IN_ERROR])
    more = len(names) - _MAX_NAMES_IN_ERROR
    return f" (placement names: {shown}{f' and {more} more' if more > 0 else ''})"


def _selected(
    placements: list[tuple[str, str, Any]],
    selectors: tuple[str, ...],
    top: str,
    error_cls: type[Exception],
) -> list[tuple[str, str, Any]]:
    """The placements the selectors name, once each, in placement order.
    An exact name wins; otherwise the selector is an ``fnmatch`` glob and
    every match is selected."""
    names = [name for name, _, _ in placements]
    chosen: set[str] = set()
    for selector in selectors:
        matches = [name for name in names if name == selector]
        if not matches:
            matches = [name for name in names if fnmatchcase(name, selector)]
        if not matches:
            raise error_cls(
                f"selector {selector!r} matches no placement under top cell "
                f"{top!r}{_known_names(placements)}"
            )
        chosen.update(matches)
    return [row for row in placements if row[0] in chosen]


def attach_footprint_union(
    report: dict[str, Any],
    kdb: Any,
    top_cell: Any,
    dbu: float,
    request: FootprintRequest | None,
    error_cls: type[Exception],
) -> None:
    """Add the ``footprint_utilization`` block for ``request`` to
    ``report``; a ``None`` request (the flags were not given) adds nothing,
    so the report is unchanged. ``top_cell`` is measured in the state the
    rest of the report measures (after any what-if edit)."""
    if request is None:
        return
    if not request.selectors:
        raise error_cls("a footprint request needs at least one --footprint-select")
    boundary = _boundary_box(kdb, request.boundary, dbu, error_cls)
    placements = _selected(
        collect_placements(kdb, top_cell), request.selectors, top_cell.name, error_cls
    )

    boundary_region = kdb.Region(boundary)
    union = kdb.Region()
    rows: list[dict[str, Any]] = []
    for name, cell, box in placements:
        area = box.width() * box.height()
        inside = (kdb.Region(box) & boundary_region).area()
        union.insert(box)
        rows.append(
            {
                "name": name,
                "cell": cell,
                "bbox_um": bbox_um_dict(box, dbu),
                "bbox_area_um2": area * dbu * dbu,
                "inside_um2": inside * dbu * dbu,
                "outside_um2": (area - inside) * dbu * dbu,
            }
        )
    merged = union.merged()
    union_dbu2 = merged.area()
    inside_dbu2 = (merged & boundary_region).area()
    area_dbu2 = boundary.width() * boundary.height()
    report["footprint_utilization"] = {
        "boundary_um": bbox_um_dict(boundary, dbu),
        "boundary_area_um2": area_dbu2 * dbu * dbu,
        "selectors": list(request.selectors),
        "placement_count": len(rows),
        "union_area_um2": union_dbu2 * dbu * dbu,
        "inside_area_um2": inside_dbu2 * dbu * dbu,
        "outside_area_um2": (union_dbu2 - inside_dbu2) * dbu * dbu,
        "utilization": inside_dbu2 / area_dbu2,
        "placements": rows,
    }
