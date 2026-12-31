"""The companion pads of a ring of split bond pads (issue #12385).

``klt chip check`` states where a split pad's companion stands in its I/O
cell's LEF frame (:mod:`klayout_tools.io_library_companion`). This module
carries that into the die: :func:`bond_pads` places one companion per pad
slot, :func:`placement_findings` refuses pads that would short two slots or
leave the die, and :func:`seam_findings` re-reads the written ring stream and
requires the metal under every bond opening to reach the I/O cell's own drawn
metal under its edge access.

A leaf of the ``klt chip`` verb group.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ._layout import load_layout, region
from .chip_model import (
    ORIENTATIONS,
    Box,
    ChipError,
    displacement,
    orient_point,
    placed_box,
    to_nm,
    um_box,
)
from .chip_place import Item
from .io_library_companion import contact_width
from .io_library_description import finding


@dataclass(frozen=True)
class BondPad:
    """One slot's companion pad in die nanometres: where the companion cell's
    origin stands (it shares the I/O cell's orientation) and the box of its
    conductors."""

    item: Item
    cell: str
    position: tuple[int, int]
    extent: Box


def _die_box(item: Item, box_um: list[float]) -> Box:
    """A box in the I/O cell's LEF frame, in die nanometres."""
    x0, y0, x1, y1 = (to_nm(v, item.cell) for v in box_um)
    return placed_box((x0, y0, x1, y1), item.size, item.orientation, item.origin)


def bond_pads(items: list[Item], cells: dict) -> list[BondPad]:
    """The companion pad of every pad slot whose cell has one."""
    pads = []
    for item in items:
        companion = cells[item.cell].get("bond_companion")
        if item.kind != "pad" or not companion:
            continue
        x, y = (to_nm(v, item.cell) for v in companion["position_um"])
        turned = orient_point(x, y, item.orientation)
        base = displacement(item.size, item.orientation, item.origin)
        pads.append(
            BondPad(
                item,
                companion["cell"],
                (base[0] + turned[0], base[1] + turned[1]),
                _die_box(item, companion["extent_um"]),
            )
        )
    return pads


def _overlap(a: Box, b: Box) -> bool:
    """Whether the interiors of two boxes intersect."""
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _touch(a: Box, b: Box) -> bool:
    """Whether two boxes overlap, abut or share a corner."""
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _clash(pad: BondPad, other: Item, how: str) -> dict[str, Any]:
    return finding(
        "chip.die_pad_pitch",
        f"the bond pad of slot '{pad.item.name}' {how} '{other.name}'; the die's "
        "pad pitch is too small for this companion pad",
        ("slot", pad.item.name),
        ("slot", other.name),
        location_um=um_box(pad.extent),
    )


def placement_findings(
    outline: Box, items: list[Item], pads: list[BondPad]
) -> list[dict[str, Any]]:
    """What is wrong with where the companions stand: outside the die outline,
    touching another companion (two package nets on one conductor) or over
    another cell of the ring."""
    findings = []
    for number, pad in enumerate(pads):
        box = pad.extent
        if not (
            outline[0] <= box[0]
            and outline[1] <= box[1]
            and box[2] <= outline[2]
            and box[3] <= outline[3]
        ):
            findings.append(
                finding(
                    "chip.die_pad_outside",
                    f"the bond pad of slot '{pad.item.name}' reaches outside the "
                    "die outline",
                    ("slot", pad.item.name),
                    location_um=um_box(box),
                )
            )
        findings += [
            _clash(pad, other.item, "touches the bond pad of")
            for other in pads[number + 1 :]
            if _touch(box, other.extent)
        ]
        findings += [
            _clash(pad, item, "overlaps the cell")
            for item in items
            if item is not pad.item and _overlap(box, item.box)
        ]
    return findings


class _Stream:
    """The written ring stream, re-read."""

    def __init__(self, path: str, top: str):
        self.layout = load_layout(path, ChipError)
        self.top = self.layout.cell(top)

    def box(self, nm: Box) -> Any:
        import klayout.db as kdb

        return kdb.DBox(*um_box(nm)).to_itype(self.layout.dbu)

    def metal(self, layer: tuple[int, int], window: Box) -> Any:
        """The ring's merged metal on ``layer`` inside ``window``."""
        import klayout.db as kdb

        index = self.layout.find_layer(*layer)
        if index is None:
            return kdb.Region()
        clip = self.box(window)
        near = kdb.Region(self.top.begin_shapes_rec_overlapping(index, clip))
        return (near & kdb.Region(clip)).merged()

    def placement(self, item: Item) -> Any:
        """The instance transform of ``item``'s I/O cell."""
        import klayout.db as kdb

        dx, dy = displacement(item.size, item.orientation, item.origin)
        rotation, mirror = ORIENTATIONS[item.orientation]
        shift = kdb.DVector(dx / 1000, dy / 1000).to_itype(self.layout.dbu)
        return kdb.Trans(rotation, mirror, shift)


def _reaches(stream: _Stream, pad: BondPad, cell: dict, layer: tuple) -> bool:
    """Whether the metal under ``pad``'s opening abuts or overlaps the drawn
    metal of its I/O cell under the edge access."""
    import klayout.db as kdb

    access = _die_box(pad.item, cell["edge_access_um"])
    window = (
        min(access[0], pad.extent[0]),
        min(access[1], pad.extent[1]),
        max(access[2], pad.extent[2]),
        max(access[3], pad.extent[3]),
    )
    landing = stream.box(_die_box(pad.item, cell["bond_landing_um"]))
    under_opening = stream.metal(layer, window).interacting(kdb.Region(landing))
    # Both are compared in the I/O cell's frame, where the edge runs along x.
    local = under_opening.transformed(stream.placement(pad.item).inverted())
    terminal = kdb.DBox(*cell["edge_access_um"]).to_itype(stream.layout.dbu)
    drawn = region(stream.layout, stream.layout.cell(pad.item.cell), layer)
    needed = cell["bond_companion"]["min_contact_um"]
    width = contact_width(local, drawn & kdb.Region(terminal))
    return width >= round(needed / stream.layout.dbu)


def seam_findings(
    path: str, top: str, pads: list[BondPad], cells: dict, layers: dict
) -> list[dict[str, Any]]:
    """The broken seams of the written ring stream. ``layers`` is the PDK
    conductor model by LEF layer name."""
    if not pads:
        return []
    stream = _Stream(path, top)
    findings = []
    for pad in pads:
        cell = cells[pad.item.cell]
        layer = cell["bond_layer"]
        if _reaches(stream, pad, cell, layers[layer].drawing):
            continue
        findings.append(
            finding(
                "chip.bond_seam_open",
                f"slot '{pad.item.name}': the {layer} metal under the bond opening "
                f"of '{pad.cell}' does not reach the drawn metal of cell "
                f"'{pad.item.cell}' under its edge access",
                ("slot", pad.item.name),
                ("cell", pad.item.cell),
                location_um=um_box(_die_box(pad.item, cell["edge_access_um"])),
            )
        )
    return findings


__all__ = ["BondPad", "bond_pads", "placement_findings", "seam_findings"]
