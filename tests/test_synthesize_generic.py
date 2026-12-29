"""`klt synthesize`'s generic-gate target (issue #12001): synthesis with
`request.pdk.cell_library: "generic"`, no standard-cell library and no PDK.

The end-to-end tests run a real Yosys (skipped without one) with PDK discovery
made to fail, so a generic run that consulted a PDK at all would not pass.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from klayout_tools import pdk, synthesize
from klayout_tools import synthesize_generic as generic
from klayout_tools.cli import main
from klayout_tools.signoff_synthesize_grade import synthesize_structural_clean
from klayout_tools.synthesize import (
    SynthesizeError,
    check_synthesize_report,
    rerun_synthesize_report,
    run_synthesize,
)
from klayout_tools.synthesize_abc import AbcMapping
from klayout_tools.synthesize_equiv_declarations import build_equiv_request

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed on this machine"
)

_LIBRARY_OPTION_RE = re.compile(r"read_liberty|dfflibmap|-liberty|hilomap|-genlib")

# Registers with an enable and asynchronous set/reset, a submodule, and
# combinational logic -- no latch, so the structural verdict is clean.
_RTL = """\
module lane(input a, input b, input s, output y);
  assign y = s ? (a & b) : (a | ~b);
endmodule
module seq(input clk, input rst_n, input en, input set,
           input [3:0] a, input [3:0] b,
           output reg [3:0] q, output reg p, output y);
  reg [3:0] stage;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) stage <= 4'd0; else if (en) stage <= a ^ b;
  always @(posedge clk) q <= stage + a;
  always @(posedge clk or posedge set or negedge rst_n)
    if (!rst_n) p <= 1'b0; else if (set) p <= 1'b1; else p <= stage[0];
  lane u_lane(.a(a[0]), .b(b[0]), .s(en), .y(y));
endmodule
"""


def _write_request(directory: Path, *, rtl: str = _RTL, **fields: object) -> str:
    (directory / "seq.v").write_text(rtl)
    request = {
        "engine": "yosys",
        "sources": ["seq.v"],
        "hdl_toplevel": "seq",
        "pdk": {"cell_library": "generic"},
        **fields,
    }
    path = directory / "request.json"
    path.write_text(json.dumps(request))
    return str(path)


@pytest.fixture
def no_pdk(monkeypatch, tmp_path):
    """No `PDK_ROOT`/`PDK`, an empty home, and PDK discovery that fails."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))

    def _find_pdk(*args, **kwargs):
        raise AssertionError("a generic run must not look for a PDK")

    monkeypatch.setattr(pdk, "find_pdk", _find_pdk)


def _run_dir(tmp_path: Path, report: dict) -> Path:
    return tmp_path / ".klt" / "synthesize" / report["run_id"]


# --------------------------------------------------------------------------- #
# Options that need a library
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("fields", "named"),
    [
        (
            {"pdk": {"cell_library": "generic", "corner": "tt"}},
            "request.pdk.corner",
        ),
        (
            {"constraints": {"clock_period_ns": 10}},
            "request.constraints.clock_period_ns",
        ),
        (
            {"constraints": {"clocks": [{"port": "clk", "period_ns": 10}]}},
            "request.constraints.clocks",
        ),
        (
            {"constraints": {"abc_constr": {"driving_cell": "x", "load_ff": 1}}},
            "request.constraints.abc_constr",
        ),
        ({"constraints": {"dont_use": ["x*"]}}, "request.constraints.dont_use"),
        (
            {"constraints": {"dont_use_mode": "none"}},
            "request.constraints.dont_use_mode",
        ),
        (
            {"constraints": {"multicycle_paths": [{}]}},
            "request.constraints.multicycle_paths",
        ),
        ({"latch_map": {}}, "request.latch_map"),
        ({"arithmetic": {"adders": "default"}}, "request.arithmetic"),
        ({"preplacement_repair": {"enabled": True}}, "request.preplacement_repair"),
        ({"baseline": {"netlist_path": "old.v"}}, "request.baseline.netlist_path"),
        ({"synthesis": {"abc_genlib": True}}, "request.synthesis.abc_genlib"),
        ({"synthesis": {"abc_script": "map.abc"}}, "request.synthesis.abc_script"),
        (
            {"macros": [{"cell": "ram", "lib": {"default": "ram.lib"}}]},
            "request.macros[0].lib",
        ),
    ],
)
def test_library_option_is_rejected_by_name(tmp_path, fields, named):
    request_path = _write_request(tmp_path, **fields)
    with pytest.raises(SynthesizeError, match=re.escape(f"{named} is not supported")):
        run_synthesize(request_path)
    assert not (tmp_path / ".klt").exists()


