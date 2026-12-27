"""Two-mask (double-patterning) checks for ``klt drc`` (issue #10984).

Three curated ``DrcRule.check`` kinds. In each, ``threshold_dbu`` is a spacing
in the deck's nominal dbu (rescaled like every other distance rule), and two
shapes violate it only when they are strictly closer:

- ``"same_mask_space"`` -- a layout already split into two masks, ``layer`` and
  ``other_layer``: the spacing of each mask against itself.
- ``"diff_mask_space"`` -- the same split layout: the spacing between the two
  masks. Shapes of the two masks that overlap are reported too, which
  ``"separation"`` does not do (``Region.separation_check`` yields no edge pair
  for overlapping shapes).
- ``"mask_split"`` -- a layout not yet split, ``layer`` alone: two shapes closer
  than the spacing must go on different masks, so report what cannot be split.

The two split-layout kinds measure as ``"space"`` and ``"separation"`` do;
``"mask_split"`` measures the exact distance between shapes (see
:func:`conflict_graph`).

A shape is one polygon of the merged, flattened layer: touching or
overlapping drawn shapes are one shape, on one mask. Assigning masks,
stitching (cutting a polygon across masks) and more than two masks are out of
scope.

Split out of :mod:`klayout_tools.drc` to satisfy the per-file size ratchet.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterator, Sequence
from typing import Any

from ._drc_edge_pair_hull import _edge_pair_hull_points
from .drc_layer_selection import cell_primary_region

#: ``drc._record_violation``, passed in by the caller.
Recorder = Callable[..., None]

# `_points_in_boxes`: scan a node this small directly, and cut a larger one only
# if neither half keeps more than this share of its boxes.
_LEAF = 16
_MOST_PER_HALF = 0.7

# `DrcRule` fields that reshape a checked region or its result. These checks
# read the drawn layers as they are, so setting one is a deck-authoring error
# rather than something to ignore.
_UNSUPPORTED_FIELDS = (
    "derived_layer",
    "other_derived_layer",
    "layer_selection",
    "other_layer_selection",
    "other_layer_subtract",
    "region_spec",
    "net_spec",
    "text_exempt",
    "band_spec",
    "butted_spec",
    "extension_spec",
    "via_side_overlap_spec",
    "opposite_pair_cut_dbu",
)


def validate_mask_rule(rule: Any, tile: tuple[int, int] | None) -> None:
    """Reject a two-mask rule that is malformed or cannot be answered as asked.

    ``"mask_split"`` is refused under ``--tile`` (other than ``1x1``): a chain
    of close shapes can run through any number of instances, so neither a
    finite array nor the report's centre-instance filter can decide whether
    the placed layout splits. Refusing is better than a ``clean`` from a
    partial view.
    """
    from .drc import DrcError  # local: `drc` imports this module

    for name in _UNSUPPORTED_FIELDS:
        if getattr(rule, name):
            raise DrcError(f"rule '{rule.id}': check '{rule.check}' rejects {name}")
    if rule.check == "mask_split":
        if rule.other_layer is not None:
            raise DrcError(
                f"rule '{rule.id}': check 'mask_split' takes one unsplit layer, "
                "not other_layer"
            )
        if tile is not None and tile != (1, 1):
            raise DrcError(
                f"rule '{rule.id}': check 'mask_split' cannot run with --tile -- "
                "whether a layer splits into two masks depends on the whole "
                "layout; check the assembled layout without --tile, or leave "
                "this rule out with --rules"
            )
    elif rule.other_layer is None or rule.other_layer == rule.layer:
        raise DrcError(
            f"rule '{rule.id}': check '{rule.check}' requires other_layer, the "
            "second mask, on a different (layer, datatype) from layer"
        )


def run_mask_rule(rule: Any, setup: Any, state: Any, record: Recorder) -> None:
    """Run one two-mask ``rule`` on every top cell, recording its violations in
    ``state``, or record it in ``state.rules_skipped``.

    ``"same_mask_space"`` is skipped only when *both* masks are absent from the
    stream (a layer drawn on one mask alone still has that mask's spacing to
    check); ``"diff_mask_space"`` needs both, and ``"mask_split"`` its layer.
    """
    validate_mask_rule(rule, setup.tile)
    layout = setup.layout
    masks = (
        (rule.layer,) if rule.check == "mask_split" else (rule.layer, rule.other_layer)
    )
    indexes = [layout.find_layer(*mask) for mask in masks]
    present = [index is not None for index in indexes]
    runnable = any(present) if rule.check == "same_mask_space" else all(present)
    if not runnable:
        state.rules_skipped.append(rule.id)
        return
    state.rules_checked.append(rule.id)

    distance = round(rule.threshold_dbu * setup.dbu_scale)
    labels = [setup.layer_names.get(mask, f"{mask[0]}/{mask[1]}") for mask in masks]
    for cell in setup.top_cells:
        regions = [cell_primary_region(rule, cell, index).merged() for index in indexes]
        if rule.check == "same_mask_space":
            for region, label in zip(regions, labels, strict=True):
                for pair in region.space_check(distance):
                    _record_edge_pair(state, rule, label, cell, pair, record)
        elif rule.check == "diff_mask_space":
            _check_between_masks(
                rule, cell, regions, distance, labels[0], state, record
            )
        else:
            _check_split(rule, cell, regions[0], distance, labels[0], state, record)


def _record_edge_pair(
    state: Any, rule: Any, label: str, cell: Any, pair: Any, record: Recorder
) -> None:
    """Record one spacing edge pair, in the shape every distance rule reports."""
    record(state, rule, label, cell, pair.bbox(), _edge_pair_hull_points(pair))


def _check_between_masks(
    rule: Any,
    cell: Any,
    regions: list[Any],
    distance: int,
    label: str,
    state: Any,
    record: Recorder,
) -> None:
    """``"diff_mask_space"``: the gaps between the two masks, then every area
    where they overlap."""
    first, second = regions
    for pair in first.separation_check(second, distance):
        _record_edge_pair(state, rule, label, cell, pair, record)
    for polygon in (first & second).each_merged():
        record(state, rule, label, cell, polygon.bbox(), _hull(polygon))


def _check_split(
    rule: Any,
    cell: Any,
    region: Any,
    distance: int,
    label: str,
    state: Any,
    record: Recorder,
) -> None:
    """``"mask_split"``: report each notch narrower than ``distance`` (a
    polygon is on one mask, so it cannot be split from itself), then one odd
    cycle per group of close shapes that cannot be two-coloured. Both carry
    ``cycle_shapes``, the shapes involved."""
    import klayout.db as kdb

    shapes = sorted(region.each(), key=_shape_order)
    for shape in shapes:
        if shape.is_box():
            continue
        for pair in kdb.Region(shape).notch_check(distance):
            _record_edge_pair(state, rule, label, cell, pair, record)
            state.violations[-1]["cycle_shapes"] = [_shape_record(shape)]

    for cycle in odd_cycles(conflict_graph(shapes, distance)):
        members = [shapes[node] for node in cycle]
        bbox = members[0].bbox()
        for member in members[1:]:
            bbox += member.bbox()
        record(state, rule, label, cell, bbox, None)
        state.violations[-1]["cycle_shapes"] = [_shape_record(m) for m in members]


def conflict_graph(shapes: list[Any], distance: int) -> list[list[int]]:
    """For each of ``shapes`` (disjoint polygons), the ascending indexes of the
    others strictly closer than ``distance`` -- the ones that cannot share its
    mask.

    Distance is exact Euclidean distance, computed here in integers.
    ``Region.separation_check`` is not used: its angle limit skips some close
    pairs of 45-degree and any-angle edges, and a skipped pair here would call
    an unsplittable layer splittable. Each pair is measured on its own, so a
    third shape between two close ones never hides them from each other.

    Disjoint polygons are closest at a vertex of one of them, so every vertex
    is measured against the edges whose bounding box comes within ``distance``.
    """
    edges = []  # (x1, y1, x2, y2, shape number); every vertex starts one edge
    for number, shape in enumerate(shapes):
        for edge in shape.each_edge():
            start, end = edge.p1, edge.p2
            edges.append((start.x, start.y, end.x, end.y, number))
    reach = [
        (
            min(x1, x2) - distance,
            min(y1, y2) - distance,
            max(x1, x2) + distance,
            max(y1, y2) + distance,
        )
        for x1, y1, x2, y2, _ in edges
    ]

    limit = distance * distance
    graph: list[set[int]] = [set() for _ in shapes]
    for vertex, edge in _points_in_boxes(edges, reach):
        x, y, *_, number = edges[vertex]
        other = edges[edge][4]
        if other == number or other in graph[number]:
            continue
        if _within((x, y), edges[edge], limit):
            graph[number].add(other)
            graph[other].add(number)
    return [sorted(neighbours) for neighbours in graph]


def _points_in_boxes(
    points: Sequence[tuple[int, ...]], boxes: list[tuple[int, int, int, int]]
) -> Iterator[tuple[int, int]]:
    """``(i, j)`` for every ``points[i]`` (its first two items are x and y)
    inside the closed ``boxes[j]``, by recursive median splits of the points.

    Not ``Shapes#each_touching``: long parallel wires all cross its quadrant
    lines, so every query there scans all of them.
    """
    stack = [(list(range(len(points))), list(range(len(boxes))))]
    while stack:
        inside, around = stack.pop()
        halves = _split(points, boxes, inside, around)
        if halves:
            stack.extend(halves)
            continue
        for i in inside:
            x, y = points[i][0], points[i][1]
            for j in around:
                left, bottom, right, top = boxes[j]
                if left <= x <= right and bottom <= y <= top:
                    yield i, j


def _split(
    points: Sequence[tuple[int, ...]],
    boxes: list[tuple[int, int, int, int]],
    inside: list[int],
    around: list[int],
) -> list[tuple[list[int], list[int]]]:
    """The two halves of one :func:`_points_in_boxes` node, or ``[]`` when it
    is small enough, or no cut thins the boxes enough, to scan directly.

    A box goes to each half it reaches, so the axis that copies the fewest
    wins: wires are cut across, never along.
    """
    if len(inside) <= _LEAF or len(around) <= _LEAF:
        return []
    best: list[tuple[list[int], list[int]]] = []
    fewest = int(len(around) * _MOST_PER_HALF) + 1
    for axis in (0, 1):
        ordered = sorted(inside, key=lambda i: points[i][axis])
        cut = points[ordered[len(ordered) // 2]][axis]
        low = [i for i in ordered if points[i][axis] < cut]
        below = [j for j in around if boxes[j][axis] < cut]
        above = [j for j in around if boxes[j][axis + 2] >= cut]
        larger = max(len(below), len(above))
        if low and larger < fewest:
            best = [(low, below), (ordered[len(low) :], above)]
            fewest = larger
    return best


def _within(point: tuple[int, int], edge: tuple[int, ...], limit: int) -> bool:
    """Whether ``point`` is closer to the segment ``edge`` ``(x1, y1, x2, y2,
    ...)`` than the square root of ``limit``, without rounding."""
    x1, y1, x2, y2 = edge[:4]
    dx, dy = x2 - x1, y2 - y1
    px, py = point[0] - x1, point[1] - y1
    along = px * dx + py * dy
    length = dx * dx + dy * dy
    if along <= 0:
        return px * px + py * py < limit
    if along >= length:
        return (px - dx) ** 2 + (py - dy) ** 2 < limit
    cross = px * dy - py * dx
    return cross * cross < limit * length


def odd_cycles(graph: list[list[int]]) -> list[list[int]]:
    """One odd cycle for every connected component of ``graph`` that cannot be
    two-coloured, as node indexes in cycle order (the last joins the first).

    A breadth-first two-colouring: an edge between two nodes of one colour
    closes an odd cycle through their lowest common ancestor in the search
    tree. The first such edge met is the one nearest the component's start.
    """
    parent: list[int | None] = [None] * len(graph)
    depth = [-1] * len(graph)
    cycles = []
    for start in range(len(graph)):
        if depth[start] >= 0:
            continue
        depth[start] = 0
        queue = deque([start])
        closing: tuple[int, int] | None = None
        while queue:
            node = queue.popleft()
            for other in graph[node]:
                if depth[other] < 0:
                    depth[other] = depth[node] + 1
                    parent[other] = node
                    queue.append(other)
                elif closing is None and depth[other] % 2 == depth[node] % 2:
                    closing = (node, other)
        if closing is not None:
            cycles.append(_close_cycle(parent, *closing))
    return cycles


def _close_cycle(parent: list[int | None], first: int, second: int) -> list[int]:
    """The cycle made by the search-tree paths from ``first`` and ``second`` up
    to their lowest common ancestor. Both are at one depth: a breadth-first
    edge spans at most one level, and they share a colour."""
    up: list[int] = []
    down: list[int] = []
    while first != second:
        up.append(first)
        down.append(second)
        first, second = parent[first], parent[second]  # type: ignore[assignment]
    return [*up, first, *reversed(down)]


def _shape_order(shape: Any) -> tuple[int, int, int, int, str]:
    """A total order on disjoint polygons, so reports are reproducible."""
    box = shape.bbox()
    return box.left, box.bottom, box.right, box.top, str(shape)


def _hull(polygon: Any) -> list[list[int]]:
    """A polygon's outer outline, as ``violations[].polygon`` spells it."""
    return [[point.x, point.y] for point in polygon.each_point_hull()]


def _shape_record(shape: Any) -> dict[str, Any]:
    """One ``violations[].cycle_shapes`` entry."""
    box = shape.bbox()
    return {
        "bbox": {
            "left": box.left,
            "bottom": box.bottom,
            "right": box.right,
            "top": box.top,
        },
        "polygon": _hull(shape),
    }
