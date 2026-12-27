"""Critical-path attribution for ``klt economy --critical-paths`` (issue #11305).

``tight_bbox_um`` says how wide and tall the selected content is; it does not
say *which* placements hold it open, and ``dead_margins_um`` /
``largest_empty_regions`` describe empty area, not the chain of footprints and
clearances that spans each axis. This module reports that chain, read-only and
in integer database units, on the same top cell and content layers as
``tight_bbox_um``:

- **Contributors** are the top cell's direct child placements -- one per array
  member, its footprint the bounding box of the child's recursive selected
  geometry as transformed into top-cell coordinates (shapes first, then the
  box: the box of a rotated box is larger than the box of the rotated shapes)
  -- plus the merged pieces of the geometry the top cell draws itself on the
  selected layers (a perimeter ring is one piece). A placement with no
  selected geometry and a shape on an unselected layer contribute nothing, so
  the contributors' union has exactly the ``tight_bbox_um`` extent on each
  axis.
- On an axis every contributor projects to an interval. Projections that share
  more than a point form one **span**, whose length is their union (shared
  coverage counts once, however many rows or columns its members sit on).
  Consecutive spans are joined by an **edge** whose gap is the distance from
  the left span's end to the right span's start (``0`` for abutting
  footprints, never negative). Spans plus gaps always equal the tight extent.
- **Slack** on an axis is how far a contributor can move before touching the
  nearest contributor it does not overlap or the fixed bound: the smaller of
  the room toward each bound. Abutment is the only clearance this model
  knows; no process spacing rule is applied.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from operator import attrgetter
from typing import Any, NamedTuple

from ._layout import bbox_um_dict, cells_in_hierarchy
from .economy_content import ContentSelection, merged_region

#: ``kind`` of a child placement contributor.
INSTANCE = "instance"

#: ``kind`` of a piece the top cell draws itself.
DRAWN = "drawn"

_LEFT = attrgetter("box.left")
_RIGHT = attrgetter("box.right")
_BOTTOM = attrgetter("box.bottom")
_TOP = attrgetter("box.top")


class Contributor(NamedTuple):
    """One chain node: ``name`` (the ``--attribute`` name ``<cell>[<n>]`` for
    a placement, ``<top>.drawn[<n>]`` for a drawn piece), ``kind``, the
    ``cell`` it belongs to and its footprint ``box`` in top-cell database
    units."""

    name: str
    kind: str
    cell: str
    box: Any


@dataclass
class _Span:
    """A maximal run of contributors whose projections share more than a
    point; ``members`` are contributor indexes in list order."""

    low: int
    high: int
    members: list[int]


def _position(box: Any) -> tuple[int, int, int, int]:
    return (box.left, box.bottom, box.right, box.top)


def _has_complex_placement(layout: Any, cell: Any) -> bool:
    """Whether anything placed under ``cell`` is magnified or rotated off the
    90-degree grid, so that its flattened vertices need rounding."""
    return any(
        inst.is_complex()
        for below in cells_in_hierarchy(layout, cell)
        for inst in below.each_inst()
    )


def _placements(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    annotation_pairs: set[tuple[int, int]],
    layer_indexes: Sequence[int],
) -> list[Contributor]:
    """Every array member of every direct instance that draws selected
    geometry, its footprint the bbox of that member's merged recursive
    selection in top coordinates, as ``tight_bbox_um`` flattens it.

    A child's local bbox is computed once and box-transformed per member only
    while that is exact: neither the member nor anything under the child is a
    complex transform. Otherwise the member's geometry is flattened through
    its own transform. Names follow ``attribution.children[].name``: the
    ordinal is by position among same-cell instances, taken on the child's
    full bbox so the two blocks agree."""

    def selected_bbox(child: Any, trans: Any = None) -> Any:
        return merged_region(
            kdb,
            layout,
            child,
            annotation_pairs,
            recursive=True,
            layer_indexes=layer_indexes,
            trans=trans,
        ).bbox()

    # Per child cell: full bbox, and the local selected bbox when reusable.
    cache: dict[int, tuple[Any, Any]] = {}
    elems: list[tuple[Any, Any, Any]] = []
    for inst in top_cell.each_inst():
        child = inst.cell
        if child.cell_index() not in cache:
            reusable = not _has_complex_placement(layout, child)
            cache[child.cell_index()] = (
                child.bbox(),
                selected_bbox(child) if reusable else None,
            )
        full, local = cache[child.cell_index()]
        if full.empty():
            continue
        for trans in inst.cell_inst.each_cplx_trans():
            if local is None or trans.is_complex():
                box = selected_bbox(child, trans)
            else:
                box = local.transformed(trans)
            elems.append((child, full.transformed(trans), box))
    elems.sort(key=lambda e: (e[0].name, *_position(e[1])))
    counts: dict[str, int] = {}
    out: list[Contributor] = []
    for child, _, box in elems:
        idx = counts.get(child.name, 0)
        counts[child.name] = idx + 1
        if not box.empty():
            out.append(Contributor(f"{child.name}[{idx}]", INSTANCE, child.name, box))
    return out


def _drawn_pieces(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    annotation_pairs: set[tuple[int, int]],
    layer_indexes: Sequence[int],
) -> list[Contributor]:
    """The merged pieces of the top cell's own selected geometry, numbered by
    position."""
    local = merged_region(
        kdb,
        layout,
        top_cell,
        annotation_pairs,
        recursive=False,
        layer_indexes=layer_indexes,
    )
    boxes = sorted((piece.bbox() for piece in local.each()), key=_position)
    return [
        Contributor(f"{top_cell.name}.drawn[{n}]", DRAWN, top_cell.name, box)
        for n, box in enumerate(boxes)
    ]


def collect_contributors(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    annotation_pairs: set[tuple[int, int]],
    layer_indexes: Sequence[int],
) -> list[Contributor]:
    """Placements then drawn pieces, all ordered by footprint position
    (left, bottom, right, top, name): the order every list in the block keeps
    and the one ties are broken by. Every footprint has positive area, being
    the bbox of a merged region, so no contributor is its own neighbour."""
    contributors = _placements(
        kdb, layout, top_cell, annotation_pairs, layer_indexes
    ) + _drawn_pieces(kdb, layout, top_cell, annotation_pairs, layer_indexes)
    contributors.sort(key=lambda c: (*_position(c.box), c.name))
    return contributors


def _spans(
    contributors: Sequence[Contributor],
    low: Callable[[Contributor], int],
    high: Callable[[Contributor], int],
) -> list[_Span]:
    """Connected runs of projections sharing more than a point, ordered by
    position; a run that merely touches the previous one starts a new span."""
    spans: list[_Span] = []
    order = sorted(range(len(contributors)), key=lambda i: (low(contributors[i]), i))
    for i in order:
        c = contributors[i]
        if spans and low(c) < spans[-1].high:
            spans[-1].high = max(spans[-1].high, high(c))
            spans[-1].members.append(i)
        else:
            spans.append(_Span(low(c), high(c), [i]))
    for span in spans:
        span.members.sort()
    return spans


def _reaching(
    contributors: Sequence[Contributor],
    members: Sequence[int],
    edge: Callable[[Contributor], int],
    value: int,
) -> str:
    """The first-listed member whose ``edge`` equals ``value``: the tie rule."""
    return next(contributors[i].name for i in members if edge(contributors[i]) == value)


def _path(
    contributors: Sequence[Contributor],
    spans: Sequence[_Span],
    low: Callable[[Contributor], int],
    high: Callable[[Contributor], int],
    dbu: float,
) -> dict[str, Any]:
    """One axis's ``critical_path_*`` object: the ordered spans, the edges
    between them and the three lengths that sum to the tight extent."""
    edges: list[dict[str, Any]] = [
        {
            "from": _reaching(contributors, left.members, high, left.high),
            "to": _reaching(contributors, right.members, low, right.low),
            "gap_um": (right.low - left.high) * dbu,
        }
        for left, right in pairwise(spans)
    ]
    return {
        "span_um": (spans[-1].high - spans[0].low) * dbu,
        "covered_um": sum(s.high - s.low for s in spans) * dbu,
        "gap_um": sum((e["gap_um"] for e in edges), 0.0),
        "spans": [
            {
                "low_um": s.low * dbu,
                "high_um": s.high * dbu,
                "span_um": (s.high - s.low) * dbu,
                "contributors": [contributors[i].name for i in s.members],
            }
            for s in spans
        ],
        "edges": edges,
    }


def _rooms(
    contributors: Sequence[Contributor],
    low: Callable[[Contributor], int],
    high: Callable[[Contributor], int],
) -> list[tuple[int, int]]:
    """Per contributor, the room toward the lower and the upper bound: the
    distance to the nearest contributor it does not overlap on that side
    (touching is zero room), or to the bound when there is none. A
    contributor's own edges never match: its low is below its high."""
    lows = sorted(low(c) for c in contributors)
    highs = sorted(high(c) for c in contributors)
    rooms: list[tuple[int, int]] = []
    for c in contributors:
        k = bisect_right(highs, low(c))
        room_low = low(c) - (highs[k - 1] if k else lows[0])
        k = bisect_left(lows, high(c))
        room_high = (lows[k] if k < len(lows) else highs[-1]) - high(c)
        rooms.append((room_low, room_high))
    return rooms


