"""``request.three_valued`` of ``klt equiv``'s combinational engine (issue
#11739): an unknown output bit is compared as a value of its own.

The last section covers the request validation and result classification of
both new fields, which need no Yosys.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools.equiv import (
    EquivError,
    check_equiv_report,
    rerun_equiv_report,
    run_equiv,
)
from klayout_tools.equiv_assume import classify_assumed_result
from klayout_tools.equiv_gold_x import miter_proof_lines
from klayout_tools.equiv_policy import (
    differing_outside_shared_x,
    policy_checks,
    resolve_policy,
    tokenize_assumption,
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
_PAST = "d[sel]"
_ZERO = "sel==2'd3 ? 1'b0 : d[sel]"
_ONE = "sel==2'd3 ? 1'b1 : d[sel]"


def _request(tmp_path: Path, gold: str, gate: str, **fields) -> str:
    (tmp_path / "gold.v").write_text(gold, encoding="utf-8")
    (tmp_path / "gate.v").write_text(gate, encoding="utf-8")
    request = {
        "gold": {"sources": ["gold.v"], "top": "m"},
        "gate": {"sources": ["gate.v"], "top": "m"},
        **fields,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _mux_request(tmp_path: Path, gold: str, gate: str, **fields) -> str:
    return _request(tmp_path, _MUX.format(body=gold), _MUX.format(body=gate), **fields)


@needs_tools
@pytest.mark.parametrize(
    ("gold", "gate", "gold_bit"), [(_ZERO, _PAST, "0"), (_ONE, _PAST, "1")]
)
def test_x_against_a_value_is_not_equivalent(tmp_path, gold, gate, gold_bit):
    report = run_equiv(_mux_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "counterexample"
    assert report["three_valued"] is True
    counterexample = report["counterexample"]
    assert counterexample["inputs"]["sel"]["value"] == 3
    assert counterexample["gold_outputs"]["y"]["bin"] == gold_bit
    assert counterexample["gate_outputs"]["y"]["bin"] == "x"
    assert counterexample["confirmed_by_simulation"] is True
    assert counterexample["diverging_outputs"] == ["y"]


@needs_tools
def test_default_comparison_still_solves_x_as_zero(tmp_path):
    for fields in ({}, {"three_valued": False}):
        report = run_equiv(_mux_request(tmp_path, _ZERO, _PAST, **fields))

        assert report["status"] == "equivalent"
        assert "three_valued" not in report
    script = Path(report["artifacts"]["script_path"]).read_text()
    assert "sat -prove-asserts -show-ports -timeout 60 miter" in script


@needs_tools
def test_x_against_x_is_equivalent_and_inputs_are_defined(tmp_path):
    """``sel ^ sel`` would differ from ``0`` if an input could be ``x``."""
    gold = _MUX.format(body="sel[0] ^ sel[0] ? 1'b1 : d[sel]")

    report = run_equiv(
        _request(tmp_path, gold, _MUX.format(body=_PAST), three_valued=True)
    )

    assert report["status"] == "equivalent"


@needs_tools
def test_assumption_applies_in_three_valued_mode(tmp_path):
    fields = {"three_valued": True, "assume": "sel != 3"}

    report = run_equiv(_mux_request(tmp_path, _ZERO, _PAST, **fields))

    assert report["status"] == "equivalent"
    assert report["assume"] == "sel != 3" and report["three_valued"] is True


@needs_tools
def test_undriven_output_is_the_same_unknown_as_x(tmp_path):
    head = "module m(input a, output p, output q);\n"
    gold = head + "  assign p = a;\nendmodule\n"
    gate = head + "  assign p = ~a;\n  assign q = 1'bx;\nendmodule\n"

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "counterexample"
    assert report["counterexample"]["simulation"]["gold_outputs"]["q"] == "z"
    assert report["counterexample"]["simulation"]["diverging_outputs"] == ["p"]
    assert report["counterexample"]["diverging_outputs"] == ["p"]


@needs_tools
@pytest.mark.parametrize("other", ["1'b0", "1'b1", "1'bx"])
def test_written_z_is_a_value_of_its_own(tmp_path, other):
    """Unlike an undriven net, ``1'bz`` is not ``x`` to the solver."""
    head = "module m(input a, output y);\n  assign y = "
    gold = head + "1'bz;\nendmodule\n"
    gate = head + other + ";\nendmodule\n"

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "counterexample"
    assert report["counterexample"]["diverging_outputs"] == ["y"]
    same = run_equiv(_request(tmp_path, gold, gold, three_valued=True))
    assert same["status"] == "equivalent"


