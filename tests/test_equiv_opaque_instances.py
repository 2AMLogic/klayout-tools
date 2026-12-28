"""A declared blackbox instance is never dropped silently (issue #10887).

``opt_clean`` in the shared side preparation removed an instance of a declared
blackbox whose outputs nothing read, and ``yosys-sequential`` never compared a
surviving one: both engines answered ``"equivalent"`` for a pair that differs
at the macro or where one side lacks it. Both now elaborate each side before
any proof is built, and any unselected declared instance ends the run
``"inconclusive"`` naming it.

Live-Yosys regressions for the reported cases on both engines, with the
instance plain and ``(* keep *)``. The design-JSON walk the check is built on
is tested without Yosys in ``tests/test_equiv_opaque_walk.py``.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_sequential, equiv_yosys
from test_synthesize_equiv_gate import _write, _write_request

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed"
)

ENGINES = ("yosys", "yosys-sequential")

_BLACKBOX = """\
(* blackbox *)
module mac #(
  parameter W = 4, parameter MODE = 0
)(
  input clk, input [W-1:0] A, output [3:0] Q
);
endmodule
(* blackbox *)
module monitor(input clk, input [3:0] A);
endmodule
"""

_BLACKBOX_LIBERTY = """\
library (maclib) {
  cell (macro) {
    area : 1.0;
    pin (A) { direction : input; }
    pin (Q) { direction : output; }
  }
}
"""

# The side that has no instance at all.
_MISSING = "module t(input [3:0] d, output [3:0] o); assign o = d; endmodule\n"


def _unused(attribute: str, a: str = "d") -> str:
    """A top whose macro output nothing reads."""
    return (
        "module t(input [3:0] d, output [3:0] o);\n"
        "  wire [3:0] q;\n"
        f"  {attribute}mac u_m(.clk(d[0]), .A({a}), .Q(q));\n"
        "  assign o = d;\n"
        "endmodule\n"
    )


def _used(attribute: str, a: str = "d") -> str:
    """A top whose output is the macro output."""
    return (
        "module t(input [3:0] d, output [3:0] o);\n"
        "  wire [3:0] q;\n"
        f"  {attribute}mac u_m(.clk(d[0]), .A({a}), .Q(q));\n"
        "  assign o = q;\n"
        "endmodule\n"
    )


def _input_only(attribute: str) -> str:
    return (
        "module t(input [3:0] d, output [3:0] o);\n"
        f"  {attribute}monitor u_mon(.clk(d[0]), .A(d));\n"
        "  assign o = d;\n"
        "endmodule\n"
    )


def _nested(attribute: str) -> str:
    return (
        "module sub(input [3:0] a);\n"
        "  wire [3:0] q;\n"
        f"  {attribute}mac u_m(.clk(a[0]), .A(a), .Q(q));\n"
        "endmodule\n"
        "module t(input [3:0] d, output [3:0] o);\n"
        "  sub u_sub(.a(d));\n"
        "  assign o = d;\n"
        "endmodule\n"
    )


def _flop(a: str, attribute: str = "") -> str:
    return (
        "module t(input clk, input [7:0] d, output reg [3:0] o);\n"
        "  wire [3:0] q;\n"
        f"  {attribute}mac #(.MODE(0)) u_m(.clk(clk), .A({a}), .Q(q));\n"
        "  always @(posedge clk) o <= d[3:0];\n"
        "endmodule\n"
    )


# ``(gold, gate, expected)``, the builders taking the instance attribute and
# ``expected`` listing ``(side, instance, module)`` for each side that has one.
_CASES = {
    "inputs-differ": (
        _unused,
        lambda a: _unused(a, "~d"),
        [("gold", "u_m", "mac"), ("gate", "u_m", "mac")],
    ),
    "missing-from-gate": (_unused, lambda a: _MISSING, [("gold", "u_m", "mac")]),
    "missing-from-gold": (lambda a: _MISSING, _unused, [("gate", "u_m", "mac")]),
    "input-only-macro": (
        _input_only,
        lambda a: _MISSING,
        [("gold", "u_mon", "monitor")],
    ),
    "used-output-inputs-differ": (
        _used,
        lambda a: _used(a, "~d"),
        [("gold", "u_m", "mac"), ("gate", "u_m", "mac")],
    ),
    "nested": (_nested, lambda a: _MISSING, [("gold", "u_sub.u_m", "mac")]),
}


def _run(
    tmp_path, gold, gate, engine, *, liberty=None, stubs=_BLACKBOX, **kwargs
) -> dict:
    _write(tmp_path / "bb.v", stubs)
    _write(tmp_path / "gold.v", gold)
    _write(tmp_path / "gate.v", gate)
    declared = (
        {"blackbox_liberty": [liberty]} if liberty else {"blackbox_verilog": ["bb.v"]}
    )
    request = {
        "gold": {"sources": ["gold.v"], "top": "t", **declared},
        "gate": {"sources": ["gate.v"], "top": "t", **declared},
        "engine": engine,
    }
    return equiv.run_equiv(_write_request(tmp_path / "eq.json", request), **kwargs)


# --- live Yosys: the reported cases, both engines ----------------------------


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("attribute", ["", "(* keep *) "], ids=["plain", "keep"])
@pytest.mark.parametrize("case", list(_CASES))
def test_difference_at_a_declared_blackbox_is_inconclusive(
    tmp_path, engine, attribute, case
):
    gold, gate, expected = _CASES[case]

    report = _run(tmp_path, gold(attribute), gate(attribute), engine)

    assert report["status"] == "inconclusive"
    assert report["counterexample"] is None
    opaque = [d for d in report["diagnostics"] if d["code"] == "opaque_cell_unprovable"]
    for diagnostic, (side, instance, module) in zip(opaque, expected, strict=True):
        message = diagnostic["message"]
        assert f"cell '{side}.{instance}' instantiates '{module}'" in message
        other = "gate" if side == "gold" else "gold"
        alone = all(named != other for named, _, _ in expected)
        assert (f"{other} instantiates no declared blackbox" in message) is alone
        assert "yosys-sequential with opaque_cut" in message


@needs_yosys
@pytest.mark.parametrize("attribute", ["", "(* keep *) "], ids=["plain", "keep"])
@pytest.mark.parametrize("a", ["d[3:0]", "~d[3:0]"])
def test_flop_design_with_a_differing_macro_input_is_inconclusive(
    tmp_path, a, attribute
):
    report = _run(tmp_path, _flop("d[3:0]"), _flop(a, attribute), "yosys-sequential")

    assert report["status"] == "inconclusive"
    assert "cell 'gold.u_m' instantiates 'mac'" in report["diagnostics"][0]["message"]


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(
    "attribute",
    ["whitebox", "lib_whitebox", 'blackbox="true"', "blackbox=0"],
    ids=["whitebox", "lib-whitebox", "blackbox-string", "blackbox-zero"],
)
@pytest.mark.parametrize(
    ("gold", "gate"),
    [(_used(""), _used("", "~d")), (_unused(""), _MISSING)],
    ids=["used-output-inputs-differ", "missing-from-gate"],
)
def test_every_form_of_declared_stub_is_inconclusive(
    tmp_path, engine, attribute, gold, gate
):
    stubs = _BLACKBOX.replace("(* blackbox *)", f"(* {attribute} *)")

    report = _run(tmp_path, gold, gate, engine, stubs=stubs)

    assert report["status"] == "inconclusive"
    assert "cell 'gold.u_m' instantiates 'mac'" in report["diagnostics"][0]["message"]


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_blackbox_liberty_instance_is_inconclusive(tmp_path, engine):
    _write(tmp_path / "macro.lib", _BLACKBOX_LIBERTY)
    gold = (
        "module t(input [3:0] d, output [3:0] o);\n"
        "  wire q;\n"
        "  macro u_c(.A(d[0]), .Q(q));\n"
        "  assign o = d;\n"
        "endmodule\n"
    )

    report = _run(tmp_path, gold, _MISSING, engine, liberty="macro.lib")

    assert report["status"] == "inconclusive"
    [diagnostic] = [
        d for d in report["diagnostics"] if d["code"] == "opaque_cell_unprovable"
    ]
    assert "cell 'gold.u_c' instantiates 'macro'" in diagnostic["message"]


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("rtl", [_unused(""), _used("")], ids=["unused", "used"])
def test_identical_sides_still_cannot_prove_through_an_instance(tmp_path, engine, rtl):
    report = _run(tmp_path, rtl, rtl, engine)

    assert report["status"] == "inconclusive"
    assert "cell 'gold.u_m' instantiates 'mac'" in report["diagnostics"][0]["message"]
    assert "cell 'gate.u_m' instantiates 'mac'" in report["diagnostics"][1]["message"]


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_a_stop_reports_the_check_not_an_unwritten_proof(tmp_path, engine):
    report = _run(tmp_path, _unused(""), _MISSING, engine)

    artifacts = report["artifacts"]
    script = Path(artifacts["script_path"]).read_text(encoding="utf-8")
    assert "write_json" in script
    assert "miter" not in script and "equiv_make" not in script
    assert Path(artifacts["log_path"]).is_file()
    assert artifacts["netlist_path"] is None
    if engine == "yosys-sequential":
        assert report["transition_check"] is None
        assert artifacts["stage2_script_path"] is None


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_a_stop_does_not_name_an_earlier_runs_netlist(tmp_path, engine):
    clean = "module t(input [3:0] d, output [3:0] o); assign o = d; endmodule\n"
    earlier = _run(tmp_path, clean, clean, engine)
    assert Path(earlier["artifacts"]["netlist_path"]).is_file()

    report = _run(tmp_path, _unused(""), _MISSING, engine)

    assert report["artifacts"]["netlist_path"] is None


@needs_yosys
def test_check_runs_before_the_resume_loader(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("the resume loader ran before the opaque-instance check")

    monkeypatch.setattr(equiv_sequential, "load_stage1_for_resume", unexpected)

    report = _run(tmp_path, _unused(""), _MISSING, "yosys-sequential", resume=True)

    assert report["status"] == "inconclusive"


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_a_check_that_times_out_is_inconclusive(tmp_path, engine):
    report = _run(tmp_path, _unused(""), _MISSING, engine, timeout_s=0.001)

    assert report["status"] == "inconclusive"
    assert report["diagnostics"][0]["code"] == "process_timeout"


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("top", ["\\t", "t "], ids=["escaped", "trailing-space"])
def test_another_spelling_of_the_top_does_not_bypass_the_check(tmp_path, engine, top):
    _run(tmp_path, _unused(""), _MISSING, engine)
    request = tmp_path / "eq.json"
    doc = json.loads(request.read_text())
    doc["gold"]["top"] = doc["gate"]["top"] = top

    report = equiv.run_equiv(_write_request(request, doc))

    assert report["status"] == "inconclusive"
    assert "cell 'gold.u_m' instantiates 'mac'" in report["diagnostics"][0]["message"]


def _after_check(monkeypatch, change) -> None:
    """Change an input after validation, just before a proof reads RTLIL."""
    launch = equiv_yosys.run_in_group
    pending = True

    def run(cmd, **kwargs):
        nonlocal pending
        if (
            pending
            and cmd[1] == "-s"
            and cmd[2].endswith(("equiv.ys", "equiv_seq_stage1.ys"))
        ):
            change()
            pending = False
        return launch(cmd, **kwargs)

    monkeypatch.setattr(equiv_yosys, "run_in_group", run)


_INCLUDING = (
    '`include "body.vh"\n'
    "module t(input [3:0] d, output [3:0] o);\n"
    "  `BODY\n"
    "  assign o = d;\n"
    "endmodule\n"
)


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_an_include_edited_after_the_check_is_not_read_again(
    tmp_path, engine, monkeypatch
):
    header = tmp_path / "body.vh"
    _write(header, "`define BODY\n")
    macro = "`define BODY mac u(.clk(d[0]), .A(d), .Q());\n"
    _after_check(monkeypatch, lambda: header.write_text(macro))

    report = _run(tmp_path, _INCLUDING, _MISSING, engine)

    assert header.read_text() == macro
    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_a_higher_priority_include_created_after_the_check_is_not_read(
    tmp_path, engine, monkeypatch
):
    """Yosys searches the invocation directory before the source's own, so a
    file created there changes what a second read of the sources would see."""
    project, cwd = tmp_path / "project", tmp_path / "cwd"
    project.mkdir()
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    _write(project / "logic.vh", "assign o = ~d;\n")
    gold = 'module t(input [3:0] d, output [3:0] o);\n`include "logic.vh"\nendmodule\n'
    shadow = "mac u(.clk(d[0]), .A(d), .Q()); assign o = d;\n"
    _after_check(monkeypatch, lambda: (cwd / "logic.vh").write_text(shadow))

    report = _run(project, gold, _MISSING, engine)

    assert (cwd / "logic.vh").is_file()
    assert report["status"] == "counterexample"


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_an_unchanged_include_still_proves(tmp_path, engine):
    _write(tmp_path / "body.vh", "`define BODY\n")

    report = _run(tmp_path, _INCLUDING, _MISSING, engine)

    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_the_checked_design_is_written_to_the_literal_directory(tmp_path, engine):
    project = tmp_path / "lane #0"
    project.mkdir()

    report = _run(project, _MISSING, _MISSING, engine)

    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []


@needs_yosys
@pytest.mark.parametrize("macro", [False, True], ids=["proof", "opaque-stop"])
def test_quoted_mapless_run_verifies_the_design_it_inspected(
    tmp_path, monkeypatch, macro
):
    project = tmp_path / "run dir"
    project.mkdir()
    header = project / "logic.vh"
    header.write_text(_unused("") if macro else _MISSING, encoding="utf-8")
    report = _run(project, '`include "logic.vh"\n', _MISSING, "yosys-sequential")
    assert report["status"] == ("inconclusive" if macro else "equivalent")
    assert report["provenance"]["input"]["elaboration_hash"]

    scratch = tmp_path / "worker[1]"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    committed = _write_request(project / "report.json", report)
    request = str(project / "eq.json")
    assert equiv.check_equiv_report(committed, request)["status"] == "match"

    header.write_text(_MISSING.replace("o = d", "o = ~d"), encoding="utf-8")
    check = equiv.check_equiv_report(committed, request)
    assert [c["field"] for c in check["checks"] if not c["match"]] == [
        "provenance.input.elaboration_hash"
    ]


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_a_parameter_override_keeps_the_module_name(tmp_path, engine):
    stub = (
        "(* blackbox=0 *) module mac #(parameter W = 4)(input [W-1:0] A);\nendmodule\n"
    )
    gold = (
        "module t(input [3:0] d, output [3:0] o);\n"
        "  mac #(.W(3)) u(.A(d[2:0]));\n"
        "  assign o = d;\n"
        "endmodule\n"
    )

    report = _run(tmp_path, gold, _MISSING, engine, stubs=stub)

    assert report["status"] == "inconclusive"
    assert "cell 'gold.u' instantiates 'mac'," in report["diagnostics"][0]["message"]


# --- a request with no opaque instance is unchanged --------------------------


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_a_zero_attribute_on_real_logic_keeps_the_counterexample(tmp_path, engine):
    rtl = (
        "(* blackbox=0 *) module sub(input d, output y); assign y = d; endmodule\n"
        "module t(input d, output o); sub u(.d(d), .y(o)); endmodule\n"
    )

    report = _run(tmp_path, rtl, rtl.replace("y = d", "y = ~d"), engine)

    assert report["status"] == "counterexample"
    assert not [
        d for d in report["diagnostics"] if d["code"] == "opaque_cell_unprovable"
    ]


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_a_declaration_nobody_instantiates_changes_nothing(tmp_path, engine):
    rtl = "module t(input [3:0] d, output [3:0] o); assign o = d ^ 4'h3; endmodule\n"

    report = _run(tmp_path, rtl, rtl, engine)

    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []
    proof = {"yosys": "equiv.ys", "yosys-sequential": "equiv_seq_stage1.ys"}[engine]
    assert report["artifacts"]["script_path"].endswith(proof)
    assert Path(report["artifacts"]["log_path"]).is_file()


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_a_design_that_differs_keeps_its_verdict(tmp_path, engine):
    rtl = "module t(input [3:0] d, output [3:0] o); assign o = d ^ 4'h3; endmodule\n"
    gate = "module t(input [3:0] d, output [3:0] o); assign o = d ^ 4'h5; endmodule\n"

    report = _run(tmp_path, rtl, gate, engine)
    request = tmp_path / "eq.json"
    plain = json.loads(request.read_text())
    for label in ("gold", "gate"):
        del plain[label]["blackbox_verilog"]
    baseline = equiv.run_equiv(_write_request(request, plain))

    assert report["status"] == baseline["status"] == "counterexample"
    assert report["diagnostics"] == baseline["diagnostics"]
