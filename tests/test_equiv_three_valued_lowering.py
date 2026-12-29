"""Constructs whose Yosys lowering loses an ``x`` that simulation keeps, under
``request.three_valued`` / ``request.ignore_gold_x`` of ``klt equiv`` (issue
#11739): each is compared as simulated, or never certified equivalent.
"""

from __future__ import annotations

import pytest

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
