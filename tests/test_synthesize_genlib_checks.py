"""What fails a finished `synthesis.abc_genlib` run (issue #11667, #11964).

The placeholder check (a gate the Liberty has no cell for reached the
netlist) and the undriven-output check: Yosys's `clean` removes every
instance whose generated gate named a pin its Liberty cell lacks -- the
issue's `Y=` gate for an `X` cell -- so the design outputs float, nothing in
the netlist reads them, and the run used to say `status: "ok"` over an empty
netlist. `test_synthesize_genlib.py` covers the writer that prevents it and
the run's plumbing; this file covers the checks themselves, the stubbed run
over the emptied netlist, and live Yosys over the issue's library.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import synthesize_genlib
from klayout_tools import synthesize_genlib_checks as checks
from klayout_tools.synthesize import SynthesizeError, run_synthesize
from klayout_tools.synthesize_tie_undriven import TIE_CELLS
from test_synthesize import _abs_path, _stub_yosys_success
from test_synthesize_genlib import (
    _AND2_X,
    _INV,
    _INV_ZN,
    _LIBRARY,
    _NAND2,
)
from test_synthesize_genlib import (
    tmp_path as tmp_path,
)
from test_synthesize_genlib_run import _STATS, _install, _live, _request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_UNDRIVEN = {"kind": "undriven_output", "module": "fan", "port": "y", "bits": []}


def test_undriven_outputs_check_fails_naming_the_ports():
    checks.check_undriven_outputs(None, [_UNDRIVEN], SynthesizeError)  # liberty path
    checks.check_undriven_outputs({"cells": ["INV"]}, [], SynthesizeError)
    with pytest.raises(SynthesizeError) as info:
        checks.check_undriven_outputs(
            {"cells": ["AND2"]},
            [
                {**_UNDRIVEN, "bits": list(range(64)), "line": 2},
                {**_UNDRIVEN, "port": "z"},
            ],
            SynthesizeError,
        )
    message = str(info.value)
    assert message == (
        "request.synthesis.abc_genlib left design output(s) undriven in the "
        "mapped netlist: fan.y (64 bits), fan.z. Nothing drives them there, so "
        "the netlist is not implementable."
    )


def test_undriven_outputs_message_is_bounded():
    findings = [{**_UNDRIVEN, "port": f"o{i}"} for i in range(13)]
    with pytest.raises(SynthesizeError) as info:
        checks.check_undriven_outputs({"cells": ["INV"]}, findings, SynthesizeError)
    message = str(info.value)
    assert "mapped netlist: fan.o0, fan.o1, fan.o2" in message
    assert ", fan.o9, (+3 more)." in message
    assert "fan.o10" not in message and "fan.o12" not in message


def test_check_mapping_runs_both_checks_placeholders_first():
    scan = {"undriven_outputs": [_UNDRIVEN]}
    # The liberty path: neither check applies, whatever the run produced.
    checks.check_mapping(None, {"klt_abc_buf": 1}, scan, SynthesizeError)
    checks.check_mapping({"cells": ["INV"]}, {"INV": 1}, {"undriven_outputs": []}, None)
    with pytest.raises(SynthesizeError, match="placeholder gate\\(s\\)"):
        checks.check_mapping(
            {"cells": ["INV"]}, {"klt_abc_buf": 1}, scan, SynthesizeError
        )
    with pytest.raises(SynthesizeError, match="undriven in the mapped netlist: fan.y"):
        checks.check_mapping({"cells": ["INV"]}, {"INV": 1}, scan, SynthesizeError)


# --------------------------------------------------------------------------- #
# run_synthesize against a stubbed Yosys
# --------------------------------------------------------------------------- #

#: The shape of issue #11964's netlist: `clean` had removed every instance
#: whose generated gate named a `Y` the Liberty cell does not have, so the
#: design output floats and nothing in the netlist reads it.
_EMPTIED_NETLIST = """\
module top(a, b, c, y);
  input a, b, c;
  output y;
  wire a, b, c, y;
  NAND2 _0_ (.A(a), .B(b), .Y(n1));
