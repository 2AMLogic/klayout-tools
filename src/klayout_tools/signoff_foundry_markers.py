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


def serialized_in_full(report: dict[str, Any]) -> bool:
    """Whether the report's marker rows reproduce its own declared totals,
    ``violation_count`` and per-rule ``rule_counts``. ``rows`` must be dicts."""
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
        and serialized_in_full(report)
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


def _placements(
    top: kdb.Cell, needed: Counter[Marker], bare: dict[str, Counter[Marker]]
) -> Iterator[tuple[str, kdb.ICplxTrans]]:
    """Visit distinct candidate placements touching any marker in this frame."""
    seen: set[tuple[str, kdb.ICplxTrans]] = set()
    for marker in needed:
        it = top.begin_instances_rec_touching(marker.bbox)
        while not it.at_end():
            name = it.inst_cell().name
            if name in bare:
                placement = (name, it.trans() * it.inst_trans())
                if placement not in seen:
                    seen.add(placement)
                    yield placement
            it.next()


def placement_deficits(
    layout: kdb.Layout,
    outside: dict[str, Counter[Marker]],
    bare: dict[str, Counter[Marker]],
) -> dict[str, Counter[Marker]] | None:
    """Markers left after matching descendant placements, grouped by report
    cell. These deficits determine the historical outside-cell lapse."""
    deficits = {}
    for cell, needed in outside.items():
        top = layout.cell(cell)
        if top is None:
            return None
        found: Counter[Marker] = Counter()
        for name, trans in _placements(top, needed, bare):
            for marker, copies in bare[name].items():
                placed = marker.transformed(trans)
                if placed in needed:
                    found[placed] += copies
        if missing := needed - found:
            deficits[cell] = missing
    return deficits


def unaccounted_rule_counts(
    deficits: dict[str, Counter[Marker]], bare: dict[str, Counter[Marker]]
) -> dict[str, int]:
    """Also credit the report cell's own bare markers at the identity."""
    unaccounted: Counter[str] = Counter()
    for cell, missing in deficits.items():
        if cell in bare:
            missing = missing - bare[cell]
        for marker, copies in missing.items():
            unaccounted[marker.rule] += copies
    return dict(sorted(unaccounted.items()))
