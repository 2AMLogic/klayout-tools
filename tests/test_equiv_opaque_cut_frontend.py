"""What the named cut of ``klt equiv`` takes from the Verilog frontend (issue
#10869): port signedness, two-state types, the include search order and the
``flatten_separator`` spelling of a nested instance.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import equiv
from klayout_tools.equiv_opaque_types import two_state_type
from test_equiv_opaque_cut import (
    _BASE_PORTS,
    _SEQ,
    _commit,
    _request,
    _stage1_script,
    needs_yosys,
)
from test_synthesize_equiv_gate import _write

_SIGNED_PORTS = _BASE_PORTS.replace("wire [3:0] Q", "wire signed [1:0] Q")


def _as_systemverilog(request: str) -> str:
    """Rename the request's sources to ``.sv`` so they are read with ``-sv``."""
    path = Path(request)
    document = json.loads(path.read_text())
    for label in ("gold", "gate"):
        (path.parent / f"{label}.v").rename(path.parent / f"{label}.sv")
        document[label]["sources"] = [f"{label}.sv"]
    path.write_text(json.dumps(document))
    return request


@needs_yosys
def test_a_macro_port_signed_on_one_side_is_refused(tmp_path):
    """A signed two-bit ``Q`` is sign-extended into a four-bit wire."""
    gold = _SEQ.replace("wire [3:0] q;", "wire [1:0] q;")
    request = _request(
        tmp_path,
        gold_bb=_SIGNED_PORTS,
        gate_bb=_SIGNED_PORTS.replace("signed ", ""),
        rtl=gold.replace("y <= q;", "y <= {2'b00, q};"),
        gate_rtl=_SEQ,
        opaque_cut="u_sram",
    )
    with pytest.raises(equiv.EquivError, match="'Q' is signed on gold but unsigned"):
        equiv.run_equiv(request)
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
def test_a_port_signed_on_both_sides_is_proved(tmp_path):
    rtl = _SEQ.replace("wire [3:0] q;", "wire [1:0] q;")
    request = _request(tmp_path, gold_bb=_SIGNED_PORTS, rtl=rtl, opaque_cut="u_sram")
    assert equiv.run_equiv(request)["status"] == "equivalent"


@needs_yosys
def test_a_two_state_variable_cannot_launder_a_macro_output(tmp_path):
    rtl = _SEQ.replace(
        "wire [3:0] q;", "wire [3:0] q; bit [3:0] t; always @* t = TAP;"
    ).replace("y <= q;", "y <= USE;")
    request = _as_systemverilog(
        _request(
            tmp_path,
            rtl=rtl.replace("TAP", "q").replace("USE", "~t"),
            gate_rtl=rtl.replace("TAP", "~q").replace("USE", "t"),
            opaque_cut="u_sram",
        )
    )
    with pytest.raises(equiv.EquivError, match="two-state type 'bit'"):
        equiv.run_equiv(request)
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
def test_systemverilog_with_four_state_types_is_still_proved(tmp_path):
    rtl = _SEQ.replace(
        "wire [3:0] q;",
        "wire [3:0] q; localparam int W = 4; logic [W-1:0] t; integer i;\n"
        "  always_comb for (i = 0; i < W; i = i + 1) t[i] = q[i];",
    ).replace("y <= q;", "y <= t;")
    request = _as_systemverilog(_request(tmp_path, rtl=rtl, opaque_cut="u_sram"))
    assert equiv.run_equiv(request)["status"] == "equivalent"


@pytest.mark.parametrize(
    ("source", "keyword"),
    [
        ("bit [3:0] t;", "bit"),
        ("function automatic byte f; input x; f = x; endfunction", "byte"),
        ("for (int i = 0; i < 4; i++) begin i = q; end", "int"),
        ("assign y = int'(q);", "int"),
        ("typedef enum {A, B} state_t;", "enum"),
        ("typedef struct packed { shortint a; } s_t;", "shortint"),
        ("module m #(parameter type T = longint) (input T a);", "longint"),
        ("module m #(parameter W = 1) (input int a);", "int"),
        ("module m (input bit a, input logic b);", "bit"),
    ],
)
def test_two_state_types_are_found(source, keyword):
    assert two_state_type(source) == keyword


@pytest.mark.parametrize(
    "source",
    [
        "parameter int A = 1; localparam bit [1:0] B = 2;",
        "module m #(parameter int W = 4, int H = 2) (input logic a);",
        "typedef enum logic [1:0] {A, B} state_t;",
        '// bit\n/* int */ initial $display("byte"); wire \\int ;',
        "integer i; logic bits; wire int_q;",
    ],
)
def test_constants_and_four_state_types_are_not(source):
    assert two_state_type(source) is None


_INCLUDING = '`include "opaque_fixture_cfg.vh"\n' + _SEQ.replace(".A(r)", ".A(`ARG)")


