"""Tests for inferred-memory handling in `klt equiv` (issues #5369, #11164).

`equiv_make` refuses a module that still holds a `$mem`, so the sequential
engine's per-side prep runs `memory_map` right after `proc`. The
combinational engine's runs `memory_map -rom-only` there: a ROM is logic and
is lowered, a writable memory stays for the scope guard to reject. Split out
of `tests/test_equiv.py` to keep that file under its per-file size ceiling
(issue #2766).
"""

from __future__ import annotations

import json
import random
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_sequential
from klayout_tools.equiv import run_equiv
from klayout_tools.equiv_yosys import INSTANCE_GUARD

HAVE_YOSYS = shutil.which("yosys") is not None

_GOLD_DFF_RTL = """\
module top(input clk, input rst, input d, output reg q);
  always @(posedge clk or posedge rst)
    if (rst) q <= 1'b0;
    else q <= d;
endmodule
"""

_GATE_DFF_RTL_BUFFERED = """\
module top(input clk, input rst, input d, output reg q);
  wire d_buf = ~(~d);
  always @(posedge clk or posedge rst)
    if (rst) q <= 1'b0;
    else q <= d_buf;
endmodule
"""

_SEQ_MEM_RTL = """\
module top(input clk, input we, input [1:0] wa, input [1:0] ra,
           input [3:0] d, output [3:0] q);
  reg [3:0] arr [0:3];
  always @(posedge clk) if (we) arr[wa] <= d;
  assign q = arr[ra];
endmodule
"""


_LATCH_MEM_RTL = """\
module top(input we, input [1:0] wa, input [1:0] ra,
           input [3:0] d, output [3:0] q);
  reg [3:0] arr [0:3];
  always @* if (we) arr[wa] = d;
  assign q = arr[ra];
endmodule
"""


def _case_table_rtl(values: list[int]) -> str:
    arms = "".join(f"    7'd{i}: y = 12'd{v};\n" for i, v in enumerate(values))
    return (
        "module top(input [6:0] a, output reg [11:0] y);\n"
        f"  always @* case (a)\n{arms}    default: y = 0;\n  endcase\n"
        "endmodule\n"
    )


def _array_rom_rtl(values: list[int]) -> str:
    fill = "".join(f"    arr[{i}] = 4'd{v};\n" for i, v in enumerate(values))
    return (
        "module top(input [1:0] a, output [3:0] y);\n"
        "  reg [3:0] arr [0:3];\n"
        f"  initial begin\n{fill}  end\n"
        "  assign y = arr[a];\n"
        "endmodule\n"
    )


_ROM_RNG = random.Random(1)
_CASE_VALUES = [_ROM_RNG.randrange(4096) for _ in range(128)]
_CASE_ONE_CHANGED = [*_CASE_VALUES[:77], _CASE_VALUES[77] ^ 1, *_CASE_VALUES[78:]]


def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


def _side(sources: list[str], top: str = "top", **extra) -> dict:
    return {"sources": sources, "top": top, **extra}


