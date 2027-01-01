"""``request.assume`` of ``klt equiv``'s combinational engine (issue #11739):
equivalence restricted to the inputs that satisfy a condition.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv
from klayout_tools.cli import main
from klayout_tools.equiv import (
    EquivError,
    check_equiv_report,
    rerun_equiv_report,
    run_equiv,
)

needs_tools = pytest.mark.skipif(
    not (shutil.which("yosys") and shutil.which("iverilog")),
    reason="yosys and iverilog are not both installed on this machine",
)

_MUX = """\
module m(input [1:0] sel, input [2:0] d, output y);
  assign y = {body};
endmodule
"""
_HARD = "(* blackbox *) module hard(input a, output y); endmodule\n"
_BODIES = {
    "past": "d[sel]",
    "zero": "sel==2'd3 ? 1'b0 : d[sel]",
    "one": "sel==2'd3 ? 1'b1 : d[sel]",
}


def _write_request(tmp_path: Path, gold: str, gate: str, **fields) -> str:
    for name, body in _BODIES.items():
        (tmp_path / f"{name}.v").write_text(_MUX.format(body=body), encoding="utf-8")
    request = {
        "gold": {"sources": [f"{gold}.v"], "top": "m"},
        "gate": {"sources": [f"{gate}.v"], "top": "m"},
        **fields,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


@needs_tools
@pytest.mark.parametrize(("gold", "gate"), [("one", "past"), ("past", "one")])
def test_assumption_excludes_the_only_difference(tmp_path, gold, gate):
    plain = run_equiv(_write_request(tmp_path, gold, gate))
    assert plain["status"] == "counterexample"
    assert plain["counterexample"]["inputs"]["sel"]["value"] == 3
    assert "assume" not in plain and "three_valued" not in plain

    report = run_equiv(_write_request(tmp_path, gold, gate, assume="sel != 3"))

    assert report["status"] == "equivalent"
    assert report["assume"] == "sel != 3"
    assert set(report) == set(plain) | {"assume"}


@needs_tools
def test_difference_inside_the_assumption_is_a_counterexample(tmp_path):
    assume = "sel == 3 && (d & 3'd1) != 0"
    report = run_equiv(_write_request(tmp_path, "one", "zero", assume=assume))

    assert report["status"] == "counterexample"
    assert report["assume"] == assume
    inputs = report["counterexample"]["inputs"]
    assert inputs["sel"]["value"] == 3
    assert inputs["d"]["value"] & 1
    assert report["counterexample"]["confirmed_by_simulation"] is True
    assert report["counterexample"]["diverging_outputs"] == ["y"]


@needs_tools
@pytest.mark.parametrize("assume", ["sel != sel", "1'b0", "d > 7"])
def test_unsatisfiable_assumption_is_never_equivalent(tmp_path, assume):
    report = run_equiv(_write_request(tmp_path, "one", "one", assume=assume))

    assert report["status"] == "inconclusive"
    assert report["counterexample"] is None
    assert [d["code"] for d in report["diagnostics"]] == ["assumption_unsatisfiable"]
    assert report["assume"] == assume


@needs_tools
@pytest.mark.parametrize(
    ("assume", "message"),
    [
        ("nope != 1", "'nope' is not a port of gold"),
        ("y != 1", "'y' is not an input of gold"),
        ("sel", "must be 1 bit wide, not 2"),
        ("sel + 1", "must be 1 bit wide, not 32"),
        ("sel !=", "could not be applied"),
        ("sel sel", "could not be applied"),
        ("d[0]", "selects are not supported"),
        ("sel == 0 && d[2:1] == 0", "selects are not supported"),
        ("d]", "unsupported syntax"),
    ],
)
def test_assumption_that_cannot_be_applied_is_an_error(tmp_path, assume, message):
    with pytest.raises(EquivError, match="request.assume") as caught:
        run_equiv(_write_request(tmp_path, "one", "past", assume=assume))
    assert message in str(caught.value)


@needs_tools
@pytest.mark.parametrize("declared", [False, True])
def test_assumption_reads_gold_widths_and_signedness(tmp_path, declared):
    """A signed port with an offset range, an ascending one, and a port named
    with a SystemVerilog keyword, which Verilog allows. With a declared, unused
    blackbox they are read from the design the opaque check inspected."""
    head = "module m(input signed [7:4] s, input [0:3] u, input logic, output y);"
    (tmp_path / "gold.v").write_text(
        f"{head}\n  assign y = (s < 0) ^ u[0] ^ logic;\nendmodule\n"
    )
    (tmp_path / "gate.v").write_text(
        f"{head}\n  assign y = s[7] ^ u[0] ^ logic ^ (s == 4'sd2);\nendmodule\n"
    )
    (tmp_path / "hard.v").write_text(_HARD)
    extra = {"blackbox_verilog": ["hard.v"]} if declared else {}
    request = {
        "gold": {"sources": ["gold.v"], "top": "m", **extra},
        "gate": {"sources": ["gate.v"], "top": "m", **extra},
    }

    def _status(assume: str) -> str:
        path = tmp_path / "request.json"
        path.write_text(json.dumps({**request, "assume": assume}))
        return run_equiv(str(path))["status"]

    assert _status("s < 0") == "equivalent"
    assert _status("s != 2 && u < 4 && logic") == "equivalent"
    assert _status("s >= 0") == "counterexample"


@needs_tools
@pytest.mark.parametrize(
    "fields",
    [
        {"assume": "a"},
        {"assume": "a", "ignore_gold_x": True},
        {"three_valued": True},
    ],
)
def test_opaque_instance_stays_inconclusive_under_a_policy(tmp_path, fields):
    """The opaque-instance check (#10887) stops the run before any proof."""
    (tmp_path / "hard.v").write_text(_HARD)
    (tmp_path / "m.v").write_text(
        "module m(input a, output y);\n  hard u(.a(a), .y(y));\nendmodule\n"
    )
    side = {"sources": ["m.v"], "top": "m", "blackbox_verilog": ["hard.v"]}
    path = tmp_path / "request.json"
    path.write_text(json.dumps({"gold": side, "gate": side, **fields}))

    report = run_equiv(str(path))

    assert report["status"] == "inconclusive"
    # One per side.
    codes = [d["code"] for d in report["diagnostics"]]
    assert codes == ["opaque_cell_unprovable"] * 2
    assert report.items() >= fields.items()
    assert report.get("gold_x_outputs") is None
    assert report["artifacts"]["script_path"].endswith("equiv_opaque.ys")
    assert report["artifacts"]["netlist_path"] is None


@needs_tools
@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"assume": "sel != 3"}, "equivalent"),
        ({"assume": "sel == 3", "three_valued": True}, "counterexample"),
        ({"assume": "sel != 3", "ignore_gold_x": True}, "equivalent"),
    ],
)
def test_policy_proof_reads_the_opaque_checked_design(tmp_path, fields, status):
    """A declared, unused blackbox lets the proof run, on the designs the
    opaque-instance check inspected rather than a second read of the sources."""
    path = Path(_write_request(tmp_path, "one", "past", **fields))
    (tmp_path / "hard.v").write_text(_HARD)
    request = json.loads(path.read_text())
    for side in ("gold", "gate"):
        request[side]["blackbox_verilog"] = ["hard.v"]
    path.write_text(json.dumps(request))

    report = run_equiv(str(path))

    assert report["status"] == status
    script = Path(report["artifacts"]["script_path"])
    ran = [script] + ([script.parent / "equiv_gold_ports.ys"] * ("assume" in fields))
    for name in ran:
        text = name.read_text()
        assert "read_rtlil" in text and "read_verilog -sv" not in text


