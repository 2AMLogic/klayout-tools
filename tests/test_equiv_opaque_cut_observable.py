"""What the named cut of ``klt equiv`` refuses beyond the macro's inputs
(issue #10869): unknowns reaching the design's outputs, logic that can tell a
released macro output from a 0 or 1, and drift in files only Yosys discovers.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import equiv
from klayout_tools.equiv_opaque_decode import is_register, mux_defined
from klayout_tools.equiv_opaque_sources import _lookup_path
from test_equiv_opaque_cut import _SEQ, _commit, _request, _stage1_script, needs_yosys
from test_synthesize_equiv_gate import _write

_CLOCKED_OUTPUT = "    y <= q;\n"


def _design(body: str, declarations: str = "") -> str:
    """The sequential fixture with its output register's line replaced."""
    rtl = _SEQ.replace(_CLOCKED_OUTPUT, f"    {body}\n")
    return rtl.replace("  wire [3:0] q;\n", f"  wire [3:0] q;\n{declarations}")


def _run(tmp_path: Path, rtl: str, gate_rtl: str | None = None) -> dict:
    return equiv.run_equiv(
        _request(tmp_path, rtl=rtl, gate_rtl=gate_rtl, opaque_cut="u_sram")
    )


def _assert_refused(tmp_path: Path, match: str, rtl: str, gate_rtl: str) -> None:
    with pytest.raises(equiv.EquivError, match=match):
        _run(tmp_path, rtl, gate_rtl)
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
@pytest.mark.parametrize(
    ("mode_port", "mode_body", "diagnostic"),
    [
        ("", "wire mode = d[0];", "gold declares port 'mode', which gate does not"),
        (
            "input wire [1:0] mode, ",
            "",
            "port 'mode' is 1 bit wide on gold but 2 on gate",
        ),
        (
            "output wire mode, ",
            "assign mode = d[0];",
            "port 'mode' is an input on gold but an output on gate",
        ),
    ],
    ids=["missing", "width", "direction"],
)
def test_the_cut_requires_matching_top_level_ports(
    tmp_path, mode_port, mode_body, diagnostic
):
    rtl = _SEQ.replace(".A(r)", ".A({4{mode}})")
    gold_rtl = rtl.replace("input wire clk,", "input wire mode, input wire clk,")
    gate_rtl = rtl.replace("input wire clk,", f"{mode_port}input wire clk,")
    gate_rtl = gate_rtl.replace("wire [3:0] q;", f"wire [3:0] q; {mode_body}")
    _assert_refused(tmp_path, f"top-level interface: {diagnostic}", gold_rtl, gate_rtl)


@needs_yosys
def test_an_out_of_range_select_cannot_reach_a_design_output(tmp_path):
    _assert_refused(
        tmp_path,
        "design output 'y' bit 0 is fed on gold through.*unknown 'x'",
        _design("y <= {4{(r[d[2:0]] === 1'b0)}};"),
        _design("y <= {4{(d[2] || (r[d[1:0]] === 1'b0))}};"),
    )


@needs_yosys
@pytest.mark.parametrize(
    ("body", "what"),
    [
        ("y <= {4{(q[0] === 1'b0) || (q[0] === 1'b1)}};", "case equality"),
        ("y <= {4{(q[d[1:0]] !== 1'b0)}};", "case equality"),
        ("if (q[0]) y <= 4'hf; else y <= d;", "'if' or 'case'"),
        ("case (q[1:0]) 2'd0: y <= d; default: y <= r; endcase", "'if' or 'case'"),
    ],
    ids=["case-equality", "indexed", "if", "case"],
)
def test_logic_that_can_see_a_released_macro_output_is_refused(tmp_path, body, what):
    rtl = _design(body)
    _assert_refused(tmp_path, f"macro output reaches.*{what}", rtl, rtl)


@needs_yosys
def test_the_released_value_is_followed_to_a_macro_input(tmp_path):
    """The review's witness: both values of ``q`` give ``f``, ``z`` gives 0."""
    rtl = _SEQ.replace(".A(r)", ".A(a)")
    rtl = rtl.replace("  wire [3:0] q;\n", "  wire [3:0] q, a;\n")
    rtl = rtl.replace("  wire [3:0] q, a;\n", "  wire [3:0] q, a;\n  assign a = ?;\n")
    rtl = rtl.replace("y <= q;", "y <= a;")
    _assert_refused(
        tmp_path,
        "macro output reaches.*case equality",
        rtl.replace("?", "{4{(q[0] === 1'b0) || (q[0] === 1'b1)}}"),
        rtl.replace("?", "4'hf"),
    )


@needs_yosys
def test_a_released_bit_through_feedback_can_change_the_macro_state(tmp_path):
    rtl = _design("y <= {4{q[1]}};")
    gold = rtl.replace(".A(r)", ".A({3'b0, (q[0] | ~q[0])})")
    gate = rtl.replace(".A(r)", ".A(4'b0001)")
    _assert_refused(
        tmp_path, "macro output reaches input 'A' bit 0 through logic", gold, gate
    )


