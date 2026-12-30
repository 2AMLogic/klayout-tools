"""Native Yosys regression tests for equivalence paths (issue #10258)."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_opaque, equiv_sequential, equiv_yosys
from klayout_tools.equiv import EquivError, check_equiv_report, run_equiv
from klayout_tools.equiv_fsm_design import MODULE as RESET_MODULE
from klayout_tools.equiv_fsm_reset import (
    ANALYSIS_SCRIPT,
    PROOF_SCRIPT,
)
from test_equiv_fsm_encoding import (
    _COUNTER_MAP,
    _COUNTER_RTL,
    _MULTI_HOT_RING_RTL,
    _RING_RTL,
)
from test_equiv_opaque_cut import _parameterized_request
from test_equiv_script_paths import (
    _BLACKBOX,
    _GATE_AND_CELL,
    _LIBERTY_AND,
    _LIBERTY_OR,
    _write,
)
from test_equiv_transition import _RENAMED_POISON_GATE, _RENAMED_POISON_GOLD

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed"
)

#: Request directories whose path is not one bare Yosys token.
QUOTED_DIRS = ["req dir", "req  dir", "req\tdir", "req;dir", "req#dir"]

#: A cell no liberty ``function`` describes: opaque under ``read_liberty -lib``.
_LIBERTY_MACRO = """\
library (macro) {
  cell (macro_cell) {
    area : 1.0;
    pin (A) { direction : input; }
    pin (Y) { direction : output; }
  }
}
"""
_GATE_OR = "module top(input a, b, output y); assign y = a | b; endmodule\n"
_GOLD_AND = "module top(input a, b, output y); assign y = a & b; endmodule\n"

#: An equivalent pair that shares an internal wire name carrying the
#: opposite polarity: stage 1's cut-point refinement blacklists ``n1`` and
#: re-runs ``equiv_make`` (the issue #1353 shape).
_REFINE_GOLD = """\
`include "config.vh"
module top(input clk, input rst, input a, input b, input c,
           output reg y, output reg z);
  (* keep *) wire n1;
  assign n1 = `AND_EXPR;
  always @(posedge clk) begin
    if (rst) begin y <= 1'b0; z <= 1'b0; end
    else begin y <= n1 | c; z <= n1 & c; end
  end
