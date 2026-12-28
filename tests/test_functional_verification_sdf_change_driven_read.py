"""Issue #11484, measured: a change-driven bench reads a vector output
mid-transition under ``options.sdf``.

The report: ``await ValueChange(dut.<vector output>)`` then ``await
ReadOnly()`` reads all zeros for 100-200 ps before the real value appears,
blamed on the pass-through wrapper's port lagging the DUT. Measured live
(real cocotb 2.1 + Icarus 13.0 through ``klt``'s own pipeline), the
wrapper is not involved: ``dut.<port>`` (the wrapper's port) and
``dut.klt_sdf_dut.<port>`` (the DUT's own port) change in the same
instant, after the port's ``INTERCONNECT``. What *is* observed:

* a single-bit change reads its settled value at the ``ReadOnly`` right
  after its own ``ValueChange`` -- trigger and value agree;
* a transition that moves more than one bit whose paths differ (per-bit
  ``IOPATH`` rise/fall plus per-bit output ``INTERCONNECT``) settles bit
  by bit. The vector's ``ValueChange`` fires when the *first* bit settles,
  and the ``ReadOnly`` read there is the vector mid-transition -- a value
  the port never held as a steady state. When a fast bit falls before a
  slow bit rises, that read is exactly ``00000000``;
* the net that changes earlier than the port is the driving cell's output
  pin (``dut.klt_sdf_dut.<inst>.<pin>``), the source side of the split
  ``$sdf_annotate`` makes -- a trigger bound there fires before the port
  settles;
* a bench that waits for the vector to stay unchanged for longer than the
  fastest-to-slowest spread reads the settled value (the documented wait).

The fixture is two flops driving ``uio_out[0]`` and ``uio_out[3]`` directly
(the P&R ``write_verilog`` shape, ``.Q(uio_out[k])``), output
``INTERCONNECT`` 50 ps and 250 ps, so ``uio_out[3]`` trails ``uio_out[0]``
by 161 ps (rise 290 + 250 vs fall 329 + 50). Every shape the curation and
this build tried that did *not* reproduce it is listed on the issue.
Skipped, not failed, on machines without the tools.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools.functional_verification import run_functional_verification

_CELLS_V = """\
module klt_dff (input CLK, input D, output reg Q);
  specify (posedge CLK => (Q +: D)) = (0.290, 0.329); endspecify
  always @(posedge CLK) Q <= D;
endmodule
module klt_buf (input A, output Y);
  specify (A => Y) = (0.100, 0.100); endspecify
  assign Y = A;
endmodule
"""

_DUT_V = """\
module dut (clk, uio_in, uio_out);
  input clk;
  input [7:0] uio_in;
  output [7:0] uio_out;
  wire clk_int;
  klt_buf clkbuf_0_clk (.A(clk), .Y(clk_int));
  klt_dff flop_0 (.CLK(clk_int), .D(uio_in[0]), .Q(uio_out[0]));
  klt_dff flop_3 (.CLK(clk_int), .D(uio_in[3]), .Q(uio_out[3]));
  assign uio_out[1] = 1'b0;
  assign uio_out[2] = 1'b0;
  assign uio_out[4] = 1'b0;
  assign uio_out[5] = 1'b0;
  assign uio_out[6] = 1'b0;
  assign uio_out[7] = 1'b0;
