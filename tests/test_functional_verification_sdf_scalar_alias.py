"""Icarus timing through scalar output assignments (#12642)."""

import json

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools import functional_verification as fv
from klayout_tools.functional_verification_sdf_output_concat import (
    _sdf_buses_with_nonzero_output_bit_arcs,
)

_ANSI = """(input i, output ctrl_o, output tie_ctrl_o,
            output in_alias_o, output cell_alias_o, output tie_alias_o);"""
_NON_ANSI = """(i, ctrl_o, tie_ctrl_o, in_alias_o, cell_alias_o, tie_alias_o);
  input i;
  output ctrl_o;
  output tie_ctrl_o;
  output in_alias_o;
  output cell_alias_o;
  output tie_alias_o;"""
_CELLS = """\
`timescale 1ps/1ps
module BUF (input A, output Y);
  buf (Y, A);
  specify (A => Y) = 0; endspecify
endmodule
module TIELO (output L);
  assign L = 1'b0;
endmodule
"""
_DUT = """\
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
_CONTROLS = """\
      (INTERCONNECT u_ctrl.Y ctrl_o (9:9:9))
      (INTERCONNECT u_tie_ctrl.L tie_ctrl_o (11:11:11))
"""
_SDF = """\
(DELAYFILE (SDFVERSION "3.0") (DESIGN "dut") (DIVIDER .) (TIMESCALE 1ps)
  (CELL (CELLTYPE "dut") (INSTANCE)
    (DELAY (ABSOLUTE
      {arcs}
    ))
  )
)
"""
# The comment names an alias. The arc itself is the direct control's.
_COMMENTED_CONTROLS = _CONTROLS.replace(
    "(INTERCONNECT u_ctrl.Y", "(INTERCONNECT /* in_alias_o */ u_ctrl.Y"
)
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


def _request(
    tmp_path,
    header,
    arcs,
    scoped,
    *,
    concat=False,
    controls=_CONTROLS,
    assignment="assign in_alias_o = i;",
):
    design = _DUT.format(header=header) + (_WRAPPER if scoped else "")
    design = design.replace("assign in_alias_o = i;", assignment)
    edges = [("ctrl_o", 9)]
    if concat:
        for _, port, net, _ in _ALIASES:
            design = design.replace(
                f"assign {port} = {net};", f"assign {port} = {{{net}}};"
            )
        edges = [("cell_alias_o", 5), ("in_alias_o", 7), *edges]
    return _write_request(
        tmp_path, design, controls + arcs, _BENCH.format(edges=edges), scoped
    )


def _write_request(tmp_path, design, arcs, bench, scoped=False):
    (tmp_path / "dut.v").write_text(_CELLS + design)
    (tmp_path / "case.sdf").write_text(_SDF.format(arcs=arcs))
    (tmp_path / "alias_bench.py").write_text(bench)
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


@pytest.mark.parametrize(
    "arc",
    [
        "(INTERCONNECT i /* input */ in_alias_o (7:7:7))",
        "(INTERCONNECT /* cell_alias_o */ i in_alias_o (7:7:7))",
        "(INTERCONNECT i in_alias_o(7:7:7))",
        "( interconnect i // input\n in_alias_o (0:0:0) (0:0:7))",
    ],
)
def test_scalar_alias_is_found_in_any_entry_spelling(tmp_path, header, arc):
    design = tmp_path / "dut.v"
    design.write_text(_DUT.format(header=header))
    aliases = fv._collect_sdf_alias_port_bits([str(design)], "dut")
    path = tmp_path / "case.sdf"
    path.write_text(_SDF.format(arcs=arc))
    with pytest.raises(
        fv.FunctionalVerificationError, match="from i to scalar output in_alias_o"
    ):
        fv._drop_sdf_zero_delay_alias_port_interconnects(str(path), aliases)
    path.write_text(_SDF.format(arcs=arc.replace("7", "0")))
    text, count = fv._drop_sdf_zero_delay_alias_port_interconnects(str(path), aliases)
    assert count == 1
    assert "in_alias_o" not in text


# Icarus 13.0 cannot annotate an arc across any of these assignments.
_RESPELLED = [
    r"assign \in_alias_o = i;",
    "assign {in_alias_o} = i;",
    r"assign {\in_alias_o } = i;",
]


@pytest.mark.parametrize("assignment", _RESPELLED)
def test_respelled_scalar_alias_refused_before_build(
    tmp_path, monkeypatch, header, assignment
):
    arc = "(INTERCONNECT i in_alias_o (7:7:7))"
    request, _ = _request(tmp_path, header, arc, False, assignment=assignment)
    monkeypatch.setattr(fv, "_engine_version", lambda engine: "13.0")
    monkeypatch.setattr(
        fv, "_run_build", lambda *args, **kwargs: pytest.fail("started the build")
    )
    with pytest.raises(fv.FunctionalVerificationError) as exc:
        fv.run_functional_verification(request)
    assert f"scalar output in_alias_o driven by the alias '{assignment}'" in str(
        exc.value
    )


# Icarus reports an error for a zero arc onto `{i}` as well. It can annotate
# some concatenations, so only an all-zero arc is removed.
@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
@pytest.mark.parametrize("assignment", [*_RESPELLED, "assign in_alias_o = {i};"])
def test_respelled_scalar_alias_drops_zero_delay(tmp_path, header, assignment):
    arc = "(INTERCONNECT i in_alias_o (0:0:0))"
    request, _ = _request(tmp_path, header, arc, False, assignment=assignment)
    report = fv.run_functional_verification(request)
    assert report["status"] == "pass"
    dropped = report["environment"]["sdf"]["dropped"]
    assert {key: item["count"] for key, item in dropped.items()} == {
        "zero_delay_alias_port_interconnect": 1
    }


def test_whole_bus_split_across_scalar_outputs_is_refused(tmp_path):
    design = tmp_path / "dut.v"
    design.write_text(
        "module dut (input [1:0] ib, output y, output z);\n"
        "  assign {y, z} = ib;\n"
        "endmodule\n"
    )
    assert fv._collect_sdf_alias_port_bits([str(design)], "dut") == {
        "y": "assign {y, z} = ib",
        "z": "assign {y, z} = ib",
    }


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("case", "scoped"),
    [
        ("controls", False),
        ("commented", False),
        ("controls", True),
        ("zero", False),
        ("zero", True),
        ("concat", False),
    ],
)
def test_scalar_output_timing_on_icarus(tmp_path, header, scoped, case):
    arcs = []
    if case not in ("controls", "commented"):
        for source, port, _, delay in _ALIASES:
            value = "(0:0:0)" if case == "zero" else delay
            arcs.append(f"(INTERCONNECT {source} {port} {value})")
    request, originals = _request(
        tmp_path,
        header,
        "\n".join(arcs),
        scoped,
        concat=case == "concat",
        controls=_COMMENTED_CONTROLS if case == "commented" else _CONTROLS,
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


# Icarus 13.0 needs both bits of b driven to annotate the arc from u.Y.
_BIT_DUT = """\
module dut {ports}
  wire [1:0] b;
  BUF u (.A(ib[0]), .Y(b[1]));
  assign b[0] = 1'b0;
  assign cell_o = b[1];
  assign input_o = ib[1];
