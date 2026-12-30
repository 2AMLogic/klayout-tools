"""Liberty flip-flops with ``clear``, ``preset`` and ``clear_preset_var*``
against the real toolchain (issue #12114).

Yosys gated the two controls' bare nets, so an active-low flop was set with
both released: ``klt equiv`` reported a matching pair as a confirmed
counterexample and an inverted-data pair as equivalent. These tests simulate
the model the proof consumes, run ``klt equiv`` against independent RTL, and
repeat that with an installed PDK's own cells. They skip when ``yosys`` /
``iverilog`` (or the PDK library) are not available.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.equiv import EquivError, run_equiv
from klayout_tools.equiv_replay_async import level_async_controls
from klayout_tools.equiv_yosys import _side_read_lines
from test_synthesize_latch_map_polarity import (
    _find_real_library_variant,
    _real_liberty,
)

pytestmark = [
    pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys is not installed"),
    pytest.mark.skipif(
        shutil.which("iverilog") is None or shutil.which("vvp") is None,
        reason="iverilog is not installed",
    ),
]

_MODES = ("liberty", "liberty_fallback")


def _library(clear: str, preset: str, var1: str, var2: str) -> str:
    return f"""\
library (t) {{
  cell (DFFSR) {{
    ff (IQ, IQN) {{
      clocked_on : "CLK";
      next_state : "D";
      clear : "{clear}";
      preset : "{preset}";
      clear_preset_var1 : {var1};
      clear_preset_var2 : {var2};
    }}
    pin (CLK) {{ direction : input; }}
    pin (D) {{ direction : input; }}
    pin (RN) {{ direction : input; }}
    pin (SN) {{ direction : input; }}
    pin (Q) {{ direction : output; function : "IQ"; }}
    pin (QN) {{ direction : output; function : "IQN"; }}
  }}
}}
"""


_WRAPPER = """\
module top(input clk, d, rn, sn, output q, qn);
  DFFSR ff(.CLK(clk), .D(d), .RN(rn), .SN(sn), .Q(q), .QN(qn));
endmodule
"""
_WRAPPER_INVERTED = _WRAPPER.replace(".D(d)", ".D(~d)")


def _reference(var1: str, var2: str) -> str:
    """Independent RTL for the active-low cell: each output its own register,
    ``var1``/``var2`` the levels of ``q``/``qn`` while both controls assert."""
    high1, high2 = int(var1 == "H"), int(var2 == "H")
    return f"""\
