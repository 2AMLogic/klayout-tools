"""Issue #9935: a boolean ``options.flatten_reference`` keeps the pin-only
stubs that pair with the layout's abstracted black boxes.

A ``gate-level-verilog`` reference behind a wrapper module is the shape
``docs/cli/lvs.md`` names ``flatten_reference: true`` for: the wrapper and
the design's own modules are flattened, but the library-cell stubs the
conversion wrote must survive, or nothing can pair with the pin-only black
boxes a ``klt extract --abstract-cells`` layout netlist carries. Before the
fix ``true`` was a bare ``Netlist.flatten()``, which inlined every stub away
(a stub has no devices, so flattening it just deletes the instance): the
compare paired nothing, reported ``status: "mismatch"`` with 0 nets matched
and every anchored top-level pin as ``hints.rejected``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_layout_stage import _stack_normalise
from klayout_tools.verilog_netlist import (
    convert_gate_level_verilog,
    parse_subckt_pin_orders,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: A standard-cell library whose every cell declares the supplies (the shape
#: ``_gate_level_power_request`` in ``test_lvs.py`` uses).
_LIBRARY = (
    ".subckt mylib__inv_1 A VGND VNB VPB VPWR Y\n.ends\n"
    ".subckt mylib__buf_1 A VGND VNB VPB VPWR Y\n.ends\n"
)

#: Hand-written to mirror exactly what ``klt extract --abstract-cells
#: 'mylib__*'`` writes for the design below: one top circuit calling a
#: pin-only black box per standard cell (issue #620's black-box shape).
_LAYOUT = """
.subckt top in mid out VPWR VGND
X1 in mid VGND VPWR mylib__inv_1
X2 mid out VGND VPWR mylib__buf_1
.ends
.subckt mylib__inv_1 A Y VGND VPWR
.ends
.subckt mylib__buf_1 A Y VGND VPWR
.ends
"""

#: A flat transistor-level extraction of the same block: no circuit named
#: after a library cell, so no stub has a layout counterpart to pair with.
_FLAT_LAYOUT = """
.subckt top in mid out VPWR VGND
M1 mid in VGND VPWR nfet W=1U L=0.15U
M2 out mid VGND VPWR nfet W=1U L=0.15U
.ends
"""

_BLOCK = """
module top(in, mid, out);
  input in;
  output mid;
  output out;
  mylib__inv_1 u1 (.A(in), .Y(mid));
  mylib__buf_1 u2 (.A(mid), .Y(out));
endmodule
"""

#: The same block behind a one-instance wrapper (compare 2 and 3 of the
#: issue): the design's own module hierarchy ``flatten_reference`` is for.
_WRAPPER = (
    _BLOCK
    + """
module wrapper(in, mid, out);
  input in;
  output mid;
  output out;
  top u_core (.in(in), .mid(mid), .out(out));
