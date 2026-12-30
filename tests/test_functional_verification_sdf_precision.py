"""The precision Icarus uses for retained SDF INTERCONNECT delays (#12113)."""

import json
import re
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools.cli import main
from klayout_tools.functional_verification_base import FunctionalVerificationError
from klayout_tools.functional_verification_sdf_units import _check_sdf_time_units
from test_functional_verification_verilog_top import _stage_sdf_units

_TOP = """\
`timescale 1ns/1fs
module top (a, y);
  input a;
  output y;
  wire w;
  id driver (.A(a), .Y(w));
  id sink (.A(w), .Y(y));
endmodule
"""
_CELL = """\
`timescale 1ns/10ps
module id (A, Y);
  input A;
  output Y;
  buf (Y, A);
  specify (A => Y) = 0; endspecify
endmodule
"""
_SDF = """\
(DELAYFILE (SDFVERSION "3.0") (DESIGN "top") (DIVIDER .) (TIMESCALE 1ns)
 (CELL (CELLTYPE "top") (INSTANCE)
  (DELAY (ABSOLUTE
   (INTERCONNECT driver.Y sink.A ({rise}) (0.002412))
  )))
)
"""
_BENCH = """\
import cocotb
from cocotb.triggers import RisingEdge, Timer, with_timeout
from cocotb.utils import get_sim_time

@cocotb.test()
async def rising_delay(dut):
    dut.a.value = 0
    await Timer(1, unit="ns")
    start = get_sim_time(unit="fs")
    dut.a.value = 1
    await with_timeout(RisingEdge(dut.y), 1, "ns")
    elapsed = get_sim_time(unit="fs") - start
    assert elapsed == {expected}
"""


def _request(tmp_path, sources, rise, expected):
    (tmp_path / "top.v").write_text(_TOP)
    (tmp_path / "cell.v").write_text(_CELL)
    (tmp_path / "delays.sdf").write_text(_SDF.format(rise=rise))
    (tmp_path / "test_edges.py").write_text(_BENCH.format(expected=expected))
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "sources": sources,
                "hdl_toplevel": "top",
                "testbench": {"module": "test_edges", "search_path": "."},
                "options": {
                    "timescale": ["1ns", "1fs"],
                    "sdf": {"file": "delays.sdf", "corner": "max"},
                },
            }
        )
    )
    return request


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("sources", "rise", "expected"),
    [
        (["top.v", "cell.v"], "0.002417", 2417),
        (["cell.v", "top.v"], "0.002417", 2417),
        (["cell.v", "top.v"], "0:0.0000004:0", 0),
        (["cell.v", "top.v"], "0.0000005", 1),
        (["cell.v", "top.v"], "0.00000049999999999999999", 1),
    ],
)
def test_cocotb_measures_selected_interconnect(
    tmp_path, capsys, sources, rise, expected
):
    request = _request(tmp_path, sources, rise, expected)
    code = main(["functional-verification", str(request), "--format", "json"])
    output = capsys.readouterr()
    assert code == 0, output
    annotation = json.loads(output.out)["environment"]["sdf"]
    assert annotation["annotated"] is True
    assert annotation["timescale"] == annotation["time_unit"] == "1ns"
    vvp = (
        tmp_path / ".klt/functional-verification/sim_build_icarus/sim.vvp"
    ).read_text()
    assert re.search(r'\.scope module, "driver" "id"[^\n]*\n \.timescale -9 -11;', vvp)


def test_selected_delay_rounded_to_zero_is_refused(tmp_path, capsys):
    request = _request(tmp_path, ["cell.v", "top.v"], "0:0:0.0000004", 0)
    code = main(["functional-verification", str(request), "--format", "json"])
    output = capsys.readouterr()
    assert code == 1, output
    assert "INTERCONNECT driver.Y sink.A" in output.err
    assert "1fs" in output.err
    assert "rounds to zero" in output.err
    assert not (tmp_path / ".klt/functional-verification/sim_build_icarus").exists()


