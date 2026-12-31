"""Where every cell of the pad ring stands (issue #11568).

:func:`ring_frame` places what the die fixes -- the four corners and one cell
per pad slot, its bond-landing centre on the slot's ``center_um`` with the bond
pad facing the die edge -- and lists the gaps between neighbours.
:func:`fill_ring` closes each gap with the library's fillers, greedily in the
filler policy's order, and with a breaker where :mod:`.chip_rails` asks for
one. A gap whose width is not exactly its cells' widths is a finding naming the
side and the width, never a rounded overlap.

The ring is walked counter-clockwise from the south-west corner: the south
side by increasing x, east by increasing y, north by decreasing x, west by
decreasing y. Orientations are derived from the direction of the bond landing
in the LEF frame, so no cell name or orientation token is stored (design note
section 6.2; the oracle is YosysHQ ``padring``).

A leaf of the ``klt chip`` verb group: integer geometry, no ``klayout.db``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .chip_assign import Pad
from .chip_die import Die, PadSlot
from .chip_model import (
    ORIENTATIONS,
    Box,
    ChipError,
    orient_box,
    orient_point,
    placed_box,
    to_nm,
    um_box,
    um_text,
)
from .io_library_description import finding

#: Outward normal of each die side.
_OUTWARD = {"S": (0, -1), "E": (1, 0), "N": (0, 1), "W": (-1, 0)}
#: ``(side, corner it starts at, direction along the side's axis)``, in ring
#: order; a side ends at the next side's start corner.
_SIDES = (("S", "SW", 1), ("E", "SE", 1), ("N", "NE", -1), ("W", "NW", -1))


@dataclass(frozen=True)
class Item:
    """One placed cell. ``box`` is its LEF footprint in die coordinates."""

    name: str
    cell: str
    kind: str  # corner | pad | filler | breaker
    origin: tuple[int, int]
    orientation: str
    size: tuple[int, int]
    box: Box
    side: str | None = None


@dataclass(frozen=True)
class Gap:
    """The space after ``frame.fixed[index]``: ``[lo, hi]`` along ``side``."""

    index: int
    side: str
    lo: int
    hi: int


@dataclass
class Frame:
    """The corners and pads in ring order, the gaps between them, and each
    side's outer edge and unmirrored orientation."""

    fixed: list[Item] = field(default_factory=list)
    gaps: list[Gap] = field(default_factory=list)
    outer: dict[str, int] = field(default_factory=dict)
    orientation: dict[str, str] = field(default_factory=dict)


def cell_size(cell: dict) -> tuple[int, int]:
    size = cell.get("size_um")
    if not size:
        raise ChipError(f"cell '{cell['name']}' has no LEF size")
    return to_nm(size[0], cell["name"]), to_nm(size[1], cell["name"])


def _axis(side: str) -> int:
    """0 for a horizontal side (along x), 1 for a vertical one."""
    return 0 if side in ("S", "N") else 1


def _outer_edge(box: Box, side: str) -> int:
    return {"S": box[1], "E": box[2], "N": box[3], "W": box[0]}[side]


def _outward(cell: dict) -> tuple[int, int]:
    """The unit vector from a pad cell's centre towards its bond landing."""
    if cell.get("bond_companion"):  # a split pad lands beyond the outer edge
        return 0, -1
    width, height = cell_size(cell)
    centre = cell.get("bond_center_um")
    if not centre:
        raise ChipError(f"pad cell '{cell['name']}' has no bond landing")
    dx = 2 * to_nm(centre[0], cell["name"]) - width
    dy = 2 * to_nm(centre[1], cell["name"]) - height
    if abs(dx) == abs(dy):
        raise ChipError(
            f"pad cell '{cell['name']}': the bond landing does not face one edge"
        )
    if abs(dx) > abs(dy):
        return (1 if dx > 0 else -1), 0
    return 0, (1 if dy > 0 else -1)


def _orientation(outward: tuple[int, int], side: str, mirror: bool) -> str:
    """The orientation, mirrored or not, turning ``outward`` onto ``side``."""
    return next(
        token
        for token, (_, mirrored) in ORIENTATIONS.items()
        if mirrored is mirror and orient_point(*outward, token) == _OUTWARD[side]
    )


