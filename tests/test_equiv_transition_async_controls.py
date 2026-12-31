"""Single-control use of a Liberty set/reset flip-flop in the transition proof."""

import json
import shutil

import pytest

from klayout_tools.equiv import run_equiv
from klayout_tools.equiv_transition_map import plan
from test_equiv_transition_map import _document, _dut

needs_yosys = pytest.mark.skipif(shutil.which("yosys") is None, reason="needs yosys")

_LIBRARY = """\
library (t) {
  cell (DFFSR) {
    ff (IQ, IQN) {
      clocked_on : "CLK";
      next_state : "!D";
      clear : "!SETN";
      preset : "!RESETN";
      clear_preset_var1 : L;
      clear_preset_var2 : L;
    }
    pin (CLK) { direction : input; }
    pin (D) { direction : input; }
    pin (SETN) { direction : input; }
    pin (RESETN) { direction : input; }
    pin (QN) { direction : output; function : "IQN"; }
  }
  cell (TIEHI) {
    pin (Y) { direction : output; function : "1"; }
  }
}
"""

_RTL = """\
module top(input clk, d, rst_n, output reg q);
  always @(posedge clk or negedge rst_n)
    if (!rst_n) q <= 1'b{value};
    else q <= d;
endmodule
"""


def _run(tmp_path, *, tie="1'b1", value=0, reverse=False, data="d", active="rst_n"):
    """QN exposes the complement of the stored IQ. Clearing IQ sets q."""
    set_n, reset_n = (tie, active) if value == 0 else (active, tie)
    tie_cell = "wire hi; TIEHI tie_i(.Y(hi));" if tie == "hi" else ""
    netlist = f"""\
module top(input clk, d, rst_n, output q);
  {tie_cell}
  DFFSR ff(.CLK(clk), .D({data}), .SETN({set_n}), .RESETN({reset_n}), .QN(q));
endmodule
"""
    (tmp_path / "ff.lib").write_text(_LIBRARY)
    (tmp_path / "rtl.v").write_text(_RTL.format(value=value))
    (tmp_path / "mapped.v").write_text(netlist)
    rtl = {"sources": ["rtl.v"], "top": "top"}
    mapped = {"sources": ["mapped.v"], "top": "top", "liberty": "ff.lib"}
    request = {
        "engine": "yosys-sequential",
        "transition_first": True,
        "gold": mapped if reverse else rtl,
        "gate": rtl if reverse else mapped,
        "register_map": {"q": "ff"} if reverse else {"ff": "q"},
    }
    path = tmp_path / "req.json"
    path.write_text(json.dumps(request))
    return run_equiv(str(path))


@needs_yosys
@pytest.mark.parametrize("value", [0, 1])
@pytest.mark.parametrize("tie", ["hi", "1'b1"], ids=["tie-cell", "literal"])
@pytest.mark.parametrize("reverse", [False, True], ids=["mapped-gate", "mapped-gold"])
def test_tied_control_proves_complemented_register(tmp_path, value, tie, reverse):
    report = _run(tmp_path, value=value, tie=tie, reverse=reverse)
    check = report["transition_check"]
    assert report["status"] == "equivalent"
    assert check["status"] == "proven", check["reason"]
    assert check["registers"] == {"gold": 1, "gate": 1, "mapped": 1}
    assert check["compared"] == {"output_bits": 1, "register_input_bits": 3}
    (pair,) = check["mapping"]
    assert check["complemented_registers"] == pair["names"]
    side = "gold" if reverse else "gate"
    assert check["inactive_controls"] == [
        {"side": side, "register": pair[side][0][0], "control": "S" if value else "R"}
    ]
    assert "request.register_map" in report["diagnostics"][-1]["message"]


@needs_yosys
@pytest.mark.parametrize(
    "tie", ["1'b0", "d", "1'bx"], ids=["asserted", "live", "undef"]
)
def test_unproven_control_is_retained(tmp_path, tie):
    check = _run(tmp_path, tie=tie)["transition_check"]
    assert check["status"] == "unsupported"
    assert "$_DFFSR_" in check["reason"]
    assert "inactive_controls" not in check


@needs_yosys
@pytest.mark.parametrize(
    ("change", "pin"), [({"data": "~d"}, "D"), ({"active": "~rst_n"}, "R")]
)
def test_a_changed_surviving_input_fails_the_proof(tmp_path, change, pin):
    report = _run(tmp_path, **change)
    check = report["transition_check"]
    assert check["status"] == "not_proven", check["reason"]
    assert check["violations"] == [f"reg.q[0].{pin}"]
    assert report["status"] != "equivalent"


def _negative_edge_pair(kind="$_DFF_NN0_", init="0"):
    # Falling-edge clock and active-low controls. S=1 disables set.
    dual = _dut({"q": [70]}, 70, 71, 62, "$_DFFSR_NNN_", reset=68)
    cell = dual["cells"]["ff"]
    cell["port_directions"]["S"] = "input"
    cell["connections"]["S"] = ["1"]
    dual["netnames"]["q"]["attributes"] = {"init": init}
    single = _dut({"q": [10]}, 10, 11, 2, kind, reset=8)
    single["netnames"]["q"]["attributes"] = {"init": "0"}
    return _document(single, dual)


def test_active_low_set_and_reset_preserve_edge_level_and_init():
    document = _negative_edge_pair()
    left, right, _ = plan(document).pairs[0]
    assert left.type == right.type == "$_DFF_NN0_"
    assert right.inputs == {"C": 62, "D": 71, "R": 68}
    assert right.representative.inactive_control == "S"
    assert not right.representative.invert_reset
    assert "initial value" in plan(_negative_edge_pair(init="1"))
    assert "$_DFFSR_NNN_" in plan(_negative_edge_pair(kind="$_DFF_PN0_"))


def test_a_control_constant_propagates_through_logic_beside_an_unknown():
    document = _negative_edge_pair()
    cells = document["modules"]["gate"]["cells"]
    cells["ff"]["connections"]["S"] = [81]
    # 1 OR x is defined even with an unknown at the library pin. Its inverse
    # is 0, the inactive value of this active-high set.
    cells["ff"]["type"] = "$_DFFSR_NPN_"
    cells["inv"] = {"type": "$_NOT_", "connections": {"A": [80], "Y": [81]}}
    cells["or"] = {"type": "$_OR_", "connections": {"A": ["x"], "B": [82], "Y": [80]}}
    cells["high"] = {
        "type": "$_XOR_",
        "connections": {"A": ["0"], "B": ["1"], "Y": [82]},
    }
    assert plan(document).pairs[0][1].representative.inactive_control == "S"
    # An unrelated output tied to x cannot define every occurrence of x.
    cells["unread"] = {"type": "$_NOT_", "connections": {"A": ["1"], "Y": ["x"]}}
    cells["or"]["connections"]["B"] = ["0"]
    assert "$_DFFSR_NPN_" in plan(document)


def test_init_must_be_complementary_for_inverted_storage_after_reduction():
    document = _negative_edge_pair(kind="$_DFF_NN1_", init="1")
    left, right, _ = plan(document).pairs[0]
    assert (left.type, right.type) == ("$_DFF_NN1_", "$_DFF_NN0_")
    document["modules"]["gate"]["netnames"]["q"]["attributes"]["init"] = "0"
    assert "initial value" in plan(document)


def test_reduction_cannot_discard_an_unexpected_input():
    document = _negative_edge_pair()
    cell = document["modules"]["gate"]["cells"]["ff"]
    cell["port_directions"]["E"] = "input"
    cell["connections"]["E"] = [69]
    assert "$_DFFSR_NNN_" in plan(document)
