"""Issue #11246: every shape the conditional-path wrapper does not cover is
left to the #9513 refusal, which names the instances it did not apply to.

The fixtures and the pass itself are
``tests/test_functional_verification_sdf_cond_wrapper.py``'s.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import functional_verification_sdf_cond_placement as placement
from klayout_tools import functional_verification_sdf_cond_twin as twin
from klayout_tools.functional_verification import FunctionalVerificationError
from test_functional_verification_sdf_cond_wrapper import (
    _CELL,
    _TOP,
    _apply,
    _cell,
    _entry_text,
    _four,
    _four_entries_text,
    _sdf,
    _sources,
    _write,
)


def _uncovered(tmp_path: Path, sdf: str, sources: list[str], **kwargs) -> dict:
    step = _apply(tmp_path, sdf, sources, **kwargs)
    assert step.carried == [] and step.sdf_path == str(tmp_path / "route.sdf")
    assert not (tmp_path / "out").exists()
    assert len(step.uncovered) == 1
    return step.uncovered[0]


@pytest.mark.parametrize(
    "second",
    [
        _four(),
        _cell("u", "(IOPATH A Y (1) (1))"),
        _cell("u /* again */", "(IOPATH A Y (1) (1))"),
        _cell("\\u", "(IOPATH A Y (1) (1))"),
    ],
    ids=["same-entries", "bare-only", "comment", "escaped"],
)
def test_an_instance_named_by_two_cell_blocks_is_not_retyped(tmp_path, second):
    record = _uncovered(tmp_path, _sdf(_four(), second), _sources(tmp_path))
    assert record == {
        "instance": "u",
        "celltype": "cellx",
        "reason": "2 CELL blocks name this instance, and the wrapper carries the "
        "delays of one block only",
    }


def test_a_commented_out_cell_block_is_not_a_second_block(tmp_path):
    second = "/*\n" + _four() + "*/\n"
    step = _apply(tmp_path, _sdf(_four(), second), _sources(tmp_path))

    assert step.uncovered == []
    assert [record["instance"] for record in step.carried] == ["u"]


@pytest.mark.parametrize(
    "second",
    [
        _four("u_blk\\/_1_"),
        _cell("u_blk\\/_1_ /* again */", "(IOPATH A Y (1) (1))"),
        _cell("u_blk\\/_1_", "(IOPATH A Y (1) (1))"),
    ],
    ids=["same-entries", "comment", "bare-only"],
)
def test_an_escaped_instance_named_by_two_cell_blocks_is_not_retyped(tmp_path, second):
    # Two wrapper modules of one name would be a hard Icarus build error, so
    # the block count must see through the SDF's escapes (issue #11653).
    top = _TOP.replace("cellx u (", "cellx \\u_blk/_1_ (")
    record = _uncovered(
        tmp_path, _sdf(_four("u_blk\\/_1_"), second), _sources(tmp_path, top=top)
    )
    assert record == {
        "instance": "u_blk\\/_1_",
        "celltype": "cellx",
        "reason": "2 CELL blocks name this instance, and the wrapper carries the "
        "delays of one block only",
    }


def test_a_plain_and_an_escaped_spelling_of_one_instance_are_two_blocks(tmp_path):
    top = _TOP.replace("cellx u (", "cellx u$1 (")
    record = _uncovered(
        tmp_path,
        _sdf(_four("u\\$1"), _cell("u$1", "(IOPATH A Y (1) (1))")),
        _sources(tmp_path, top=top),
    )
    assert record == {
        "instance": "u\\$1",
        "celltype": "cellx",
        "reason": "2 CELL blocks name this instance, and the wrapper carries the "
        "delays of one block only",
    }


def test_two_instances_spelling_one_wrapper_name_are_not_both_wrapped(tmp_path):
    top = _TOP.replace(
        "  cellx u (.A(a), .B(b), .Y(y));",
        "  cellx y_u (.A(a), .B(b), .Y(y));\n  cellx_y u (.A(a), .B(b), .Y(y));",
    )
    cells = _CELL + _CELL.replace("module cellx ", "module cellx_y ")
    sdf = _sdf(_four("y_u"), _cell("u", _four_entries_text(), celltype="cellx_y"))
    step = _apply(tmp_path, sdf, _sources(tmp_path, top=top, cell=cells))
    assert [record["instance"] for record in step.carried] == ["y_u"]
    assert step.uncovered == [
        {
            "instance": "u",
            "celltype": "cellx_y",
            "reason": "the wrapper module name 'klt_cond_wrap_cellx_y_u' is "
            "already taken",
        }
    ]


def test_a_model_path_with_no_equivalent_entry_would_run_at_the_models_delay(tmp_path):
    body = "\n".join(_entry_text(c) for c in ("~B", "B", "A"))
    reason = _uncovered(tmp_path, _sdf(_cell("u", body)), _sources(tmp_path))["reason"]
    assert reason == (
        "a conditional path of the model has no equivalent COND entry, so that "
        "state would run at the model's own delay"
    )


def test_an_entry_matching_no_model_path_is_not_carried(tmp_path):
    reason = _uncovered(
        tmp_path,
        _sdf(_cell("u", _four_entries_text() + "\n(COND A (IOPATH A Y (1) (1)))")),
        _sources(tmp_path),
    )["reason"]
    assert reason == "a COND entry matches no conditional path of the model"


def test_an_arc_the_model_does_not_declare_is_not_carried(tmp_path):
    reason = _uncovered(
        tmp_path, _sdf(_cell("u", "(COND A (IOPATH Y A (1) (1)))")), _sources(tmp_path)
    )["reason"]
    assert reason == "the model declares no path Y => A"


@pytest.mark.parametrize(
    ("entry", "fragment"),
    [
        ("(COND B (IOPATH (posedge A) Y (1) (1)))", "form the wrapper does not carry"),
        ("(COND B (IOPATH A Y (1::2) (1)))", "form the wrapper does not carry"),
        ("(COND B (IOPATH A Y (1) (1) (1)))", "form the wrapper does not carry"),
        ("(COND B (IOPATH A Y () ()))", "form the wrapper does not carry"),
        ("(COND B==2'b01 (IOPATH A Y (1) (1)))", "the COND condition"),
        ("(COND A[0] (IOPATH B Y (1) (1)))", "the COND condition"),
        ("(COND Y (IOPATH B Y (1) (1)))", "the COND condition"),
        ("(CONDELSE (IOPATH A Y (1) (1)))", "CONDELSE"),
    ],
)
def test_unsupported_entry_forms_stay_with_the_refusal(tmp_path, entry, fragment):
    body = _four_entries_text() + "\n" + entry
    reason = _uncovered(tmp_path, _sdf(_cell("u", body)), _sources(tmp_path))["reason"]
    assert fragment in reason


def test_a_bare_twin_beside_twinless_entries_is_not_rewritten(tmp_path):
    reason = _uncovered(
        tmp_path,
        _sdf(_cell("u", _four_entries_text() + "\n(IOPATH A Y (1) (1))")),
        _sources(tmp_path),
    )["reason"]
    assert reason == "its CELL also holds an unconditional IOPATH with delay operands"


def test_an_increment_clause_stays_with_the_refusal(tmp_path):
    reason = _uncovered(
        tmp_path,
        _sdf(_cell("u", _four_entries_text(), kind="INCREMENT")),
        _sources(tmp_path),
    )["reason"]
    assert "INCREMENT" in reason


@pytest.mark.parametrize(
    "instance", ["sub.u", "g\\[0\\]\\.sub\\.u1", "*", "", "u[0]", "u\\\\"]
)
def test_any_instance_but_a_direct_named_one_stays_with_the_refusal(tmp_path, instance):
    reason = _uncovered(
        tmp_path, _sdf(_cell(instance, _four_entries_text())), _sources(tmp_path)
    )["reason"]
    assert reason == f"its INSTANCE {instance!r} is not a plain identifier"


def test_a_hierarchical_instance_stays_with_the_refusal_under_a_slash_divider(
    tmp_path,
):
    reason = _uncovered(
        tmp_path,
        _sdf(_cell("u_blk/_1_", _four_entries_text())).replace(
            "(DIVIDER .)", "(DIVIDER /)"
        ),
        _sources(tmp_path),
    )["reason"]
    assert reason == "its INSTANCE 'u_blk/_1_' is not a plain identifier"


def test_a_celltype_that_is_not_a_module_name_stays(tmp_path):
    reason = _uncovered(
        tmp_path, _sdf(_four().replace('"cellx"', '"a.b"')), _sources(tmp_path)
    )["reason"]
    assert reason == "its CELLTYPE 'a.b' is not a plain identifier"


@pytest.mark.parametrize(
    ("cell", "fragment"),
    [
        (
            _CELL.replace("if (A) (B => Y) = 0;", "(B => Y) = 0;"),
            "declares an unconditional path B => Y",
        ),
        (_CELL.replace("if (A) (B => Y) = 0;", ""), "matches no conditional path"),
        (
            _CELL.replace("if (A) (B => Y) = 0;", "if (A) (B => Y) = (1, 1);"),
            "own delay on `if (A)` B => Y is not zero",
        ),
        (
            _CELL.replace("if (A) (B => Y) = 0;", "ifnone (A => Y) = 0;"),
            "`ifnone` path",
        ),
        (
            _CELL.replace("if (A) (B => Y) = 0;", "if (A) (posedge B => (Y:A)) = 0;"),
            "not level-sensitive",
        ),
        (
            _CELL.replace("if (A) (B => Y) = 0;", "if (A) (B, A => Y) = 0;"),
            "not level-sensitive",
        ),
        (
            _CELL.replace("if (A) (B => Y) = 0;", "if (A[0]) (B => Y) = 0;"),
            "the model's `if` condition",
        ),
        (
            _CELL.replace("if (A) (B => Y) = 0;", "if (Y) (B => Y) = 0;"),
            "the model's `if` condition",
        ),
        (_CELL.replace("if (A) (B => Y) = 0;", "if (A) (B *> Y) = 0;"), "cannot read"),
        (_CELL.replace("input A, B;", "input A, B, C;"), "are not all scalar"),
        (_CELL.replace("output Y;", "output [1:0] Y;"), "are not all scalar"),
        (_CELL.replace("input A, B;", "inout A, B;"), "are not all scalar"),
        ("module other; endmodule", "declares module 'cellx' 0 times"),
        (_CELL + _CELL, "declares module 'cellx' 2 times"),
        ("module klt_cond_wrap_cellx_u; endmodule\n" + _CELL, "already taken"),
        (
            _CELL.replace(
                "module cellx (Y, A, B);", "module cellx (Y, A, B, klt_cond_inner);"
            ).replace("input A, B;", "input A, B, klt_cond_inner;"),
            "already taken",
        ),
    ],
)
def test_every_model_shape_that_is_not_the_cells_own_conditional_paths_stays(
    tmp_path, cell, fragment
):
    reason = _uncovered(tmp_path, _sdf(_four()), _sources(tmp_path, cell=cell))[
        "reason"
    ]
    assert fragment in reason


@pytest.mark.parametrize(
    ("top", "fragment"),
    [
        (
            _TOP.replace("cellx u (", "cellx #(.W(1)) u ("),
            "not declared once as a plain single instance",
        ),
        (
            _TOP.replace("cellx u (", "cellx u [1:0] ("),
            "not declared once as a plain single instance",
        ),
        (
            _TOP.replace(
                "  cellx u (.A(a), .B(b), .Y(y));",
                "  cellx u (.A(a), .B(b), .Y(y)), v (.A(a), .B(b), .Y(y));",
            ),
            "not a module item of its own",
        ),
        (
            _TOP.replace("  cellx u", "  if (a) begin\n  cellx u").replace(
                ".Y(y));", ".Y(y));\n  end"
            ),
            "not a flat structural netlist",
        ),
        (
            _TOP.replace("cellx u (", "cellx x ("),
            "not declared once as a plain single instance",
        ),
        (
            "module top (a, b, y);\n  input a;\n  input b;\n  output y;\n"
            "  assign y = a;\nendmodule\n",
            "not declared once as a plain single instance",
        ),
        ("", "not declared exactly once"),
    ],
)
def test_every_placement_that_is_not_a_plain_module_item_stays(tmp_path, top, fragment):
    sources = _sources(tmp_path, top=top)
    reason = _uncovered(tmp_path, _sdf(_four()), sources)["reason"]
    assert fragment in reason


def test_a_bench_instantiating_the_dut_twice_cannot_be_rewritten(tmp_path):
    sources = _sources(tmp_path)
    bench = _write(
        tmp_path / "tb.v",
        "module tb; reg a, b; wire y, z; top dut(.a(a), .b(b), .y(y)); "
        "top dut2(.a(a), .b(b), .y(z)); endmodule",
    )
    reason = _uncovered(tmp_path, _sdf(_four()), [*sources, bench], nested=True)[
        "reason"
    ]
    assert reason == (
        "module 'top' is instantiated 2 time(s), so its body cannot be rewritten "
        "for one instance"
    )


def test_the_uncovered_records_name_the_instance_and_cell(tmp_path):
    top = _TOP.replace(
        "  cellx u (.A(a), .B(b), .Y(y));",
        "  cellx u (.A(a), .B(b), .Y(y));\n  cellx v (.A(a), .B(b), .Y(y));",
    )
    mixed = (
        "(IOPATH A Y (1) (1))\n(COND B (IOPATH A Y (1) (1)))"
        + "\n(COND A (IOPATH B Y (1) (1)))"
    )
    sdf = _sdf(_cell("u", mixed), _four("v"))
    step = _apply(tmp_path, sdf, _sources(tmp_path, top=top))
    assert step.uncovered == [
        {
            "instance": "u",
            "celltype": "cellx",
            "reason": "its CELL also holds an unconditional IOPATH with delay operands",
        }
    ]
    assert step.carried[0]["instance"] == "v"


def test_the_refusal_names_the_instances_the_wrapper_left(tmp_path):
    path = _write(tmp_path / "t.sdf", _sdf(_cell("u", "(COND B (IOPATH A Y (1) (1)))")))
    counts: dict[str, int] = {}
    with pytest.raises(FunctionalVerificationError) as refused:
        twin._reject_twinless_cond_arcs(
            path,
            {},
            counts,
            {},
            uncovered=[{"instance": "u", "celltype": "cellx", "reason": "why not"}],
        )
    assert str(refused.value).endswith(
        " The conditional-path wrapper (issue #11246), which carries an instance's "
        "COND-wrapped delays through a generated specify wrapper, did not apply to "
        "1 instance(s): u (cellx): why not."
    )
    assert refused.value.details["sdf"]["cond_wrapper_uncovered"] == [
        {"instance": "u", "celltype": "cellx", "reason": "why not"}
    ]
    assert counts == {}


def test_the_refusal_without_uncovered_records_reads_as_before(tmp_path):
    path = _write(tmp_path / "t.sdf", _sdf(_cell("u", "(COND B (IOPATH A Y (1) (1)))")))
    with pytest.raises(FunctionalVerificationError) as refused:
        twin._reject_twinless_cond_arcs(path, {}, {}, {})
    assert "conditional-path wrapper" not in str(refused.value)
    assert "cond_wrapper_uncovered" not in refused.value.details["sdf"]


def test_the_suffix_lists_three_instances_then_counts_the_rest():
    uncovered = [
        {"instance": f"u{index}", "celltype": "cellx", "reason": "r"}
        for index in range(4)
    ]
    assert twin._uncovered_suffix(uncovered) == (
        " The conditional-path wrapper (issue #11246), which carries an instance's "
        "COND-wrapped delays through a generated specify wrapper, did not apply to "
        "4 instance(s): u0 (cellx): r; u1 (cellx): r; u2 (cellx): r; and 1 more."
    )
    assert "<root>" in twin._uncovered_suffix(
        [{"instance": "", "celltype": "t", "reason": "r"}]
    )
    assert twin._uncovered_suffix([]) == ""


#: A scope instantiated once by a parent; only the parent's text varies.
_ONCE = "module tb; wire a, b, y;\n  top dut(.a(a), .b(b), .y(y));\nendmodule\n"


@pytest.mark.parametrize(
    "bench",
    [
        # One declaration, two instances: the module name occurs once.
        _ONCE.replace(".y(y));", ".y(y)), sibling(.a(a), .b(b), .y());"),
        _ONCE.replace("top dut(", "top dut [1:0] ("),
        _ONCE.replace("  top", "  genvar i;\n  for (i = 0; i < 2; i = i + 1) top"),
        _ONCE.replace("  top", "  for (genvar i = 0; i < 2; i++) begin : g\n  top")
        + "// end\n",
        # The scope's one instantiation sits in a module elaborated twice.
        _ONCE.replace("module tb;", "module mid;")
        + "module tb; mid m0(); mid m1(); endmodule\n",
        _ONCE.replace("module tb;", "module mid;")
        + "module tb; mid m0(), m1(); endmodule\n",
        "`define TWICE(n) top n();\n" + _ONCE,
        _ONCE.replace("wire a, b, y;", "wire a, b, y; `TWIN top other();"),
        # A string holding `//` must not hide the instantiation after it.
        _ONCE.replace(
            "wire a, b, y;",
            'wire a, b, y; initial $display("//"); top other(); initial $display("");',
        ),
    ],
    ids=[
        "instance-list",
        "instance-array",
        "generate-for",
        "generate-block",
        "parent-twice",
        "parent-instance-list",
        "macro-body",
        "macro-on-the-line",
        "comment-marker-in-a-string",
    ],
)
def test_a_scope_not_provably_elaborated_once_is_not_rewritten(tmp_path, bench):
    sources = [*_sources(tmp_path), _write(tmp_path / "tb.v", bench)]
    reason = _uncovered(tmp_path, _sdf(_four()), sources, nested=True)["reason"]
    assert "module 'top'" in reason


@pytest.mark.parametrize(
    "bench",
    [
        _ONCE,
        _ONCE.replace("module tb;", "module mid;")
        + "module tb; initial begin $dumpvars(0, tb); end\n  mid m0(); endmodule\n",
    ],
    ids=["bench", "through-one-parent"],
)
def test_a_scope_elaborated_once_is_still_rewritten(tmp_path, bench):
    sources = [*_sources(tmp_path), _write(tmp_path / "tb.v", bench)]
    step = _apply(tmp_path, _sdf(_four()), sources, nested=True)
    assert step.uncovered == [] and step.carried[0]["instance"] == "u"


def test_an_include_could_hide_an_instantiation(tmp_path):
    sources = _sources(tmp_path, top='`include "more.vh"\n' + _TOP)
    reason = _uncovered(tmp_path, _sdf(_four()), sources)["reason"]
    assert "uses `include" in reason


@pytest.mark.parametrize("argument", ["-ylib", "-c", "-lmore.v", "extra.sv"])
def test_a_build_argument_adding_sources_could_add_instances(tmp_path, argument):
    ready = placement._scope([_TOP], "top", {1}, [argument])
    assert f"holds {argument!r}, which can add Verilog" in ready


def test_a_delay_no_precision_represents_is_not_carried(tmp_path):
    body = _four_entries_text().replace("0.030:", "0.0000001:")
    reason = _uncovered(tmp_path, _sdf(_cell("u", body)), _sources(tmp_path))["reason"]
    assert reason.startswith("a COND delay operand is negative or finer than 1fs")


def test_a_case_inequality_does_not_match_a_negated_signal(tmp_path):
    body = _four_entries_text().replace("(COND ~B ", "(COND B!==1'b1 ")
    reason = _uncovered(tmp_path, _sdf(_cell("u", body)), _sources(tmp_path))["reason"]
    assert "no equivalent COND entry" in reason
