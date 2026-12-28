"""Paths that need quoting in ``klt equiv``'s Yosys scripts (issue #10258).

Yosys splits a script line on whitespace, ends a command at ``;`` and
starts a comment at ``#``, and strips double quotes from a file name before
opening it; ``equiv_make`` alone keeps the quotes on ``-blacklist`` /
``-encfile``, and every ``read_*`` name is first expanded as a pattern.
Every script writer quotes what needs it and leaves an ordinary path as
before; a path Yosys could not open literally is refused before any engine
runs. The Yosys tests compare each verdict with a plain-path control.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_opaque, equiv_sequential, equiv_yosys
from klayout_tools._verilog_params import (
    equiv_source_lines,
    equiv_stub_lines,
    read_verilog_line,
)
from klayout_tools.equiv import EquivError, run_equiv
from klayout_tools.equiv_counterexample import _write_sequential_stage2_script
from klayout_tools.equiv_fsm_design import MODULE as RESET_MODULE
from klayout_tools.equiv_fsm_design import ProofPlan
from klayout_tools.equiv_fsm_reset import (
    ANALYSIS_SCRIPT,
    PROOF_SCRIPT,
    _analysis_lines,
    _proof_lines,
)
from klayout_tools.equiv_opaque import CutPlan, _dump_lines
from klayout_tools.equiv_opaque_sources import capture_declarations, probe_reads
from klayout_tools.equiv_paths import (
    engine_run_kwargs,
    option_file_name,
    validate_engine_paths,
)
from klayout_tools.equiv_seq_stage1 import (
    _SequentialReportContext,
    _write_sequential_stage1_script,
)
from klayout_tools.equiv_transition import (
    _write_analysis_script,
    _write_proof_script,
)
from test_equiv_fsm_encoding import (
    _COUNTER_MAP,
    _COUNTER_RTL,
    _MULTI_HOT_RING_RTL,
    _RING_RTL,
)
from test_equiv_opaque_cut import _parameterized_request

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed"
)

#: Request directories whose path is not one bare Yosys token.
QUOTED_DIRS = ["req dir", "req  dir", "req\tdir", "req;dir", "req#dir"]

_LIBERTY_AND = """\
library (mini) {
  cell (mini__and2) {
    area : 1.0;
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (X) { direction : output; function : "(A&B)"; }
  }
}
"""
#: The same cell computing OR: read in place of the first, it turns the
#: gate's AND into an OR and the verdict into ``"counterexample"``.
_LIBERTY_OR = _LIBERTY_AND.replace("(A&B)", "(A|B)")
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
_BLACKBOX = "(* blackbox *)\nmodule macro (input a, output y);\nendmodule\n"
_GATE_AND_CELL = """\
module top (input wire a, input wire b, output wire y);
  mini__and2 u_and (.A(a), .B(b), .X(y));
endmodule
"""
_GATE_OR = "module top(input a, b, output y); assign y = a | b; endmodule\n"
_GOLD_AND = "module top(input a, b, output y); assign y = a & b; endmodule\n"

#: An equivalent pair that shares an internal wire name carrying the
#: opposite polarity: stage 1's cut-point refinement blacklists ``n1`` and
#: re-runs ``equiv_make`` (the issue #1353 shape).
_REFINE_GOLD = """\
module top(input clk, input rst, input a, input b, input c,
           output reg y, output reg z);
  (* keep *) wire n1;
  assign n1 = a & b;
  always @(posedge clk) begin
    if (rst) begin y <= 1'b0; z <= 1'b0; end
    else begin y <= n1 | c; z <= n1 & c; end
  end