def _pad_item(slot: PadSlot, pad: Pad, cell: dict) -> Item:
    size = cell_size(cell)
    outward = _outward(cell)
    orientation = _orientation(outward, slot.side, slot.mirror)
    centre = cell["bond_center_um"]
    bond = (to_nm(centre[0], pad.cell), to_nm(centre[1], pad.cell))
    footprint = orient_box((0, 0, *size), orientation)
    turned = orient_point(*bond, orientation)
    origin = (
        slot.center[0] - (turned[0] - footprint[0]),
        slot.center[1] - (turned[1] - footprint[1]),
    )
    return Item(
        name=slot.name,
        cell=pad.cell,
        kind="pad",
        origin=origin,
        orientation=orientation,
        size=size,
        box=placed_box((0, 0, *size), size, orientation, origin),
        side=slot.side,
    )


def _corners(die: Die, cell: dict, findings: list) -> dict[str, Item]:
    """The die's four corner slots by quadrant, ``SW``/``SE``/``NE``/``NW``."""
    size = cell_size(cell)
    x0, y0, x1, y1 = die.outline
    found: dict[str, Item] = {}
    for slot in die.corner_slots:
        box = placed_box((0, 0, *size), size, slot.orientation, slot.origin)
        quadrant = ("S" if box[1] + box[3] < y0 + y1 else "N") + (
            "W" if box[0] + box[2] < x0 + x1 else "E"
        )
        found[quadrant] = Item(
            slot.name,
            cell["name"],
            "corner",
            slot.origin,
            slot.orientation,
            size,
            box,
        )
    if len(found) != 4:
        findings.append(
            finding(
                "chip.die_corners_missing",
                f"a closed ring needs one corner slot in each quadrant; die "
                f"'{die.name}' covers {', '.join(sorted(found)) or 'none'}",
            )
        )
    return found


def _side_pads(
    die: Die, pads: dict[str, Pad], cells: dict, side: str, direction: int
) -> list[Item]:
    items = [
        _pad_item(slot, pads[slot.name], cells[pads[slot.name].cell])
        for slot in die.pad_slots.values()
        if slot.side == side
    ]
    axis = _axis(side)
    return sorted(items, key=lambda i: direction * (i.box[axis] + i.box[axis + 2]))


def _side_gap(
    frame: Frame, side: str, direction: int, before: Item, after: Item, findings: list
) -> None:
    """Record the gap between two neighbours on ``side``; footprints that
    overlap are a ``chip.die_pad_pitch`` finding."""
    axis = _axis(side)
    low, high = (before, after) if direction > 0 else (after, before)
    lo, hi = low.box[axis + 2], high.box[axis]
    if hi < lo:
        findings.append(
            finding(
                "chip.die_pad_pitch",
                f"side {side}: '{before.name}' and '{after.name}' overlap by "
                f"{um_text(lo - hi)} um; the die's pad pitch is too small for "
                "this I/O library",
                ("slot", before.name),
                ("slot", after.name),
                location_um=um_box(after.box),
            )
        )
    frame.gaps.append(Gap(len(frame.gaps), side, lo, hi))


def ring_frame(
    die: Die, pads: dict[str, Pad], cells: dict, corner_cell: dict
) -> tuple[Frame, list[dict[str, Any]]]:
    """``(frame, findings)``: the fixed cells of the ring in ring order."""
    findings: list[dict[str, Any]] = []
    frame = Frame()
    corners = _corners(die, corner_cell, findings)
    if findings:
        return frame, findings
    library_faces = {_outward(cells[p.cell]) for p in pads.values()}
    if len(library_faces) != 1:
        raise ChipError("the pad cells place their bond landing on different edges")
    outward = library_faces.pop()
    for number, (side, start, direction) in enumerate(_SIDES):
        end = corners[_SIDES[(number + 1) % 4][1]]
        side_pads = _side_pads(die, pads, cells, side, direction)
        edges = {_outer_edge(i.box, side) for i in side_pads}
        if len(edges) > 1:
            findings.append(
                finding(
                    "chip.die_pad_misaligned",
                    f"the pads of side {side} do not share one outer edge "
                    f"({', '.join(um_text(e) for e in sorted(edges))} um)",
                    *(("slot", i.name) for i in side_pads),
                )
            )
        corner_edge = _outer_edge(corners[start].box, side)
        frame.outer[side] = min(edges) if edges else corner_edge
        frame.orientation[side] = _orientation(outward, side, False)
        run = [corners[start], *side_pads, end]
        for before, after in zip(run, run[1:], strict=False):
            frame.fixed.append(before)
            _side_gap(frame, side, direction, before, after, findings)
    return frame, findings


