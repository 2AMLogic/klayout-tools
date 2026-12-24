"""A declared blackbox instance is never dropped silently (issue #10887).

``opt_clean`` in the shared side preparation removed an instance of a declared
blackbox whose outputs nothing read, and ``yosys-sequential`` never compared a
surviving one: both engines answered ``"equivalent"`` for a pair that differs
at the macro or where one side lacks it. Both now elaborate each side before
any proof is built, and any instance of a declared blackbox ends the run
``"inconclusive"`` naming it.

Live-Yosys regressions for the reported cases on both engines, with the
instance plain and ``(* keep *)``, then pure tests for the design-JSON walk
the check is built on.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_sequential
from klayout_tools._verilog_params import chparam_lines
from klayout_tools.equiv_errors import EquivError
from klayout_tools.equiv_opaque import _opaque_instance, opaque_check
from klayout_tools.equiv_yosys import _side_prep_lines, _YosysRunResult
from klayout_tools.equiv_yosys import _side_read_lines as _side_read_lines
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


def _run(tmp_path, gold, gate, engine, *, liberty=None, **kwargs) -> dict:
    _write(tmp_path / "bb.v", _BLACKBOX)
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


# --- a request with no opaque instance is unchanged --------------------------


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
@pytest.mark.parametrize(
    ("engine", "status"),
    [("yosys", "counterexample"), ("yosys-sequential", "inconclusive")],
)
def test_a_design_that_differs_keeps_its_verdict(tmp_path, engine, status):
    """The sequential engine's own answer for a combinational difference is
    not this issue's; what matters is that the check leaves it untouched."""
    rtl = "module t(input [3:0] d, output [3:0] o); assign o = d ^ 4'h3; endmodule\n"
    gate = "module t(input [3:0] d, output [3:0] o); assign o = d ^ 4'h5; endmodule\n"

    report = _run(tmp_path, rtl, gate, engine)

    assert report["status"] == status
    assert "opaque_cell_unprovable" not in [d["code"] for d in report["diagnostics"]]


# --- pure: the design-JSON walk ----------------------------------------------


def _design(**modules: dict) -> dict:
    return {"modules": modules}


def _module(**cells: str) -> dict:
    """A module instantiating ``cells`` (instance name -> module)."""
    return {"cells": {name: {"type": kind} for name, kind in cells.items()}}


_BLACKBOX_MODULE = {"attributes": {"blackbox": "0" * 31 + "1"}}


def test_walk_names_a_nested_instance_and_ignores_an_uninstantiated_module():
    design = _design(
        t=_module(u_sub="sub"),
        sub=_module(u_m="mac"),
        dead=_module(u_m="mac"),
        mac=_BLACKBOX_MODULE,
    )

    assert _opaque_instance(design, "t") == ("u_sub.u_m", "mac")


def test_walk_reports_the_shallowest_instance_in_sorted_order():
    design = _design(
        t=_module(b="sub", c="mac", a="sub"),
        sub=_module(u_m="mac"),
        mac=_BLACKBOX_MODULE,
    )

    assert _opaque_instance(design, "t") == ("c", "mac")


def test_walk_enters_a_shared_submodule_once():
    design = _design(
        t=_module(u_b="sub", u_a="sub"),
        sub=_module(u_m="mac"),
        mac=_BLACKBOX_MODULE,
    )

    assert _opaque_instance(design, "t") == ("u_a.u_m", "mac")


def test_walk_reports_a_parameterised_module_by_its_declared_name():
    derived = "mac$paramod\\6067ab\\MODE=0"
    design = _design(t=_module(u_m=derived), **{derived: _BLACKBOX_MODULE})

    assert _opaque_instance(design, "t") == ("u_m", "mac")


@pytest.mark.parametrize(
    "design",
    [
        _design(t=_module(u="mac"), mac={}),
        _design(t=_module(u="mac"), mac={"attributes": {"blackbox": "0" * 32}}),
        _design(),
        {},
    ],
    ids=["no-attribute", "attribute-zero", "no-top", "no-modules"],
)
def test_walk_finds_nothing_without_a_set_blackbox(design):
    assert _opaque_instance(design, "t") is None


