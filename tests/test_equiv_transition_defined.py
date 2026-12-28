"""The two-valued state assumption behind a register join, and the literal
reproduction of issue #11227, against real Yosys."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.equiv import run_equiv
from test_equiv_transition_duplicate import (
    _POISON_RTL,
    _run_equiv,
    _write,
    requires_yosys,
)

_INIT = _POISON_RTL.replace("reg ra, rb;", "reg ra = 0, rb = 0;")


def _one_flip_flop(source: str) -> str:
    """``source`` keeping only ``ra``, under both names, beside the rewrite
    stage 1 cannot finish."""

    lines = [line for line in source.splitlines() if not line.startswith("    rb <=")]
    return (
        "\n".join(lines)
        .replace("reg ra = 0, rb = 0;", "reg ra = 0; wire rb = ra;")
        .replace("assign n1 = a & b;", "assign n1 = ~(a & b);")
        .replace("state_r <= n1 ^ c;", "state_r <= (~n1) ^ c;")
    )


def _loads_x(rb: str) -> str:
    return _INIT.replace("ra <= d & e;", "ra <= rst ? 1'bx : (d & e);").replace(
        "rb <= ~(~d | ~e);", f"rb <= rst ? 1'bx : {rb};"
    )


#: ``rb`` tells a loaded ``x`` in ``ra`` apart, so the members' inputs differ
#: only in a state no defined state and input describes.
_MEMBERS = _loads_x("(~(~d | ~e) & ((ra === 1'b0) || (ra === 1'b1)))")

#: The members do compute one value; a later register tells ``x`` apart.
_OBSERVER = _loads_x("~(~d | ~e)").replace("output p, output q", "output p, q, obs")


def _observe(source: str, sample: str) -> str:
    register = (
        "  reg seen = 0;\n"
        f"  always @(posedge clk) seen <= {sample};\n"
        "  assign obs = seen;\n  assign p ="
    )
    return source.replace("  assign p =", register)


@requires_yosys
@pytest.mark.parametrize("rtl_side", ["gold", "gate"])
@pytest.mark.parametrize(
    "source, netlist",
    [
        (_MEMBERS, _one_flip_flop(_MEMBERS)),
        (
            _observe(_OBSERVER, "c & ((ra ^ rb) === 1'b0)"),
            _observe(_one_flip_flop(_OBSERVER), "c"),
        ),
    ],
    ids=["duplicate-proof", "final-proof"],
)
def test_a_join_is_refused_when_a_register_can_load_x(
    tmp_path, rtl_side, source, netlist
):
    rtl = _write(tmp_path, "rtl.v", source)
    other = _write(tmp_path, "netlist.v", netlist)
    gold, gate = (rtl, other) if rtl_side == "gold" else (other, rtl)

    report = _run_equiv(tmp_path, gold, gate)

    check = report["transition_check"]
    assert report["status"] != "equivalent"
    assert check["status"] == "not_proven", check["reason"]
    assert "can be undefined" in check["reason"]
    assert "p[0].D" in check["reason"]


@requires_yosys
@pytest.mark.parametrize("rtl_side", ["gold", "gate"])
def test_a_join_is_refused_when_an_asynchronous_reset_loads_x(tmp_path, rtl_side):
    """Lowered to bit cells this reset reads as 0, so no assertion sees it."""

    source = _INIT.replace(
        "  always @(posedge clk) begin\n    ra <= d & e;\n",
        "  always @(posedge clk or posedge rst) if (rst) begin\n"
        "    ra <= 1'bx; rb <= 1'bx;\n  end else begin\n    ra <= d & e;\n",
    )
    netlist = (
        source.replace("reg ra = 0, rb = 0;", "reg ra = 0; wire rb = ra;")
        .replace(" rb <= 1'bx;", "")
        .replace("    rb <= ~(~d | ~e);\n", "")
        .replace("assign n1 = a & b;", "assign n1 = ~(a & b);")
        .replace("state_r <= n1 ^ c;", "state_r <= (~n1) ^ c;")
    )
    rtl = _write(tmp_path, "rtl.v", source)
    other = _write(tmp_path, "netlist.v", netlist)
    gold, gate = (rtl, other) if rtl_side == "gold" else (other, rtl)

    report = _run_equiv(tmp_path, gold, gate)

    check = report["transition_check"]
    assert report["status"] != "equivalent"
    assert check["status"] == "unsupported", check["reason"]
    assert "asynchronous reset loads an undefined value" in check["reason"]


_LITERAL_GOLD = """\
module t(input clk, input [63:0] x, input [63:0] y, output [63:0] o,
         output p, output q);
  reg a, b;
  reg [63:0] r;
  always @(posedge clk) begin
    a <= x[0] & y[0];
    b <= ~(~x[0] | ~y[0]);
    r <= x * y;
  end
  assign o = r; assign p = a; assign q = b;
endmodule
"""


@requires_yosys
def test_the_reproduction_of_issue_11227_is_proven(tmp_path: Path):
    """Both sides store two registers; only ``opt -noff`` merged the gate's.
    The multipliers keep stage 1 from finishing."""

    gate_rtl = _LITERAL_GOLD.replace("b <= ~(~x[0] | ~y[0]);", "b <= x[0] & y[0];")
    gate_rtl = gate_rtl.replace("r <= x * y;", "r <= y * x;")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "engine": "yosys-sequential",
                "timeout_s": 20,
                "gold": {
                    "sources": [_write(tmp_path, "gold.v", _LITERAL_GOLD)],
                    "top": "t",
                },
                "gate": {
                    "sources": [_write(tmp_path, "gate.v", gate_rtl)],
                    "top": "t",
                },
            }
        ),
        encoding="utf-8",
    )

    report = run_equiv(str(request))

    check = report["transition_check"]
    assert report["status"] == "equivalent", check["reason"]
    assert check["status"] == "proven"
    assert check["registers"] == {"gold": 66, "gate": 66, "mapped": 66}
