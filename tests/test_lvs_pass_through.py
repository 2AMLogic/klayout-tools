"""Top-level pins joined only by a wire are paired by their names (#12104).

``NetlistComparer`` cannot tell such nets apart, so a gate-level reference's
``assign o0 = i0; assign o1 = i1;`` compared ``match`` against lanes that were
open or left unpaired, and a layout carrying both labels of a lane on one net
never matched at all.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path

import klayout.db as kdb
import pytest

import test_lvs as base
from klayout_tools.cli import main
from klayout_tools.extract_port_labels import append_spice_port_labels
from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_net_identity import NULL_NET_IDENTITY

_GROUPING = "pin.grouping"
_UNCHECKED = "pin.grouping_unchecked"

_LANES = """
module top(a, y, i0, i1, o0, o1);
  input a; input i0; input i1;
  output y; output o0; output o1;
  assign o0 = i0;
  assign o1 = i1;
  mylib__inv_1 u1 (.A(a), .Y(y));
endmodule
"""

_WIRES_ONLY = """
module top(i0, i1, o0, o1);
  input i0; input i1;
  output o0; output o1;
  assign o0 = i0;
  assign o1 = i1;
endmodule
"""


@pytest.fixture
def tmp_path(tmp_path):
    """A ``.git`` marker, so the report's repo-relative layout path replays."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _request(tmp_path: Path, layout: dict, verilog: str, **options) -> dict:
    root = base._make_fake_pdk_library(
        tmp_path, "myvariant", "mylib", base._GATE_LEVEL_LIBRARY_SPICE
    )
    (tmp_path / "ref.v").write_text(verilog)
    return {
        "layout": {**layout, "top": "top"},
        "reference": {
            "netlist": str(tmp_path / "ref.v"),
            "top": "top",
            "form": "gate-level-verilog",
            "library": "mylib",
            "pdk": "myvariant",
            "pdk_root": root,
        },
        "options": options,
    }


def _spice(
    tmp_path: Path,
    header: str,
    body: str = "X1 a y mylib__inv_1",
    *,
    labels: list[list[str]] | None = None,
) -> dict:
    path = tmp_path / "layout.spice"
    path.write_text(
        f".subckt top {header}\n{body}\n.ends\n.subckt mylib__inv_1 A Y\n.ends\n"
    )
    if labels is not None:
        append_spice_port_labels(str(path), "top", [[names] for names in labels])
    return {"netlist": str(path)}


def _compare(tmp_path: Path, header: str, **kwargs) -> dict:
    options = kwargs.pop("options", {})
    # These synthetic decks model the extractor's separate record of the
    # individual texts. Legacy decks without that record are tested below.
    labels = [re.split(r"[,|]", token) for token in header.split()]
    layout = _spice(tmp_path, header, labels=labels, **kwargs)
    return run_lvs(json.dumps(_request(tmp_path, layout, _LANES, **options)))


def _of(report: dict, category: str) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == category]


def _regrouped(report: dict) -> dict[tuple[str, ...], list[list[str]]]:
    return {
        tuple(m["details"]["reference_ports"]): m["details"]["layout_groups"]
        for m in _of(report, _GROUPING)
    }


@pytest.mark.parametrize(
    "header",
    [
        "a y i0,o0 i1,o1",
        "a y i1,o1 i0,o0",
        "a y o0,i0 i1,o1",
        "a y i0|o0 i1|o1",
        "a y i0|I0|o0 i1|o1",
        # A label naming no reference pin is not counted.
        "a y i0,o0,net7 i1,o1",
    ],
)
def test_lanes_grouped_as_the_reference_match(tmp_path, header):
    report = _compare(tmp_path, header)

    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert not _of(report, _UNCHECKED)
    assert report["counts"]["pins"]["layout"] == report["counts"]["pins"]["reference"]


def test_swapped_lanes_mismatch_and_name_the_pins(tmp_path):
    report = _compare(tmp_path, "a y i0,o1 i1,o0")

    assert report["status"] == "mismatch"
    assert _regrouped(report) == {
        ("I0", "O0"): [["I0", "O1"], ["I1", "O0"]],
        ("I1", "O1"): [["I0", "O1"], ["I1", "O0"]],
    }
    assert report["category_error_counts"] == {_GROUPING: 2}
    assert not _of(report, "hints.rejected")
    finding = _of(report, _GROUPING)[0]
    assert finding["severity"] == "error"
    assert finding["net"]["layout"] == "I0|O1"
    assert "{I0, O0}" in finding["description"]
    assert "{I0, O1} and {I1, O0}" in finding["description"]