@needs_tools
@pytest.mark.parametrize(
    "body",
    [
        "assign y = a ? 1'bz : 1'b0;",
        "reg r; always @* if (a) r = 1'bz; else r = 1'b0; assign y = r;",
        "bufif0 (y, 1'b0, a);",
        "wire w = 1'bz; assign y = w & a;",
    ],
)
def test_conditional_z_is_never_certified_equivalent(tmp_path, body):
    head = "module m(input a, output y);\n  "
    gold = head + body + "\nendmodule\n"
    gate = head + "assign y = 1'b0;\nendmodule\n"

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["tristate_unsupported"]


@needs_tools
def test_confirmed_counterexample_does_not_stand_beside_a_conditional_z(tmp_path):
    """The replay runs the lowered netlists, so it cannot vouch for a ``z``."""
    head = "module m(input a, output p, output q);\n  assign p = a ? 1'bz : 1'b0;\n"
    gold = head + "  assign q = a;\nendmodule\n"
    gate = head + "  assign q = ~a;\nendmodule\n"

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "inconclusive"
    assert report["counterexample"]["confirmed_by_simulation"] is True
    assert [d["code"] for d in report["diagnostics"]] == ["tristate_unsupported"]


@needs_tools
@pytest.mark.parametrize(
    ("body", "against_zero"),
    [
        ("assign y = 1'bx;", "counterexample"),
        ("wire w; assign y = w;", "counterexample"),
        ("assign y = a ? 1'bx : 1'b0;", "equivalent"),
        ("wire w; assign y = w & a;", "equivalent"),
    ],
)
def test_default_comparison_of_wired_and_computed_x(tmp_path, body, against_zero):
    """What the guide states: only an ``x`` out of logic is solved as ``0``."""
    head = "module m(input a, output y);\n  "
    gold = head + body + "\nendmodule\n"

    def _status(bit: str) -> str:
        gate = head + f"assign y = 1'b{bit};\nendmodule\n"
        return run_equiv(_request(tmp_path, gold, gate))["status"]

    assert _status("0") == against_zero
    assert _status("1") == "counterexample"


_AB_HEAD = "module m(input a, input b, output y);\n  "
_AB_ZERO = _AB_HEAD + "assign y = 1'b0;\nendmodule\n"
#: ``x & ~x`` is ``x``; an optimizer rewrites it to ``0``.
_DROPPABLE_X = "wire v = a ? 1'bx : b; assign y = v & ~v;"
_BLACKBOX = "(* blackbox *) module unused_macro(input i); endmodule\n"


@needs_tools
@pytest.mark.parametrize(
    ("declarations", "fields"),
    [
        ("", {}),
        # Each of these elaborates the designs on a path of its own.
        ("", {"assume": "b == 0"}),
        (_BLACKBOX, {}),
        (_BLACKBOX, {"assume": "b == 0"}),
    ],
    ids=["plain", "assume", "blackbox", "blackbox-assume"],
)
def test_unknown_that_optimization_would_drop_is_kept(tmp_path, declarations, fields):
    gold = declarations + _AB_HEAD + _DROPPABLE_X + "\nendmodule\n"
    gate = declarations + _AB_ZERO

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True, **fields))

    assert report["status"] == "counterexample"
    counterexample = report["counterexample"]
    assert counterexample["inputs"]["a"]["value"] == 1
    assert counterexample["gold_outputs"]["y"]["bin"] == "x"
    assert counterexample["confirmed_by_simulation"] is True


@needs_tools
def test_memory_initial_contents_still_elaborate_and_keep_x(tmp_path):
    """Yosys needs a constant enable on initial memory writes."""
    head = "module m(input [1:0] a, output y);\n  "
    body = (
        "reg t [0:3];\n  initial begin t[0]=0; t[1]=1'bx; t[2]=1; t[3]=1; end\n"
        "  wire v = t[a]; assign y = v & ~v;"
    )
    gold = head + body + "\nendmodule\n"
    gate = head + "assign y = 1'b0;\nendmodule\n"

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "counterexample"
    assert report["counterexample"]["inputs"]["a"]["value"] == 1