@needs_yosys
def test_identical_direct_feedback_accepts_a_wire_alias(tmp_path):
    gold = _SEQ.replace(".A(r)", ".A({r[3:1], q[0]})")
    gate = gold.replace("q[0]}", "feedback}").replace(
        "wire [3:0] q;", "wire [3:0] q; wire feedback = q[0];"
    )
    assert _run(tmp_path, gold, gate)["status"] == "equivalent"


@needs_yosys
@pytest.mark.parametrize("pin", ["r[0]", "q[1]"], ids=["no-feedback", "swapped-bit"])
def test_direct_feedback_must_connect_the_same_output_bit(tmp_path, pin):
    gold = _SEQ.replace(".A(r)", ".A({r[3:1], q[0]})")
    gate = gold.replace("q[0]}", f"{pin}}}")
    _assert_refused(
        tmp_path, "input 'A' bit 0 has different direct feedback", gold, gate
    )


@needs_yosys
@pytest.mark.parametrize(
    "body",
    [
        "y <= q[0] ? q : d;",
        "if (d[0]) y <= q; else y <= r;",
        "case (d[1:0]) 2'd0, 2'd1: y <= q; 2'd2: y <= r; default: y <= d; endcase",
        "case (d[0]) 1'b0: y <= q; 1'b1: y <= r; endcase",
        "y <= {3'b0, q == r};",
    ],
    ids=["ternary", "if-on-input", "pmux", "full-case", "equality"],
)
def test_defined_logic_around_the_macro_still_proves(tmp_path, body):
    report = _run(tmp_path, _design(body))
    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []


@needs_yosys
def test_check_reports_a_changed_header_that_only_yosys_discovered(tmp_path):
    header = _write(tmp_path / "width.vh", "`define AW 4\n")
    rtl = '`include "width.vh"\n' + _SEQ.replace(".A(r)", ".A(r[`AW-1:0])")
    request = _request(tmp_path, rtl=rtl, opaque_cut="u_sram")
    report = equiv.run_equiv(request)
    assert report["status"] == "equivalent"
    recorded = report["provenance"]["input"]["opaque_cut_inputs"]
    assert [entry["path"] for entry in recorded] == ["width.vh"]
    committed = _commit(tmp_path, report)
    assert equiv.check_equiv_report(committed, request)["status"] == "match"

    Path(header).write_text("`define AW 1\n")
    checked = equiv.check_equiv_report(committed, request)

    assert checked["status"] == "drifted"
    drifted = [check["field"] for check in checked["checks"] if not check["match"]]
    assert drifted == ["provenance.input.opaque_cut_inputs[width.vh]"]


@needs_yosys
def test_check_binds_discovered_headers_to_the_current_source_paths(tmp_path):
    _write(tmp_path / "layout_cfg.vh", "`define MACRO_ARG r\n")
    gate = '`include "layout_cfg.vh"\n' + _SEQ.replace(".A(r)", ".A(`MACRO_ARG)")
    request = _request(tmp_path, gate_rtl=gate, opaque_cut="u_sram")
    report = equiv.run_equiv(request)
    assert report["status"] == "equivalent"
    committed = _commit(tmp_path, report)

    # A complete copy keeps the binding relative to its request directory.
    copied = tmp_path / "checkout"
    copied.mkdir()
    for path in (*tmp_path.glob("*.v"), tmp_path / "layout_cfg.vh", Path(request)):
        (copied / path.name).write_bytes(path.read_bytes())
    assert equiv.check_equiv_report(committed, str(copied / "eq.json"))["status"] == (
        "match"
    )

    # Moving only the gate source can pick up a different neighboring header.
    _write(copied / "layout_cfg.vh", "`define MACRO_ARG ~r\n")
    spec = json.loads(Path(request).read_text())
    spec["gate"]["sources"] = ["checkout/gate.v"]
    Path(request).write_text(json.dumps(spec))
    checked = equiv.check_equiv_report(committed, request)
    assert checked["status"] == "drifted"
    assert [entry["field"] for entry in checked["checks"] if not entry["match"]] == [
        "provenance.input.opaque_cut_input_roots"
    ]
    assert equiv.run_equiv(request)["status"] == "counterexample"


@needs_yosys
def test_check_requires_the_recorded_roots_when_the_report_lists_dependencies(tmp_path):
    _write(tmp_path / "layout_cfg.vh", "`define MACRO_ARG r\n")
    rtl = '`include "layout_cfg.vh"\n' + _SEQ.replace(".A(r)", ".A(`MACRO_ARG)")
    request = _request(tmp_path, rtl=rtl, opaque_cut="u_sram")
    report = equiv.run_equiv(request)
    del report["provenance"]["input"]["opaque_cut_input_roots"]
    checked = equiv.check_equiv_report(_commit(tmp_path, report), request)

    assert checked["status"] == "drifted"
    assert [entry["field"] for entry in checked["checks"] if not entry["match"]] == [
        "provenance.input.opaque_cut_input_roots"
    ]