endmodule
"""
_REFINE_GATE = _REFINE_GOLD.replace("assign n1 = `AND_EXPR;", "assign n1 = ~`AND_EXPR;")
_REFINE_GATE = _REFINE_GATE.replace(
    "y <= n1 | c; z <= n1 & c;", "y <= (~n1) | c; z <= (~n1) & c;"
)


def _request(directory: Path, gold: dict, gate: dict, **extra) -> str:
    return str(
        _write(
            directory / "request.json",
            json.dumps({"gold": gold, "gate": gate, **extra}),
        )
    )


def _text(report: dict, key: str) -> str:
    return Path(report["artifacts"][key]).read_text(encoding="utf-8")


def _cell_request(directory: Path, **gate_fields) -> str:
    _write(directory / "gold.v", _GOLD_AND)
    _write(directory / "gate sp.v", _GATE_AND_CELL)
    _write(directory / "cells lib.lib", _LIBERTY_AND)
    _write(directory / "macro lib.lib", _LIBERTY_MACRO)
    _write(directory / "bb ox.v", _BLACKBOX)
    gate = {
        "sources": ["gate sp.v"],
        "top": "top",
        "liberty": "cells lib.lib",
        "liberty_fallback": "cells lib.lib",
        "blackbox_verilog": ["bb ox.v"],
        "blackbox_liberty": ["macro lib.lib"],
        **gate_fields,
    }
    return _request(directory, {"sources": ["gold.v"], "top": "top"}, gate)


@needs_yosys
@pytest.mark.parametrize("engine", [{}, {"engine": "yosys"}], ids=["default", "yosys"])
def test_check_ignores_fsm_encoding_for_a_combinational_proof(tmp_path, engine):
    directory = tmp_path / "req dir"
    _write(directory / "design.v", _GOLD_AND)
    side = {"sources": ["design.v"], "top": "top"}
    request = _request(directory, side, side, fsm_encoding="unused.enc", **engine)
    report = run_equiv(request)
    assert report["status"] == "equivalent"
    assert "elaboration_hash" not in report["provenance"]["input"]

    report_file = str(_write(tmp_path / "report.json", json.dumps(report)))
    check = check_equiv_report(report_file, request)
    assert check["status"] == "match", check["checks"]
    assert "provenance.input.elaboration_hash" not in [
        c["field"] for c in check["checks"]
    ]


@needs_yosys
@pytest.mark.parametrize("directory", QUOTED_DIRS)
def test_a_quoted_request_directory_reads_like_a_plain_one(tmp_path, directory):
    plain = run_equiv(_cell_request(tmp_path / "plain"))
    assert plain["status"] == "equivalent", plain["diagnostics"]

    report = run_equiv(_cell_request(tmp_path / directory))

    assert report["status"] == "equivalent", report["diagnostics"]
    attempt = Path(report["artifacts"]["attempt_dir"])
    script = (attempt / "equiv_opaque.ys").read_text(encoding="utf-8")
    proof = _text(report, "script_path")
    assert f'read_rtlil "{attempt / "equiv_opaque_gate.il"}"\n' in proof
    liberty = tmp_path / directory / "cells lib.lib"
    assert f'read_liberty -ignore_miss_func "{liberty}"\n' in script
    assert f'read_verilog -nowb "{tmp_path / directory / "gate sp.v"}"\n' in script
    log = (attempt / "equiv_opaque.log").read_text(encoding="utf-8")
    assert f"Executing Liberty frontend: {liberty}\n" in log


@needs_yosys
@pytest.mark.parametrize("directory", QUOTED_DIRS)
def test_a_quoted_request_directory_reports_a_counterexample(tmp_path, directory):
    for name in ("plain", directory):
        _write(tmp_path / name / "or lib.lib", _LIBERTY_OR)
    plain = run_equiv(_cell_request(tmp_path / "plain", liberty="or lib.lib"))
    assert plain["status"] == "counterexample", plain["diagnostics"]

    report = run_equiv(_cell_request(tmp_path / directory, liberty="or lib.lib"))

    assert report["status"] == "counterexample", report["diagnostics"]
    assert report["counterexample"]["diverging_outputs"] == ["y"]


#: For each input field: the file a request names, what it must hold for an
#: AND gate (gold computes AND), and what the file a split token would read
#: holds instead -- a decoy that changes the verdict, or text Yosys rejects.
_INJECTIONS = {
    "liberty": ("c.lib", _LIBERTY_AND, _LIBERTY_OR),
    "liberty_fallback": ("c.lib", _LIBERTY_AND, _LIBERTY_OR),
    "sources": ("gate.v", _GATE_AND_CELL, _GATE_OR),
    "blackbox_verilog": ("bb.v", _BLACKBOX, "module (\n"),
    "blackbox_liberty": ("macro.lib", _LIBERTY_MACRO, "library (\n"),
}


@needs_yosys
@pytest.mark.parametrize("field", sorted(_INJECTIONS))
@pytest.mark.parametrize("separator", ["; log INJECTED/", " #INJECTED/"])
def test_a_delimiter_in_a_path_never_runs_a_command(tmp_path, field, separator):
    """``field`` names a real file inside a directory whose name ends in a
    Yosys command delimiter; the file a split token would read sits beside
    it. The verdict must come from the file the path names, and the log must
    not show the injected command's own output."""
    name, intended, decoy = _INJECTIONS[field]
    _write(tmp_path / f"{name}{separator}" / name, intended)
    _write(tmp_path / name, decoy)
    _write(tmp_path / "gold.v", _GOLD_AND)
    _write(tmp_path / "gate.v", _GATE_AND_CELL)
    _write(tmp_path / "cells.lib", _LIBERTY_AND)
    named = f"{name}{separator}/{name}"
    gate = {"sources": ["gate.v"], "top": "top", "liberty": "cells.lib"}
    if field == "sources":
        gate["sources"] = [named]
    elif field == "liberty_fallback":
        del gate["liberty"]
        gate[field] = named
    else:
        gate[field] = [named] if field.startswith("blackbox") else named

    report = run_equiv(_request(tmp_path, {"sources": ["gold.v"], "top": "top"}, gate))

    assert report["status"] == "equivalent", report["diagnostics"]
    log = _text(report, "log_path")
    if field.startswith("blackbox"):
        attempt = Path(report["artifacts"]["attempt_dir"])
        log += (attempt / "equiv_opaque.log").read_text(encoding="utf-8")
    assert f"INJECTED/{name}" not in [line.strip() for line in log.splitlines()]


