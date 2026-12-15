"""Exercise conditional SDF paths with real Icarus and cocotb."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from klayout_tools.functional_verification_sdf_cond_twin import SDF_WARN_VVP_ARG
from test_functional_verification_sdf_cond_unsupported import (
    _ARC,
    _CELL,
    _CLASS,
    _PADDING_IDS,
    _PADDINGS,
    _REASON,
    _TS,
    _cell,
    _request,
    _sdf,
    _spelled,
)

#: The issue's own reproduction on raw `iverilog`/`vvp`: one `$sdf_annotate`,
#: the same stimulus, `y`'s edges timestamped.
_RAW_TB = """\
module tb;
  reg a = 0, b = 0;
  wire y;
  cellx u(.A(a), .B(b), .Y(y));
  initial begin
    $sdf_annotate("bench.sdf", tb);
    #20 a = 1; #20 a = 0; #20 b = 1; #20 a = 1; #20 $finish;
  end
  always @(y) if ($time > 0) $display("y at %0d", $time);
endmodule
"""

_7 = "(7:7:7) (7:7:7)"
_COND_B_7, _ELSE_7 = f"(COND B (IOPATH A Y {_7}))", f"(CONDELSE (IOPATH A Y {_7}))"
_BARE_5, _BARE_7 = "(IOPATH A Y (5:5:5) (5:5:5))", f"(IOPATH A Y {_7})"


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("entry", "warning"),
    [(_COND_B_7, "COND not supported."), (_ELSE_7, "CONDELSE not supported.")],
)
@pytest.mark.parametrize("padding", _PADDINGS, ids=_PADDING_IDS)
def test_integration_icarus_applies_the_twin_not_the_conditional_entry(
    tmp_path, entry, warning, padding
):
    """The bench's own verdict flips on the twin's 5 ns (`y` at 25/45/60/85 ns):
    at the conditional entry's 7 ns it would read 27/47/60/87, at none
    20/40/60/80. Icarus's own warning is in the transcript, counted once."""
    request = _request(
        tmp_path, _sdf(_cell(_spelled(entry, *padding), _BARE_5)), verilog_tb=True
    )

    report = run_functional_verification(request)

    assert report["status"] == "pass", report["tests"]
    log = Path(report.local_paths["test_log"]).read_text()
    assert log.count(warning) == 1 and "SDF ERROR" not in log
    assert report["environment"]["sdf"]["dropped"][_CLASS] == {
        "count": 1,
        "reason": _REASON,
        "arcs": [_ARC],
    }


@SKIP_NO_ICARUS
@pytest.mark.parametrize("padding", _PADDINGS, ids=_PADDING_IDS)
def test_integration_icarus_twinless_conditional_entry_refuses_before_the_build(
    tmp_path, padding
):
    request = _request(
        tmp_path, _sdf(_cell(_spelled(_COND_B_7, *padding))), verilog_tb=True
    )

    with pytest.raises(FunctionalVerificationError, match="before the build"):
        run_functional_verification(request)

    assert not list(tmp_path.glob(".klt/functional-verification/**/*.vvp"))


@SKIP_NO_ICARUS
@pytest.mark.parametrize("entry", [_COND_B_7, _ELSE_7])
@pytest.mark.parametrize("padding", _PADDINGS, ids=_PADDING_IDS)
def test_integration_raw_icarus_discards_the_conditional_entry_unannotated(
    tmp_path, entry, padding
):
    """Alone on the arc, the entry moves nothing (`y` at 20/40/60/80) and `vvp`
    says so only under `-sdf-warn`; the bare 7 ns entry moves the `a`-driven
    edges to 27 and 87. Whitespace after either opening paren changes none of
    it (issue #9926)."""
    entry = _spelled(entry, *padding)
    (tmp_path / "tb.v").write_text(_TS + _CELL + _RAW_TB)
    subprocess.run(
        ["iverilog", "-g2012", "-gspecify", "-o", "sim.vvp", "tb.v"],
        cwd=tmp_path,
        check=True,
    )

    def run(sdf_entry: str, *flags: str) -> str:
        (tmp_path / "bench.sdf").write_text(_sdf(_cell(sdf_entry)))
        ran = subprocess.run(
            ["vvp", "sim.vvp", *flags], cwd=tmp_path, capture_output=True, text=True
        )
        return ran.stdout + ran.stderr

    def edges(out: str) -> list[int]:
        return [int(t) for t in re.findall(r"y at (\d+)", out)]

    conditional = run(entry)
    assert edges(conditional) == [20, 40, 60, 80] and "not supported" not in conditional
    assert run(entry, SDF_WARN_VVP_ARG).count("not supported.") == 1
    assert edges(run(_BARE_7)) == [27, 47, 60, 87]


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_integration_cocotb_plusargs_carry_sdf_warn_to_vvp(tmp_path):
    """The cocotb entry point: cocotb's Icarus runner places `plusargs` after
    the compiled design, where `$sdf_annotate` reads `-sdf-warn`."""
    request = _request(tmp_path, _sdf(_cell(_COND_B_7, _BARE_5)))
    (tmp_path / "test_top.py").write_text(
        "import cocotb\nfrom cocotb.triggers import Timer\n\n\n"
        "@cocotb.test()\nasync def test_twin_applies(dut):\n"
        "    dut.a.value = 0\n    dut.b.value = 0\n"
        "    await Timer(10, unit='ns')\n    dut.a.value = 1\n"
        "    await Timer(6, unit='ns')\n"
        "    assert dut.y.value == 1, f'y={dut.y.value} 6 ns after a rose'\n"
    )

    report = run_functional_verification(request)

    assert report["status"] == "pass", report["tests"]
    log = Path(report.local_paths["test_log"]).read_text()
    assert log.count("COND not supported.") == 1
    assert report["environment"]["sdf"]["dropped"][_CLASS]["count"] == 1