@needs_tools
def test_gold_that_does_not_elaborate_is_an_error(tmp_path):
    path = _write_request(tmp_path, "one", "one", assume="sel != 3")
    (tmp_path / "one.v").write_text("module m(input a, output y)\n")

    with pytest.raises(EquivError, match="ERROR"):
        run_equiv(path)


@needs_tools
@pytest.mark.parametrize("stem", ["equiv_gold_ports.ys", "equiv_assume.ys"])
def test_preparation_timeout_is_inconclusive(tmp_path, monkeypatch, stem):
    real = equiv._run_yosys_subprocess

    def _run(script_path, timeout_s, binary, **kwargs):
        if script_path.endswith(stem):
            return real(script_path, 0.0001, binary, **kwargs)
        return real(script_path, timeout_s, binary, **kwargs)

    monkeypatch.setattr(equiv, "_run_yosys_subprocess", _run)

    report = run_equiv(_write_request(tmp_path, "one", "past", assume="sel != 3"))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["process_timeout"]
    assert report["assume"] == "sel != 3"
    assert report["artifacts"]["script_path"].endswith(stem)
    assert report["artifacts"]["netlist_path"] is None


@needs_tools
@pytest.mark.parametrize("changed", [{}, {"assume": "sel != 2"}, {"assume": "sel!=3"}])
def test_check_and_rerun_see_a_changed_assumption(tmp_path, changed):
    request = _write_request(tmp_path, "one", "zero", assume="sel != 3")
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(run_equiv(request)))
    assert check_equiv_report(str(report_path), request)["status"] == "match"
    assert rerun_equiv_report(str(report_path), request)["status"] == "match"

    request = _write_request(tmp_path, "one", "zero", **changed)
    cheap = check_equiv_report(str(report_path), request)
    full = rerun_equiv_report(str(report_path), request)

    assert cheap["status"] == full["status"] == "drifted"
    assert [c["field"] for c in cheap["checks"] if not c["match"]] == ["assume"]
    assert "assume" in [entry["field"] for entry in full["drift"]]


@needs_tools
def test_check_sees_an_assumption_the_report_never_had(tmp_path):
    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps(run_equiv(_write_request(tmp_path, "one", "one")))
    )

    request = _write_request(tmp_path, "one", "one", assume="sel != 3")

    assert check_equiv_report(str(report_path), request)["status"] == "drifted"
    assert rerun_equiv_report(str(report_path), request)["status"] == "drifted"


