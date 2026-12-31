"""Constructs whose Yosys lowering loses an ``x`` that simulation keeps, under
``request.three_valued`` / ``request.ignore_gold_x`` of ``klt equiv`` (issue
#11739): each is compared as simulated, or never certified equivalent.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from klayout_tools import equiv
from klayout_tools.equiv import EquivError, run_equiv
from test_equiv_three_valued import _AB_HEAD, _BLACKBOX, _request, needs_tools

_X_SELECTOR = _AB_HEAD.replace("output y", "output reg y") + "wire v = a ? 1'bx : b;\n"


@needs_tools
@pytest.mark.parametrize(
    ("gold_body", "gate_body"),
    [
        # `default` is unreachable for 0/1 only, not for `x`.
        (
            "case (v) 1'b0: y = 0; 1'b1: y = 1; default: y = 0; endcase",
            "case (v) 1'b0: y = 0; 1'b1: y = 1; default: y = 1; endcase",
        ),
        # An `x` condition takes `else`; it does not make the result `x`.
        ("if (v) y = 1; else y = 0;", "y = v;"),
    ],
    ids=["case-default", "if-else"],
)
@pytest.mark.parametrize("blackbox", ["", _BLACKBOX], ids=["plain", "blackbox"])
def test_unknown_selector_takes_the_branch_simulation_takes(
    tmp_path, gold_body, gate_body, blackbox
):
    head = blackbox + _X_SELECTOR
    gold, gate = (
        f"{head}always @* {body}\nendmodule\n" for body in (gold_body, gate_body)
    )

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "counterexample"
    counterexample = report["counterexample"]
    assert counterexample["inputs"]["a"]["value"] == 1
    assert counterexample["gold_outputs"]["y"]["bin"] == "0"
    assert counterexample["confirmed_by_simulation"] is True


@needs_tools
def test_complete_case_without_default_is_refused_as_a_latch(tmp_path):
    """It holds its value on an ``x`` selector, so it is not combinational."""
    gold = (
        "module m(input a, output reg y);\n"
        "  always @* case (a) 1'b0: y = 0; 1'b1: y = 1; endcase\nendmodule\n"
    )
    gate = "module m(input a, output y);\n  assign y = a;\nendmodule\n"

    assert run_equiv(_request(tmp_path, gold, gate))["status"] == "equivalent"
    with pytest.raises(EquivError, match="add a default"):
        run_equiv(_request(tmp_path, gold, gate, three_valued=True))


_ROM = (
    "module m(input a, input b, output y);\n"
    "  reg r [0:1]; initial begin r[0] = {0}; r[1] = 1; end\n"
    "  assign y = r[{1}];\nendmodule\n"
)
_ROM_IN_CHILD = (
    "module rom(input [1:0] i, output y);\n"
    "  reg r [0:1]; initial begin r[0] = 0; r[1] = 1; end\n"
    "  assign y = r[i];\nendmodule\n"
    "module m(input a, input b, output y);\n"
    "  rom u(.i({a, b}), .y(y));\nendmodule\n"
)


@needs_tools
@pytest.mark.parametrize(
    "fields",
    [
        {"three_valued": True},
        {"three_valued": True, "assume": "a"},
        {"ignore_gold_x": True, "assume": "a"},
    ],
    ids=["three-valued", "assume-out-of-range", "ignore-gold-x"],
)
@pytest.mark.parametrize(
    "rom",
    [
        # Out of range where `a` is 1.
        _ROM.format("0", "{a, b}"),
        _ROM_IN_CHILD,
        # An `x` address, with both words equal.
        _ROM.format("1", "a ? 1'bx : b"),
    ],
    ids=["wide-address", "wide-address-in-child", "x-address"],
)
@pytest.mark.parametrize("rom_side", ["gold", "gate"])
def test_memory_read_that_can_be_unknown_is_never_certified(
    tmp_path, rom, fields, rom_side
):
    other = _AB_HEAD + "assign y = b;\nendmodule\n"
    sides = (rom, other) if rom_side == "gold" else (other, rom)

    report = run_equiv(_request(tmp_path, *sides, **fields))

    assert report["status"] == "inconclusive"
    assert "memory_read_unsupported" in [d["code"] for d in report["diagnostics"]]


@needs_tools
@pytest.mark.parametrize("address", ["a", "1'b1"])
def test_memory_read_that_stays_in_range_is_certified(tmp_path, address):
    gold = _ROM.format("0", address)
    gate = _AB_HEAD + f"assign y = {address};\nendmodule\n"

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "equivalent"


_WRITE = (
    "module m(input a, input b, output reg [1:0] y);\n"
    "  wire v = a ? 1'bx : b;\n"
    "  always @* begin y = 2'b00; y[{0}] = 1'b1; end\nendmodule\n"
)


@needs_tools
@pytest.mark.parametrize("index", ["v", "v +: 1"])
def test_write_through_an_unknown_index_is_never_certified(tmp_path, index):
    """Simulation leaves ``y`` at ``00``; the shifted lowering reads ``xx``."""
    gate = _AB_HEAD.replace("output y", "output [1:0] y")
    gate += "wire v = a ? 1'bx : b; assign y = {v, ~v};\nendmodule\n"

    report = run_equiv(
        _request(tmp_path, _WRITE.format(index), gate, three_valued=True)
    )

    assert report["status"] == "inconclusive"
    codes = [d["code"] for d in report["diagnostics"]]
    assert codes == ["variable_write_unsupported"]


@needs_tools
def test_write_through_an_input_index_is_certified(tmp_path):
    head = "module m(input a, input b, output [1:0] y);\n  "
    gate = head + "assign y = {b, ~b};\nendmodule\n"

    report = run_equiv(_request(tmp_path, _WRITE.format("b"), gate, three_valued=True))

    assert report["status"] == "equivalent"


def _simulate(tmp_path, source, a, b, suffix="v"):
    """``y`` of the original RTL under Icarus, not of any lowered netlist."""
    (tmp_path / f"dut.{suffix}").write_text(source)
    (tmp_path / "tb.v").write_text(
        "module tb; reg a, b; wire y; m dut(.a(a), .b(b), .y(y));\n"
        # The inputs change once, so every `always @*` has run.
        f"  initial begin a = {1 - a}; b = {1 - b}; #1 a = {a}; b = {b};\n"
        '  #1 $display("%b", y); end\n'
        "endmodule\n"
    )
    build = ["iverilog", "-g2012", "-o", "sim.vvp", "-s", "tb", f"dut.{suffix}", "tb.v"]
    subprocess.run(build, cwd=tmp_path, check=True, capture_output=True)
    run = subprocess.run(
        ["vvp", "sim.vvp"], cwd=tmp_path, check=True, capture_output=True, text=True
    )
    return run.stdout.split()[-1]


_WORDS = "reg r [0:3]; initial begin r[0]=0; r[1]=1; r[2]=0; r[3]=1; end\n"
_SIGNED_ROMS = {
    "declared-wire": f"wire signed [1:0] i = {{a, b}};\n{_WORDS}assign y = r[i];",
    "cast": f"{_WORDS}assign y = r[$signed({{a, b}})];",
    "macro": f"`define S(v) $signed(v)\n{_WORDS}assign y = r[`S({{a, b}})];",
}


@needs_tools
@pytest.mark.parametrize("body", _SIGNED_ROMS.values(), ids=_SIGNED_ROMS)
def test_negative_memory_index_is_never_certified(tmp_path, body):
    """Every index the assumption admits is negative: simulation reads ``x``."""
    gold = f"{_AB_HEAD}{body}\nendmodule\n"
    gate = f"{_AB_HEAD}assign y = b;\nendmodule\n"
    assert [_simulate(tmp_path, gold, 1, b) for b in (0, 1)] == ["x", "x"]
    assert [_simulate(tmp_path, gate, 1, b) for b in (0, 1)] == ["0", "1"]

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True, assume="a"))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["memory_read_unsupported"]


@needs_tools
def test_negative_constant_index_is_never_certified(tmp_path):
    gold = f"{_AB_HEAD}{_WORDS}assign y = r[2'sb11];\nendmodule\n"
    gate = f"{_AB_HEAD}assign y = 1'b1;\nendmodule\n"
    assert _simulate(tmp_path, gold, 0, 0) == "x"

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["memory_read_unsupported"]


@needs_tools
def test_integer_declarations_leave_an_unsigned_address_certified(tmp_path):
    """``integer`` loops and parameters are 32 bits wide, not narrow signed."""
    gold = (
        "module m #(parameter integer DEPTH = 4)(input a, input b, output y);\n"
        "  reg r [0:DEPTH-1]; integer k;\n"
        "  initial for (k = 0; k < DEPTH; k = k + 1) r[k] = k[0];\n"
        "  assign y = r[{a, b}];\nendmodule\n"
    )
    gate = f"{_AB_HEAD}assign y = b;\nendmodule\n"

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "equivalent"


def _casex(first, second):
    return (
        f"{_X_SELECTOR}always @* casex (v) {first} {second} default: y = 0; "
        "endcase\nendmodule\n"
    )


@needs_tools
@pytest.mark.parametrize(
    "fields",
    [{"three_valued": True}, {"ignore_gold_x": True}],
    ids=["three-valued", "ignore-gold-x"],
)
def test_casex_arm_order_is_never_certified(tmp_path, fields):
    """An ``x`` selector matches both arms, so the first one wins."""
    arms = ("1'b0: y = 0;", "1'b1: y = 1;")
    gold, gate = _casex(*arms), _casex(*reversed(arms))
    assert _simulate(tmp_path, gold, 1, 0) == "0"
    assert _simulate(tmp_path, gate, 1, 0) == "1"

    report = run_equiv(_request(tmp_path, gold, gate, **fields))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["casex_unsupported"]


def _casez(first, second, declaration):
    return (
        "module m(input a, input b, output reg y);\n"
        f"  {declaration}\n"
        f"  always @* casez ({{v, a}}) {first} {second} default: y = 0; endcase\n"
        "endmodule\n"
    )


_CASEZ_ARMS = ("2'b00: y = 0;", "2'b10: y = 1;")


@needs_tools
def test_casez_over_an_undriven_bit_is_never_certified(tmp_path):
    """Simulation reads it as ``z``, a wildcard, so the first arm wins."""
    gold = _casez(*_CASEZ_ARMS, "wire v;")
    gate = _casez(*reversed(_CASEZ_ARMS), "wire v;")
    assert _simulate(tmp_path, gold, 0, 0) == "0"
    assert _simulate(tmp_path, gate, 0, 0) == "1"

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "inconclusive"
    codes = [d["code"] for d in report["diagnostics"]]
    assert codes == ["casez_undriven_unsupported"]


@needs_tools
def test_casez_over_driven_bits_is_certified(tmp_path):
    gold = _casez(*_CASEZ_ARMS, "wire v = b;")
    gate = _casez(*reversed(_CASEZ_ARMS), "wire v = b;")

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "equivalent"


def _sv_request(tmp_path, gold, gate, **fields):
    for name, source in (("gold", gold), ("gate", gate)):
        (tmp_path / f"{name}.sv").write_text(source)
    request = {
        name: {"sources": [f"{name}.sv"], "top": "m"} for name in ("gold", "gate")
    }
    (tmp_path / "request.json").write_text(json.dumps({**request, **fields}))
    return str(tmp_path / "request.json")


_NARROW_SIGNED_INDICES = {
    "size-cast": "assign y = r[2'(-1)];",
    "type-cast": "typedef logic signed [1:0] t; assign y = r[t'(-1)];",
    "cast-constant": "localparam K = 2'(-1); assign y = r[K];",
    "memory-word": "wire signed [1:0] k [0:0]; assign k[0] = -1; assign y = r[k[0]];",
}


@needs_tools
@pytest.mark.parametrize(
    "body", _NARROW_SIGNED_INDICES.values(), ids=_NARROW_SIGNED_INDICES
)
def test_index_signed_without_a_signed_declaration_is_never_certified(tmp_path, body):
    gold = f"{_AB_HEAD}{_WORDS}{body}\nendmodule\n"
    gate = f"{_AB_HEAD}assign y = 1'b1;\nendmodule\n"
    assert _simulate(tmp_path, gold, 0, 0, "sv") == "x"

    report = run_equiv(_sv_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["memory_read_unsupported"]


_TWO_STATE_USES = {
    "variable": ("bit v; assign v = a ? 1'bx : b; assign y = v;", "0"),
    "cast": ("assign y = int'(a ? 1'bx : b);", "0"),
    "constant": ("localparam bit K = 1'bx; assign y = K;", "0"),
}


@needs_tools
@pytest.mark.parametrize(
    ("body", "simulated"), _TWO_STATE_USES.values(), ids=_TWO_STATE_USES
)
@pytest.mark.parametrize("gate_value", ["1'bx", "1'b0"])
def test_two_state_conversion_is_never_decided(tmp_path, body, simulated, gate_value):
    """Simulation turns the ``x`` into 0, so neither an ``equivalent`` against
    ``x`` nor a counterexample against 0 may stand."""
    gold = f"{_AB_HEAD}{body}\nendmodule\n"
    gate = f"{_AB_HEAD}assign y = a ? {gate_value} : b;\nendmodule\n"
    assert _simulate(tmp_path, gold, 1, 0, "sv") == simulated

    report = run_equiv(_sv_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["two_state_unsupported"]


@needs_tools
def test_two_state_parameters_with_defined_values_are_certified(tmp_path):
    gold = (
        "module m #(parameter int W = 1)(input a, input b, output y);\n"
        "  localparam bit INVERT = 1'b0;\n"
        "  logic [W-1:0] v; assign v = a ^ INVERT; assign y = v[0];\nendmodule\n"
    )
    gate = f"{_AB_HEAD}assign y = a;\nendmodule\n"

    report = run_equiv(_sv_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "equivalent"


@needs_tools
@pytest.mark.parametrize("fields", [{}, {"three_valued": True}], ids=["two", "three"])
def test_escaped_top_name_takes_an_assumption(tmp_path, fields):
    source = "module m(input a, output y);\n  assign y = a;\nendmodule\n"
    request = _sv_request(tmp_path, source, source, assume="a", **fields)
    document = json.loads(Path(request).read_text())
    for side in ("gold", "gate"):
        document[side]["top"] = "\\m"
    Path(request).write_text(json.dumps(document))

    assert run_equiv(request)["status"] == "equivalent"


@needs_tools
@pytest.mark.parametrize("side", ["gold", "gate"])
def test_source_check_timeout_is_an_inconclusive_report(tmp_path, monkeypatch, side):
    run = equiv._run_yosys_subprocess

    def time_out_the_parse(script_path, timeout_s, yosys_binary):
        result = run(script_path, timeout_s, yosys_binary)
        if not script_path.endswith(f"equiv_source_{side}.ys"):
            return result
        return replace(result, timed_out=True, returncode=None, elapsed_s=100.0)

    monkeypatch.setattr(equiv, "_run_yosys_subprocess", time_out_the_parse)
    source = f"{_AB_HEAD}assign y = a;\nendmodule\n"

    report = run_equiv(_request(tmp_path, source, source, three_valued=True))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["process_timeout"]
    assert f"parsing the {side} sources" in report["diagnostics"][0]["message"]
    assert report["elapsed_s"] >= 100.0


_COMPUTED_UNKNOWN = (
    f"{_AB_HEAD}localparam [1:0] C = 2'b11;\n  localparam bit P = C[2];\n"
    "  assign y = a ? P : b;\nendmodule\n"
)
_OVERRIDDEN_UNKNOWN = (
    "module c(input a, input b, output y);\n"
    "  parameter bit P = 0;\n  assign y = a ? P : b;\nendmodule\n"
    f"{_AB_HEAD}c #(.P(1'bx)) u(.a(a), .b(b), .y(y));\nendmodule\n"
)


@needs_tools
@pytest.mark.parametrize(
    "gold", [_COMPUTED_UNKNOWN, _OVERRIDDEN_UNKNOWN], ids=["computed", "override"]
)
def test_two_state_parameter_holding_an_unknown_is_never_certified(tmp_path, gold):
    gate = f"{_AB_HEAD}assign y = a ? 1'bx : b;\nendmodule\n"
    assert _simulate(tmp_path, gold, 1, 0, "sv") == "0"

    report = run_equiv(_sv_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["two_state_unsupported"]


@needs_tools
@pytest.mark.parametrize("field", ["three_valued", "ignore_gold_x"])
def test_casez_over_a_written_z_takes_no_verdict_from_the_netlists(tmp_path, field):
    """The replay runs the netlists, where the wildcard is already lost, so a
    counterexample it confirms proves nothing."""
    gold = (
        "module m(input a, input b, output reg y);\n  wire [1:0] s = {1'bz, a};\n"
        "  always @* casez (s) 2'b1?: y = b ? 1'bx : 1'b0; 2'b0?: y = 1'b0;\n"
        "    default: y = 1'b0; endcase\nendmodule\n"
    )
    gate = f"{_AB_HEAD}assign y = b ? 1'bx : 1'b0;\nendmodule\n"
    assert _simulate(tmp_path, gold, 0, 1) == "x"

    report = run_equiv(_request(tmp_path, gold, gate, **{field: True}))

    assert report["status"] == "inconclusive"
    codes = [d["code"] for d in report["diagnostics"]]
    assert codes == ["casez_undriven_unsupported"]


@needs_tools
@pytest.mark.parametrize(
    ("gold_body", "gate_body"),
    [
        ("bufif1 (y, 1'bz, 1'b1);", "assign y = 1'bz;"),
        ("and (y, 1'bz);", "assign y = 1'bz;"),
        ("wire w; or (y, w);", "wire w; assign y = w;"),
    ],
    ids=["bufif1", "and", "undriven"],
)
def test_primitive_lowered_to_a_wire_beside_z_is_never_certified(
    tmp_path, gold_body, gate_body
):
    gold = f"{_AB_HEAD}{gold_body}\nendmodule\n"
    gate = f"{_AB_HEAD}{gate_body}\nendmodule\n"
    assert _simulate(tmp_path, gold, 0, 0) == "x"
    assert _simulate(tmp_path, gate, 0, 0) == "z"

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["tristate_unsupported"]


@needs_tools
def test_primitive_over_defined_nets_is_certified(tmp_path):
    gold = f"{_AB_HEAD}buf (y, a);\nendmodule\n"
    gate = f"{_AB_HEAD}assign y = a;\nendmodule\n"

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "equivalent"