@needs_tools
@pytest.mark.parametrize(
    ("gold_bits", "gate_bits"),
    [("{a, 1'bz}", "{a, 1'b0}"), ("{a, 1'b0}", "{a, 1'bz}")],
)
def test_one_sided_literal_z_on_a_bus_is_never_equivalent(
    tmp_path, gold_bits, gate_bits
):
    head = "module m(input a, output [1:0] y);\n  assign y = "
    gold = head + gold_bits + ";\nendmodule\n"
    gate = head + gate_bits + ";\nendmodule\n"

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["tristate_unsupported"]
    same = run_equiv(_request(tmp_path, gold, gold, three_valued=True))
    assert same["status"] == "equivalent"


@needs_tools
def test_ignore_gold_x_still_reports_a_gate_only_x(tmp_path):
    """The relaxed proof keeps the same unknowns (#11742)."""
    gate = _AB_HEAD + _DROPPABLE_X + "\nendmodule\n"

    report = run_equiv(_request(tmp_path, _AB_ZERO, gate, ignore_gold_x=True))

    assert report["status"] == "counterexample"
    assert report["counterexample"]["confirmed_by_simulation"] is True


@pytest.mark.parametrize(
    ("miter_path", "sat_flags"), [("miter.json", ""), (None, "-enable_undef ")]
)
def test_proof_that_models_unknowns_does_not_optimize_the_designs(
    miter_path, sat_flags
):
    """``miter -flatten`` runs ``opt_expr`` over both designs."""
    lines = miter_proof_lines(60, miter_path, sat_flags)

    assert "-flatten" not in lines[0]
    assert [line for line in lines if line.startswith("opt_expr")] == [
        "opt_expr -keepdc -undriven miter/c:$auto$miter* miter/w:*"
    ]


def test_only_bits_unknown_on_both_sides_are_discounted():
    model = {
        "gold_outputs": {"p": {"bin": "x0"}, "q": {"bin": "x0"}},
        "gate_outputs": {"p": {"bin": "x0"}, "q": {"bin": "00"}},
    }
    replay_gold = {"p": "z0", "q": "z0", "r": "1"}
    replay_gate = {"p": "x0", "q": "x0", "r": "0"}

    names = differing_outside_shared_x(["p", "q", "r"], replay_gold, replay_gate, model)

    assert names == ["q", "r"]


@needs_tools
@pytest.mark.parametrize("fields", [{}, {"three_valued": True}])
def test_gate_only_x_is_a_mismatch_under_assume_and_ignore_gold_x(tmp_path, fields):
    """``ignore_gold_x`` needs unknowns modelled; the assumed proof must keep
    that, or the gate's ``x`` would be solved as ``0`` and pass."""
    fields = {**fields, "ignore_gold_x": True, "assume": "sel == 3"}

    report = run_equiv(_mux_request(tmp_path, _ZERO, _PAST, **fields))

    assert report["status"] == "counterexample"
    assert report["counterexample"]["gate_outputs"]["y"]["bin"] == "x"
    assert report["counterexample"]["confirmed_by_simulation"] is True
    script = Path(report["artifacts"]["script_path"]).read_text()
    assert "miter -equiv -ignore_gold_x" in script
    assert "-enable_undef -set-def-inputs -set klt_assume_ok 1" in script


@needs_tools
@pytest.mark.parametrize("fields", [{"assume": "sel == 3"}, {"three_valued": True}])
def test_ignore_gold_x_still_masks_gold_beside_the_other_fields(tmp_path, fields):
    fields = {**fields, "ignore_gold_x": True}

    report = run_equiv(_mux_request(tmp_path, _PAST, _ZERO, **fields))

    assert report["status"] == "equivalent"
    assert report["ignore_gold_x"] is True
    assert report["gold_x_outputs"] == ["y"]
    for name, value in fields.items():
        assert report[name] == value


@needs_tools
def test_check_and_rerun_see_a_changed_mode(tmp_path):
    strict = _mux_request(tmp_path, _ONE, _ONE, three_valued=True)
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(run_equiv(strict)))
    assert check_equiv_report(str(report_path), strict)["status"] == "match"
    assert rerun_equiv_report(str(report_path), strict)["status"] == "match"

    plain = _mux_request(tmp_path, _ONE, _ONE)
    cheap = check_equiv_report(str(report_path), plain)
    full = rerun_equiv_report(str(report_path), plain)

    assert cheap["status"] == full["status"] == "drifted"
    assert [c["field"] for c in cheap["checks"] if not c["match"]] == ["three_valued"]
    assert [entry["field"] for entry in full["drift"]] == ["three_valued"]


