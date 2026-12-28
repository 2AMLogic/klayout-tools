"""Foundry ``inv_1`` + tap-cell controls for the flat substrate body-pin
check (issue #8325).

The companion of ``test_abstract_substrate_body_pins.py``: the same
``klt lvs`` substrate-pin check, driven on rows built from the real
``sky130_fd_sc_hd__inv_1`` + ``tapvpwrvgnd_1`` and
``gf180mcu_fd_sc_mcu7t5v0__inv_1`` + ``filltie`` cells the ciel-installed
PDKs ship, with the tap left flat and abstracted. Skips without ciel.

Split out so each file stays under the repo's 500-line source ceiling.
"""

import os
from glob import glob

import klayout.db as kdb
import pytest

from test_abstract_nwell_body_pins import _GF_LEF_PINS, _SKY130_LEF_PINS, _lef, _lvs
from test_abstract_substrate_body_pins import (
    _INV_PINS,
    _substrate_finding,
    _write,
)


def _pdk_file(relative: str) -> str | None:
    roots = [os.environ.get("PDK_ROOT"), os.path.expanduser("~/.ciel")]
    for root in filter(None, roots):
        hits = sorted(glob(f"{root}/**/{relative}", recursive=True))
        if hits:
            return hits[-1]
    return None


_LIBRARIES = {
    "sky130": {
        "gds": "sky130B/libs.ref/sky130_fd_sc_hd/gds/sky130_fd_sc_hd.gds",
        "deck": "sky130",
        "inv": "sky130_fd_sc_hd__inv_1",
        "tap": "sky130_fd_sc_hd__tapvpwrvgnd_1",
        "well_pins": _SKY130_LEF_PINS,
        "lib_pins": _INV_PINS,
        "signal": ("A", "Y"),
        "gnd": "VGND",
        "pwr": "VPWR",
        "sub": "VNB",
        "well": "VPB",
        # (contact, tap, well) layers: a contact fully inside tap-outside-well
        # is a substrate contact.
        "cuts": ((66, 44), (65, 44), (64, 20)),
        "boundary": None,
        "rails": (68, 20),
        "labels": (68, 5),
        "sig_labels": (67, 5),
        "sig": (("a", 445, 1190), ("y", 905, 1190)),
        "rail_y": (0, 2720),
        "bridge": (-240, 2960),
        "tap_lef": [
            (
                "VPWR",
                "POWER",
                [
                    ("nwell", (-0.19, 1.305, 0.65, 2.91)),
                    ("met1", (0.0, -0.24, 0.46, 0.24)),
                ],
            ),
            (
                "VGND",
                "GROUND",
                [
                    ("pwell", (0.145, 0.32, 0.315, 0.845)),
                    ("met1", (0.0, -0.24, 0.46, 0.24)),
                ],
            ),
        ],
    },
    "gf180mcu": {
        "gds": (
            "gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu7t5v0/gds/gf180mcu_fd_sc_mcu7t5v0.gds"
        ),
        "deck": "gf180mcu",
        "inv": "gf180mcu_fd_sc_mcu7t5v0__inv_1",
        "tap": "gf180mcu_fd_sc_mcu7t5v0__filltie",
        "well_pins": _GF_LEF_PINS,
        "lib_pins": {
            "I": "SIGNAL",
            "ZN": "SIGNAL",
            "VDD": "POWER",
            "VNW": "POWER",
            "VPW": "GROUND",
            "VSS": "GROUND",
        },
        "signal": ("I", "ZN"),
        "gnd": "VSS",
        "pwr": "VDD",
        "sub": "VPW",
        "well": "VNW",
        "cuts": ((33, 0), (22, 0), (21, 0)),
        "boundary": (112, 1),
        "rails": (34, 0),
        "labels": (34, 10),
        "sig_labels": (34, 10),
        "sig": (("a", 840, 1960), ("y", 1400, 1960)),
        "rail_y": (-80, 3920),
        "bridge": (-300, 4220),
        "tap_lef": [
            (
                "VDD",
                "POWER",
                [
                    ("Nwell", (-0.43, 1.76, 1.55, 4.35)),
                    ("Metal1", (0.0, -0.3, 1.12, 1.185)),
                ],
            ),
            (
                "VSS",
                "GROUND",
                [
                    ("Pwell", (-0.43, -0.43, 1.55, 1.76)),
                    ("Metal1", (0.0, -0.3, 1.12, 1.185)),
                ],
            ),
        ],
    },
}
_NEEDS_PDK = pytest.mark.skipif(
    all(_pdk_file(lib["gds"]) is None for lib in _LIBRARIES.values()),
    reason="ciel sky130B / gf180mcuD PDKs not installed",
)


