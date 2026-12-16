"""Issue #9513: refuse a dropped `COND`-expression arc that has no bare twin.

`klt functional-verification` removes `(COND <operator-expr> (IOPATH ...))`
entries before annotation (#5296). The cell's bare `IOPATH` on the same
`(from, to)` is what then supplies that arc's delay; an arc with none would
simulate at zero delay in a run reported as SDF-annotated, so the run refuses
before it builds (decision `r33-q15`, option a).

A bare `IOPATH` with no delay operands is not a twin (issue #9644): the
empty-delay drop (#7481) removes it right after the `COND` one.

The walk is per omission class since issue #9917 extended the refusal to the
simple-`COND`/`CONDELSE` entries Icarus discards unannotated
(`tests/test_functional_verification_sdf_cond_unsupported.py`); these tests
read the operator-expression class through `_expression_twinless`.
"""

from __future__ import annotations

import json
import re
import subprocess
import types
from pathlib import Path

import pytest

from helpers.cocotb_fakes import FakeCocotbRunner
from helpers.tool_probes import SKIP_NO_ICARUS
from klayout_tools import functional_verification as fv
from klayout_tools import functional_verification_sdf_cond_twin as twin
from klayout_tools import functional_verification_sdf_steps as steps
from klayout_tools.cli import main
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)

_D = "(0.1:0.1:0.1) (0.1:0.1:0.1)"
_COND = f"(COND ~CLK&~D&SETN (IOPATH (posedge CLK) Q {_D}))"
_BARE = f"(IOPATH (posedge CLK) Q {_D})"
_EMPTY = "(IOPATH (posedge CLK) Q)"
_EMPTY_CLASS = "iopath_empty_delay"
_CLASS = "iopath_cond_expression"


def _expression_twinless(sdf: str) -> tuple[int, list[dict[str, str]]]:
    """The operator-expression class's `(entries, arcs)` of the per-class walk."""
    return twin._sdf_cond_twinless(sdf).get(_CLASS, (0, []))


def _cell(instance: str, *entries: str, celltype: str = "cellx") -> str:
    body = "\n      ".join(entries)
    return (
        f'  (CELL (CELLTYPE "{celltype}") (INSTANCE {instance})\n'
        f"    (DELAY (ABSOLUTE\n      {body}\n    )))\n"
    )


def _sdf(*cells: str) -> str:
    return (
        '(DELAYFILE (SDFVERSION "3.0") (DESIGN "gcd") (DIVIDER .) (TIMESCALE 1ns)\n'
        + "".join(cells)
        + ")\n"
    )


def _arc(src: str, dst: str, celltype: str = "cellx") -> dict[str, str]:
    return {"celltype": celltype, "from": src, "to": dst}


# -- which arcs have a twin ---------------------------------------------------


#: Issue #9926: whitespace after the wrapper's and the entry's opening parens.
_PADDINGS = [("", ""), (" ", ""), ("", " "), (" ", " ")]
_PADDING_IDS = ["tight", "outer", "inner", "both"]


def _spelled(entry: str, outer: str = "", inner: str = "") -> str:
    """``entry`` with ``outer`` whitespace after its wrapper's opening
    parenthesis and ``inner`` after the wrapped ``IOPATH``'s."""
    return entry.replace("(", f"({outer}", 1).replace("(IOPATH", f"({inner}IOPATH", 1)


@pytest.mark.parametrize(("outer", "inner"), _PADDINGS, ids=_PADDING_IDS)
def test_bare_twin_in_the_same_cell_is_enough(outer, inner):
    sdf = _sdf(_cell("u", _spelled(_COND, outer, inner), _BARE))
    assert _expression_twinless(sdf) == (0, [])


@pytest.mark.parametrize(("outer", "inner"), _PADDINGS, ids=_PADDING_IDS)
def test_cond_only_arc_is_twinless_and_named_whatever_its_spelling(outer, inner):
    assert _expression_twinless(_sdf(_cell("u", _spelled(_COND, outer, inner)))) == (
        1,
        [_arc("CLK", "Q")],
    )


def test_twin_may_precede_the_conditional_entry():
    assert _expression_twinless(_sdf(_cell("u", _BARE, _COND))) == (0, [])