# --------------------------------------------------------------------------- #
# Request validation and result classification (no Yosys).
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "expression",
    [
        "a; endmodule",
        "a = 1",
        "`define a",
        "$finish",
        '"a"',
        "\\a",
        "a /* b */",
        "a // b",
        "(* keep *) a",
        "a * b",
        "a == 2'bx1",
        "a == 1'bz",
        "a) | (b",
        "(a",
        "a]",
        "",
        "   ",
    ],
)
def test_text_outside_the_expression_vocabulary_is_refused(expression):
    with pytest.raises(EquivError, match="request.assume is malformed"):
        tokenize_assumption(expression)


def test_tokens_cover_operators_and_literals():
    tokens = tokenize_assumption(" {a, b} <= 3'd5 && ~&c ? !d : e>>>8'h0_F ")
    with pytest.raises(EquivError):
        tokenize_assumption("8'h_F")
    assert [text for kind, text in tokens if kind == "name"] == list("abcde")
    assert ("number", "3'd5") in tokens and ("op", ">>>") in tokens


@pytest.mark.parametrize(
    ("fields", "engine", "message"),
    [
        ({"assume": None}, "yosys", "request.assume must be a string"),
        ({"assume": ["a"]}, "yosys", "request.assume must be a string"),
        ({"three_valued": 1}, "yosys", "request.three_valued must be true or"),
        ({"three_valued": None}, "yosys", "request.three_valued must be true or"),
        ({"assume": "a"}, "yosys-sequential", "request.assume is only supported"),
        (
            {"three_valued": True},
            "yosys-sequential",
            "request.three_valued is only supported",
        ),
    ],
)
def test_field_that_cannot_be_applied_is_refused(fields, engine, message):
    with pytest.raises(EquivError, match=message):
        resolve_policy(fields, engine)


def test_sequential_engine_refuses_the_fields_end_to_end(tmp_path):
    request = _mux_request(
        tmp_path, _ONE, _ONE, engine="yosys-sequential", assume="sel != 3"
    )
    if not shutil.which("yosys"):
        pytest.skip("yosys is not installed on this machine")
    with pytest.raises(EquivError, match="request.assume is only supported"):
        run_equiv(request)


def test_only_selected_fields_are_echoed_and_checked():
    assert resolve_policy({"three_valued": False}, "yosys-sequential").echo() == {}
    assert policy_checks({}, {}) == []
    assert policy_checks({"assume": "a"}, {"assume": "a", "three_valued": True}) == [
        {"field": "assume", "expected": "a", "actual": "a", "match": True},
        {"field": "three_valued", "expected": None, "actual": True, "match": False},
    ]


_PASS = "{n}. Executing SAT pass (solving SAT problems in the circuit).\n"
_FOUND = "SAT solving finished - model found:\n"
_NONE = "SAT solving finished - no model found.\n"
_PROVEN = "SAT proof finished - no model found: SUCCESS!\n"
_REFUTED = "SAT proof finished - model found: FAIL!\n"


def _log(satisfiable: str, proof: str) -> str:
    return _PASS.format(n=1) + satisfiable + _PASS.format(n=2) + proof


@pytest.mark.parametrize(
    ("stdout", "status", "code"),
    [
        (_log(_FOUND, _PROVEN), "equivalent", None),
        (_log(_FOUND, _REFUTED), "counterexample", None),
        (_log(_NONE, _PROVEN), "inconclusive", "assumption_unsatisfiable"),
        (_log("", _PROVEN), "inconclusive", "unrecognized_solver_output"),
        (_PROVEN, "inconclusive", "unrecognized_solver_output"),
        (
            _log("Interrupted SAT solver: TIMEOUT!\n", _PROVEN),
            "inconclusive",
            "solver_timeout",
        ),
    ],
)
def test_proof_counts_only_after_a_satisfiable_assumption(stdout, status, code):
    result, diagnostics, _ = classify_assumed_result(stdout)

    assert result == status
    assert [d["code"] for d in diagnostics] == ([] if code is None else [code])
