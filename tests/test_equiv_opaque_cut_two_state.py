"""The ``klt equiv`` opaque cut's two-state opt-in (issue #12039).

``request.opaque_cut_two_state_outputs`` states that no cut macro output is
ever ``z`` or ``x``. It lifts the refusals that rest on the opposite premise --
logic that could tell a released output from a 0 or 1 -- so a netlist whose
clock gate reads macro data gets a proof. It must lift nothing else, never
turn a real difference into ``"equivalent"``, and be recorded in the report,
``--check`` and the ``--resume`` fingerprint.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import equiv
from klayout_tools.cli.equiv_cmd import _print_opaque_cut
from klayout_tools.equiv_opaque import CutPlan
from klayout_tools.equiv_opaque_request import opaque_cut_checks, resolve_two_state
from klayout_tools.equiv_stage import stage_fingerprint
from test_equiv_opaque_cut import needs_yosys
from test_synthesize_equiv_gate import _write, _write_request

FIELD = "opaque_cut_two_state_outputs"
ECHO = "assumes_two_state_outputs"

_LIBERTY = """\
library (cells) {
  cell (BUFX) {
    pin (A) { direction : input; }
    pin (X) { direction : output; function : "A"; }
  }
  cell (INVX) {
    pin (A) { direction : input; }
    pin (X) { direction : output; function : "!A"; }
  }
  cell (AND2X) {
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (X) { direction : output; function : "A&B"; }
  }
  cell (OR2X) {
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (X) { direction : output; function : "A|B"; }
  }
  cell (DFFX) {
    ff (IQ, IQN) { clocked_on : "CLK"; next_state : "D"; }
    pin (CLK) { direction : input; clock : true; }
    pin (D) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }
}
"""

_MACRO = """\
(* blackbox *)
module mac (input wire clk, input wire a, output wire q);
endmodule
"""


def _top(body: str, *, macro_a: str = "a") -> str:
    return f"""\
module top (input clk, input a, input d, output y, output z);
  wire q, w, g, r;
  mac u_m (.clk(clk), .a({macro_a}), .q(q));
  {body}
endmodule
"""


def _gated(enable: str, cell: str = "AND2X") -> str:
    """A flip-flop whose clock ``enable`` gates, beside an ungated one."""
    return (
        f"{cell} g0 (.A(clk), .B({enable}), .X(g)); "
        "DFFX f0 (.CLK(g), .D(d), .Q(y)); DFFX f1 (.CLK(clk), .D(a), .Q(z));"
    )


_CLOCK_GATE = _top(_gated("q"))
_BUFFERED = _top("BUFX b0 (.A(q), .X(w)); " + _gated("w"))


def _through_register(data: str) -> str:
    """``q`` reaches a second flip-flop's clock only through a first one."""
    return _top(
        f"INVX i0 (.A(q), .X(w)); DFFX f0 (.CLK(clk), .D({data}), .Q(r)); "
        "AND2X g0 (.A(clk), .B(r), .X(g)); DFFX f1 (.CLK(g), .D(d), .Q(y)); "
        "assign z = d;"
    )


def _into_macro(cell: str, enable: str) -> str:
    """The macro's own output reaches its input through logic."""
    return _top(
        f"BUFX b0 (.A(q), .X(w)); {cell} g0 (.A({enable}), .B(a), .X(g)); "
        "DFFX f1 (.CLK(clk), .D(a), .Q(z)); assign y = d;",
        macro_a="g",
    )


#: ``(gold, gate, what the default refuses)``, each a pair the opt-in proves.
_SAME = {
    "buffer-on-the-enable": (_CLOCK_GATE, _BUFFERED, "flip-flop or latch control"),
    "identical": (_CLOCK_GATE, _CLOCK_GATE, "flip-flop or latch control"),
    "through-a-register": (
        _through_register("q"),
        _through_register("q"),
        "flip-flop or latch control",
    ),
    "into-the-macro": (
        _into_macro("AND2X", "q"),
        _into_macro("AND2X", "w"),
        "input 'a' bit 0 through logic",
    ),
}

#: Pairs that really differ around the macro.
_DIFFERENT = {
    "inverter-on-the-enable": (
        _CLOCK_GATE,
        _top("INVX i0 (.A(q), .X(w)); " + _gated("w")),
    ),
    "or-for-and": (_CLOCK_GATE, _top(_gated("q", "OR2X"))),
    "inverted-before-the-register": (_through_register("q"), _through_register("w")),
    "into-the-macro": (_into_macro("AND2X", "q"), _into_macro("OR2X", "q")),
}


