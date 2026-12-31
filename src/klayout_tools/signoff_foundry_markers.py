"""Match foundry-cell DRC markers in the reporting cell's coordinate frame."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any, NamedTuple, TypeGuard

from .signoff_drc_selection import drc_rule_subset

if TYPE_CHECKING:
    import klayout.db as kdb


class Marker(NamedTuple):
    rule: str
    bbox: kdb.Box
    polygon: kdb.SimplePolygon | None

    def transformed(self, trans: kdb.ICplxTrans) -> Marker:
        """Place the bare geometry on the block grid, rounding only forwards."""
        if self.polygon is None:
            return Marker(self.rule, trans * self.bbox, None)
        polygon = self.polygon.transformed(trans)
        # An RDB bbox can include additional, non-polygon values. When it
        # bounds the polygon alone, rotate the vertices before taking bounds.
        box = polygon.bbox() if self.bbox == self.polygon.bbox() else trans * self.bbox
        return Marker(self.rule, box, polygon)


def _coordinates(values: list[Any]) -> TypeGuard[list[int]]:
    # KLayout stores GDS coordinates as signed 32-bit integers.
    return all(type(v) is int and -(2**31) <= v < 2**31 for v in values)


def _marker(row: dict[str, Any]) -> Marker | None:
    import klayout.db as kdb

    rule, bbox = row.get("rule"), row.get("bbox")
    if not isinstance(rule, str) or not isinstance(bbox, dict):
        return None
    corners = [bbox.get(key) for key in ("left", "bottom", "right", "top")]
    if not _coordinates(corners) or not any(corners):
        return None  # includes the all-zero location-unknown sentinel
    left, bottom, right, top = corners
    if left > right or bottom > top:
        return None
    box = kdb.Box(left, bottom, right, top)
    vertices = row.get("polygon")
    if vertices is None:
        return Marker(rule, box, None)
    if not isinstance(vertices, list) or not all(
        isinstance(p, list) and len(p) == 2 and _coordinates(p) for p in vertices
    ):
        return None
    # SimplePolygon normalizes winding and starting vertex for equality.
    polygon = kdb.SimplePolygon([kdb.Point(x, y) for x, y in vertices])
    if polygon.num_points() < 3 or not polygon.bbox().inside(box):
        return None
    return Marker(rule, box, polygon)


def complete_marker_listing(report: dict[str, Any]) -> bool:
    """Whether a run finished and its marker rows reproduce its declared totals.

    A tolerated deck abort can emit rows whose totals agree with that partial
    listing. Callers validate that the rows are dicts before checking totals.
    """
    if "engine_deck_errors" in report:
        return False
    rows = report.get("violations", [])
    rules = [row.get("rule") for row in rows]
    listed = Counter(rule for rule in rules if isinstance(rule, str))
    return report.get("violation_count") == len(rows) and (
        report.get("rule_counts") == dict(listed)
    )


def bare_markers(report: dict[str, Any], cell: str) -> tuple[Counter[Marker], bool]:
    """Placeable rows, and whether this run supplies complete matching evidence."""
    rows = report.get("violations", [])
    found = [_marker(row) if row.get("cell") == cell else None for row in rows]
    complete = (
        bool(rows)
        and None not in found
        and not report.get("violations_truncated")
        and not report.get("waived_count")
        and not drc_rule_subset(report)
        and complete_marker_listing(report)
    )
    return Counter(m for m in found if m is not None), complete


def _needs_match(row: dict[str, Any], cells: set[str]) -> bool:
    source = row.get("source_cell")
    if source is None or (isinstance(source, str) and source in cells):
        return False
    path = row.get("source_path")
    return not isinstance(path, list) or not any(
        isinstance(name, str) and name in cells for name in path
    )


def outside_markers(rows: Any, cells: set[str]) -> dict[str, Counter[Marker]] | None:
    """Group usable outside markers by report cell. Return None on invalid rows."""
    if not isinstance(rows, list):
        return None
    outside: dict[str, Counter[Marker]] = defaultdict(Counter)
    for row in rows:
        if not isinstance(row, dict):
            return None
        if _needs_match(row, cells):
            cell = row.get("cell")
            marker = _marker(row)
            if not isinstance(cell, str) or marker is None:
                return None
            outside[cell][marker] += 1
    return outside


def _touching_instances(
    top: kdb.Cell, needed: Counter[Marker]
) -> Iterator[kdb.RecursiveInstanceIterator]:
    for marker in needed:
        yield from top.begin_instances_rec_touching(marker.bbox).each()


def _deficit(
    needed: Counter[Marker],
    bare: dict[str, Counter[Marker]],
    instances: Iterator[kdb.RecursiveInstanceIterator],
) -> Counter[Marker]:
    """Consume exact matches once per placement, across identical block rows."""
    missing = needed.copy()
    seen: set[tuple[str, kdb.ICplxTrans]] = set()
    for inst in instances:
        name = inst.inst_cell().name
        if name not in bare:
            continue
        trans = inst.trans() * inst.inst_trans()
        placement = (name, trans)
        if placement in seen:
            continue
        seen.add(placement)
        for marker, copies in bare[name].items():
            placed = marker.transformed(trans)
            if placed in missing:
                missing[placed] -= copies
                if missing[placed] <= 0:
                    del missing[placed]
        if not missing:
            break
    return missing


def _tally_deficit(
    top: kdb.Cell,
    needed: Counter[Marker],
    missing: Counter[Marker],
    bare: dict[str, Counter[Marker]],
) -> Counter[Marker]:
    # Recount the original occurrences of each missed marker. The wider
    # search revisits legacy candidates, so using the residual would credit
    # those placements twice.
    remaining = Counter({marker: needed[marker] for marker in missing})
    remaining -= bare.get(top.name, Counter())

    # Derived markers can extend beyond the placed cell's physical bounds.
    # Find placements by cell identity, restricted to cells with relevant rules.
    rules = {marker.rule for marker in remaining}
    layout = top.layout()
    targets = [
        cell.cell_index()
        for name, markers in bare.items()
        if any(marker.rule in rules for marker in markers)
        and (cell := layout.cell(name)) is not None
    ]
    if not targets:
        return remaining
    instances = top.begin_instances_rec()
    instances.targets = targets
    return _deficit(remaining, bare, instances.each())


def placement_lapse(
    layout: kdb.Layout,
    outside: dict[str, Counter[Marker]],
    bare: dict[str, Counter[Marker]],
    *,
    count: bool,
) -> tuple[bool, dict[str, int] | None]:
    """Grade touching descendant placements, then tally with all placements."""
    lapsed = False
    unaccounted: Counter[str] = Counter()
    for cell, needed in outside.items():
        top = layout.cell(cell)
        if top is None:
            return True, None
        missing = _deficit(needed, bare, _touching_instances(top, needed))
        if not missing:
            continue
        if not count:
            return True, None
        lapsed = True
        for marker, copies in _tally_deficit(top, needed, missing, bare).items():
            unaccounted[marker.rule] += copies
    return lapsed, dict(sorted(unaccounted.items())) if lapsed else None