def test_annotation_directive_requires_time_literals(tmp_path, capsys):
    request = _request(tmp_path, ["top.v", "cell.v"], "1", 0)
    spec = json.loads(request.read_text())
    spec["options"]["timescale"][1] = "1fs\n`resetall"
    request.write_text(json.dumps(spec))
    assert main(["functional-verification", str(request), "--format", "json"]) == 1
    assert (
        "options.timescale must contain Verilog time literals"
        in capsys.readouterr().err
    )


@pytest.mark.parametrize(
    "declaration", ["timeunit 1ns/1ps;", "timeprecision 1ps; timeunit 1ns;"]
)
def test_precision_check_reads_only_final_annotation_files(tmp_path, declaration):
    source = tmp_path / "source.v"
    source.write_text(
        f"{declaration}\n`timescale 1ns/10ps\nmodule top; endmodule\n"
        "`resetall\nmodule klt_sdf_annotate; endmodule\n"
    )
    # Missing min member and an ignored grouped pulse limit. The second
    # propagation operand is the only sub-tick value selected at min.
    safe = _SDF.format(rise=":0.0004:0.0004").replace(
        "(0.002412)", "((0.002412) (1e-8))"
    )
    deferred = safe.replace("0.002412", "+ 4e-4")
    original = tmp_path / "original.sdf"
    original.write_text(deferred)
    kept = tmp_path / "safe.sdf"
    kept.write_text(safe)
    later = tmp_path / "deferred.sdf"
    later.write_text(deferred)
    sdf = {"file": str(original), "corner": "min"}
    args = ([str(source)], "top", None, [], {}, [], None)

    _check_sdf_time_units(sdf, [str(kept)], *args)
    assert sdf["time_unit"] == "1ns"
    with pytest.raises(
        FunctionalVerificationError, match=r"driver.Y sink.A.*min corner.*precision 1ps"
    ):
        _check_sdf_time_units(sdf, [str(kept), str(later)], *args)


@SKIP_NO_ICARUS
@pytest.mark.parametrize(("typ", "code"), [("0.004", 1), ("0.010", 0)])
def test_verilog_bench_uses_annotation_precision_after_normalization(
    tmp_path, capsys, typ, code
):
    # The bench leaves a 10ps directive active. The global clock is finer
    # (1fs) and the tiny IOPATH on the leaf is removed by entries=interconnect.
    sdf = f"""\
(DELAYFILE (SDFVERSION "3.0") (DIVIDER .) (TIMESCALE 1ns)
 (CELL (CELLTYPE "and2") (INSTANCE)
  (DELAY (ABSOLUTE (INTERCONNECT b u1.B (0:{typ}:0.000001)))))
 (CELL (CELLTYPE "and_cell") (INSTANCE u1)
  (DELAY (ABSOLUTE (IOPATH B Y (0.0000004))))))
"""
    request = Path(_stage_sdf_units(tmp_path, leaf_timescale="1ns/1fs", sdf_text=sdf))
    options = json.loads(request.read_text())
    options["options"]["sdf"]["entries"] = "interconnect"
    request.write_text(json.dumps(options))
    tb = tmp_path / "tb_and2.v"
    tb.write_text(
        tb.read_text()
        .replace("1ns/1ps", "1ns/10ps")
        .replace(
            "  task check",
            '  always @(posedge y) if ($simtime() != 10010000) $fatal(1, "late");\n'
            "  task check",
        )
    )
    result = main(["functional-verification", str(request), "--format", "json"])
    output = capsys.readouterr()
    assert result == code, output
    if code == 1:
        assert "INTERCONNECT b u1.B" in output.err and "10ps" in output.err
    else:
        annotation = json.loads(output.out)["environment"]["sdf"]
        assert annotation["annotated"] is True
        assert annotation["dropped"]["iopath_interconnect_only"]["count"] == 1
