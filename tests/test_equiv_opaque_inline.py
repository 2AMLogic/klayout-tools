"""A blackbox the request does not declare is never dropped silently (#10911).

A ``(* blackbox *)`` module written in ``sources`` (directly, through an
`` `include ``, or implicitly as an empty module) got no opaque-instance check,
so both engines could answer ``"equivalent"`` for a pair that differs at its
instance. Every proof script now stops at such an instance and the check of
``tests/test_equiv_opaque_instances.py`` reports it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_stage, equiv_yosys
from test_equiv_opaque_instances import ENGINES, needs_yosys
from test_synthesize_equiv_gate import _write, _write_request

_PORTS = "(input clk, input [3:0] A, output [3:0] Q); endmodule\n"
_STUB = "(* blackbox *) module mac" + _PORTS
_MISSING = "module t(input [3:0] d, output [3:0] o); assign o = d; endmodule\n"

# How the stub reaches a side: the text it starts with.
_ROUTES = {
    "inline": _STUB,
    "included": '`include "stub.vh"\n',
    "empty-module": "module mac" + _PORTS,
}


def _top(a: str = "d", o: str = "d") -> str:
    return (
        "module t(input [3:0] d, output [3:0] o);\n"
        "  wire [3:0] q;\n"
        f"  mac u_m(.clk(d[0]), .A({a}), .Q(q));\n"
        f"  assign o = {o};\n"
        "endmodule\n"
    )


def _request(
    tmp_path: Path, gold: str, gate: str, engine: str, *, files=None, **fields
) -> str:
    """Write a request that declares no blackbox."""
    for name, text in {"stub.vh": _STUB, **(files or {})}.items():
        _write(tmp_path / name, text)
    _write(tmp_path / "gold.v", gold)
    _write(tmp_path / "gate.v", gate)
    request = {
        "gold": {"sources": ["gold.v"], "top": "t"},
        "gate": {"sources": ["gate.v"], "top": "t"},
        "engine": engine,
        **fields,
    }
    return _write_request(tmp_path / "eq.json", request)


def _opaque(report: dict) -> list[str]:
    return [
        diagnostic["message"]
        for diagnostic in report["diagnostics"]
        if diagnostic["code"] == "opaque_cell_unprovable"
    ]


def _named(report: dict) -> list[str]:
    """The ``side.instance`` path of each opaque diagnostic."""
    return [message.split("'")[1] for message in _opaque(report)]


# ``(gold, gate, instances named)``
_CASES = {
    "missing-from-gate": (_top(), _MISSING, ["gold.u_m"]),
    "missing-from-gold": (_MISSING, _top(), ["gate.u_m"]),
    "unused-inputs-differ": (_top(), _top("~d"), ["gold.u_m", "gate.u_m"]),
    "used-inputs-differ": (_top(o="q"), _top("~d", "q"), ["gold.u_m", "gate.u_m"]),
}


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("route", list(_ROUTES))
@pytest.mark.parametrize("case", list(_CASES))
def test_difference_at_an_undeclared_blackbox_is_inconclusive(
    tmp_path, engine, route, case
):
    gold, gate, named = _CASES[case]
    stub = _ROUTES[route]

    report = equiv.run_equiv(_request(tmp_path, stub + gold, stub + gate, engine))

    assert report["status"] == "inconclusive"
    assert report["counterexample"] is None
    assert _named(report) == named
    assert report["artifacts"]["netlist_path"] is None
    script = Path(report["artifacts"]["script_path"]).read_text(encoding="utf-8")
    assert "write_json" in script


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_a_port_less_stub_instance_is_inconclusive(tmp_path, engine):
    gate = "(* blackbox *) module tapcell(); endmodule\n" + _MISSING.replace(
        "assign", "tapcell u_tap(); assign"
    )

    report = equiv.run_equiv(_request(tmp_path, _MISSING, gate, engine))

    assert report["status"] == "inconclusive"
    assert _named(report) == ["gate.u_tap"]


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_a_nested_overridden_instance_is_named_by_path(tmp_path, engine):
    gold = (
        "(* blackbox *) module mac #(parameter W = 4)(input [W-1:0] A); endmodule\n"
        "module sub(input [2:0] a); mac #(.W(3)) u_m(.A(a)); endmodule\n"
        "module t(input [3:0] d, output [3:0] o);\n"
        "  sub u_sub(.a(d[2:0]));\n"
        "  assign o = d;\n"
        "endmodule\n"
    )

    report = equiv.run_equiv(_request(tmp_path, gold, _MISSING, engine))

    assert report["status"] == "inconclusive"
    assert _named(report) == ["gold.u_sub.u_m"]
    assert "instantiates 'mac'," in _opaque(report)[0]


def _two(b: str) -> str:
    return _STUB + (
        "module t(input clk, input [3:0] d, output reg [3:0] o);\n"
        "  wire [3:0] qa, qb;\n"
        "  mac u_a(.clk(clk), .A(d), .Q(qa));\n"
        f"  mac u_b(.clk(clk), .A({b}), .Q(qb));\n"
        "  always @(posedge clk) o <= qa;\n"
        "endmodule\n"
    )


@needs_yosys
@pytest.mark.parametrize("gate", ["d", "~d"], ids=["same", "differs"])
def test_an_instance_outside_the_cut_is_inconclusive(tmp_path, gate):
    request = _request(
        tmp_path, _two("d"), _two(gate), "yosys-sequential", opaque_cut="u_a"
    )

    report = equiv.run_equiv(request)

    assert report["status"] == "inconclusive"
    assert _named(report) == ["gold.u_b", "gate.u_b"]


@needs_yosys
def test_the_selected_instances_stay_exempt(tmp_path):
    request = _request(
        tmp_path, _two("d"), _two("d"), "yosys-sequential", opaque_cut=["u_a", "u_b"]
    )

    report = equiv.run_equiv(request)

    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []


# --- no opaque instance: the proof is the one that always ran ----------------

_WHITEBOX = (
    "(* whitebox *) module sub(input [3:0] a, output [3:0] y);\n"
    "  assign y = a ^ 4'h3;\n"
    "endmodule\n"
    "module t(input [3:0] d, output [3:0] o); sub u(.a(d), .y(o)); endmodule\n"
)
#: ``(* blackbox=0 *)`` keeps Yosys from boxing an empty module.
_OPTED_OUT_SINK = (
    "(* blackbox=0 *) module sink(input [3:0] a); endmodule\n"
    "module t(input [3:0] d, output [3:0] o); sink u(.a(d)); assign o = d; endmodule\n"
)
_UNUSED = _STUB + _MISSING
_UNUSED_WRAPPER = (
    _STUB
    + "(* blackbox *) module w(input c); mac u(.clk(c), .A(), .Q()); endmodule\n"
    + _MISSING
)
_PROOF_SCRIPT = {"yosys": "equiv.ys", "yosys-sequential": "equiv_seq_stage1.ys"}


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(
    "rtl",
    [_WHITEBOX, _OPTED_OUT_SINK, _UNUSED, _UNUSED_WRAPPER],
    ids=["whitebox", "opted-out-sink", "unused-stub", "unused-boxed-wrapper"],
)
def test_a_design_without_a_blackbox_instance_still_proves(tmp_path, engine, rtl):
    report = equiv.run_equiv(_request(tmp_path, rtl, rtl, engine))

    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []
    script = Path(report["artifacts"]["script_path"])
    assert script.name == _PROOF_SCRIPT[engine]
    assert not list(script.parent.glob("equiv*opaque*"))


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_a_whitebox_difference_is_still_a_counterexample(tmp_path, engine):
    gate = _WHITEBOX.replace("4'h3", "4'h5")

    report = equiv.run_equiv(_request(tmp_path, _WHITEBOX, gate, engine))

    assert report["status"] == "counterexample"
    assert not _opaque(report)


# --- evidence written before and after the fix --------------------------------


@needs_yosys
def test_resume_ignores_a_proof_committed_without_the_guard(tmp_path, monkeypatch):
    gold, gate = _STUB + _top(), _STUB + _top("~d")
    request = _request(tmp_path, gold, gate, "yosys-sequential")
    with monkeypatch.context() as before:
        before.setattr(equiv_yosys, "INSTANCE_GUARD", "")
        before.setattr(equiv_stage, "_STAGE1_PROOF_VERSION", 2)
        assert equiv.run_equiv(request, resume=True)["status"] == "equivalent"

    report = equiv.run_equiv(request, resume=True)

    assert report["status"] == "inconclusive"
    assert report["resume"]["resumed_stage"] == 0


@needs_yosys
@pytest.mark.parametrize("mapped", [False, True], ids=["quoted-dir", "fsm-map"])
def test_a_stopped_elaboration_verifies_the_design_it_inspected(tmp_path, mapped):
    project = tmp_path / ("plain" if mapped else "run dir")
    project.mkdir()
    rtl = (
        "module t(input clk, input rst, input [3:0] d, output [1:0] o);\n"
        "  reg [1:0] state;\n"
        "  always @(posedge clk)\n"
        "    if (rst) state <= 2'd0; else state <= state == 2'd2 ? 2'd0 : state + 1;\n"
        "  mac u_m(.clk(clk), .A(d), .Q());\n"
        "  assign o = state;\n"
        "endmodule\n"
    )
    state_map = ".fsm t state\n.map 00 00\n.map 01 01\n.map 10 10\n"
    fields = {"fsm_encoding": "map.fsm"} if mapped else {}
    request = _request(
        project,
        _ROUTES["included"] + rtl,
        _ROUTES["included"] + rtl,
        "yosys-sequential",
        files={"map.fsm": state_map},
        **fields,
    )

    report = equiv.run_equiv(request)

    assert report["status"] == "inconclusive"
    assert _named(report) == ["gold.u_m", "gate.u_m"]
    assert report["provenance"]["input"]["elaboration_hash"]
    committed = _write_request(project / "report.json", json.loads(json.dumps(report)))
    assert equiv.check_equiv_report(committed, request)["status"] == "match"

    (project / "stub.vh").write_text("(* keep *) " + _STUB, encoding="utf-8")
    check = equiv.check_equiv_report(committed, request)
    assert [c["field"] for c in check["checks"] if not c["match"]] == [
        "provenance.input.elaboration_hash"
    ]
