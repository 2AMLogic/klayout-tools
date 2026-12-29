"""The proofs a validated ``opaque_cut`` produces (issue #10869).

Live Yosys runs on the fixtures of ``tests/test_equiv_opaque_cut.py``: each
macro output is fed from one shared unconstrained input on both sides and
every macro input bit is compared with the design's own outputs, so a design
that is ``"inconclusive"`` without the cut gets a verdict around the instance.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_sequential
from klayout_tools.cli import main
from klayout_tools.equiv_transition import ANALYSIS_SCRIPT
from klayout_tools.synthesize import SynthesizeError, run_synthesize
from test_equiv_declared_modules import _BLACKBOX as _SYNTH_BLACKBOX
from test_equiv_declared_modules import _MACRO_SEQ as _SYNTH_MACRO_SEQ
from test_equiv_opaque_cut import (
    _CUT_ECHO,
    _CUT_PORTS,
    _ROM_BLACKBOX,
    _SEQ_INPUT_MUTATED,
    _SEQ_OUTPUT_MUTATED,
    _commit,
    _request,
    needs_yosys,
)
from test_synthesize_equiv_declarations import (  # noqa: F401  (_pdk is a fixture)
    _pdk,
    needs_pdk,
)
from test_synthesize_equiv_gate import _write, _write_request


@needs_yosys
@pytest.mark.parametrize(
    ("cut", "status"), [(None, "inconclusive"), ("u_sram", "equivalent")]
)
def test_named_cut_turns_an_inconclusive_macro_proof_into_a_verdict(
    tmp_path, cut, status
):
    report = equiv.run_equiv(_request(tmp_path, opaque_cut=cut))

    assert report["status"] == status
    assert report["counterexample"] is None
    if cut is None:
        assert "opaque_cut" not in report["gold"]
        assert [d["code"] for d in report["diagnostics"]] == [
            "opaque_cell_unprovable"
        ] * 2
        return
    assert report["diagnostics"] == []
    assert report["gold"]["opaque_cut"] == _CUT_ECHO
    assert report["gate"]["opaque_cut"] == _CUT_ECHO


@needs_yosys
def test_text_output_states_the_cut_and_its_assumption(tmp_path, capsys):
    request = _request(tmp_path, opaque_cut="u_sram")

    assert main(["equiv", request, "--format", "text"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[lines.index("status: equivalent") + 1] == (
        "opaque_cut: instance=u_sram  module=sram_256x32  "
        "(verdict assumes both sides instantiate the same macro)"
    )


@needs_yosys
def test_cut_proves_a_combinational_design_on_the_sequential_engine(tmp_path):
    rtl = """\
module seq (input wire clk, input wire [3:0] d, output wire [3:0] y);
  wire [3:0] q;
  sram_256x32 u_sram (.A(d), .clk(clk), .Q(q));
  assign y = q ^ {4{clk}};
endmodule
"""
    report = equiv.run_equiv(_request(tmp_path, rtl=rtl, opaque_cut="u_sram"))

    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []


@needs_yosys
@pytest.mark.parametrize(
    ("gate_rtl", "diverging"),
    [
        (_SEQ_INPUT_MUTATED, "u_sram.A"),
        (_SEQ_OUTPUT_MUTATED, "y"),
    ],
    ids=["logic-feeding-a-macro-input", "logic-consuming-a-macro-output"],
)
def test_mutated_logic_around_the_macro_is_not_equivalent(
    tmp_path, gate_rtl, diverging
):
    """A change before a macro input shows on the compared input port; a
    change after a macro output shows on the design's own output. Both are
    replayed through the cut's escaped-identifier ports."""
    report = equiv.run_equiv(_request(tmp_path, gate_rtl=gate_rtl, opaque_cut="u_sram"))

    assert report["status"] == "counterexample"
    counterexample = report["counterexample"]
    assert diverging in counterexample["diverging_outputs"]
    assert counterexample["confirmed_by_simulation"] is True
    assert diverging in counterexample["simulation"]["diverging_outputs"]