def _greedy(width: int, fillers: list[tuple[str, int]]) -> tuple[list, int]:
    """``([(cell, width), ...], remainder)``, widest filler first."""
    chosen = []
    for name, size in fillers:
        count, width = divmod(width, size)
        chosen += [(name, size)] * count
    return chosen, width


def _gap_cells(
    width: int, fillers: list, breakers: list, broken: bool
) -> tuple[list | None, int]:
    """The ``(cell, width)`` run closing a gap, a breaker first when
    ``broken``; ``(None, remainder)`` when it cannot be closed exactly."""
    if not broken:
        chosen, rest = _greedy(width, fillers)
        return (chosen, 0) if rest == 0 else (None, rest)
    best = None
    for name, size in breakers:
        if size > width:
            continue
        chosen, rest = _greedy(width - size, fillers)
        if rest == 0:
            return [(name, size), *chosen], 0
        best = rest if best is None else min(best, rest)
    return None, width if best is None else best


def _placed_in_gap(
    frame: Frame, gap: Gap, run: list, cells: dict, counters: dict
) -> list[Item]:
    side = gap.side
    direction = next(d for s, _, d in _SIDES if s == side)
    cursor = gap.lo if direction > 0 else gap.hi
    orientation = frame.orientation[side]
    items = []
    for name, width in run:
        size = cell_size(cells[name])
        start = cursor if direction > 0 else cursor - width
        cursor += direction * width
        footprint = orient_box((0, 0, *size), orientation)
        depth = (footprint[3] - footprint[1], footprint[2] - footprint[0])[_axis(side)]
        outer = frame.outer[side]
        across = outer if side in ("S", "W") else outer - depth
        origin = (start, across) if _axis(side) == 0 else (across, start)
        kind = "breaker" if cells[name]["role"] == "breaker" else "filler"
        counters[kind] = counters.get(kind, 0) + 1
        prefix = "BRK" if kind == "breaker" else "FILL"
        items.append(
            Item(
                f"{prefix}_{counters[kind]}",
                name,
                kind,
                origin,
                orientation,
                size,
                placed_box((0, 0, *size), size, orientation, origin),
                side,
            )
        )
    return items


def _gap_box(frame: Frame, gap: Gap) -> Box:
    outer = frame.outer[gap.side]
    if _axis(gap.side) == 0:
        return gap.lo, outer, gap.hi, outer
    return outer, gap.lo, outer, gap.hi


def fill_ring(
    frame: Frame,
    cells: dict,
    filler_order: list[str],
    break_gaps: set[int],
) -> tuple[list[Item], list[dict[str, Any]]]:
    """``(every placed cell in ring order, findings)``. ``break_gaps`` are
    indices of ``frame.gaps`` that take a breaker."""
    fillers = [(name, cell_size(cells[name])[0]) for name in filler_order]
    breakers = sorted(
        (
            (name, cell_size(cell)[0])
            for name, cell in cells.items()
            if cell["role"] == "breaker"
        ),
        key=lambda b: (-b[1], b[0]),
    )
    findings: list[dict[str, Any]] = []
    items: list[Item] = []
    counters: dict[str, int] = {}
    count = len(frame.fixed)
    for gap in frame.gaps:
        before = frame.fixed[gap.index]
        after = frame.fixed[(gap.index + 1) % count]
        items.append(before)
        broken = gap.index in break_gaps
        run, rest = _gap_cells(gap.hi - gap.lo, fillers, breakers, broken)
        if run is None:
            findings.append(
                finding(
                    "chip.ring_gap_not_decomposable",
                    f"side {gap.side}: the gap between '{before.name}' and "
                    f"'{after.name}' is {um_text(gap.hi - gap.lo)} um wide"
                    + (" and takes a breaker" if broken else "")
                    + f"; {um_text(rest)} um remains after the library's cells",
                    ("slot", before.name),
                    ("slot", after.name),
                    location_um=um_box(_gap_box(frame, gap)),
                )
            )
            continue
        items += _placed_in_gap(frame, gap, run, cells, counters)
    return items, findings


__all__ = ["Frame", "Gap", "Item", "cell_size", "fill_ring", "ring_frame"]
