"""A miniature ``gf180mcuD`` install holding the four-cell library
``mini_io``, with real LEF, Liberty and GDS views (issue #11567).

Shared by ``tests/test_io_library*.py`` and ``tests/test_chip_check_cli.py``.
The cells use gf180mcu's real layer numbers so the curated stackup and a copy
of its layer map apply: ``mini__pad`` is a signal pad (landing, two core
terminals, four crossing rails, an ESD sub-cell at depth 2), ``mini__pwr`` a
supply pad whose DVDD landing reaches the DVDD rail's core-edge access and
joins the VDD stripe through one Metal4 strap, ``mini__fill`` a filler and
``mini__brk`` a breaker only VSS crosses.
"""

from __future__ import annotations

from pathlib import Path

import pytest

MET1, VIA1, MET2, VIA2, MET3, VIA3, MET4, VIA4, MET5 = (
    (34, 0),
    (35, 0),
    (36, 0),
    (38, 0),
    (42, 0),
    (40, 0),
    (46, 0),
    (41, 0),
    (81, 0),
)
LABEL = {metal: (metal[0], 10) for metal in (MET1, MET2, MET3, MET4, MET5)}

MAP_FILE_TEXT = """\
Via1    VIA               35 0
Via2    VIA               38 0
Via3    VIA               40 0
Via4    VIA               41 0
Metal1  NET,SPNET,PIN,VIA 34 0
NAME    Metal1/LABEL      34 10
Metal1  PIN               34 10
Metal2  NET,SPNET,PIN,VIA 36 0
NAME    Metal2/LABEL      36 10
Metal2  PIN               36 10
Metal3  NET,SPNET,PIN,VIA 42 0
NAME    Metal3/LABEL      42 10
Metal3  PIN               42 10
Metal4  NET,SPNET,PIN,VIA 46 0
NAME    Metal4/LABEL      46 10
Metal4  PIN               46 10
Metal5  NET,SPNET,PIN,VIA 81 0
NAME    Metal5/LABEL      81 10
Metal5  PIN               81 10
"""

RAILS = {  # rail -> (Metal3 stripe, in the LEF frame)
    "DVSS": (0, 70, 75, 117),
    "DVDD": (0, 118, 75, 229),
    "VSS": (0, 246, 75, 253),
    "VDD": (0, 254, 75, 261),
}


def liberty_text(*cells: str) -> str:
    return (
        'library(mini_io__tt_025C_3v30) {\n  current_unit : "1uA";\n'
        + "".join(cells)
        + "}\n"
    )


def lef_text(
    name: str,
    width: float,
    pins: list[
        tuple[str, str, str, list[tuple[str, tuple[float, float, float, float]]]]
    ],
) -> str:
    out = [
        f"MACRO {name}",
        "  CLASS PAD ;",
        "  ORIGIN 0 0 ;",
        f"  SIZE {width:g} BY 350 ;",
        "  SYMMETRY X Y R90 ;",
        "  SITE GF_IO_Site ;",
    ]
    for pin, direction, use, ports in pins:
        out += [f"  PIN {pin}", f"    DIRECTION {direction} ;", f"    USE {use} ;"]
        for layer, (x0, y0, x1, y1) in ports:
            out += [
                "    PORT",
                f"      LAYER {layer} ;",
                f"      RECT {x0:g} {y0:g} {x1:g} {y1:g} ;",
                "    END",
            ]
        out += [f"  END {pin}"]
    out += [f"END {name}", ""]
    return "\n".join(out)


def rail_pin(
    rail: str, width: float
) -> tuple[str, str, str, list[tuple[str, tuple[float, float, float, float]]]]:
    x0, y0, x1, y1 = RAILS[rail]
    use = "POWER" if rail in ("DVDD", "VDD") else "GROUND"
    return (rail, "INOUT", use, [("Metal3", (0, y0, width, y1))])


def stripe(layout, cell, rail: str, width: float, label_x: float) -> None:
    import klayout.db as kdb

    x0, y0, x1, y1 = RAILS[rail]
    cell.shapes(layout.layer(*MET3)).insert(
        kdb.Box(0, int(y0 * 1000), int(width * 1000), int(y1 * 1000))
    )
    cell.shapes(layout.layer(*LABEL[MET3])).insert(
        kdb.Text(rail, kdb.Vector(int(label_x * 1000), int((y0 + y1) / 2 * 1000)))
    )