@needs_tools
def test_text_output_names_the_assumption(tmp_path, capsys):
    request = _write_request(tmp_path, "one", "past", assume="sel != 3")

    assert main(["equiv", request]) == 0

    out = capsys.readouterr().out
    assert "assume: sel != 3  (verdict covers only these inputs)" in out
    assert "three_valued" not in out


@needs_tools
def test_packed_array_port_is_read_whole_and_never_selected(tmp_path):
    """On ``[1:0][1:0] a`` the source's ``a[1]`` is two bits, but the
    elaborated port is flat: a select is refused, never read as bit 1."""
    head = "module m(input [1:0][1:0] a, output y);\n  assign y = "
    (tmp_path / "gold.v").write_text(head + "(a == 4'b0100);\nendmodule\n")
    (tmp_path / "gate.v").write_text(head + "1'b0;\nendmodule\n")
    path = tmp_path / "request.json"
    request = {
        "gold": {"sources": ["gold.v"], "top": "m"},
        "gate": {"sources": ["gate.v"], "top": "m"},
    }

    path.write_text(json.dumps({**request, "assume": "a[1] == 2'd1"}))
    with pytest.raises(EquivError, match="selects are not supported"):
        run_equiv(str(path))

    path.write_text(json.dumps({**request, "assume": "(a >> 2) == 4'd1"}))
    report = run_equiv(str(path))
    assert report["status"] == "counterexample"
    assert report["counterexample"]["inputs"]["a"]["value"] == 4


@needs_tools
@pytest.mark.parametrize(
    ("gate", "status"), [("1'b1", "equivalent"), ("1'b0", "counterexample")]
)
def test_input_named_like_the_assumption_result(tmp_path, gate, status):
    head = "module m(input klt_assume_ok, input klt_assume_ok_, output y);\n"
    (tmp_path / "gold.v").write_text(head + "  assign y = klt_assume_ok;\nendmodule\n")
    (tmp_path / "gate.v").write_text(head + f"  assign y = {gate};\nendmodule\n")
    path = tmp_path / "request.json"
    request = {
        "gold": {"sources": ["gold.v"], "top": "m"},
        "gate": {"sources": ["gate.v"], "top": "m"},
        "assume": "klt_assume_ok && !klt_assume_ok_",
    }
    path.write_text(json.dumps(request))

    report = run_equiv(str(path))

    assert report["status"] == status
    if status == "counterexample":
        inputs = report["counterexample"]["inputs"]
        assert inputs["klt_assume_ok"]["value"] == 1
        assert inputs["klt_assume_ok_"]["value"] == 0
        assert report["counterexample"]["confirmed_by_simulation"] is True


def _opaque_request(tmp_path: Path, **fields) -> str:
    (tmp_path / "hard.v").write_text(_HARD)
    (tmp_path / "m.v").write_text(
        "module m(input a, output y);\n  hard u(.a(a), .y(y));\nendmodule\n"
    )
    side = {"sources": ["m.v"], "top": "m", "blackbox_verilog": ["hard.v"]}
    path = tmp_path / "request.json"
    path.write_text(json.dumps({"gold": side, "gate": side, **fields}))
    return str(path)


@needs_tools
def test_assumed_three_valued_proof_stops_at_inline_blackbox(tmp_path):
    path = Path(_opaque_request(tmp_path, assume="a", three_valued=True))
    request = json.loads(path.read_text())
    for side in ("gold", "gate"):
        del request[side]["blackbox_verilog"]
    source = tmp_path / "m.v"
    source.write_text(_HARD + source.read_text())
    path.write_text(json.dumps(request))

    report = run_equiv(str(path))

    assert report["status"] == "inconclusive"
    assert report["assume"] == "a"
    assert report["three_valued"] is True
    assert report["artifacts"]["netlist_path"] is None
    assert [d["code"] for d in report["diagnostics"]] == ["opaque_cell_unprovable"] * 2


@needs_tools
@pytest.mark.parametrize(
    ("assume", "message"),
    [
        ("absent", "'absent' is not a port of gold"),
        ("y", "'y' is not an input of gold"),
        ("a &&", "could not be applied"),
        ("{a, a}", "must be 1 bit wide"),
    ],
)
def test_inapplicable_assumption_is_an_error_past_the_opaque_stop(
    tmp_path, assume, message
):
    with pytest.raises(EquivError, match="request.assume") as caught:
        run_equiv(_opaque_request(tmp_path, assume=assume))
    assert message in str(caught.value)


@needs_tools
def test_validation_timeout_past_the_opaque_stop_is_reported(tmp_path, monkeypatch):
    real = equiv._run_yosys_subprocess

    def _run(script_path, *args):
        run = real(script_path, *args)
        if Path(script_path).stem == "equiv_gold_ports":
            return dataclasses.replace(run, timed_out=True, returncode=None)
        return run

    monkeypatch.setattr(equiv, "_run_yosys_subprocess", _run)

    report = run_equiv(_opaque_request(tmp_path, assume="a"))

    assert report["status"] == "inconclusive"
    codes = [d["code"] for d in report["diagnostics"]]
    assert codes == ["opaque_cell_unprovable"] * 2 + ["process_timeout"]
