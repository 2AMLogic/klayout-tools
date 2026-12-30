"""Issue #11995: a logic cell the abstracted layout netlist lacks altogether
(no instance, no ``.subckt``) is not a ``match`` under
``options.flatten_reference: true``.

A boolean ``true`` kept a ``gate-level-verilog`` library stub only when the
layout declared its name. With no declaration the flatten deleted the
reference instance, so nothing was left to report as missing.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_layout_stage import _stack_normalise
from lvs_composite_support import LIBRARY as _COMPOSITE_LIBRARY
from lvs_composite_support import VERILOG as _COMPOSITE_VERILOG
from lvs_composite_support import write_inputs
from test_lvs_flatten_reference_abstracted_stubs import (
    _BLOCK,
    _GATE_LEVEL_REQUEST,
    _LAYOUT,
    _LIBRARY,
    _STUBS,
    _WRAPPER,
    _converted_reference,
    _flattened,
    _lvs,
    _opts,
    _read,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_BUF_CALL = "X2 mid out VGND VPWR mylib__buf_1\n"
_BUF_BLOCK = ".subckt mylib__buf_1 A Y VGND VPWR\n.ends\n"
_NO_BUF = _LAYOUT.replace(_BUF_CALL, "").replace(_BUF_BLOCK, "")
_NO_CELLS = ".subckt top in mid out VPWR VGND\n.ends\n"

_ABSENT = pytest.mark.parametrize(
    "layout", [_NO_BUF, _NO_CELLS], ids=["one-cell-type", "every-cell"]
)
_DESIGNS = pytest.mark.parametrize(
    ("verilog", "top"),
    [(_BLOCK, "top"), (_WRAPPER, "wrapper")],
    ids=["bare", "wrapper"],
)


@_DESIGNS
@_ABSENT
def test_a_cell_the_layout_lacks_is_reported(tmp_path, verilog, top, layout):
    report = _lvs(tmp_path, verilog, top, layout=layout, flatten_reference=True)
    assert report["status"] == "mismatch", report["mismatches"]
    assert report["error_count"] > 0


@_ABSENT
def test_the_disclosure_names_the_stub_kept_for_the_missing_cell(tmp_path, layout):
    report = _lvs(tmp_path, layout=layout, flatten_reference=True)
    (entry,) = _flattened(report)
    assert "MYLIB__BUF_1" in entry["description"].split("kept un-flattened: ")[1]


@pytest.mark.parametrize(
    ("layout", "status"),
    [(_LAYOUT, "match"), (_NO_BUF, "mismatch"), (_NO_CELLS, "mismatch")],
    ids=["complete", "one-cell-type", "every-cell"],
)
def test_with_the_layout_flattened_too(tmp_path, layout, status):
    """``flatten_layout`` inlines the black boxes it was given, so a cell the
    layout declared keeps its old verdict and one it never had is reported."""
    report = _lvs(tmp_path, layout=layout, flatten_reference=True, flatten_layout=True)
    assert report["status"] == status, report["mismatches"]


@pytest.mark.parametrize("flatten_layout", [False, True])
@pytest.mark.parametrize(
    ("layout", "kept"),
    [(_NO_BUF, {"MYLIB__BUF_1"}), (_NO_CELLS, _STUBS)],
    ids=["one-cell-type", "every-cell"],
)
def test_normalize_stacks_keeps_the_absent_stubs(
    tmp_path, layout, kept, flatten_layout
):
    """The deferred flatten of ``options.normalize_stacks`` leaves the
    reference instance for the compare to report."""
    reference = _converted_reference(tmp_path)
    netlists = (_read(tmp_path, "layout.spice", layout), reference)
    opts = _opts(flatten_layout=flatten_layout)
    _stack_normalise(netlists, _GATE_LEVEL_REQUEST, opts, [])
    wrapper = reference.circuit_by_name("WRAPPER")
    instances = {sc.circuit_ref().name for sc in wrapper.each_subcircuit()}
    # Under flatten_layout a declared black box vanishes from both sides.
    assert instances >= kept
    if not flatten_layout:
        assert instances == _STUBS


_PHYSICAL = ".subckt mylib__tap_1 VGND VNB VPB VPWR\n.ends\n"
_POWERED = """
module top(in, mid, out, VPWR, VGND, VPB, VNB);
  input in;
  inout VPWR, VGND, VPB, VNB;
  output mid;
  output out;
  mylib__inv_1 u1 (.A(in), .Y(mid));
  mylib__buf_1 u2 (.A(mid), .Y(out));
  mylib__tap_1 t0 (.VPWR(VPWR), .VGND(VGND), .VPB(VPB), .VNB(VNB));
endmodule
"""


@pytest.mark.parametrize("supply_nets", [None, []], ids=["default", "disabled"])
def test_a_rail_only_stub_the_layout_lacks_still_flattens_away(tmp_path, supply_nets):
    """A tap has no signal pin, sky130's ``VPB``/``VNB`` well ties included,
    whatever ``options.supply_nets`` holds."""
    extra = {} if supply_nets is None else {"supply_nets": supply_nets}
    report = _lvs(
        tmp_path,
        _POWERED,
        "top",
        cells=_LIBRARY + _PHYSICAL,
        flatten_reference=True,
        **extra,
    )
    for entry in _flattened(report):
        assert "MYLIB__TAP_1" not in entry["description"]
    assert report["status"] == "match", report["mismatches"]


_FEEDTHROUGH = """
module feed(a, y);
  input a;
  output y;
  assign y = a;
endmodule
module top(in, mid, out);
  input in;
  output mid;
  output out;
  wire w;
  feed f0 (.a(in), .y(w));
  mylib__inv_1 u1 (.A(w), .Y(mid));
  mylib__buf_1 u2 (.A(mid), .Y(out));
endmodule
"""


def test_a_feedthrough_module_still_flattens_to_join_its_nets(tmp_path):
    """``feed`` has nothing in it and the layout has no circuit of its name,
    but it ties two pins to one net: it is wiring, not a missing cell."""
    report = _lvs(tmp_path, _FEEDTHROUGH, "top", flatten_reference=True)
    assert report["status"] == "match", report["mismatches"]


# A composite reference's layout holds the analog devices, so only the Verilog
# half says which of its stubs stand for cells.
_BUF_LIBRARY = ".subckt mylib__buf_1 A VGND VPB VPWR X\n.ends\n"
_EXTRA_BUF = _COMPOSITE_VERILOG.replace(
    "  mylib__tap_1 t0 ();",
    "  wire spare;\n  mylib__buf_1 u2 (.A(y), .X(spare));\n  mylib__tap_1 t0 ();",
)


@pytest.mark.parametrize(
    ("verilog", "status"),
    [(_COMPOSITE_VERILOG, "match"), (_EXTRA_BUF, "mismatch")],
    ids=["complete", "cell-absent"],
)
def test_composite_reference_beside_analog_devices(tmp_path, verilog, status):
    request: dict[str, Any] = write_inputs(
        tmp_path, verilog=verilog, library=_COMPOSITE_LIBRARY + _BUF_LIBRARY
    )
    request["options"] = {"flatten_reference": True}
    (tmp_path / "request.json").write_text(json.dumps(request))
    report = run_lvs(str(tmp_path / "request.json"))
    assert report["status"] == status, report["mismatches"]
