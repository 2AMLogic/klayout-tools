"""Issues #11246 and #11653: the conditional-path wrapper on an instance a
flattened netlist declares by an escaped identifier.

The fixtures are ``tests/test_functional_verification_sdf_cond_wrapper.py``'s;
the live Icarus runs are
``tests/test_functional_verification_sdf_cond_wrapper_escaped_live.py``.
"""

from __future__ import annotations

import pytest

from klayout_tools import functional_verification_sdf_cond_model as model
from klayout_tools import functional_verification_sdf_cond_twin as twin
from klayout_tools import functional_verification_sdf_rename as rename
from test_functional_verification_sdf_cond_wrapper import (
    _TOP,
    _TS,
    _apply,
    _cell,
    _four,
    _read,
    _sdf,
    _sources,
)

#: The shapes a flattened netlist gives a leaf cell (issue #11653; the
#: curator's table): the Verilog declaration, the SDF spelling, the wrapper.
_ESCAPED = [
    ("\\u_blk/_1_ ", "u_blk\\/_1_", "u_blk__1_"),
    ("\\q_reg[0] ", "q_reg\\[0\\]", "q_reg_0_"),
    ("u$1", "u\\$1", "u$1"),
    ("\\u ", "\\u", "u"),
    ("u", "\\u", "u"),
    ("\\u$1 ", "u\\$1", "u$1"),
    ("\\x)y ", "x\\)y", "x_y"),
    ("\\x(y ", "x\\(y", "x_y"),
    ("\\a//b ", "a\\/\\/b", "a__b"),
]


def _top_declaring(instance: str) -> str:
    """``_TOP`` with its instance declared as written ``instance``."""
    return _TOP.replace("cellx u (", f"cellx {instance}(")


@pytest.mark.parametrize(("declared", "spelled", "suffix"), _ESCAPED)
def test_an_escaped_instance_name_is_wrapped_in_place(
    tmp_path, declared, spelled, suffix
):
    top = _top_declaring(declared)
    sources = _sources(tmp_path, top=top)
    step = _apply(tmp_path, _sdf(_four(spelled)), sources)

    assert step.uncovered == [] and len(step.carried) == 1
    record = step.carried[0]
    # The report names the SDF's spelling; the wrapper's name is plain.
    assert (record["instance"], record["wrapper"]) == (
        spelled,
        f"klt_cond_wrap_cellx_{suffix}",
    )
    assert record["arcs"] == [
        {"from": "A", "to": "Y", "paths": 2},
        {"from": "B", "to": "Y", "paths": 2},
    ]
    # Only the module-type token changes: the instance keeps the name it
    # was declared by, and the caller's file is untouched.
    netlist = _read(record["netlist"])
    assert f"klt_cond_wrap_cellx_{suffix} {declared}(" in netlist
    assert (
        netlist.replace(
            f"klt_cond_wrap_cellx_{suffix} {declared}(", f"cellx {declared}("
        )
        == _TS + top
    )
    assert _read(sources[1]) == _TS + top
    assert (
        f"module klt_cond_wrap_cellx_{suffix} (output Y, input A, input B);"
        in _read(record["file"])
    )
    copied = _read(step.sdf_path)
    assert f'(CELLTYPE "klt_cond_wrap_cellx_{suffix}") (INSTANCE {spelled})' in copied
    assert "COND" not in copied


@pytest.mark.parametrize(
    ("spelled", "declared"),
    [
        ("q_reg\\[0\\]", "\\q_reg[1] "),
        ("u\\$1", "u_1"),
        ("u_blk\\/_1_", "\\u_blk/_1_ [0] "),
        # One escaped identifier the scope simply does not declare.
        ("sub\\/u", "u"),
    ],
    ids=["another-name", "plain-other-name", "instance-array", "undeclared"],
)
def test_an_escaped_instance_the_scope_does_not_declare_stays(
    tmp_path, spelled, declared
):
    step = _apply(
        tmp_path, _sdf(_four(spelled)), _sources(tmp_path, top=_top_declaring(declared))
    )
    assert step.carried == []
    assert step.uncovered == [
        {
            "instance": spelled,
            "celltype": "cellx",
            "reason": f"cellx {spelled} is not declared once as a plain single "
            "instance in module 'top'",
        }
    ]