def _request(
    tmp_path: Path,
    gold: str,
    gate: str | None = None,
    *,
    opaque_cut: str | list[str] | None = "u_m",
    two_state: object = True,
    name: str = "eq.json",
    **extra,
) -> str:
    """A cut request over ``gold``/``gate``; ``two_state=None`` omits the
    opt-in."""
    _write(tmp_path / "cells.lib", _LIBERTY)
    _write(tmp_path / "mac.v", _MACRO)
    request: dict = {"engine": "yosys-sequential", **extra}
    if opaque_cut is not None:
        request["opaque_cut"] = opaque_cut
    if two_state is not None:
        request[FIELD] = two_state
    for label, rtl in (("gold", gold), ("gate", gate or gold)):
        _write(tmp_path / f"{label}.v", rtl)
        request[label] = {
            "sources": [f"{label}.v"],
            "top": "top",
            "blackbox_verilog": ["mac.v"],
            "liberty": "cells.lib",
        }
    return _write_request(tmp_path / name, request)


# --- request, --check, fingerprint and text (no Yosys) -------------------------


@pytest.mark.parametrize(
    ("request_doc", "expected"),
    [
        ({}, False),
        ({FIELD: False}, False),
        ({FIELD: True, "opaque_cut": "u_m"}, True),
    ],
)
def test_the_opt_in_is_a_boolean_off_by_default(request_doc, expected):
    assert resolve_two_state(request_doc) is expected


@pytest.mark.parametrize(
    ("request_doc", "message"),
    [
        ({FIELD: None, "opaque_cut": "u_m"}, "must be a boolean"),
        ({FIELD: "yes", "opaque_cut": "u_m"}, "must be a boolean"),
        ({FIELD: 1, "opaque_cut": "u_m"}, "must be a boolean"),
        ({FIELD: True}, "requires request.opaque_cut"),
    ],
)
def test_an_opt_in_that_cannot_apply_is_refused(request_doc, message):
    with pytest.raises(equiv.EquivError, match=message):
        resolve_two_state(request_doc)


@pytest.mark.parametrize(
    ("recorded", "given", "match"),
    [
        (False, None, None),
        (False, False, None),
        (True, True, True),
        (True, None, False),
        (True, False, False),
        (False, True, False),
        (False, "yes", False),
        (True, 1, False),
    ],
)
def test_check_compares_the_assumption(recorded, given, match):
    echo = {"instance": "u_m", **({ECHO: True} if recorded else {})}
    committed = {label: {"opaque_cut": echo} for label in ("gold", "gate")}
    request = {"opaque_cut": "u_m", **({} if given is None else {FIELD: given})}

    checks = opaque_cut_checks(committed, request)

    assumed = [c for c in checks if c["field"].endswith(ECHO)]
    if match is None:
        assert assumed == []
        return
    assert [c["field"] for c in assumed] == [
        f"gold.opaque_cut.{ECHO}",
        f"gate.opaque_cut.{ECHO}",
    ]
    assert [c["match"] for c in assumed] == [match, match]
    assert assumed[0]["expected"] is recorded


def test_the_resume_fingerprint_keys_the_assumption(tmp_path):
    source = _write(tmp_path / "a.v", "module a; endmodule\n")
    plain = {"top": "t", "sources": [source], "liberty": None}

    def fingerprint(echo):
        # The same prepared design either way: only the echo differs.
        side = {**plain, "opaque_cut": CutPlan(echo, "/run/x.il", "a" * 64)}
        return stage_fingerprint(
            gold=side,
            gate=side,
            port_map={},
            effective_timeout_s=1,
            engine="yosys-sequential",
            engine_version=None,
            induction_depth=1,
            sim_backend="iverilog",
        )

    echo = {"instance": "u_m"}
    assert fingerprint(echo) != fingerprint({**echo, ECHO: True})


@pytest.mark.parametrize(
    "cut",
    [
        {"instance": "u_m", "module": "mac"},
        {"instances": [{"instance": "u_m", "module": "mac"}]},
    ],
    ids=["one", "list"],
)
def test_text_states_the_assumption(capsys, cut):
    _print_opaque_cut(cut)
    assert "always 0 or 1" not in capsys.readouterr().out

    _print_opaque_cut({**cut, ECHO: True})
    out = capsys.readouterr().out
    assert "same macro" in out and "outputs are always 0 or 1" in out


# --- proofs --------------------------------------------------------------------


