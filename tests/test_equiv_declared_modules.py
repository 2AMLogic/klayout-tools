"""Declared modules on a `klt equiv` side (issue #9652).

``klt synthesize --verify-equivalence`` needs to hand the equivalence step the
modules the synthesis script declares before ``hierarchy`` -- a library cell
the RTL names, and a hard macro. A side therefore accepts ``liberty_fallback``
(read *after* the sources, ``-ignore_redef``), ``blackbox_verilog`` and
``blackbox_liberty`` (opaque ``-lib`` modules); and a proof that stops at an
opaque instance is ``"inconclusive"`` naming it, not an ``EquivError``.

Pure plumbing tests first (no Yosys), then live-Yosys runs on tiny hand-written
fixtures (a Yosys binary only, no PDK).
"""

from __future__ import annotations

import shutil

import pytest

from klayout_tools import equiv
from klayout_tools.equiv_opaque import opaque_cell_diagnostic
from klayout_tools.equiv_report import _resolve_side
from klayout_tools.equiv_stage import stage_fingerprint
from klayout_tools.equiv_yosys import _side_prep_lines
from test_synthesize_equiv_gate import _write, _write_request

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed"
)

# A two-cell liberty Yosys can expand (`function` strings) with no PDK.
_MINI_LIBERTY = """\
library (mini) {
  cell (mini__and2) {
    area : 1.0;
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (X) { direction : output; function : "(A&B)"; }
  }
  cell (mini__or2) {
    area : 1.0;
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (X) { direction : output; function : "(A|B)"; }
  }
}
"""

_BLACKBOX = """\
(* blackbox *)
module sram_256x32 (input [3:0] A, output [3:0] Q);
endmodule
"""

_MACRO_COMB = """\
module comb (input wire [3:0] a, input wire b, output wire [3:0] y);
  wire [3:0] q;
  sram_256x32 u_sram (.A(a), .Q(q));
  assign y = q ^ {4{b}};
endmodule
"""

_MACRO_SEQ = """\
module seq (input wire clk, input wire [3:0] d, output reg [3:0] y);
  reg [3:0] r;
  wire [3:0] q;
  sram_256x32 u_sram (.A(r), .Q(q));
  always @(posedge clk) begin
    r <= d;
    y <= q;
  end
endmodule
"""

# The RTL stubs `mini__and2` itself and names `mini__or2` bare: only the
# latter needs the liberty, and the liberty must not clobber the former.
_MIXED_RTL = """\
module mini__and2 (input A, input B, output X);
  assign X = A & B;
endmodule
module mixed (input wire a, input wire b, input wire c, output wire y);
  wire t;
  mini__and2 u_and (.A(a), .B(b), .X(t));
  mini__or2 u_or (.A(t), .B(c), .X(y));
endmodule
"""

_MIXED_GATE = """\
module mixed (input wire a, input wire b, input wire c, output wire y);
  wire t;
  mini__and2 u_and (.A(a), .B(b), .X(t));
  mini__or2 u_or (.A(t), .B(c), .X(y));
endmodule
"""


# --- request / script plumbing (no Yosys) -----------------------------------


def test_resolve_side_omits_undeclared_keys(tmp_path):
    _write(tmp_path / "a.v", "module a; endmodule\n")
    side = _resolve_side({"sources": ["a.v"], "top": "a"}, str(tmp_path), "gold")
    assert set(side) == {"top", "sources", "liberty", "parameters", "defines"}


