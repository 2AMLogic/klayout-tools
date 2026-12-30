"""Issues #12252 and #12254: Icarus timing at concatenated vector inputs.

Icarus 13.0 cannot annotate an `INTERCONNECT` onto `k.a[0]` of
`.a({s, nb[0]})`. klt does not refuse that shape early; the post-run
diagnostic gate still fails the run. The tests below pin what the refusal
message and the CLI guide advise. They sample the receiving port, because
some rewrites are accepted without a diagnostic and still lose the delay.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_ICARUS
from klayout_tools import functional_verification_sdf_internal_bus as fvib
from klayout_tools.functional_verification import run_functional_verification
from klayout_tools.functional_verification_base import FunctionalVerificationError

_CELLS = """\
`timescale 1ns/1ps
module drv(A, Y);
  input A;
  output Y;
  buf (Y, A);
  specify
    (A => Y) = 0;
  endspecify
endmodule

module vec(a);
  input [1:0] a;
endmodule
"""

# `d1.Y -> k.a[1]` takes 0.2 ns and `d0.Y -> k.a[0]` 0.3 ns after `in` rises
# at 5 ns. Sample before either arrival, between them, and after both.
_BENCH = """\
`timescale 1ns/1ps
module tb;
  reg in = 0;
  top u (.in(in));
  initial begin
    #5 in = 1;
    #0.05 $display("SAMPLE %b", u.k.a);
    #0.20 $display("SAMPLE %b", u.k.a);
    #0.1 $display("SAMPLE %b", u.k.a);
    $display("DONE");
    $finish;
  end
endmodule
"""

_SDF = """\
(DELAYFILE (SDFVERSION "3.0") (DIVIDER .) (TIMESCALE 1ns)
 (CELL (CELLTYPE "top") (INSTANCE) (DELAY (ABSOLUTE
  (INTERCONNECT d1.Y k.a[1] (0.2:0.2:0.2))
  (INTERCONNECT d0.Y k.a[0] (0.3:0.3:0.3))
 ))))
"""

_BOTH_DELAYED = ["SAMPLE 00", "SAMPLE 10", "SAMPLE 11"]


def _top(
    wires: str, d0_output: str, port: str, extra: str = "", *, d1_output: str = "s"
) -> str:
    return f"""\