endmodule
"""
)

_STUBS = {"MYLIB__INV_1", "MYLIB__BUF_1"}
_KEPT_NOTE = "kept un-flattened: MYLIB__BUF_1, MYLIB__INV_1"


def _make_pdk(root: Path, cells: str = _LIBRARY) -> str:
    variant, library = "myvariant", "mylib"
    (root / variant / "libs.tech").mkdir(parents=True, exist_ok=True)
    lib_dir = root / variant / "libs.ref" / library / "spice"
    lib_dir.mkdir(parents=True, exist_ok=True)
    (lib_dir / f"{library}.spice").write_text(cells)
    return str(root)


def _lvs(
    tmp_path: Path,
    verilog: str = _WRAPPER,
    top: str = "wrapper",
    layout: str = _LAYOUT,
    cells: str = _LIBRARY,
    **options: Any,
) -> dict[str, Any]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "layout.spice").write_text(layout)
    (tmp_path / "ref.v").write_text(verilog)
    request: dict[str, Any] = {
        "layout": {"netlist": str(tmp_path / "layout.spice"), "top": "top"},
        "reference": {
            "netlist": str(tmp_path / "ref.v"),
            "top": top,
            "form": "gate-level-verilog",
            "library": "mylib",
            "pdk": "myvariant",
            "pdk_root": _make_pdk(tmp_path / "pdk_install", cells),
        },
    }
    if options:
        request["options"] = options
    return run_lvs(json.dumps(request))


def _flattened(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [m for m in report["mismatches"] if m["category"] == "topology.flattened"]


def _paired_circuits(report: dict[str, Any]) -> set[tuple[str, str]]:
    """``(layout circuit, reference circuit)`` the comparer actually paired."""
    return {
        (e["layout_circuit"], e["reference_circuit"])
        for e in report["net_correspondence"]
        if e["layout_circuit"] and e["reference_circuit"]
    }


def test_bare_block_matches(tmp_path):
    """Compare 1 of the issue: the block's own Verilog against the abstracted
    layout is the pairing the fix has to preserve."""
    report = _lvs(tmp_path, _BLOCK, "top")
    assert report["status"] == "match"
    assert _paired_circuits(report) == {
        ("MYLIB__INV_1", "MYLIB__INV_1"),
        ("MYLIB__BUF_1", "MYLIB__BUF_1"),
        ("TOP", "TOP"),
    }


def test_wrapper_without_flatten_is_an_expected_mismatch(tmp_path):
    """Compare 2 of the issue: a flat layout against a hierarchical reference
    cannot match, and stays that way -- the fix is scoped to ``true``."""
    report = _lvs(tmp_path)
    assert report["status"] == "mismatch"
    assert _flattened(report) == []


def test_flatten_reference_true_keeps_the_stubs_and_matches(tmp_path):
    """Compare 3 of the issue, the defect: ``true`` now flattens the wrapper
    and the block but leaves the library stubs, which still pair with the
    layout's black boxes -- the same verdict and net count as compare 1."""
    bare = _lvs(tmp_path / "bare", _BLOCK, "top")
    report = _lvs(tmp_path / "wrapped", flatten_reference=True)
    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert report["counts"]["nets"] == bare["counts"]["nets"]
    assert _paired_circuits(report) == {
        ("MYLIB__INV_1", "MYLIB__INV_1"),
        ("MYLIB__BUF_1", "MYLIB__BUF_1"),
        ("TOP", "WRAPPER"),
    }


def test_flatten_reference_true_no_longer_rejects_every_anchor(tmp_path):
    """With the stubs paired the default ``anchor_top_level_pins`` binds the
    three shared top-level pins instead of refusing each one."""
    report = _lvs(tmp_path, flatten_reference=True)
    assert "hints.rejected" not in report["category_counts"]
    assert "topology.hierarchy_mismatch" not in report["category_counts"]
    assert report["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 3,
    }
    anchored = [
        m
        for m in report["mismatches"]
        if m["category"] == "topology.top_level_pins_anchored"
    ]
    assert len(anchored) == 1


def test_flattened_disclosure_excludes_the_kept_stubs(tmp_path):
    """``topology.flattened`` counts only the circuits it collapsed (the
    wrapper and the block) and names the stubs it left alone."""
    report = _lvs(tmp_path, flatten_reference=True)
    (entry,) = _flattened(report)
    assert entry["side"] == "reference"
    assert entry["severity"] == "warning"
    assert (
        "2 circuit(s) were collapsed into 1 top-level circuit(s)"
        in (entry["description"])
    )
    assert _KEPT_NOTE in entry["description"]


def test_keep_list_form_still_matches(tmp_path):
    """The documented workaround (a keep-list of circuit globs) is unchanged."""
    report = _lvs(tmp_path, flatten_reference=["mylib__*"])
    assert report["status"] == "match"
    (entry,) = _flattened(report)
    assert _KEPT_NOTE in entry["description"]
    assert (
        "2 circuit(s) were collapsed into 1 top-level circuit(s)"
        in (entry["description"])
    )


