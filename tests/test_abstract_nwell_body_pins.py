"""N-well body pins of abstracted standard cells are checked by ``klt lvs``
(issue #8319).

A ``--abstract-cell-lef`` pin drawn on an n-well layer (sky130 ``VPB``,
gf180mcu ``VNW``) is bound to the restored well conductor under the instance
instead of to whatever conductor crosses the LEF box centre, so a two-step
``klt lvs`` can check it against ``power_connectivity.expected_nets``.
Substrate-layer pins (``VNB``/``VPW``) still bind to the synthesized
substrate global and stay disclosed in ``excluded_pins`` (issue #4363).
"""

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.extract_abstract import NWELL_BODY_BINDING_MARKER
from klayout_tools.lvs import netlist_nwell_body_bindings, run_lvs
from test_abstract_well_connectivity import _row_layout

CORPUS = Path(__file__).parent / "corpus"


def _lef(cell, pins):
    """A minimal LEF: ``pins`` is ``[(name, use, layer, [rect_um, ...])]``."""
    body = "".join(
        f"  PIN {name}\n    USE {use} ;\n    PORT\n      LAYER {layer} ;\n"
        + "".join(f"        RECT {' '.join(f'{v:.3f}' for v in r)} ;\n" for r in rects)
        + f"    END\n  END {name}\n"
        for name, use, layer, rects in pins
    )
    return f"VERSION 5.7 ;\nMACRO {cell}\n{body}END {cell}\n"


def _extract(tmp_path, layout, deck, cell, lef_text, tag="row"):
    gds = tmp_path / f"{tag}.gds"
    layout.write(str(gds))
    lef = tmp_path / f"{tag}.lef"
    lef.write_text(lef_text)
    report = run_extract(
        str(gds),
        deck,
        output=str(tmp_path / f"{tag}.spice"),
        top="top",
        abstract_cell_patterns=(cell,),
        abstract_cell_lef_paths=(str(lef),),
    )
    return report, str(lef)


def _gate_reference(tmp_path, cell, pins, signal, instances):
    """Create the signal-only Verilog and its PDK library for the well-pin tests."""
    root = tmp_path / "pdk"
    library = root / "testpdk" / "libs.ref" / "mylib"
    (root / "testpdk" / "libs.tech").mkdir(parents=True, exist_ok=True)
    (library / "spice").mkdir(parents=True, exist_ok=True)
    (library / "spice" / "mylib.spice").write_text(
        f".subckt {cell} {' '.join(sorted(pins))}\n.ends\n"
    )
    (library / "lef").mkdir(exist_ok=True)
    (library / "lef" / "mylib.lef").write_text(
        f"MACRO {cell}\n"
        + "".join(f" PIN {p}\n  USE {u} ;\n END {p}\n" for p, u in pins.items())
        + f"END {cell}\n"
    )
    inp, out = signal
    ports = [f"{p}{i}" for i in range(instances) for p in ("a", "y")]
    body = " ".join(
        f"{cell} u{i} (.{inp}(a{i}),.{out}(y{i}));" for i in range(instances)
    )
    reference = tmp_path / "reference.v"
    reference.write_text(
        f"module top({','.join(ports)}); "
        f"input {','.join(f'a{i}' for i in range(instances))}; "
        f"output {','.join(f'y{i}' for i in range(instances))}; {body} endmodule\n"
    )
    return {
        "netlist": str(reference),
        "top": "top",
        "form": "gate-level-verilog",
        "library": "mylib",
        "pdk": "testpdk",
        "pdk_root": str(root),
    }


def _lvs(tmp_path, report, lef, cell, pins, signal, instances, expected, layout=None):
    request = {
        "layout": layout
        or {
            "netlist": report["netlist_path"],
            "top": "top",
            "abstract_cell_lef": [lef],
        },
        "reference": _gate_reference(tmp_path, cell, pins, signal, instances),
        "options": {"power_connectivity": {"expected_nets": expected}},
    }
    return run_lvs(json.dumps(request))["power_connectivity"]


# --- Synthetic sky130-deck row: VPB only from the LEF nwell box --------------

_SYN_CELL = "mylib__cell"
_SYN_PINS = {
    "A": "SIGNAL",
    "Y": "SIGNAL",
    "VGND": "GROUND",
    "VPB": "POWER",
    "VPWR": "POWER",
}
# The cell's own well (-0.5..4.5, -0.5..3.0 um); its centre (2.0, 1.25) is
# where the pre-#8319 probe looked for a conductor.
_SYN_LEF_PIN = ("VPB", "POWER", "nwell", [(-0.5, -0.5, 4.5, 3.0)])
_SYN_LEF = _lef(_SYN_CELL, [_SYN_LEF_PIN])


