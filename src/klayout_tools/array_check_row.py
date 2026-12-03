"""Check a mixed-cell row using instance origins in top-cell coordinates."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from ._layout import bbox_um_dict
from .array_check_request import ArrayCheckError

if TYPE_CHECKING:
    import klayout.db as kdb

RULE_ROW = "array.row"
CHECK_ROW = "row"


@dataclass(frozen=True)
class _Placement:
    name: str
    main: int
    perp: int
    orientation: str
    box: kdb.Box


def _orientation(trans: kdb.ICplxTrans) -> str:
    # KLayout expresses mirrors by their axis, half the rotation after mirroring.
    # Two 45-degree rotations can compose to 89.99999999999999 degrees.
    angle = round(trans.angle, 12) % 360
    mirror = trans.is_mirror()
    token = f"{'m' if mirror else 'r'}{angle / 2 if mirror else angle:.15g}"
    mag = format(trans.mag, ".15g")
    if mag != "1":
        token += f" *{mag}"
    return token


def _placements(
    top: kdb.Cell, targets: list[int], direction: str
) -> Iterator[_Placement]:
    import klayout.db as kdb

    instances = top.begin_instances_rec()
    instances.targets = targets
    for inst in instances.each():
        unit = inst.inst_cell()
        trans = inst.trans() * inst.inst_trans()
        x, y = trans.disp.x, trans.disp.y
        main, perp = (x, y) if direction == "x" else (y, x)
        box = unit.bbox()
        box = kdb.Box(x, y, x, y) if box.empty() else trans.trans(box)
        yield _Placement(unit.name, main, perp, _orientation(trans), box)


def _ordered(
    row: list[_Placement], cells: list[str], counts_match: bool
) -> list[_Placement]:
    """Prefer the direction that matches more declared slots. Ties go to ascending."""

    def sorted_along(sign: int) -> list[_Placement]:
        return sorted(row, key=lambda p: (sign * p.main, p.perp, p.name, p.orientation))

    ascending = sorted_along(1)
    if not counts_match:
        return ascending

    def mismatches(placements: list[_Placement]) -> int:
        return sum(p.name != name for p, name in zip(placements, cells, strict=True))

    return min((ascending, sorted_along(-1)), key=mismatches)


def _wrong_counts(
    top: kdb.Cell, row: list[_Placement], counts: Counter[str], expected: Counter[str]
) -> Iterator[tuple[str, kdb.Box, int]]:
    boxes: dict[str, kdb.Box] = {}
    for placement in row:
        name = placement.name
        boxes[name] = boxes[name] + placement.box if name in boxes else placement.box
    for name, want in expected.items():
        if counts[name] != want:
            yield name, boxes[name] if name in boxes else top.bbox(), counts[name]


def _row_findings(
    top: kdb.Cell,
    row: list[_Placement],
    cells: list[str],
    expected: Counter[str],
    pitch: Decimal,
    tolerance: Decimal,
    orientation: str,
    dbu: Decimal,
) -> Iterator[dict[str, Any]]:
    def finding(
        kind: str, box: kdb.Box, description: str, **values: Any
    ) -> dict[str, Any]:
        return dict(
            rule=RULE_ROW,
            check=CHECK_ROW,
            kind=kind,
            cell=top.name,
            layer=None,
            bbox=bbox_um_dict(box, float(dbu)),
            description=description,
            **values,
        )

    counts = Counter(p.name for p in row)
    counts_match = counts == expected
    if not counts_match:
        for name, box, measured in _wrong_counts(top, row, counts, expected):
            want = expected[name]
            yield finding(
                "count",
                box,
                f"{measured} placement(s) of {name} found, expected {want}",
                measured=measured,
                expected=want,
            )

    ordered = _ordered(row, cells, counts_match)
    first = ordered[0]
    want_orientation = "r0" if orientation == "r0" else first.orientation
    for i, p in enumerate(ordered):
        if counts_match and p.name != cells[i]:
            yield finding(
                "order",
                p.box,
                f"slot {i}: found {p.name}, expected {cells[i]}",
                measured=p.name,
                expected=cells[i],
            )
        if p.orientation != want_orientation:
            yield finding(
                "orientation",
                p.box,
                f"slot {i} ({p.name}): {p.orientation}, expected {want_orientation}",
                measured=p.orientation,
                expected=want_orientation,
            )
        offset = (p.perp - first.perp) * dbu
        if abs(offset) > tolerance:
            yield finding(
                "axis",
                p.box,
                f"slot {i} ({p.name}): perpendicular offset {float(offset)} um",
                measured_um=float(offset),
                expected_um=0.0,
            )
    for prev, nxt in pairwise(ordered):
        step = abs(nxt.main - prev.main) * dbu
        if step == 0 or abs(step - pitch) > tolerance:
            yield finding(
                "pitch",
                prev.box + nxt.box,
                f"{prev.name} to {nxt.name}: advance {float(step)} um, "
                f"expected {float(pitch)} um",
                measured_um=float(step),
                expected_um=float(pitch),
            )


def row_violations(
    layout: kdb.Layout,
    tops: list[kdb.Cell],
    cells: list[str],
    pitch_um: float,
    direction: str,
    tolerance_um: float,
    orientation: str,
) -> list[dict[str, Any]]:
    expected = Counter(cells)
    targets = [layout.cell(name).cell_index() for name in expected]
    # Compare in micrometres so pitch and tolerance can be finer than the grid.
    # GDS stores the unit as a float pair, so it reads back with roundoff
    # (0.025 as 0.024999999999999998) that would skew every distance by one ulp.
    # Twelve significant digits is far above that noise and below any real grid.
    pitch = Decimal(str(pitch_um))
    tolerance = Decimal(str(tolerance_um))
    dbu = Decimal(format(layout.dbu, ".12g"))
    unseen = set(expected)
    out: list[dict[str, Any]] = []
    for top in tops:
        row = list(_placements(top, targets, direction))
        if row:
            unseen.difference_update(p.name for p in row)
            out.extend(
                _row_findings(
                    top, row, cells, expected, pitch, tolerance, orientation, dbu
                )
            )
    if unseen:
        raise ArrayCheckError(
            "no placements under the checked top cell(s) for: "
            + ", ".join(sorted(unseen))
        )
    return out