@pytest.mark.parametrize(
    ("kwargs", "named"),
    [
        ({"pdk_variant": "sky130A"}, "--pdk"),
        ({"pdk_root": "/nowhere"}, "--pdk-root"),
        ({"restructure_timing": True}, "--restructure-timing"),
    ],
)
def test_library_run_option_is_rejected_by_name(tmp_path, kwargs, named):
    request_path = _write_request(tmp_path)
    with pytest.raises(SynthesizeError, match=f"^{named} is not supported"):
        run_synthesize(request_path, **kwargs)


def test_check_rejects_pdk_selection(tmp_path):
    request_path = _write_request(tmp_path)
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps({"target": {"cell_library": "generic"}}))
    with pytest.raises(SynthesizeError, match="^--pdk is not supported"):
        check_synthesize_report(str(report_path), request_path, pdk_variant="x")


def test_empty_and_disabled_options_are_accepted():
    generic.reject_library_options(
        {
            "pdk": {"cell_library": "generic", "corner": None},
            "constraints": {"clock_period_ns": None, "dont_use": []},
            "preplacement_repair": {"enabled": False},
            "synthesis": {"abc_genlib": False, "abc_fast": True},
            "macros": [{"cell": "ram", "lib": None}],
            "latch_map": None,
        }
    )


def test_library_request_keeps_every_option():
    request = {"pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt"}}
    generic.reject_library_options(request)
    generic.reject_run_options(request, pdk_variant="sky130A")


# --------------------------------------------------------------------------- #
# Script, mapping disclosure, equivalence request and report helpers
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("fast", "command"),
    [
        (None, "abc -g simple"),
        ("native", "abc -fast -g simple"),
        ("inline", "abc -g simple -script +strash;dretime;map"),
    ],
)
def test_script_has_no_library_pass(tmp_path, fast, command):
    script_path = tmp_path / "synth_seq.ys"
    synthesize._write_script(
        script_path=str(script_path),
        sources=["/rtl/seq.v"],
        hdl_toplevel="seq",
        liberty_path=generic.NO_LIBERTY,
        stats_path=str(tmp_path / "stats.json"),
        netlist_path=str(tmp_path / "seq_synth.v"),
        abc_fast=fast,
    )
    text = script_path.read_text()
    assert not _LIBRARY_OPTION_RE.search(text)
    lines = text.splitlines()
    assert command in lines
    assert f"stat -json -top seq\nwrite_verilog -noattr {tmp_path}" in text


def test_disclosure_names_no_liberty_pass():
    request = {"pdk": {"cell_library": "generic"}}
    mapping = generic.with_target(AbcMapping(True, None, None), request)
    assert mapping.report()["reduced_passes"] == ["synth_internal", "generic_gates"]
    library = {"pdk": {"cell_library": "sky130_fd_sc_hd"}}
    mapping = generic.with_target(AbcMapping(True, None, None), library)
    assert mapping.report()["reduced_passes"] == ["synth_internal", "liberty"]
    assert generic.with_target(None, request) is None


def test_equiv_request_reads_the_netlist_without_a_liberty(tmp_path):
    rtl = tmp_path / "seq.v"
    rtl.write_text(_RTL)
    request = build_equiv_request(
        sources=[str(rtl)],
        hdl_toplevel="seq",
        netlist_path="seq_synth.v",
        liberty_path=generic.NO_LIBERTY,
        engine="yosys-sequential",
        parameters=None,
        defines=None,
        macro_inputs=(),
    )
    assert request["gold"] == {"sources": [str(rtl)], "top": "seq"}
    assert request["gate"] == {"sources": ["seq_synth.v"], "top": "seq"}


def test_target_block_lists_primitives_outside_the_gate_set():
    response = {
        "instance_counts_by_type": {"$_AND_": 1, "$_TBUF_": 2, "$_DFF_P_": 1},
        "modules": [{"module": "seq", "area_um2": 0.0, "instance_count": 4}],
    }
    generic.apply_target(response, generic.NO_LIBERTY)
    assert response["target"]["cells_outside_gate_set"] == ["$_TBUF_"]
    assert response["modules"][0]["area_um2"] is None