endmodule
"""

_SDF_TEXT = """\
(DELAYFILE (SDFVERSION "3.0") (DESIGN "dut") (DIVIDER .) (TIMESCALE 1ns)
  (CELL (CELLTYPE "dut") (INSTANCE)
   (DELAY (ABSOLUTE
    (INTERCONNECT clk clkbuf_0_clk.A (0.100:0.100:0.100))
    (INTERCONNECT clkbuf_0_clk.Y flop_0.CLK (0.000:0.000:0.000))
    (INTERCONNECT clkbuf_0_clk.Y flop_3.CLK (0.000:0.000:0.000))
    (INTERCONNECT flop_0.Q uio_out[0] (0.050:0.050:0.050) (0.050:0.050:0.050))
    (INTERCONNECT flop_3.Q uio_out[3] (0.250:0.250:0.250) (0.250:0.250:0.250))
   )))
  (CELL (CELLTYPE "klt_buf") (INSTANCE clkbuf_0_clk)
   (DELAY (ABSOLUTE (IOPATH A Y (0.100:0.100:0.100) (0.100:0.100:0.100)))))
  (CELL (CELLTYPE "klt_dff") (INSTANCE flop_0)
   (DELAY (ABSOLUTE (IOPATH CLK Q (0.290:0.290:0.290) (0.329:0.329:0.329)))))
  (CELL (CELLTYPE "klt_dff") (INSTANCE flop_3)
   (DELAY (ABSOLUTE (IOPATH CLK Q (0.290:0.290:0.290) (0.329:0.329:0.329)))))
)
"""

#: The documented wait: longer than the fixture's fastest-to-slowest spread.
_QUIET_PS = 400

_TESTBENCH_PY = """\
import json
from pathlib import Path

import cocotb
from cocotb.triggers import First, ReadOnly, Timer, ValueChange
from cocotb.utils import get_sim_time


def _ps():
    return int(get_sim_time(unit="ps"))


async def _clock(dut):
    dut.clk.value = 1
    await Timer(5, unit="ns")
    dut.clk.value = 0
    await Timer(5, unit="ns")


async def _read_at_next_change(handle):
    await ValueChange(handle)
    when = _ps()
    await ReadOnly()
    return [when, str(handle.value)]


async def _settled(handle, quiet_ps):
    while True:
        await ValueChange(handle)
        while True:
            quiet = Timer(quiet_ps, unit="ps")
            if await First(quiet, ValueChange(handle)) is quiet:
                return [_ps(), str(handle.value)]


@cocotb.test()
async def record_change_driven_reads(dut):
    out = {}
    dut.clk.value = 0
    dut.uio_in.value = 0x00
    await _clock(dut)
    out["rest"] = str(dut.uio_out.value)

    dut.uio_in.value = 0x08
    await Timer(1, unit="ns")
    dut.clk.value = 1
    out["single_rise"] = await _read_at_next_change(dut.uio_out)
    await Timer(1, unit="ns")
    dut.clk.value = 0
    await Timer(10, unit="ns")
    out["single_rise_settled"] = str(dut.uio_out.value)

    dut.uio_in.value = 0x01
    await _clock(dut)
    out["before_multi"] = str(dut.uio_out.value)
    dut.uio_in.value = 0x08
    await Timer(1, unit="ns")
    dut.clk.value = 1
    out["multi_first"] = await _read_at_next_change(dut.uio_out)
    out["multi_second"] = await _read_at_next_change(dut.uio_out)
    out["multi_settled"] = str(dut.uio_out.value)
    await Timer(1, unit="ns")
    dut.clk.value = 0
    await Timer(10, unit="ns")

    dut.uio_in.value = 0x01
    await _clock(dut)
    out["before_timed"] = str(dut.uio_out.value)
    dut.uio_in.value = 0x08
    await Timer(1, unit="ns")
    dut_port = dut.klt_sdf_dut.uio_out
    pin = dut.klt_sdf_dut.flop_3.Q
    times = {}

    async def _first_change(handle, key):
        await ValueChange(handle)
        await ReadOnly()
        times[key] = _ps()
        times[key + "_value"] = str(handle.value)
        times[key + "_port_value"] = str(dut.uio_out.value)

    watchers = [
        cocotb.start_soon(_first_change(dut.uio_out, "wrapper_port")),
        cocotb.start_soon(_first_change(dut_port, "dut_port")),
        cocotb.start_soon(_first_change(pin, "driving_pin")),
    ]
    dut.clk.value = 1
    for watcher in watchers:
        await watcher
    out["times"] = times
    await Timer(1, unit="ns")
    dut.clk.value = 0
    await Timer(10, unit="ns")

    dut.uio_in.value = 0x01
    await _clock(dut)
    out["before_debounced"] = str(dut.uio_out.value)
    dut.uio_in.value = 0x08
    await Timer(1, unit="ns")
    debounced = cocotb.start_soon(_settled(dut.uio_out, QUIET_PS))
    dut.clk.value = 1
    out["debounced"] = await debounced
    await Timer(1, unit="ns")
    dut.clk.value = 0
    await Timer(5, unit="ns")
    out["debounced_settled"] = str(dut.uio_out.value)

    Path(__file__).with_name("observations.json").write_text(json.dumps(out))