@pytest.mark.parametrize(
    "kind",
    ["$adff", "$dffsre", "$dlatch", "$sr", "$_DFF_PN0_", "$_DFFSR_PNN_", "$_DLATCH_P_"],
)
def test_register_cells_are_recognised(kind):
    assert is_register(kind)
    assert not is_register("$_AND_")


def _decoder(kind: str, a: list, b: list | None = None) -> tuple:
    return kind, a, b or []


@pytest.mark.parametrize(
    ("selects", "decoders", "expected"),
    [
        ([2, 3], {3: _decoder("$logic_not", [2])}, (True, True)),
        (
            [3, 4],
            {
                3: _decoder("$eq", [2], ["0"]),
                4: _decoder("$eq", ["1"], [2]),
            },
            (True, True),
        ),
        ([3, 4], {}, (False, False)),
        ([3], {3: _decoder("$eq", ["0", 2], ["1", "1"])}, (True, False)),
        ([3], {3: _decoder("$eq", [2], [5])}, (True, False)),
        (["1"], {}, (True, True)),
        (["0"], {}, (True, False)),
        ([3], {3: _decoder("$reduce_or", [3])}, (True, False)),
    ],
    ids=[
        "not",
        "two-values",
        "free-bits",
        "never",
        "two-signals",
        "constant-on",
        "constant-off",
        "cycle",
    ],
)
def test_mux_select_decoding(selects, decoders, expected):
    assert mux_defined(selects, decoders) == expected


@needs_yosys
@pytest.mark.parametrize(
    "retarget", [False, True], ids=["edit-header", "retarget-link"]
)
def test_check_follows_the_include_through_a_symlink_before_dotdot(tmp_path, retarget):
    gate = '`include "../macro_cfg.vh"\n' + _SEQ.replace(".A(r)", ".A(`MACRO_ARG)")
    request = Path(_request(tmp_path, gate_rtl=gate, opaque_cut="u_sram"))
    rtl = tmp_path / "vendor" / "rtl"
    rtl.mkdir(parents=True)
    link = tmp_path / "rtl"
    link.symlink_to(rtl, target_is_directory=True)
    (tmp_path / "gate.v").rename(rtl / "gate.v")
    spec = json.loads(request.read_text())
    spec["gate"]["sources"] = ["rtl/gate.v"]
    request.write_text(json.dumps(spec))
    header = rtl.parent / "macro_cfg.vh"
    header.write_text("`define MACRO_ARG r\n")
    (tmp_path / "macro_cfg.vh").write_bytes(header.read_bytes())

    report = equiv.run_equiv(str(request))
    assert report["status"] == "equivalent"
    committed = _commit(tmp_path, report)
    assert equiv.check_equiv_report(committed, str(request))["status"] == "match"

    if retarget:
        other = tmp_path / "alternate" / "rtl"
        other.mkdir(parents=True)
        (other / "gate.v").write_bytes((rtl / "gate.v").read_bytes())
        link.unlink()
        link.symlink_to(other, target_is_directory=True)
        header = other.parent / header.name
    header.write_text("`define MACRO_ARG (~r)\n")
    checked = equiv.check_equiv_report(committed, str(request))
    fresh = equiv.run_equiv(str(request))
    assert fresh["status"] == "counterexample"
    assert "u_sram.A" in fresh["counterexample"]["diverging_outputs"]
    assert [c["field"] for c in checked["checks"] if not c["match"]] == [
        "provenance.input.opaque_cut_inputs[rtl/../macro_cfg.vh]"
    ]
    assert checked["status"] == "drifted"

    # The old manifest lost which path was opened. Even a matching decoy
    # hash in that report cannot verify the previously consumed input.
    inputs = report["provenance"]["input"]
    del inputs["opaque_cut_input_path_version"]
    inputs["opaque_cut_inputs"][0]["path"] = "macro_cfg.vh"
    legacy = equiv.check_equiv_report(_commit(tmp_path, report), str(request))
    assert [c["field"] for c in legacy["checks"] if not c["match"]] == [
        "provenance.input.opaque_cut_input_path_version"
    ]


def test_external_lookup_climbs_from_the_physical_request_directory(tmp_path):
    requests = tmp_path / "project" / "requests"
    requests.mkdir(parents=True)
    anchor = tmp_path / "current"
    anchor.symlink_to(requests, target_is_directory=True)
    source = tmp_path / "sources"
    nested = source / "vendor" / "rtl"
    nested.mkdir(parents=True)
    (source / "rtl").symlink_to(nested, target_is_directory=True)
    header = nested.parent / "macro_cfg.vh"
    header.touch()
    path = _lookup_path(source / "rtl" / ".." / header.name, str(anchor))
    assert Path(path) == Path("../../sources/rtl/../macro_cfg.vh")
    assert (anchor / path).samefile(header)