module top(in);
  input in;
  {wires}
  drv d1(.A(in), .Y({d1_output}));
  drv d0(.A(in), .Y({d0_output}));
  vec k(.a({port}));
{extra}endmodule
"""


_MIXED = _top("wire [1:0] nb; wire s;", "nb[0]", "{s, nb[0]}")
_ALL_SCALAR = _top("wire s, s0;", "s0", "{s, s0}")
_REWRITE_WIRES = "wire [1:0] nb; wire s, s0;"


_ASSIGN_BIT = _top(_REWRITE_WIRES, "s0", "{s, s0}", "  assign nb[0] = s0;\n")
_ASSIGN_OUTPUT = _ALL_SCALAR.replace("top(in);", "top(in, o);\n  output o;").replace(
    "endmodule", "  assign o = s0;\nendmodule"
)
_BUS_BITS = _top("wire [1:0] nb;", "nb[0]", "{nb[1], nb[0]}", d1_output="nb[1]")
_TWO_READERS = _top("wire s, s0;", "s0", "{s, s0}", "  vec j(.a({s, s0}));\n")
_TWO_PORT_SDF = _SDF.replace(
    " ))))",
    "  (INTERCONNECT d1.Y j.a[1] (0.2:0.2:0.2))\n"
    "  (INTERCONNECT d0.Y j.a[0] (0.3:0.3:0.3))\n ))))",
)
_SCALAR_LOADS = _ASSIGN_BIT.replace(
    "vec k(.a({s, s0}));", "drv k1(.A(s), .Y()); drv k0(.A(s0), .Y());"
)


def _run(
    tmp_path: Path,
    netlist: str,
    sdf: str = _SDF,
    receiver: str = "u.k.a",
) -> tuple[dict, list[str]]:
    """Run the verb with a native Verilog bench; return ``environment.sdf``
    and the port samples."""
    (tmp_path / "dut.v").write_text(_CELLS + netlist, encoding="utf-8")
    (tmp_path / "tb.v").write_text(_BENCH.replace("u.k.a", receiver), encoding="utf-8")
    (tmp_path / "route.sdf").write_text(sdf, encoding="utf-8")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "engine": "icarus",
                "sources": ["dut.v", "tb.v"],
                "hdl_toplevel": "top",
                "testbench": {
                    "verilog_top": "tb",
                    "dut_instance": "tb.u",
                    "pass_marker": "DONE",
                },
                "options": {"sdf": {"file": "route.sdf"}},
            }
        ),
        encoding="utf-8",
    )

    report = run_functional_verification(str(request))

    assert report["status"] == "pass"
    log = Path(report.local_paths["test_log"]).read_text(encoding="utf-8")
    samples = [line for line in log.splitlines() if line.startswith("SAMPLE")]
    return report["environment"]["sdf"], samples


@SKIP_NO_ICARUS
def test_mixed_concatenation_passes_preflight_and_fails_the_gate(tmp_path):
    """Not refused before the build, and only the bus-bit arc is blamed. The
    gate names the SDF line; line 4 is the `d0.Y -> k.a[0]` entry."""
    with pytest.raises(FunctionalVerificationError) as excinfo:
        _run(tmp_path, _MIXED)

    message = str(excinfo.value)
    assert "did not fully apply" in message
    assert "2 diagnostic(s)" in message  # one rejected entry, two lines
    assert "klt_sdf_snapshot.sdf:4: Could not find intermodpath!" in message


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("netlist", "route", "receiver"),
    [
        pytest.param(_ALL_SCALAR, _SDF, "u.k.a", id="all-scalar"),
        pytest.param(
            _BUS_BITS.replace("{nb[1], nb[0]}", "nb"), _SDF, "u.k.a", id="whole-bus"
        ),
        pytest.param(
            _BUS_BITS.replace("{nb[1], nb[0]}", "nb[1:0]"),
            _SDF,
            "u.k.a",
            id="part-select",
        ),
        pytest.param(
            _SCALAR_LOADS,
            _SDF.replace("k.a[1]", "k1.A").replace("k.a[0]", "k0.A"),
            "{u.k1.A, u.k0.A}",
            id="scalar-loads-with-assign",
        ),
        pytest.param(
            _top(_REWRITE_WIRES, "s0", "{s, s0}", "  drv nb0(.A(s0), .Y(nb[0]));\n"),
            _SDF,
            "u.k.a",
            id="bus-driven-by-a-buffer-cell",
        ),
    ],
)
def test_annotatable_wiring_delivers_both_delays(tmp_path, netlist, route, receiver):
    sdf, samples = _run(tmp_path, netlist, route, receiver)

    assert sdf["annotated"] is True
    assert samples == _BOTH_DELAYED


@SKIP_NO_ICARUS
def test_moving_only_the_driver_still_fails(tmp_path):
    netlist = _top(_REWRITE_WIRES, "s0", "{s, nb[0]}", "  assign nb[0] = s0;\n")

    with pytest.raises(FunctionalVerificationError, match="did not fully apply"):
        _run(tmp_path, netlist)


_UNSAFE = [
    pytest.param(_ASSIGN_BIT, _SDF, "u.k.a", ["d0.Y → k.a[0]"], id="assign-bus-bit"),
    pytest.param(_ASSIGN_OUTPUT, _SDF, "u.k.a", ["d0.Y → k.a[0]"], id="assign-output"),
    pytest.param(
        _BUS_BITS, _SDF, "u.k.a", ["d1.Y → k.a[1]", "d0.Y → k.a[0]"], id="bus-bits"
    ),
    pytest.param(
        _TWO_READERS,
        _TWO_PORT_SDF,
        "{u.k.a, u.j.a}",
        [f"d{i}.Y → {inst}.a[{i}]" for inst in ("k", "j") for i in (1, 0)],
        id="two-vector-readers",
    ),
]


@SKIP_NO_ICARUS
@pytest.mark.parametrize(("netlist", "route", "receiver", "arcs"), _UNSAFE)
def test_refuse_silent_timing_errors(tmp_path, netlist, route, receiver, arcs):
    with pytest.raises(
        FunctionalVerificationError, match="before the build"
    ) as excinfo:
        _run(tmp_path, netlist, route, receiver)

    assert f"{len(arcs)} non-zero INTERCONNECT arc" in str(excinfo.value)
    for arc in arcs:
        assert arc in str(excinfo.value)


@SKIP_NO_ICARUS
@pytest.mark.parametrize(("netlist", "route", "receiver", "arcs"), _UNSAFE)
def test_zero_delays_still_annotate(tmp_path, netlist, route, receiver, arcs):
    route = route.replace("0.2", "0").replace("0.3", "0")
    sdf, samples = _run(tmp_path, netlist, route, receiver)

    assert sdf["annotated"] is True
    assert sdf["dropped"] == {}
    assert samples == ["SAMPLE 1111" if netlist == _TWO_READERS else "SAMPLE 11"] * 3


@SKIP_NO_ICARUS
def test_only_the_assign_read_operand_has_zero_delay(tmp_path):
    sdf, samples = _run(tmp_path, _ASSIGN_BIT, _SDF.replace("0.3", "0"))

    assert sdf["annotated"] is True
    assert samples == ["SAMPLE 01", "SAMPLE 11", "SAMPLE 11"]


def _preflight(tmp_path, source, route, top="top", scope=None):
    dut = tmp_path / "dut.v"
    dut.write_text(source, encoding="utf-8")
    sdf = tmp_path / "route.sdf"
    sdf.write_text(route, encoding="utf-8")
    fvib._reject_sdf_internal_bus_delays(str(sdf), [str(dut)], top, scope)


def test_mixed_refusal_names_both_kinds_of_arcs_and_counts_zero_drops(tmp_path):
    source = _CELLS + _ASSIGN_BIT.replace(
        "endmodule",
        "  drv bus_driver(.A(in), .Y(nb[1]));\n"
        "  drv bus_load(.A(nb[1]), .Y());\n"
        "  drv zero_load(.A(nb[1]), .Y());\n"
        "endmodule",
    )
    route = _SDF.replace(
        " ))))",
        "  (INTERCONNECT bus_driver.Y bus_load.A (0.4))\n"
        "  (INTERCONNECT bus_driver.Y zero_load.A (0))\n"
        " ))))",
    )

    with pytest.raises(FunctionalVerificationError, match="before the build") as exc:
        _preflight(tmp_path, source, route)

    internal_arc = "bus_driver.Y → bus_load.A (shared bit 'nb[1]')"
    concat_arc = "d0.Y → k.a[0]"
    assert internal_arc in str(exc.value)
    assert concat_arc in str(exc.value)
    assert exc.value.carried == (internal_arc, concat_arc)
    dropped = exc.value.details["sdf"]["dropped"]
    assert dropped[fvib.SDF_INTERNAL_BUS_NET_DROPPED_CLASS]["count"] == 1


def test_declared_indices_and_escaped_instance_under_annotation_scope(tmp_path):
    cells = _CELLS.replace("input [1:0] a;", "input wire [2:3] a;")
    dut = _ASSIGN_BIT.replace("top(in);\n  input in;", "top(input in);").replace(
        "vec k(", r"vec \k[1] ("
    )
    source = cells + dut + "module wrapper; top u(); endmodule"
    route = r"""(DELAYFILE (DIVIDER /)
      (CELL (CELLTYPE "top") (INSTANCE) (DELAY (ABSOLUTE
        (INTERCONNECT d1/Y k\[1\]/a[2] (1))
        ( interconnect d0/Y /* low wire */ k\[1\]/a[3] (0:0:0.3))
        (INTERCONNECT d0/Y k\[1\]/a\[3\] (1))
        (INTERCONNECT d0/Y other/k\[1\]/a[3] (1))
      ))))"""

    with pytest.raises(FunctionalVerificationError) as excinfo:
        _preflight(tmp_path, source, route, top="wrapper", scope="u")

    assert "1 non-zero INTERCONNECT arc" in str(excinfo.value)
    assert r"d0/Y → k\[1\]/a[3]" in str(excinfo.value)


def test_second_output_concatenation_is_not_an_input_reader(tmp_path):
    source = (
        _CELLS
        + "module bus_driver(output [1:0] a); endmodule\n"
        + _TWO_READERS.replace("vec j(", "bus_driver j(")
    )
    _preflight(tmp_path, source, _SDF)


def test_ambiguous_cell_declaration_does_not_supply_a_bit_mapping(tmp_path):
    source = _CELLS + "module vec(input [0:1] a); endmodule\n" + _ASSIGN_BIT
    _preflight(tmp_path, source, _SDF)


def test_refusal_explains_the_concatenated_port_rewrite(tmp_path):
    netlist = _top("wire [1:0] nb; wire s;", "nb[0]", "{s, s}", "  vec j(.a(nb[0]));\n")
    with pytest.raises(FunctionalVerificationError) as excinfo:
        _preflight(tmp_path, _CELLS + netlist, _SDF.replace("k.a[0]", "j.a"))

    message = str(excinfo.value)
    assert "move all operands from that bus" in message
    assert "connect the port to them directly" in message
    assert "Do not also read those wires with an 'assign'" in message
    assert "safe for scalar pins only" in message
