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
from math import ceil
from typing import Any

from .fill import _layer_region
from .fill_rules_enclosure import _drawn_polygons, _within, dbu_units
from .fill_rules_exact import clear_of
from .fill_rules_file import FillRule
from .fill_rules_union import ExactUnion


def free_area(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    rule: FillRule,
    drawn: Any,
    area: Any,
    file_rules: Sequence[FillRule],
    placed: dict[tuple[int, int], list[Any]],
    dbu: float,
) -> Any:
    """What of ``area`` (the boundary minus the exclusion boxes) ``rule``'s
    fill may occupy.

    It keeps ``spacing_um`` from ``drawn`` (the entry's drawing layer and the
    fill already on its fill layers), each ``exclude_layers`` distance from
    that marker, and each neighbour distance (:func:`_neighbours`) from the
    neighbour's shapes (:func:`_neighbour_shapes`). ``file_rules`` is every
    entry of the file and ``placed`` the new fill of the entries filled
    before this one, by fill layer."""
    blocked = kdb.Region()
    for marker, spacing in zip(
        rule.exclude_layers, rule.exclude_spacing_um, strict=True
    ):
        blocked = blocked + _sized(
            _layer_region(kdb, layout, top_cell, marker), spacing, dbu
        )
    keep_off = _sized(drawn, rule.spacing_um, dbu)
    fill_layers = {other.layer: other.fill_layers for other in file_rules}
    for neighbour, spacing in _neighbours(rule, file_rules).items():
        shapes = _neighbour_shapes(
            kdb, layout, top_cell, neighbour, fill_layers, placed
        )
        keep_off = keep_off + _sized(shapes, spacing, dbu)
    free = area - blocked - keep_off
    free.merge()
    return free


def slope_filter(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    rule: FillRule,
    outline: Sequence[Any],
    file_rules: Sequence[FillRule],
    dbu: float,
) -> Callable[[list[Any]], list[Any]]:
    """A filter for the sites :func:`free_area` yields: those that do keep
    ``rule``'s distances from the sloped edges as drawn, and lie inside a
    sloped boundary ``outline`` as drawn. The free area itself has those edges
    rounded to the dbu. Exclusion boxes and the fill placed in this run are
    rectangles, so need no such test."""
    groups = []
    for lay, spacing in _keep_outs(rule, file_rules):
        sloped = [
            polygon
            for polygon in _drawn_polygons(kdb, layout, top_cell, lay)
            if not polygon.is_rectilinear()
        ]
        if sloped:
            groups.append((sloped, dbu_units(spacing, dbu)))
    boundary = None
    if any(not polygon.is_rectilinear() for polygon in outline):
        boundary = ExactUnion(kdb, outline)

    def clear(sites: list[Any]) -> list[Any]:
        if boundary is not None:
            sites = _within(kdb, boundary, Fraction(0), sites)
        for sloped, margin in groups:
            sites = clear_of(kdb, sloped, margin, sites)
        return sites

    return clear


def _keep_outs(
    rule: FillRule, file_rules: Sequence[FillRule]
) -> Iterator[tuple[tuple[int, int], float]]:
    """``(layer, distance)`` of every layer of the input ``rule``'s fill keeps
    off, as :func:`free_area` does."""
    fill_layers = {other.layer: other.fill_layers for other in file_rules}
    for lay in (rule.layer, *rule.fill_layers):
        yield lay, rule.spacing_um
    yield from zip(rule.exclude_layers, rule.exclude_spacing_um, strict=True)
    for neighbour, spacing in _neighbours(rule, file_rules).items():
        for lay in (neighbour, *fill_layers.get(neighbour, ())):
            yield lay, spacing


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


def _sized(region: Any, spacing_um: float, dbu: float) -> Any:
    """``region`` grown by ``spacing_um`` on every side (square corners):
    what fill keeps out of. A distance that is not a whole number of database
    units is rounded up, so that it is kept in full. A spacing of zero leaves
    the region as it is, so fill may touch."""
    spacing_dbu = ceil(dbu_units(spacing_um, dbu))
    return region.sized(spacing_dbu) if spacing_dbu else region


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


def _neighbour_shapes(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    lay: tuple[int, int],
    fill_layers: dict[tuple[int, int], tuple[tuple[int, int], ...]],
    placed: dict[tuple[int, int], list[Any]],
) -> Any:
    """A neighbour's shapes: its drawn shapes, the fill on each of its
    entry's fill layers when the file has an entry for it, and the fill this
    run has already added for it. A neighbour without an entry counts its
    drawn shapes alone."""
    shapes = _layer_region(kdb, layout, top_cell, lay)
    for fill_layer in fill_layers.get(lay, ()):
        shapes = shapes + _layer_region(kdb, layout, top_cell, fill_layer)
        for box in placed.get(fill_layer, []):
            shapes.insert(box)
    shapes.merge()
    return shapes
