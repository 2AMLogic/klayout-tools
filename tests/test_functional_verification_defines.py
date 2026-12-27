"""``options.defines`` values are raw macro text on the cocotb build (#11146).

cocotb 2.0.x quotes a ``str`` define value as a SystemVerilog string literal
and 2.1.x passes it through, so klt emits the ``-D`` build args itself. Split
from ``tests/test_functional_verification.py`` for the per-file size ratchet.
"""

from __future__ import annotations

import json
import types

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools import functional_verification as fv


def test_defines_reach_the_runner_as_raw_build_args(tmp_path):
    """Valued flags precede the caller's ``build_args`` (so a caller ``-D``
    still wins), valueless ones stay last, and cocotb's own ``defines``
    serialisation is never used."""
    captured: dict = {}

    class _Runner:
        def build(self, **kwargs):
            captured.update(kwargs)

    fv._run_build(
        types.SimpleNamespace(get_runner=lambda engine: _Runner()),
        engine="icarus",
        sources=[],
        hdl_toplevel="top",
        build_dir=str(tmp_path),
        build_args=["-DWIDTH=2", "-g2012"],
        defines={
            "UNIT_DELAY": "#0.05",
            "FUNCTIONAL": None,
            "WIDTH": "1",
            "TAG": '"data.hex"',
        },
        includes=[],
        timescale=("1ns", "1ps"),
        parameters={},
        log_path=str(tmp_path / "build.log"),
    )

    assert captured["defines"] == {}
    assert captured["build_args"] == [
        "-DUNIT_DELAY=#0.05",
        "-DWIDTH=1",
        '-DTAG="data.hex"',
        "-DWIDTH=2",
        "-g2012",
        "-DFUNCTIONAL",
    ]


DUT = """module dut(input a, output y, output [7:0] width, output [31:0] tag);
  assign `UNIT_DELAY y = a;
  assign width = `WIDTH;
  assign tag = `TAG;
endmodule
"""

TESTBENCH = """import cocotb
from cocotb.triggers import Timer


@cocotb.test()
async def defines_reach_the_compiler_as_written(dut):
    dut.a.value = 1
    await Timer(1, unit="ps")
    assert str(dut.y.value) != "1", "no assignment delay"
    await Timer(100, unit="ps")
    assert str(dut.y.value) == "1"
    assert int(dut.width.value) == 2, "build_args -D did not win"
    assert int(dut.tag.value) == int.from_bytes(b"abcd", "big")
"""


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_define_values_are_raw_macro_text_live(tmp_path):
    """A delay, a number and a quoted string each reach Icarus as written, on
    whichever cocotb is installed."""
    (tmp_path / "dut.v").write_text(DUT)
    (tmp_path / "test_dut.py").write_text(TESTBENCH)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "engine": "icarus",
                "hdl_toplevel": "dut",
                "testbench": {"module": "test_dut"},
                "sources": ["dut.v"],
                "options": {
                    "defines": {"UNIT_DELAY": "#0.05", "WIDTH": "1", "TAG": '"abcd"'},
                    "build_args": ["-DWIDTH=2"],
                    "timescale": ["1ns", "1ps"],
                },
            }
        )
    )

    report = fv.run_functional_verification(str(request))

    assert report["status"] == "pass", report["tests"]
    assert [t["status"] for t in report["tests"]] == ["passed"]