def test_library_report_is_left_untouched():
    response = {"area_um2": 1.0}
    generic.apply_target(response, "/pdk/lib.lib")
    assert response == {"area_um2": 1.0}
    assert generic.with_partial_target({}, "/pdk/lib.lib") == {}
    partial = generic.with_partial_target({}, generic.NO_LIBERTY)
    assert partial["target"]["cells_outside_gate_set"] is None


def test_check_drifts_when_the_target_changes():
    deck = {"field": "provenance.deck.content_hash", "match": False}
    library_request = {"pdk": {"cell_library": "sky130_fd_sc_hd"}}
    assert generic.check_rows({}, library_request, [deck]) == [deck]

    committed = {"target": {"cell_library": "generic", "gate_set": ["$_AND_"]}}
    to_library = generic.check_rows(committed, library_request, [deck])
    assert to_library[0] is deck
    assert to_library[1]["match"] is False

    to_generic = generic.check_rows({}, {"pdk": {"cell_library": "generic"}}, [deck])
    assert [(row["field"], row["match"]) for row in to_generic] == [("target", False)]


def test_signoff_does_not_grade_a_generic_netlist_clean():
    structural = {"unexpected_latches": 0, "comb_loops": 0, "multi_driven": 0}
    assert synthesize_structural_clean({"structural": structural})
    assert not synthesize_structural_clean(
        {"structural": structural, "target": {"cell_library": "generic"}}
    )


# --------------------------------------------------------------------------- #
# End to end: real Yosys, no PDK
# --------------------------------------------------------------------------- #


@needs_yosys
def test_generic_synthesis_without_a_pdk(tmp_path, no_pdk):
    report = run_synthesize(_write_request(tmp_path, constraints={"dont_use": []}))
    run_dir = _run_dir(tmp_path, report)
    assert report["cell_exclusions"]["effective"] == []

    for script in run_dir.glob("*.ys"):
        text = script.read_text()
        assert not _LIBRARY_OPTION_RE.search(text), script.name
        assert "-dont_use" not in text, script.name

    stat = json.loads((run_dir / "seq_stats.json").read_text())
    expected: dict[str, int] = {}
    total = 0
    for module in stat["modules"].values():
        for cell, count in module["num_cells_by_type"].items():
            if cell.startswith("$_"):
                expected[cell] = expected.get(cell, 0) + count
                total += count
    assert report["instance_counts_by_type"] == expected
    assert report["instance_count"] == total

    assert report["target"] == {
        "cell_library": "generic",
        "gate_set": list(generic.GENERIC_GATE_SET),
        "cells_outside_gate_set": [],
    }
    sequential = {cell for cell in expected if "FF" in cell}
    assert sequential
    assert set(expected) - sequential <= set(generic.GENERIC_GATE_SET)

    for field in (
        "area_um2",
        "sequential_area_um2",
        "leakage_power_nw",
        "leakage_by_type_nw",
        "cells_without_area",
        "timing",
        "sta",
    ):
        assert report[field] is None, field
    assert report["sta_unavailable_reason"] == generic.STA_UNAVAILABLE_NO_LIBRARY
    for row in report["modules"]:
        assert row["area_um2"] is None
        assert row["sequential_area_um2"] is None
    assert report["abc_constr"] == {
        "source": None,
        "driving_cell": None,
        "load_ff": None,
    }
    assert report["provenance"]["pdk"] is None
    assert report["provenance"]["deck"] is None
    assert "unsupported_cell_library" not in report["warnings"]["by_category"]
    assert not any("netlist_" in key for key in report["warnings"]["by_category"])
    assert report["structural"]["has_critical"] is False
    assert (run_dir / "seq_synth.v").is_file()


@needs_yosys
def test_generic_latch_and_empty_design(tmp_path, no_pdk):
    rtl = "module seq(input en, input d, output reg q);\n  always @* if (en) q = d;\n"
    report = run_synthesize(_write_request(tmp_path, rtl=rtl + "endmodule\n"))
    assert report["structural"]["latches"] == 1
    assert report["structural"]["has_critical"] is True

    wire = "module seq(input a, output y);\n  assign y = a;\nendmodule\n"
    report = run_synthesize(_write_request(tmp_path, rtl=wire))
    assert report["instance_count"] == 0
    assert report["leakage_power_nw"] is None
    assert report["cells_without_area"] is None


@needs_yosys
def test_generic_netlist_is_proven_sequentially(tmp_path, no_pdk):
    report = run_synthesize(
        _write_request(tmp_path),
        verify_equivalence=True,
        equiv_engine="yosys-sequential",
    )
    assert report["equivalence"]["status"] == "equivalent"