def _synthetic_row(**defects):
    layout = _row_layout(**defects)
    cell = layout.cell(_SYN_CELL)
    # No in-cell `VPB` label: the pin comes from the LEF alone (gf180mcu shape).
    cell.shapes(layout.layer(64, 5)).clear()
    top = layout.cell("top")
    # Name the parent rail: the cell's own `VPWR` label is abstracted away.
    top.shapes(layout.layer(67, 5)).insert(kdb.Text("VPWR", kdb.Trans(2000, 2400)))
    # A routed signal across the first instance's LEF box centre -- the
    # conductor the old probe captured for that instance only (issue #4363).
    top.shapes(layout.layer(68, 20)).insert(kdb.Box(1900, 1150, 2100, 1350))
    top.shapes(layout.layer(68, 5)).insert(kdb.Text("SIG", kdb.Trans(2000, 1250)))
    return layout


def _synthetic_power(tmp_path, **defects):
    report, lef = _extract(
        tmp_path, _synthetic_row(**defects), "sky130", _SYN_CELL, _SYN_LEF
    )
    return report, _lvs(
        tmp_path,
        report,
        lef,
        _SYN_CELL,
        _SYN_PINS,
        ("A", "Y"),
        2,
        {"VPB": "VPWR", "VPWR": "VPWR"},
    )


def test_lef_nwell_pin_binds_to_the_well_not_a_signal_over_the_box(tmp_path):
    report, power = _synthetic_power(tmp_path)
    assert NWELL_BODY_BINDING_MARKER in Path(report["netlist_path"]).read_text()
    assert not [w for w in report["warnings"] if "pin 'VPB'" in w]
    assert power["status"] == "match", power["findings"]
    assert power["unchecked_expected_pins"] == []
    assert power["excluded_pins"] == []
    assert "VPB" in power["power_pins"]
    assert power["well_pin_method"] == {
        "method": "abstract-well-conductor",
        "pins": ["VPB"],
    }
    # #2082 no-regression: the continuous well gives one net, no
    # inconsistent-pin finding.
    assert power["findings"] == []


def test_well_tied_to_the_wrong_net_is_a_named_mismatch(tmp_path):
    """Fault control: the second instance's well is separate and tied to
    `WRONG_BODY_TIE` -- the finding names the pin and the net it reached."""
    _, power = _synthetic_power(tmp_path, broken_well=True)
    assert power["status"] == "mismatch"
    (finding,) = [f for f in power["findings"] if f["pin"] == "VPB"]
    assert finding["expected_net"] == "VPWR"
    assert [g["net"] for g in finding["nets"]] == ["WRONG_BODY_TIE"]


def test_netlist_without_the_binding_marker_keeps_the_pin_excluded(tmp_path):
    """A pre-#8319 netlist (no header marker) is not trusted: #4363's
    disclosure is unchanged, with a re-extract reason."""
    report, lef = _extract(tmp_path, _synthetic_row(), "sky130", _SYN_CELL, _SYN_LEF)
    netlist = Path(report["netlist_path"])
    netlist.write_text(
        "".join(
            line
            for line in netlist.read_text().splitlines(keepends=True)
            if NWELL_BODY_BINDING_MARKER not in line
        )
    )
    power = _lvs(
        tmp_path, report, lef, _SYN_CELL, _SYN_PINS, ("A", "Y"), 2, {"VPB": "VPWR"}
    )
    assert power["unchecked_expected_pins"] == ["VPB"]
    assert power["well_pin_method"] is None
    (excluded,) = power["excluded_pins"]
    assert excluded["pin"] == "VPB"
    assert excluded["reason"].startswith("well/substrate-layer")
    assert "extracted before that binding existed" in excluded["reason"]
    assert "cannot be told apart" in excluded["reason"]


def _rail_labelled_row(**defects):
    """The synthetic row with a `VPB` text label on the cell's metal power
    rail (issue #8319 review): the label wins over the LEF's n-well box, so
    the pin is resolved by the cross-layer label path, not the well."""
    layout = _synthetic_row(**defects)
    layout.cell(_SYN_CELL).shapes(layout.layer(67, 5)).insert(
        kdb.Text("VPB", kdb.Trans(2000, 2400))
    )
    return layout