module top(input clk, d, rn, sn, output reg q, output reg qn);
  wire clr = ~rn;
  wire pre = ~sn;
  wire q_low = clr & ~(pre & 1'b{high1});
  wire q_high = pre & ~(clr & 1'b{1 - high1});
  wire qn_high = clr & ~(pre & 1'b{1 - high2});
  wire qn_low = pre & ~(clr & 1'b{high2});
  always @(posedge clk or posedge q_low or posedge q_high)
    if (q_low) q <= 1'b0;
    else if (q_high) q <= 1'b1;
    else q <= d;
  always @(posedge clk or posedge qn_high or posedge qn_low)
    if (qn_high) qn <= 1'b1;
    else if (qn_low) qn <= 1'b0;
    else qn <= ~d;
endmodule
"""


def _run(tmp_path: Path, gold: dict, gate: dict, name: str = "req") -> dict:
    request = tmp_path / f"{name}.json"
    request.write_text(
        json.dumps({"engine": "yosys-sequential", "gold": gold, "gate": gate}),
        encoding="utf-8",
    )
    return run_equiv(str(request))


def _write(tmp_path: Path, **files: str) -> None:
    for name, text in files.items():
        (tmp_path / name.replace("_dot_", ".")).write_text(text, encoding="utf-8")


def _side(source: str, **extra: object) -> dict:
    return {"sources": [source], "top": "top", **extra}


# --------------------------------------------------------------------------- #
# The imported model itself
# --------------------------------------------------------------------------- #

#: Each control's Liberty condition and the pin level that asserts it.
_POLARITIES = {
    "low-low": ("!RN", 0, "!SN", 0),
    "high-high": ("RN", 1, "SN", 1),
    "low-high": ("!RN", 0, "SN", 1),
    "high-low": ("RN", 1, "!SN", 0),
    "postfix": ("RN'", 0, "SN'", 0),
}


def _testbench(clear_on: int, preset_on: int) -> str:
    """Drive every control state and print ``q qn`` after each step.

    Both controls assert, and release, in one time step with the clock low.
    """
    clear_off, preset_off = 1 - clear_on, 1 - preset_on
    edge = "#1 clk=1; #1 clk=0;"
    steps = [
        # inactive controls: the clock alone moves the state
        f"d=1; {edge}",
        f"d=0; {edge}",
        f"d=1; {edge}",
        # clear alone, held through an edge, then released and clocked
        f"rn={clear_on};",
        f"d=1; {edge}",
        f"rn={clear_off};",
        f"d=1; {edge}",
        f"d=0; {edge}",
        # preset alone
        f"sn={preset_on};",
        f"d=0; {edge}",
        f"sn={preset_off};",
        f"d=0; {edge}",
        # both at once: the declared value, with no clock edge
        f"rn={clear_on}; sn={preset_on};",
        f"d=0; {edge}",
        f"d=1; {edge}",
        # both released at once: the state holds, and `d` is not clocked in
        f"d=0; rn={clear_off}; sn={preset_off};",
        f"sn={preset_on}; rn={clear_on};",
        # release each while the other holds
        f"rn={clear_off}; d=0; {edge}",
        f"rn={clear_on}; d=1; {edge}",
        f"sn={preset_off}; d=1; {edge}",
    ]
    body = "\n".join(f'    {step} #1 $display("%b %b", q, qn);' for step in steps)
    return f"""\
module tb;
  reg clk = 0, d = 0, rn = {clear_off}, sn = {preset_off};
  wire q, qn;
  DFFSR ff(.CLK(clk), .D(d), .RN(rn), .SN(sn), .Q(q), .QN(qn));
  initial begin
{body}
  end
endmodule
"""


def _expected(var1: str, var2: str) -> list[str]:
    both = f"{int(var1 == 'H')} {int(var2 == 'H')}"
    clocked = ["1 0", "0 1", "1 0"]
    clear_alone = ["0 1", "0 1", "0 1", "1 0", "0 1"]
    preset_alone = ["1 0", "1 0", "1 0", "0 1"]
    both_then_release = [both] * 5 + ["1 0", both, "0 1"]
    return clocked + clear_alone + preset_alone + both_then_release


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("var2", ["L", "H"])
@pytest.mark.parametrize("var1", ["L", "H"])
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

    # `m.v` holds the imported DFFSR and the wrapper, which `tb` leaves unused.
    # Simulate it as a counterexample replay does.
    model = (tmp_path / "m.v").read_text(encoding="utf-8")
    _write(tmp_path, m_dot_v=level_async_controls(model))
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
@pytest.mark.parametrize("var1,var2", [("L", "L"), ("L", "H"), ("H", "L"), ("H", "H")])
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
def test_the_inverted_data_pair_is_a_confirmed_counterexample(
    tmp_path, capsys, gold, mode
):
    """``cell`` puts the same imported model on both sides: the pair the
    mis-import reported ``equivalent``."""
    _write(
        tmp_path,
        c_dot_lib=_library("!RN", "!SN", "L", "L"),
        gold_dot_v=_reference("L", "L") if gold == "rtl" else _WRAPPER,
        gate_dot_v=_WRAPPER_INVERTED,
    )
    gold_side = _side("gold.v", **({} if gold == "rtl" else {mode: "c.lib"}))
    _run(tmp_path, gold_side, _side("gate.v", **{mode: "c.lib"}))

    exit_code = main(["equiv", str(tmp_path / "req.json"), "--format", "json"])

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 3, report["diagnostics"]
    assert report["counterexample"]["confirmed_by_simulation"] is True
    assert list(tmp_path.rglob("equiv_seq_replay_netlist.v"))


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize(
    "written,continued",
    [("ff (IQ", "ff \\\n(IQ"), ("clear :", "clear \\\r\n:")],
    ids=["group", "attribute-crlf"],
)
def test_a_line_continuation_does_not_change_the_verdicts(
    tmp_path, capsys, written, continued, mode
):
    library = _library("!RN", "!SN", "L", "L").replace(written, continued)
    assert continued in library
    (tmp_path / "c.lib").write_bytes(library.encode("utf-8"))
    _write(
        tmp_path,
        gold_dot_v=_reference("L", "L"),
        gate_dot_v=_WRAPPER,
        inverted_dot_v=_WRAPPER_INVERTED,
    )
    gold = _side("gold.v")

    for gate, expected in (("gate.v", 0), ("inverted.v", 3)):
        _run(tmp_path, gold, _side(gate, **{mode: "c.lib"}))
        exit_code = main(["equiv", str(tmp_path / "req.json"), "--format", "json"])
        report = json.loads(capsys.readouterr().out)
        assert exit_code == expected, report["diagnostics"]


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("var1,var2", [("X", "X"), ("L", "X")])
def test_a_used_cell_with_an_unmodelled_value_is_refused(tmp_path, var1, var2, mode):
    _write(
        tmp_path,
        c_dot_lib=_library("!RN", "!SN", var1, var2),
        gold_dot_v=_reference("L", "H"),
        gate_dot_v=_WRAPPER,
    )

    with pytest.raises(EquivError) as refused:
        _run(tmp_path, _side("gold.v"), _side("gate.v", **{mode: "c.lib"}))

    message = str(refused.value)
    for part in ("cell=DFFSR:", "clear_preset_var=X:", f"liberty={tmp_path}/c.lib"):
        assert part in message


@pytest.mark.parametrize("mode", _MODES)
def test_a_single_clear_flip_flop_still_proves_equivalent(tmp_path, mode):
    _write(
        tmp_path,
        c_dot_lib="""\
library (t) {
  cell (DFFR) {
    ff (IQ, IQN) { clocked_on : "CLK"; next_state : "D"; clear : "!RN"; }
    pin (CLK) { direction : input; }
    pin (D) { direction : input; }
    pin (RN) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }
}
""",
        gold_dot_v="""\
module top(input clk, d, rn, output reg q);
  always @(posedge clk or negedge rn)
    if (!rn) q <= 1'b0;
    else q <= d;
endmodule
""",
        gate_dot_v="""\
module top(input clk, d, rn, output q);
  DFFR ff(.CLK(clk), .D(d), .RN(rn), .Q(q));
endmodule
""",
    )

    report = _run(tmp_path, _side("gold.v"), _side("gate.v", **{mode: "c.lib"}))

    assert report["status"] == "equivalent", report["diagnostics"]


def test_a_verilog_definition_still_beats_the_rewritten_fallback_cell(tmp_path):
    _write(
        tmp_path,
        c_dot_lib=_library("!RN", "!SN", "L", "L"),
        # A definition unlike the Liberty cell, so the verdict tells them apart.
        model_dot_v="""\
module DFFSR(input CLK, D, RN, SN, output reg Q, output QN);
  always @(posedge CLK) Q <= ~D;
  assign QN = ~Q;
endmodule
""",
        gold_dot_v="""\
module top(input clk, d, rn, sn, output reg q, output qn);
  always @(posedge clk) q <= ~d;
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


@pytest.mark.parametrize("value", ["L", "X"])
@pytest.mark.parametrize("key", ["liberty", "liberty_fallback", "blackbox_liberty"])
def test_an_unused_gated_cell_does_not_block_a_comparison(tmp_path, key, value):
    library = _library("!RN", "!SN", value, value)
    listed = ["c.lib"] if key == "blackbox_liberty" else "c.lib"
    _write(
        tmp_path,
        c_dot_lib=library,
        top_dot_v="module top(input clk, d, output reg q);\n"
        "  always @(posedge clk) q <= d;\nendmodule\n",
    )

    report = _run(
        tmp_path, _side("top.v", **{key: listed}), _side("top.v", **{key: listed})
    )

    assert report["status"] == "equivalent", report["diagnostics"]


# --------------------------------------------------------------------------- #
# Installed PDK cells
# --------------------------------------------------------------------------- #

#: library, corner, cell, its connections and RTL. sky130 declares the preset
#: the winner when both assert, gf180mcu the clear.
_PDK_CELLS = {
    "sky130": (
        "sky130_fd_sc_hd",
        "tt_025C_1v80",
        "sky130_fd_sc_hd__dfbbp_1",
        ".CLK(clk), .D(d), .RESET_B(rn), .SET_B(sn), .Q(q)",
        """\
module top(input clk, d, rn, sn, output reg q);
  wire clr = ~rn & sn;
  always @(posedge clk or posedge clr or negedge sn)
    if (clr) q <= 1'b0;
    else if (!sn) q <= 1'b1;
    else q <= d;
endmodule
""",
    ),
    "gf180mcu": (
        "gf180mcu_fd_sc_mcu7t5v0",
        "tt_025C_3v30",
        "gf180mcu_fd_sc_mcu7t5v0__dffrsnq_1",
        ".CLK(clk), .D(d), .RN(rn), .SETN(sn), .Q(q)",
        """\
module top(input clk, d, rn, sn, output reg q);
  wire set = rn & ~sn;
  always @(posedge clk or negedge rn or posedge set)
    if (!rn) q <= 1'b0;
    else if (set) q <= 1'b1;
    else q <= d;
endmodule
""",
    ),
}


@pytest.mark.parametrize("pdk", sorted(_PDK_CELLS))
def test_a_pdk_set_reset_flip_flop_matches_its_rtl(tmp_path, pdk):
    library, corner, cell, connections, rtl = _PDK_CELLS[pdk]
    variant = _find_real_library_variant(library)
    if variant is None:
        pytest.skip(f"needs an installed {library} liberty")
    wrapper = (
        "module top(input clk, d, rn, sn, output q);\n"
        f"  {cell} ff({connections});\nendmodule\n"
    )
    _write(
        tmp_path,
        gold_dot_v=rtl,
        gate_dot_v=wrapper,
        inverted_dot_v=wrapper.replace(".D(d)", ".D(~d)"),
    )
    liberty = _real_liberty(variant, library, corner)
    gate = _side("gate.v", liberty_fallback=liberty)
    inverted = _side("inverted.v", liberty_fallback=liberty)

    matching = _run(tmp_path, _side("gold.v"), gate, "matching")
    differing = _run(tmp_path, gate, inverted, "differing")

    assert matching["status"] == "equivalent", matching["diagnostics"]
    assert differing["status"] == "counterexample", differing["diagnostics"]
    assert differing["counterexample"]["confirmed_by_simulation"] is True