@needs_yosys
def test_altered_generic_netlist_is_not_equivalent(tmp_path, monkeypatch, no_pdk):
    real_run_yosys = synthesize._run_yosys
    altered: list[str] = []

    def _alter_after_synthesis(script_path: str, **kwargs) -> str:
        log = real_run_yosys(script_path, **kwargs)
        if Path(script_path).name == "synth_seq.ys":
            netlist = Path(script_path).with_name("seq_synth.v")
            text = netlist.read_text()
            changed = text.replace(" ^ ", " & ", 1)
            assert changed != text
            netlist.write_text(changed)
            altered.append(str(netlist))
        return log

    monkeypatch.setattr(synthesize, "_run_yosys", _alter_after_synthesis)
    with pytest.raises(SynthesizeError) as failure:
        run_synthesize(
            _write_request(tmp_path),
            verify_equivalence=True,
            equiv_engine="yosys-sequential",
        )
    assert "is NOT equivalent" in str(failure.value)
    assert altered


@needs_yosys
def test_check_and_rerun_without_a_liberty(tmp_path, no_pdk):
    request_path = _write_request(tmp_path, synthesis={"abc_fast": True})
    report = run_synthesize(request_path)
    netlist = _run_dir(tmp_path, report) / "seq_synth.v"
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))

    check = check_synthesize_report(
        str(report_path), request_path, netlist_override=str(netlist)
    )
    assert check["status"] == "match", check
    fields = [row["field"] for row in check["checks"]]
    assert "target" in fields
    assert "provenance.deck.content_hash" not in fields

    skipped = check_synthesize_report(
        str(report_path),
        request_path,
        netlist_override=str(netlist),
        skip_deck=True,
    )
    assert skipped["status"] == "match"

    rerun = rerun_synthesize_report(str(report_path), request_path)
    assert rerun["status"] == "match", rerun

    with open(tmp_path / "seq.v", "a", encoding="utf-8") as handle:
        handle.write("// edited\n")
    check = check_synthesize_report(
        str(report_path), request_path, netlist_override=str(netlist)
    )
    assert check["status"] == "drifted"
    rerun = rerun_synthesize_report(str(report_path), request_path)
    assert rerun["status"] == "drifted"


@needs_yosys
def test_generic_order_sensitivity_and_baseline(tmp_path, no_pdk):
    (tmp_path / "prior.json").write_text(
        json.dumps({"instance_count": 10, "area_um2": 50.0})
    )
    report = run_synthesize(
        _write_request(tmp_path, baseline={"response_path": "prior.json"}),
        order_sensitivity=1,
    )
    assert report["baseline"]["instance_count"] == 10
    assert "area_um2" not in report["baseline"]
    assert "area_um2" not in report["baseline"]["delta_pct"]
    sensitivity = report["sensitivity"]
    assert sensitivity["as_written"]["area_um2"] is None
    assert sensitivity["area_um2"] is None


@needs_yosys
def test_generic_with_budget_blackbox_macro_and_elaborated_design(tmp_path, no_pdk):
    (tmp_path / "ram_bb.v").write_text(
        "(* blackbox *) module ram(input clk, output q);\nendmodule\n"
    )
    rtl = (
        "module seq(input clk, input d, output reg r, output q);\n"
        "  always @(posedge clk) r <= ~d;\n"
        "  ram u_ram(.clk(clk), .q(q));\n"
        "endmodule\n"
    )
    report = run_synthesize(
        _write_request(
            tmp_path,
            rtl=rtl,
            macros=[{"cell": "ram", "verilog_blackbox": "ram_bb.v"}],
            synthesis={"abc_timeout_s": 120, "memory_nordff": True},
            outputs={"elaborated_design": True},
        )
    )
    assert report["macro_instance_count"] == 1
    assert report["target"]["cells_outside_gate_set"] == []
    assert report["elaborated_design_sha256"]
    run_dir = _run_dir(tmp_path, report)
    for script in run_dir.glob("*.ys"):
        assert not re.search(r"dfflibmap|-liberty|hilomap", script.read_text())


@needs_yosys
def test_cli_text_names_the_target(tmp_path, capsys, no_pdk):
    assert main(["synthesize", _write_request(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "target: generic (gates: $_AND_ $_MUX_ $_NOT_ $_OR_ $_XOR_)" in out
    assert "area_um2: None" in out
