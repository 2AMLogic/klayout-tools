"""The ring-capable ``mini_io`` library turned into a split-bondpad one, for
``tests/test_chip_ring_split_pad.py`` (issue #12385).

Each pad cell of ``helpers/chip_ring_fixtures.py`` loses its in-cell Metal5
pad square and gains what the IHP I/O cells have: a narrow Metal5 terminal
on the outer edge (y = 0). A second rectangle of the same pin and layer sits
inside the cell, so selecting the edge access has something to reject. The
bond pad is a separate ``bondpad`` cell -- a Metal5 square with a passivation
opening -- that stands ``OUTSET`` um beyond the outer edge and abuts it. The
die is the ring die grown by ``MARGIN`` on every side to make room for it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers import chip_ring_fixtures
from helpers.io_library_fixtures import MET5
from klayout_tools.chip_ring import run_ring

PAD_CELLS = ("mini__pad", "mini__pwr", "mini__gnd")
#: The edge access, and the other Metal5 rectangle of each pad pin.
STRIP = (5.0, 0.0, 70.0, 3.0)
INNER = (20.0, 80.0, 55.0, 100.0)
NECK = (30.0, 3.0, 40.0, 80.0)
OUTSET = 30.0
PAD_SIDE = 60.0
OPENING_SIDE = 50.0
PASSIV = (37, 0)
#: How far the ring cells stand in from the die edge.
MARGIN = 62.0
#: The landing in the I/O cell frame: the opening, ``OUTSET`` beyond y = 0.
LANDING_UM = [12.5, -55.0, 62.5, -5.0]
CENTRE_UM = [37.5, -30.0]
_LANDING_RECT = "RECT 7.5 2 67.5 62 ;"


def write_companion(
    path: Path,
    *,
    metal: tuple[float, float] = (PAD_SIDE, PAD_SIDE),
    opening: list[tuple[float, float]] | None = None,
    cell: str = "bondpad",
    dbu: float = 0.001,
) -> Path:
    """Write the pad cell: a ``metal`` (width, height) Metal5 rectangle and a
    passivation polygon through ``opening`` (default: the 50 um square; ``[]``
    for none), both centred on the origin."""
    import klayout.db as kdb

    if opening is None:
        half = OPENING_SIDE / 2
        opening = [(-half, -half), (half, -half), (half, half), (-half, half)]
    layout = kdb.Layout()
    layout.dbu = dbu
    pad = layout.create_cell(cell)
    w, h = metal[0] / 2, metal[1] / 2
    pad.shapes(layout.layer(*MET5)).insert(kdb.DBox(-w, -h, w, h))
    passiv = layout.layer(*PASSIV)
    if opening:
        points = [kdb.DPoint(x, y) for x, y in opening]
        pad.shapes(passiv).insert(kdb.DPolygon(points))
    layout.write(str(path))
    return path


def draw_terminals(gds: Path, cells=PAD_CELLS, strip=STRIP) -> None:
    """Replace each cell's Metal5 with the edge terminal ``strip``, the inner
    rectangle and a neck between them."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(gds))
    index = layout.find_layer(*MET5)
    for name in cells:
        shapes = layout.cell(name).shapes(index)
        for shape in [s for s in shapes.each() if not s.is_text()]:
            shapes.erase(shape)
        for x0, y0, x1, y1 in (strip, INNER, (NECK[0], strip[3], NECK[2], NECK[3])):
            shapes.insert(kdb.DBox(x0, y0, x1, y1))
    layout.write(str(gds))


def companion_block(path: Path, **changes) -> dict:
    return {
        "gds_path": str(path),
        "cell": "bondpad",
        "outset_um": OUTSET,
        "opening_layer": list(PASSIV),
        "min_opening_um": OPENING_SIDE,
        **changes,
    }


def split_library(root: Path) -> tuple[str, dict, dict]:
    """``(pdk root, library description, {"lib": ..., "companion": ...})``."""
    pdk_root, library, parts = chip_ring_fixtures.ring_library(root)
    lib = parts["lib"]
    ports = " ".join(
        f"RECT {x0:g} {y0:g} {x1:g} {y1:g} ;" for x0, y0, x1, y1 in (STRIP, INNER)
    )
    for name in PAD_CELLS:
        lef = lib / "lef" / f"{name}.lef"
        text = lef.read_text()
        assert text.count(_LANDING_RECT) == 1
        lef.write_text(text.replace(_LANDING_RECT, ports))
    draw_terminals(lib / "gds" / "mini_io.gds")
    parts["companion"] = write_companion(root / "bondpad.gds")
    library["bond_landing"] = {
        "layer": "Metal5",
        "min_side_um": 3,
        "companion": companion_block(parts["companion"]),
    }
    return pdk_root, library, parts


def split_die(margin: float = MARGIN) -> dict:
    """The ring die grown by ``margin``: the same pads, ``margin`` in from the
    edge, their slot centres ``OUTSET`` beyond the cells."""
    doc = chip_ring_fixtures.die()
    size = chip_ring_fixtures.DIE_UM + 2 * margin
    doc["outline_um"] = [0, 0, size, size]
    near, far = margin - OUTSET, size - margin + OUTSET
    for slot in doc["pad_slots"]:
        x, y = slot["center_um"]
        slot["center_um"] = {
            "S": [x + margin, near],
            "N": [x + margin, far],
            "W": [near, y + margin],
            "E": [far, y + margin],
        }[slot["side"]]
    for corner in doc["corner_slots"]:
        corner["origin_um"] = [v + margin for v in corner["origin_um"]]
    for block in doc["block_slots"]:
        block["outline_um"] = [v + margin for v in block["outline_um"]]
    return doc


@pytest.fixture()
def split_ring(tmp_path, pdk_isolation):
    """``build(die_doc=None, request_doc=None)`` runs ``klt chip ring`` on the
    split-pad library; ``build.library`` may be edited first."""
    # Its own directories, so a test may build the integrated ring beside it.
    root, library, parts = split_library(tmp_path / "split_install")
    counter = []

    def build(die_doc=None, request_doc=None):
        counter.append(None)
        work = tmp_path / f"split{len(counter)}"
        path = chip_ring_fixtures.write_documents(
            work,
            library,
            die_doc or split_die(),
            request_doc or chip_ring_fixtures.request(root),
        )
        return run_ring(str(path), str(work / "out")), work / "out"

    build.root, build.library, build.tmp = root, library, tmp_path
    build.lib, build.companion = parts["lib"], parts["companion"]
    return build


__all__ = [
    "CENTRE_UM",
    "INNER",
    "LANDING_UM",
    "MARGIN",
    "OUTSET",
    "PAD_CELLS",
    "PASSIV",
    "STRIP",
    "companion_block",
    "draw_terminals",
    "split_die",
    "split_library",
    "split_ring",
    "write_companion",
]