def mini_library(root: Path) -> tuple[str, dict]:
    """A fabricated ``gf180mcuD`` install holding ``libs.ref/mini_io``."""
    variant_dir = root / "gf180mcuD"
    lib = variant_dir / "libs.ref" / "mini_io"
    (lib / "lef").mkdir(parents=True)
    (lib / "lib").mkdir()
    (lib / "gds").mkdir()
    (variant_dir / "libs.tech" / "klayout" / "tech").mkdir(parents=True)
    (variant_dir / "libs.tech" / "klayout" / "tech" / "gf180mcu.map").write_text(
        MAP_FILE_TEXT
    )
    (variant_dir / "SOURCES").write_text(
        "open_pdks f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"
    )

    landing = ("Metal5", (7.5, 2.0, 67.5, 62.0))
    lef = {
        "mini__pad": lef_text(
            "mini__pad",
            75,
            [
                ("PAD", "INOUT", "SIGNAL", [landing]),
                ("A", "INPUT", "SIGNAL", [("Metal2", (69.4, 264.31, 69.78, 350))]),
                ("Y", "OUTPUT", "SIGNAL", [("Metal2", (70.86, 319.75, 71.24, 350))]),
                *(rail_pin(r, 75) for r in RAILS),
            ],
        ),
        "mini__pwr": lef_text(
            "mini__pwr",
            75,
            [
                # The fed rail reaches the core edge through a Metal2 stub, as the
                # real dvdd's 91-rectangle DVDD pin does.
                (
                    "DVDD",
                    "INOUT",
                    "POWER",
                    [
                        landing,
                        ("Metal3", RAILS["DVDD"]),
                        ("Metal2", (30, 200, 36, 350)),
                    ],
                ),
                ("DVSS", "INOUT", "GROUND", [("Metal3", RAILS["DVSS"])]),
                ("VSS", "INOUT", "GROUND", [("Metal3", RAILS["VSS"])]),
            ],
        ),
        "mini__fill": lef_text("mini__fill", 10, [rail_pin(r, 10) for r in RAILS]),
        "mini__brk": lef_text(
            "mini__brk", 5, [("VSS", "INOUT", "GROUND", [("Metal3", (0, 246, 5, 253))])]
        ),
        "other__not_described": lef_text("other__not_described", 1, []),
    }
    for name, text in lef.items():
        (lib / "lef" / f"{name}.lef").write_text(text)
    (lib / "lib" / "mini_io__tt_025C_3v30.lib").write_text(
        liberty_text(
            "  cell(mini__pad) { pin(PAD) { drive_current : 24000.000000; } }\n",
            "  cell(mini__pwr) { pin(DVDD) { drive_current : 0; } }\n",
            "  cell(mini__fill) { pin(DVDD) { drive_current : 0; } }\n",
            "  cell(mini__brk) { pin(VSS) { drive_current : 0; } }\n",
        )
    )
    (lib / "lib" / "mini_io__ss_125C_4v50.lib").write_text(liberty_text())

    import klayout.db as kdb

    layout = kdb.Layout()
    layout.dbu = 0.001
    for metal in (MET1, MET2, MET3, MET4, MET5, VIA2, VIA3, VIA4):
        layout.layer(*metal)
    for label in LABEL.values():
        layout.layer(*label)

    def box(cell, layer, x0, y0, x1, y1):
        cell.shapes(layout.find_layer(*layer)).insert(
            kdb.Box(int(x0 * 1000), int(y0 * 1000), int(x1 * 1000), int(y1 * 1000))
        )

    def text(cell, label, name, x, y):
        cell.shapes(layout.find_layer(*label)).insert(
            kdb.Text(name, kdb.Vector(int(x * 1000), int(y * 1000)))
        )

    esd = layout.create_cell("mini_esd")
    box(esd, MET1, 0, 0, 1, 1)
    clamp = layout.create_cell("mini_esd_clamp")
    box(clamp, MET1, 0, 0, 1, 1)
    holder = layout.create_cell("mini_esd_holder")
    holder.insert(kdb.CellInstArray(esd.cell_index(), kdb.Trans()))

    pad = layout.create_cell("mini__pad")
    box(pad, MET5, 7.5, 2, 67.5, 62)
    text(pad, LABEL[MET5], "PAD", 37, 32)
    for pin, (x0, y0, x1, y1) in (
        ("A", (69.4, 264.31, 69.78, 350)),
        ("Y", (70.86, 319.75, 71.24, 350)),
    ):
        box(pad, MET2, x0, y0, x1, y1)
        text(pad, LABEL[MET2], pin, x0, 340)
    for rail in RAILS:
        stripe(layout, pad, rail, 75, 10)
    pad.insert(kdb.CellInstArray(holder.cell_index(), kdb.Trans()))  # ESD at depth 2

    pwr = layout.create_cell("mini__pwr")
    box(pwr, MET5, 7.5, 2, 67.5, 62)
    text(pwr, LABEL[MET5], "DVDD", 37, 32)
    for rail in RAILS:
        stripe(layout, pwr, rail, 75, 10)
    box(
        pwr, MET2, 30, 200, 36, 350
    )  # the DVDD pin's core-edge access, run down into its stripe
    box(pwr, VIA2, 31, 210, 35, 214)  # Metal2 <-> Metal3 (the DVDD stripe)
    box(pwr, MET4, 30, 2, 36, 261)  # one strap over the landing and both stripes
    box(pwr, VIA4, 31, 10, 35, 14)  # Metal5 <-> Metal4
    box(pwr, VIA3, 31, 120, 35, 124)  # Metal4 <-> Metal3 (DVDD stripe)
    box(pwr, VIA3, 31, 255, 35, 259)  # Metal4 <-> Metal3 (VDD stripe)
    pwr.insert(kdb.CellInstArray(clamp.cell_index(), kdb.Trans()))

    fill = layout.create_cell("mini__fill")
    for rail in RAILS:
        stripe(layout, fill, rail, 10, 5)
    brk = layout.create_cell("mini__brk")
    box(brk, MET3, 0, 246, 5, 253)
    text(brk, LABEL[MET3], "VSS", 2, 249)
    layout.create_cell("other__not_described")
    layout.write(str(lib / "gds" / "mini_io.gds"))
    return str(root), {"pwr": pwr, "layout": layout, "lib": lib}