@needs_yosys
def test_the_invocation_directory_cannot_shadow_a_recorded_header(
    tmp_path, monkeypatch
):
    _write(tmp_path / "opaque_fixture_cfg.vh", "`define ARG r\n")
    request = _request(tmp_path, gate_rtl=_INCLUDING, opaque_cut="u_sram")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    report = equiv.run_equiv(request)
    assert report["status"] == "equivalent"
    saved = _commit(tmp_path, report)

    _write(elsewhere / "opaque_fixture_cfg.vh", "`define ARG ~r\n")
    assert equiv.check_equiv_report(saved, request)["status"] == "match"
    fresh = equiv.run_equiv(request)
    assert fresh["status"] == "equivalent"
    assert fresh["provenance"]["input"] == report["provenance"]["input"]

    _write(tmp_path / "opaque_fixture_cfg.vh", "`define ARG ~r\n")
    assert equiv.check_equiv_report(saved, request)["status"] == "drifted"


@needs_yosys
def test_a_header_only_in_the_invocation_directory_is_an_error(tmp_path, monkeypatch):
    request = _request(tmp_path, gate_rtl=_INCLUDING, opaque_cut="u_sram")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _write(elsewhere / "opaque_fixture_cfg.vh", "`define ARG r\n")
    monkeypatch.chdir(elsewhere)
    with pytest.raises(equiv.EquivError, match="opaque_fixture_cfg"):
        equiv.run_equiv(request)
    assert not _stage1_script(tmp_path).exists()


_NESTED = """\
module bank (input wire clk, input wire [3:0] d, output reg [3:0] y);
  reg [3:0] r;
  wire [3:0] q;
  sram_256x32 u_sram (.A(r), .clk(clk), .Q(q));
  always @(posedge clk) begin
    r <= d;
    y <= q;
  end
endmodule
module seq (input wire clk, input wire [3:0] d, output wire [3:0] y);
  bank u_a (.clk(clk), .d(d), .y(y));
endmodule
"""

#: The same design as a flat netlist spells it, ``/`` in escaped names.
_FLAT = r"""module seq (input wire clk, input wire [3:0] d, output reg [3:0] y);
  reg [3:0] \u_a/r ;
  wire [3:0] \u_a/q ;
  sram_256x32 \u_a/u_sram  (.A(\u_a/r ), .clk(clk), .Q(\u_a/q ));
  always @(posedge clk) begin
    \u_a/r <= d;
    y <= \u_a/q ;
  end
endmodule
"""


def _nested_request(tmp_path: Path, gate_rtl: str, cut: str) -> str:
    request = _request(tmp_path, rtl=_NESTED, gate_rtl=gate_rtl, opaque_cut=cut)
    path = Path(request)
    document = json.loads(path.read_text())
    document["gold"]["flatten_separator"] = "/"
    if gate_rtl == _NESTED:
        document["gate"]["flatten_separator"] = "/"
    path.write_text(json.dumps(document))
    return request


@needs_yosys
@pytest.mark.parametrize("gate_rtl", [_NESTED, _FLAT], ids=["hierarchy", "flat"])
def test_a_nested_cut_follows_the_flatten_separator(tmp_path, gate_rtl):
    request = _nested_request(tmp_path, gate_rtl, "u_a/u_sram")
    report = equiv.run_equiv(request)
    assert report["status"] == "equivalent"
    assert report["gold"]["opaque_cut"]["instance"] == "u_a/u_sram"
    assert report["gold"]["flatten_separator"] == "/"
    checked = equiv.check_equiv_report(_commit(tmp_path, report), request)
    assert checked["status"] == "match"
    fields = {check["field"] for check in checked["checks"]}
    assert {"gold.flatten_separator", "gold.opaque_cut"} <= fields


@needs_yosys
def test_nested_cut_reuses_its_checkpoint_until_the_prepared_design_changes(tmp_path):
    request = _nested_request(tmp_path, _NESTED, "u_a/u_sram")
    (tmp_path / "gate.v").write_text('`include "bank.vh"\n')
    bank = tmp_path / "bank.vh"
    bank.write_text(_NESTED)

    assert equiv.run_equiv(request, resume=True)["status"] == "equivalent"
    resumed = equiv.run_equiv(request, resume=True)
    assert resumed["status"] == "equivalent"
    assert resumed["resume"]["resumed_stage"] == 1

    bank.write_text(_NESTED.replace("r <= d;", "r <= ~d;"))
    changed = equiv.run_equiv(request, resume=True)
    assert changed["resume"]["resumed_stage"] == 0
    assert changed["status"] == "counterexample"


@needs_yosys
def test_a_nested_cut_with_a_separator_still_finds_a_divergence(tmp_path):
    mutated = _FLAT.replace(r"\u_a/r <= d;", r"\u_a/r <= ~d;")
    report = equiv.run_equiv(_nested_request(tmp_path, mutated, "u_a/u_sram"))
    assert report["status"] == "counterexample"
    assert report["counterexample"]["confirmed_by_simulation"] is True


@needs_yosys
def test_a_nested_cut_names_the_instance_as_it_was_flattened(tmp_path):
    request = _nested_request(tmp_path, _NESTED, "u_a.u_sram")
    with pytest.raises(equiv.EquivError, match="no instance named 'u_a.u_sram'"):
        equiv.run_equiv(request)