def _lef_ports(cell, pins):
    """A minimal LEF: ``pins`` is ``[(name, use, [(layer, rect_um), ...])]``,
    one ``PORT`` per layer."""
    body = ""
    for name, use, ports in pins:
        body += f"  PIN {name}\n    USE {use} ;\n"
        for layer, rect in ports:
            body += (
                f"    PORT\n      LAYER {layer} ;\n        RECT "
                + " ".join(f"{v:.3f}" for v in rect)
                + " ;\n    END\n"
            )
        body += f"  END {name}\n"
    return f"VERSION 5.7 ;\nMACRO {cell}\n{body}END {cell}\n"


def _copy_cells(src, layout, name, source=None):
    cell = layout.create_cell(name)
    for index in src.layer_indexes():
        info = src.get_info(index)
        cell.shapes(layout.layer(info.layer, info.datatype)).insert(
            src.cell(source or name).shapes(index)
        )


def _cut_substrate_contacts(cell, layout, cuts):
    (contact, tap, well) = cuts
    substrate_tap = kdb.Region(cell.shapes(layout.layer(*tap))) - kdb.Region(
        cell.shapes(layout.layer(*well))
    )
    shapes = cell.shapes(layout.layer(*contact))
    doomed = [
        shape
        for shape in shapes.each()
        if shape.is_box() and (kdb.Region(shape.box) - substrate_tap).is_empty()
    ]
    for shape in doomed:
        shapes.erase(shape)
    assert doomed, "no substrate contact found to cut"


def _real_row(lib, variant):
    """``[tap][inv_1][tap]`` from the foundry cells; ``variant`` is ``tied``,
    ``untied`` (every tap's substrate contacts removed), ``one-cut`` (the
    second placement is a copy whose contacts are removed) or ``wrong-rail``
    (the lower rail bridged up to the positive rail at the row's end)."""
    src = kdb.Layout()
    src.read(_pdk_file(lib["gds"]))
    layout = kdb.Layout()
    layout.dbu = src.dbu
    _copy_cells(src, layout, lib["inv"])
    _copy_cells(src, layout, lib["tap"])
    cut = lib["tap"] + "_cut"
    _copy_cells(src, layout, cut, source=lib["tap"])
    if variant == "untied":
        _cut_substrate_contacts(layout.cell(lib["tap"]), layout, lib["cuts"])
    if variant in ("untied", "one-cut"):
        _cut_substrate_contacts(layout.cell(cut), layout, lib["cuts"])

    # Each cell's abutment box: the gf180mcu boundary layer, or (sky130's tap
    # cell draws none) the met1 rails, which span it exactly. The raw cell
    # bbox would include the well overhangs and open the rails.
    def abutment(name):
        cell = src.cell(name)
        layer = src.find_layer(*(lib["boundary"] or lib["rails"]))
        return kdb.Region(cell.shapes(layer)).bbox()

    inv_box, tap_box = abutment(lib["inv"]), abutment(lib["tap"])
    top = layout.create_cell("top")
    x = 0
    placements = [
        (lib["tap"], tap_box),
        (lib["inv"], inv_box),
        (cut if variant == "one-cut" else lib["tap"], tap_box),
    ]
    for name, box in placements:
        top.insert(
            kdb.CellInstArray(
                layout.cell(name).cell_index(), kdb.Trans(-box.left + x, -box.bottom)
            )
        )
        x += box.width()
    labels = layout.layer(*lib["labels"])
    gnd_y, pwr_y = lib["rail_y"]
    top.shapes(labels).insert(kdb.Text(lib["gnd"], kdb.Trans(0, gnd_y)))
    top.shapes(labels).insert(kdb.Text(lib["pwr"], kdb.Trans(0, pwr_y)))
    for pin, pin_x, pin_y in lib["sig"]:
        top.shapes(layout.layer(*lib["sig_labels"])).insert(
            kdb.Text(f"{pin}0", kdb.Trans(tap_box.width() + pin_x, pin_y))
        )
    if variant == "wrong-rail":
        bottom, top_y = lib["bridge"]
        top.shapes(layout.layer(*lib["rails"])).insert(
            kdb.Box(x - 200, bottom, x, top_y)
        )
    return layout