def test_label_only_extraction_claims_no_nwell_binding(tmp_path):
    """A label-resolved `VPB` (rail-labelled) carries no binding marker, even
    with the n-well LEF supplied at extraction, so the two-step compare with
    the same LEF keeps the pin excluded instead of a false `match` over the
    broken (wrong-net-tied) well."""
    layout = _rail_labelled_row(broken_well=True)
    report, lef = _extract(tmp_path, layout, "sky130", _SYN_CELL, _SYN_LEF)
    assert all("nwell_body_pins" not in cell for cell in report["abstracted_cells"])
    assert NWELL_BODY_BINDING_MARKER not in Path(report["netlist_path"]).read_text()
    power = _lvs(
        tmp_path, report, lef, _SYN_CELL, _SYN_PINS, ("A", "Y"), 2, {"VPB": "VPWR"}
    )
    assert power["well_pin_method"] is None
    assert power["unchecked_expected_pins"] == ["VPB"]
    (excluded,) = power["excluded_pins"]
    assert excluded["pin"] == "VPB"
    # A header-less netlist cannot tell a pre-#8319 extraction from this klt
    # having bound none, so the reason must not tell the reader to re-extract
    # as if that would help (issue #8326 review).
    assert excluded["reason"].startswith("well/substrate-layer")
    assert "a re-extract gives the same result" in excluded["reason"]
    assert "cannot be told apart" in excluded["reason"]


@pytest.mark.parametrize("metal_name", ["DECOY", "VPWR"])
def test_misplaced_well_label_over_metal_claims_no_nwell_binding(tmp_path, metal_name):
    """A `well_label` (64/5) `VPB` text parked off the well, over parent met1
    named ``metal_name`` (issue #8369): its `nwell` probe misses and the pin
    can only land through the cross-layer fallback, so it stays unbound -- a
    rail-named landing must not become a checked `match`."""
    layout = _synthetic_row()
    top = layout.cell("top")
    layout.cell(_SYN_CELL).shapes(layout.layer(64, 5)).insert(
        kdb.Text("VPB", kdb.Trans(2000, 3300))
    )
    top.shapes(layout.layer(68, 20)).insert(kdb.Box(1900, 3200, 6100, 3400))
    top.shapes(layout.layer(68, 5)).insert(kdb.Text(metal_name, kdb.Trans(2000, 3300)))
    report, lef = _extract(tmp_path, layout, "sky130", _SYN_CELL, _SYN_LEF)
    assert all("nwell_body_pins" not in c for c in report["abstracted_cells"])
    assert NWELL_BODY_BINDING_MARKER not in Path(report["netlist_path"]).read_text()
    power = _lvs(
        tmp_path, report, lef, _SYN_CELL, _SYN_PINS, ("A", "Y"), 2, {"VPB": "VPWR"}
    )
    assert power["well_pin_method"] is None
    assert power["unchecked_expected_pins"] == ["VPB"]
    assert not [f for f in power["findings"] if f["pin"] == "VPB"]


def test_label_only_extraction_without_lef_claims_no_nwell_binding(tmp_path):
    report = run_extract(
        _write(tmp_path, _rail_labelled_row(broken_well=True)),
        "sky130",
        output=str(tmp_path / "nolef.spice"),
        top="top",
        abstract_cell_patterns=(_SYN_CELL,),
    )
    assert NWELL_BODY_BINDING_MARKER not in Path(report["netlist_path"]).read_text()


def _write(tmp_path, layout, name="mixed.gds"):
    path = tmp_path / name
    layout.write(str(path))
    return str(path)


def test_marker_scope_is_per_master_and_pin(tmp_path):
    """A master whose `VPB` is bound through the LEF n-well box must not
    qualify another master whose `VPB` was resolved from a label."""
    layout = _synthetic_row()
    other = layout.create_cell("mylib__cell2")
    other.copy_shapes(layout.cell(_SYN_CELL))
    other.shapes(layout.layer(67, 5)).insert(kdb.Text("VPB", kdb.Trans(2000, 2400)))
    layout.cell("top").insert(
        kdb.CellInstArray(other.cell_index(), kdb.Trans(20000, 0))
    )
    lef = tmp_path / "mixed.lef"
    lef.write_text(_SYN_LEF + _lef("mylib__cell2", [_SYN_LEF_PIN]))
    report = run_extract(
        _write(tmp_path, layout),
        "sky130",
        output=str(tmp_path / "mixed.spice"),
        top="top",
        abstract_cell_patterns=(_SYN_CELL, "mylib__cell2"),
        abstract_cell_lef_paths=(str(lef),),
    )
    by_cell = {c["cell"]: c for c in report["abstracted_cells"]}
    assert by_cell[_SYN_CELL]["nwell_body_pins"] == ["VPB"]
    assert "nwell_body_pins" not in by_cell["mylib__cell2"]
    netlist = report["netlist_path"]
    assert netlist_nwell_body_bindings(netlist) == {(_SYN_CELL.upper(), "VPB")}
    assert Path(netlist).read_text().count(NWELL_BODY_BINDING_MARKER) == 1


