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
_COMMENTED_CELL = (
    '/* (CELLTYPE "old_dut") (INSTANCE old) (DELAY (ABSOLUTE (IOPATH A Y (2)))) */'
)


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
        # A clause Icarus would reject keeps its wrapper, so it still does.
        pytest.param(
            f"{_DUT_HEAD} (DELAY (ABSOLUT {_BUS_ARC})))",
            f"{_DUT_HEAD} (DELAY (ABSOLUT )))",
            id="misspelled-delay-type",
        ),
        pytest.param(
            f"{_DUT_HEAD} (DELAY (ABSOLUTE {_BUS_ARC} JUNK)))",
            f"{_DUT_HEAD} (DELAY (ABSOLUTE  JUNK)))",
            id="stray-token-in-delay-type",
        ),
        pytest.param(
            f"{_DUT_HEAD} (DELAY JUNK (ABSOLUTE {_BUS_ARC})))",
            f"{_DUT_HEAD} (DELAY JUNK ))",
            id="stray-token-before-delay-type",
        ),
        pytest.param(
            f"{_DUT_HEAD} (DELAY (ABSOLUTE {_BUS_ARC}) JUNK))",
            f"{_DUT_HEAD} (DELAY  JUNK))",
            id="stray-token-after-delay-type",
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


def test_split_reads_the_target_past_a_commented_declaration(tmp_path):
    path = tmp_path / "route.sdf"
    path.write_text(
        _sdf(
            f'(CELL {_COMMENTED_CELL} (CELLTYPE "dut") (INSTANCE)\n'
            f"  (DELAY (ABSOLUTE {_BUS_ARC})))"
        ),
        encoding="utf-8",
    )

    split = fv._split_sdf_bus_port_interconnects(str(path), {"in_bus"})

    assert split is not None
    assert '(CELLTYPE "dut")\n    (INSTANCE)\n' in split[1]
    assert "old_dut" not in split[1]


@pytest.mark.parametrize(
    "delay",
    [
        pytest.param(
            "(DELAY // via met1\n (ABSOLUTE /* net */ (IOPATH A Y (1))))",
            id="commented",
        ),
        pytest.param("(DELAY (PATHPULSE A[0] Y (1) (1)))", id="pathpulse"),
    ],
)
def test_drop_pass_still_removes_an_emptied_bare_wrapper(tmp_path, delay):
    """The cleanup is shared with the drop passes, one of which scans the
    unmasked text, and ``PATHPULSE`` names ports ahead of its values."""
    path = tmp_path / "route.sdf"
    path.write_text(_sdf(f"{_DUT_HEAD} {delay})"), encoding="utf-8")

    filtered = fv._drop_sdf_non_interconnect_entries(str(path))

    assert filtered is not None
    assert filtered[0] == _sdf(f"{_DUT_HEAD} )")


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


def _run(tmp_path, capsys, module: str, expected: str, options: dict):
    (tmp_path / "dut.v").write_text(_DUT_V, encoding="utf-8")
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
    captured = capsys.readouterr()
    return exit_code, json.loads(captured.out or captured.err)


_SDF_OPTIONS = {"sdf": {"file": "route.sdf", "corner": "typ"}}
_NEEDS_ICARUS = pytest.mark.skipif(not HAVE_ICARUS, reason="iverilog/vvp not installed")


@SKIP_NO_COCOTB
@_NEEDS_ICARUS
@pytest.mark.parametrize(
    "comment", [pytest.param("", id="plain"), pytest.param(_COMMENTED_CELL, id="old")]
)
def test_real_icarus_annotates_a_lone_bus_port_interconnect(tmp_path, capsys, comment):
    """The one arc is deferred, emptying the first file's only clause. The
    CLI must still pass, with the 1 ns net delay visible on ``o``."""
    (tmp_path / "route.sdf").write_text(
        _sdf(
            f'(CELL {comment} (CELLTYPE "dut") (INSTANCE)\n'
            f"  (DELAY (ABSOLUTE\n    {_BUS_ARC}\n  )))"
        ),
        encoding="utf-8",
    )

    exit_code, plain = _run(tmp_path, capsys, "test_plain", "(1, 1)", {})
    assert (exit_code, plain["status"]) == (0, "pass"), plain
    exit_code, annotated = _run(
        tmp_path, capsys, "test_annotated", "(0, 1)", _SDF_OPTIONS
    )
    assert (exit_code, annotated["status"]) == (0, "pass"), annotated

    assert plain["environment"]["sdf"] is None
    assert annotated["environment"]["sdf"] == _receipt(1, 1)


@SKIP_NO_COCOTB
@_NEEDS_ICARUS
@pytest.mark.parametrize(
    "delay",
    [
        pytest.param(f"(DELAY (ABSOLUT {_BUS_ARC}))", id="misspelled-delay-type"),
        pytest.param(f"(DELAY (ABSOLUTE {_BUS_ARC} JUNK))", id="stray-token"),
    ],
)
def test_real_icarus_still_refuses_a_malformed_clause(tmp_path, capsys, delay):
    """Deferring the clause's only arc must not take the syntax error with it
    and report a full annotation."""
    (tmp_path / "route.sdf").write_text(
        _sdf(f"{_DUT_HEAD}\n  {delay})"), encoding="utf-8"
    )

    exit_code, report = _run(tmp_path, capsys, "test_bad", "(0, 1)", _SDF_OPTIONS)

    assert exit_code == 1, report
    assert "Invalid/malformed delay type" in report["error"]["message"]