_UNWRITABLE = {
    "request directory": "request directory '",
    "gold.sources": "request.gold.sources entry '",
    "gate.liberty": "request.gate.liberty '",
    "gate.liberty_fallback": "request.gate.liberty_fallback '",
    "gate.blackbox_verilog": "request.gate.blackbox_verilog entry '",
    "gate.blackbox_liberty": "request.gate.blackbox_liberty entry '",
}


@needs_yosys
@pytest.mark.parametrize(
    ("where", "char"),
    [(where, char) for where in _UNWRITABLE for char in ('"', "\n", "\r")]
    + [("request directory", "\\")],
)
def test_a_path_no_token_can_carry_is_refused_before_any_engine_run(
    tmp_path, monkeypatch, char, where
):
    launched = []
    for module in (equiv, equiv_sequential, equiv_opaque):
        monkeypatch.setattr(
            module, "_run_yosys_subprocess", lambda *a, **k: launched.append(a)
        )
    bad = tmp_path / f"a{char}b"
    for directory in (tmp_path, bad):
        for name, text in {
            "gold.v": _GOLD_AND,
            "gate.v": _GATE_AND_CELL,
            "c.lib": _LIBERTY_AND,
            "cells.lib": _LIBERTY_AND,
        }.items():
            _write(directory / name, text)
    directory, named = tmp_path, str(bad / "c.lib")
    gold = {"sources": ["gold.v"], "top": "top"}
    gate = {"sources": ["gate.v"], "top": "top", "liberty": "cells.lib"}
    if where == "request directory":
        directory, named = bad, str(bad)
    elif where == "gold.sources":
        named = str(bad / "gate.v")
        gold["sources"] = [named]
    else:
        field = where.split(".", 1)[1]
        gate[field] = [named] if field.startswith("blackbox") else named
    request = _request(directory, gold, gate, engine="yosys-sequential")

    with pytest.raises(EquivError) as refused:
        run_equiv(request)

    assert _UNWRITABLE[where] in str(refused.value)
    assert named in str(refused.value)
    assert launched == []


@needs_yosys
@pytest.mark.parametrize("competing_directory", [False, True])
def test_a_pattern_in_the_artifact_directory_is_refused_before_launch(
    tmp_path, monkeypatch, competing_directory
):
    launched = []
    monkeypatch.setattr(
        equiv, "_run_yosys_subprocess", lambda *a, **k: launched.append(a)
    )
    directory = tmp_path / "req[1]"
    if competing_directory:
        _cell_request(tmp_path / "req1")
    request = _cell_request(directory)
    with pytest.raises(EquivError, match="Yosys filename pattern character") as refused:
        run_equiv(request)

    assert f"request directory '{directory}'" in str(refused.value)
    assert launched == []


@needs_yosys
@pytest.mark.parametrize("field", ["liberty", "liberty_fallback"])
@pytest.mark.parametrize(
    ("named_dir", "sibling_dir"),
    [("PDK[[:digit:]]", "PDK1"), (r"PDK\1", "PDK1")],
)
def test_liberty_reader_uses_the_literal_named_input(
    tmp_path, field, named_dir, sibling_dir
):
    named = f"{named_dir}/cells lib.lib"
    _write(tmp_path / named, _LIBERTY_OR)
    _write(tmp_path / sibling_dir / "cells lib.lib", _LIBERTY_AND)
    _write(tmp_path / "gold.v", _GOLD_AND)
    _write(tmp_path / "gate.v", _GATE_AND_CELL)
    request = _request(
        tmp_path,
        {"sources": ["gold.v"], "top": "top"},
        {"sources": ["gate.v"], "top": "top", field: named},
    )

    report = run_equiv(request)

    assert report["status"] == "counterexample", report["diagnostics"]
    assert report["gate"][field] == str(tmp_path / named)
    assert f"Executing Liberty frontend: {tmp_path / named}\n" in _text(
        report, "log_path"
    )


