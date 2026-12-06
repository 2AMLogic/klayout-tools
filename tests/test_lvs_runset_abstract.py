"""Boundary-only GF180 LVS, using independent die-side loads and a stock deck."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.lvs import LvsError, run_lvs

CELL = "gf180mcu_fd_io__asig_5p0"
PINS = ("ASIG5V", "DVDD", "DVSS", "VDD", "VSS")
METALS = (34, 36, 42, 46, 81)
VIAS = (35, 38, 40, 41)

# Synthetic extraction. The tail is the stock gf180 comparison sequence.
DECK = """
source($input, $topcell)
schematic($schematic)
report_lvs($report)
deep
active = input(22, 0) & input(32, 0)
poly = input(30, 0)
cut = input(33, 0)
metal = input(34, 0)
gate = active & poly
sd = active - poly
sub = input(23, 5)
extract_devices(mos4("nfet_03v3"),
                {"SD"=>sd,"G"=>gate,"tS"=>sd,"tD"=>sd,"tG"=>poly,"W"=>sub})
connect(sd, cut)
connect(poly, cut)
connect(cut, metal)
connect(metal, metal)
connect(metal, labels(34, 10))
connect_global(sub, "SUB")
align
netlist.make_top_level_pins if $top_lvl_pins
schematic.make_top_level_pins if $top_lvl_pins
netlist.simplify if $simplify
netlist.combine_devices if $combine
netlist.purge_nets if $purge_nets
netlist.purge if $purge
compare
"""


def _load(top, layout, x, y, width, transform):
    def box(layer, x1, y1, x2, y2):
        top.shapes(layout.layer(layer, 0)).insert(
            kdb.Box(x + x1, y + y1, x + x2, y + y2).transformed(transform)
        )

    box(22, 0, -width // 2, 3000, width // 2)
    box(32, -200, -width // 2 - 200, 3200, width // 2 + 200)
    box(30, 1250, -width // 2 - 500, 1750, width // 2 + 500)
    for left in (300, 1390, 2480):
        box(33, left, -110, left + 220, 110)
    box(34, 100, -600, 3000, 600)


def _foundry():
    roots = [Path.home() / ".ciel/gf180mcuD"]
    for key in ("PDK_ROOT", "KLT_PDK_ROOT"):
        if os.environ.get(key):
            base = Path(os.environ[key])
            roots[:0] = [base / "gf180mcuD", base]
    for pdk in roots:
        library = pdk / "libs.ref/gf180mcu_fd_io"
        if library.is_dir():
            if not shutil.which("klayout"):
                pytest.skip("KLayout batch binary absent")
            return pdk, library
    pytest.skip("gf180mcu_fd_io library absent")


def _pad(layout, tmp, foundry, omit):
    if foundry:
        pdk, lib = _foundry()
        layout.read(str(lib / "gds" / "gf180mcu_fd_io.gds"))
        if omit:
            for layer in METALS:
                idx = layout.find_layer(layer, 10)
                if idx is not None:
                    labels = layout.cell(CELL).shapes(idx)
                    for shape in list(labels.each()):
                        if shape.is_text() and shape.text.string == omit:
                            labels.erase(shape)
        lef = (lib / "lef" / f"{CELL}.lef").read_text()
        boxes = {}
        for pin, body in re.findall(r"^  PIN (\S+)(.*?)^  END \1$", lef, re.M | re.S):
            coords = re.search(r"LAYER Metal5 ;\s+RECT ([^;]+);", body).group(1).split()
            boxes[pin] = kdb.DBox(*map(float, coords)).to_itype(layout.dbu)
        cdl = (lib / "cdl" / "gf180mcu_fd_io.cdl").read_text()
        sub = re.search(rf"(?ims)^\.subckt\s+{CELL}\b.*?^\.ends[^\n]*", cdl).group()
        return (
            layout.cell(CELL),
            boxes,
            sub,
            pdk / "libs.tech/klayout/tech/lvs/gf180mcu.lvs",
        )
    pad = layout.create_cell(CELL)
    # Internal geometry below the bottom access gives the anchor a full cell footprint.
    pad.shapes(layout.layer(22, 0)).insert(kdb.Box(0, 0, 600, 115000))
    boxes = {}
    for i, pin in enumerate(PINS):
        y = 20000 + i * 20000
        boxes[pin] = kdb.Box(0, y - 1200, 16000, y + 1200)
        pad.shapes(layout.layer(34, 0)).insert(boxes[pin])
        if pin != omit:
            pad.shapes(layout.layer(34, 10)).insert(kdb.Text(pin, kdb.Trans(9000, y)))
    deck = tmp / "gf180mcu.lvs"
    deck.write_text(DECK)
    return (
        pad,
        boxes,
        f".SUBCKT {CELL} {' '.join(PINS)}\nRignored VDD VSS 11k\n.ENDS",
        deck,
    )


def _request(
    tmp,
    case="intact",
    *,
    equal=False,
    foundry=False,
    multi=False,
    omit=None,
    binding=False,
    unlabelled=(),
    unrelated=False,
):
    layout = kdb.Layout()
    layout.dbu = 0.001
    pad, boxes, pad_ref, deck = _pad(layout, tmp, foundry, omit)
    top = layout.create_cell("DIE")
    metal = METALS[-1] if foundry else METALS[0]
    ref_names = []
    cards = []
    transforms = [kdb.Trans()]
    if multi:
        transforms.extend(
            [kdb.Trans(kdb.Trans.R90, 600000, 0), kdb.Trans(kdb.Trans.M90, 1000000, 0)]
        )
    for j, trans in enumerate(transforms):
        top.insert(kdb.CellInstArray(pad.cell_index(), trans))
        nets = [f"N{j}_{p}" for p in PINS]
        # An unlabelled net has no layout top pin, so since #8903 a declared
        # reference top pin would fail closed: it stays internal to `DIE`.
        ref_names.extend(n for i, n in enumerate(nets) if i not in unlabelled)
        cards.append(f"X{j} {' '.join(nets)} {CELL}")
        for i, pin in enumerate(PINS):
            logical = {3: 4, 4: 3}.get(i, i) if case == "swap" else i
            width = 2000 if equal else (logical + 1) * 2000
            center = boxes[pin].center()
            x = 110000 + i * 10000 if foundry else 74000
            wire = top.shapes(layout.layer(metal, 0))
            edge = 90000 if foundry else 35000
            wire.insert(
                kdb.Box(center.x, center.y - 200, edge, center.y + 200).transformed(
                    trans
                )
            )
            wire.insert(
                kdb.Box(
                    edge + (1800 if case == "open" and i == 3 else 0),
                    center.y - 200,
                    x + 2200,
                    center.y + 200,
                ).transformed(trans)
            )
            pt = kdb.Point(x + 1500, center.y)
            if foundry:
                for via in VIAS:
                    top.shapes(layout.layer(via, 0)).insert(
                        kdb.Box(
                            pt.x - 100, pt.y - 100, pt.x + 100, pt.y + 100
                        ).transformed(trans)
                    )
                for layer in METALS:
                    top.shapes(layout.layer(layer, 0)).insert(
                        kdb.Box(
                            pt.x - 250, pt.y - 250, pt.x + 250, pt.y + 250
                        ).transformed(trans)
                    )
            _load(top, layout, x, center.y, width, trans)
            if i not in unlabelled:
                top.shapes(layout.layer(metal, 10)).insert(
                    kdb.Text(nets[logical], kdb.Trans(x, center.y)).transformed(trans)
                )
            name = nets[i]
            w = 2000 if equal else (i + 1) * 2000
            cards.append(
                f"M{j}_{i} {name} {name} {name} SUB nfet_03v3 W={w / 1000}u L=.5u"
            )
    if unrelated:
        # A named net no selected instance reaches. Both sides carry it as a
        # top pin, so an intact compare stays clean without it being bound.
        _load(top, layout, 74000, 140000, 2000, kdb.Trans())
        top.shapes(layout.layer(metal, 10)).insert(
            kdb.Text("UNRELATED", kdb.Trans(75500, 140000))
        )
        ref_names.append("UNRELATED")
        cards.append("MU UNRELATED UNRELATED UNRELATED SUB nfet_03v3 W=2u L=.5u")
    gds = tmp / "die.gds"
    top.write(str(gds))
    (tmp / "pads.cdl").write_text(pad_ref + "\n")
    spice = tmp / "die.cdl"
    spice.write_text(
        "\n".join(
            [
                ".include 'pads.cdl'",
                ".SUBCKT DIE " + " ".join(ref_names) + " SUB",
                *cards,
                ".ENDS",
                ".END",
                "",
            ]
        )
    )
    request = {
        "engine": "klayout-runset",
        "deck_file": str(deck),
        "deck_vars": {
            "run_mode": "deep",
            "metal_level": "5LM",
            "metal_top": "9K",
            "top_lvl_pins": True,
        },
        "layout": {"file": str(gds), "top": "DIE", "abstract_cells": CELL},
        "reference": {"netlist": str(spice), "top": "DIE"},
    }
    if binding:
        request["options"] = {"abstract_cell_name_binding": True}
    return request


@pytest.mark.parametrize(
    ("case", "equal", "expected"),
    [
        ("intact", False, "match"),
        ("swap", False, "mismatch"),
        ("open", False, "mismatch"),
        ("swap", True, "match"),
        ("open", True, "mismatch"),
    ],
)
def test_standard_contract(tmp_path, case, equal, expected):
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    report = run_lvs(json.dumps(_request(tmp_path, case, equal=equal)))
    assert report["status"] == expected
    assert report["abstract_cells"] == [CELL]
    assert report["abstracted_cells"][0]["ports"] == [*PINS, "SUB"]
    assert report["abstract_cell_verification"] == {
        "interiors_verified": False,
        "equivalent_parent_net_swaps_detected": False,
    }


@pytest.mark.parametrize(
    ("case", "expected"),
    [("intact", "match"), ("swap", "mismatch"), ("open", "mismatch")],
)
def test_stock_foundry_pad(tmp_path, case, expected):
    req = _request(tmp_path, case, foundry=True)
    (tmp_path / "request.json").write_text(json.dumps(req))
    report = run_lvs(json.dumps(req))
    assert report["status"] == expected
    assert not [
        m
        for m in report["mismatches"]
        if m["category"] == "abstract_cell.missing_port" and case != "open"
    ]
    assert report["abstracted_cells"][0]["ports"] == [*PINS, "SUB"]
    if case == "intact":
        assert report["abstracted_cells"][0]["runset_ports"] == {
            side: sorted((*PINS, "SUB")) for side in ("layout", "reference")
        }


def test_missing_label_and_transformed_instances(tmp_path):
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    assert (
        run_lvs(json.dumps(_request(tmp_path, multi=True)))["abstracted_cells"][0][
            "instance_count"
        ]
        == 3
    )
    report = run_lvs(json.dumps(_request(tmp_path, omit="DVDD")))
    assert report["status"] == "mismatch"
    assert report["abstracted_cells"][0]["missing_layout_labels"] == ["DVDD"]
    assert any(
        m["details"] == {"cell": CELL, "port": "DVDD"} for m in report["mismatches"]
    )


def test_patterns_and_unsupported_deck(tmp_path):
    from klayout_tools.lvs_runset_abstract import prepare_abstract_inputs

    req = _request(tmp_path)
    inp = req["layout"]["file"]
    ref = req["reference"]["netlist"]
    for patterns in [["unknown*"], ["DIE"]]:
        _, _, echo = prepare_abstract_inputs(
            inp, ref, "DIE", patterns, req["deck_file"], tmp_path
        )
        assert echo == {"abstract_cells": patterns, "abstracted_cells": []}
    with pytest.raises(LvsError, match="gf180mcu"):
        prepare_abstract_inputs(inp, ref, "DIE", [CELL], "other.lvs", tmp_path)


def test_foundry_shared_pad_and_missing_label(tmp_path):
    req = _request(tmp_path, foundry=True, multi=True)
    (tmp_path / "shared.json").write_text(json.dumps(req))
    report = run_lvs(json.dumps(req))
    assert report["status"] == "match"
    assert report["abstracted_cells"][0]["instance_count"] == 3
    req = _request(tmp_path, foundry=True, omit="DVDD")
    (tmp_path / "missing.json").write_text(json.dumps(req))
    report = run_lvs(json.dumps(req))
    assert report["status"] == "mismatch"
    assert report["abstracted_cells"][0]["missing_layout_labels"] == ["DVDD"]


@pytest.mark.parametrize(
    "width_um", [1, 5], ids=["disconnected-fill1", "connected-fill5"]
)
def test_stock_filler_wildcard(tmp_path, width_um, capsys):
    from klayout_tools.cli import main

    request = _request(tmp_path, foundry=True)
    _, library = _foundry()
    filler = f"gf180mcu_fd_io__fill{width_um}"
    stock = kdb.Layout()
    stock.read(str(library / "gds/gf180mcu_fd_io.gds"))
    layout = kdb.Layout()
    layout.read(request["layout"]["file"])
    cell = layout.create_cell(filler)
    cell.copy_tree(stock.cell(filler))
    top = layout.cell("DIE")
    top.insert(
        kdb.CellInstArray(
            cell.cell_index(), kdb.Trans(-round(width_um / layout.dbu), 0)
        )
    )
    top.write(request["layout"]["file"])

    cdl = (library / "cdl/gf180mcu_fd_io.cdl").read_text()
    subckt = re.search(rf"(?ims)^\.subckt\s+{filler}\b.*?^\.ends[^\n]*", cdl).group()
    with (tmp_path / "pads.cdl").open("a") as handle:
        handle.write(subckt + "\n")
    pins = subckt.splitlines()[0].split()[2:]
    call = "Xf " + " ".join(f"N0_{pin}" for pin in pins) + " " + filler
    die = Path(request["reference"]["netlist"])
    die.write_text(die.read_text().replace(".ENDS", call + "\n.ENDS"))
    request["layout"]["abstract_cells"] = ["gf180mcu_fd_io__*"]
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))

    code = main(["lvs", str(path), "--format", "json"])
    streams = capsys.readouterr()
    if width_um == 1:
        assert code == 1
        assert not streams.out
        assert json.loads(streams.err)["error"]["message"] == (
            f"ambiguous or disconnected metal access for {filler}.DVDD"
        )
    else:
        assert code == 0
        report = json.loads(streams.out)
        assert report["status"] == "match"
        assert {k: v["matched"] for k, v in report["counts"].items()} == {
            "devices": 14,
            "nets": 17,
            "pins": 17,
        }


def test_reference_cell_and_invalid_patterns(tmp_path):
    from klayout_tools.lvs_runset_abstract import prepare_abstract_inputs

    req = _request(tmp_path)
    ref = tmp_path / "incomplete.cdl"
    ref.write_text(".subckt DIE P\n.ends\n")
    with pytest.raises(LvsError, match=CELL):
        prepare_abstract_inputs(
            req["layout"]["file"],
            str(ref),
            "DIE",
            [CELL],
            req["deck_file"],
            str(tmp_path),
        )
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    req["layout"]["abstract_cells"] = [1]
    with pytest.raises(LvsError, match="string"):
        run_lvs(json.dumps(req))


@pytest.mark.parametrize("missing", [None, "DVDD"])
def test_prepare_gf180_pad_boundary_without_runset(tmp_path, missing):
    from klayout_tools.lvs_runset_abstract import prepare_abstract_inputs

    request = _request(tmp_path, multi=True, omit=missing)
    gds, spice, echo = prepare_abstract_inputs(
        request["layout"]["file"],
        request["reference"]["netlist"],
        "DIE",
        [CELL],
        request["deck_file"],
        tmp_path,
        metal_level="5LM",
    )
    pad_info = echo["abstracted_cells"][0]
    assert pad_info["instance_count"] == 3
    assert pad_info["ports"] == [*PINS, "SUB"]
    assert pad_info["missing_layout_labels"] == ([missing] if missing else [])

    layout = kdb.Layout()
    layout.read(gds)
    pad = layout.cell(CELL)
    labels = {
        shape.text.string
        for shape in pad.shapes(layout.layer(METALS[0], 10)).each()
        if shape.is_text()
    }
    assert labels == set(PINS) - {missing}
    assert pad.shapes(layout.layer(30, 0)).size() == len(labels)
    assert sum(1 for _ in layout.top_cell().each_inst()) == 3

    reference = Path(spice).read_text()
    assert ".include" not in reference.lower()
    assert "Rignored" not in reference
    assert f".SUBCKT {CELL} {' '.join(PINS)} SUB" in reference
    for i, pin in enumerate(PINS):
        assert f"MA{i} {pin} {pin} {pin} SUB nfet_03v3" in reference
