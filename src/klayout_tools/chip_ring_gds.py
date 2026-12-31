"""The ring stream and the two checks ``klt chip ring`` runs on it (issue
#11568, design note section 6.2).

:func:`write_ring_gds` builds ``<name>_padring`` from the library stream with
``klayout.db``. :func:`ring_findings` then verifies the metal itself, through
the engines of ``klt seam-check`` (every rail stripe continuous along each
side, between breaks) and ``klt ring-check`` (every stripe of a rail no breaker
cuts is one closed annulus, checked on a scratch stream holding that stripe
alone). The stripes are the rail pins' LEF rectangles on
the widest filler's side edge, so no foundry dimension is assumed.

A leaf of the ``klt chip`` verb group.
"""

from __future__ import annotations

import os
import tempfile
from typing import Any

from ._layout import load_layout, write_layout
from .chip_companion import BondPad
from .chip_model import (
    ORIENTATIONS,
    Box,
    ChipError,
    displacement,
    placed_box,
    to_nm,
    um,
)
from .chip_place import Frame, Item, cell_size
from .io_library_description import finding
from .io_library_shapes import pin_shapes
from .ring_check import run_ring_check
from .seam_check import run_seam_check

#: How far a side's seam bands reach into the corner cells they abut.
_CORNER_REACH_NM = 500
#: Each edge of a seam band is inset by this much: a foundry corner cell may
#: draw a stripe a grid step narrower than the pads do (``gf180mcu_fd_io``'s
#: by 5 nm), which narrows the rail without cutting it.
_STRIPE_INSET_NM = 10

#: ``{rail: [(lef layer, y0, y1), ...]}`` in the cell frame, nanometres.
Stripes = dict[str, list[tuple[str, int, int]]]


def rail_stripes(lef_paths: tuple[str, ...], cell: str, rails: list[str]) -> Stripes:
    """The rail stripes ``cell`` carries to its left side edge, from its LEF."""
    shapes: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for path in lef_paths:
        with open(path, encoding="utf-8", errors="replace") as handle:
            shapes.update(pin_shapes(handle.read()))
    stripes: Stripes = {}
    for rail in rails:
        found = {
            (s["layer"], to_nm(s["bbox_um"][1], cell), to_nm(s["bbox_um"][3], cell))
            for s in shapes.get(cell, {}).get(rail, [])
            if s["bbox_um"][0] <= 0
        }
        if not found:
            raise ChipError(
                f"filler cell '{cell}' has no LEF rectangle for rail {rail} on "
                "its side edge, so the ring's continuity cannot be checked"
            )
        stripes[rail] = sorted(found)
    return stripes


def _companion_cells(
    layout: Any, library_gds: str, pads: list[BondPad], streams: dict[str, str]
) -> dict[str, Any]:
    """The companion cells of ``pads`` in ``layout`` by name, each copied from
    its stream unless that is the library stream itself."""
    cells = {}
    for name in sorted({pad.cell for pad in pads}):
        if os.path.samefile(streams[name], library_gds):
            cells[name] = layout.cell(name)
            continue
        source = load_layout(streams[name], ChipError)
        cells[name] = layout.create_cell(name)
        cells[name].copy_tree(source.cell(name))
    return cells


def write_ring_gds(
    library_gds: str,
    top: str,
    items: list[Item],
    path: str,
    pads: list[BondPad],
    streams: dict[str, str],
) -> None:
    """Write ``top``, one instance of a library cell per item and one of its
    companion cell per split pad in ``pads``, to ``path``. ``streams`` names
    each companion cell's file."""
    import klayout.db as kdb

    layout = load_layout(library_gds, ChipError)
    if layout.cell(top) is not None:
        raise ChipError(f"the library stream already has a cell named '{top}'")
    per_nm = 0.001 / layout.dbu

    def units(nm: int) -> int:
        value = nm * per_nm
        if abs(value - round(value)) > 1e-6:
            raise ChipError(
                f"{um(nm)} um is off the library database unit {layout.dbu} um"
            )
        return round(value)

    cells = {name: layout.cell(name) for name in {item.cell for item in items}}
    missing = sorted(name for name, cell in cells.items() if cell is None)
    if missing:
        raise ChipError(f"the library stream lacks cell(s): {', '.join(missing)}")
    companions = _companion_cells(layout, library_gds, pads, streams)
    if layout.cell(top) is not None:
        raise ChipError(f"a companion stream already has a cell named '{top}'")
    ring = layout.create_cell(top)
    for pad in pads:
        rotation, mirror = ORIENTATIONS[pad.item.orientation]
        x, y = pad.position
        ring.insert(
            kdb.CellInstArray(
                companions[pad.cell].cell_index(),
                kdb.Trans(rotation, mirror, units(x), units(y)),
            )
        )
    for item in items:
        dx, dy = displacement(item.size, item.orientation, item.origin)
        rotation, mirror = ORIENTATIONS[item.orientation]
        ring.insert(
            kdb.CellInstArray(
                cells[item.cell].cell_index(),
                kdb.Trans(rotation, mirror, units(dx), units(dy)),
            )
        )
    while True:
        spare = [c for c in layout.top_cells() if c.name != top]
        if not spare:
            break
        layout.prune_cell(spare[0].cell_index(), -1)
    write_layout(layout, path, ChipError)


