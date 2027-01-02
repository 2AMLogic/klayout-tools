"""Yosys reprocessing a parameterized top in ``klt equiv`` (#12625).

The unsized mask needs the derived child's port width. Yosys reprocesses
the top once that child exists and can give it a $paramod name.
"""

from __future__ import annotations

import json
import shutil

import pytest

from klayout_tools.cli import main
from klayout_tools.equiv import run_equiv
from test_synthesize_equiv_gate import _write, _write_request

pytestmark = pytest.mark.skipif(shutil.which("yosys") is None, reason="needs yosys")
needs_sim = pytest.mark.skipif(
    not (shutil.which("iverilog") and shutil.which("vvp")),
    reason="simulation needs iverilog and vvp",
)

_MASKED_PARITY = """\
module child #(parameter N=1) (input [N-1:0] a, mask, output p);
  assign p = ^(a & mask);
endmodule
module top #(parameter W=2, INV=0) (input [3:0] a, output y);
  wire p;
  child #(.N(W)) u (.a(a[W-1:0]), .mask('1), .p(p));
  assign y = p ^ INV[0];
endmodule
"""


def _parity_request(tmp_path, rtl=_MASKED_PARITY, flat="assign y = ~^a;"):
    _write(tmp_path / "top.sv", rtl)
    _write(
        tmp_path / "flat.v", f"module flat(input [3:0] a, output y); {flat} endmodule\n"
    )
    return {
        "engine": "yosys-sequential",
        "gold": {"top": "top", "sources": ["top.sv"], "parameters": {"W": 4, "INV": 1}},
        "gate": {"top": "flat", "sources": ["flat.v"]},
    }


@pytest.mark.parametrize("engine", ["yosys-sequential", "yosys"])
@pytest.mark.parametrize(
    ("side", "mask"),
    [("gold", "'1"), ("gate", "'1"), ("gold", "{W{1'b1}}")],
    ids=["gold", "gate", "explicit-width"],
)
@pytest.mark.parametrize(
    ("op", "status", "exit_code"),
    [
        ("~^", "equivalent", 0),
        pytest.param("^", "counterexample", 3, marks=needs_sim),
    ],
)
def test_equiv_compares_elaborated_top(
    tmp_path, capsys, engine, side, mask, op, status, exit_code
):
    rtl = _MASKED_PARITY.replace("'1", mask)
    request = _parity_request(tmp_path, rtl, f"assign y = {op}a;")
    request["engine"] = engine
    if side == "gate":
        request["gold"], request["gate"] = request["gate"], request["gold"]
    path = _write_request(tmp_path / "request.json", request)

    assert main(["equiv", path, "--format", "json"]) == exit_code
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == status
    assert report[side]["top"] == "top"
    assert report[side]["parameters"] == {"W": 4, "INV": 1}
    if status == "counterexample":
        assert report["counterexample"]["confirmed_by_simulation"] is True


def test_equiv_maps_ports_on_reprocessed_gate(tmp_path):
    # One override gives an unhashed $paramod name and leaves INV at zero.
    rtl = _MASKED_PARITY.replace(" y", " z")
    request = _parity_request(tmp_path, rtl, "assign y = ^a;")
    request["gold"], request["gate"] = request["gate"], request["gold"]
    request["gate"]["parameters"] = {"W": 4}
    request["port_map"] = {"z": "y"}
    path = _write_request(tmp_path / "request.json", request)

    assert run_equiv(path)["status"] == "equivalent"


@pytest.mark.parametrize("cut", [False, True], ids=["unused-stub", "opaque-cut"])
def test_equiv_preserves_top_in_prepared_designs(tmp_path, cut):
    stub = _write(
        tmp_path / "stub.v", "(* blackbox *) module mac(input d, output q); endmodule\n"
    )
    if cut:
        rtl = _MASKED_PARITY.replace(
            "assign y = p ^ INV[0];", "mac m(.d(p ^ INV[0]), .q(y));"
        )
        request = _parity_request(tmp_path, rtl, "mac m(.d(~^a), .q(y));")
        request["opaque_cut"] = "m"
    else:
        request = _parity_request(tmp_path)
    for side in ("gold", "gate"):
        request[side]["blackbox_verilog"] = [stub]
    path = _write_request(tmp_path / "request.json", request)

    assert run_equiv(path)["status"] == "equivalent"


def test_equiv_opaque_top_still_reports_inconclusive(tmp_path):
    # Yosys marks a black box as top but refuses to rename it.
    stub = _write(
        tmp_path / "stub.v",
        "(* blackbox *) module mac #(parameter W=2)"
        "(input [W-1:0] a, output y); endmodule\n",
    )
    request = _parity_request(tmp_path)
    request["gold"].update(top="mac", blackbox_verilog=[stub], parameters={"W": 4})
    path = _write_request(tmp_path / "request.json", request)

    report = run_equiv(path)
    assert report["status"] == "inconclusive"
    assert report["diagnostics"][0]["code"] == "opaque_cell_unprovable"


def test_equiv_missing_parameterized_top_still_fails(tmp_path, capsys):
    request = _parity_request(tmp_path)
    request["gold"]["top"] = "missing"
    path = _write_request(tmp_path / "request.json", request)

    assert main(["equiv", path, "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)
    assert "status" not in error
    assert error["error"]["command"] == "equiv"
    assert "missing" in error["error"]["message"]
    assert "not found" in error["error"]["message"]
