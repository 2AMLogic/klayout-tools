"""Liberty buffers on the direct macro wiring of a ``klt equiv`` opaque cut
(issue #11734).

A Liberty cell whose ``function`` passes its input through is read as a wire,
so a macro's own feedback and a macro-to-macro wire may carry one. Its
two-state ``function`` cannot say what the physical cell does with a released
(``z``) output, so the report's ``diagnostics`` name the side, the instance
and the input bits where that was assumed. A buffer anywhere else, and a
plain ``assign``, assume nothing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import equiv
from klayout_tools.equiv_opaque_buffers import (
    CODE,
    recorded_assumptions,
    tag_liberty_reads,
)
from klayout_tools.equiv_yosys import _side_read_lines
from test_equiv_opaque_cut import needs_yosys
from test_synthesize_equiv_gate import _write, _write_request

#: ``BUFP`` spells the identity the way the sky130 libraries do.
_LIBERTY = """\
library (cells) {
  cell (BUFX) {
    pin (A) { direction : input; }
    pin (X) { direction : output; function : "A"; }
  }
  cell (BUFP) {
    pin (A) { direction : input; }
    pin (X) { direction : output; function : "(A)"; }
  }
  cell (INVX) {
    pin (A) { direction : input; }
    pin (X) { direction : output; function : "!A"; }
  }
}
"""

_MACRO = """\
(* blackbox *)
module mac (input wire clk, input wire B, output wire Q);
endmodule
"""

_PLAIN = "assign w = q;"
_ONE = "BUFX b0 (.A(q), .X(w));"
_TWO = "BUFX b0 (.A(q), .X(m)); BUFP b1 (.A(m), .X(w));"
_INVERTED = "INVX b0 (.A(q), .X(w));"


def _self_feedback(wiring: str) -> str:
    """``u_m`` reads its own output through ``wiring`` (``q`` to ``w``)."""
    return f"""\
module top (input wire clk, input wire d, output reg y);
  wire q, w, m;
  mac u_m (.clk(clk), .B(w), .Q(q));
  {wiring}
  always @(posedge clk) y <= q ^ d;
endmodule
"""


def _macro_to_macro(wiring: str) -> str:
    """``u_n`` reads ``u_m``'s output through ``wiring`` (``q`` to ``w``)."""
    return f"""\
module top (input wire clk, input wire d, output reg y);
  wire q, w, m, r;
  mac u_m (.clk(clk), .B(d), .Q(q));
  mac u_n (.clk(clk), .B(w), .Q(r));
  {wiring}
  always @(posedge clk) y <= r;
endmodule
"""


#: ``(design, request.opaque_cut, the instance that reads the wire)``.
_KINDS = {
    "self-feedback": (_self_feedback, "u_m", "u_m"),
    "macro-to-macro": (_macro_to_macro, ["u_m", "u_n"], "u_n"),
}


def _request(
    tmp_path: Path,
    gold: str,
    gate: str,
    opaque_cut: str | list[str],
    *,
    macro: str = _MACRO,
    liberty_field: str = "liberty",
) -> str:
    """A cut request; a side that instantiates a cell reads the library."""
    _write(tmp_path / "cells.lib", _LIBERTY)
    _write(tmp_path / "mac.v", macro)
    request: dict = {"engine": "yosys-sequential", "opaque_cut": opaque_cut}
    for label, rtl in (("gold", gold), ("gate", gate)):
        _write(tmp_path / f"{label}.v", rtl)
        side = {
            "sources": [f"{label}.v"],
            "top": "top",
            "blackbox_verilog": ["mac.v"],
        }
        if "BUF" in rtl or "INV" in rtl:
            side[liberty_field] = "cells.lib"
        request[label] = side
    return _write_request(tmp_path / "eq.json", request)


def _disclosed(report: dict) -> list[str]:
    """The disclosures' messages up to the explanation they all share."""
    found = [d for d in report["diagnostics"] if d["code"] == CODE]
    assert all(d["severity"] == "warning" for d in found)
    assert all("assumed to be a plain wire" in d["message"] for d in found)
    return [d["message"].split(" passes through")[0] for d in found]


def _where(side: str, instance: str, bits: str = "bit 0") -> str:
    return (
        f"request.opaque_cut '{instance}': on {side}, the direct macro wiring "
        f"to input 'B' {bits}"
    )