def test_open_lanes_mismatch(tmp_path):
    report = _compare(tmp_path, "a y i0 i1 o0 o1")

    assert report["status"] == "mismatch"
    assert _regrouped(report) == {
        ("I0", "O0"): [["I0"], ["O0"]],
        ("I1", "O1"): [["I1"], ["O1"]],
    }
    assert not _of(report, "hints.rejected")
    for finding in _of(report, _GROUPING):
        assert {
            key: finding["net"][key] for key in NULL_NET_IDENTITY
        } == NULL_NET_IDENTITY


def test_one_open_lane_leaves_the_other_alone(tmp_path):
    report = _compare(tmp_path, "a y i0 o0 i1,o1")

    assert report["status"] == "mismatch"
    assert _regrouped(report) == {("I0", "O0"): [["I0"], ["O0"]]}


@pytest.mark.parametrize(
    "header, instance, group",
    [
        ("a,i0,o0 y i1,o1", "a,i0,o0 y", ["A", "I0", "O0"]),
        ("a y,i0,o0 i1,o1", "a y,i0,o0", ["I0", "O0", "Y"]),
    ],
)
def test_a_lane_shorted_into_logic_mismatches(tmp_path, header, instance, group):
    report = _compare(tmp_path, header, body=f"X1 {instance} mylib__inv_1")

    assert report["status"] == "mismatch"
    (finding,) = _of(report, _GROUPING)
    assert finding["details"] == {
        "reference_ports": ["I0", "O0"],
        "layout_groups": [group],
        "layout_wired": True,
    }


def test_a_lane_port_wired_to_logic_mismatches(tmp_path):
    report = _compare(tmp_path, "i0 y o0 i1,o1", body="X1 i0 y mylib__inv_1")

    assert report["status"] == "mismatch"
    (finding,) = _of(report, _GROUPING)
    assert finding["details"]["layout_groups"] == [["I0"], ["O0"]]
    assert finding["details"]["layout_wired"] is True


@pytest.mark.parametrize(
    "header, unchecked",
    [
        # One lane is named well enough, the other is missing an output name.
        ("a y i0,o0 i1", {("I1", "O1"): ["O1"]}),
        ("a y i0,o0", {("I1", "O1"): ["I1", "O1"]}),
        ("a y i0 i1", {("I0", "O0"): ["O0"], ("I1", "O1"): ["O1"]}),
        ("a y i1 i0", {("I0", "O0"): ["O0"], ("I1", "O1"): ["O1"]}),
    ],
)
def test_too_few_names_is_said_not_to_be_checked(tmp_path, header, unchecked):
    report = _compare(tmp_path, header)

    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert {
        tuple(m["details"]["reference_ports"]): m["details"]["missing_ports"]
        for m in _of(report, _UNCHECKED)
    } == unchecked
    assert all(m["severity"] == "warning" for m in _of(report, _UNCHECKED))
    for finding in _of(report, _UNCHECKED):
        assert {
            key: finding["net"][key] for key in NULL_NET_IDENTITY
        } == NULL_NET_IDENTITY


def test_anchoring_off_leaves_the_compare_to_topology(tmp_path):
    report = _compare(
        tmp_path, "a y i0 i1 o0 o1", options={"anchor_top_level_pins": False}
    )

    assert not _of(report, _GROUPING)
    assert not _of(report, _UNCHECKED)


def test_internal_nets_named_like_lane_ports_are_not_read(tmp_path):
    """A wired net called ``A|Y`` after two cell pins is not ports ``a``/``y``."""
    verilog = """
    module top(in, out, a, y);
      input in; input a; output out; output y;
      wire w;
      assign y = a;
      mylib__inv_1 u1 (.A(in), .Y(w));
      mylib__inv_1 u2 (.A(w), .Y(out));
    endmodule
    """
    layout = _spice(
        tmp_path,
        "in out A|Y A|Y$1",
        "X1 in A|Y mylib__inv_1\nX2 A|Y out mylib__inv_1",
        labels=[["in"], ["out"], [], ["a", "y"]],
    )

    report = run_lvs(json.dumps(_request(tmp_path, layout, verilog)))

    assert report["status"] == "match"
    assert report["error_count"] == 0