@needs_yosys
def test_an_unselected_macro_keeps_the_opaque_cell_result(tmp_path):
    rtl = """\
module seq (input wire clk, input wire [3:0] d, input wire [7:0] addr,
            output reg [3:0] y, output wire [7:0] rd);
  reg [3:0] r;
  wire [3:0] q;
  wire [7:0] rom_q;
  sram_256x32 u_sram (.A(r), .clk(clk), .Q(q));
  rom_256x8 u_rom (.addr(addr), .data(rom_q));
  assign rd = rom_q;
  always @(posedge clk) begin
    r <= d;
    y <= q;
  end
endmodule
"""
    request = _request(
        tmp_path, rtl=rtl, extra_blackboxes=_ROM_BLACKBOX, opaque_cut="u_sram"
    )
    report = equiv.run_equiv(request)

    assert report["status"] == "inconclusive"
    assert report["gate"]["opaque_cut"] == _CUT_ECHO
    gold, gate = report["diagnostics"]
    for label, diagnostic in (("gold", gold), ("gate", gate)):
        assert diagnostic["code"] == "opaque_cell_unprovable"
        assert f"cell '{label}.u_rom' instantiates 'rom_256x8'" in diagnostic["message"]


@needs_yosys
@pytest.mark.parametrize("separator", [".", "/"])
@pytest.mark.parametrize("other", ["different", "missing", "identical"])
@pytest.mark.parametrize("multi", [False, True], ids=["string", "list"])
def test_cut_excludes_only_selected_copies_of_a_shared_submodule(
    tmp_path, separator, other, multi
):
    rtl = """\
module sub(input clk, input [3:0] d, output [3:0] q);
  sram_256x32 u_m(.A(d), .clk(clk), .Q(q));
endmodule
module seq(input clk, input [3:0] d, output [3:0] y);
  wire [3:0] unused;
  sub u_a(.clk(clk), .d(d), .q(y));
  sub u_b(.clk(clk), .d(d), .q(unused));
endmodule
"""
    selected = f"u_a{separator}u_m"
    if multi:
        rtl = rtl.replace(
            "  wire [3:0] unused;",
            "  wire [3:0] unused, also_unused;\n"
            "  sub u_c(.clk(clk), .d(d), .q(also_unused));",
        )
    gate = rtl
    if other == "different":
        gate = rtl.replace("u_b(.clk(clk), .d(d)", "u_b(.clk(clk), .d(~d)")
    elif other == "missing":
        gate = rtl.replace("  sub u_b(.clk(clk), .d(d), .q(unused));", "")
    request = _request(
        tmp_path,
        rtl=rtl,
        gate_rtl=gate,
        opaque_cut=[selected, f"u_c{separator}u_m"] if multi else selected,
    )
    if separator == "/":
        doc = json.loads(Path(request).read_text())
        for label in ("gold", "gate"):
            doc[label]["flatten_separator"] = separator
        _write_request(Path(request), doc)

    report = equiv.run_equiv(request, resume=True)

    assert report["status"] == "inconclusive"
    assert report["resume"]["resumed_stage"] == 0
    artifacts = report["artifacts"]
    assert artifacts["netlist_path"] is None
    assert "flatten" in Path(artifacts["script_path"]).read_text()
    assert Path(artifacts["log_path"]).is_file()
    messages = [d["message"] for d in report["diagnostics"]]
    assert f"cell 'gold.u_b{separator}u_m' instantiates 'sram_256x32'" in messages[0]
    if other == "missing":
        assert len(messages) == 1
        assert "gate instantiates no other declared blackbox" in messages[0]
    else:
        assert (
            f"cell 'gate.u_b{separator}u_m' instantiates 'sram_256x32'" in messages[1]
        )


