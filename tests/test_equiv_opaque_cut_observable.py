"""What the named cut of ``klt equiv`` refuses beyond the macro's inputs
(issue #10869): unknowns reaching the design's outputs, logic that can tell a
released macro output from a 0 or 1, and drift in files only Yosys discovers.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import equiv
from klayout_tools.equiv_opaque_decode import is_register, mux_defined
from test_equiv_opaque_cut import _SEQ, _commit, _request, needs_yosys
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
