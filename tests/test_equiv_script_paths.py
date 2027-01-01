"""Script writer and path validation tests for Yosys file names (issue #10258)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_yosys
from klayout_tools._verilog_params import (
    equiv_source_lines,
    equiv_stub_lines,
    read_verilog_line,
)
from klayout_tools.equiv import EquivError
from klayout_tools.equiv_aux import ProofInputs
from klayout_tools.equiv_counterexample import _write_sequential_stage2_script
from klayout_tools.equiv_fsm_design import MODULE as RESET_MODULE
from klayout_tools.equiv_fsm_design import ProofPlan
from klayout_tools.equiv_fsm_reset import (
    _analysis_lines,
    _proof_lines,
)
from klayout_tools.equiv_opaque import CutPlan
from klayout_tools.equiv_opaque_scripts import dump_lines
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
_BLACKBOX = "(* blackbox *)\nmodule macro (input a, output y);\nendmodule\n"
_GATE_AND_CELL = """\
module top (input wire a, input wire b, output wire y);
  mini__and2 u_and (.A(a), .B(b), .X(y));
endmodule
"""


def _side(source: str, **extra) -> dict:
    return {"sources": [source], "top": "top", **extra}


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _lines(path) -> list[str]:
    return Path(path).read_text(encoding="utf-8").splitlines()


# --------------------------------------------------------------------------- #
# Every script writer
# --------------------------------------------------------------------------- #


def test_verilog_reads_quote_the_path_and_keep_the_flags():
    assert read_verilog_line("/pdk/a b/gate.v", literal=True) == (
        'read_verilog "/pdk/a b/gate.v"'
    )
    assert (
        read_verilog_line("/pdk/a b/gate.sv", literal=True)
        == 'read_verilog -sv "/pdk/a b/gate.sv"'
    )
    assert read_verilog_line(
        "/pdk/a b/gate.v", {"W": 3}, no_whitebox=True, literal=True
    ) == ('read_verilog -nowb -D W=3 "/pdk/a b/gate.v"')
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
    pair_design = str(output_dir / "equiv_seq_pair.json")
    assert _lines(output_dir / "equiv_seq_stage1.ys")[-12:] == [
        "select gold gate",
        f"write_json -selected {quoted_path(pair_design)}",
        "select -clear",
        f"write_verilog -noattr {quoted_path(netlist)}",
        f"equiv_make -blacklist {for_engine(blacklist)} -encfile {for_engine(encfile)} "
        "gold gate equiv",
        "hierarchy -top equiv",
        "setattr -set klt_source_eqx 1 t:$eqx",
        "clk2fflogic",
        "chtype -map $eqx $eq t:$eqx a:klt_source_eqx %d",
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

    gold = _side(str(_write(tmp_path / "gold.v", _GATE_AND_CELL)))
    gate = _side(str(_write(tmp_path / "gate.v", _GATE_AND_CELL)))
    context = _SequentialReportContext(
        engine="yosys-sequential",
        engine_version=None,
        yosys_binary="yosys",
        sim_backend="iverilog",
        gold=gold,
        gate=gate,
        port_map={},
        timeout_s=60.0,
        induction_depth=4,
        stage1_script_path="",
        stage1_log_path="",
        netlist_path=netlist,
        resume=None,
        pdk_liberty=None,
        inputs=ProofInputs.capture(gold, gate, scratch_dir=str(output_dir)),
        encfile=encfile,
        output_dir=str(output_dir),
    )
    analysis = _analysis_lines(context, json_path, blacklist)
    assert f"write_json {quoted_path(json_path)}" in analysis
    assert (
        f"equiv_make -make_assert -blacklist {for_engine(blacklist)} "
        f"-encfile {for_engine(encfile)} gold gate {RESET_MODULE}"
    ) in analysis
    plan = ProofPlan(signals=[], resets={}, reset_nets={}, faithful=[], implied_nets={})
    assert f"read_json {quoted_path(json_path)}" in _proof_lines(json_path, plan, 4, 60)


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
    assert dump_lines(dumps) == [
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
    assert engine_run_kwargs(None) == {}
    assert engine_run_kwargs(plain) == {}
    assert engine_run_kwargs(spaced) == {"cwd": str(tmp_path / "run dir")}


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
    library = _write(tmp_path / "lib cells" / "cells.lib", _LIBERTY_AND)
    side = {
        "sources": [str(tmp_path / "gate.v")],
        "liberty": None,
        "liberty_fallback": str(library),
        "blackbox_verilog": [str(tmp_path / "bb.v")],
        "blackbox_liberty": [],
    }
    _write(tmp_path / "gate.v", _GATE_AND_CELL)
    _write(tmp_path / "bb.v", _BLACKBOX)

    validate_engine_paths(str(tmp_path), _side(str(tmp_path / "gate.v")), side)
