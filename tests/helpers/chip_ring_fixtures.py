"""A die, a chip request and a ring-capable extension of the fabricated
``mini_io`` library, for ``tests/test_chip_ring*.py`` (issue #11568).

``mini_library`` (``helpers/io_library_fixtures.py``) has a signal pad, a power
pad, a 10 um filler and a breaker. A closed ring also needs a ground pad
(``mini__gnd``, DVSS joined to VSS), a corner (``mini__cor``, every rail as a
quarter ring) and a 5 um filler. The die is 985 um square with three pad slots
a side and 15 um gaps: a filler of each width, or a breaker and a 10 um one.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.io_library_fixtures import (
    MET2,
    MET3,
    MET4,
    MET5,
    RAILS,
    VIA2,
    VIA3,
    VIA4,
    description,
    lef_text,
    mini_library,
    rail_pin,
    stripe,
)
from klayout_tools.chip_ring import run_ring

DIE_UM = 985.0
PITCH_CENTRES = (402.5, 492.5, 582.5)


def _box(kdb, layout, cell, layer, x0, y0, x1, y1) -> None:
    cell.shapes(layout.layer(*layer)).insert(
        kdb.Box(int(x0 * 1000), int(y0 * 1000), int(x1 * 1000), int(y1 * 1000))
    )


def _corner_lef() -> str:
    pins = []
    for rail, (_, y0, _, y1) in RAILS.items():
        use = "POWER" if rail in ("DVDD", "VDD") else "GROUND"
        pins.append(
            (
                rail,
                "INOUT",
                use,
                [("Metal3", (349, y0, 350, y1)), ("Metal3", (y0, 349, y1, 350))],
            )
        )
    return lef_text("mini__cor", 350, pins)


def _ground_lef() -> str:
    landing = ("Metal5", (7.5, 2.0, 67.5, 62.0))
    stub = ("Metal2", (30, 100, 36, 350))
    return lef_text(
        "mini__gnd",
        75,
        [
            ("DVSS", "INOUT", "GROUND", [landing, ("Metal3", RAILS["DVSS"]), stub]),
            ("DVDD", "INOUT", "POWER", [("Metal3", RAILS["DVDD"])]),
            ("VDD", "INOUT", "POWER", [("Metal3", RAILS["VDD"])]),
        ],
    )


def ring_library(root: Path) -> tuple[str, dict, dict]:
    """``(pdk root, library description, {"lib": directory})``."""
    import klayout.db as kdb

    pdk_root, parts = mini_library(root)
    lib = parts["lib"]
    (lib / "lef" / "mini__cor.lef").write_text(_corner_lef())
    (lib / "lef" / "mini__gnd.lef").write_text(_ground_lef())
    (lib / "lef" / "mini__fill5.lef").write_text(
        lef_text("mini__fill5", 5, [rail_pin(r, 5) for r in RAILS])
    )

    layout = kdb.Layout()
    layout.read(str(lib / "gds" / "mini_io.gds"))
    corner = layout.create_cell("mini__cor")
    for rail, (_, y0, _, y1) in RAILS.items():
        _box(kdb, layout, corner, MET3, y0, y0, 350, y1)
        _box(kdb, layout, corner, MET3, y0, y0, y1, 350)
        corner.shapes(layout.layer(MET3[0], 10)).insert(
            kdb.Text(rail, kdb.Vector(340 * 1000, int((y0 + y1) / 2 * 1000)))
        )
    fill5 = layout.create_cell("mini__fill5")
    for rail in RAILS:
        stripe(layout, fill5, rail, 5, 2)
    ground = layout.create_cell("mini__gnd")
    for rail in RAILS:
        stripe(layout, ground, rail, 75, 10)
    _box(kdb, layout, ground, MET5, 7.5, 2, 67.5, 62)
    ground.shapes(layout.layer(MET5[0], 10)).insert(
        kdb.Text("DVSS", kdb.Vector(37000, 32000))
    )
    _box(kdb, layout, ground, MET2, 30, 100, 36, 350)
    _box(kdb, layout, ground, VIA2, 31, 105, 35, 109)
    _box(kdb, layout, ground, MET4, 30, 2, 36, 253)  # landing, DVSS and VSS
    _box(kdb, layout, ground, VIA4, 31, 10, 35, 14)
    _box(kdb, layout, ground, VIA3, 31, 80, 35, 84)
    _box(kdb, layout, ground, VIA3, 31, 247, 35, 251)
    layout.write(str(lib / "gds" / "mini_io.gds"))

    library = description(pdk_root)
    library["filler_policy"] = {"order": ["mini__fill", "mini__fill5"]}
    library["cells"] += [
        {
            "name": "mini__gnd",
            "role": "ground",
            "pad_terminal": "DVSS",
            "feeds": "DVSS",
            "joins": ["DVSS", "VSS"],
            "esd": {"structures": []},
        },
        {"name": "mini__cor", "role": "corner", "esd": {"structures": []}},
        {"name": "mini__fill5", "role": "filler", "esd": {"structures": []}},
    ]
    return pdk_root, library, {"lib": lib}


def die() -> dict:
    far = DIE_UM - 32
    slots = []
    for side, centre in (
        ("S", lambda a: [a, 32]),
        ("E", lambda a: [far, a]),
        ("N", lambda a: [a, far]),
        ("W", lambda a: [32, a]),
    ):
        slots += [
            {"name": f"{side}0{i}", "side": side, "center_um": centre(a)}
            for i, a in enumerate(PITCH_CENTRES, start=1)
        ]
    edge = DIE_UM - 350
    return {
        "schema": "klt.chip.die/1",
        "name": "mini_die",
        "outline_um": [0, 0, DIE_UM, DIE_UM],
        "grid_um": 0.005,
        "pad_slots": slots,
        "corner_slots": [
            {"name": "CSW", "origin_um": [0, 0], "orientation": "N"},
            {"name": "CSE", "origin_um": [edge, 0], "orientation": "W"},
            {"name": "CNE", "origin_um": [edge, edge], "orientation": "S"},
            {"name": "CNW", "origin_um": [0, edge], "orientation": "E"},
        ],
        "block_slots": [
            {
                "name": "A",
                "outline_um": [360, 360, 480, 480],
                "pad_slots": ["W01", "W02", "W03"],
            },
            {
                "name": "B",
                "outline_um": [460, 360, 600, 480],
                "pad_slots": ["W02", "S01"],
            },
            {
                "name": "C",
                "outline_um": [500, 500, 620, 620],
                "pad_slots": ["E01", "E02", "E03"],
            },
        ],
    }


def request(root: str) -> dict:
    """A five-pin request on slot A: two supplies and three signal pads, one
    of them outside the slot."""
    return {
        "schema": "klt.chip.request/1",
        "name": "mini_chip",
        "pdk": {"variant": "gf180mcuD", "root": root},
        "die": {"path": "die.json"},
        "io_library": {"path": "library.json"},
        "power_domains": [
            {
                "name": "core",
                "supplies": [
                    {"rail": "DVDD", "net": "vdd"},
                    {"rail": "DVSS", "net": "vss"},
                ],
                "pads": [
                    {"slot": "W01", "cell": "mini__pwr", "rail": "DVDD"},
                    {"slot": "W02", "cell": "mini__gnd", "rail": "DVSS"},
                ],
            }
        ],
        "blocks": [
            {"id": "dut", "slot": "A", "domain": "core", "supplies": {"vdd": "vdd"}}
        ],
        "pads": [
            {
                "slot": "W03",
                "io_type": "signal_bidir",
                "net": "sig",
                "connects": {"block": "dut", "pin": "io"},
            }
        ],
    }


def write_documents(
    directory: Path, library: dict, die_doc: dict, request_doc: dict
) -> Path:
    """Write the three documents and return the request's path."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "library.json").write_text(json.dumps(library))
    (directory / "die.json").write_text(json.dumps(die_doc))
    path = directory / "request.json"
    path.write_text(json.dumps(request_doc))
    return path


@pytest.fixture()
def ring(tmp_path, pdk_isolation):
    """``build(die_doc=None, request_doc=None)`` runs the stage on the mini
    library and returns ``(report, output directory)``. A test module imports
    ``pdk_isolation`` beside it."""
    root, library, parts = ring_library(tmp_path / "pdk_install")
    counter = []

    def build(die_doc=None, request_doc=None):
        counter.append(None)
        work = tmp_path / f"work{len(counter)}"
        path = write_documents(
            work, library, die_doc or die(), request_doc or request(root)
        )
        return run_ring(str(path), str(work / "out")), work / "out"

    build.root, build.lib, build.library = root, parts["lib"], library
    return build


def codes(report: dict) -> list[str]:
    """The finding codes of an envelope, in order."""
    return [f["code"] for f in report["findings"]]


__all__ = [
    "DIE_UM",
    "PITCH_CENTRES",
    "codes",
    "die",
    "request",
    "ring",
    "ring_library",
    "write_documents",
]