@needs_yosys
@pytest.mark.parametrize("separator", [".", "/"])
def test_cut_is_not_hidden_by_an_escaped_sibling_name(tmp_path, separator):
    sep = separator
    rtl = f"""\
module sub(input clk, input [3:0] d, output [3:0] q);
  sram_256x32 \\b{sep}c (.A(d), .clk(clk), .Q(q));
endmodule
module seq(input clk, input [3:0] d, output [3:0] y);
  wire [3:0] unused;
  sub a(.clk(clk), .d(d), .q(y));
  sub \\a{sep}b (.clk(clk), .d(d), .q(unused));
endmodule
"""
    gate = "\n".join(x for x in rtl.split("\n") if ".q(unused)" not in x)
    request = _request(tmp_path, rtl=rtl, gate_rtl=gate, opaque_cut=f"a{sep}b{sep}c")
    doc = json.loads(Path(request).read_text())
    for label in ("gold", "gate"):
        doc[label]["flatten_separator"] = sep
    _write_request(Path(request), doc)

    report = equiv.run_equiv(request)

    assert report["status"] == "inconclusive"
    [diagnostic] = report["diagnostics"]
    assert f"cell 'gold.a{sep}b{sep}b{sep}c' instantiates" in diagnostic["message"]


@needs_yosys
def test_cut_cannot_hide_a_zero_attribute_stub_flatten_would_remove(tmp_path):
    rtl = """\
module seq(input clk, input [3:0] d, output [3:0] y);
  sram_256x32 u_sram(.A(d), .clk(clk), .Q(y));
  spare u_spare(.A(d));
endmodule
"""
    project = tmp_path / "cut dir"
    project.mkdir()
    request = _request(
        project,
        rtl=rtl,
        gate_rtl=rtl.replace("  spare u_spare(.A(d));", ""),
        extra_blackboxes="(* blackbox=0 *) module spare(input [3:0] A); endmodule\n",
        opaque_cut="u_sram",
    )

    report = equiv.run_equiv(request)

    assert report["status"] == "inconclusive"
    [diagnostic] = report["diagnostics"]
    assert "cell 'gold.u_spare' instantiates 'spare'" in diagnostic["message"]


@needs_yosys
def test_elapsed_includes_the_planning_pass(tmp_path, monkeypatch):
    # A marked planning time, not two runs' wall clocks: those vary with load.
    plan = equiv.plan_opaque_cut

    def timed_plan(*args):
        elapsed, revision = plan(*args)
        return elapsed + 1000, revision

    monkeypatch.setattr(equiv, "plan_opaque_cut", timed_plan)

    report = equiv.run_equiv(_request(tmp_path, opaque_cut="u_sram"))

    assert report["elapsed_s"] >= 1000


@needs_yosys
def test_check_reports_a_changed_selection(tmp_path):
    request = _request(tmp_path, name="cut.json", opaque_cut="u_sram")
    committed = _commit(tmp_path, equiv.run_equiv(request))
    matched = equiv.check_equiv_report(committed, request)
    assert matched["status"] == "match"
    assert [c["field"] for c in matched["checks"]][-2:] == [
        "gold.opaque_cut",
        "gate.opaque_cut",
    ]

    uncut = _request(tmp_path, name="uncut.json")
    drifted = equiv.check_equiv_report(committed, uncut)
    assert drifted["status"] == "drifted"
    assert [c["field"] for c in drifted["checks"] if not c["match"]] == [
        "gold.opaque_cut",
        "gate.opaque_cut",
    ]

    without_echo = json.loads(Path(committed).read_text(encoding="utf-8"))
    for label in ("gold", "gate"):
        del without_echo[label]["opaque_cut"]
    stale = _commit(tmp_path, without_echo)
    assert equiv.check_equiv_report(stale, request)["status"] == "drifted"
    plain = equiv.check_equiv_report(stale, uncut)
    assert plain["status"] == "match"
    assert not any(c["field"].endswith(".opaque_cut") for c in plain["checks"])