endmodule
"""


def test_stubbed_genlib_run_fails_naming_an_undriven_design_output(
    tmp_path, monkeypatch
):
    _install(tmp_path, monkeypatch, _INV, _NAND2)
    _stub_yosys_success(
        monkeypatch,
        hdl_toplevel="top",
        module_stats=_STATS,
        netlist_body=_EMPTIED_NETLIST,
    )
    with pytest.raises(SynthesizeError) as info:
        run_synthesize(_request(tmp_path, synthesis={"abc_genlib": True}))
    assert str(info.value) == (
        "request.synthesis.abc_genlib left design output(s) undriven in the "
        "mapped netlist: top.y. Nothing drives them there, so the netlist is "
        "not implementable."
    )


def test_stubbed_floating_output_fails_only_the_genlib_path(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, _INV, _NAND2)
    _stub_yosys_success(
        monkeypatch,
        hdl_toplevel="top",
        module_stats=_STATS,
        netlist_body=_EMPTIED_NETLIST,
    )
    report = run_synthesize(_request(tmp_path))
    assert report["status"] == "ok"
    assert report["structural"]["has_critical"] is False


#: A lost output that the module also reads, so the scan names it as an
#: undriven net as well as an undriven output.
_READ_BACK_NETLIST = """\
module top(a, y, z);
  input a;
  output y;
  output z;
  INV _0_ (.A(y), .Y(z));
endmodule
"""
_TIE = '  cell (TIE) { area : 1.0; pin (LO) { direction : output; function : "0"; } }\n'


def test_tie_undriven_does_not_hide_a_lost_genlib_output(tmp_path, monkeypatch):
    """Issue #12094 with #11964: tying that net first would drive the output
    and let a netlist that lost its driver pass."""
    _install(tmp_path, monkeypatch, _INV, _NAND2, _TIE)
    monkeypatch.setitem(TIE_CELLS, _LIBRARY, (("TIE", "HI"), ("TIE", "LO")))
    _stub_yosys_success(
        monkeypatch,
        hdl_toplevel="top",
        module_stats=_STATS,
        netlist_body=_READ_BACK_NETLIST,
    )
    synthesis = {"abc_genlib": True, "tie_undriven": "zero"}
    with pytest.raises(SynthesizeError, match=r"output\(s\) undriven.*: top\.y\."):
        run_synthesize(_request(tmp_path, synthesis=synthesis))


# --------------------------------------------------------------------------- #
# Live Yosys
# --------------------------------------------------------------------------- #

#: Issue #11964's library: no cell's output is named `Y`. The flip-flop is
#: `dfflibmap`'s, which keeps reading the Liberty.
_DFF_Q = (
    "  cell (DFF) { area : 4.0;\n"
    '    ff (IQ, IQN) { clocked_on : "CK"; next_state : "D"; }\n'
    '    pin (Q) { direction : output; function : "IQ"; }\n'
    "    pin (D) { direction : input; capacitance : 0.001; }\n"
    "    pin (CK) { direction : input; capacitance : 0.001; clock : true; } }\n"
)
_FAN_RTL = """\
module fan(input clk, input d, input [63:0] a, output [63:0] y, output z);
  reg q;
  always @(posedge clk) q <= d;
  assign y = a & {64{q}};
  assign z = ~d;