def test_binding_header_parser_fails_closed(tmp_path):
    netlist = tmp_path / "n.spice"
    netlist.write_text(
        f"* extracted\n* {NWELL_BODY_BINDING_MARKER} cellA vpb\n"
        f"* {NWELL_BODY_BINDING_MARKER}\n* {NWELL_BODY_BINDING_MARKER} x y z\n"
        f".subckt t\n* {NWELL_BODY_BINDING_MARKER} late PIN\n.ends\n"
    )
    assert netlist_nwell_body_bindings(str(netlist)) == {("CELLA", "VPB")}
    assert netlist_nwell_body_bindings(str(tmp_path / "missing")) == frozenset()


# --- Real library cells ------------------------------------------------------


def _tap(top, layout, shapes):
    for (layer, datatype), box in shapes:
        top.shapes(layout.layer(layer, datatype)).insert(kdb.Box(*box))


def _sky130_row(tie):
    """Three abutted corpus `sky130_fd_sc_hd__inv_1` cells; ``tie`` is
    ``"VPWR"`` (a parent tap to the rail), ``"WRONG"`` (a tap to another
    net) or ``None`` (no tap: a floating well)."""
    layout = kdb.Layout()
    layout.read(str(CORPUS / "sky130" / "sky130_fd_sc_hd__inv_1.gds"))
    cell = layout.top_cell()
    top = layout.create_cell("top")
    pitch = cell.bbox(layout.layer(236, 0)).width()
    for index in range(3):
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(index * pitch, 0)))
        for pin, x, y in [("a", 445, 1190), ("y", 905, 1190)]:
            top.shapes(layout.layer(67, 5)).insert(
                kdb.Text(f"{pin}{index}", kdb.Trans(index * pitch + x, y))
            )
    label = layout.layer(68, 5)
    top.shapes(label).insert(kdb.Text("VPWR", kdb.Trans(pitch, 2720)))
    top.shapes(label).insert(kdb.Text("VGND", kdb.Trans(pitch, 0)))
    if tie is not None:
        # Same parent tap as test_real_sky130_inverter_row_preserves_well_continuity.
        x = 3 * pitch
        shapes = [
            ((65, 44), (x + 40, 1400, x + 160, 1520)),
            ((66, 44), (x + 70, 1430, x + 130, 1490)),
            ((67, 20), (x + 40, 1400, x + 160, 2800)),
            ((67, 44), (x + 70, 2700, x + 130, 2760)),
        ]
        if tie == "VPWR":
            shapes.append(((68, 20), (x - 300, 2635, x + 160, 2805)))
        else:
            shapes.append(((68, 20), (x + 40, 2635, x + 400, 2805)))
            top.shapes(label).insert(kdb.Text(tie, kdb.Trans(x + 300, 2720)))
        _tap(top, layout, shapes)
    return layout, cell.name


# Real `sky130_fd_sc_hd.lef` `inv_1` well/substrate ports.
_SKY130_LEF_PINS = [
    ("VPB", "POWER", "nwell", [(-0.19, 1.305, 1.57, 2.91)]),
    ("VNB", "GROUND", "pwell", [(0.21, 0.105, 1.14, 1.015)]),
]


@pytest.mark.parametrize(
    "tie,status,vpb_net",
    [("VPWR", "match", None), (None, "mismatch", "$"), ("WRONG", "mismatch", "WRONG")],
    ids=["tied", "cut-tie", "wrong-net-tie"],
)
def test_real_sky130_row_checks_vpb(tmp_path, tie, status, vpb_net):
    layout, cell = _sky130_row(tie)
    report, lef = _extract(
        tmp_path, layout, "sky130", cell, _lef(cell, _SKY130_LEF_PINS)
    )
    power = _lvs(
        tmp_path,
        report,
        lef,
        cell,
        {
            "A": "SIGNAL",
            "Y": "SIGNAL",
            "VGND": "GROUND",
            "VNB": "GROUND",
            "VPB": "POWER",
            "VPWR": "POWER",
        },
        ("A", "Y"),
        3,
        {"VPWR": "VPWR", "VGND": "VGND", "VPB": "VPWR", "VNB": "VGND"},
    )
    assert power["status"] == status
    assert power["well_pin_method"] == {
        "method": "abstract-well-conductor",
        "pins": ["VPB"],
    }
    # The substrate pin still binds to the synthesized global: disclosed.
    assert power["unchecked_expected_pins"] == ["VNB"]
    assert [p["pin"] for p in power["excluded_pins"]] == ["VNB"]
    vpb = [f for f in power["findings"] if f["pin"] == "VPB"]
    if vpb_net is None:
        assert power["findings"] == []
    else:
        (finding,) = vpb
        (group,) = finding["nets"]
        assert group["net"].startswith(vpb_net) and group["instance_count"] == 3