def test_engine_scripts_elaborate_and_lower_each_side_in_order(tmp_path):
    gold = _side([_write(tmp_path / "gold.v", _GOLD_DFF_RTL)])
    gate = _side([_write(tmp_path / "gate.v", _GATE_DFF_RTL_BUFFERED)])

    stage1_path = str(tmp_path / "stage1.ys")
    equiv_sequential._write_sequential_stage1_script(
        script_path=stage1_path,
        gold=gold,
        gate=gate,
        port_map={},
        netlist_path=str(tmp_path / "netlist.v"),
        induction_depth=4,
    )
    stage2_path = str(tmp_path / "stage2.ys")
    equiv_sequential._write_sequential_stage2_script(
        script_path=stage2_path,
        gold=gold,
        gate=gate,
        port_map={},
        ports={"clk": "input", "d": "input", "q": "output"},
        bmc_depth=4,
        sat_timeout_s=60,
    )
    for path in (stage1_path, stage2_path):
        lines = Path(path).read_text(encoding="utf-8").splitlines()
        assert lines.count("memory_map") == 2  # once per gold/gate side
        proc_idxs = [i for i, line in enumerate(lines) if line == "proc"]
        assert len(proc_idxs) == 2
        for i in proc_idxs:
            assert lines[i - 1] == "hierarchy -check -top top"
            assert lines[i + 1] == INSTANCE_GUARD  # issue #10911
            assert lines[i + 2] == "memory_map"

    comb_path = str(tmp_path / "comb.ys")
    equiv._write_script(
        script_path=comb_path,
        gold=gold,
        gate=gate,
        port_map={},
        netlist_path=str(tmp_path / "comb_netlist.v"),
        sat_timeout_s=60,
    )
    comb_lines = Path(comb_path).read_text(encoding="utf-8").splitlines()
    assert "memory_map" not in comb_lines  # the unrestricted form
    proc_idxs = [i for i, line in enumerate(comb_lines) if line == "proc"]
    assert len(proc_idxs) == 2
    for i in proc_idxs:
        # Issue #9770: the combinational recipe elaborates (`hierarchy`) before
        # `proc` too, so a `-defer`red module-qualified override is materialized
        # before it is lowered. Issue #11164: only ROMs are mapped here.
        assert comb_lines[i - 1] == "hierarchy -check -top top"
        assert comb_lines[i + 1] == INSTANCE_GUARD
        assert comb_lines[i + 2] == "memory_map -rom-only"
        assert comb_lines[i + 3] == "opt_clean"


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_sequential_engine_handles_inferred_memory(tmp_path):
    """Issue #5369: a runtime-indexed unpacked array (an inferred `$mem`)
    reaches `equiv_make` and gets a real verdict, not an EquivError."""
    _write(tmp_path / "gold.v", _SEQ_MEM_RTL)
    _write(tmp_path / "gate.v", _SEQ_MEM_RTL)
    request_path = tmp_path / "r.json"
    request_path.write_text(
        json.dumps(
            {
                "gold": _side(["gold.v"]),
                "gate": _side(["gate.v"]),
                "engine": "yosys-sequential",
            }
        ),
        encoding="utf-8",
    )

    report = run_equiv(str(request_path))

    assert report["status"] == "equivalent"


def _run_comb(tmp_path: Path, gold_rtl: str, gate_rtl: str) -> dict:
    """Run the default (combinational) engine over one gold/gate pair."""
    _write(tmp_path / "gold.v", gold_rtl)
    _write(tmp_path / "gate.v", gate_rtl)
    request_path = tmp_path / "r.json"
    request_path.write_text(
        json.dumps({"gold": _side(["gold.v"]), "gate": _side(["gate.v"])}),
        encoding="utf-8",
    )
    return run_equiv(str(request_path))


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.parametrize(
    ("gold_rtl", "gate_rtl", "status"),
    [
        pytest.param(
            _case_table_rtl(_CASE_VALUES),
            _case_table_rtl(_CASE_VALUES),
            "equivalent",
            id="case-table",
        ),
        pytest.param(
            _case_table_rtl(_CASE_VALUES),
            _case_table_rtl(_CASE_ONE_CHANGED),
            "counterexample",
            id="case-table-one-entry-changed",
        ),
        pytest.param(
            _array_rom_rtl([3, 9, 1, 14]),
            _array_rom_rtl([3, 9, 1, 14]),
            "equivalent",
            id="initial-array",
        ),
        pytest.param(
            _array_rom_rtl([3, 9, 1, 14]),
            _array_rom_rtl([3, 9, 2, 14]),
            "counterexample",
            id="initial-array-one-word-changed",
        ),
    ],
)
def test_combinational_engine_lowers_read_only_memories(
    tmp_path, gold_rtl, gate_rtl, status
):
    """Issue #11164: a ROM Yosys infers is logic, not state."""
    assert _run_comb(tmp_path, gold_rtl, gate_rtl)["status"] == status


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.parametrize(
    "rtl",
    [
        pytest.param(_SEQ_MEM_RTL, id="clocked-write"),
        pytest.param(_LATCH_MEM_RTL, id="latch-write"),
    ],
)
def test_combinational_engine_still_rejects_writable_memory(tmp_path, rtl):
    with pytest.raises(equiv.EquivError, match="combinational-only MVP"):
        _run_comb(tmp_path, rtl, rtl)