endmodule
"""


def test_live_library_whose_outputs_are_not_y_keeps_every_instance(
    tmp_path, monkeypatch
):
    _live()
    _install(tmp_path, monkeypatch, _INV_ZN, _AND2_X, _DFF_Q)
    (tmp_path / "top.v").write_text(_FAN_RTL)
    report = run_synthesize(
        _request(tmp_path, hdl_toplevel="fan", synthesis={"abc_genlib": True})
    )
    assert report["status"] == "ok"
    assert report["instance_counts_by_type"] == {"AND2": 64, "DFF": 1, "INV": 1}
    assert report["synthesis"]["abc_genlib"]["cells"] == ["INV", "AND2"]
    assert report["synthesis"]["abc_genlib"]["skipped_cells"] == {"DFF": "sequential"}
    assert report["structural"]["has_critical"] is False
    assert report["structural"]["undriven_nets"] == 0
    netlist = Path(_abs_path(report["netlist_path"], tmp_path)).read_text()
    assert netlist.count(".X(") == 64 and netlist.count(".ZN(") == 1
    assert ".Y(" not in netlist and "klt_abc_" not in netlist
    genlib_text = Path(
        _abs_path(report["synthesis"]["abc_genlib"]["path"], tmp_path)
    ).read_text()
    assert "GATE AND2 2 X=(A*B);\n" in genlib_text
    assert "GATE INV 1 ZN=!(A);\n" in genlib_text
    assert "GATE klt_abc_buf 1000000 Y=A;\n" in genlib_text


def test_live_mapping_that_empties_the_netlist_fails_naming_the_outputs(
    tmp_path, monkeypatch
):
    _live()
    _install(tmp_path, monkeypatch, _INV_ZN, _AND2_X, _DFF_Q)
    (tmp_path / "top.v").write_text(_FAN_RTL)
    classify = synthesize_genlib._classify

    def pre_fix_classify(cell, exclude):
        # `_classify` as it was before issue #11964: every gate output
        # spelled `Y` whatever the Liberty calls it.
        verdict = classify(cell, exclude)
        return verdict if isinstance(verdict, str) else (verdict[0], "Y", verdict[2])

    monkeypatch.setattr(synthesize_genlib, "_classify", pre_fix_classify)
    with pytest.raises(SynthesizeError) as info:
        run_synthesize(
            _request(tmp_path, hdl_toplevel="fan", synthesis={"abc_genlib": True})
        )
    assert str(info.value) == (
        "request.synthesis.abc_genlib left design output(s) undriven in the "
        "mapped netlist: fan.y (64 bits), fan.z. Nothing drives them there, so "
        "the netlist is not implementable."
    )


def test_live_output_the_rtl_never_drove_stays_a_warning(tmp_path, monkeypatch):
    _live()
    _install(tmp_path, monkeypatch, _INV_ZN, _AND2_X)
    (tmp_path / "top.v").write_text(
        "module top(input a, input b, output y, output z);\n"
        "  assign y = a & b;\nendmodule\n"
    )
    report = run_synthesize(_request(tmp_path, synthesis={"abc_genlib": True}))
    # Yosys itself drives such an output with `1'hx`, so it does not float.
    assert report["status"] == "ok"
    assert report["instance_counts_by_type"] == {"AND2": 1}
    assert report["warnings"]["by_category"]["netlist_x_constants"] == 1
    assert report["warnings"]["by_category"]["undriven_wire"] == 1


def test_placeholder_cells_check_fails_naming_the_gates():
    assert checks.placeholder_cells(
        {"INV": 2, "klt_abc_buf": 1, "klt_abc_const1": 1}
    ) == [
        "klt_abc_buf",
        "klt_abc_const1",
    ]
    assert checks.placeholder_cells({"INV": 2}) == []
    checks.check_placeholders(None, {"klt_abc_buf": 1}, SynthesizeError)  # liberty path
    checks.check_placeholders({"cells": []}, {"INV": 1}, SynthesizeError)
    with pytest.raises(SynthesizeError) as info:
        checks.check_placeholders(
            {"cells": ["INV"]}, {"klt_abc_buf": 1, "klt_abc_const0": 1}, SynthesizeError
        )
    message = str(info.value)
    assert "placeholder gate(s)" in message
    assert "klt_abc_buf, klt_abc_const0" in message
    assert "not implementable" in message
