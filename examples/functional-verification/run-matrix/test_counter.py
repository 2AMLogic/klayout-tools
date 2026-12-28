"""cocotb testbench for `counter.v` -- the `testbench.runs` worked example
(issue #11696).

Two `@cocotb.test()` functions, both deterministic once the reset has been
applied, so the same build can be re-launched under different runtime seeds
(`+verilator+rand+reset+2` with `+verilator+seed+<n>`) and every run must
still pass: the randomised power-up value must not survive the reset.

This file is *input* to `klt functional-verification` (the module named by
`request.testbench.module`), not a pytest module -- pytest never collects it.
"""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge


async def reset(dut):
    dut.rst_n.value = 0
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await ClockCycles(dut.clk, 3)
    dut.rst_n.value = 1


async def count_after(dut, cycles):
    """The count `cycles` rising edges after the reset, read on the falling
    edge that follows so the register's update has settled."""
    await ClockCycles(dut.clk, cycles)
    await FallingEdge(dut.clk)
    return int(dut.count.value)


@cocotb.test()
async def test_counts_from_zero_after_reset(dut):
    await reset(dut)
    for expected in range(1, 4):
        got = await count_after(dut, 1)
        assert got == expected, f"count = {got}, want {expected}"


@cocotb.test()
async def test_wraps_at_255(dut):
    await reset(dut)
    got = await count_after(dut, 255)
    assert got == 255, f"count = {got}, want 255 before the wrap"
    got = await count_after(dut, 1)
    assert got == 0, f"count = {got}, want 0 after the wrap"