def _gds(
    tmp_path: Path,
    wires: list[list[str]],
    *,
    child_labels: Sequence[str] = (),
    in_pad_cells: bool = False,
    layers: tuple[tuple[int, int], tuple[int, int]] = ((68, 20), (68, 5)),
) -> dict:
    """One sky130 conductor per entry, carrying that entry's labels."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    conductor, labels_layer = (layout.layer(*layer) for layer in layers)
    for row, labels in enumerate(wires):
        y = row * 2.0
        wire = kdb.DBox(0, y, 10, y + 0.3).to_itype(layout.dbu)
        top.shapes(conductor).insert(wire)
        for place, label in enumerate(labels):
            text = kdb.DText(label, 0.5 + 4 * place, y + 0.15).to_itype(layout.dbu)
            owner = layout.create_cell(f"pad_{label}") if in_pad_cells else top
            owner.shapes(labels_layer).insert(text)
            if in_pad_cells:
                top.insert(kdb.CellInstArray(owner.cell_index(), kdb.Trans()))
        if row < len(child_labels):
            child = layout.create_cell(f"child{row}")
            text = kdb.DText(child_labels[row], 9.5, y + 0.15).to_itype(layout.dbu)
            child.shapes(labels_layer).insert(text)
            top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    layout.write(str(tmp_path / "wires.gds"))
    return {"file": str(tmp_path / "wires.gds"), "deck": "sky130"}


_CORRECT = [["i0", "o0"], ["i1", "o1"]]
_SWAPPED = [["i0", "o1"], ["i1", "o0"]]
_OPEN = [["i0"], ["o0"], ["i1", "o1"]]


def _extracted(tmp_path: Path, capsys, layout: dict, *extra: str) -> dict:
    """The same GDS through ``klt extract``, as a ``layout.netlist``."""
    netlist = str(tmp_path / "extracted.spice")
    argv = ["extract", layout["file"], "--deck", "sky130", "--top", "top"]
    assert main([*argv, *extra, "-o", netlist, "--format", "json"]) == 0
    capsys.readouterr()
    return {"netlist": netlist}


@pytest.mark.parametrize("route", ["inline", "netlist"])
@pytest.mark.parametrize(
    "wires, status", [(_CORRECT, "match"), (_SWAPPED, "mismatch"), (_OPEN, "mismatch")]
)
def test_labelled_wires_from_gds(tmp_path, capsys, route, wires, status):
    layout = _gds(tmp_path, wires)
    if route == "netlist":
        layout = _extracted(tmp_path, capsys, layout)

    report = run_lvs(json.dumps(_request(tmp_path, layout, _WIRES_ONLY)))

    assert report["status"] == status
    assert bool(_of(report, _GROUPING)) is (status == "mismatch")
    assert not _of(report, _UNCHECKED)
    if status == "match":
        assert report["error_count"] == 0


@pytest.mark.parametrize("separator", ["|", ","])
@pytest.mark.parametrize("route", ["inline", "netlist"])
def test_literal_layout_label_does_not_name_two_ports(
    tmp_path, capsys, separator, route
):
    layout = _gds(tmp_path, [[f"i0{separator}o0"], [f"i1{separator}o1"]])
    if route == "netlist":
        layout = _extracted(tmp_path, capsys, layout)

    report = run_lvs(json.dumps(_request(tmp_path, layout, _WIRES_ONLY)))

    assert not _of(report, _GROUPING)
    assert report["counts"]["pins"]["layout"] == 2
    assert [m["details"]["missing_ports"] for m in _of(report, _UNCHECKED)] == [
        ["I0", "O0"],
        ["I1", "O1"],
    ]


@pytest.mark.parametrize("top_cell_pins", [False, True])
def test_child_labels_do_not_change_top_cell_wire_grouping(tmp_path, top_cell_pins):
    layout = _gds(tmp_path, _CORRECT, child_labels=["o1", "o0"])
    layout["top_cell_pins"] = top_cell_pins

    report = run_lvs(json.dumps(_request(tmp_path, layout, _WIRES_ONLY)))

    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert not _of(report, _UNCHECKED)
    assert report["counts"]["pins"]["layout"] == 4


@pytest.mark.parametrize("route", ["inline", "netlist"])
def test_child_labels_cannot_supply_missing_top_cell_ports(tmp_path, capsys, route):
    layout = _gds(tmp_path, [["i0"], ["i1"]], child_labels=["o0", "o1"])
    if route == "netlist":
        layout = _extracted(tmp_path, capsys, layout)

    report = run_lvs(json.dumps(_request(tmp_path, layout, _WIRES_ONLY)))

    assert not _of(report, _GROUPING)
    assert report["counts"]["pins"]["layout"] == 2
    assert [m["details"]["missing_ports"] for m in _of(report, _UNCHECKED)] == [
        ["O0"],
        ["O1"],
    ]


@pytest.mark.parametrize("strict_pin_count", [False, True])
def test_same_port_spelled_twice_on_a_wire_creates_one_pin(tmp_path, strict_pin_count):
    layout = _gds(tmp_path, [["i0", "I0", "o0"], ["i1", "o1"]])
    request = _request(
        tmp_path, layout, _WIRES_ONLY, strict_top_level_pin_count=strict_pin_count
    )

    report = run_lvs(json.dumps(request))

    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert not _of(report, _UNCHECKED)
    assert report["counts"]["pins"]["layout"] == 4


@pytest.mark.parametrize(
    "wires, child_labels, pin_count, unchecked",
    [
        (_CORRECT, ["o1", "o0"], 4, 0),
        ([["i0|o0"], ["i1|o1"]], [], 2, 2),
    ],
)
def test_checkpoint_keeps_drawn_port_evidence(
    tmp_path, wires, child_labels, pin_count, unchecked
):
    layout = _gds(tmp_path, wires, child_labels=child_labels)
    request = _request(tmp_path, layout, _WIRES_ONLY, keep_extracted=True)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    first = run_lvs(str(path))
    request["options"] = {"resume_extract": True}
    path.write_text(json.dumps(request))

    resumed = run_lvs(str(path))

    assert resumed["layout_checkpoint"]["resumed"] is True
    assert resumed["status"] == first["status"]
    for report in (first, resumed):
        assert not _of(report, _GROUPING)
        assert len(_of(report, _UNCHECKED)) == unchecked
        assert report["counts"]["pins"]["layout"] == pin_count


def test_checkpoint_without_top_pin_evidence_is_extracted_again(tmp_path):
    layout = _gds(tmp_path, [["i0|o0"], ["i1|o1"]])
    request = _request(tmp_path, layout, _WIRES_ONLY, keep_extracted=True)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    run_lvs(str(path))
    sidecar = tmp_path / ".klt" / "lvs" / "top.spice.checkpoint.json"
    record = json.loads(sidecar.read_text())
    del record["state"]["selected_pin_islands"]
    sidecar.write_text(json.dumps(record))
    request["options"] = {"resume_extract": True}
    path.write_text(json.dumps(request))

    report = run_lvs(str(path))

    assert report["layout_checkpoint"]["resumed"] is False
    assert "no selected pin label evidence" in report["layout_checkpoint"]["reason"]
    assert len(_of(report, _UNCHECKED)) == 2


@pytest.mark.parametrize("damage", ["missing-slot", "unpartitioned-names"])
def test_incomplete_checkpoint_pin_evidence_cannot_bind_to_the_wrong_wire(
    tmp_path, damage
):
    layout = _gds(tmp_path, _CORRECT)
    request = _request(tmp_path, layout, _WIRES_ONLY, keep_extracted=True)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    run_lvs(str(path))
    sidecar = tmp_path / ".klt" / "lvs" / "top.spice.checkpoint.json"
    record = json.loads(sidecar.read_text())
    if damage == "missing-slot":
        del record["state"]["selected_pin_islands"][0]
    else:
        record["state"]["selected_pin_islands"][0] = ["i0", "o0"]
    sidecar.write_text(json.dumps(record))
    request["options"] = {"resume_extract": True}
    path.write_text(json.dumps(request))

    report = run_lvs(str(path))

    assert not _of(report, _GROUPING)
    assert len(_of(report, _UNCHECKED)) == 2