@needs_yosys
@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize(
    ("gold", "gate", "sides"),
    [
        (_PLAIN, _ONE, ["gate"]),
        (_PLAIN, _TWO, ["gate"]),
        (_ONE, _PLAIN, ["gold"]),
        (_TWO, _ONE, ["gold", "gate"]),
    ],
    ids=["gate-one", "gate-two", "gold-one", "both"],
)
def test_a_liberty_buffer_on_macro_wiring_is_disclosed(
    tmp_path, kind, gold, gate, sides
):
    design, cut, reader = _KINDS[kind]

    report = equiv.run_equiv(_request(tmp_path, design(gold), design(gate), cut))

    assert report["status"] == "equivalent"
    assert _disclosed(report) == [_where(side, reader) for side in sides]


@needs_yosys
@pytest.mark.parametrize("kind", _KINDS)
def test_a_plain_assign_assumes_nothing(tmp_path, kind):
    design, cut, _ = _KINDS[kind]

    report = equiv.run_equiv(
        _request(tmp_path, design(_PLAIN), design(_PLAIN), cut),
    )

    assert report["status"] == "equivalent"
    assert _disclosed(report) == []


@needs_yosys
@pytest.mark.parametrize(
    ("kind", "refusal"),
    [
        ("self-feedback", "a macro output reaches input 'B' bit 0 through logic"),
        (
            "macro-to-macro",
            "an output of a cut macro reaches input 'B' bit 0 through logic",
        ),
    ],
)
def test_an_inverting_cell_stays_refused(tmp_path, kind, refusal):
    design, cut, _ = _KINDS[kind]
    request = _request(tmp_path, design(_PLAIN), design(_INVERTED), cut)

    with pytest.raises(equiv.EquivError, match=refusal):
        equiv.run_equiv(request)


@needs_yosys
@pytest.mark.parametrize("kind", _KINDS)
def test_a_resumed_run_carries_the_same_disclosure(tmp_path, kind):
    design, cut, reader = _KINDS[kind]
    request = _request(tmp_path, design(_PLAIN), design(_TWO), cut)

    fresh = equiv.run_equiv(request, resume=True)
    resumed = equiv.run_equiv(request, resume=True)

    assert fresh["resume"]["resumed_stage"] == 0
    assert resumed["resume"]["resumed_stage"] == 1
    assert _disclosed(fresh) == [_where("gate", reader)]
    assert resumed["diagnostics"] == fresh["diagnostics"]


@needs_yosys
def test_a_verdict_other_than_equivalent_carries_the_disclosure_too(tmp_path):
    gate = _self_feedback(_ONE).replace("y <= q ^ d;", "y <= q ^ ~d;")

    report = equiv.run_equiv(
        _request(tmp_path, _self_feedback(_PLAIN), gate, "u_m"),
    )

    assert report["status"] == "counterexample"
    assert _disclosed(report) == [_where("gate", "u_m")]


@needs_yosys
def test_buffered_cut_stops_at_an_unselected_inline_blackbox(tmp_path):
    spare = "mac u_spare (.clk(clk), .B(d), .Q());"
    gold = _write(tmp_path / "gold.v", _MACRO + _self_feedback(_PLAIN))
    gate = _write(tmp_path / "gate.v", _MACRO + _self_feedback(f"{_ONE} {spare}"))
    liberty = _write(tmp_path / "cells.lib", _LIBERTY)
    request = _write_request(
        tmp_path / "eq.json",
        {
            "engine": "yosys-sequential",
            "opaque_cut": "u_m",
            "gold": {"top": "top", "sources": [gold]},
            "gate": {"top": "top", "sources": [gate], "liberty": liberty},
        },
    )

    report = equiv.run_equiv(request)

    assert report["status"] == "inconclusive"
    opaque = [d for d in report["diagnostics"] if d["code"] == "opaque_cell_unprovable"]
    assert len(opaque) == 1
    assert "'gate.u_spare'" in opaque[0]["message"]
    assert _disclosed(report) == [_where("gate", "u_m")]


