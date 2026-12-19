"""Shared fixtures for the ``klt economy --device-classes`` tests (issue #8990).

Used by ``tests/test_economy_device_classes.py`` (what the six classes
hold) and ``tests/test_economy_device_classes_cli.py`` (the flag, map and
output contract). Test-scoped, not shipped (see ``helpers/__init__.py``).

Layouts are drawn with ``klayout.db`` at 1 nm dbu, after
``tests/test_economy.py``'s convention, either on two arbitrary conductor
levels (``ARBITRARY``) or on sky130's own layer numbers (``SKY130``); the
tests hand-compute every expected area beside the geometry that produces it.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb

from klayout_tools.cli import main

DBU_UM = 0.001

#: The reported classes, in output order.
CLASS_ORDER = ("mos", "resistor", "capacitor", "tap", "routing", "spacing")

#: Layer roles, in the order the layer tuples below spell them: active, poly,
#: tap, met1, the capacitor's lower plate, a resistor-ID mark, a MiM
#: top-plate mark and a salicide-block mark.
ACTIVE, POLY, TAP, MET1, PLATE, RES, CAP, SAB = range(8)


def layers(*pairs: str) -> tuple:
    return tuple(tuple(int(v) for v in pair.split("/")) for pair in pairs)


#: The issue's "any two conductor levels" (poly, met1), tap on the active
#: layer.
ARBITRARY = layers("1/0", "2/0", "1/0", "3/0", "3/0", "4/0", "5/0", "6/0")
#: The same drawing on sky130 layers: diff, poly, tap.drawing, met1, met3
#: (the deck's MiM bottom plate), poly.res, capm -- and nwell, a
#: non-conductor, standing in for the salicide block.
SKY130 = layers("65/20", "66/20", "65/44", "68/20", "70/20", "66/13", "89/44", "64/20")

#: A ninth layer role, 7/0, for the tests that need a deck-style tap layer
#: of its own after the eight ``ARBITRARY`` roles.
TAPMARK = len(ARBITRARY)
TAPPED = ARBITRARY + layers("7/0")

#: The issue's reproduction: (role, x0, y0, x1, y1) in um at 1 nm dbu. The
#: gate reaches y = -1 and the field wire y = 31, so the bbox is
#: (0,-1)-(100,31): 100 x 32 = 3 200 um2.
REPRO = (
    (ACTIVE, 0, 0, 10, 2),  # MOS diffusion, source/drain included
    (POLY, 4, -1, 6, 3),  # its gate; 4 um2 of it lie over the diffusion
    (TAP, 20, 0, 30, 2),  # diffusion with nothing over it
    (POLY, 40, 0, 42, 20),  # resistor body
    (RES, 40, 0, 42, 20),  # carrying its mark on the same rectangle
    (SAB, 39.75, 0, 42.25, 20),  # inside a salicide block: 50 um2, no class
    (PLATE, 70, 0, 80, 10),  # MiM lower plate
    (CAP, 70, 0, 80, 10),  # under its top-plate mark
    (MET1, 0, 30, 100, 31),  # field wire
    (MET1, 0, 0, 10, 2),  # over the MOS: the device, not routing
)

REPRO_MAP = {
    "active": "1/0",
    "poly": "2/0",
    "conductors": ["3/0"],
    "resistors": [{"body": "2/0", "marker": "4/0"}],
    "capacitors": [{"top_plate": "5/0", "bottom_plate": "3/0"}],
}

#: ``--deck sky130``'s recognition layers for the same drawing, as a map.
SKY130_MAP = {
    "active": "65/20",
    "poly": "66/20",
    "tap": "65/44",
    "conductors": ["67/20", "68/20", "66/44"],
    "resistors": [{"body": "66/20", "marker": "66/13", "excludes": ["65/20"]}],
    "capacitors": [{"top_plate": "89/44", "bottom_plate": "70/20"}],
}

#: um^2. ``spacing`` is 3 200 - 284 = 2 916: the issue's 2 906 is a slip (its
#: own classes add up to 3 190, not the 3 200 it states).
ORACLE = {
    "mos": 20.0,  # the whole gated diffusion
    "resistor": 40.0,  # 2 x 20 of marked gate, not the 50 um2 salicide block
    "capacitor": 100.0,  # the 10 x 10 plate under the top-plate mark
    "tap": 20.0,  # diffusion with no gate over it, outside any device
    "routing": 104.0,  # field wire 100 + the gate's 4 um2 field overhang
    "spacing": 2916.0,
}

#: A minimal valid map.
BARE = {"active": "1/0", "poly": "2/0", "conductors": []}

#: The top-level keys of an economy report asked for none of its optional
#: blocks; ``--device-classes`` must not add one without the flag.
BASE_REPORT_KEYS = frozenset(
    {
        "schema_version",
        "file",
        "top",
        "dbu_um",
        "bbox_um",
        "bbox_area_um2",
        "bbox_area_mm2",
        "aspect_ratio",
        "drawn_area_um2",
        "utilization",
        "tight_bbox_um",
        "tight_bbox_area_um2",
        "bbox_tightness",
        "dead_margins_um",
        "whitespace_area_um2",
        "whitespace_fraction",
        "whitespace_grid",
        "largest_empty_regions",
        "empty_region_count",
        "cells",
        "row_utilization",
        "annotation_layers_excluded",
        "content_layers",
        "provenance",
    }
)


def partition(**areas: float) -> dict:
    """A full ``classes`` dict: the named areas, every other class ``0.0``."""
    return {name: areas.get(name, 0.0) for name in CLASS_ORDER}


def draw(top: kdb.Cell, layer_roles: tuple, *shapes: tuple) -> None:
    """Insert ``shapes`` as (role, x0, y0, x1, y1) boxes, um at 1 nm dbu."""
    for role, x0, y0, x1, y1 in shapes:
        box = kdb.Box(*(round(v / DBU_UM) for v in (x0, y0, x1, y1)))
        top.shapes(top.layout().layer(*layer_roles[role])).insert(box)


def layout(layer_roles: tuple, *shapes: tuple) -> kdb.Layout:
    """A one-cell layout ``LEAF`` holding ``shapes``."""
    klayout = kdb.Layout()
    draw(klayout.create_cell("LEAF"), layer_roles, *shapes)
    return klayout


def hierarchy(layer_roles: tuple, *shapes: tuple) -> kdb.Layout:
    """``shapes`` in a leaf cell, placed twice 60 um apart under ``TOP``."""
    klayout = kdb.Layout()
    leaf = klayout.create_cell("LEAF")
    draw(leaf, layer_roles, *shapes)
    top = klayout.create_cell("TOP")
    top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
    top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans(60000, 0)))
    return klayout


def write_map(tmp_path: Path, data: object, name: str = "map.json") -> Path:
    path = tmp_path / name
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


def run_economy(gds: Path, capsys, *extra: str) -> tuple[int, dict]:
    """``(exit code, parsed stdout -- stderr on error)`` of ``klt economy``."""
    rc = main(["economy", str(gds), "--format", "json", *extra])
    captured = capsys.readouterr()
    return rc, json.loads(captured.out or captured.err)


def block_via_map(tmp_path, gds, capsys, data: object) -> tuple[int, dict]:
    """``(exit code, device_classes block -- the error object on failure)``
    through map ``data``; ``None`` names a map file that does not exist."""
    path = tmp_path / "missing.json" if data is None else write_map(tmp_path, data)
    rc, payload = run_economy(
        gds, capsys, "--device-classes", "--device-class-map", str(path)
    )
    if rc == 0:
        assert payload["device_classes"]["source"] == str(path)
        return rc, payload["device_classes"]
    return rc, payload["error"]


def classes_through(tmp_path, capsys, data: object, *shapes: tuple) -> dict:
    """``classes`` of the partition of ``shapes`` (``ARBITRARY`` layers)
    through map ``data``."""
    gds = tmp_path / "cell.gds"
    layout(ARBITRARY, *shapes).write(str(gds))
    rc, block = block_via_map(tmp_path, gds, capsys, data)
    assert rc == 0
    return block["classes"]


def flat_region(gds: Path, layer: tuple[int, int]) -> kdb.Region:
    """The flattened, merged ``layer`` under the file's one top cell
    (merged, because a ``Region`` built from an iterator is lazy and would
    read nothing once the layout is gone)."""
    klayout = kdb.Layout()
    klayout.read(str(gds))
    cell = klayout.top_cell()
    return kdb.Region(cell.begin_shapes_rec(klayout.layer(*layer))).merged()


def um2(region: kdb.Region) -> float:
    return region.area() * DBU_UM * DBU_UM