@needs_yosys
def test_resume_does_not_adopt_a_record_made_with_another_selection(tmp_path):
    """The record a cut run commits must not serve the same design without
    the cut: that request is a different proof."""
    cut = equiv.run_equiv(
        _request(tmp_path, name="cut.json", opaque_cut="u_sram"), resume=True
    )
    assert cut["status"] == "equivalent"
    record = json.loads(Path(cut["resume"]["record_path"]).read_text(encoding="utf-8"))
    assert record["classification"] == "all_proven"

    uncut = equiv.run_equiv(_request(tmp_path, name="uncut.json"), resume=True)

    assert uncut["resume"]["resumed_stage"] == 0
    assert uncut["status"] == "inconclusive"
    assert [d["code"] for d in uncut["diagnostics"]] == ["opaque_cell_unprovable"] * 2
    assert Path(uncut["resume"]["record_path"]).is_file()
    assert uncut["artifacts"]["netlist_path"] is None


@needs_yosys
@needs_pdk
def test_a_synthesize_netlist_proves_around_its_macro(
    tmp_path,
    _pdk,  # noqa: F811  (the fixture imported above)
):
    """The documented route for a `klt synthesize` netlist: the gate's own
    generated request, plus the selection, proves the netlist against the RTL
    it was synthesized from."""
    pdk, _liberty = _pdk
    _write(tmp_path / "bb.v", _SYNTH_BLACKBOX)
    _write(tmp_path / "seq.v", _SYNTH_MACRO_SEQ)
    request = _write_request(
        tmp_path / "synth.json",
        {
            "sources": ["seq.v"],
            "hdl_toplevel": "seq",
            "pdk": pdk,
            "macros": [{"verilog_blackbox": "bb.v"}],
        },
    )

    with pytest.raises(SynthesizeError, match="inconclusive"):
        run_synthesize(
            request, verify_equivalence=True, equiv_engine="yosys-sequential"
        )

    [generated] = tmp_path.glob(".klt/synthesize/*/equiv_request_seq.json")
    document = json.loads(generated.read_text(encoding="utf-8"))
    assert "opaque_cut" not in document
    document.update(engine="yosys-sequential", opaque_cut="u_sram")
    cut = _write_request(generated.with_name("equiv_request_cut.json"), document)

    report = equiv.run_equiv(str(cut))

    assert report["status"] == "equivalent"
    # That macro has no clock pin; everything else about the plan matches.
    expected = {
        **_CUT_ECHO,
        "ports": {k: v for k, v in _CUT_PORTS.items() if k != "clk"},
    }
    assert report["gold"]["opaque_cut"] == report["gate"]["opaque_cut"] == expected


@needs_yosys
def test_macro_input_survives_constant_rom_folding(tmp_path):
    rtl = """\
module seq(input clk, input [3:0] d, output reg [3:0] y);
  wire [3:0] q;
  sram_256x32 u_sram(.A(d), .clk(clk), .Q(q));
  reg [3:0] rom [0:1];
  initial begin rom[0] = 7; rom[1] = 7; end
  always @(posedge clk) y <= rom[q[0]];
endmodule
"""
    report = equiv.run_equiv(
        _request(
            tmp_path,
            rtl=rtl,
            gate_rtl=rtl.replace(".A(d)", ".A(~d)"),
            opaque_cut="u_sram",
        )
    )
    assert report["status"] == "counterexample"
    assert "u_sram.A" in report["counterexample"]["diverging_outputs"]


@needs_yosys
def test_same_named_cell_in_retained_hierarchy_is_refused(tmp_path):
    rtl = """\
(* keep_hierarchy *)
module sub(input clk, input [3:0] d, output [3:0] q);
  sram_256x32 u_sram(.A(d), .clk(clk), .Q(q));
endmodule
module seq(input clk, input [3:0] d, output [3:0] y);
  wire [3:0] q1, q2;
  sram_256x32 u_sram(.A(d), .clk(clk), .Q(q1));
  sub u_sub(.clk(clk), .d(d), .q(q2));
  assign y = q1 ^ q2;
endmodule
"""
    request = _request(
        tmp_path,
        rtl=rtl,
        gate_rtl=rtl.replace(".A(d)", ".A(~d)", 1),
        opaque_cut="u_sram",
    )
    with pytest.raises(
        equiv.EquivError, match=r"request\.opaque_cut.*u_sub.*sub.*flatten"
    ):
        equiv.run_equiv(request)