@needs_yosys
@pytest.mark.parametrize(
    "quoted_dir", ["run dir", "run\tdir", "run;dir", "pdk#1", "run µ"]
)
def test_stage1_refinement_keeps_caller_include_lookup(
    tmp_path, monkeypatch, quoted_dir
):
    seen = []
    real = equiv_yosys.run_in_group

    def spying(argv, **kwargs):
        seen.append((Path(argv[2]).name, kwargs.get("cwd")))
        return real(argv, **kwargs)

    monkeypatch.setattr(equiv_yosys, "run_in_group", spying)
    invocation = tmp_path / "invocation"
    _write(invocation / "config.vh", "`define AND_EXPR (a & b)\n")
    monkeypatch.chdir(invocation)
    requests = {}
    for directory in ("plain", quoted_dir):
        _write(tmp_path / directory / "gold.v", _REFINE_GOLD)
        _write(tmp_path / directory / "gate.v", _REFINE_GATE)
        requests[directory] = _request(
            tmp_path / directory,
            {"sources": ["gold.v"], "top": "top"},
            {"sources": ["gate.v"], "top": "top"},
            engine="yosys-sequential",
        )

    plain = run_equiv(requests["plain"])
    plain_cwds = list(seen)
    spaced = run_equiv(requests[quoted_dir])

    assert plain["status"] == spaced["status"] == "equivalent"
    assert (
        spaced["diagnostics"]
        == plain["diagnostics"]
        == [
            {
                "severity": "info",
                "code": "equiv_cutpoint_refinement",
                "message": spaced["diagnostics"][0]["message"],
            }
        ]
    )
    assert plain_cwds == [("equiv_seq_stage1.ys", None)] * 2
    run_dir = spaced["artifacts"]["attempt_dir"]
    assert run_dir.startswith(str(tmp_path / quoted_dir))
    assert seen[len(plain_cwds) :] == [
        ("equiv_seq_elaborate.ys", None),
        ("equiv_seq_stage1.ys", None),
        ("equiv_seq_stage1.ys", run_dir),
    ]
    script = _text(spaced, "script_path")
    assert f'write_verilog -noattr "{run_dir}/equiv_seq_netlist.v"\n' in script
    assert "\nequiv_make -blacklist equiv_seq_blacklist.txt gold gate equiv\n" in script
    assert _text(spaced, "stage1_blacklist_path") == "n1\n"
    report_file = str(_write(tmp_path / "report.json", json.dumps(spaced)))
    assert check_equiv_report(report_file, requests[quoted_dir])["status"] == "match"

    _write(invocation / "config.vh", "`define AND_EXPR (a | b)\n")
    assert check_equiv_report(report_file, requests[quoted_dir])["status"] == "drifted"


@needs_yosys
def test_transition_and_resume_use_the_memory_from_the_invocation_directory(
    tmp_path, monkeypatch
):
    invocation = tmp_path / "invocation"
    memory = _write(invocation / "lut.hex", "0\n0\n0\n1\n")
    monkeypatch.chdir(invocation)
    directory = tmp_path / "req dir"
    for name, rtl in (
        ("gold.v", _RENAMED_POISON_GOLD),
        ("gate.v", _RENAMED_POISON_GATE),
    ):
        rtl = rtl.replace(
            "  (* keep *) wire n1;",
            """\
  reg lut [0:3];
  initial $readmemh("lut.hex", lut);
  (* keep *) wire n1;""",
        )
        _write(directory / name, rtl.replace("a & b", "lut[{a, b}]"))
    request = _request(
        directory,
        {"sources": ["gold.v"], "top": "top"},
        {"sources": ["gate.v"], "top": "top"},
        engine="yosys-sequential",
    )

    report = run_equiv(request, resume=True)
    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["transition_check"]["status"] == "proven"
    assert run_equiv(request, resume=True)["resume"]["resumed_stage"] == 1

    _write(memory, "0\n1\n1\n1\n")
    assert run_equiv(request, resume=True)["resume"]["resumed_stage"] == 0