def test_walk_ends_on_a_recursive_or_malformed_design():
    cycle = _design(t=_module(t="t"), mac=_BLACKBOX_MODULE)
    malformed = _design(t={"cells": {"u": 7, "v": None, "w": {}}})

    assert _opaque_instance(cycle, "t") is None
    assert _opaque_instance(malformed, "t") is None


# --- pure: the check's own script and failures -------------------------------


def _declared(top: str, source: str) -> dict:
    return {
        "top": top,
        "sources": [source],
        "liberty": None,
        "blackbox_verilog": ["/bb.v"],
    }


def test_check_never_launches_yosys_without_a_declaration(tmp_path):
    def unexpected(*args, **kwargs):
        pytest.fail("yosys ran for a request that declares no blackbox")

    side = {"top": "t", "sources": ["/a.v"], "liberty": None}

    stop = opaque_check(side, side, str(tmp_path), 60.0, "yosys", run_yosys=unexpected)

    assert stop.diagnostics == []
    assert stop.elapsed_s == 0.0


def test_check_elaborates_each_side_and_dumps_before_any_opt(tmp_path):
    """The dump must precede ``opt_clean``, which drops an instance nothing
    reads: that is the removal this issue reports."""
    scripts: list[list[str]] = []

    def fake_run(script_path, timeout_s, yosys_binary):
        lines = Path(script_path).read_text(encoding="utf-8").splitlines()
        scripts.append(lines)
        for label, design in (
            ("gold", _design(t=_module(u_m="mac"))),
            ("gate", _design(t=_module())),
        ):
            Path(f"{tmp_path}/equiv_opaque_{label}.json").write_text(
                json.dumps(design), encoding="utf-8"
            )
        return _YosysRunResult(False, 0, "", "", 0.25)

    stop = opaque_check(
        _declared("t", "/gold.v"),
        _declared("t", "/gate.v"),
        str(tmp_path),
        30.0,
        "/yosys",
        run_yosys=fake_run,
    )

    [script] = scripts
    assert script[:6] == [
        "read_verilog /gold.v",
        "read_verilog -lib /bb.v",
        "hierarchy -check -top t",
        "proc",
        f"write_json {tmp_path}/equiv_opaque_gold.json",
        "design -reset",
    ]
    assert script[6:10] == [
        "read_verilog /gate.v",
        "read_verilog -lib /bb.v",
        "hierarchy -check -top t",
        "proc",
    ]
    assert not [line for line in script if line.startswith("opt")]
    assert stop.elapsed_s == 0.25
    assert stop.script_path == f"{tmp_path}/equiv_opaque.ys"
    assert Path(stop.log_path).is_file()


def test_check_reports_its_own_timeout_and_raises_a_yosys_error(tmp_path):
    side = _declared("t", "/a.v")
    timed_out = opaque_check(
        side,
        side,
        str(tmp_path),
        5.0,
        "yosys",
        run_yosys=lambda *args: _YosysRunResult(True, None, "", "", 5.0),
    )

    assert [d["code"] for d in timed_out.diagnostics] == ["process_timeout"]
    assert "5.0s" in timed_out.diagnostics[0]["message"]

    with pytest.raises(EquivError, match="is not part of the design"):
        opaque_check(
            side,
            side,
            str(tmp_path),
            5.0,
            "yosys",
            run_yosys=lambda *args: _YosysRunResult(
                False,
                1,
                "",
                "ERROR: Module `\\u_m' of type `\\mac' is not part of the design",
                0.1,
            ),
        )


def test_read_lines_are_what_precedes_hierarchy_in_the_side_preparation():
    side = {
        "top": "t",
        "sources": ["/a.v"],
        "liberty": "/cells.lib",
        "liberty_fallback": "/fb.lib",
        "blackbox_verilog": ["/bb.v"],
        "blackbox_liberty": ["/m.lib"],
        "parameters": {"W": 4},
    }

    read = _side_read_lines(side)

    assert read == [
        "read_liberty -ignore_miss_func /cells.lib",
        "read_verilog /a.v",
        "read_liberty -ignore_miss_func -ignore_redef /fb.lib",
        "read_verilog -lib /bb.v",
        "read_liberty -lib /m.lib",
        *chparam_lines({"W": 4}, "t"),
    ]
    prep = _side_prep_lines("gold", side, {}, extra_opt=True)
    assert prep[: len(read)] == read
    assert prep[len(read)] == "hierarchy -check -top t"
