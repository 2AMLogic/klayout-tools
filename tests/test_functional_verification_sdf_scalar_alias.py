"""Icarus cannot insert an INTERCONNECT through a scalar assign alias (#12642)."""

import json

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools import functional_verification as fv

_ANSI = """(input i, output ctrl_o, output tie_ctrl_o,
            output in_alias_o, output cell_alias_o, output tie_alias_o);"""
_NON_ANSI = """(i, ctrl_o, tie_ctrl_o, in_alias_o, cell_alias_o, tie_alias_o);
  input i;
  output ctrl_o;
  output tie_ctrl_o;
  output in_alias_o;
  output cell_alias_o;
  output tie_alias_o;"""
_DUT = """\
`timescale 1ps/1ps
module BUF (input A, output Y);
  buf (Y, A);
  specify (A => Y) = 0; endspecify
endmodule
module TIELO (output L);
  assign L = 1'b0;
endmodule
module dut {header}
  wire n_cell, n_tie;
  BUF   u_ctrl (.A(i), .Y(ctrl_o));
  TIELO u_tie_ctrl (.L(tie_ctrl_o));
  BUF   u_cell (.A(i), .Y(n_cell));
  TIELO u_tie (.L(n_tie));
  assign in_alias_o = i;
  assign cell_alias_o = n_cell;
  assign tie_alias_o = n_tie;
endmodule
"""
# ctrl_o is an alias only in the bench. Its DUT arc must still annotate.
_WRAPPER = """\
module tb (input i, output ctrl_o, output tie_ctrl_o, output tie_alias_o);
  wire ctrl;
  dut u_dut (.i(i), .ctrl_o(ctrl), .tie_ctrl_o(tie_ctrl_o), .tie_alias_o(tie_alias_o));
  assign ctrl_o = ctrl;
endmodule
"""
_SDF = """\
(DELAYFILE (SDFVERSION "3.0") (DESIGN "dut") (DIVIDER .) (TIMESCALE 1ps)
  (CELL (CELLTYPE "dut") (INSTANCE)
    (DELAY (ABSOLUTE
      (INTERCONNECT u_ctrl.Y ctrl_o (9:9:9))
      (INTERCONNECT u_tie_ctrl.L tie_ctrl_o (11:11:11))
      {arcs}
    ))
  )
)
"""
_ALIASES = [
    ("i", "in_alias_o", "i", "(7:7:7)"),
    ("u_cell.Y", "cell_alias_o", "n_cell", "(5:5:5)"),
    ("u_tie.L", "tie_alias_o", "n_tie", "(13:13:13)"),
]
_BENCH = """\
import cocotb
from cocotb.triggers import Timer, with_timeout
from cocotb.utils import get_sim_time

@cocotb.test()
async def controls(dut):
    dut.i.value = 0
    for t, value in [(100, 1), (200, 0)]:
        await Timer(t - get_sim_time("ps"), unit="ps")
        dut.i.value = value
        for name, delay in {edges}:
            await with_timeout(dut[name].value_change, 20, "ps")
            assert get_sim_time("ps") == t + delay
            assert dut[name].value == value
        assert dut.tie_ctrl_o.value == dut.tie_alias_o.value == 0
"""


def _request(tmp_path, header, arcs, scoped, *, concat=False):
    design = _DUT.format(header=header) + (_WRAPPER if scoped else "")
    edges = [("ctrl_o", 9)]
    if concat:
        for _, port, net, _ in _ALIASES:
            design = design.replace(
                f"assign {port} = {net};", f"assign {port} = {{{net}}};"
            )
        edges = [("cell_alias_o", 5), ("in_alias_o", 7), *edges]
    (tmp_path / "dut.v").write_text(design)
    (tmp_path / "case.sdf").write_text(_SDF.format(arcs=arcs))
    (tmp_path / "alias_bench.py").write_text(_BENCH.format(edges=edges))
    sdf = {"file": "case.sdf", "corner": "typ"}
    if scoped:
        sdf["scope"] = "u_dut"
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "engine": "icarus",
                "sources": ["dut.v"],
                "hdl_toplevel": "tb" if scoped else "dut",
                "testbench": {"module": "alias_bench", "search_path": "."},
                "options": {"timescale": ["1ps", "1ps"], "sdf": sdf},
            }
        )
    )
    return str(request), {path: path.read_bytes() for path in tmp_path.iterdir()}


@pytest.fixture(params=[_ANSI, _NON_ANSI], ids=["ansi", "non-ansi"])
def header(request):
    return request.param


@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize(
    ("source", "port", "net", "delay"),
    [
        *_ALIASES,
        ("i", "in_alias_o", "i", "(0:0:7)"),
        ("u_cell.Y", "cell_alias_o", "n_cell", "(0:0:0) (0:5:0)"),
    ],
)
def test_scalar_alias_refused_before_build(
    tmp_path, monkeypatch, header, scoped, source, port, net, delay
):
    arc = f"(INTERCONNECT {source} {port} {delay})"
    request, originals = _request(tmp_path, header, arc, scoped)

    def unexpected_build(*args, **kwargs):
        pytest.fail("started simulator build for a nonzero scalar alias arc")

    monkeypatch.setattr(fv, "_engine_version", lambda engine: "13.0")
    monkeypatch.setattr(fv, "_run_build", unexpected_build)
    with pytest.raises(fv.FunctionalVerificationError) as exc:
        fv.run_functional_verification(request)
    assert f"INTERCONNECT delay from {source} to scalar output {port}" in str(exc.value)
    assert f"assign {port} = {net}" in str(exc.value)
    for path, original in originals.items():
        assert path.read_bytes() == original


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("case", "scoped"),
    [
        ("controls", False),
        ("controls", True),
        ("zero", False),
        ("zero", True),
        ("concat", False),
    ],
)
def test_scalar_output_timing_on_icarus(tmp_path, header, scoped, case):
    arcs = []
    if case != "controls":
        for source, port, _, delay in _ALIASES:
            value = "(0:0:0)" if case == "zero" else delay
            arcs.append(f"(INTERCONNECT {source} {port} {value})")
    request, originals = _request(
        tmp_path, header, "\n".join(arcs), scoped, concat=case == "concat"
    )
    report = fv.run_functional_verification(request)
    for path, original in originals.items():
        assert path.read_bytes() == original
    assert report["status"] == "pass"
    sdf = report["environment"]["sdf"]
    assert sdf["annotated"] is True
    assert sdf["partial"] is (case == "zero")
    total = 5 if case == "concat" else 2
    assert sdf["interconnect_delays"] == {
        "total": total,
        "non_zero": total,
        "unclassified": 0,
    }
    counts = {key: item["count"] for key, item in sdf["dropped"].items()}
    assert counts == (
        {"zero_delay_alias_port_interconnect": 3} if case == "zero" else {}
    )
