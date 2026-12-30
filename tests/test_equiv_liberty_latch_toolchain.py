"""Liberty latches with ``clear``, ``preset`` and ``clear_preset_var*`` against
the real toolchain (issue #12155).

Yosys ignores ``clear_preset_var*`` on a ``latch`` group and lets ``preset``
win, so ``klt equiv`` reported a matching clear-priority pair as a confirmed
counterexample. These tests simulate the model the proof consumes and run
``klt equiv`` against independent RTL. They skip when ``yosys`` /
``iverilog`` are not available.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from klayout_tools.cli import main
from klayout_tools.equiv import EquivError
from klayout_tools.equiv_yosys import _side_read_lines
from test_equiv_liberty_ff_toolchain import _POLARITIES, _run, _side, _write

pytestmark = [
    pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys is not installed"),
    pytest.mark.skipif(
        shutil.which("iverilog") is None or shutil.which("vvp") is None,
        reason="iverilog is not installed",
    ),
]

_MODES = ("liberty", "liberty_fallback")
_LEVELS = [("L", "L"), ("L", "H"), ("H", "L"), ("H", "H")]


def _library(clear: str, preset: str, var1: str, var2: str) -> str:
    return f"""\
library (t) {{
  cell (LATSR) {{
    latch (IQ, IQN) {{
      enable : "E";
      data_in : "D";
      clear : "{clear}";
      preset : "{preset}";
      clear_preset_var1 : {var1};
      clear_preset_var2 : {var2};
    }}
    pin (E) {{ direction : input; }}
    pin (D) {{ direction : input; }}
    pin (RN) {{ direction : input; }}
    pin (SN) {{ direction : input; }}
    pin (Q) {{ direction : output; function : "IQ"; }}
    pin (QN) {{ direction : output; function : "IQN"; }}
  }}
}}
"""


_WRAPPER = """\
module top(input e, d, rn, sn, output q, qn);
  LATSR dut(.E(e), .D(d), .RN(rn), .SN(sn), .Q(q), .QN(qn));
endmodule
"""
_WRAPPER_INVERTED = _WRAPPER.replace(".D(d)", ".D(~d)")


def _reference(var1: str, var2: str) -> str:
    """Independent RTL for the active-low cell. Complementary levels are one
    latch and its inverse; equal ones are two latches."""
    high1, high2 = int(var1 == "H"), int(var2 == "H")
    q = f"""\
  always @*
    if (!rn && !sn) q = 1'b{high1};
    else if (!rn) q = 1'b0;
    else if (!sn) q = 1'b1;
    else if (e) q = d;
"""
    if var1 != var2:
        return f"""\
module top(input e, d, rn, sn, output reg q, output qn);
{q}  assign qn = ~q;
endmodule
"""
    return f"""\
module top(input e, d, rn, sn, output reg q, output reg qn);
{q}  always @*
    if (!rn && !sn) qn = 1'b{high2};
    else if (!rn) qn = 1'b1;
    else if (!sn) qn = 1'b0;
    else if (e) qn = ~d;
endmodule
"""


# --------------------------------------------------------------------------- #
# The imported model itself
# --------------------------------------------------------------------------- #


def _testbench(clear_on: int, preset_on: int) -> str:
    """Drive data, hold and every control state; print ``q qn`` after each.

    ``d`` is set to the held value before a lone control releases: the exported
    latch cannot order its data and enable changing in one time step, so it may
    capture ``d`` at the release itself.
    """
    clear_off, preset_off = 1 - clear_on, 1 - preset_on
    steps = [
        # enabled transfer, disabled hold
        "e=1; d=1;",
        "d=0;",
        "e=0; #1 d=1;",
        "e=1;",
        "e=0; #1 d=0;",
        # clear alone, then held after release
        f"rn={clear_on};",
        f"d=0; #1 rn={clear_off};",
        # preset alone, then held after release
        f"sn={preset_on};",
        f"d=1; #1 sn={preset_off};",
        # both: the declared value, whatever enable and data do
        f"rn={clear_on}; sn={preset_on};",
        "e=1;",
        "d=0;",
        "e=0;",
        # release each while the other holds, then the last one
        f"sn={preset_off};",
        f"sn={preset_on};",
        f"rn={clear_off};",
        f"d=1; #1 sn={preset_off};",
    ]
    body = "\n".join(f'    {step} #1 $display("%b %b", q, qn);' for step in steps)
    return f"""\
module tb;
  reg e = 0, d = 0, rn = {clear_off}, sn = {preset_off};
  wire q, qn;
  LATSR dut(.E(e), .D(d), .RN(rn), .SN(sn), .Q(q), .QN(qn));
  initial begin
{body}
  end