def test_bare_iopath_with_no_delay_operands_is_not_a_twin():
    assert _expression_twinless(_sdf(_cell("u", _COND, _EMPTY))) == (
        1,
        [_arc("CLK", "Q")],
    )


def test_empty_delay_entry_preceding_the_conditional_one_is_no_twin_either():
    assert _expression_twinless(_sdf(_cell("u", _EMPTY, _COND))) == (
        1,
        [_arc("CLK", "Q")],
    )


@pytest.mark.parametrize("entries", [(_EMPTY, _BARE, _COND), (_COND, _EMPTY, _BARE)])
def test_valued_bare_twin_beside_an_empty_delay_entry_still_covers_the_arc(entries):
    assert _expression_twinless(_sdf(_cell("u", *entries))) == (0, [])


def test_every_entry_on_a_twinless_arc_is_counted_but_the_arc_is_named_once():
    other = f"(COND ~D (IOPATH (posedge CLK) Q {_D}))"
    count, arcs = _expression_twinless(_sdf(_cell("u", _COND, other)))
    assert (count, arcs) == (2, [_arc("CLK", "Q")])


def test_twin_in_a_different_instance_of_the_same_celltype_does_not_count():
    sdf = _sdf(_cell("u1", _COND, _BARE), _cell("u2", _COND))
    assert _expression_twinless(sdf) == (1, [_arc("CLK", "Q")])


def test_valued_twin_in_another_instance_does_not_cover_an_empty_delay_twin():
    sdf = _sdf(_cell("u1", _COND, _EMPTY), _cell("u2", _COND, _BARE))
    assert _expression_twinless(sdf) == (1, [_arc("CLK", "Q")])


def test_twin_for_a_different_arc_does_not_count():
    other = f"(IOPATH (posedge CLK) QN {_D})"
    assert _expression_twinless(_sdf(_cell("u", _COND, other)))[1] == [_arc("CLK", "Q")]


def test_mixed_cells_list_only_the_twinless_arcs_sorted():
    sdf = _sdf(
        _cell("u1", _COND, _BARE),
        _cell("u2", f"(COND ~B (IOPATH B Y {_D}))", celltype="zz"),
        _cell("u3", f"(COND ~A (IOPATH A Y {_D}))", celltype="aa"),
        _cell(
            "u4",
            f"(COND ~A (IOPATH A Y {_D}))",
            f"(COND ~B (IOPATH B Y {_D}))",
            f"(IOPATH A Y {_D})",
            celltype="mm",
        ),
    )
    assert _expression_twinless(sdf) == (
        3,
        [_arc("A", "Y", "aa"), _arc("B", "Y", "mm"), _arc("B", "Y", "zz")],
    )


@pytest.mark.parametrize(
    ("conditional", "bare"),
    [
        # edge qualifier removed, as `_sdf_iopath_arc` normalizes the dropped one
        ("(COND ~D (IOPATH (posedge CLK) Q (1)))", "(IOPATH CLK Q (1))"),
        ("(COND ~D (IOPATH CLK Q (1)))", "(IOPATH (negedge CLK) Q (1))"),
        # bit-select removed
        ("(COND ~D (IOPATH CLK DOUT[0] (1)))", "(IOPATH CLK DOUT[1] (1))"),
        ("(COND ~D (IOPATH CLK DOUT[3] (1)))", "(IOPATH CLK DOUT (1))"),
    ],
)
def test_twin_matches_under_the_drop_steps_own_normalization(conditional, bare):
    assert _expression_twinless(_sdf(_cell("u", conditional, bare))) == (
        0,
        [],
    )


@pytest.mark.parametrize(
    ("bare", "kept_by_empty_delay_pass"),
    [
        ("(IOPATH (posedge CLK) Q)", False),
        ("(IOPATH CLK Q)", False),
        ("(IOPATH (posedge CLK) Q (0))", True),
        ("(IOPATH (posedge CLK) Q () ())", True),
        # issue #9926: the shared head matcher tolerates the whitespace
        ("( IOPATH (posedge CLK) Q)", False),
        ("( IOPATH (posedge CLK) Q (0))", True),
    ],
)
def test_a_bare_entry_twins_exactly_when_the_empty_delay_pass_keeps_it(
    tmp_path, bare, kept_by_empty_delay_pass
):
    path = tmp_path / "t.sdf"
    path.write_text(_sdf(_cell("u", bare)))
    kept = steps._drop_sdf_empty_delay_iopaths(str(path)) is None
    _, arcs = _expression_twinless(_sdf(_cell("u", _COND, bare)))
    assert kept is kept_by_empty_delay_pass
    assert (arcs == []) is kept_by_empty_delay_pass