def description(root: str) -> dict:
    return {
        "schema": "klt.io_library/1",
        "name": "mini_io",
        "pdk": {"variant": "gf180mcuD", "root": root},
        "source": {"kind": "pdk_library", "library": "mini_io"},
        "rail_roles": {
            "DVDD": "power",
            "DVSS": "ground",
            "VDD": "power",
            "VSS": "ground",
        },
        "bond_landing": {"layer": "Metal5", "min_side_um": 40},
        "unused_cell": "mini__pad",
        "filler_policy": {"order": ["mini__fill"]},
        "cells": [
            {
                "name": "mini__pad",
                "role": "signal_bidir",
                "pad_terminal": "PAD",
                "core_terminals": ["A", "Y"],
                "modes": {"signal_bidir": {"data_terminal": "A", "ties": {}}},
                "pad_current": {
                    "value": 24,
                    "source": "liberty",
                    "corner": "tt_025C_3v30",
                },
                "esd": {"structures": ["mini_esd"], "rating": None},
            },
            {
                "name": "mini__pwr",
                "role": "power",
                "pad_terminal": "DVDD",
                "feeds": "DVDD",
                "joins": ["DVDD", "VDD"],
                "esd": {"structures": ["mini_esd_clamp"]},
            },
            {"name": "mini__fill", "role": "filler", "esd": {"structures": []}},
            {
                "name": "mini__brk",
                "role": "breaker",
                "breaks": ["DVDD", "DVSS", "VDD"],
                "keeps": ["VSS"],
                "esd": {"structures": []},
            },
        ],
    }


@pytest.fixture()
def mini(tmp_path):
    root, parts = mini_library(tmp_path / "pdk_install")
    return root, parts, description(root)


def codes(result: dict) -> list[str]:
    return [f["code"] for f in result["findings"]]


def one(result: dict, code: str) -> dict:
    hits = [f for f in result["findings"] if f["code"] == code]
    assert len(hits) == 1, (code, codes(result))
    return hits[0]


__all__ = [
    "LABEL",
    "MAP_FILE_TEXT",
    "MET1",
    "MET2",
    "MET3",
    "MET4",
    "MET5",
    "RAILS",
    "VIA1",
    "VIA2",
    "VIA3",
    "VIA4",
    "codes",
    "description",
    "lef_text",
    "liberty_text",
    "mini",
    "mini_library",
    "one",
    "rail_pin",
    "stripe",
]