@needs_yosys
@pytest.mark.parametrize("case", _SAME)
def test_the_opt_in_proves_what_the_default_refuses(tmp_path, case):
    gold, gate, refusal = _SAME[case]

    with pytest.raises(equiv.EquivError, match=refusal) as refused:
        equiv.run_equiv(_request(tmp_path, gold, gate, two_state=None))
    assert FIELD in str(refused.value)

    report = equiv.run_equiv(_request(tmp_path, gold, gate))

    assert report["status"] == "equivalent"
    assert report["transition_check"]["status"] == "proven"
    for label in ("gold", "gate"):
        assert report[label]["opaque_cut"][ECHO] is True
        assert report[label]["opaque_cut"]["assumes_same_macro"] is True


@needs_yosys
@pytest.mark.parametrize("case", _DIFFERENT)
def test_a_real_difference_is_never_equivalent(tmp_path, case):
    report = equiv.run_equiv(_request(tmp_path, *_DIFFERENT[case]))

    assert report["status"] != "equivalent"
    assert report["transition_check"]["status"] != "proven"


def _rtl(body: str, *, ports: str = "output reg y") -> str:
    return f"""\
module top (input clk, input a, input d, {ports});
  wire q;
  mac u_m (.clk(clk), .a(a), .q(q));
  {body}
endmodule
"""


def _clocked(statement: str) -> str:
    return _rtl(f"always @(posedge clk) {statement}")


def _bit_write(index: str) -> str:
    return _rtl(
        f"reg [1:0] m; always @(posedge clk) begin m[{index}] <= d; y <= m[a]; end"
    )


def _memory_write(address: str) -> str:
    return _rtl(
        "reg m [0:1]; initial begin m[0] = 1'b0; m[1] = 1'b0; end "
        f"always @(posedge clk) m[{address}] <= d; assign y = m[a];",
        ports="output y",
    )


#: ``{construct: (gold, same gate, different gate)}`` for each other refusal
#: of a released value that the opt-in lifts.
_LIFTED = {
    "case-equality": (
        _clocked("y <= (q === 1'b1) ? d : a;"),
        _clocked("y <= q ? d : a;"),
        _clocked("y <= q ? a : d;"),
    ),
    "procedural-if": (
        _clocked("if (q) y <= d; else y <= a;"),
        _clocked("y <= q ? d : a;"),
        _clocked("if (!q) y <= d; else y <= a;"),
    ),
    "bit-write-index": (_bit_write("q"), _bit_write("q"), _bit_write("!q")),
    "memory-write-address": (
        _memory_write("q"),
        _memory_write("q"),
        _memory_write("!q"),
    ),
}


@needs_yosys
@pytest.mark.parametrize("construct", _LIFTED)
def test_every_released_value_decision_is_lifted(tmp_path, construct):
    gold, same, different = _LIFTED[construct]

    with pytest.raises(equiv.EquivError, match="released"):
        equiv.run_equiv(_request(tmp_path, gold, same, two_state=False))

    assert equiv.run_equiv(_request(tmp_path, gold, same))["status"] == "equivalent"
    assert (
        equiv.run_equiv(_request(tmp_path, gold, different))["status"] != "equivalent"
    )


@needs_yosys
def test_a_clock_difference_stage_1_cannot_see_is_caught(tmp_path):
    """``equiv_induct`` ignores clocks and pairs no wire here but ``y``; the
    transition check, which compares every flip-flop's clock, decides."""

    def gated(wire: str, operator: str) -> str:
        return _rtl(f"wire {wire} = clk {operator} q; always @(posedge {wire}) y <= d;")

    report = equiv.run_equiv(_request(tmp_path, gated("g1", "&"), gated("g2", "|")))

    assert report["status"] != "equivalent"
    assert report["transition_check"]["status"] == "not_proven"


def _two_macros(wiring: str) -> str:
    return f"""\
module top (input clk, input d, input a, output reg y);
  wire q, r, s, w;
  mac u_k (.clk(clk), .a(d), .q(s));
  mac u_m (.clk(clk), .a(d), .q(q));
  mac u_n (.clk(clk), .a(w), .q(r));
  {wiring}
  always @(posedge clk) y <= r ^ q ^ s;
endmodule
"""