def test_a_layout_without_black_boxes_flattens_as_before(tmp_path):
    """Nothing pairs with the stubs when the layout is transistor-level, so
    nothing is kept and ``true`` is the bare ``Netlist.flatten()`` of before."""
    report = _lvs(tmp_path, layout=_FLAT_LAYOUT, flatten_reference=True)
    (entry,) = _flattened(report)
    assert (
        "4 circuit(s) were collapsed into 1 top-level circuit(s)"
        in (entry["description"])
    )
    assert "kept un-flattened" not in entry["description"]
    assert _paired_circuits(report) == set()


def _read(tmp_path: Path, name: str, text: str) -> kdb.Netlist:
    path = tmp_path / name
    path.write_text(text)
    netlist = kdb.Netlist()
    netlist.read(str(path), kdb.NetlistSpiceReader())
    return netlist


def _converted_reference(tmp_path: Path) -> kdb.Netlist:
    """The reference as ``read_reference_netlist`` produces it: the gate-level
    conversion of the wrapper design, read back through the SPICE reader."""
    return _read(
        tmp_path,
        "ref.spice",
        convert_gate_level_verilog(
            _WRAPPER, pin_order_lookup=parse_subckt_pin_orders(_LIBRARY).get
        ),
    )


def _opts(**overrides: Any) -> SimpleNamespace:
    settings = {
        "normalize_stacks": True,
        "flatten_layout": False,
        "flatten_reference": True,
        "finfet_layout": False,
        "supply_nets": [],
    }
    return SimpleNamespace(**{**settings, **overrides})


#: ``_stack_normalise`` receives the request, not the resolved stage values.
_GATE_LEVEL_REQUEST = {
    "layout": {"top": "top"},
    "reference": {"top": "wrapper", "form": "gate-level-verilog"},
}


def test_normalize_stacks_path_resolves_the_same_keep_list(tmp_path):
    """With ``options.normalize_stacks`` the reference flatten is deferred to
    ``_stack_normalise``; a boolean there spares the same stubs."""
    reference = _converted_reference(tmp_path)
    layout = _read(tmp_path, "layout.spice", _LAYOUT)
    warnings: list[dict[str, Any]] = []
    _stack_normalise((layout, reference), _GATE_LEVEL_REQUEST, _opts(), warnings)
    assert {c.name for c in reference.each_circuit()} == {"WRAPPER", *_STUBS}
    wrapper = reference.circuit_by_name("WRAPPER")
    assert {sc.circuit_ref().name for sc in wrapper.each_subcircuit()} == _STUBS
    (entry,) = warnings
    assert entry["category"] == "topology.flattened"
    assert _KEPT_NOTE in entry["description"]


def test_normalize_stacks_keep_list_is_taken_as_given(tmp_path):
    reference = _converted_reference(tmp_path)
    layout = _read(tmp_path, "layout.spice", _LAYOUT)
    _stack_normalise(
        (layout, reference),
        _GATE_LEVEL_REQUEST,
        _opts(flatten_reference=["nope*"]),
        [],
    )
    assert [c.name for c in reference.each_circuit()] == ["WRAPPER"]


