"""Issue #12016: deferring the bus-port ``INTERCONNECT`` entries (#1619) must
not leave an emptied clause behind -- Icarus rejects ``(DELAY (ABSOLUTE))``
as ``Invalid/malformed delay type``, so a valid SDF was refused.

The split tests need no tools; the integration test needs cocotb and Icarus.
"""

from __future__ import annotations

import json

import pytest

from helpers.sdf_receipts import annotated_1ns as _receipt
from helpers.tool_probes import HAVE_ICARUS, SKIP_NO_COCOTB
from klayout_tools import functional_verification as fv
from klayout_tools.cli import main

_BUS_ARC = "(INTERCONNECT in_bus[0] u.A (1:1:1) (1:1:1))"
_SCALAR_ARC = "(INTERCONNECT u.Y o (0:0:0) (0:0:0))"
_OTHER_ARC = "(INTERCONNECT u.Y v.A (2:2:2) (2:2:2))"
_DUT_HEAD = '(CELL (CELLTYPE "dut") (INSTANCE)'


def _sdf(body: str) -> str:
    return (
        "(DELAYFILE\n"
        '  (SDFVERSION "3.0")\n'
        '  (DESIGN "dut")\n'
        "  (DIVIDER .)\n"
        "  (TIMESCALE 1ns)\n"
        f"{body}\n"
        ")\n"
    )


_BUF_CELL = (
    '(CELL (CELLTYPE "klt_buf") (INSTANCE u)\n'
    "  (DELAY (ABSOLUTE (IOPATH A Y (3:3:3) (3:3:3)))))"
)


@pytest.mark.parametrize(
    "body,safe_body",
    [
        pytest.param(
            f"{_DUT_HEAD} (DELAY (ABSOLUTE {_BUS_ARC})))",
            f"{_DUT_HEAD} )",
            id="only-arc",
        ),
        pytest.param(
            f"{_DUT_HEAD} (DELAY (ABSOLUTE {_BUS_ARC}) (INCREMENT {_OTHER_ARC}))\n"
            "  (TIMINGCHECK))",
            f"{_DUT_HEAD} (DELAY  (INCREMENT {_OTHER_ARC}))\n  (TIMINGCHECK))",
            id="one-of-two-clauses",
        ),
        pytest.param(
            f"{_DUT_HEAD} (DELAY (ABSOLUTE {_BUS_ARC})))\n{_BUF_CELL}",
            f"{_DUT_HEAD} )\n{_BUF_CELL}",
            id="other-cell-kept",
        ),
        pytest.param(
            f"{_DUT_HEAD} (DELAY (ABSOLUTE\n  // via (met1)\n  {_BUS_ARC}\n)))",
            f"{_DUT_HEAD} )",
            id="comment-with-parentheses",
        ),
        pytest.param(
            f"{_DUT_HEAD} (DELAY (ABSOLUTE {_OTHER_ARC} {_BUS_ARC} {_SCALAR_ARC})))",
            f"{_DUT_HEAD} (DELAY (ABSOLUTE {_OTHER_ARC}  {_SCALAR_ARC})))",
            id="mixed-clause",
        ),
    ],
)
def test_split_removes_only_what_the_deferral_empties(tmp_path, body, safe_body):
    path = tmp_path / "route.sdf"
    path.write_text(_sdf(body), encoding="utf-8")

    split = fv._split_sdf_bus_port_interconnects(str(path), {"in_bus"})

    assert split is not None
    safe_text, deferred_text = split
    assert safe_text == _sdf(safe_body)
    assert deferred_text.count("INTERCONNECT") == 1
    assert _BUS_ARC in deferred_text


_DUT_V = """\
`timescale 1ns/1ps
module klt_buf(input wire A, output wire Y);
  assign Y = A;
  specify
    (A => Y) = (0, 0);
  endspecify
endmodule
module dut (in_bus, o);
  input [1:0] in_bus;
  output o;
  klt_buf u (.A(in_bus[0]), .Y(o));
endmodule
"""

_TESTBENCH_PY = """\
import cocotb
from cocotb.triggers import Timer


@cocotb.test()
async def test_samples(dut):
    dut.in_bus.value = 0
    await Timer(10, unit="ns")
    dut.in_bus.value = 1
    await Timer(500, unit="ps")
    early = int(dut.o.value)
    await Timer(1, unit="ns")
    late = int(dut.o.value)
    assert (early, late) == @EXPECTED@, f"samples={early},{late}"
"""


@SKIP_NO_COCOTB
@pytest.mark.skipif(not HAVE_ICARUS, reason="iverilog/vvp not installed")
def test_real_icarus_annotates_a_lone_bus_port_interconnect(tmp_path, capsys):
    """The one arc is deferred, emptying the first file's only clause. The
    CLI must still pass, with the 1 ns net delay visible on ``o``."""
    (tmp_path / "dut.v").write_text(_DUT_V, encoding="utf-8")
    (tmp_path / "route.sdf").write_text(
        _sdf(f"{_DUT_HEAD}\n  (DELAY (ABSOLUTE\n    {_BUS_ARC}\n  )))"),
        encoding="utf-8",
    )

    def run(module: str, expected: str, options: dict) -> dict:
        (tmp_path / f"{module}.py").write_text(
            _TESTBENCH_PY.replace("@EXPECTED@", expected), encoding="utf-8"
        )
        request = tmp_path / f"{module}.json"
        request.write_text(
            json.dumps(
                {
                    "sources": ["dut.v"],
                    "hdl_toplevel": "dut",
                    "testbench": {"module": module},
                    "options": {"timescale": ["1ns", "1ps"], **options},
                }
            ),
            encoding="utf-8",
        )
        exit_code = main(["functional-verification", str(request), "--format", "json"])
        report = json.loads(capsys.readouterr().out)
        assert exit_code == 0, report
        assert report["status"] == "pass"
        return report

    plain = run("test_plain", "(1, 1)", {})
    annotated = run(
        "test_annotated", "(0, 1)", {"sdf": {"file": "route.sdf", "corner": "typ"}}
    )

    assert plain["environment"]["sdf"] is None
    assert annotated["environment"]["sdf"] == _receipt(1, 1)