def _across(frame: Frame, side: str, size: tuple, y0: int, y1: int) -> tuple:
    """A stripe's ``(low, high)`` die coordinates across ``side``, for a cell
    of ``size`` flush with the side's outer edge."""
    orientation = frame.orientation[side]
    box = placed_box((0, y0, size[0], y1), size, orientation, (0, 0))
    footprint = placed_box((0, 0, *size), size, orientation, (0, 0))
    axis = 1 if side in ("S", "N") else 0
    outer = frame.outer[side]
    edge = footprint[axis] if side in ("S", "W") else footprint[axis + 2]
    return outer + box[axis] - edge, outer + box[axis + 2] - edge


def _sides(items: list[Item]) -> list[tuple[str, list[Item]]]:
    """``(side, its ring items with both corners)``. The ring starts at the
    south-west corner, so the corners bound S, E, N and W in that order."""
    corners = [i for i, item in enumerate(items) if item.kind == "corner"]
    ends = corners[1:] + [len(items) + corners[0]]
    return [
        (side, [items[k % len(items)] for k in range(start, end + 1)])
        for side, start, end in zip("SENW", corners, ends, strict=True)
    ]


def _runs(side: str, run: list[Item], cells: dict, rail: str) -> list[tuple]:
    """``(low, high)`` along ``side`` of every stretch of ``rail`` between the
    breakers that cut it, reaching a little into the two corners."""
    axis = 0 if side in ("S", "N") else 1
    ascending = side in ("S", "E")
    stretches: list[list[tuple[int, int]]] = [[]]
    for position, item in enumerate(run):
        low, high = item.box[axis], item.box[axis + 2]
        if item.kind == "corner":
            if (position == 0) == ascending:
                low = high - _CORNER_REACH_NM
            else:
                high = low + _CORNER_REACH_NM
        if item.kind == "breaker" and rail in cells[item.cell].get("breaks", ()):
            stretches.append([])
        else:
            stretches[-1].append((low, high))
    return [(min(a for a, _ in s), max(b for _, b in s)) for s in stretches if s]


def seam_bands(
    frame: Frame, items: list[Item], cells: dict, stripes: Stripes, size: tuple
) -> dict[tuple[str, str], list[Box]]:
    """``{(side, lef layer): bands}`` that must each be one solid conductor."""
    bands: dict[tuple[str, str], list[Box]] = {}
    for side, run in _sides(items):
        for rail, rail_bands in stripes.items():
            stretches = _runs(side, run, cells, rail)
            for layer, y0, y1 in rail_bands:
                low, high = _across(
                    frame, side, size, y0 + _STRIPE_INSET_NM, y1 - _STRIPE_INSET_NM
                )
                for start, end in stretches:
                    box = (
                        (start, low, end, high)
                        if side in ("S", "N")
                        else (low, start, high, end)
                    )
                    bands.setdefault((side, layer), []).append(box)
    return bands


def _kept_rails(cells: dict, rail_roles: dict) -> list[str]:
    """The rails that run the whole ring: those every breaker keeps, or the
    ground rails of a library with no breaker."""
    breakers = [c for c in cells.values() if c["role"] == "breaker"]
    return [
        rail
        for rail, role in rail_roles.items()
        if (
            all(rail in c.get("keeps", ()) for c in breakers)
            if breakers
            else role == "ground"
        )
    ]


def _location(bbox: dict, dbu: float) -> list[float]:
    return [round(bbox[k] * dbu, 6) for k in ("left", "bottom", "right", "top")]


def _layer(layers: dict, name: str) -> tuple[int, int]:
    conductor = layers.get(name)
    if conductor is None:
        raise ChipError(f"rail layer '{name}' is not a conductor of the PDK stackup")
    return conductor.drawing


def _window_and_probes(
    frame: Frame, items: list[Item], size: tuple, y0: int, y1: int
) -> tuple[Box, list[Box]]:
    """The die window of one stripe and a probe along each straight side of it,
    on the stripe's middle line between the two corners."""
    across = {side: _across(frame, side, size, y0, y1) for side in "SENW"}
    window = (across["W"][0], across["S"][0], across["E"][1], across["N"][1])
    probes = []
    for side, run in _sides(items):
        axis = 0 if side in ("S", "N") else 1
        first, last = run[0].box, run[-1].box
        start = min(first[axis + 2], last[axis + 2])
        end = max(first[axis], last[axis])
        middle = sum(across[side]) // 2
        probes.append(
            (start, middle, end, middle + 1)
            if axis == 0
            else (middle, start, middle + 1, end)
        )
    return window, probes


