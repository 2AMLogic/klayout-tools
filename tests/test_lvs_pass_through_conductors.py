"""Conductor identity through extraction, pin selection and explicit LVS ties."""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from test_lvs_pass_through import (
    _CORRECT,
    _GROUPING,
    _UNCHECKED,
    _WIRES_ONLY,
    _extracted,
    _gds,
    _of,
    _request,
)
from test_lvs_pass_through import tmp_path as tmp_path


def _compare_extraction(tmp_path, capsys, spec, verilog, route):
    if route == "netlist":
        if spec["hierarchical"]:
            # Hierarchical extraction is available through layout.file.
            path = tmp_path / "request.json"
            path.write_text(
                json.dumps(_request(tmp_path, spec, verilog, keep_extracted=True))
            )
            run_lvs(str(path))
            spec = {"netlist": str(tmp_path / ".klt" / "lvs" / "top.spice")}
        else:
            spec = _extracted(tmp_path, capsys, spec)
    return run_lvs(json.dumps(_request(tmp_path, spec, verilog)))


@pytest.mark.parametrize("route", ["inline", "netlist"])
def test_separate_def_named_conductors_are_open(tmp_path, capsys, route):
    names = ["i0", "o0", "i1", "o1"]
    spec = _gds(tmp_path, [[] for _ in names])
    layout = kdb.Layout()
    layout.read(spec["file"])
    for shape, name in zip(
        layout.top_cell().shapes(layout.layer(68, 20)).each(), names, strict=True
    ):
        shape.set_property(1, name)
    layout.write(spec["file"])
    pins = tmp_path / "pins.def"
    pins.write_text(
        "VERSION 5.8 ;\nDESIGN top ;\nPINS 4 ;\n"
        + "".join(f"- {name} + NET {name} + DIRECTION INOUT ;\n" for name in names)
        + "END PINS\nEND DESIGN\n"
    )
    if route == "netlist":
        spec = _extracted(
            tmp_path, capsys, spec, "--def-net-names", "--def-pins", str(pins)
        )
    else:
        spec.update(def_net_names=True, def_pins=str(pins))

    report = run_lvs(json.dumps(_request(tmp_path, spec, _WIRES_ONLY)))

    assert report["status"] == "mismatch"
    assert len(_of(report, _GROUPING)) == 2
    assert not _of(report, _UNCHECKED)


@pytest.mark.parametrize("route", ["inline", "netlist"])
@pytest.mark.parametrize("hierarchical", [False, True])
@pytest.mark.parametrize(
    "overlap", [False, True], ids=["floating-text", "overlapping-wires"]
)
def test_coincident_labels_keep_their_own_layer(
    tmp_path, capsys, route, hierarchical, overlap
):
    layout = kdb.Layout()
    top = layout.create_cell("top")
    child = layout.create_cell("child")
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    for lane in range(2):
        metal = 68 + lane if overlap else 68
        y = 0 if overlap else lane * 2000
        top.shapes(layout.layer(metal, 20)).insert(kdb.Box(0, y, 10000, y + 300))
        top.shapes(layout.layer(metal, 5)).insert(kdb.Text(f"i{lane}", 100, y + 150))
        output = kdb.Text(f"o{lane}", 1000 + lane * 1000, y + 150)
        top.shapes(layout.layer(metal if overlap else 69, 5)).insert(output)
        child.shapes(layout.layer((69 - lane) if overlap else metal, 5)).insert(output)
    path = str(tmp_path / "layers.gds")
    layout.write(path)
    spec = {"file": path, "deck": "sky130", "hierarchical": hierarchical}

    report = _compare_extraction(tmp_path, capsys, spec, _WIRES_ONLY, route)

    assert report["counts"]["pins"]["layout"] == (4 if overlap else 2)
    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert [m["details"]["missing_ports"] for m in _of(report, _UNCHECKED)] == (
        [] if overlap else [["O0"], ["O1"]]
    )


@pytest.mark.parametrize("route", ["inline", "netlist"])
@pytest.mark.parametrize("strapped", [False, True])
@pytest.mark.parametrize("hierarchical", [False, True])
def test_pass_through_requires_a_drawn_path_between_taps(
    tmp_path, capsys, route, strapped, hierarchical
):
    layout = kdb.Layout()
    top = layout.create_cell("top")
    for name, x in (("A", 0), ("B", 10000)):
        for layer, box in (
            ((65, 44), kdb.Box(x, 0, x + 400, 400)),
            ((66, 44), kdb.Box(x + 100, 100, x + 300, 300)),
            ((67, 20), kdb.Box(x, 0, x + 400, 400)),
        ):
            top.shapes(layout.layer(*layer)).insert(box)
        top.shapes(layout.layer(67, 5)).insert(kdb.Text(name, x + 50, 50))
    if strapped:
        top.shapes(layout.layer(67, 20)).insert(kdb.Box(0, 0, 10400, 400))
    path = str(tmp_path / "taps.gds")
    layout.write(path)
    spec = {"file": path, "deck": "sky130", "hierarchical": hierarchical}
    ref = "module top(A, B); input A; output B; assign B = A; endmodule"

    report = _compare_extraction(tmp_path, capsys, spec, ref, route)

    assert report["status"] == ("match" if strapped else "mismatch")
    assert not _of(report, _UNCHECKED)
    if strapped:
        assert report["error_count"] == 0
    else:
        (finding,) = _of(report, _GROUPING)
        assert sorted(finding["details"]["layout_groups"]) == [["A"], ["B"]]


@pytest.mark.parametrize("route", ["inline", "netlist", "legacy"])
@pytest.mark.parametrize("crossed", [False, True])
def test_layout_tie_retains_every_port(tmp_path, capsys, crossed, route):
    spec = _gds(tmp_path, [["i0"], ["o0"], ["i1"], ["o1"]])
    if route != "inline":
        spec = _extracted(tmp_path, capsys, spec)
        if route == "legacy":
            path = Path(spec["netlist"])
            path.write_text(path.read_text().partition("\n* klt-port-labels-")[0])
    groups = [["i0", "o1"], ["i1", "o0"]] if crossed else _CORRECT
    if route != "inline":
        groups = [[name.upper() for name in group] for group in groups]
    request = _request(tmp_path, spec, _WIRES_ONLY)
    request["hints"] = {"layout_short_nets": {"nets": groups}}

    report = run_lvs(json.dumps(request))

    assert report["status"] == ("mismatch" if crossed else "match")
    assert len(_of(report, _GROUPING)) == (2 if crossed else 0)
    assert not _of(report, _UNCHECKED)
    assert len(_of(report, "hints.layout_short_nets_applied")) == 2
    if not crossed:
        assert report["error_count"] == 0


@pytest.mark.parametrize(
    "suffix", ["* End of extracted subcircuits\n", ".end\n", ".subckt extra X\n.ends\n"]
)
def test_spice_port_evidence_validates_the_whole_deck(tmp_path, capsys, suffix):
    spec = _extracted(tmp_path, capsys, _gds(tmp_path, _CORRECT))
    with Path(spec["netlist"]).open("a") as f:
        f.write(suffix)
    report = run_lvs(json.dumps(_request(tmp_path, spec, _WIRES_ONLY)))

    if suffix.startswith(".subckt"):
        assert len(_of(report, _UNCHECKED)) == 2
    else:
        assert report["status"] == "match"
        assert report["error_count"] == 0
        assert not _of(report, _UNCHECKED)