#: Buffers on a design input and the clock into the macro, and on a macro
#: output to a design output.
_BUFFERS_ELSEWHERE = """\
module top (input wire clk, input wire d, output wire o, output reg y);
  wire q, w, ck;
  BUFX b0 (.A(d), .X(w));
  BUFX b1 (.A(clk), .X(ck));
  BUFP b2 (.A(q), .X(o));
  mac u_m (.clk(ck), .B(w), .Q(q));
  always @(posedge clk) y <= q;
endmodule
"""
_ASSIGNS_ELSEWHERE = (
    _BUFFERS_ELSEWHERE.replace("BUFX b0 (.A(d), .X(w));", "assign w = d;")
    .replace("BUFX b1 (.A(clk), .X(ck));", "assign ck = clk;")
    .replace("BUFP b2 (.A(q), .X(o));", "assign o = q;")
)
#: The macro's feedback is a direct wire; the buffer hangs off the same net.
_BUFFER_BESIDE = _BUFFERS_ELSEWHERE.replace(".B(w)", ".B(q)")
_ASSIGN_BESIDE = _ASSIGNS_ELSEWHERE.replace(".B(w)", ".B(q)")


@needs_yosys
@pytest.mark.parametrize(
    ("gold", "gate"),
    [
        (_ASSIGNS_ELSEWHERE, _BUFFERS_ELSEWHERE),
        (_ASSIGN_BESIDE, _BUFFER_BESIDE),
    ],
    ids=["no-macro-wiring", "beside-macro-wiring"],
)
def test_a_buffer_off_the_macro_wiring_is_not_disclosed(tmp_path, gold, gate):
    report = equiv.run_equiv(_request(tmp_path, gold, gate, "u_m"))

    assert report["status"] == "equivalent"
    assert _disclosed(report) == []


_BUS_MACRO = _MACRO.replace(
    "input wire B, output wire Q", "input wire [1:0] B, output wire [1:0] Q"
)


def _bus(wiring: str) -> str:
    return f"""\
module top (input wire clk, output reg [1:0] y);
  wire [1:0] q, w;
  mac u_m (.clk(clk), .B(w), .Q(q));
  {wiring}
  always @(posedge clk) y <= q;
endmodule
"""


@needs_yosys
@pytest.mark.parametrize(
    ("wiring", "bits"),
    [
        ("assign w[0] = q[0]; BUFX b1 (.A(q[1]), .X(w[1]));", "bit 1"),
        ("BUFX b0 (.A(q[0]), .X(w[0])); BUFX b1 (.A(q[1]), .X(w[1]));", "bits 0, 1"),
    ],
    ids=["one-bit", "both-bits"],
)
def test_the_disclosure_names_the_buffered_bits(tmp_path, wiring, bits):
    request = _request(
        tmp_path, _bus("assign w = q;"), _bus(wiring), "u_m", macro=_BUS_MACRO
    )

    report = equiv.run_equiv(request)

    assert report["status"] == "equivalent"
    assert _disclosed(report) == [_where("gate", "u_m", bits)]


#: A netlist module of the design's own around the library cell.
_WRAPPED = (
    _self_feedback("wrap u_w (.a(q), .y(w));")
    + """\
module wrap (input wire a, output wire y);
  BUFX b0 (.A(a), .X(y));
endmodule
"""
)


@needs_yosys
@pytest.mark.parametrize("liberty_field", ["liberty", "liberty_fallback"])
def test_a_nested_buffer_is_disclosed_from_either_liberty_field(
    tmp_path, liberty_field
):
    request = _request(
        tmp_path,
        _self_feedback(_PLAIN),
        _WRAPPED,
        "u_m",
        liberty_field=liberty_field,
    )

    report = equiv.run_equiv(request)

    assert report["status"] == "equivalent"
    assert _disclosed(report) == [_where("gate", "u_m")]


def test_only_the_reads_that_build_liberty_logic_are_tagged():
    side = {
        "top": "top",
        "sources": ["/a.v"],
        "liberty": "/cells.lib",
        "liberty_fallback": "/fallback.lib",
        "blackbox_liberty": ["/macro.lib"],
    }
    commands = _side_read_lines(side, marker="klt_marker")

    tagged = tag_liberty_reads(commands)

    changed = [new for old, new in zip(commands, tagged, strict=True) if old != new]
    assert [line.split()[-1] for line in changed] == ["/cells.lib", "/fallback.lib"]
    assert all("-setattr klt_opaque_cut_liberty " in line for line in changed)


def test_a_side_without_a_cut_assumed_nothing():
    assert recorded_assumptions({"top": "t"}, {"top": "t", "opaque_cut": None}) == []