endmodule
"""
_BIT_NON_ANSI = """(ib, cell_o, input_o);
  input [1:0] ib;
  output cell_o;
  output input_o;"""
_BIT_ARCS = """\
      (INTERCONNECT u.Y cell_o (5:5:5))
      (INTERCONNECT ib[1] input_o (7:7:7))
"""
_BIT_BENCH = """\
import cocotb
from cocotb.triggers import Timer, with_timeout
from cocotb.utils import get_sim_time

@cocotb.test()
async def bit_selects(dut):
    dut.ib.value = 0
    for bit, output, delay in [(0, dut.cell_o, 5), (1, dut.input_o, 7)]:
        for value in (1, 0):
            await Timer(100, unit="ps")
            start = get_sim_time("ps")
            dut.ib.value = value << bit
            await with_timeout(output.value_change, 20, "ps")
            assert get_sim_time("ps") == start + delay
            assert output.value == value
"""


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    "ports",
    ["(input [1:0] ib, output cell_o, output input_o);", _BIT_NON_ANSI],
    ids=["ansi", "non-ansi"],
)
def test_scalar_outputs_driven_by_bus_bits_on_icarus(tmp_path, ports):
    design = _BIT_DUT.format(ports=ports)
    request, originals = _write_request(tmp_path, design, _BIT_ARCS, _BIT_BENCH)
    report = fv.run_functional_verification(request)
    for path, original in originals.items():
        assert path.read_bytes() == original
    assert report["status"] == "pass"
    sdf = report["environment"]["sdf"]
    assert sdf["annotated"] is True
    assert sdf["partial"] is False
    assert sdf["dropped"] == {}
    assert sdf["interconnect_delays"]["non_zero"] == 2


def test_non_ansi_bit_selects_keep_zero_delay_alias_count(tmp_path):
    design = tmp_path / "dut.v"
    design.write_text(_BIT_DUT.format(ports=_BIT_NON_ANSI))
    aliases = fv._collect_sdf_alias_port_bits([str(design)], "dut")
    path = tmp_path / "zero.sdf"
    arcs = _BIT_ARCS.replace("5:5:5", "0:0:0").replace("7:7:7", "0:0:0")
    path.write_text(_SDF.format(arcs=arcs))
    text, count = fv._drop_sdf_zero_delay_alias_port_interconnects(str(path), aliases)
    assert count == 2
    assert "INTERCONNECT" not in text


def test_brackets_in_an_escaped_scalar_name_still_refuse_delay(tmp_path):
    design = tmp_path / "dut.v"
    design.write_text(
        r"module dut (output y); wire \n[1] ; assign y = \n[1] ; endmodule"
    )
    aliases = fv._collect_sdf_alias_port_bits([str(design)], "dut")
    path = tmp_path / "case.sdf"
    path.write_text(_SDF.format(arcs="(INTERCONNECT u.Y y (5:5:5))"))
    with pytest.raises(fv.FunctionalVerificationError, match="scalar output y"):
        fv._drop_sdf_zero_delay_alias_port_interconnects(str(path), aliases)


@pytest.mark.parametrize(
    ("arc", "buses"),
    [
        ("(INTERCONNECT /* w[0] */ u.Y y[1] (5:5:5))", {"y"}),
        ("(INTERCONNECT u.Y y[1](5:5:5))", {"y"}),
        ("(INTERCONNECT u.Y /* 5 */ y[1] (0:0:0))", set()),
    ],
)
def test_output_bus_rewrite_reads_the_same_endpoints(arc, buses):
    found = _sdf_buses_with_nonzero_output_bit_arcs(_SDF.format(arcs=arc))
    assert found == buses
