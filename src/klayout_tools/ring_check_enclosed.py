"""Hole-level logic for ``klt ring-check``: what sits inside which hole, how
many holes a ring must have, and the ``violations[]`` entry builder.

:func:`_partition_enclosed` (``--ignore-enclosed``, issue #550) and
:func:`_violation` were moved out of :mod:`klayout_tools.ring_check` so that
module stays under its per-file size ceiling; the ``--holes`` and ``--enclose``
logic (issue #11140) lives here for the same reason.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number, is_int
from ._layout import clip_box as _clip_box

#: Stable rule id carried by every ring-continuity violation ``klt ring-check``
#: emits -- the same contract guarantee a ``klt drc`` rule id or a ``klt lvs``
#: category id carries (never renumbered/repurposed once shipped).
_RULE_ID = "ring.continuity"

#: Stable ``check`` kind, mirroring ``klt drc``'s ``check`` field on each
#: violation entry so a ``violations[]``-consuming tool (``klt report``) can
#: render this envelope with no ring-check-specific code.
_CHECK_KIND = "ring_continuity"

# KLayout database coordinates are 32-bit signed integers.
_COORD_MAX = 2**31 - 1


def _partition_enclosed(kdb: Any, polygons: list[Any]) -> tuple[list[Any], list[Any]]:
    """Split ``polygons`` into ``(outer, enclosed)``.

    ``enclosed`` is every polygon that lies strictly inside a hole of another
    polygon in the same list -- the "outermost annulus" classification step
    for ``--ignore-enclosed`` (issue #550). A guard/tap ring drawn around a
    device that shares the ring's own drawn layer merges to two disjoint
    polygons: the annulus, plus whatever sits inside its hole. That second
    polygon is the protected circuit, not a ring fragment, so it belongs in
    ``enclosed`` rather than counting toward the annulus assertion.

    For each polygon that has holes, every *other* polygon whose shape is
    fully contained in one of those holes (checked via ``Region`` boolean
    subtraction: ``other - hole_region`` is empty) is classified as enclosed.
    A polygon that is only partially inside a hole, or lies entirely outside
    every hole (a genuine break in the ring's own perimeter), is never
    reclassified -- so this cannot mask a real fragmentation.
    """
    enclosed_indices: set[int] = set()
    for outer_index, outer in enumerate(polygons):
        hole_count = outer.holes()
        if hole_count == 0:
            continue

        hole_region = kdb.Region()
        for hole_index in range(hole_count):
            hole_region += _hole_region(kdb, outer, hole_index)
        hole_region.merge()

        for other_index, other in enumerate(polygons):
            if other_index == outer_index or other_index in enclosed_indices:
                continue
            if (kdb.Region(other) - hole_region).is_empty():
                enclosed_indices.add(other_index)

    outer_polygons = [p for i, p in enumerate(polygons) if i not in enclosed_indices]
    enclosed_polygons = [p for i, p in enumerate(polygons) if i in enclosed_indices]
    return outer_polygons, enclosed_polygons


def _hole_region(kdb: Any, polygon: Any, hole_index: int) -> Any:
    """The filled area of one hole of ``polygon``, as a ``Region``."""
    points = list(polygon.each_point_hole(hole_index))
    return kdb.Region(kdb.SimplePolygon(points))


def _validate_modes(
    holes: int | None,
    enclose: list | None,
    ignore_enclosed: bool,
    error_cls: type[Exception],
) -> list[tuple[float, float, float, float]] | None:
    """Validate ``--holes`` / ``--enclose`` before the layout is read.

    Returns the ``--enclose`` boxes (micrometres), or ``None`` when ``enclose``
    was not requested.
    """
    if holes is not None and (not is_int(holes) or holes < 1):
        raise error_cls(f"--holes must be an integer >= 1, got {holes!r}")
    if enclose is None:
        return None
    if holes is not None:
        raise error_cls("--enclose and --holes are mutually exclusive")
    if ignore_enclosed:
        raise error_cls("--enclose and --ignore-enclosed are mutually exclusive")
    if not isinstance(enclose, (list, tuple)):
        raise error_cls("--enclose must be a list of [left, bottom, right, top] boxes")
    if not enclose:
        raise error_cls("--enclose is empty: at least one box required")

    boxes = []
    for index, box in enumerate(enclose):
        if not (
            isinstance(box, (list, tuple))
            and len(box) == 4
            and all(is_finite_number(v) for v in box)
        ):
            raise error_cls(
                f"--enclose box {index} must be four finite numbers "
                f"[left, bottom, right, top] in micrometres, got {box!r}"
            )
        left, bottom, right, top = (float(v) for v in box)
        if right <= left or top <= bottom:
            raise error_cls(
                f"--enclose box {index} must have right > left and top > bottom, "
                f"got {box!r}"
            )
        boxes.append((left, bottom, right, top))
    return boxes


def _boxes_to_dbu(
    kdb: Any,
    boxes_um: list[tuple[float, float, float, float]],
    dbu: float,
    error_cls: type[Exception],
) -> list[Any]:
    """Convert ``--enclose`` boxes to database units, rejecting any that
    cannot be tested.

    A box that rounds to zero width or height is rejected: its region is empty,
    which every hole "contains", so it would pass vacuously.
    """
    boxes = []
    for index, box_um in enumerate(boxes_um):
        if any(abs(value / dbu) > _COORD_MAX for value in box_um):
            raise error_cls(
                f"--enclose box {index} is outside the layout's coordinate "
                f"range: {list(box_um)}"
            )
        box = _clip_box(kdb, box_um, dbu)
        if box.width() == 0 or box.height() == 0:
            raise error_cls(
                f"--enclose box {index} is degenerate at the layout's database "
                f"unit ({dbu} um): {list(box_um)}"
            )
        boxes.append(box)
    return boxes


def _check_enclosures(
    kdb: Any,
    region: Any,
    boxes_um: list[tuple[float, float, float, float]],
    boxes: list[Any],
    cell_name: str,
    layer_label: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """For each box, find the smallest hole of ``region`` that contains it.

    ``region`` is the merged ring layer set. Returns ``(enclosures,
    violations)``: one ``enclosures`` entry per box, in input order, and one
    ``not_enclosed`` violation per box no hole contains. Polygons that enclose
    none of the boxes (frames, straps, device shapes) have no effect.
    """
    polygons = list(region.each())
    holes = []
    for polygon in polygons:
        for hole_index in range(polygon.holes()):
            hole = _hole_region(kdb, polygon, hole_index)
            holes.append((hole.area(), hole.bbox(), polygon.bbox(), hole))
    # Smallest first, so nested rings report the innermost hole.
    holes.sort(key=lambda h: (h[0], h[1].left, h[1].bottom, h[1].right, h[1].top))

    enclosures: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    for box_um, box in zip(boxes_um, boxes, strict=True):
        hole_bbox = ring_bbox = None
        for _area, candidate_bbox, candidate_ring_bbox, hole in holes:
            # The bbox test is a cheap prefilter for the exact boolean one.
            if box.inside(candidate_bbox) and (kdb.Region(box) - hole).is_empty():
                hole_bbox = _bbox_dict(candidate_bbox)
                ring_bbox = _bbox_dict(candidate_ring_bbox)
                break
        enclosures.append(
            {
                "box_um": list(box_um),
                "enclosed": hole_bbox is not None,
                "ring_bbox": ring_bbox,
                "hole_bbox": hole_bbox,
            }
        )
        if hole_bbox is None:
            violations.append(
                _violation(
                    kind="not_enclosed",
                    description=(
                        f"box {list(box_um)} um is not inside any hole of the "
                        "merged ring layer set: no closed ring encloses it"
                    ),
                    cell_name=cell_name,
                    layer_label=layer_label,
                    polygon_count=len(polygons),
                    hole_count=len(holes),
                    bbox=box,
                    polygon=kdb.Polygon(box),
                )
            )
    return enclosures, violations


def _hole_count_violation(
    polygon: Any,
    hole_count: int,
    expected: int,
    cell_name: str,
    layer_label: str,
) -> dict[str, Any]:
    """The violation for one polygon with a non-zero, unexpected hole count."""
    if hole_count < expected:
        kind = "missing_holes"
        description = (
            f"ring encloses {hole_count} hole(s), fewer than the expected {expected}"
        )
    else:
        kind = "extra_holes"
        if expected == 1:
            description = (
                f"ring encloses {hole_count} separate holes, not one: this is "
                "not a simple annulus"
            )
        else:
            description = (
                f"ring encloses {hole_count} separate holes, more than the "
                f"expected {expected}"
            )
    return _violation(
        kind=kind,
        description=description,
        cell_name=cell_name,
        layer_label=layer_label,
        polygon_count=1,
        hole_count=hole_count,
        bbox=polygon.bbox(),
        polygon=polygon,
    )


def _bbox_dict(bbox: Any) -> dict[str, int]:
    """A ``Box`` as the ``{left, bottom, right, top}`` object (database units)."""
    return {
        "left": bbox.left,
        "bottom": bbox.bottom,
        "right": bbox.right,
        "top": bbox.top,
    }


def _violation(
    *,
    kind: str,
    description: str,
    cell_name: str,
    layer_label: str,
    polygon_count: int,
    hole_count: int,
    bbox: Any,
    polygon: Any | None,
) -> dict[str, Any]:
    """Build one violation entry in ``klt drc``'s ``violations[]`` shape.

    ``rule``/``description``/``check``/``layer``/``cell``/``bbox``/``polygon``
    match ``klt drc`` exactly (so ``klt report`` renders this envelope with no
    ring-check-specific code), plus ring-specific ``kind``/``polygon_count``/
    ``hole_count`` fields. ``polygon`` is the shape's hull points, or ``None``
    when there is no associated polygon (the ``empty`` case).
    """
    points = None
    if polygon is not None:
        points = [[point.x, point.y] for point in polygon.each_point_hull()]

    return {
        "rule": _RULE_ID,
        "description": description,
        "check": _CHECK_KIND,
        "kind": kind,
        "layer": layer_label,
        "cell": cell_name,
        "polygon_count": polygon_count,
        "hole_count": hole_count,
        "bbox": _bbox_dict(bbox),
        "polygon": points,
    }
