"""Defined macro inputs and source provenance for a named opaque cut."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_opaque, equiv_sequential
from klayout_tools._digest import sha256_file
from klayout_tools.equiv_opaque_sources import PlanningInputs
from test_equiv_opaque_cut import _SEQ, _commit, _request, needs_yosys
from test_equiv_opaque_cut_boundary import _assert_refused, _wired
from test_synthesize_equiv_gate import _write


@needs_yosys
def test_an_out_of_range_select_can_feed_a_different_binary_value_to_the_pin(tmp_path):
    gold = "{4{(r[d[2:0]] === 1'b0)}}"
    gate = "{4{(d[2] || (r[d[1:0]] === 1'b0))}}"
    _assert_refused(tmp_path, _wired(tmp_path, gold, gate), "input 'A' bit 0.*unknown")


@needs_yosys
@pytest.mark.parametrize(
    "expression",
    ["{4{(r[d[1:0]] === 1'b0)}}", "r / {d[1:0], 1'b1}"],
    ids=["in-range-index", "nonzero-divisor"],
)
def test_defined_operations_can_still_be_proved(tmp_path, expression):
    assert equiv.run_equiv(_wired(tmp_path, expression, expression))["status"] == (
        "equivalent"
    )


@needs_yosys
@pytest.mark.parametrize(
    "pin",
    ["r[d[1:0] +: 2]", "r[$signed(d[1:0])]", "d / r"],
    ids=["part-select-overruns", "negative-index", "division-by-zero"],
)
def test_operations_that_can_generate_x_do_not_reach_the_two_state_proof(tmp_path, pin):
    _assert_refused(tmp_path, _wired(tmp_path, pin, pin), "input 'A' bit 0.*unknown")


@needs_yosys
def test_a_memory_read_must_stay_within_the_declared_words(tmp_path):
    rtl = _SEQ.replace(
        "wire [3:0] q;",
        """wire [3:0] q;
      reg [3:0] lut [0:2];
      initial begin lut[0]=0; lut[1]=1; lut[2]=2; end""",
    )
    rtl = rtl.replace(".A(r)", ".A(lut[d[1:0]])")
    _assert_refused(
        tmp_path,
        _request(tmp_path, rtl=rtl, opaque_cut="u_sram"),
        "input 'A' bit 0.*unknown",
    )


@needs_yosys
@pytest.mark.parametrize("value", ["4'bzzzz", "4'bxxxx"])
def test_wire_aliases_preserve_a_statically_open_or_unknown_pin(tmp_path, value):
    gold = _SEQ.replace(".A(r)", ".A(a)").replace(
        "wire [3:0] q;", f"wire [3:0] q, a, b; assign a=b; assign b={value};"
    )
    request = _request(
        tmp_path,
        rtl=gold,
        gate_rtl=_SEQ.replace(".A(r)", f".A({value})"),
        opaque_cut="u_sram",
    )
    assert equiv.run_equiv(request)["status"] == "equivalent"


@needs_yosys
def test_a_driven_bit_still_differs_beside_an_aliased_open_bit(tmp_path):
    gold = _SEQ.replace(".A(r)", ".A(a)").replace(
        "wire [3:0] q;", "wire [3:0] q, a, b; assign a=b; assign b={1'bz,r[2:1],1'b0};"
    )
    gate = _SEQ.replace(".A(r)", ".A({1'bz,r[2:1],1'b1})")
    request = _request(tmp_path, rtl=gold, gate_rtl=gate, opaque_cut="u_sram")
    report = equiv.run_equiv(request)
    assert report["status"] == "counterexample"
    assert "u_sram.A" in report["counterexample"]["diverging_outputs"]


@needs_yosys
@pytest.mark.parametrize(
    ("first", "second", "pin"),
    [
        ("d", "r", "a"),
        ("d", "r", "~a"),
        ("4'd0", "4'd1", "a"),
        ("d[0]", "d[1]", "a"),
    ],
    ids=["direct", "through-logic", "constants", "two-primary-inputs"],
)
def test_the_cut_refuses_conflicting_drivers_in_a_macro_input_cone(
    tmp_path, first, second, pin
):
    rtl = _SEQ.replace(".A(r)", f".A({pin})").replace(
        "wire [3:0] q;", f"wire [3:0] q, a; assign a = {second};"
    )
    gold = rtl.replace("sram_256x32", f"assign a = {first}; sram_256x32")
    request = _request(tmp_path, rtl=gold, gate_rtl=rtl, opaque_cut="u_sram")
    _assert_refused(tmp_path, request, "gold net .*conflicting drivers")


@needs_yosys
def test_even_an_unused_conflicting_net_can_short_the_sources_of_a_pin(tmp_path):
    gold = _SEQ.replace("wire [3:0] q;", "wire [3:0] q, a; assign a=d; assign a=r;")
    request = _request(
        tmp_path, rtl=gold, gate_rtl=_SEQ.replace(".A(r)", ".A(d)"), opaque_cut="u_sram"
    )
    _assert_refused(tmp_path, request, "gold net 'a' bit 0 has conflicting drivers")


@needs_yosys
@pytest.mark.parametrize(
    "auxiliary", [False, True], ids=["source", "macro-declaration"]
)
def test_report_and_solver_use_the_same_revision(tmp_path, monkeypatch, auxiliary):
    request = _request(tmp_path, opaque_cut="u_sram")
    original = equiv.run_equiv(request)
    path = tmp_path / ("gate_bb.v" if auxiliary else "gate.v")
    replacement = (
        path.read_text() + "// revised\n"
        if auxiliary
        else _SEQ.replace(".A(r)", ".A(~r)")
    )
    run_yosys = equiv_sequential._run_yosys_subprocess

    def edit_before_proof(script, *args):
        if Path(script).name == "equiv_seq_stage1.ys":
            path.write_text(replacement)
        return run_yosys(script, *args)

    with monkeypatch.context() as patch:
        patch.setattr(equiv_sequential, "_run_yosys_subprocess", edit_before_proof)
        report = equiv.run_equiv(request)

    assert report["status"] == "equivalent"
    assert report["provenance"]["input"] == original["provenance"]["input"]
    saved = _commit(tmp_path, report)
    checked = equiv.check_equiv_report(saved, request)
    assert checked["status"] == "drifted"
    suffix = "aux_content_hash" if auxiliary else "content_hash"
    assert [c["field"] for c in checked["checks"] if not c["match"]] == [
        f"provenance.input.{suffix}"
    ]
    expected = "equivalent" if auxiliary else "counterexample"
    assert equiv.run_equiv(request, resume=True)["status"] == expected


@needs_yosys
def test_an_edit_while_hashing_the_planned_design_aborts_before_stage_one(
    tmp_path, monkeypatch
):
    request = _request(tmp_path, opaque_cut="u_sram")
    capture = PlanningInputs.provenance

    def edit(inputs, request_dir):
        (tmp_path / "gate.v").write_text(_SEQ.replace(".A(r)", ".A(~r)"))
        return capture(inputs, request_dir)

    monkeypatch.setattr(PlanningInputs, "provenance", edit)
    _assert_refused(tmp_path, request, "gate.v.*changed during the proof")


@needs_yosys
def test_cut_planning_reads_the_same_source_snapshot_the_report_hashes(
    tmp_path, monkeypatch
):
    request = Path(_request(tmp_path, opaque_cut="u_sram"))
    document = json.loads(request.read_text())
    document["gate"]["sources"] = ["build/lane[0].v"]
    request.write_text(json.dumps(document))
    build, other, parked = (tmp_path / p for p in ("build", "other", "parked"))
    build.mkdir()
    other.mkdir()
    source = build / "lane[0].v"
    _write(source, _SEQ)
    changed = _SEQ.replace(".A(r)", ".A(~r)")
    _write(build / "lane0.v", changed)
    _write(other / source.name, changed)
    launch = equiv_opaque._run_yosys_subprocess

    def swap_during_planning(*args):
        build.rename(parked)
        other.rename(build)
        try:
            return launch(*args)
        finally:
            build.rename(other)
            parked.rename(build)

    monkeypatch.setattr(equiv_opaque, "_run_yosys_subprocess", swap_during_planning)
    report = equiv.run_equiv(str(request), resume=True)

    assert report["status"] == "equivalent"
    assert report["coverage"]["output_bits"] == {
        "count": 9,
        "ports": [
            {"name": "u_sram.A", "width": 4},
            {"name": "u_sram.clk", "width": 1},
            {"name": "y", "width": 4},
        ],
    }
    assert report["provenance"]["input"]["source_hashes"]["gate"] == [
        {"path": str(source), "sha256": sha256_file(str(source))}
    ]
    assert equiv.run_equiv(str(request), resume=True)["resume"]["resumed_stage"] == 1


@needs_yosys
@pytest.mark.parametrize(
    ("directory", "name"), [("plain", "lut.hex"), ("cut dir", 'lut.hex"')]
)
def test_a_cut_resumes_over_a_memory_image_and_notices_its_edit(
    tmp_path, directory, name
):
    """The proof reads the prepared design, whose digest covers the image."""
    tmp_path = tmp_path / directory
    tmp_path.mkdir()
    gold = _SEQ.replace(
        "wire [3:0] q;",
        f"""wire [3:0] q;
  reg [3:0] lut [0:3];
  initial $readmemh({json.dumps(name)}, lut);""",
    ).replace(".A(r)", ".A(lut[r[1:0]])")
    request = _request(
        tmp_path,
        rtl=gold,
        gate_rtl=_SEQ.replace(".A(r)", ".A({2'b00, r[1:0]})"),
        opaque_cut="u_sram",
    )
    image = tmp_path / name
    _write(image, "0\n1\n2\n3\n")
    report = equiv.run_equiv(request, resume=True)
    assert report["status"] == "equivalent"
    inputs = report["provenance"]["input"]["opaque_cut_inputs"]
    assert [entry["path"] for entry in inputs] == [name]
    saved = _commit(tmp_path, report)
    assert equiv.check_equiv_report(saved, request)["status"] == "match"
    assert equiv.run_equiv(request, resume=True)["resume"]["resumed_stage"] == 1

    _write(image, "3\n2\n1\n0\n")
    assert equiv.check_equiv_report(saved, request)["status"] == "drifted"
    edited = equiv.run_equiv(request, resume=True)

    assert edited["resume"]["resumed_stage"] == 0
    assert edited["status"] == "counterexample"
