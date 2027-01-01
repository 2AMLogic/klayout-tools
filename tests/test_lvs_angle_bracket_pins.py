"""Gate-level Verilog binding to angle-bracket macro pins in CDL (#12464)."""

import json

import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.verilog_netlist import (
    VerilogNetlistError,
    convert_gate_level_verilog,
)

_VERILOG = """\
module top(a, q);
  input [1:0] a;
  output q;
  MAC u0 (.A(a), .Q(q));
endmodule
"""
_CDL = ".SUBCKT MAC A<1> A<0> Q VDD! VSS!\n.ENDS\n"


@pytest.mark.parametrize("composite", [False, True], ids=["gate-level", "composite"])
@pytest.mark.parametrize(
    ("address", "status"), [("a[1] a[0]", "match"), ("a[0] a[1]", "mismatch")]
)
def test_lvs_macro_address(tmp_path, composite, address, status):
    (tmp_path / "top.v").write_text(_VERILOG)
    (tmp_path / "angle.cdl").write_text(_CDL)
    if composite:
        (tmp_path / "wrapper.spice").write_text(
            ".SUBCKT wrapper a[1] a[0] q\nXdig a[1] a[0] q top\n.ENDS\n"
        )
        top = "wrapper"
        reference = {"netlist": "wrapper.spice", "gate_level_verilog": ["top.v"]}
    else:
        top = "top"
        reference = {"netlist": "top.v", "form": "gate-level-verilog"}
    (tmp_path / "angle.spice").write_text(
        f".SUBCKT {top} a[1] a[0] q VDD VSS\nXu0 {address} q VDD VSS MAC\n.ENDS\n"
        + _CDL
    )
    request = {
        "layout": {"netlist": "angle.spice", "top": top},
        "reference": {**reference, "top": top, "pin_order_files": ["angle.cdl"]},
    }
    path = tmp_path / "angle.json"
    path.write_text(json.dumps(request))
    report = run_lvs(str(path))
    assert report["status"] == status, report["mismatches"]


def test_numeric_index_order_preserves_header_and_pin_spelling():
    pins = ["A<9>", "Q", "A<10>"]
    spice = convert_gate_level_verilog(_VERILOG, pin_order_lookup=lambda _: pins)
    assert ".SUBCKT MAC A<9> Q A<10>" in spice.splitlines()
    assert "Xu0 a[0] q a[1] MAC" in spice.splitlines()


def test_scalar_connection_to_one_bit_macro_port():
    spice = convert_gate_level_verilog(
        _VERILOG.replace("[1:0] ", ""), pin_order_lookup=lambda _: ["A<0>", "Q"]
    )
    assert "Xu0 a q MAC" in spice.splitlines()


def test_angle_pin_width_mismatch():
    with pytest.raises(
        VerilogNetlistError, match=r"port 'A' is 2 bit.*connection is 3 bit"
    ):
        convert_gate_level_verilog(
            _VERILOG.replace("[1:0]", "[2:0]"),
            pin_order_lookup=lambda _: ["A<1>", "A<0>", "Q"],
        )


@pytest.mark.parametrize("pins", [["A<1>", "A<0>", "Q", "A[0]"], ["A[0]", "A<0>", "Q"]])
def test_duplicate_bit_names_both_pins_before_width_check(pins):
    with pytest.raises(
        VerilogNetlistError, match="cell 'MAC' port 'A'.*duplicate"
    ) as exc:
        convert_gate_level_verilog(_VERILOG, pin_order_lookup=lambda _: pins)
    assert "A<0>" in str(exc.value)
    assert "A[0]" in str(exc.value)


@pytest.mark.parametrize("pin", ["A(0)", "A{0}", "A<1><0>", "A<B>", "A<0]", "A[0>"])
def test_unsupported_macro_bit_names_stay_unknown(pin):
    with pytest.raises(VerilogNetlistError, match="not in its resolved PDK pin list"):
        convert_gate_level_verilog(_VERILOG, pin_order_lookup=lambda _: [pin, "Q"])


def test_escaped_submodule_port_is_a_separate_scalar():
    text = r"""
module child(A, \A<2> );
  input [1:0] A;
  input \A<2> ;
endmodule
module top(a, b);
  input [1:0] a;
  input b;
  child u0 (.A(a), .\A<2> (b));
endmodule
"""
    spice = convert_gate_level_verilog(text, pin_order_lookup={}.get)
    assert "Xu0 a[1] a[0] b child" in spice.splitlines()