@needs_yosys
def test_resume_rejects_an_old_unverified_cut_then_reuses_the_checked_one(tmp_path):
    request = _request(tmp_path, opaque_cut="u_sram")
    report = equiv.run_equiv(request, resume=True)
    path = Path(report["resume"]["record_path"])
    record = json.loads(path.read_text(encoding="utf-8"))
    # Generated for these exact sources/options by the pre-validation fingerprinter.
    record["fingerprint"] = (
        "8a29a7a4a21d43af0212c8f3eb79e2489c4d7cd248517a654097927dc6178004"
    )
    _write(path, json.dumps(record))

    rebuilt = equiv.run_equiv(request, resume=True)
    assert rebuilt["resume"]["resumed_stage"] == 0
    assert "resume_stage_record_discarded" in [
        d["code"] for d in rebuilt["diagnostics"]
    ]
    assert equiv.run_equiv(request, resume=True)["resume"]["resumed_stage"] == 1


@needs_yosys
def test_nested_flattened_cut_pins_are_compared(tmp_path):
    rtl = """\
module sub(input clk, input [3:0] d, output [3:0] q);
  sram_256x32 u_sram(.A(d), .clk(clk), .Q(q));
endmodule
module seq(input clk, input [3:0] d, output [3:0] y);
  sub u_sub(.clk(clk), .d(d), .q(y));
endmodule
"""
    request = _request(
        tmp_path,
        rtl=rtl,
        gate_rtl=rtl.replace(".A(d)", ".A(~d)"),
        opaque_cut="u_sub.u_sram",
    )
    report = equiv.run_equiv(request)
    assert report["status"] == "counterexample"
    assert "u_sub.u_sram.A" in report["counterexample"]["diverging_outputs"]


@needs_yosys
@pytest.mark.parametrize("transition_first", [False, True])
@pytest.mark.parametrize("gate_input", ["constant", "different-init", "matching-init"])
def test_cut_checks_the_macro_input_from_the_first_edge_even_on_resume(
    tmp_path, gate_input, transition_first, monkeypatch
):
    gold = """\
module seq(input clk, output reg [3:0] y);
  reg armed = 0;
  wire [3:0] q;
  sram_256x32 u_sram(.clk(clk), .A({4{armed}}), .Q(q));
  always @(posedge clk) begin
    armed <= 1;
    y <= q;
  end
endmodule
"""
    gate = {
        "constant": gold.replace(".A({4{armed}})", ".A(4'hf)"),
        "different-init": gold.replace("armed = 0", "armed = 1"),
        "matching-init": gold,
    }[gate_input]
    request = _request(
        tmp_path,
        rtl=gold,
        gate_rtl=gate,
        opaque_cut="u_sram",
        transition_first=transition_first,
    )
    scripts = []
    real = equiv_sequential._run_yosys_subprocess

    def record(script, *args, **kwargs):
        scripts.append(Path(script).name)
        return real(script, *args, **kwargs)

    monkeypatch.setattr(equiv_sequential, "_run_yosys_subprocess", record)
    for resume in (False, True):
        scripts.clear()
        report = equiv.run_equiv(request, resume=resume)
        assert scripts.count(ANALYSIS_SCRIPT) == 1
        if resume:
            skipped = transition_first and gate_input == "matching-init"
            assert report["resume"]["resumed_stage"] == (0 if skipped else 1)
        if gate_input == "matching-init":
            assert report["status"] == "equivalent"
            assert report["transition_check"]["status"] == "proven"
        else:
            assert report["status"] == "inconclusive"
            assert report["transition_check"]["status"] == "unsupported"
            assert (
                "corresponding initial states" in report["diagnostics"][-1]["message"]
            )