def test_two_escaped_instances_whose_names_fold_to_one_wrapper_are_not_both_wrapped(
    tmp_path,
):
    top = _TOP.replace(
        "  cellx u (.A(a), .B(b), .Y(y));",
        "  cellx \\u_blk/_1_ (.A(a), .B(b), .Y(y));\n"
        "  cellx u_blk__1_ (.A(a), .B(b), .Y(y));",
    )
    step = _apply(
        tmp_path,
        _sdf(_four("u_blk\\/_1_"), _four("u_blk__1_")),
        _sources(tmp_path, top=top),
    )
    assert [record["instance"] for record in step.carried] == ["u_blk\\/_1_"]
    assert step.uncovered == [
        {
            "instance": "u_blk__1_",
            "celltype": "cellx",
            "reason": "the wrapper module name 'klt_cond_wrap_cellx_u_blk__1_' is "
            "already taken",
        }
    ]


@pytest.mark.parametrize(
    "header",
    [
        "(DIVIDER /)",
        "(DIVIDER / )",
        "( DIVIDER\n  / )",
        "(divider /* the separator */ / // here\n)",
        "// (DIVIDER .)\n(DIVIDER / )",
    ],
    ids=["tight", "space", "newline", "comments", "commented-out-decoy"],
)
def test_a_slash_divider_header_keeps_a_hierarchical_path_uncovered(tmp_path, header):
    # `u_blk/q_reg[0]` is also a flat cell here, but under a `/` divider the
    # SDF names the cell inside `u_blk`, so the flat one must not be retyped.
    sdf = _sdf(_four("u_blk/q_reg\\[0\\]")).replace("(DIVIDER .)", header)
    top = _top_declaring("\\u_blk/q_reg[0] ")
    step = _apply(tmp_path, sdf, _sources(tmp_path, top=top))

    assert step.carried == []
    assert [record["reason"] for record in step.uncovered] == [
        "its INSTANCE 'u_blk/q_reg\\\\[0\\\\]' is not a plain identifier"
    ]


@pytest.mark.parametrize(
    ("text", "divider"),
    [
        ('(DESIGN "(DIVIDER /)") (DIVIDER .)', "."),
        ("/* (DIVIDER /) */", "."),
        ("(DIVIDER . )", "."),
        ("(DIVIDER / )", "/"),
        ("(DIVIDER/)", "/"),
        ("(divider/* */.)", "."),
        ("(DIVIDERS /)", "."),
    ],
)
def test_only_the_active_divider_header_is_read(text, divider):
    assert rename._sdf_divider(text) == divider


def test_an_array_of_instances_is_not_the_escaped_name_it_spells(tmp_path):
    top = _TOP.replace(
        "  cellx u (.A(a), .B(b), .Y(y));",
        "  wire [1:0] spare;\n"
        "  cellx q_reg[2] (.A(a), .B(b), .Y(spare));\n"
        "  cellx \\q_reg[2] (.A(a), .B(b), .Y(y));",
    )
    step = _apply(tmp_path, _sdf(_four("q_reg\\[2\\]")), _sources(tmp_path, top=top))

    assert step.uncovered == [] and len(step.carried) == 1
    netlist = _read(step.carried[0]["netlist"])
    assert "  cellx q_reg[2] (" in netlist
    assert "  klt_cond_wrap_cellx_q_reg_2_ \\q_reg[2] (" in netlist


@pytest.mark.parametrize(
    "name",
    ["top/_1_", "block/if/q", "a//b", "a/*b", 'a"b', "x(y", "end;", "m/endmodule"],
)
def test_the_contents_of_an_escaped_name_are_not_syntax(tmp_path, name):
    top = _top_declaring(f"\\{name} ")
    spelled = "".join(c if c.isalnum() or c == "_" else "\\" + c for c in name)
    # A quote cannot be spelled in an SDF path without opening a string.
    if '"' in name or "//" in name or "/*" in name:
        top = _TOP.replace("  cellx u (", f"  wire \\{name} ;\n  cellx \\u$1 (")
        spelled = "u\\$1"
    step = _apply(tmp_path, _sdf(_four(spelled)), _sources(tmp_path, top=top))

    assert step.uncovered == [] and len(step.carried) == 1
    netlist = _read(step.carried[0]["netlist"])
    assert netlist.replace(step.carried[0]["wrapper"] + " ", "cellx ") == _TS + top