def test_resolve_side_resolves_declared_files(tmp_path):
    for name in ("a.v", "bb.v", "m.lib", "cells.lib"):
        _write(tmp_path / name, "\n")
    side = _resolve_side(
        {
            "sources": ["a.v"],
            "top": "a",
            "liberty_fallback": "cells.lib",
            "blackbox_verilog": ["bb.v"],
            "blackbox_liberty": ["m.lib"],
        },
        str(tmp_path),
        "gate",
    )
    assert side["liberty_fallback"] == str(tmp_path / "cells.lib")
    assert side["blackbox_verilog"] == [str(tmp_path / "bb.v")]
    assert side["blackbox_liberty"] == [str(tmp_path / "m.lib")]


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("blackbox_verilog", [], r"gold\.blackbox_verilog must be a non-empty array"),
        ("blackbox_liberty", "m.lib", r"gold\.blackbox_liberty must be a non-empty"),
        ("blackbox_verilog", [""], r"gold\.blackbox_verilog\[0\] must be a non-empty"),
        ("blackbox_verilog", ["nope.v"], r"gold\.blackbox_verilog\[0\] not found"),
        ("liberty_fallback", "nope.lib", r"gold\.liberty_fallback not found"),
        ("liberty_fallback", 3, r"gold\.liberty_fallback must be a non-empty string"),
    ],
)
def test_resolve_side_rejects_bad_declarations(tmp_path, field, value, message):
    _write(tmp_path / "a.v", "module a; endmodule\n")
    spec = {"sources": ["a.v"], "top": "a", field: value}
    with pytest.raises(equiv.EquivError, match=message):
        _resolve_side(spec, str(tmp_path), "gold")


def test_side_script_is_unchanged_without_declarations():
    side = {"top": "t", "sources": ["/a.v"], "liberty": None}
    assert _side_prep_lines("gold", side, {}) == [
        "read_verilog -nowb /a.v",
        "setattr -mod -unset whitebox =A:whitebox",
        "hierarchy -check -top t",
        "proc",
        # Issue #10911: stops at a blackbox instance nothing declares.
        "select -assert-none =* * %d %C * %i",
        "memory_map -rom-only",
        "opt_clean",
        # Issue #10919: cleared on modules and on cells before `flatten`.
        "setattr -mod -unset keep_hierarchy",
        "setattr -unset keep_hierarchy */*",
        "flatten",
        "opt_clean",
        "design -stash gold_design",
    ]


def test_side_script_reads_declarations_after_sources_before_hierarchy():
    side = {
        "top": "t",
        "sources": ["/a.v"],
        "liberty": None,
        "liberty_fallback": "/cells.lib",
        "blackbox_verilog": ["/bb.v"],
        "blackbox_liberty": ["/m.lib"],
    }
    lines = _side_prep_lines("gold", side, {})
    assert lines[:5] == [
        "read_verilog -nowb /a.v",
        "setattr -mod -unset whitebox =A:whitebox",
        "read_liberty -ignore_miss_func -ignore_redef /cells.lib",
        "read_verilog -lib -nowb /bb.v",
        "read_liberty -lib /m.lib",
    ]
    assert lines.index("hierarchy -check -top t") > 4


def test_stage_fingerprint_follows_declarations(tmp_path):
    lib = tmp_path / "m.lib"
    lib.write_text("one\n", encoding="utf-8")
    plain = {"top": "t", "sources": [str(lib)], "liberty": None}
    declared = {**plain, "blackbox_liberty": [str(lib)]}

    def fingerprint(gold):
        return stage_fingerprint(
            gold=gold,
            gate=plain,
            port_map=None,
            effective_timeout_s=1,
            engine="yosys-sequential",
            engine_version="0.67",
            induction_depth=1,
            sim_backend="iverilog",
        )

    assert fingerprint(plain) != fingerprint(declared)
    before = fingerprint(declared)
    lib.write_text("two\n", encoding="utf-8")
    assert fingerprint(declared) != before


def _mini_liberty(tmp_path) -> str:
    return _write(tmp_path / "mini.lib", _MINI_LIBERTY)


_DECLARED = {"blackbox_verilog": ["/bb.v"]}


@pytest.mark.parametrize(
    ("stderr", "cell", "cell_type"),
    [
        (
            "ERROR: No SAT model available for cell gate.u_sram (sram_256x32).",
            "gate.u_sram",
            "sram_256x32",
        ),
        (
            "ERROR: No SAT model available for cell u_sram_gate (sram_256x32).",
            "u_sram_gate",
            "sram_256x32",
        ),
    ],
)
def test_opaque_diagnostic_names_the_cell_and_type(stderr, cell, cell_type):
    diagnostic = opaque_cell_diagnostic("", stderr, _DECLARED, {})
    assert diagnostic["code"] == "opaque_cell_unprovable"
    assert f"'{cell}'" in diagnostic["message"]
    assert f"'{cell_type}'" in diagnostic["message"]