_GF_CELL = "gf180mcu_fd_sc_mcu9t5v0__clkinv_1"
# Real `gf180mcu_fd_sc_mcu9t5v0.lef` `clkinv_1` well ports. The `VNW` box
# centre (1.12, 3.8675) sits on the cell's own VDD metal1 -- the old probe
# answered "VDD" whether or not the well was tied.
_GF_LEF_PINS = [
    ("VNW", "POWER", "Nwell", [(-0.43, 2.265, 2.67, 5.47)]),
    ("VPW", "GROUND", "Pwell", [(-0.43, -0.43, 2.67, 2.265)]),
]


def _gf180_row(tie):
    layout = kdb.Layout()
    layout.read(str(CORPUS / "gf180mcu" / f"{_GF_CELL}.gds"))
    cell = layout.cell(_GF_CELL)
    top = layout.create_cell("top")
    pitch = 2240
    for index in range(3):
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(index * pitch, 0)))
        for pin, x, y in [("a", 840, 1960), ("y", 1430, 2520)]:
            top.shapes(layout.layer(34, 10)).insert(
                kdb.Text(f"{pin}{index}", kdb.Trans(index * pitch + x, y))
            )
    label = layout.layer(34, 10)
    top.shapes(label).insert(kdb.Text("VDD", kdb.Trans(pitch, 5040)))
    top.shapes(label).insert(kdb.Text("VSS", kdb.Trans(pitch, -200)))
    if tie is not None:
        # A parent n+ well tap in an Nwell extension abutting the last cell.
        x = 3 * pitch
        shapes = [
            ((21, 0), (x, 2265, x + 1200, 5470)),
            ((22, 0), (x + 400, 3700, x + 800, 4100)),
            ((32, 0), (x + 300, 3600, x + 900, 4200)),
            ((33, 0), (x + 490, 3790, x + 710, 4010)),
            ((34, 0), (x + 400, 3700, x + 800, 5490)),
        ]
        if tie == "VDD":
            shapes.append(((34, 0), (x - 100, 4590, x + 800, 5490)))
        else:
            top.shapes(label).insert(kdb.Text(tie, kdb.Trans(x + 600, 5000)))
        _tap(top, layout, shapes)
    return layout


@pytest.mark.parametrize(
    "tie,status,vnw_net",
    [("VDD", "match", None), (None, "mismatch", "$"), ("WRONG", "mismatch", "WRONG")],
    ids=["tied", "cut-tie", "wrong-net-tie"],
)
def test_real_gf180mcu_row_checks_vnw(tmp_path, tie, status, vnw_net):
    report, lef = _extract(
        tmp_path, _gf180_row(tie), "gf180mcu", _GF_CELL, _lef(_GF_CELL, _GF_LEF_PINS)
    )
    assert not [w for w in report["warnings"] if "pin 'VNW'" in w]
    power = _lvs(
        tmp_path,
        report,
        lef,
        _GF_CELL,
        {
            "I": "SIGNAL",
            "ZN": "SIGNAL",
            "VDD": "POWER",
            "VNW": "POWER",
            "VPW": "GROUND",
            "VSS": "GROUND",
        },
        ("I", "ZN"),
        3,
        {"VDD": "VDD", "VSS": "VSS", "VNW": "VDD", "VPW": "VSS"},
    )
    assert power["status"] == status, power["findings"]
    assert power["well_pin_method"] == {
        "method": "abstract-well-conductor",
        "pins": ["VNW"],
    }
    assert power["unchecked_expected_pins"] == ["VPW"]
    assert [p["pin"] for p in power["excluded_pins"]] == ["VPW"]
    if vnw_net is None:
        assert power["findings"] == []
    else:
        (finding,) = [f for f in power["findings"] if f["pin"] == "VNW"]
        (group,) = finding["nets"]
        assert group["net"].startswith(vnw_net) and group["instance_count"] == 3