@pytest.mark.parametrize(
    "sibling",
    [
        f"(COND D (IOPATH (posedge CLK) Q {_D}))",
        f"(COND D==1'b1 (IOPATH (posedge CLK) Q {_D}))",
        f"(CONDELSE (IOPATH (posedge CLK) Q {_D}))",
        # issue #9926: spelled with whitespace, still no twin
        f"( COND D ( IOPATH (posedge CLK) Q {_D}))",
        f"( CONDELSE ( IOPATH (posedge CLK) Q {_D}))",
    ],
)
def test_simple_cond_and_condelse_siblings_are_not_twins(sibling):
    assert _expression_twinless(_sdf(_cell("u", _COND, sibling))) == (
        1,
        [_arc("CLK", "Q")],
    )


@pytest.mark.parametrize(
    "entry",
    [
        f"(COND D (IOPATH (posedge CLK) Q {_D}))",
        f"(COND D==1'b1 (IOPATH (posedge CLK) Q {_D}))",
        f"(CONDELSE (IOPATH (posedge CLK) Q {_D}))",
        f"(INTERCONNECT u/Q v/D {_D})",
    ],
)
def test_no_expression_pass_touches_a_non_expression_entry(tmp_path, entry):
    path = tmp_path / "t.sdf"
    path.write_text(_sdf(_cell("u", entry)))
    assert steps._drop_sdf_cond_expression_iopaths(str(path)) is None
    if entry.startswith("(INTERCONNECT"):
        twin._reject_twinless_cond_arcs(str(path), {}, {}, {})


def test_every_arc_twinned_passes_and_still_counts_the_class(tmp_path):
    path = tmp_path / "t.sdf"
    path.write_text(_sdf(_cell("u", _COND, _BARE)))
    twin._reject_twinless_cond_arcs(str(path), {}, {}, {})
    _, count, arcs = steps._drop_sdf_cond_expression_iopaths(str(path))
    assert (count, arcs) == (1, [_arc("CLK", "Q")])


# -- the refusal ---------------------------------------------------------------


def test_refusal_names_the_twinless_arcs_in_message_and_details(tmp_path):
    path = tmp_path / "t.sdf"
    path.write_text(
        _sdf(_cell("u1", _COND, _BARE), _cell("u2", _COND), _cell("u3", _COND))
    )
    earlier = {"timingcheck": {"count": 4, "reason": "r"}}

    with pytest.raises(FunctionalVerificationError) as excinfo:
        twin._reject_twinless_cond_arcs(str(path), earlier, {}, {})

    error = excinfo.value
    assert "refused before the build" in str(error)
    assert "cellx CLK -> Q" in str(error)
    assert error.code is None
    dropped = error.details["sdf"]["dropped"]
    assert list(dropped) == [_CLASS, "timingcheck"]  # sorted like the report
    assert dropped["timingcheck"] == earlier["timingcheck"]
    assert dropped[_CLASS]["count"] == 2  # the twinless entries only
    assert dropped[_CLASS]["arcs"] == [_arc("CLK", "Q")]
    assert dropped[_CLASS]["reason"] == steps.SDF_IOPATH_SYNTAX_REASONS[_CLASS]
    assert earlier == {"timingcheck": {"count": 4, "reason": "r"}}  # not mutated


def test_refusal_of_an_empty_delay_only_twin_names_the_arc_and_the_entry(tmp_path):
    path = tmp_path / "t.sdf"
    path.write_text(_sdf(_cell("u", _COND, _EMPTY)))

    with pytest.raises(FunctionalVerificationError) as excinfo:
        twin._reject_twinless_cond_arcs(str(path), {}, {}, {})

    message = str(excinfo.value)
    assert "cellx CLK -> Q" in message
    assert "no delay operands" in message
    assert excinfo.value.details["sdf"]["dropped"] == {
        _CLASS: {
            "count": 1,
            "reason": steps.SDF_IOPATH_SYNTAX_REASONS[_CLASS],
            "arcs": [_arc("CLK", "Q")],
        }
    }