endmodule
"""
_REFINE_GATE = _REFINE_GOLD.replace("assign n1 = a & b;", "assign n1 = ~(a & b);")
_REFINE_GATE = _REFINE_GATE.replace(
    "y <= n1 | c; z <= n1 & c;", "y <= (~n1) | c; z <= (~n1) & c;"
)


def _side(source: str, **extra) -> dict:
    return {"sources": [source], "top": "top", **extra}


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _request(directory: Path, gold: dict, gate: dict, **extra) -> str:
    return str(
        _write(
            directory / "request.json",
            json.dumps({"gold": gold, "gate": gate, **extra}),
        )
    )


def _lines(path) -> list[str]:
    return Path(path).read_text(encoding="utf-8").splitlines()


def _text(report: dict, key: str) -> str:
    return Path(report["artifacts"][key]).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# Every script writer
# --------------------------------------------------------------------------- #


def test_verilog_reads_quote_the_path_and_keep_the_flags():
    assert read_verilog_line("/pdk/a b/gate.v") == 'read_verilog "/pdk/a b/gate.v"'
    assert (
        read_verilog_line("/pdk/a b/gate.sv") == 'read_verilog -sv "/pdk/a b/gate.sv"'
    )
    assert read_verilog_line("/pdk/a b/gate.v", {"W": 3}, None, no_whitebox=True) == (
        'read_verilog -nowb -D W=3 "/pdk/a b/gate.v"'
    )
    side = {
        "sources": ["/pdk/gate sp.v", "/pdk/gate.sv"],
        "blackbox_verilog": ["/pdk/bb ox.v", "/pdk/bb.v"],
    }
    assert [*equiv_source_lines(side), *equiv_stub_lines(side)] == [
        'read_verilog -nowb "/pdk/gate sp.v"',
        "read_verilog -nowb -sv /pdk/gate.sv",
        "setattr -mod -unset whitebox =A:whitebox",
        'read_verilog -lib -nowb "/pdk/bb ox.v"',
        "read_verilog -lib -nowb /pdk/bb.v",
    ]


def test_side_prep_lines_quote_liberty_verilog_and_the_cut_design():
    cut = CutPlan({"instance": "u"}, "/run dir/cut il.il", "a" * 64)
    spaced = {
        "sources": ["/pdk/src sp/gate.v"],
        "liberty": "/pdk/a b/cells.lib",
        "liberty_fallback": "/pdk/c;ells.lib",
        "blackbox_verilog": ["/pdk/bb #1.v"],
        "blackbox_liberty": ["/pdk/macro lib.lib"],
        "opaque_cut": cut,
    }
    plain = {
        "sources": ["/pdk/gate.v"],
        "liberty": "/pdk/cells.lib",
        "liberty_fallback": "/pdk/fallback.lib",
        "blackbox_verilog": ["/pdk/bb.v"],
        "blackbox_liberty": ["/pdk/macro.lib"],
        "opaque_cut": CutPlan({"instance": "u"}, "/rundir/cut.il", "a" * 64),
    }

    def reads(side: dict) -> list[str]:
        side = {**side, "top": "top"}
        lines = equiv_yosys._side_prep_lines("gate", side, {}, extra_opt=True)
        return [line for line in lines if line.startswith("read_")]

    assert reads(spaced) == [
        'read_rtlil "/run dir/cut il.il"',
    ]
    assert reads(plain) == ["read_rtlil /rundir/cut.il"]
    del spaced["opaque_cut"], plain["opaque_cut"]
    assert reads(spaced) == [
        'read_liberty -ignore_miss_func "/pdk/a b/cells.lib"',
        'read_verilog -nowb "/pdk/src sp/gate.v"',
        'read_liberty -ignore_miss_func -ignore_redef "/pdk/c;ells.lib"',
        'read_verilog -lib -nowb "/pdk/bb #1.v"',
        'read_liberty -lib "/pdk/macro lib.lib"',
    ]
    assert reads(plain) == [
        "read_liberty -ignore_miss_func /pdk/cells.lib",
        "read_verilog -nowb /pdk/gate.v",
        "read_liberty -ignore_miss_func -ignore_redef /pdk/fallback.lib",
        "read_verilog -lib -nowb /pdk/bb.v",
        "read_liberty -lib /pdk/macro.lib",
    ]


def test_combinational_script_quotes_its_netlist_only_when_needed(tmp_path):
    def write(output_dir: Path) -> list[str]:
        output_dir.mkdir()
        equiv._write_script(
            script_path=str(output_dir / "equiv.ys"),
            gold=_side("/pdk/gold.v"),
            gate=_side("/pdk/gate.v"),
            port_map={},
            netlist_path=str(output_dir / "equiv_netlist.v"),
            sat_timeout_s=60,
        )
        return _lines(output_dir / "equiv.ys")

    spaced = write(tmp_path / "run dir")
    plain = write(tmp_path / "rundir")
    assert spaced[-5] == f'write_verilog -noattr "{tmp_path}/run dir/equiv_netlist.v"'
    assert plain[-5] == f"write_verilog -noattr {tmp_path}/rundir/equiv_netlist.v"
    assert spaced[:-5] == plain[:-5] and spaced[-4:] == plain[-4:]


@pytest.mark.parametrize("quoted", [True, False], ids=["quoted", "plain"])
def test_stage1_stage2_and_reset_scripts_spell_option_files_for_the_run(
    tmp_path, quoted
):
    output_dir = tmp_path / ("run dir" if quoted else "rundir")
    output_dir.mkdir()
    blacklist = str(output_dir / "equiv_seq_blacklist.txt")
    encfile = str(output_dir / "equiv_seq_fsm_encoding-7f.enc")
    netlist = str(output_dir / "equiv_seq_netlist.v")
    json_path = str(output_dir / "equiv_seq_reset_design.json")
    quoted_path = (lambda p: f'"{p}"') if quoted else (lambda p: p)
    for_engine = (lambda p: os.path.basename(p)) if quoted else (lambda p: p)

    _write_sequential_stage1_script(
        script_path=str(output_dir / "equiv_seq_stage1.ys"),
        gold=_side("/pdk/gold.v"),
        gate=_side("/pdk/gate.v"),
        port_map={},
        netlist_path=netlist,
        induction_depth=4,
        blacklist_path=blacklist,
        encfile=encfile,
    )
    assert _lines(output_dir / "equiv_seq_stage1.ys")[-7:] == [
        f"write_verilog -noattr {quoted_path(netlist)}",
        f"equiv_make -blacklist {for_engine(blacklist)} -encfile {for_engine(encfile)} "
        "gold gate equiv",
        "hierarchy -top equiv",
        "clk2fflogic",
        "equiv_simple -undef",
        "equiv_induct -undef -seq 4",
        "equiv_status",
    ]

    _write_sequential_stage2_script(
        script_path=str(output_dir / "equiv_seq_stage2.ys"),
        gold=_side("/pdk/gold.v"),
        gate=_side("/pdk/gate.v"),
        port_map={},
        ports={"a": "input"},
        bmc_depth=4,
        sat_timeout_s=60,
        encfile=encfile,
    )
    assert _lines(output_dir / "equiv_seq_stage2.ys")[-4] == (
        f"equiv_make -make_assert -encfile {for_engine(encfile)} gold gate equiv2"
    )

    context = _SequentialReportContext(
        engine="yosys-sequential",
        engine_version=None,
        yosys_binary="yosys",
        sim_backend="iverilog",
        gold=_side("/pdk/gold.v"),
        gate=_side("/pdk/gate.v"),
        port_map={},
        timeout_s=60.0,
        induction_depth=4,
        stage1_script_path="",
        stage1_log_path="",
        netlist_path=netlist,
        resume=None,
        pdk_liberty=None,
        encfile=encfile,
        output_dir=str(output_dir),
    )
    assert _analysis_lines(context, json_path, blacklist)[-1] == (
        f"write_json {quoted_path(json_path)}"
    )
    assert _analysis_lines(context, json_path, blacklist)[-3] == (
        f"equiv_make -make_assert -blacklist {for_engine(blacklist)} "
        f"-encfile {for_engine(encfile)} gold gate {RESET_MODULE}"
    )
    assert _proof_lines(json_path, ProofPlan([], {}, {}, [], [], {}), 4, 60)[0] == (
        f"read_json {quoted_path(json_path)}"
    )


def test_transition_scripts_quote_their_json_files(tmp_path):
    output_dir = tmp_path / "run dir"
    output_dir.mkdir()
    json_path = str(output_dir / "equiv_seq_transition_design.json")

    _write_analysis_script(
        str(output_dir / "analysis.ys"),
        gold=_side("/pdk/gold.v"),
        gate=_side("/pdk/gate.v"),
        port_map={},
        json_path=json_path,
    )
    _write_proof_script(
        str(output_dir / "proof.ys"), miter_path=json_path, sat_timeout_s=60
    )

    assert _lines(output_dir / "analysis.ys")[-1] == f'write_json "{json_path}"'
    assert _lines(output_dir / "proof.ys")[0] == f'read_json "{json_path}"'


def test_opaque_planning_lines_quote_their_work_files(tmp_path):
    work = tmp_path / "work dir"
    work.mkdir()
    dumps = (str(work / "plan_gold.json"), str(work / "plan_gold.il"))
    assert _dump_lines(dumps) == [
        f'write_json "{dumps[0]}"',
        f'write_rtlil "{dumps[1]}"',
    ]
    commands, logs = capture_declarations(
        [
            *equiv_source_lines(_side("/pdk/src sp/gate.v")),
            "read_liberty -lib /pdk/x.lib",
        ],
        str(work),
        "gold",
    )
    assert commands == [
        f'tee -q -o "{work}/gold_0.frontend.log" read_verilog -setattr '
        "klt_opaque_cut_verilog -ppdump -dump_ast1 -no_dump_ptr "
        '-nowb "/pdk/src sp/gate.v"',
        "setattr -mod -unset whitebox =A:whitebox",
        "read_liberty -lib /pdk/x.lib",
    ]
    assert logs == [work / "gold_0.frontend.log"]
    assert probe_reads(
        [
            'read_verilog -lib -nowb "/pdk/bb sp.v"',
            'read_verilog -sv -nowb "/pdk/-sv dir/gate.sv"',
            "read_liberty -lib /pdk/x.lib",
        ],
        [work / "gold_0.frontend.log", work / "gold_1.frontend.log"],
    ) == [
        f'read_verilog -nopp -defer -pwires -lib -nowb "{work}/gold_0.frontend.v"',
        f'read_verilog -nopp -defer -pwires -sv -nowb "{work}/gold_1.frontend.v"',
        "read_liberty -lib /pdk/x.lib",
    ]


# --------------------------------------------------------------------------- #
# Request validation and the run directory
# --------------------------------------------------------------------------- #


def test_option_files_are_named_for_the_working_directory(tmp_path):
    plain = str(tmp_path / "rundir" / "equiv_seq_blacklist.txt")
    spaced = str(tmp_path / "run dir" / "equiv_seq_blacklist.txt")
    assert option_file_name(plain) == plain
    assert option_file_name(spaced) == "equiv_seq_blacklist.txt"
    assert engine_run_kwargs(str(tmp_path / "rundir")) == {}
    assert engine_run_kwargs(str(tmp_path / "run dir")) == {
        "cwd": str(tmp_path / "run dir")
    }


@pytest.mark.parametrize(
    ("where", "message"),
    [
        ("request dir", "request directory '"),
        ("gold", "request.gold.sources entry '"),
        ("gate", "request.gate.sources entry '"),
        ("gate.liberty", "request.gate.liberty '"),
        ("gate.liberty_fallback", "request.gate.liberty_fallback '"),
        ("gate.blackbox_verilog", "request.gate.blackbox_verilog entry '"),
        ("gate.blackbox_liberty", "request.gate.blackbox_liberty entry '"),
    ],
)
def test_validate_engine_paths_refuses_a_path_yosys_cannot_write(
    tmp_path, where, message
):
    bad = str(tmp_path / 'req"dir')
    gold, gate = _side("/pdk/gold.v"), _side("/pdk/gate.v")
    request_dir = str(tmp_path)
    named = bad
    if where == "request dir":
        request_dir = bad
    elif where in ("gold", "gate"):
        (gold if where == "gold" else gate)["sources"] = [bad]
    else:
        field = where.split(".", 1)[1]
        gate[field] = [bad] if field.startswith("blackbox") else bad

    with pytest.raises(EquivError, match=message) as refused:
        validate_engine_paths(request_dir, gold, gate)

    assert named in str(refused.value)


def test_validate_engine_paths_reports_the_first_field_in_resolution_order(tmp_path):
    bad = str(tmp_path / 'a"b')
    side = {"sources": ["ok.v", bad], "liberty": bad}

    with pytest.raises(EquivError, match="request.gold.sources entry '"):
        validate_engine_paths(str(tmp_path), side, _side(bad))
    side["sources"] = ["ok.v"]
    with pytest.raises(EquivError, match="request.gold.liberty '"):
        validate_engine_paths(str(tmp_path), side, _side(bad))
    side["liberty"] = None
    with pytest.raises(EquivError, match="request.gate.sources entry '"):
        validate_engine_paths(str(tmp_path), side, _side(bad))


def test_validate_engine_paths_accepts_an_ordinary_request(tmp_path):
    competing = _write(tmp_path / "PDK[1]" / "cells.lib", _LIBERTY_AND)
    side = {
        "sources": [str(tmp_path / "gate.v")],
        "liberty": None,
        "liberty_fallback": str(competing),
        "blackbox_verilog": [str(tmp_path / "bb.v")],
        "blackbox_liberty": [],
    }
    _write(tmp_path / "gate.v", _GATE_AND_CELL)
    _write(tmp_path / "bb.v", _BLACKBOX)

    validate_engine_paths(str(tmp_path), _side(str(tmp_path / "gate.v")), side)

    _write(tmp_path / "PDK1" / "cells.lib", _LIBERTY_OR)
    with pytest.raises(EquivError, match="request.gate.liberty_fallback '") as refused:
        validate_engine_paths(str(tmp_path), _side(str(tmp_path / "gate.v")), side)
    assert str(tmp_path / "PDK1" / "cells.lib") in str(refused.value)


# --------------------------------------------------------------------------- #
# Native Yosys
# --------------------------------------------------------------------------- #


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
@pytest.mark.parametrize("directory", QUOTED_DIRS)
def test_a_quoted_request_directory_reads_like_a_plain_one(tmp_path, directory):
    plain = run_equiv(_cell_request(tmp_path / "plain"))
    assert plain["status"] == "equivalent", plain["diagnostics"]

    report = run_equiv(_cell_request(tmp_path / directory))

    assert report["status"] == "equivalent", report["diagnostics"]
    script = _text(report, "script_path")
    liberty = tmp_path / directory / "cells lib.lib"
    assert f'read_liberty -ignore_miss_func "{liberty}"\n' in script
    assert f'read_verilog -nowb "{tmp_path / directory / "gate sp.v"}"\n' in script
    assert f"Executing Liberty frontend: {liberty}\n" in _text(report, "log_path")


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
@pytest.mark.parametrize("char", ['"', "\n", "\r", "\\"])
@pytest.mark.parametrize("where", sorted(_UNWRITABLE))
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


_PATTERNS = {
    "request directory": ("request directory '", "", ""),
    "liberty": ("request.gate.liberty '", "PDK[1]/cells.lib", "PDK1/cells.lib"),
    "sources": ("request.gate.sources entry '", "a[1].v", "a1.v"),
    "blackbox_verilog": ("request.gate.blackbox_verilog entry '", "bb[1].v", "bb1.v"),
    "blackbox_liberty": (
        "request.gate.blackbox_liberty entry '",
        "PDK[1]/m.lib",
        "PDK1/m.lib",
    ),
}


@needs_yosys
@pytest.mark.parametrize("where", sorted(_PATTERNS))
def test_a_pattern_matching_another_file_is_refused_before_any_engine_run(
    tmp_path, monkeypatch, where
):
    launched = []
    for module in (equiv, equiv_sequential, equiv_opaque):
        monkeypatch.setattr(
            module, "_run_yosys_subprocess", lambda *a, **k: launched.append(a)
        )
    directory = (
        tmp_path / "req[1]" if where == "request directory" else tmp_path / "plain"
    )
    _write(tmp_path / "req1" / "cells.lib", _LIBERTY_AND)
    for name, text in {
        "gold.v": _GOLD_AND,
        "gate.v": _GATE_AND_CELL,
        "cells.lib": _LIBERTY_AND,
        "PDK[1]/cells.lib": _LIBERTY_AND,
        "PDK1/cells.lib": _LIBERTY_OR,
        "a[1].v": _GATE_AND_CELL,
        "a1.v": _GATE_OR,
        "bb[1].v": _BLACKBOX,
        "bb1.v": _BLACKBOX,
        "PDK[1]/m.lib": _LIBERTY_MACRO,
        "PDK1/m.lib": _LIBERTY_AND,
    }.items():
        _write(directory / name, text)
    message, intended, other = _PATTERNS[where]
    gate = {"sources": ["gate.v"], "top": "top", "liberty": "cells.lib"}
    named = str(directory)
    if where != "request directory":
        named = str(directory / intended)
        if where == "sources":
            gate["sources"] = [intended]
        else:
            gate[where] = [intended] if where.startswith("blackbox") else intended
    request = _request(directory, {"sources": ["gold.v"], "top": "top"}, gate)

    with pytest.raises(EquivError) as refused:
        run_equiv(request)

    text = str(refused.value)
    assert message in text and named in text
    assert "is a file name pattern Yosys expands" in text
    if other:
        assert f"also matches '{directory / other}'" in text
    assert launched == []


@needs_yosys
@pytest.mark.parametrize(
    ("directory", "liberty"),
    [("req[1]", "cells lib.lib"), ("plain", "PDK[1]/cells lib.lib")],
)
def test_a_pattern_matching_only_its_own_file_is_read(tmp_path, directory, liberty):
    _write(tmp_path / directory / "PDK[1]" / "cells lib.lib", _LIBERTY_AND)
    report = run_equiv(_cell_request(tmp_path / directory, liberty=liberty))

    assert report["status"] == "equivalent", report["diagnostics"]
    assert f"Executing Liberty frontend: {tmp_path / directory / liberty}\n" in _text(
        report, "log_path"
    )


@needs_yosys
def test_stage1_refinement_names_its_blacklist_for_the_run_directory(
    tmp_path, monkeypatch
):
    seen = []
    real = equiv_yosys.run_in_group

    def spying(argv, **kwargs):
        seen.append(kwargs.get("cwd"))
        return real(argv, **kwargs)

    monkeypatch.setattr(equiv_yosys, "run_in_group", spying)
    requests = {}
    for directory in ("plain", "run dir"):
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
    spaced = run_equiv(requests["run dir"])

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
    assert plain_cwds and set(plain_cwds) == {None}
    run_dir = spaced["artifacts"]["attempt_dir"]
    assert run_dir.startswith(str(tmp_path / "run dir"))
    assert set(seen[len(plain_cwds) :]) == {run_dir}
    script = _text(spaced, "script_path")
    assert f'write_verilog -noattr "{run_dir}/equiv_seq_netlist.v"\n' in script
    assert "\nequiv_make -blacklist equiv_seq_blacklist.txt gold gate equiv\n" in script
    assert _text(spaced, "stage1_blacklist_path") == "n1\n"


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
    assert (
        (attempt / PROOF_SCRIPT)
        .read_text(encoding="utf-8")
        .startswith(f'read_json "{design}"\n')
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
def test_an_opaque_cut_in_a_quoted_directory(tmp_path):
    (tmp_path / "cut dir").mkdir()
    request = _parameterized_request(
        tmp_path / "cut dir", "", "#(.W(4), .MODE(0), .INIT(5))"
    )

    report = run_equiv(request)

    assert report["status"] == "equivalent", report["diagnostics"]