endmodule
"""


def _expected(var1: str, var2: str) -> list[str]:
    both = f"{int(var1 == 'H')} {int(var2 == 'H')}"
    data = ["1 0", "0 1", "0 1", "1 0", "1 0"]
    alone = ["0 1", "0 1", "1 0", "1 0"]
    together = [both, both, both, both]
    releases = ["0 1", both, "1 0", "1 0"]
    return data + alone + together + releases


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("var1,var2", _LEVELS)
@pytest.mark.parametrize("polarity", sorted(_POLARITIES))
def test_the_imported_model_follows_the_liberty_controls(
    tmp_path, polarity, var1, var2, mode
):
    clear, clear_on, preset, preset_on = _POLARITIES[polarity]
    _write(
        tmp_path,
        c_dot_lib=_library(clear, preset, var1, var2),
        tb_dot_v=_testbench(clear_on, preset_on),
        top_dot_v=_WRAPPER,
    )
    side = {
        "sources": [str(tmp_path / "top.v")],
        "top": "top",
        mode: str(tmp_path / "c.lib"),
    }
    script = _side_read_lines(side) + [f"write_verilog -noattr {tmp_path / 'm.v'}"]
    _write(tmp_path, m_dot_ys="\n".join(script) + "\n")
    subprocess.run(["yosys", "-q", "-s", str(tmp_path / "m.ys")], check=True)

    # `m.v` holds the imported LATSR and the wrapper, which `tb` leaves unused.
    subprocess.run(
        ["iverilog", "-s", "tb", "-o", "tb.vvp", "tb.v", "m.v"],
        cwd=tmp_path,
        check=True,
    )
    output = subprocess.run(
        ["vvp", "tb.vvp"], cwd=tmp_path, check=True, capture_output=True, text=True
    ).stdout

    assert output.split("\n")[:-1] == _expected(var1, var2)


# --------------------------------------------------------------------------- #
# Through `klt equiv`
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("var1,var2", _LEVELS)
def test_the_matching_pair_is_equivalent(tmp_path, var1, var2, mode):
    _write(
        tmp_path,
        c_dot_lib=_library("!RN", "!SN", var1, var2),
        gold_dot_v=_reference(var1, var2),
        gate_dot_v=_WRAPPER,
    )

    report = _run(tmp_path, _side("gold.v"), _side("gate.v", **{mode: "c.lib"}))

    assert report["status"] == "equivalent", report["diagnostics"]


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("gold", ["rtl", "cell"])
def test_inverted_data_diverges_with_the_latch_enabled_and_released(
    tmp_path, capsys, gold, mode
):
    _write(
        tmp_path,
        c_dot_lib=_library("!RN", "!SN", "L", "H"),
        gold_dot_v=_reference("L", "H") if gold == "rtl" else _WRAPPER,
        gate_dot_v=_WRAPPER_INVERTED,
    )
    gold_side = _side("gold.v", **({} if gold == "rtl" else {mode: "c.lib"}))
    _run(tmp_path, gold_side, _side("gate.v", **{mode: "c.lib"}))

    exit_code = main(["equiv", str(tmp_path / "req.json"), "--format", "json"])

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 3, report["diagnostics"]
    example = report["counterexample"]
    assert example["confirmed_by_simulation"] is True
    # Data reaches the output only while enabled with both controls released.
    first = next(
        cycle
        for cycle in example["cycles"]
        if cycle["time"] == example["first_diverging_cycle"]
    )
    assert [first["inputs"][name]["value"] for name in ("e", "rn", "sn")] == [1, 1, 1]


def test_a_verilog_definition_still_beats_the_rewritten_fallback_cell(tmp_path):
    _write(
        tmp_path,
        c_dot_lib=_library("!RN", "!SN", "L", "L"),
        # A definition unlike the Liberty cell, so the verdict tells them apart.
        model_dot_v="""\
module LATSR(input E, D, RN, SN, output reg Q, output QN);
  always @* if (E) Q = ~D;
  assign QN = ~Q;
endmodule
""",
        gold_dot_v="""\
module top(input e, d, rn, sn, output reg q, output qn);
  always @* if (e) q = ~d;
  assign qn = ~q;
endmodule
""",
        gate_dot_v=_WRAPPER,
    )
    gate = {
        "sources": ["gate.v", "model.v"],
        "top": "top",
        "liberty_fallback": "c.lib",
    }

    report = _run(tmp_path, _side("gold.v"), gate)

    assert report["status"] == "equivalent", report["diagnostics"]


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("value", ["X", "N", "T"])
def test_a_used_latch_with_an_unmodelled_value_is_refused(tmp_path, value, mode):
    _write(
        tmp_path,
        c_dot_lib=_library("!RN", "!SN", value, value),
        gold_dot_v=_reference("L", "H"),
        gate_dot_v=_WRAPPER,
    )

    with pytest.raises(EquivError) as error:
        _run(tmp_path, _side("gold.v"), _side("gate.v", **{mode: "c.lib"}))

    message = str(error.value)
    assert (
        f"klt_unsupported_liberty_latch:cell=LATSR:clear_preset_var={value}" in message
    )
    assert "c.lib" in message


@pytest.mark.parametrize("mode", _MODES)
def test_an_unused_unmodelled_latch_does_not_block_a_comparison(tmp_path, mode):
    _write(
        tmp_path,
        c_dot_lib=_library("!RN", "!SN", "N", "N"),
        top_dot_v="module top(input e, d, output reg q);\n"
        "  always @* if (e) q = d;\nendmodule\n",
    )

    report = _run(
        tmp_path, _side("top.v", **{mode: "c.lib"}), _side("top.v", **{mode: "c.lib"})
    )

    assert report["status"] == "equivalent", report["diagnostics"]