def test_refusal_message_shows_five_arcs_and_the_remainder(tmp_path):
    path = tmp_path / "t.sdf"
    path.write_text(
        _sdf(_cell("u", *[f"(COND ~D (IOPATH A{n} Y {_D}))" for n in range(7)]))
    )
    with pytest.raises(FunctionalVerificationError) as excinfo:
        twin._reject_twinless_cond_arcs(str(path), {}, {}, {})
    message = str(excinfo.value)
    assert "cellx A0 -> Y, cellx A1 -> Y" in message
    assert "cellx A4 -> Y (+2 more)" in message
    assert "A5" not in message
    assert len(excinfo.value.details["sdf"]["dropped"][_CLASS]["arcs"]) == 7


def test_unreadable_sdf_is_not_a_refusal(tmp_path):
    twin._reject_twinless_cond_arcs(str(tmp_path / "missing.sdf"), {}, {}, {})


# -- through `run_functional_verification` --------------------------------------

_RESULTS_XML = """\
<testsuites name="results">
  <testsuite name="all" package="all">
    <property name="random_seed" value="1785780800" />
    <testcase name="test_gcd" classname="test_gcd" file="t.py" lineno="1" \
time="0.001" sim_time_ns="1.0" ratio_time="1.0" />
  </testsuite>
</testsuites>
"""


