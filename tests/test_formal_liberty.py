"""`klt formal` with Liberty cells declaring ``clear``, ``preset`` and
``clear_preset_var*`` (issue #12155).

Yosys ``read_liberty`` set an active-low set/reset flip-flop with both controls
released, failing a correct assertion and passing its inverse. The staging
tests need no toolchain; the proofs are skipped unless ``sby``, ``yosys`` and
``bitwuzla`` are on ``$PATH``.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from klayout_tools.formal import FormalError, run_formal
from klayout_tools.formal_liberty import liberty_reads

_FLAGS = "read_liberty -overwrite -ignore_miss_dir -ignore_miss_func"


def _library(kind: str, var1: str, var2: str) -> str:
    """An active-low set/reset cell: ``CELL``, a flip-flop or a latch."""
    group = {
        "ff": 'ff (IQ, IQN) {\n      clocked_on : "CLK"; next_state : "D";',
        "latch": 'latch (IQ, IQN) {\n      enable : "CLK"; data_in : "D";',
    }[kind]
    return f"""\
library (t) {{
  cell (CELL) {{
    {group}
      clear : "!RN"; preset : "!SN";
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


# --------------------------------------------------------------------------- #
# Staging
# --------------------------------------------------------------------------- #


def _reads(tmp_path: Path, text: str):
    liberty = tmp_path / "c.lib"
    liberty.write_text(text, encoding="utf-8")
    return liberty_reads(str(liberty), "0_c.lib", str(tmp_path), error_cls=FormalError)


def test_an_unaffected_liberty_is_read_alone(tmp_path):
    files, script = _reads(tmp_path, "library (t) {}\n")

    assert files == [("0_c.lib", str(tmp_path / "c.lib"))]
    assert script == [f"{_FLAGS} 0_c.lib"]


def test_rewritten_cells_are_staged_and_read_over_the_originals(tmp_path):
    files, script = _reads(tmp_path, _library("ff", "L", "L"))

    staged = tmp_path / "klt_faithful_cells.lib"
    assert files == [
        ("0_c.lib", str(tmp_path / "c.lib")),
        ("klt_faithful_cells.lib", str(staged)),
    ]
    assert script == [f"{_FLAGS} 0_c.lib", f"{_FLAGS} klt_faithful_cells.lib"]
    assert 'clear : "(!RN) & (!RN)";' in staged.read_text(encoding="utf-8")


def test_an_unmodelled_cell_is_staged_as_a_stub(tmp_path):
    files, script = _reads(tmp_path, _library("latch", "T", "T"))

    staged = tmp_path / "klt_unsupported_cells.il"
    assert files[1:] == [("klt_unsupported_cells.il", str(staged))]
    assert script[1:] == ["read_rtlil -overwrite klt_unsupported_cells.il"]
    assert "klt_unsupported_liberty_latch:cell=CELL:" in staged.read_text()


def test_an_unreadable_liberty_is_a_formal_error(tmp_path):
    liberty = tmp_path / "c.lib"
    liberty.write_bytes(b"\x1f\x8b not gzip")

    with pytest.raises(FormalError, match="could not read liberty"):
        liberty_reads(str(liberty), "0_c.lib", str(tmp_path), error_cls=FormalError)


def test_the_sby_file_references_the_rewritten_cells_by_staged_name(
    tmp_path, monkeypatch
):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    sby = bindir / "sby"
    sby.write_text('#!/bin/sh\necho "SBY [formal] DONE (PASS, rc=0)"\n')
    solver = bindir / "bitwuzla"
    solver.write_text("#!/bin/sh\nexit 0\n")
    for stub in (sby, solver):
        stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    (tmp_path / "c.lib").write_text(_library("ff", "L", "H"), encoding="utf-8")
    (tmp_path / "top.v").write_text("module top; endmodule\n")
    request = tmp_path / "req.json"
    request.write_text(
        json.dumps(
            {
                "top": "top",
                "sources": ["top.v"],
                "liberty": "c.lib",
                "sby_binary": str(sby),
            }
        )
    )

    report = run_formal(str(request))

    text = Path(report["artifacts"]["sby_path"]).read_text()
    script, files = text.split("[script]")[1].split("[files]")
    assert "/" not in script
    assert f"{_FLAGS} klt_faithful_cells.lib\nread_verilog" in script
    staged = tmp_path / ".klt" / "formal" / "klt_faithful_cells.lib"
    assert f"klt_faithful_cells.lib {staged}\n" in files
    assert "1_top.v " in files
    assert report["liberty"] == str(tmp_path / "c.lib")


# --------------------------------------------------------------------------- #
# Real sby
# --------------------------------------------------------------------------- #

_needs_sby = pytest.mark.skipif(
    not all(shutil.which(t) for t in ("sby", "yosys", "bitwuzla")),
    reason="sby/yosys/bitwuzla not on PATH",
)


def _prove(tmp_path: Path, top: str, library: str, name: str = "p") -> dict:
    (tmp_path / "c.lib").write_text(library, encoding="utf-8")
    (tmp_path / f"{name}.v").write_text(top, encoding="utf-8")
    request = tmp_path / f"{name}.json"
    request.write_text(
        json.dumps(
            {"top": "top", "sources": [f"{name}.v"], "liberty": "c.lib", "depth": 4}
        )
    )
    return run_formal(str(request))


@_needs_sby
@pytest.mark.parametrize("value, expected", [("1'b0", "pass"), ("1'b1", "fail")])
def test_released_controls_leave_the_data_in_charge(tmp_path, value, expected):
    top = f"""\
module top(input clk);
  wire q;
  CELL dut(.CLK(clk), .D(1'b0), .RN(1'b1), .SN(1'b1), .Q(q));
  always @(posedge clk) if (!$initstate) assert(q == {value});
endmodule
"""

    report = _prove(tmp_path, top, _library("ff", "L", "L"))

    assert report["status"] == expected, report["diagnostics"]
    assert report["depth_reached"] == (4 if expected == "pass" else 2)
    assert (report["trace_path"] is not None) == (expected == "fail")


@_needs_sby
@pytest.mark.parametrize("kind, value", [("ff", "X"), ("latch", "N")])
def test_a_used_cell_with_an_unmodelled_value_is_refused(tmp_path, kind, value):
    top = """\
module top(input clk, input d, input rn, input sn);
  wire q;
  CELL dut(.CLK(clk), .D(d), .RN(rn), .SN(sn), .Q(q));
  always @(posedge clk) assert (q == d);
endmodule
"""

    with pytest.raises(FormalError) as error:
        _prove(tmp_path, top, _library(kind, value, value))

    assert f"klt_unsupported_liberty_{kind}:cell=CELL:" in str(error.value)


@_needs_sby
def test_an_unused_unmodelled_cell_does_not_block_a_proof(tmp_path):
    top = """\
module top(input clk);
  always @(posedge clk) assert (1'b1);
endmodule
"""

    report = _prove(tmp_path, top, _library("ff", "X", "X"))

    assert report["status"] == "pass", report["diagnostics"]


_CONTROL_CASES = ("clear alone", "preset alone", "both", "released")


def _control_assertions(kind: str, var1: str, var2: str, wrong: str = "") -> str:
    """A harness leaving every input free, asserting ``q`` and ``qn`` in each
    control state; ``wrong`` names the one case to assert inverted."""
    both = f"{{1'b{int(var1 == 'H')}, 1'b{int(var2 == 'H')}}}"
    data = {
        "ff": ("!$initstate && rn && sn && $past(rn && sn)", "$past(d)"),
        "latch": ("rn && sn && clk_in", "d"),
    }[kind]
    cases = {
        "clear alone": ("!rn && sn", "2'b01"),
        "preset alone": ("rn && !sn", "2'b10"),
        "both": ("!rn && !sn", both),
        "released": (data[0], f"{{{data[1]}, !{data[1]}}}"),
    }
    lines = "\n".join(
        f"    if ({when}) assert ({{q, qn}} {'!=' if name == wrong else '=='} {value});"
        for name, (when, value) in cases.items()
    )
    # A latch's enable is a free input of its own, apart from the proof clock.
    enable = "clk_in" if kind == "latch" else "clk"
    return f"""\
module top(input clk, input clk_in, input d, input rn, input sn);
  wire q, qn;
  CELL dut(.CLK({enable}), .D(d), .RN(rn), .SN(sn), .Q(q), .QN(qn));
  always @(posedge clk) begin
{lines}
  end
endmodule
"""


@_needs_sby
@pytest.mark.parametrize("var2", ["L", "H"])
@pytest.mark.parametrize("var1", ["L", "H"])
@pytest.mark.parametrize("kind", ["ff", "latch"])
def test_every_control_state_is_proven_as_declared(tmp_path, kind, var1, var2):
    top = _control_assertions(kind, var1, var2)

    report = _prove(tmp_path, top, _library(kind, var1, var2))

    assert report["status"] == "pass", report["diagnostics"]


@_needs_sby
@pytest.mark.parametrize("case", _CONTROL_CASES)
@pytest.mark.parametrize("kind", ["ff", "latch"])
def test_each_control_assertion_can_fail(tmp_path, kind, case):
    """The proof above is not vacuous: every case is reachable and decided."""
    top = _control_assertions(kind, "L", "L", wrong=case)

    report = _prove(tmp_path, top, _library(kind, "L", "L"))

    assert report["status"] == "fail", report["diagnostics"]
    assert report["trace_path"] is not None
