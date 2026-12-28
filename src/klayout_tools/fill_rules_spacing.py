"""The distances ``klt fill --rules`` fill keeps (``fill_rules.py`` picks the
sites in what is left).

A rule's fill keeps three kinds of distance, each from the edges of the
shapes it names. ``spacing_um`` is from the entry's own drawing layer and
fill layers. An ``exclude_layers`` marker keeps fill out of its shapes, and
its own distance further away when it carries one (a plain marker: fill may
touch). ``spacing_to`` is from a neighbouring layer's shapes: its drawn
shapes, the fill on its fill layers when the file has an entry for it, and
the fill an earlier entry of the same run added. That distance holds both
ways between two entries, taking the larger when both name each other.
Neighbour geometry does not contribute to the entry's density.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from fractions import Fraction
from math import ceil, floor
from typing import Any

from .fill_rules_enclosure import _HIGHEST, _LOWEST, _drawn_polygons, _within, dbu_units
from .fill_rules_exact import clear_of
from .fill_rules_file import FillRule
from .fill_rules_union import ExactUnion, local_origin


def placement_area(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    rule: FillRule,
    area: Any,
    outline: Sequence[Any],
    file_rules: Sequence[FillRule],
    placed: dict[tuple[int, int], list[Any]],
    dbu: float,
) -> tuple[Any, tuple[int, int], Callable[[list[Any]], list[Any]]]:
    """Candidate area, shared lattice origin and exact checks for one rule.

    Rectilinear keep-outs have square corners and whole-unit coordinates.
    Sloped polygons keep their drawn edges for clearance checks. Their old
    whole-unit offsets locate the ungridded lattice, independently of which
    sites pass the exact check.
    """
    extent = area.bbox()
    blocked = kdb.Region()
    lattice_blocked = None
    groups = []
    for layer, spacing, new_boxes in _keep_outs(rule, file_rules, placed):
        margin = dbu_units(spacing, dbu)
        # Include square corners of the whole-unit offset in the search.
        search = _expanded_box(kdb, extent, 2 * ceil(margin))
        polygons = _drawn_polygons(kdb, layout, top_cell, layer, search)
        mask, origin_mask, sloped = _layer_masks(
            kdb, polygons, new_boxes, margin, extent, rule.grid_um is None
        )
        # Most rules use whole-unit distances. Keep a separate origin mask
        # only when rounding changes a layer's keep-out.
        if origin_mask is not mask and lattice_blocked is None:
            lattice_blocked = blocked.dup()
        if lattice_blocked is not None:
            lattice_blocked += origin_mask
        blocked += mask
        if sloped:
            groups.append((sloped, margin))

    free = subtract_keepouts(area, blocked)
    anchor = _lattice_origin(rule, free, area, lattice_blocked)
    boundary = None
    if any(not polygon.is_rectilinear() for polygon in outline):
        boundary = ExactUnion(kdb, outline)

    def clear(sites: list[Any]) -> list[Any]:
        if boundary is not None:
            sites = _within(kdb, boundary, Fraction(0), sites)
        for sloped, margin in groups:
            sites = clear_of(kdb, sloped, margin, sites)
        return sites

    return free, anchor, clear


def _lattice_origin(
    rule: FillRule, free: Any, area: Any, lattice_blocked: Any
) -> tuple[int, int]:
    if rule.grid_um is not None:
        return 0, 0
    box = free.bbox()
    if lattice_blocked is not None:
        nominal = subtract_keepouts(area, lattice_blocked).bbox()
        if not nominal.empty():
            box = nominal
    return box.left, box.bottom


def subtract_keepouts(area: Any, blocked: Any) -> Any:
    """Subtract without using a coordinate-limit endpoint for the boolean sweep."""
    if blocked.is_empty():
        return area
    box = area.bbox() + blocked.bbox()
    cx, cy = local_origin(box)
    return (area.moved(-cx, -cy) - blocked.moved(-cx, -cy)).moved(cx, cy)


def _layer_masks(
    kdb: Any,
    polygons: Sequence[Any],
    new_boxes: Sequence[Any],
    margin: Fraction,
    extent: Any,
    needs_origin: bool,
) -> tuple[Any, Any, list[Any]]:
    """The candidate and lattice-origin keep-outs, and the edges to check exactly."""
    rectilinear = kdb.Region(list(new_boxes))
    sloped = []
    for polygon in polygons:
        if polygon.is_rectilinear():
            rectilinear.insert(polygon)
        else:
            sloped.append(polygon)

    # An axis-aligned separation is a whole number of units. A sloped
    # separation can fall between units: keep the whole-unit candidate
    # mask and let the exact predicate decide the remaining fraction.
    upper, lower = ceil(margin), floor(margin)
    rect_mask = _grown_rectilinear(kdb, rectilinear, upper, extent)
    slope_mask = _grown_sloped(kdb, sloped, lower, extent)
    mask = rect_mask + slope_mask
    if not needs_origin or upper == lower:
        return mask, mask, sloped
    nearest = round(margin)
    if nearest == lower:
        rect_mask = _grown_rectilinear(kdb, rectilinear, nearest, extent)
    else:
        slope_mask = _grown_sloped(kdb, sloped, nearest, extent)
    return mask, rect_mask + slope_mask, sloped


def _keep_outs(
    rule: FillRule,
    file_rules: Sequence[FillRule],
    placed: dict[tuple[int, int], list[Any]],
) -> Iterator[tuple[tuple[int, int], float, Sequence[Any]]]:
    """Each input layer, its clearance and any same-run neighbour fill."""
    for lay in (rule.layer, *rule.fill_layers):
        yield lay, rule.spacing_um, ()
    for lay, spacing in zip(rule.exclude_layers, rule.exclude_spacing_um, strict=True):
        yield lay, spacing, ()
    fill_layers = {other.layer: other.fill_layers for other in file_rules}
    for neighbour, spacing in _neighbours(rule, file_rules).items():
        yield neighbour, spacing, ()
        for lay in fill_layers.get(neighbour, ()):
            yield lay, spacing, placed.get(lay, ())


def _expanded_box(kdb: Any, box: Any, distance: int) -> Any:
    """Grow in Python integers, then intersect with the layout coordinate domain."""
    return kdb.Box(
        max(_LOWEST, box.left - distance),
        max(_LOWEST, box.bottom - distance),
        min(_HIGHEST, box.right + distance),
        min(_HIGHEST, box.top + distance),
    )


def _grown_rectilinear(kdb: Any, region: Any, reach: int, extent: Any) -> Any:
    """Square-cornered growth distributes over a union of rectangles."""
    if not reach or region.is_empty():
        return region
    grown = kdb.Region()
    for polygon in region.each():
        pieces = (
            [polygon]
            if polygon.is_box()
            else polygon.decompose_trapezoids(kdb.Polygon.TD_htrapezoids)
        )
        for piece in pieces:
            clipped = _expanded_box(kdb, piece.bbox(), reach) & extent
            if not clipped.empty():
                grown.insert(clipped)
    return grown


def _grown_sloped(kdb: Any, polygons: list[Any], reach: int, extent: Any) -> Any:
    """Whole-unit sloped keep-outs, clipped safely where sizing could overflow."""
    region = kdb.Region(polygons)
    if not polygons or not reach:
        return region
    # Bias around the geometry, so translating a layout never consumes the
    # space needed by its offset. Only the part inside the extent moves back.
    box = region.bbox()
    cx, cy = local_origin(box)
    local = region.moved(-cx, -cy)
    frame = local.bbox()
    room = min(
        frame.left - _LOWEST,
        frame.bottom - _LOWEST,
        _HIGHEST - frame.right,
        _HIGHEST - frame.top,
    )
    # Mode 2 bevels angles sharper than 90 degrees. Two bias lengths leave
    # room for each offset vertex. If even a centred shape spans the domain,
    # reduce only this preliminary mask; clear_of still checks the full margin.
    bias = min(reach, max(0, (room - 1) // 2))
    clip = _expanded_box(kdb, box, 2 * bias) & extent
    return (local.sized(bias) & kdb.Region(clip.moved(-cx, -cy))).moved(cx, cy)


def spacing_report(rule: FillRule) -> dict[str, dict[str, float]]:
    """The rule's marker and neighbour distances keyed by layer name."""
    return {
        "exclude_spacing_um": {
            f"{layer}/{datatype}": spacing
            for (layer, datatype), spacing in zip(
                rule.exclude_layers, rule.exclude_spacing_um, strict=True
            )
        },
        "spacing_to": {
            f"{layer}/{datatype}": spacing
            for (layer, datatype), spacing in rule.spacing_to.items()
        },
    }


def _neighbours(
    rule: FillRule, rules: Sequence[FillRule]
) -> dict[tuple[int, int], float]:
    """Per neighbouring drawing layer, how far ``rule``'s fill keeps from
    its shapes: the rule's own ``spacing_to``, and what another entry that
    names ``rule``'s drawing layer asks for. Where both name each other,
    the larger distance applies."""
    distances = dict(rule.spacing_to)
    for other in rules:
        back = other.spacing_to.get(rule.layer)
        if back is not None:
            distances[other.layer] = max(back, distances.get(other.layer, 0.0))
    return distances