def _request(tmp_path: Path, sdf_text: str) -> str:
    # A surviving twin keeps a delay alive, so the time-unit check (#7983)
    # must resolve `cellx` / `u`; a declared module takes the 1ns default.
    (tmp_path / "gcd.v").write_text(
        "module cellx(input CLK, input D, input SETN, output Q); endmodule\n"
        "module gcd(input wire clk);\n"
        "  wire q;\n"
        "  cellx u(.CLK(clk), .D(clk), .SETN(clk), .Q(q));\n"
        "endmodule\n"
    )
    (tmp_path / "test_gcd.py").write_text("# stub testbench\n")
    (tmp_path / "route.sdf").write_text(sdf_text)
    request = {
        "engine": "icarus",
        "sources": ["gcd.v"],
        "hdl_toplevel": "gcd",
        "testbench": {"module": "test_gcd", "testcase": None},
        "options": {"timescale": ["1ns", "1ps"], "sdf": {"file": "route.sdf"}},
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return str(path)


def _stub_runner(monkeypatch, runner: FakeCocotbRunner) -> None:
    monkeypatch.setattr(
        fv,
        "_import_runner",
        lambda: types.SimpleNamespace(get_runner=lambda name: runner),
    )
    monkeypatch.setattr(fv, "_engine_version", lambda engine: "13.0")
    monkeypatch.setattr(fv, "_cocotb_version", lambda: "2.0.1")


def test_twinless_run_refuses_before_building(tmp_path, monkeypatch):
    runner = FakeCocotbRunner(_RESULTS_XML)
    _stub_runner(monkeypatch, runner)
    request = _request(tmp_path, _sdf(_cell("u", _COND)))

    with pytest.raises(FunctionalVerificationError, match="before the build"):
        run_functional_verification(request)

    assert runner.build_kwargs is None
    assert runner.test_kwargs is None


def test_run_whose_only_twin_is_an_empty_delay_entry_refuses_before_building(
    tmp_path, monkeypatch
):
    runner = FakeCocotbRunner(_RESULTS_XML)
    _stub_runner(monkeypatch, runner)
    request = _request(tmp_path, _sdf(_cell("u", _COND, _EMPTY)))

    with pytest.raises(FunctionalVerificationError, match="before the build"):
        run_functional_verification(request)

    assert runner.build_kwargs is None
    assert runner.test_kwargs is None


def test_run_with_an_empty_delay_and_a_valued_twin_builds_and_counts_both_classes(
    tmp_path, monkeypatch
):
    runner = FakeCocotbRunner(_RESULTS_XML)
    _stub_runner(monkeypatch, runner)
    request = _request(tmp_path, _sdf(_cell("u", _COND, _EMPTY, _BARE)))

    report = run_functional_verification(request)

    assert runner.build_kwargs is not None
    sdf = report["environment"]["sdf"]
    assert sdf["annotated"] is True
    assert sdf["partial"] is True
    assert set(sdf["dropped"]) == {_CLASS, _EMPTY_CLASS}
    for drop in sdf["dropped"].values():
        assert drop["count"] == 1
        assert drop["arcs"] == [_arc("CLK", "Q")]


def test_twinned_run_still_builds_and_counts_the_class(tmp_path, monkeypatch):
    runner = FakeCocotbRunner(_RESULTS_XML)
    _stub_runner(monkeypatch, runner)
    request = _request(tmp_path, _sdf(_cell("u", _COND, _BARE)))

    report = run_functional_verification(request)

    assert runner.build_kwargs is not None
    dropped = report["environment"]["sdf"]["dropped"]
    assert dropped[_CLASS]["count"] == 1
    assert dropped[_CLASS]["arcs"] == [_arc("CLK", "Q")]
    assert report["environment"]["sdf"]["partial"] is True


def test_cli_emits_the_error_envelope_with_the_twinless_arcs(
    tmp_path, monkeypatch, capsys
):
    _stub_runner(monkeypatch, FakeCocotbRunner(_RESULTS_XML))
    request = _request(tmp_path, _sdf(_cell("u1", _COND, _BARE), _cell("u2", _COND)))

    code = main(["functional-verification", request, "--format", "json"])

    assert code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["command"] == "functional-verification"
    assert "refused before the build" in error["message"]
    assert error["sdf"]["dropped"][_CLASS]["count"] == 1
    assert error["sdf"]["dropped"][_CLASS]["arcs"] == [_arc("CLK", "Q")]


# -- Icarus applies the twin's delay once the conditional siblings are gone ----

_CONDITIONAL_PATH = "if (D) (posedge CLK => (Q:D)) = (1.0,1.0);"
_UNCONDITIONAL_PATH = "(posedge CLK => (Q:D)) = (1.0,1.0);"

_VERILOG = """\
`timescale 1ns/1ps
module cellx(input CLK, input D, input SETN, output reg Q);
  specify
    {paths}
  endspecify
  always @(posedge CLK) Q <= D;
endmodule
module top;
  reg CLK = 0, D = 1, SETN = 1; wire Q;
  cellx u(.CLK(CLK), .D(D), .SETN(SETN), .Q(Q));
  initial $sdf_annotate("t.sdf", top);
  always @(Q) $display("Q at %0.3f", $realtime);
  initial begin #5 CLK = 1; #20 $finish; end
endmodule
"""


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("paths", "twin_ns", "expected_ns"),
    [
        # the model's own path is 1.0 ns; the twin's 1.5 / 0.2 ns replaces it
        (_UNCONDITIONAL_PATH, "1.5", 6.5),
        (f"{_CONDITIONAL_PATH}\n    {_UNCONDITIONAL_PATH}", "0.2", 5.2),
    ],
)
def test_icarus_applies_the_twin_delay_after_the_drop(
    tmp_path, paths, twin_ns, expected_ns
):
    delay = f"({twin_ns}:{twin_ns}:{twin_ns}) ({twin_ns}:{twin_ns}:{twin_ns})"
    sdf = _sdf(
        _cell(
            "u",
            "(COND ~CLK&~D&SETN (IOPATH (posedge CLK) Q (0.5:0.5:0.5) (0.5:0.5:0.5)))",
            f"(IOPATH (posedge CLK) Q {delay})",
        )
    )
    source = tmp_path / "source.sdf"
    source.write_text(sdf)
    twin._reject_twinless_cond_arcs(str(source), {}, {}, {})  # twinned: nothing refused
    text, count, _ = steps._drop_sdf_cond_expression_iopaths(str(source))
    assert count == 1
    (tmp_path / "t.sdf").write_text(text)
    (tmp_path / "t.v").write_text(_VERILOG.format(paths=paths))

    subprocess.run(
        ["iverilog", "-gspecify", "-o", "t.vvp", "t.v"], cwd=tmp_path, check=True
    )
    out = subprocess.run(
        ["vvp", "t.vvp"], cwd=tmp_path, capture_output=True, text=True, check=True
    )

    assert "SDF ERROR" not in out.stdout + out.stderr
    times = [float(t) for t in re.findall(r"Q at ([0-9.]+)", out.stdout)]
    assert times == [pytest.approx(expected_ns)]