def test_an_escaped_spelling_of_the_scope_module_is_still_an_instantiation(tmp_path):
    # `\\top` is the name `top`: hiding it would miss a second elaboration.
    other = "module other (a, y);\n  \\top u_again (.a(a), .b(a), .y(y));\nendmodule\n"
    step = _apply(tmp_path, _sdf(_four()), _sources(tmp_path, top=_TOP + other))

    assert step.carried == []
    assert "module 'top' is instantiated 1 time(s)" in step.uncovered[0]["reason"]


def test_mask_escaped_names_keeps_length_and_simple_names():
    text = "\\top/_1_ \\top \\if \\u$1 (x)"
    assert model.mask_escaped_names(text) == "\\~~~~~~~ \\top \\~~ \\u$1 (x)"


@pytest.mark.parametrize("spelled", ["x\\)y", "x\\(y", "a\\/\\*b"])
def test_the_refusal_sees_the_entries_behind_an_escaped_delimiter(spelled):
    twinless = twin._sdf_cond_twinless(_sdf(_four(spelled)))

    assert sum(count for count, _ in twinless.values()) == 4
    assert {arc["celltype"] for _, arcs in twinless.values() for arc in arcs} == {
        "cellx"
    }


@pytest.mark.parametrize(
    ("first", "second"),
    [("x\\/\\/a", "x\\/\\/b"), ("x\\/\\*a", "x\\/\\*b")],
    ids=["line-comment-shape", "block-comment-shape"],
)
def test_escaped_names_that_look_like_comments_stay_distinct(tmp_path, first, second):
    top = _TOP.replace(
        "  cellx u (.A(a), .B(b), .Y(y));",
        "".join(
            f"  cellx \\{name.replace(chr(92), '')} (.A(a), .B(b), .Y(y));\n"
            for name in (first, second)
        ),
    )
    step = _apply(
        tmp_path, _sdf(_four(first), _four(second)), _sources(tmp_path, top=top)
    )

    assert step.uncovered == []
    assert [record["instance"] for record in step.carried] == [first, second]


@pytest.mark.parametrize(
    "keywords",
    [
        ("CELL", "CELLTYPE", "instance"),
        ("cell", "celltype", "instance"),
        ("CELL", "CELLTYPE", "Instance /* again */"),
    ],
    ids=["lowercase-instance", "lowercase-cell", "commented"],
)
def test_a_second_block_is_counted_however_its_keywords_are_spelled(tmp_path, keywords):
    cell, celltype, instance = keywords
    bare = (
        _cell("q_reg\\[0\\]", "(IOPATH A Y (1) (1))")
        .replace("(CELL ", f"({cell} ")
        .replace("(CELLTYPE ", f"({celltype} ")
        .replace("(INSTANCE ", f"({instance} ")
    )
    step = _apply(
        tmp_path,
        _sdf(_four("q_reg\\[0\\]"), bare),
        _sources(tmp_path, top=_top_declaring("\\q_reg[0] ")),
    )

    assert step.carried == []
    assert [record["reason"] for record in step.uncovered] == [
        "2 CELL blocks name this instance, and the wrapper carries the delays "
        "of one block only"
    ]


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
    step = _apply(
        tmp_path, _sdf(_four("u_blk\\/_1_"), second), _sources(tmp_path, top=top)
    )
    assert step.carried == []
    [record] = step.uncovered
    assert record == {
        "instance": "u_blk\\/_1_",
        "celltype": "cellx",
        "reason": "2 CELL blocks name this instance, and the wrapper carries the "
        "delays of one block only",
    }


def test_a_plain_and_an_escaped_spelling_of_one_instance_are_two_blocks(tmp_path):
    top = _TOP.replace("cellx u (", "cellx u$1 (")
    step = _apply(
        tmp_path,
        _sdf(_four("u\\$1"), _cell("u$1", "(IOPATH A Y (1) (1))")),
        _sources(tmp_path, top=top),
    )
    assert step.carried == []
    [record] = step.uncovered
    assert record == {
        "instance": "u\\$1",
        "celltype": "cellx",
        "reason": "2 CELL blocks name this instance, and the wrapper carries the "
        "delays of one block only",
    }