class _Scratch:
    """A scratch stream of named cells, each one layer's metal of the ring
    stream inside a window: the check engines then work on the few shapes they
    are asked about rather than on the whole flattened ring."""

    def __init__(self, path: str, top: str, layers: dict):
        import klayout.db as kdb

        self.source = load_layout(path, ChipError)
        self.top = self.source.cell(top)
        self.layers = layers
        self.layout = kdb.Layout()
        self.layout.dbu = self.source.dbu
        self.flat: dict[tuple[int, int], Any] = {}

    def box(self, nm: Box) -> Any:
        import klayout.db as kdb

        per_nm = 0.001 / self.source.dbu
        return kdb.Box(*(round(v * per_nm) for v in nm))

    def metal(self, layer: tuple[int, int], window: Box) -> Any:
        import klayout.db as kdb

        if layer not in self.flat:
            index = self.source.find_layer(*layer)
            self.flat[layer] = kdb.Region()
            if index is not None:
                self.flat[layer] = kdb.Region(self.top.begin_shapes_rec(index))
        return (self.flat[layer] & kdb.Region(self.box(window))).merged()

    def add(self, cell: str, layer: tuple[int, int], region: Any) -> None:
        target = self.layout.cell(cell) or self.layout.create_cell(cell)
        target.shapes(self.layout.layer(*layer)).insert(region)


def _isolate_stripes(
    scratch: _Scratch, frame: Frame, items: list[Item], stripes: Stripes, size: tuple
) -> list[tuple[str, str, int, int, tuple]]:
    """One scratch cell per rail stripe, holding the metal in that stripe's
    window that touches its straight sides -- the chamfered corners of the
    neighbouring stripes reach into the window but not to a side. Returns
    ``[(cell, rail, y0, y1, gds layer)]``."""
    import klayout.db as kdb

    cells: list[tuple[str, str, int, int, tuple]] = []
    for rail, rail_bands in stripes.items():
        for name, y0, y1 in rail_bands:
            layer = _layer(scratch.layers, name)
            window, probes = _window_and_probes(frame, items, size, y0, y1)
            sides = kdb.Region()
            for probe in probes:
                sides.insert(scratch.box(probe))
            cell = f"stripe_{len(cells)}"
            scratch.add(cell, layer, scratch.metal(layer, window).interacting(sides))
            cells.append((cell, rail, y0, y1, layer))
    return cells


def _side_cells(
    scratch: _Scratch, bands: dict
) -> list[tuple[str, str, tuple, list[Box]]]:
    """One scratch cell per side and layer, the metal under that side's seam
    bands. Returns ``[(cell, lef layer, gds layer, bands)]``."""
    cells = []
    for (side, name), boxes in sorted(bands.items()):
        layer = _layer(scratch.layers, name)
        window = (
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
        )
        cell = f"side_{side}_{name}"
        scratch.add(cell, layer, scratch.metal(layer, window))
        cells.append((cell, name, layer, boxes))
    return cells


def _seam_findings(path: str, top: str, cells: list) -> list[dict]:
    findings = []
    for cell, name, layer, boxes in cells:
        report = run_seam_check(
            path,
            layer=layer,
            bands_um=[(um(a), um(b), um(c), um(d)) for a, b, c, d in boxes],
            top=cell,
        )
        for violation in report["violations"]:
            findings.append(
                finding(
                    "chip.ring_seam_discontinuity",
                    f"a rail stripe on {name} is not continuous: "
                    f"{violation['description']}",
                    ("cell", top),
                    location_um=_location(violation["bbox"], report["dbu_um"]),
                )
            )
    return findings


def _annulus_findings(path: str, cells: list) -> list[dict]:
    findings = []
    for cell, rail, y0, y1, layer in cells:
        report = run_ring_check(path, [layer], top=cell)
        if report["status"] == "continuous":
            continue
        first = report["violations"][0]
        findings.append(
            finding(
                "chip.ring_not_closed",
                f"the {rail} stripe at {um(y0)}..{um(y1)} um on layer "
                f"{layer[0]}/{layer[1]} is not one closed annulus: "
                f"{first['description']}",
                ("net", rail),
                location_um=_location(first["bbox"], report["dbu_um"]),
            )
        )
    return findings


def ring_findings(
    path: str,
    top: str,
    frame: Frame,
    items: list[Item],
    cells: dict,
    stripes: Stripes,
    stripe_cell: str,
    rail_roles: dict,
    layers: dict,
) -> list[dict[str, Any]]:
    """The seam and annulus findings of the written ring stream. ``layers`` is
    the PDK conductor model by LEF layer name."""
    size = cell_size(cells[stripe_cell])
    bands = seam_bands(frame, items, cells, stripes, size)
    kept = {rail: stripes[rail] for rail in _kept_rails(cells, rail_roles)}
    scratch = _Scratch(path, top, layers)
    sides = _side_cells(scratch, bands)
    rings = _isolate_stripes(scratch, frame, items, kept, size)
    with tempfile.TemporaryDirectory(prefix="klt-chip-ring-") as directory:
        stream = os.path.join(directory, "rails.gds")
        write_layout(scratch.layout, stream, ChipError)
        return _seam_findings(stream, top, sides) + _annulus_findings(stream, rings)


__all__ = ["Stripes", "rail_stripes", "ring_findings", "seam_bands", "write_ring_gds"]
