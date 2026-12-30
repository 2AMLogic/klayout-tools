"""Issue #12252: a bus bit inside a concatenated vector input, and how to
finish the #11977 scalar-wire rewrite for one.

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
# at 5 ns, so `k.a` reads `10` at 5.25 ns and `11` at 5.35 ns.
_BENCH = """\
`timescale 1ns/1ps
module tb;
  reg in = 0;
  top u (.in(in));
  initial begin
    #5 in = 1;
    #0.25 $display("SAMPLE %b", u.k.a);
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

_BOTH_DELAYED = ["SAMPLE 10", "SAMPLE 11"]
_LOW_BIT_UNDELAYED = ["SAMPLE 11", "SAMPLE 11"]


def _top(wires: str, d0_output: str, port: str, extra: str = "") -> str:
    return f"""\
module top(in);
  input in;
  {wires}
  drv d1(.A(in), .Y(s));
  drv d0(.A(in), .Y({d0_output}));
  vec k(.a({port}));
{extra}endmodule
"""


_MIXED = _top("wire [1:0] nb; wire s;", "nb[0]", "{s, nb[0]}")
_ALL_SCALAR = _top("wire s, s0;", "s0", "{s, s0}")
_REWRITE_WIRES = "wire [1:0] nb; wire s, s0;"


def _run(tmp_path: Path, netlist: str) -> tuple[dict, list[str]]:
    """Run the verb with a native Verilog bench; return ``environment.sdf``
    and the port samples."""
    (tmp_path / "dut.v").write_text(_CELLS + netlist, encoding="utf-8")
    (tmp_path / "tb.v").write_text(_BENCH, encoding="utf-8")
    (tmp_path / "route.sdf").write_text(_SDF, encoding="utf-8")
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
    "netlist",
    [
        pytest.param(_ALL_SCALAR, id="all-scalar"),
        pytest.param(
            _top(_REWRITE_WIRES, "s0", "{s, s0}", "  drv nb0(.A(s0), .Y(nb[0]));\n"),
            id="bus-driven-by-a-buffer-cell",
        ),
    ],
)
def test_advised_rewrite_delivers_both_delays(tmp_path, netlist):
    sdf, samples = _run(tmp_path, netlist)

    assert sdf["annotated"] is True
    assert samples == _BOTH_DELAYED


@SKIP_NO_ICARUS
def test_moving_only_the_driver_still_fails(tmp_path):
    netlist = _top(_REWRITE_WIRES, "s0", "{s, nb[0]}", "  assign nb[0] = s0;\n")

    with pytest.raises(FunctionalVerificationError, match="did not fully apply"):
        _run(tmp_path, netlist)


@SKIP_NO_ICARUS
def test_assigning_the_bus_back_silently_loses_the_delay(tmp_path):
    """Why the advice forbids the ``assign``: the run passes and reports the
    SDF annotated, yet `k.a[0]` switches undelayed. A known false pass
    (#12254), not wanted behaviour: whatever fixes it updates this test and
    the advice."""
    netlist = _top(_REWRITE_WIRES, "s0", "{s, s0}", "  assign nb[0] = s0;\n")

    sdf, samples = _run(tmp_path, netlist)

    assert sdf["annotated"] is True
    assert samples == _LOW_BIT_UNDELAYED


def test_refusal_explains_the_concatenated_port_rewrite(tmp_path):
    netlist = _top("wire [1:0] nb; wire s;", "nb[0]", "{s, s}", "  vec j(.a(nb[0]));\n")
    (tmp_path / "dut.v").write_text(_CELLS + netlist, encoding="utf-8")
    sdf = tmp_path / "route.sdf"
    sdf.write_text(_SDF.replace("k.a[0]", "j.a"), encoding="utf-8")

    with pytest.raises(FunctionalVerificationError) as excinfo:
        fvib._reject_sdf_internal_bus_delays(
            str(sdf), [str(tmp_path / "dut.v")], "top", None
        )

    message = str(excinfo.value)
    assert "move all operands from that bus" in message
    assert "connect the port to them directly" in message
    assert "Do not also read those wires with an 'assign'" in message
    assert "safe for scalar pins only" in message