@needs_yosys
def test_a_map_based_proof_in_a_quoted_directory(tmp_path):
    directory = tmp_path / "req dir"
    _write(directory / "gold.v", _COUNTER_RTL)
    _write(directory / "gate.v", _RING_RTL)
    _write(directory / "map file.enc", _COUNTER_MAP)
    request = _request(
        directory,
        {"sources": ["gold.v"], "top": "top"},
        {"sources": ["gate.v"], "top": "top"},
        engine="yosys-sequential",
        fsm_encoding="map file.enc",
    )

    report = run_equiv(request)

    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["reset_check"]["status"] == "proven"
    artifacts = report["artifacts"]
    attempt = Path(artifacts["attempt_dir"])
    design = str(attempt / "equiv_seq_reset_design.json")
    analysis = (attempt / ANALYSIS_SCRIPT).read_text(encoding="utf-8")
    assert f'write_json "{design}"\n' in analysis
    assert re.search(rf" -encfile \S+\.enc gold gate {RESET_MODULE}\n", analysis)
    assert re.search(
        r" -encfile \S+\.enc gold gate \w+\n",
        (attempt / "equiv_seq_stage1.ys").read_text(encoding="utf-8"),
    )
    # The producer's name counter is restored first, then the design is read.
    prologue = r"read_rtlil <<EOT\nautoidx [1-9][0-9]*\nEOT\n"
    assert re.match(
        prologue + re.escape(f'read_json "{design}"\n'),
        (attempt / PROOF_SCRIPT).read_text(encoding="utf-8"),
    )


@needs_yosys
def test_stage2_names_the_map_for_the_run_directory(tmp_path):
    """A gate that leaves the mapped codes is never ``"equivalent"``: stage 1
    leaves cells unproven, and stage 2 rebuilds the pairing with the map."""
    requests = {}
    for directory in ("plain", "req dir"):
        _write(tmp_path / directory / "gold.v", _COUNTER_RTL)
        _write(tmp_path / directory / "gate.v", _MULTI_HOT_RING_RTL)
        _write(tmp_path / directory / "map file.enc", _COUNTER_MAP)
        requests[directory] = _request(
            tmp_path / directory,
            {"sources": ["gold.v"], "top": "top"},
            {"sources": ["gate.v"], "top": "top"},
            engine="yosys-sequential",
            fsm_encoding="map file.enc",
        )

    plain = run_equiv(requests["plain"])
    spaced = run_equiv(requests["req dir"])

    assert plain["status"] == spaced["status"] == "inconclusive"
    assert [d["code"] for d in spaced["diagnostics"]] == [
        d["code"] for d in plain["diagnostics"]
    ]
    script = Path(spaced["artifacts"]["stage2_script_path"]).read_text(encoding="utf-8")
    assert re.search(
        r"equiv_make -make_assert -encfile \S+\.enc gold gate equiv2\n", script
    )


@needs_yosys
@pytest.mark.parametrize("directory", ["cut dir", "cut\tdir"])
def test_an_opaque_cut_in_a_quoted_directory(tmp_path, directory):
    cut_dir = tmp_path / directory
    cut_dir.mkdir()
    request = _parameterized_request(cut_dir, "", "#(.W(4), .MODE(0), .INIT(5))")
    # The surviving adder has a generated RTLIL name containing the source path.
    for source in (cut_dir / "gold.v", cut_dir / "gate.v"):
        _write(source, source.read_text().replace("r <= d;", "r <= d + 4'd3;"))

    report = run_equiv(request, resume=True)

    assert report["status"] == "equivalent", report["diagnostics"]
    assert "elaboration_hash" not in report["provenance"]["input"]
    report_file = str(_write(cut_dir / "report.json", json.dumps(report)))
    assert check_equiv_report(report_file, request)["status"] == "match"
    assert run_equiv(request, resume=True)["resume"]["resumed_stage"] == 1

    gate = cut_dir / "gate.v"
    _write(gate, gate.read_text().replace("d + 4'd3", "d + 4'd2"))
    edited = run_equiv(request, resume=True)
    assert edited["resume"]["resumed_stage"] == 0
    assert edited["status"] == "counterexample"