@pytest.mark.parametrize("form", [None, "plain-element", "subckt-call"])
def test_a_non_gate_level_reference_keeps_nothing(tmp_path, form):
    """The pairing is the gate-level conversion's stubs only: a reference of
    any other form flattens exactly as before, paired stub or no stub (the
    keep-list form is its escape hatch, issue #5322)."""
    layout = _read(
        tmp_path,
        "layout.spice",
        ".SUBCKT LEAF A B\n.ENDS\n.SUBCKT TOP A B\nX1 A B LEAF\n.ENDS\n",
    )
    reference = _read(
        tmp_path,
        "ref.spice",
        ".SUBCKT LEAF A B\n.ENDS\n.SUBCKT MID A B\nX1 A B LEAF\n.ENDS\n"
        ".SUBCKT TOP A B\nXM A B MID\n.ENDS\n",
    )
    request = {
        "layout": {"top": "TOP"},
        "reference": {"top": "TOP", "form": form or "plain-element"},
    }
    warnings: list[dict[str, Any]] = []
    _stack_normalise((layout, reference), request, _opts(), warnings)
    assert [c.name for c in reference.each_circuit()] == ["TOP"]
    (entry,) = warnings
    assert (
        "3 circuit(s) were collapsed into 1 top-level circuit(s)"
        in (entry["description"])
    )
    assert "kept un-flattened" not in entry["description"]


def test_a_same_named_circuit_with_a_body_is_not_a_stub(tmp_path):
    """Only a pin-only circuit pairs with a black box: a reference circuit of
    the cell's name that carries devices is flattened as before."""
    layout = _read(
        tmp_path,
        "layout.spice",
        ".SUBCKT SC_BUF A Y\n.ENDS\n.SUBCKT TOP A Y\nX1 A Y SC_BUF\n.ENDS\n",
    )
    reference = _read(
        tmp_path,
        "ref.spice",
        ".SUBCKT SC_BUF A Y\nM1 Y A 0 0 nfet W=1U L=0.15U\n.ENDS\n"
        ".SUBCKT TOP A Y\nX1 A Y SC_BUF\n.ENDS\n",
    )
    request = {
        "layout": {"top": "TOP"},
        "reference": {"top": "TOP", "form": "gate-level-verilog"},
    }
    warnings: list[dict[str, Any]] = []
    _stack_normalise((layout, reference), request, _opts(), warnings)
    assert [c.name for c in reference.each_circuit()] == ["TOP"]
    assert any(True for _ in reference.circuit_by_name("TOP").each_device())
    assert "kept un-flattened" not in warnings[0]["description"]


def test_a_stub_whose_layout_counterpart_has_devices_is_not_kept(tmp_path):
    """The mirror image: a layout circuit of the stub's name that is not a
    black box (a hierarchical extraction with the cell's devices in it) is
    not something a pin-only stub pairs with."""
    layout = _read(
        tmp_path,
        "layout.spice",
        ".SUBCKT SC_BUF A Y\nM1 Y A 0 0 nfet W=1U L=0.15U\n.ENDS\n"
        ".SUBCKT TOP A Y\nX1 A Y SC_BUF\n.ENDS\n",
    )
    reference = _read(
        tmp_path,
        "ref.spice",
        ".SUBCKT SC_BUF A Y\n.ENDS\n.SUBCKT TOP A Y\nX1 A Y SC_BUF\n.ENDS\n",
    )
    request = {
        "layout": {"top": "TOP"},
        "reference": {"top": "TOP", "form": "gate-level-verilog"},
    }
    _stack_normalise((layout, reference), request, _opts(), [])
    assert [c.name for c in reference.each_circuit()] == ["TOP"]


