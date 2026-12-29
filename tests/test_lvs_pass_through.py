"""Top-level pins joined only by a wire are paired by their names (#12104).

``NetlistComparer`` cannot tell such nets apart, so a gate-level reference's
``assign o0 = i0; assign o1 = i1;`` compared ``match`` against lanes that were
open or left unpaired, and a layout carrying both labels of a lane on one net
never matched at all.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

import test_lvs as base
from klayout_tools.cli import main
from klayout_tools.lvs import run_lvs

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


def _spice(tmp_path: Path, header: str, body: str = "X1 a y mylib__inv_1") -> dict:
    path = tmp_path / "layout.spice"
    path.write_text(
        f".subckt top {header}\n{body}\n.ends\n.subckt mylib__inv_1 A Y\n.ends\n"
    )
    return {"netlist": str(path)}


def _compare(tmp_path: Path, header: str, **kwargs) -> dict:
    options = kwargs.pop("options", {})
    layout = _spice(tmp_path, header, **kwargs)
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


def test_a_name_on_two_layout_nets_is_not_checked(tmp_path):
    report = _compare(tmp_path, "a y i0|o0 i0|o0$1 i1|o1")

    (warning,) = _of(report, _UNCHECKED)
    assert warning["details"]["repeated_ports"] == ["I0", "O0"]
    assert report["status"] == "mismatch"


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
    )

    report = run_lvs(json.dumps(_request(tmp_path, layout, verilog)))

    assert report["status"] == "match"
    assert report["error_count"] == 0


def _gds(tmp_path: Path, wires: list[list[str]]) -> dict:
    """One sky130 met1 wire per entry, carrying that entry's labels."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    for row, labels in enumerate(wires):
        y = row * 2.0
        wire = kdb.DBox(0, y, 10, y + 0.3).to_itype(layout.dbu)
        top.shapes(layout.layer(68, 20)).insert(wire)
        for place, label in enumerate(labels):
            text = kdb.DText(label, 0.5 + 4 * place, y + 0.15).to_itype(layout.dbu)
            top.shapes(layout.layer(68, 5)).insert(text)
    layout.write(str(tmp_path / "wires.gds"))
    return {"file": str(tmp_path / "wires.gds"), "deck": "sky130"}


_CORRECT = [["i0", "o0"], ["i1", "o1"]]
_SWAPPED = [["i0", "o1"], ["i1", "o0"]]
_OPEN = [["i0"], ["o0"], ["i1", "o1"]]


def _extracted(tmp_path: Path, capsys, wires: list[list[str]]) -> dict:
    """The same GDS through ``klt extract``, as a ``layout.netlist``."""
    layout = _gds(tmp_path, wires)
    netlist = str(tmp_path / "extracted.spice")
    argv = ["extract", layout["file"], "--deck", "sky130", "--top", "top"]
    assert main([*argv, "-o", netlist, "--format", "json"]) == 0
    capsys.readouterr()
    return {"netlist": netlist}


@pytest.mark.parametrize("route", ["inline", "netlist"])
@pytest.mark.parametrize(
    "wires, status", [(_CORRECT, "match"), (_SWAPPED, "mismatch"), (_OPEN, "mismatch")]
)
def test_labelled_wires_from_gds(tmp_path, capsys, route, wires, status):
    if route == "inline":
        layout = _gds(tmp_path, wires)
    else:
        layout = _extracted(tmp_path, capsys, wires)

    report = run_lvs(json.dumps(_request(tmp_path, layout, _WIRES_ONLY)))

    assert report["status"] == status
    assert bool(_of(report, _GROUPING)) is (status == "mismatch")
    assert not _of(report, _UNCHECKED)
    if status == "match":
        assert report["error_count"] == 0
