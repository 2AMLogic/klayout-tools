"""The ``klt equiv`` opaque cut matches the two sides on what the instance
*elaborates to*, and refuses what it cannot establish (issue #10869).

Each rejected pair here differs where a comparison of blackbox declarations
and written overrides cannot see it: the attribute's value, a dependent
parameter default, a parameter's or port's effective width, an open pin.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_opaque
from klayout_tools.equiv_opaque_interface import read_side
from test_equiv_opaque_cut import (
    _BASE_PORTS,
    _SEQ,
    _commit,
    _request,
    _stage1_script,
    needs_yosys,
)
from test_synthesize_equiv_gate import _write

_DEPENDENT = """\
(* blackbox *)
module sram_256x32 #(parameter WIDTH = 4, parameter MODE = WIDTH)
  (input wire [3:0] A, input wire clk, output wire [3:0] Q);
endmodule
"""


def _overridden(
    tmp_path: Path,
    gold: str,
    gate: str,
    *,
    stub: str = _DEPENDENT,
    gate_stub: str | None = None,
    rtl: str = _SEQ,
) -> str:
    """A cut request whose sides give the instance the ``#(...)`` overrides
    ``gold`` / ``gate`` over ``stub``."""
    request = _request(
        tmp_path,
        rtl=rtl.replace("sram_256x32 u_sram", f"sram_256x32 {gold} u_sram"),
        gate_rtl=rtl.replace("sram_256x32 u_sram", f"sram_256x32 {gate} u_sram"),
        opaque_cut="u_sram",
    )
    _write(tmp_path / "gold_bb.v", stub)
    _write(tmp_path / "gate_bb.v", gate_stub or stub)
    return request


def _assert_refused(tmp_path: Path, request: str, message: str) -> None:
    with pytest.raises(equiv.EquivError, match=message):
        equiv.run_equiv(request)
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
@pytest.mark.parametrize(
    ("gold", "gate", "gate_stub", "message"),
    [
        (
            "#(.WIDTH(8))",
            "#(.WIDTH(8), .MODE(4))",
            None,
            "parameter 'MODE' of 'sram_256x32' is 8 on gold but 4 on gate",
        ),
        (
            "#(.WIDTH(8))",
            "#(.WIDTH(8))",
            _DEPENDENT.replace("MODE = WIDTH", "MODE = 4"),
            "parameter 'MODE' of 'sram_256x32' is 8 on gold but 4 on gate",
        ),
        (
            "#(.MODE(1'b1))",
            "#(.MODE(8'b1))",
            None,
            "parameter 'MODE' .* is 1'b1 on gold but 8'b00000001 on gate",
        ),
        (
            "#(.MODE(-1))",
            "#(.MODE(32'hffffffff))",
            None,
            "parameter 'MODE'",
        ),
    ],
    ids=["dependent-default", "dependent-stubs", "value-width", "signedness"],
)
def test_parameters_are_compared_as_elaborated(
    tmp_path, gold, gate, gate_stub, message
):
    request = _overridden(tmp_path, gold, gate, gate_stub=gate_stub)

    _assert_refused(tmp_path, request, message)


@needs_yosys
@pytest.mark.parametrize(
    ("gold", "gate"),
    [
        ("#(.WIDTH(8))", "#(.WIDTH(8), .MODE(8))"),
        ("#(8, 8)", "#(.MODE(8), .WIDTH(8))"),
        ("#(.MODE(-1))", "#(.MODE(-1))"),
        ('#(.MODE("a b;\\"c"))', '#(.MODE("a b;\\"c"))'),
    ],
    ids=["dependent-written-out", "positional", "negative", "string"],
)
def test_equal_elaborated_parameters_are_proven(tmp_path, gold, gate):
    request = _overridden(tmp_path, gold, gate)

    assert equiv.run_equiv(request)["status"] == "equivalent"


@needs_yosys
@pytest.mark.parametrize(
    ("gate_value", "status"), [(0, "equivalent"), (1, None)], ids=["same", "other"]
)
def test_a_macro_parameter_from_a_top_override_is_elaborated(
    tmp_path, gate_value, status
):
    """The derivation reads each side with its own request ``parameters``."""
    rtl = _SEQ.replace("module seq (", "module seq #(parameter M = 0) (")
    request = _overridden(tmp_path, "#(.MODE(M))", "#(.MODE(M))", rtl=rtl)
    document = Path(request).read_text(encoding="utf-8")
    Path(request).write_text(
        document.replace(
            '"gate_bb.v"]', f'"gate_bb.v"], "parameters": {{"M": {gate_value}}}'
        ),
        encoding="utf-8",
    )

    if status is None:
        _assert_refused(tmp_path, request, "parameter 'MODE'.*0 on gold but 1")
    else:
        assert equiv.run_equiv(request)["status"] == status


@needs_yosys
@pytest.mark.parametrize("port", ["A", "Q"], ids=["input", "output"])
def test_different_effective_port_widths_are_rejected(tmp_path, port):
    """``[W-1:0]`` against ``[3:0]`` at ``#(.W(2))``: the same declaration at
    the default, two bits against four on the instances."""
    fixed = (
        f"(* blackbox *)\nmodule sram_256x32 #(parameter W = 4) ({_BASE_PORTS});\n"
        "endmodule\n"
    )
    sized = fixed.replace(f"[3:0] {port}", f"[W-1:0] {port}")
    request = _overridden(tmp_path, "#(.W(2))", "#(.W(2))", stub=sized, gate_stub=fixed)

    _assert_refused(tmp_path, request, f"'{port}' is 2 bits wide on gold but 4 on gate")


_A = ".A(r), "


@needs_yosys
@pytest.mark.parametrize(
    ("gold", "gate", "states"),
    [
        ("", ".A(4'b0000), ", "open on gold but driven"),
        (".A(4'b0000), ", "", "driven on gold but open"),
        (".A(4'bzzzz), ", ".A(r), ", "open on gold but driven"),
        (".A(floating), ", ".A(4'b0000), ", "open on gold but driven"),
        (".A(4'bxxxx), ", ".A(4'b0000), ", "x on gold but driven"),
        ("", ".A(4'bxxxx), ", "open on gold but x"),
        (".A({floating[0], r[2:0]}), ", _A, "bit 3 is open on gold but driven"),
    ],
    ids=["omitted", "omitted-on-gate", "z", "undriven-net", "x", "open-x", "one-bit"],
)
def test_an_input_open_on_one_side_is_rejected(tmp_path, gold, gate, states):
    rtl = _SEQ.replace("wire [3:0] q;", "wire [3:0] q;\n  wire [3:0] floating;")
    request = _request(
        tmp_path,
        rtl=rtl.replace(_A, gold),
        gate_rtl=rtl.replace(_A, gate),
        opaque_cut="u_sram",
    )

    _assert_refused(tmp_path, request, f"input 'A' .*{states}")


@needs_yosys
def test_an_input_open_on_both_sides_is_proven(tmp_path):
    request = _request(tmp_path, rtl=_SEQ.replace(_A, ""), opaque_cut="u_sram")

    assert equiv.run_equiv(request)["status"] == "equivalent"


@pytest.mark.parametrize("selection", [{}, []], ids=["object", "array"])
def test_check_never_reads_a_requested_value_as_absent(selection):
    checks = equiv_opaque.opaque_cut_checks(
        {"gold": {}, "gate": {}}, {"opaque_cut": selection}
    )

    assert [check["match"] for check in checks] == [False, False]


@needs_yosys
def test_check_reports_an_empty_object_as_drift(tmp_path):
    report = _commit(tmp_path, equiv.run_equiv(_request(tmp_path)))
    request = _request(tmp_path, name="empty.json", opaque_cut={})

    result = equiv.check_equiv_report(report, request)

    assert result["status"] == "drifted"


@pytest.mark.parametrize(
    ("rtlil", "message"),
    [
        ("", "dumped no 'module"),
        ("module \\seq\nend\n", "dumped no cell 'u_sram'"),
    ],
    ids=["module", "cell"],
)
def test_a_parameter_dump_that_cannot_be_read_is_refused(tmp_path, rtlil, message):
    """Never read as "no parameters", which two sides would match on."""
    modules = {
        "seq": {"cells": {"u_sram": {"type": "bb"}}},
        "bb": {
            "attributes": {"blackbox": "1"},
            "ports": {"A": {"direction": "input", "bits": [2]}},
        },
    }
    plan = _write(tmp_path / "plan.json", json.dumps({"modules": modules}))
    dump = _write(tmp_path / "plan.il", rtlil)

    with pytest.raises(equiv.EquivError, match=message):
        read_side(plan, dump, "seq", "u_sram", "gold")