# Issue #9935: GDS-start with `layout.abstract_cells` -- the extracted black
# boxes pair with the stubs by name, the same way a pre-extracted netlist's do.
def _gds_abstract_lvs(tmp_path: Path, flatten: Any) -> dict[str, Any]:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_extract as te

    gds = te._write_gds(te._make_abstract_cells_layout(), tmp_path / "arr.gds")
    (tmp_path / "ref.v").write_text(
        "module top(I1A, I1Y, I2A, I2Y);\n"
        "  input I1A, I2A;\n"
        "  output I1Y, I2Y;\n"
        "  SC_BUF x1 (.A(I1A), .Y(I1Y));\n"
        "  SC_BUF x2 (.A(I2A), .Y(I2Y));\n"
        "endmodule\n"
        "module wrapper(I1A, I1Y, I2A, I2Y);\n"
        "  input I1A, I2A;\n"
        "  output I1Y, I2Y;\n"
        "  top u_core (.I1A(I1A), .I1Y(I1Y), .I2A(I2A), .I2Y(I2Y));\n"
        "endmodule\n"
    )
    (tmp_path / "lib.spice").write_text(".subckt SC_BUF A Y\n.ends\n")
    request = {
        "layout": {
            "file": str(gds),
            "deck": "sky130",
            "top": "TOP",
            "top_cell_pins": True,
            "abstract_cells": ["SC_BUF"],
        },
        "reference": {
            "netlist": str(tmp_path / "ref.v"),
            "top": "wrapper",
            "form": "gate-level-verilog",
            "library": "sc",
            "pdk": "myvariant",
            "pdk_root": _make_pdk_library(tmp_path),
        },
        "options": {"flatten_reference": flatten},
    }
    (tmp_path / "request.json").write_text(json.dumps(request))
    return run_lvs(str(tmp_path / "request.json"))


def _make_pdk_library(tmp_path: Path) -> str:
    root = tmp_path / "pdk_install"
    (root / "myvariant" / "libs.tech").mkdir(parents=True, exist_ok=True)
    lib_dir = root / "myvariant" / "libs.ref" / "sc" / "spice"
    lib_dir.mkdir(parents=True, exist_ok=True)
    (lib_dir / "sc.spice").write_text(".subckt SC_BUF A Y\n.ends\n")
    return str(root)


def test_gds_start_abstracted_wrapper_matches_with_true(tmp_path):
    report = _gds_abstract_lvs(tmp_path, True)
    assert report["status"] == "match", report["mismatches"]
    (entry,) = _flattened(report)
    assert (
        "2 circuit(s) were collapsed into 1 top-level circuit(s)"
        in (entry["description"])
    )
    assert "kept un-flattened: SC_BUF" in entry["description"]
    assert ("SC_BUF", "SC_BUF") in _paired_circuits(report)


_FILLER_LAYOUT = """
.subckt inv a y vdd vss
m0 y a vss vss nfet W=1U L=0.15U
m1 y a vdd vdd pfet W=1U L=0.15U
.ends
.subckt fill vdd vss
.ends
.subckt tap vdd vss
.ends
.subckt decap vdd vss
.ends
.subckt top a y vdd vss
x1 a y vdd vss inv
.ends
"""

_FLAT_INVERTER = """
.subckt top a y vdd vss
m0 y a vss vss nfet W=1U L=0.15U
m1 y a vdd vdd pfet W=1U L=0.15U
.ends
"""


def test_flatten_layout_names_the_cells_nothing_instantiates(tmp_path):
    """Issue #10816: a called leaf under the top and three device-less cells
    nothing instantiates. They used to be counted as further top-level
    circuits -- four for a block with one top -- and named nowhere."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "layout.spice").write_text(_FILLER_LAYOUT)
    (tmp_path / "ref.spice").write_text(_FLAT_INVERTER)
    report = run_lvs(
        json.dumps(
            {
                "layout": {"netlist": str(tmp_path / "layout.spice"), "top": "top"},
                "reference": {"netlist": str(tmp_path / "ref.spice"), "top": "top"},
                "options": {"flatten_layout": True},
            }
        )
    )
    assert report["status"] == "match", report["mismatches"]
    (entry,) = _flattened(report)
    assert entry["description"] == (
        "options.flatten_layout flattened the layout netlist before comparing: "
        "5 circuit(s) were collapsed into 1 top-level circuit(s), substituting "
        "every subcircuit-call instance in place; 3 circuit(s) that nothing "
        "instantiates are pruned before the compare: DECAP, FILL, TAP (no devices)"
        " -- this compare verified topology only after removing the original "
        'hierarchy boundaries on this side (see docs/cli/lvs.md, "topology.flattened")'
    )