@_NEEDS_PDK
@pytest.mark.parametrize(
    "abstract_tap", [False, True], ids=["flat-tap", "abstract-tap"]
)
@pytest.mark.parametrize(
    "variant,status,reached",
    [
        ("tied", "match", None),
        ("untied", "mismatch", "vsubs"),
        ("one-cut", "match", None),
        ("wrong-rail", "mismatch", "pwr"),
    ],
)
@pytest.mark.parametrize("library", sorted(_LIBRARIES))
def test_foundry_row_substrate_pin(
    tmp_path, library, variant, status, reached, abstract_tap
):
    """AC controls on both libraries, from the real ``inv_1`` + tap cells:
    all tap contacts removed -> ``mismatch`` naming the pin and ``vsubs``;
    taps wired to the positive rail -> ``mismatch`` naming the pin and the net
    reached; one of two taps cut -> still ``match``; intact -> ``match``."""
    lib = _LIBRARIES[library]
    lef = tmp_path / "cells.lef"
    lef.write_text(
        _lef(lib["inv"], lib["well_pins"])
        + (_lef_ports(lib["tap"], lib["tap_lef"]) if abstract_tap else "")
    )
    cells = [lib["inv"], lib["tap"]] if abstract_tap else [lib["inv"]]
    pin, net = lib["sub"], lib["gnd"]
    # The gf180-antifuse#484 declaration shape: every body pin named.
    expected = {
        lib["pwr"]: lib["pwr"],
        lib["gnd"]: lib["gnd"],
        lib["well"]: lib["pwr"],
        lib["sub"]: lib["gnd"],
    }
    power = _lvs(
        tmp_path,
        None,
        str(lef),
        lib["inv"],
        lib["lib_pins"],
        lib["signal"],
        1,
        expected,
        layout={
            "file": _write(tmp_path, _real_row(lib, variant)),
            "deck": lib["deck"],
            "top": "top",
            "abstract_cells": cells,
            "abstract_cell_lef": [str(lef)],
        },
    )
    assert power["status"] == status, power["findings"]
    assert power["substrate_pin_method"] == {
        "method": "flat-device-bulk",
        "pins": [pin],
    }
    assert power["unchecked_expected_pins"] == []
    assert power["excluded_pins"] == []
    assert pin in power["power_pins"]
    # The n-well answer (issue #8319) is unchanged beside the substrate one.
    assert power["well_pin_method"] == {
        "method": "abstract-well-conductor",
        "pins": [lib["well"]],
    }
    if reached is None:
        assert power["findings"] == []
        return
    finding = _substrate_finding(power, pin)
    assert finding["expected_net"] == net
    (group,) = finding["nets"]
    assert group["instance_count"] == 1
    if reached == "pwr":
        # The wrong-rail bridge shorts both rails; the net reached carries
        # the positive rail's label.
        assert lib["pwr"] in group["net"].split(",")
    else:
        assert group["net"] == reached