@needs_yosys
@pytest.mark.parametrize(
    ("gold", "gate", "equivalent"),
    [
        ("assign w = q & a;", "assign w = a & q;", True),
        ("reg h; always @(posedge clk) h <= q; assign w = h;",) * 2 + (True,),
        ("assign w = q;", "assign w = ~~q;", True),
        ("assign w = q & a;", "assign w = q | a;", False),
        ("assign w = q;", "assign w = s;", False),
    ],
    ids=["logic", "register", "wire-as-inverter-pair", "other-logic", "other-source"],
)
def test_paths_between_cut_macros_are_compared(tmp_path, gold, gate, equivalent):
    report = equiv.run_equiv(
        _request(
            tmp_path,
            _two_macros(gold),
            _two_macros(gate),
            opaque_cut=["u_k", "u_m", "u_n"],
        )
    )

    assert (report["status"] == "equivalent") is equivalent
    assert report["gold"]["opaque_cut"][ECHO] is True


def _feedback(wiring: str) -> str:
    return f"""\
module top (input clk, input d, output reg y);
  wire q, w;
  mac u_m (.clk(clk), .a(w), .q(q));
  {wiring}
  always @(posedge clk) y <= q ^ d;
endmodule
"""


@needs_yosys
@pytest.mark.parametrize(
    ("gold", "gate", "equivalent"),
    [
        ("assign w = q;", "assign w = ~~q;", True),
        ("buf b0 (w, q);", "assign w = q;", True),
        ("assign w = q;", "assign w = ~q;", False),
        ("assign w = q;", "assign w = 1'b1;", False),
    ],
    ids=["inverter-pair", "gate-primitive", "inverter", "constant"],
)
def test_feedback_is_compared_rather_than_matched(tmp_path, gold, gate, equivalent):
    report = equiv.run_equiv(_request(tmp_path, _feedback(gold), _feedback(gate)))

    assert (report["status"] == "equivalent") is equivalent


@needs_yosys
@pytest.mark.parametrize(
    ("gold", "gate", "message"),
    [
        ("assign w = q ? d : 1'bx;",) * 2 + ("unknown 'x'",),
        ("assign w = d ? q : 1'bz;",) * 2 + ("tristate",),
        ("bufif1 b0 (w, q, 1'b0);", "assign w = q;", "open on gold"),
        ("", "assign w = q;", "open on gold"),
    ],
    ids=["x-pin", "tristate-pin", "disabled-buffer", "open-pin"],
)
def test_the_other_refusals_still_apply(tmp_path, gold, gate, message):
    with pytest.raises(equiv.EquivError, match=message):
        equiv.run_equiv(_request(tmp_path, _feedback(gold), _feedback(gate)))
    assert not (tmp_path / ".klt" / "equiv" / "equiv_seq_stage1.ys").exists()


@needs_yosys
def test_the_opt_in_is_refused_without_a_cut_or_on_the_other_engine(tmp_path):
    with pytest.raises(equiv.EquivError, match="requires request.opaque_cut"):
        equiv.run_equiv(_request(tmp_path, _CLOCK_GATE, opaque_cut=None))
    with pytest.raises(equiv.EquivError, match='requires engine "yosys-sequential"'):
        equiv.run_equiv(_request(tmp_path, _CLOCK_GATE, engine="yosys"))


@needs_yosys
def test_check_rerun_and_resume_do_not_carry_the_assumption_across(tmp_path):
    """A pair both requests can prove, so only the assumption differs."""
    design = _top("DFFX f0 (.CLK(clk), .D(q), .Q(y)); assign z = d;")
    with_it = _request(tmp_path, design, name="with.json")
    without = _request(tmp_path, design, two_state=None, name="without.json")

    for request, stage in ((with_it, 0), (with_it, 1), (without, 0), (with_it, 0)):
        report = equiv.run_equiv(request, resume=True)
        assert report["status"] == "equivalent"
        assert report["resume"]["resumed_stage"] == stage

    for name, matching, other in (
        ("assumed.json", with_it, without),
        ("plain.json", without, with_it),
    ):
        report = equiv.run_equiv(matching)
        assert (ECHO in report["gold"]["opaque_cut"]) is (matching == with_it)
        committed = _write(tmp_path / name, json.dumps(report))
        assert equiv.check_equiv_report(committed, matching)["status"] == "match"
        drifted = equiv.check_equiv_report(committed, other)
        assert drifted["status"] == "drifted"
        assert [c["field"] for c in drifted["checks"] if not c["match"]] == [
            f"gold.opaque_cut.{ECHO}",
            f"gate.opaque_cut.{ECHO}",
        ]
        assert equiv.rerun_equiv_report(committed, matching)["status"] == "match"
        assert equiv.rerun_equiv_report(committed, other)["status"] == "drifted"