"""
_TESTBENCH_PY = _TESTBENCH_PY.replace("QUIET_PS", str(_QUIET_PS))


def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


@pytest.fixture(scope="module")
def _measured(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict, dict]:
    """One real pipeline run: ``(report, observations)``."""
    tmp_path = tmp_path_factory.mktemp("sdf_change_driven_read")
    _write(tmp_path / "cells.v", _CELLS_V)
    _write(tmp_path / "dut.v", _DUT_V)
    _write(tmp_path / "test_dut.py", _TESTBENCH_PY)
    _write(tmp_path / "route.sdf", _SDF_TEXT)
    request = {
        "engine": "icarus",
        "sources": ["cells.v", "dut.v"],
        "hdl_toplevel": "dut",
        "testbench": {"module": "test_dut"},
        "options": {"sdf": {"file": "route.sdf", "corner": "typ"}},
    }
    request_path = _write(tmp_path / "request.json", json.dumps(request))
    report = run_functional_verification(request_path)
    observations = json.loads(
        (tmp_path / "observations.json").read_text(encoding="utf-8")
    )
    return report, observations


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_integration_real_icarus_sdf_vector_change_driven_read_is_mid_transition(
    _measured,
):
    """The load-bearing pin for issue #11484: with the SDF fully applied,
    a single-bit change reads settled at its own change, a multi-bit change
    with unequal paths reads ``00000000`` mid-transition (all zeros, the
    report's symptom) one change before the settled value, and the
    documented quiet-window wait reads settled."""
    report, obs = _measured
    assert report["status"] == "pass", report
    sdf = report["environment"]["sdf"]
    assert sdf["annotated"] is True
    assert sdf["partial"] is False
    assert sdf["dropped"] == {}

    assert obs["rest"] == "00000000"
    assert obs["single_rise"][1] == "00001000"
    assert obs["single_rise_settled"] == "00001000"

    assert obs["before_multi"] == "00000001"
    assert obs["multi_first"][1] == "00000000"
    assert obs["multi_second"][1] == "00001000"
    assert obs["multi_settled"] == "00001000"
    spread = obs["multi_second"][0] - obs["multi_first"][0]
    assert 0 < spread < _QUIET_PS

    assert obs["before_debounced"] == "00000001"
    assert obs["debounced"][1] == "00001000"
    assert obs["debounced"][0] - obs["multi_first"][0] > spread
    assert obs["debounced_settled"] == "00001000"


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_integration_real_icarus_sdf_wrapper_port_does_not_lag_the_dut_port(
    _measured,
):
    """The report's hypothesis, refuted: the wrapper's port and the DUT's
    own port change in the same instant, after the ``INTERCONNECT``; only
    the driving cell's output pin changes earlier (the source side of the
    split), and reading the port there returns the previous value."""
    _, obs = _measured
    times = obs["times"]
    assert obs["before_timed"] == "00000001"
    assert times["wrapper_port"] == times["dut_port"]
    assert times["wrapper_port_value"] == times["dut_port_value"] == "00000000"
    assert times["driving_pin"] < times["wrapper_port"]
    assert times["driving_pin_value"] == "1"
    assert times["driving_pin_port_value"] == "00000001"