def test_opaque_diagnostic_is_none_without_a_declared_blackbox():
    stderr = "ERROR: No SAT model available for cell gate.u (x)."
    assert opaque_cell_diagnostic("", stderr, {}, {}) is None


def test_opaque_diagnostic_is_none_for_any_other_error():
    assert (
        opaque_cell_diagnostic("", "ERROR: something else", _DECLARED, _DECLARED)
        is None
    )


# --- live Yosys, hand-written fixtures --------------------------------------


@needs_yosys
def test_fallback_liberty_keeps_an_rtl_stub_and_resolves_a_bare_cell(tmp_path):
    liberty = _mini_liberty(tmp_path)
    _write(tmp_path / "mixed.v", _MIXED_RTL)
    _write(tmp_path / "mixed_gate.v", _MIXED_GATE)
    gate = {"sources": ["mixed_gate.v"], "top": "mixed", "liberty": liberty}
    gold = {"sources": ["mixed.v"], "top": "mixed"}

    ok = _write_request(
        tmp_path / "ok.json",
        {"gold": {**gold, "liberty_fallback": liberty}, "gate": gate},
    )
    assert equiv.run_equiv(ok)["status"] == "equivalent"

    # The same liberty as `gold.liberty` is read *first*, so the stub is a
    # re-definition -- the reason this is its own, later-read field.
    first = _write_request(
        tmp_path / "first.json", {"gold": {**gold, "liberty": liberty}, "gate": gate}
    )
    with pytest.raises(equiv.EquivError, match="Re-definition of module"):
        equiv.run_equiv(first)

    bare = _write_request(tmp_path / "bare.json", {"gold": gold, "gate": gate})
    with pytest.raises(equiv.EquivError, match="is not part of the design"):
        equiv.run_equiv(bare)


@needs_yosys
@pytest.mark.parametrize(
    ("top", "rtl", "engine"),
    [("comb", _MACRO_COMB, "yosys"), ("seq", _MACRO_SEQ, "yosys-sequential")],
)
def test_declared_macro_is_inconclusive_naming_the_opaque_cell(
    tmp_path, top, rtl, engine
):
    _write(tmp_path / "bb.v", _BLACKBOX)
    _write(tmp_path / "rtl.v", rtl)
    side = {"sources": ["rtl.v"], "top": top, "blackbox_verilog": ["bb.v"]}
    request = _write_request(
        tmp_path / "eq.json", {"gold": side, "gate": side, "engine": engine}
    )

    report = equiv.run_equiv(request)

    assert report["status"] == "inconclusive"
    assert report["counterexample"] is None
    # Both sides instantiate the macro, so each is named (issue #10887).
    opaque = [
        d["message"]
        for d in report["diagnostics"]
        if d["code"] == "opaque_cell_unprovable"
    ]
    assert all("'sram_256x32'" in message for message in opaque)
    assert "cell 'gold.u_sram'" in opaque[0]
    assert "cell 'gate.u_sram'" in opaque[1]


@needs_yosys
def test_a_declared_but_uninstantiated_macro_still_resumes_from_the_record(tmp_path):
    """The opaque-instance check (#10887) runs before the stage record is
    read and, finding nothing, leaves the resume path as it was."""
    _write(tmp_path / "bb.v", _BLACKBOX)
    rtl = (
        "module seq(input wire clk, input wire [3:0] d, output reg [3:0] y);\n"
        "  always @(posedge clk) y <= d ^ 4'h3;\n"
        "endmodule\n"
    )
    _write(tmp_path / "rtl.v", rtl)
    side = {"sources": ["rtl.v"], "top": "seq", "blackbox_verilog": ["bb.v"]}
    request = _write_request(
        tmp_path / "eq.json", {"gold": side, "gate": side, "engine": "yosys-sequential"}
    )
    assert equiv.run_equiv(request)["status"] == "equivalent"

    resumed = equiv.run_equiv(request, resume=True)

    assert resumed["status"] == "equivalent"
    assert resumed["resume"]["resumed_stage"] == 1
    assert resumed["diagnostics"] == []