def critical_paths_block(
    contributors: Sequence[Contributor], dbu: float
) -> dict[str, Any]:
    """The ``critical_paths`` report block for a non-empty contributor list
    (see the module docstring for the rules)."""
    x_rooms = _rooms(contributors, _LEFT, _RIGHT)
    y_rooms = _rooms(contributors, _BOTTOM, _TOP)
    return {
        "critical_path_x": _path(
            contributors, _spans(contributors, _LEFT, _RIGHT), _LEFT, _RIGHT, dbu
        ),
        "critical_path_y": _path(
            contributors, _spans(contributors, _BOTTOM, _TOP), _BOTTOM, _TOP, dbu
        ),
        "contributors": [
            {
                "name": c.name,
                "kind": c.kind,
                "cell": c.cell,
                "bbox_um": bbox_um_dict(c.box, dbu),
                "slack_x_um": min(x_rooms[i]) * dbu,
                "slack_y_um": min(y_rooms[i]) * dbu,
            }
            for i, c in enumerate(contributors)
        ],
    }


def attach_critical_paths(
    report: dict[str, Any],
    kdb: Any,
    layout: Any,
    top_cell: Any,
    dbu: float,
    annotation_pairs: set[tuple[int, int]],
    selection: ContentSelection,
    critical_paths: bool,
) -> None:
    """Add ``report["critical_paths"]`` when ``critical_paths`` is on and
    leave ``report`` untouched otherwise. The block is ``None`` when the
    selection draws nothing under the top cell, matching its null
    ``tight_bbox_um``."""
    if not critical_paths:
        return
    if report["tight_bbox_um"] is None:
        report["critical_paths"] = None
        return
    contributors = collect_contributors(
        kdb, layout, top_cell, annotation_pairs, selection.layer_indexes
    )
    report["critical_paths"] = critical_paths_block(contributors, dbu)
