"""What the ``klt equiv`` opaque cut must refuse or notice at its boundary
(issue #10869): stale or shared proof artifacts, bit numbering, inputs that
float, names supplied by ``port_map`` and an explicit ``null``.

Fixtures are those of ``tests/test_equiv_opaque_cut.py``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_opaque, equiv_seq_stage1, equiv_sequential
from klayout_tools.equiv_opaque_pins import pin_states
from klayout_tools.equiv_opaque_sources import PlanningInputs
from test_equiv_opaque_cut import (
    _SEQ,
    _commit,
    _request,
    _stage1_script,
    needs_yosys,
)
from test_synthesize_equiv_gate import _write

_HEADER_MACRO = """\
`include "width.vh"
(* blackbox *) module sram_256x32(input [`AW-1:0] A, input clk,
                                  output [3:0] Q); endmodule
"""


def _assert_refused(tmp_path: Path, request: str, message: str) -> None:
    with pytest.raises(equiv.EquivError, match=message):
        equiv.run_equiv(request)
    assert not _stage1_script(tmp_path).exists()


def _wired(tmp_path: Path, gold: str, gate: str, **kwargs) -> str:
    """The sequential fixture with a different expression on ``.A`` per side."""
    assert ".A(r)" in _SEQ
    return _request(
        tmp_path,
        rtl=_SEQ.replace(".A(r)", f".A({gold})"),
        gate_rtl=_SEQ.replace(".A(r)", f".A({gate})"),
        opaque_cut="u_sram",
        **kwargs,
    )


@needs_yosys
def test_resume_discards_a_record_when_a_header_widens_a_pin(tmp_path):
    request = _wired(tmp_path, "r", "{~r[3:1], r[0]}")
    for label in ("gold", "gate"):
        _write(tmp_path / f"{label}_bb.v", _HEADER_MACRO)
    header = tmp_path / "width.vh"
    _write(header, "`define AW 1\n")
    narrow = equiv.run_equiv(request, resume=True)
    assert narrow["status"] == "equivalent"
    assert equiv.run_equiv(request, resume=True)["resume"]["resumed_stage"] == 1

    _write(header, "`define AW 4\n")
    widened = equiv.run_equiv(request, resume=True)

    assert widened["resume"]["resumed_stage"] == 0
    assert widened["status"] == "counterexample"


@needs_yosys
@pytest.mark.parametrize("cut", [True, False], ids=["opaque", "ordinary"])
def test_another_run_cannot_replace_the_stage1_script_or_poison_resume(
    tmp_path, monkeypatch, cut
):
    broken = _wired(tmp_path, "r", "~r", name="broken.json")
    document = json.loads(Path(broken).read_text())
    document["gate"] = document["gold"]
    if not cut:
        del document["opaque_cut"]
        _write(
            tmp_path / "ordinary.v",
            _SEQ.replace(
                "sram_256x32 u_sram (.A(r), .clk(clk), .Q(q));", "assign q = r;"
            ),
        )
        for label in ("gold", "gate"):
            document[label] = {"top": "seq", "sources": ["ordinary.v"]}
    other = _write(tmp_path / "same.json", json.dumps(document))
    run_yosys = equiv_sequential._run_yosys_subprocess
    overlaps = []

    def run_other_before_reading_script(script_path, *args):
        if not overlaps:
            overlaps.append(
                subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        "from klayout_tools import equiv_artifacts; "
                        "from klayout_tools.cli import main; "
                        "equiv_artifacts.LOCK_WAIT_S = 0; raise SystemExit(main())",
                        "equiv",
                        other,
                        "--format",
                        "json",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
            )
        return run_yosys(script_path, *args)

    monkeypatch.setattr(
        equiv_sequential, "_run_yosys_subprocess", run_other_before_reading_script
    )

    assert equiv.run_equiv(broken)["status"] == "counterexample"
    [overlap] = overlaps
    assert overlap.returncode == 1
    assert json.loads(overlap.stderr)["error"]["code"] == "outdir_locked"

    resumed = equiv.run_equiv(broken, resume=True)
    assert resumed["status"] == "counterexample"
    assert resumed["resume"]["resumed_stage"] == 1
    assert equiv.run_equiv(other)["status"] == "equivalent"


@needs_yosys
def test_interrupted_cut_preserves_only_the_matching_checkpoint(tmp_path, monkeypatch):
    request = _wired(tmp_path, "r", "r")
    assert equiv.run_equiv(request)["status"] == "equivalent"
    document = json.loads(Path(request).read_text())
    _write(tmp_path / "next.v", _SEQ.replace("r <= d;", "r <= ~d;"))
    document["gate"]["sources"] = ["next.v"]
    replacement = _write(tmp_path / "next.json", json.dumps(document))

    def interrupt(*args):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(equiv_seq_stage1, "write_stage_record", interrupt)
        with pytest.raises(KeyboardInterrupt):
            equiv.run_equiv(replacement)

    resumed = equiv.run_equiv(request, resume=True)
    assert resumed["status"] == "equivalent"
    assert resumed["resume"]["resumed_stage"] == 1

    changed = equiv.run_equiv(replacement, resume=True)
    assert changed["resume"]["resumed_stage"] == 0
    assert changed["status"] == "counterexample"
    assert any(
        d["code"] == "resume_stage_record_discarded" for d in changed["diagnostics"]
    )


@needs_yosys
@pytest.mark.parametrize(
    "drive",
    [
        "assign q = clk ? VALUE : 4'bzzzz;",
        "assign q = VALUE;",
        "assign q = 4'b0000;",
        "assign q[0] = q[1];",
    ],
    ids=["complementary-tristate", "top-input", "constant", "shorted-output-bits"],
)
def test_a_macro_output_must_be_the_only_driver(tmp_path, drive):
    rtl = _SEQ.replace("wire [3:0] q;", f"wire [3:0] q; {drive}")
    request = _request(
        tmp_path,
        rtl=rtl.replace("VALUE", "d"),
        gate_rtl=rtl.replace("VALUE", "~d"),
        opaque_cut="u_sram",
    )
    _assert_refused(tmp_path, request, "output 'Q' bit 0.*gold.*driver")


@needs_yosys
@pytest.mark.parametrize(
    ("gold", "gate"),
    [
        ("d[0] ? r : 4'b0000", "d[0] ? r : 4'bxxxx"),
        ("(d[0] ? r : 4'b0000) ^ 4'd1", "(d[0] ? r : 4'bxxxx) ^ 4'd1"),
        ("d[0] ? r : 4'bxxxx", "d[0] ? r : 4'bxxxx"),
    ],
    ids=["mux", "behind-xor", "both-sides"],
)
def test_logic_cannot_hide_an_unknown_macro_input(tmp_path, gold, gate):
    request = _wired(tmp_path, gold, gate)
    _assert_refused(tmp_path, request, "input 'A' bit 0.*unknown 'x'")


@needs_yosys
def test_a_flop_cannot_hide_an_unknown_macro_input(tmp_path):
    request = _request(
        tmp_path,
        gate_rtl=_SEQ.replace("r <= d;", "r <= d[0] ? d : 4'bxxxx;"),
        opaque_cut="u_sram",
    )
    _assert_refused(tmp_path, request, "input 'A' bit 0.*gate.*unknown 'x'")


@needs_yosys
def test_the_proof_design_digest_does_not_depend_on_the_directory(tmp_path):
    # `+` leaves generated names carrying the source path in the design.
    names = []
    for folder in ("first", "second/nested"):
        root = tmp_path / folder
        root.mkdir(parents=True)
        run = equiv.run_equiv(_wired(root, "r + 4'd1", "r + 4'd1"))
        attempt = Path(run["artifacts"]["attempt_dir"])
        script = (attempt / "equiv_seq_stage1.ys").read_text()
        designs = sorted(attempt.glob("*.il"))
        for design in designs:
            assert ("_stored_" in design.name) != (f"read_rtlil {design}" in script)
            assert (
                root / ".klt" / "equiv" / design.name
            ).read_bytes() == design.read_bytes()
        names.append([p.name for p in designs])

    assert names[0] == names[1]
    assert len(names[0]) == 4


@needs_yosys
@pytest.mark.parametrize(
    "stub",
    ["[0:3] A", "[4:1] A"],
    ids=["ascending", "offset"],
)
def test_a_differently_numbered_port_is_rejected(tmp_path, stub):
    macro = "(* blackbox *) module sram_256x32({}, input clk, output [3:0] Q);\n"
    request = _request(tmp_path, opaque_cut="u_sram")
    for label, port in (("gold", "[3:0] A"), ("gate", stub)):
        _write(
            tmp_path / f"{label}_bb.v", macro.format(f"input {port}") + "endmodule\n"
        )

    _assert_refused(tmp_path, request, "port 'A' numbers its bits differently")


@needs_yosys
@pytest.mark.parametrize(
    "expression",
    [
        "d[0] ? r : 4'bzzzz",
        "(d[0] ? r : 4'bzzzz) ^ 4'd1",
        "~(d[0] ? r : 4'bzzzz)",
    ],
    ids=["mux", "behind-xor", "behind-not"],
)
@pytest.mark.parametrize("both", [False, True], ids=["gold-only", "both"])
def test_a_conditionally_floating_input_is_rejected(tmp_path, expression, both):
    request = _wired(tmp_path, expression, expression if both else "r")

    _assert_refused(tmp_path, request, "input 'A' bit 0 is fed on gold through")


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ({"type": "$tribuf", "connections": {"A": [2], "EN": [3], "Y": [4]}}, True),
        ({"type": "$not", "connections": {"A": [9], "Y": [4]}}, True),
        ({"type": "$not", "connections": {"A": [2], "Y": [4]}}, False),
        ({"type": "bb", "connections": {"A": [9], "Y": [4]}}, False),
        ({"type": "$mux", "connections": {"A": ["z"], "B": [2], "Y": [4]}}, True),
    ],
    ids=["tristate", "undriven", "driven", "another-macro", "z-arm"],
)
def test_the_drive_cone_of_a_pin(cell, expected):
    cell["port_directions"] = {
        name: "output" if name == "Y" else "input" for name in cell["connections"]
    }
    top = {
        "ports": {"i": {"direction": "input", "bits": [2, 3]}},
        "cells": {"g": cell},
    }

    pins = pin_states(top, {"A": [4]}, {"A": 1}, frozenset({"bb"}))

    assert pins == {"A": ("floating" if expected else "driven",)}


@needs_yosys
@pytest.mark.parametrize(
    "port_map", [{"other": "u_sram"}, {"d": "nothing"}], ids=["cell", "no-such-port"]
)
def test_port_map_cannot_supply_a_missing_instance(tmp_path, port_map):
    request = _request(
        tmp_path,
        gate_rtl=_SEQ.replace("u_sram (", "other ("),
        opaque_cut="u_sram",
        port_map=port_map,
    )

    _assert_refused(tmp_path, request, "port_map names .* not a top-level port")


@needs_yosys
@pytest.mark.parametrize("directory", ["plain", "cut dir"])
def test_port_map_still_renames_a_top_level_port(tmp_path_factory, directory):
    cut_dir = tmp_path_factory.mktemp(directory)
    gate = _SEQ.replace("[3:0] d,", "[3:0] din,").replace("r <= d;", "r <= din;")
    request = _request(
        cut_dir, gate_rtl=gate, opaque_cut="u_sram", port_map={"din": "d"}
    )
    assert equiv.run_equiv(request)["status"] == "equivalent"


@needs_yosys
def test_an_explicit_null_selection_is_rejected_and_reads_as_drift(tmp_path):
    report = _commit(tmp_path, equiv.run_equiv(_request(tmp_path)))
    request = _request(tmp_path, name="null.json")
    document = json.loads(Path(request).read_text(encoding="utf-8"))
    document["opaque_cut"] = None
    _write(Path(request), json.dumps(document))

    checks = equiv_opaque.opaque_cut_checks({}, document)
    assert [check["match"] for check in checks] == [False, False]
    assert equiv.check_equiv_report(report, request)["status"] == "drifted"
    with pytest.raises(equiv.EquivError, match="request.opaque_cut must be"):
        equiv.run_equiv(request)


@needs_yosys
@pytest.mark.parametrize("write", [False, True], ids=["initializer", "clocked-write"])
@pytest.mark.parametrize("registers", [False, True], ids=["memory", "registers"])
def test_a_memory_cannot_hide_a_floating_macro_input(tmp_path, write, registers):
    contents = "initial begin lut[0] = VALUE; lut[1] = 4'ha; end"
    if write:
        contents = "always @(posedge clk) if (d[1]) lut[d[2]] <= VALUE;"
    elif registers:
        contents += " always @(posedge clk) if (d[1]) lut[d[2]] <= d;"
    attr = "(* mem2reg *) " if registers else ""
    rtl = _SEQ.replace(
        "wire [3:0] q;", f"wire [3:0] q; {attr}reg [3:0] lut[0:1]; {contents}"
    )
    rtl = rtl.replace(".A(r)", ".A(lut[d[0]])")
    gate = rtl.replace("VALUE", "4'b0000")
    request = _request(
        tmp_path,
        rtl=rtl.replace("VALUE", "4'bzzzz"),
        gate_rtl=gate,
        opaque_cut="u_sram",
    )
    _assert_refused(tmp_path, request, "input 'A' bit 0 is fed on gold through")

    # Initialize both words and use a mux with two explicit branches. The
    # negative cases above still exercise the dynamic memory read and write.
    defined = gate.replace("lut[d[0]]", "d[0] ? lut[1] : lut[0]")
    if write:
        defined = defined.replace(
            "always @(posedge clk) if (d[1]) lut[d[2]]",
            "initial begin lut[0] = 4'ha; lut[1] = 4'hb; end "
            "always @(posedge clk) if (d[1]) lut[0]",
        )
    control = _request(tmp_path, rtl=defined, opaque_cut="u_sram")
    assert equiv.run_equiv(control)["status"] == "equivalent"


@needs_yosys
@pytest.mark.parametrize("port", ["A", "Q"])
@pytest.mark.parametrize("typedef", [False, True], ids=["packed", "typedef"])
def test_multidimensional_macro_pins_are_refused(tmp_path, port, typedef):
    request = _request(tmp_path, opaque_cut="u_sram")
    document = json.loads(Path(request).read_text())
    for label, layout in (("gold", "[1:0][1:0]"), ("gate", "[0:1][1:0]")):
        source = (tmp_path / f"{label}_bb.v").read_text()
        if typedef:
            source = f"typedef logic {layout} pins_t;\n" + source.replace(
                f"wire [3:0] {port}", f"pins_t {port}"
            )
        else:
            source = source.replace(f"[3:0] {port}", f"{layout} {port}")
        _write(tmp_path / f"{label}.sv", source + _SEQ)
        document[label] = {"top": "seq", "sources": [f"{label}.sv"]}
    _write(Path(request), json.dumps(document))
    _assert_refused(tmp_path, request, f"port '{port}'.*layout")


@needs_yosys
@pytest.mark.parametrize(
    "restore", [False, True], ids=["replaced", "temporarily-retargeted"]
)
def test_parameter_probe_uses_the_header_revision_that_built_the_cut(
    tmp_path, monkeypatch, restore
):
    request = _request(tmp_path, opaque_cut="u_sram")
    document = json.loads(Path(request).read_text())
    header = tmp_path / "revision.vh"
    if restore:
        initial = tmp_path / "initial.vh"
        _write(initial, "`define REV 0\n")
        header.symlink_to(initial)
    else:
        _write(header, "`define REV 0\n")
    _write(tmp_path / "params.vh", '`include "revision.vh"\n')
    for label, rhs in (("gold", "`REV"), ("gate", "1")):
        stub = (
            (tmp_path / f"{label}_bb.v")
            .read_text()
            .replace(
                "module sram_256x32 (",
                f"module sram_256x32 #(parameter MODE = {rhs}) (",
            )
        )
        assert "parameter MODE" in stub
        rtl = _SEQ if label == "gate" else _SEQ.replace(".A(r)", ".A(`REV ? ~r : r)")
        _write(tmp_path / f"{label}.v", '`include "params.vh"\n' + stub + rtl)
        document[label].pop("blackbox_verilog")
    _write(Path(request), json.dumps(document))
    run_plan = equiv_opaque._run_plan

    def edit_before_probe(lines, name, output_dir, timeout_s, binary):
        if name != equiv_opaque._PROBE_NAME:
            return run_plan(lines, name, output_dir, timeout_s, binary)
        try:
            replacement = tmp_path / "next.vh"
            _write(replacement, "`define REV 1\n")
            replacement.replace(header)
            return run_plan(lines, name, output_dir, timeout_s, binary)
        finally:
            if restore:
                # A post-probe stat sees the original inode again. The probe
                # must still have derived MODE from the captured compilation unit.
                link = tmp_path / "restored-link"
                link.symlink_to(initial)
                link.replace(header)

    derived = "parameter 'MODE'.*0 on gold but 1 on gate"
    _assert_refused(tmp_path, request, derived)
    monkeypatch.setattr(equiv_opaque, "_run_plan", edit_before_probe)
    # A link retargeted and restored is refused, like a replaced file.
    _assert_refused(tmp_path, request, "revision.vh.*changed during planning")
    if restore:  # Unchecked, the probe still reads MODE from the captured unit.
        with monkeypatch.context() as unchecked:
            unchecked.setattr(PlanningInputs, "verify", lambda *args: True)
            _assert_refused(tmp_path, request, derived)
    monkeypatch.setattr(equiv_opaque, "_run_plan", run_plan)
    _write(header, "`define REV 1\n")
    assert equiv.run_equiv(request)["status"] == "counterexample"


@needs_yosys
def test_a_liberty_macro_uses_its_liberty_port_declarations(tmp_path):
    from test_equiv_declared_modules import _MINI_LIBERTY

    rtl = """module seq(input clk, input d, output y);
      mini__and2 u_cell(.A(clk), .B(d), .X(y)); endmodule"""
    request = _request(tmp_path, rtl=rtl, opaque_cut="u_cell")
    doc = json.loads(Path(request).read_text())
    _write(tmp_path / "cells.lib", _MINI_LIBERTY)
    for label in ("gold", "gate"):
        del doc[label]["blackbox_verilog"]
        doc[label]["blackbox_liberty"] = ["cells.lib"]
    _write(Path(request), json.dumps(doc))
    assert equiv.run_equiv(request)["status"] == "equivalent"


@needs_yosys
def test_a_syntax_error_in_a_cut_source_retains_the_frontend_error(tmp_path):
    request = _request(tmp_path, rtl="module seq(;", opaque_cut="u_sram")
    _assert_refused(tmp_path, request, r"gold\.v:1: ERROR: syntax error")


@needs_yosys
@pytest.mark.parametrize("artifact", ["source", "ports", "dependencies"])
def test_incomplete_frontend_evidence_stops_the_cut(tmp_path, monkeypatch, artifact):
    run_plan = equiv_opaque._run_plan

    def incomplete(lines, name, output_dir, timeout_s, binary):
        elapsed = run_plan(lines, name, output_dir, timeout_s, binary)
        if name == equiv_opaque._PLAN_NAME:
            work = Path(output_dir)
            if artifact == "dependencies":
                _write(work / f"{name}.ys.d", "incomplete\n")
            else:
                stub = work / "gold_1.frontend.log"
                dump = stub.read_text()
                if artifact == "source":
                    dump = dump.replace("-- END OF DUMP --", "")
                else:
                    dump = dump.replace("str='\\A' input", "str='\\missing' input")
                _write(stub, dump)
        return elapsed

    monkeypatch.setattr(equiv_opaque, "_run_plan", incomplete)
    messages = {
        "source": "cannot isolate the preprocessed source",
        "ports": "cannot establish port 'A' layout",
        "dependencies": "malformed Yosys input dependencies",
    }
    _assert_refused(
        tmp_path, _request(tmp_path, opaque_cut="u_sram"), messages[artifact]
    )
