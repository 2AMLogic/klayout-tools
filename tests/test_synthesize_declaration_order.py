"""Tests for `klayout_tools.synthesize_declaration_order`: which source lines
a declaration reorder may move, and the seeded reorder itself (issue #10226).

Pure functions over text -- no Yosys, no PDK. The driver that stages and
maps the variants is `tests/test_synthesize_order_sensitivity.py`.
"""

from __future__ import annotations

import pytest

from klayout_tools import synthesize_declaration_order as decl

#: One line per eligibility rule. The trailing `# N` marks name the lines
#: :func:`decl.movable_reg_lines` must select, by declaration order.
_RTL = """\
`include "defs.vh"
/* module top (
    reg [7:0] in_block_comment;
); */
module decoy (input wire clk);
    reg [7:0] in_other_module;
endmodule
module top #(
    parameter W = 8
) (
    input  wire        clk,
    output reg  [W-1:0] q
);
    localparam N = 2;
    reg [W-1:0] a, b; /* N0 */
    reg signed [3:0] c; // N1
    reg [7:0] initialised = 8'h00;
    reg [7:0] split
        across_lines;
    // reg [7:0] in_line_comment;
    /* reg [7:0] in_block; */ reg [7:0] after_block; // N2
`ifdef EXTRA
    reg [7:0] conditioned;
`else
    reg [7:0] other_branch;
`endif
    reg [7:0] after_endif; // N3
    reg [`W-1:0] uses_macro; // N4
    reg [7:0] with_directive; `ifdef X
`endif
    always @(posedge clk) begin
        reg [7:0] inside_begin;
        q <= a;
    end
    function [7:0] f;
        input [7:0] x;
        reg [7:0] inside_function;
        f = x;
    endfunction
    generate
        if (W > 4) begin : g
            reg [7:0] inside_generate;
        end else begin : h
            reg [7:0] inside_else;
        end
    endgenerate
    case (N)
        2: begin : k
            reg [7:0] inside_case;
        end
    endcase
    if (W > 4)
        reg [7:0] bare_item;
    else
        reg [7:0] bare_else;
    for (genvar i = 0; i < 2; i = i + 1) begin : l
        reg [7:0] inside_for;
    end
    reg [7:0] trailing; // N5
endmodule
"""
_MOVABLE = [
    "a, b;",
    "c;",
    "after_block;",
    "after_endif;",
    "uses_macro;",
    "trailing;",
]


def _lines():
    code = decl.comment_free_lines(_RTL)
    span = decl.find_module(code, "top")
    assert span is not None
    return _RTL.split("\n"), code, span


def _selected():
    lines, code, span = _lines()
    return [code[index].strip() for index in decl.movable_reg_lines(code, span)]


def test_movable_reg_lines_selects_exactly_the_neutral_declarations():
    selected = _selected()

    assert len(selected) == len(_MOVABLE)
    for text, marker in zip(selected, _MOVABLE, strict=True):
        assert marker in text


@pytest.mark.parametrize(
    "line",
    [
        "in_block_comment;",
        "in_other_module;",
        "initialised = 8'h00;",
        "split",
        "across_lines;",
        "in_line_comment;",
        "in_block;",
        "conditioned;",
        "other_branch;",
        "with_directive;",
        "inside_begin;",
        "inside_function;",
        "inside_generate;",
        "inside_else;",
        "inside_case;",
        "bare_item;",
        "bare_else;",
        "inside_for;",
    ],
)
def test_movable_reg_lines_leaves_everything_else_in_place(line):
    assert line not in "".join(_selected())


def test_movable_reg_lines_header_and_endmodule_are_never_candidates():
    lines, code, span = _lines()
    first, _offset, last = span
    movable = decl.movable_reg_lines(code, span)

    assert lines[first].startswith("module top")
    assert lines[last] == "endmodule"
    assert all(first < index < last for index in movable)


def test_comment_free_lines_keeps_line_count_and_column_positions():
    code = decl.comment_free_lines(_RTL)

    assert len(code) == len(_RTL.split("\n"))
    assert [len(line) for line in code] == [len(line) for line in _RTL.split("\n")]
    assert "in_block_comment" not in "".join(code)
    assert "after_block;" in "".join(code)
    # A `//` or `/*` inside a string literal is not a comment (the code
    # after it survives), and an apostrophe is Verilog's literal marker,
    # not a string delimiter.
    quoted = 'module m; reg [7:0] u = "a//b /*c*/"; reg [7:0] v; endmodule'
    assert decl.comment_free_lines(quoted) == [
        quoted.replace('"a//b /*c*/"', " " * len('"a//b /*c*/"'))
    ]
    tailed = "reg [7:0] x = 8'h00; // tail"
    assert decl.comment_free_lines(tailed + "\n reg y;") == [
        tailed.replace("// tail", " " * len("// tail")),
        " reg y;",
    ]


def test_find_module_pairs_nested_modules_and_accepts_automatic():
    text = (
        "module automatic top;\n"
        "module inner; endmodule\n"
        "reg [7:0] a;\n"
        "endmodule\n"
        "module later; endmodule\n"
    )
    code = decl.comment_free_lines(text)

    assert decl.find_module(code, "top") == (0, len("module automatic top"), 3)
    # A nested module is never a synthesis top and is not offered.
    assert decl.find_module(code, "inner") is None
    assert decl.find_module(code, "absent") is None


def test_find_module_handles_an_import_clause_and_a_one_line_module():
    text = (
        "module m import pkg::*;\n"
        "  #(parameter W = 1)\n"
        "  (input wire [W-1:0] a);\n"
        "reg [7:0] a;\n"
        "endmodule\n"
        "module n (x); input x; reg [7:0] b; endmodule\n"
    )
    code = decl.comment_free_lines(text)

    assert decl.movable_reg_lines(code, decl.find_module(code, "m")) == [3]
    assert decl.movable_reg_lines(code, decl.find_module(code, "n")) == []


def test_variant_permutation_is_deterministic_and_a_bijection():
    first = decl.variant_permutation(0, 3, 24)
    again = decl.variant_permutation(0, 3, 24)

    assert first == again
    assert sorted(first) == list(range(24))
    assert first != decl.variant_permutation(1, 3, 24)
    assert first != decl.variant_permutation(0, 4, 24)
    # Variant `index` depends on nothing but (seed, index, size) -- not on
    # N, which is not an argument -- and degenerate sizes are identities.
    assert decl.variant_permutation(7, 2, 1) == (0,)
    assert decl.variant_permutation(7, 2, 0) == ()
    assert first != tuple(range(24))


def test_permute_moves_only_movable_lines_and_keeps_the_multiset():
    lines, code, span = _lines()
    movable = decl.movable_reg_lines(code, span)
    order = decl.variant_permutation(0, 0, len(movable))

    variant = decl.permute(lines, movable, order)

    assert decl.same_line_multiset(lines, variant)
    assert len(variant) == len(lines)
    assert [variant[index].strip() for index in movable] == [
        lines[movable[source]].strip() for source in order
    ]
    for index, (original, moved) in enumerate(zip(lines, variant, strict=True)):
        if index not in movable:
            assert original == moved
    assert decl.permute(lines, movable, tuple(range(len(movable)))) == lines
    assert not decl.same_line_multiset(lines, lines[:-1])
    assert not decl.same_line_multiset(lines, [*lines[:-1], "reg [7:0] other;"])


_HIER_RTL = """\
module unused (input wire clk);
    reg [7:0] u1;
    reg [7:0] u2;
endmodule
module top (input wire clk);
    reg [7:0] t1;
    leaf u_leaf (.clk(clk), .q(q));
endmodule
module leaf (input wire clk, output q);
    reg [7:0] l1;
    reg [3:0] l2;
    reg l3;
    always @(posedge clk) q <= l1 ^ l2;
endmodule
"""


def _plan(text: str, used: list[str], seed: int = 0, *, top: str = "top"):
    lines = text.split("\n")
    return decl.reorderings(
        [decl.SourceText("top.v", lines, decl.comment_free_lines(text))],
        used,
        seed,
        top=top,
    )


def test_top_level_modules_lists_each_module_once_with_its_span():
    lines, code, span = _lines()

    listed = decl.top_level_modules(code)

    assert listed == [("decoy", decl.find_module(code, "decoy")), ("top", span)]
    assert lines[span[0]].startswith("module top") and lines[span[2]] == "endmodule"
    nested = (
        "module outer;\nmodule inner; endmodule\nendmodule\nmodule after; endmodule\n"
    )
    assert [
        name for name, _ in decl.top_level_modules(decl.comment_free_lines(nested))
    ] == [
        "outer",
        "after",
    ]


def test_source_module_name_recognises_plain_and_parameter_derived_keys():
    declared = {"top", "leaf"}

    assert decl.source_module_name("\\leaf", declared) == "leaf"
    assert (
        decl.source_module_name(
            "$paramod\\leaf\\W=s32'00000000000000000000000000001000", declared
        )
        == "leaf"
    )
    assert decl.source_module_name("$paramod\\W=8\\leaf", declared) == "leaf"
    assert decl.source_module_name("\\counter", declared) is None
    assert decl.source_module_name("$genmodule\\leaf\\g", declared) is None
    assert decl.source_module_name("$paramod\\W=8", declared) is None


def test_split_used_modules_permutes_only_what_is_declared_exactly_once():
    text = (
        "module top;\nendmodule\nmodule leaf;\nendmodule\n"
        "`ifdef A\nmodule twice;\nendmodule\n"
        "`else\nmodule twice;\nendmodule\n`endif\n"
    )
    source = decl.SourceText("top.v", text.split("\n"), decl.comment_free_lines(text))
    keys = [
        "\\twice",
        "\\leaf",
        "\\leaf.x",
        "$paramod\\inc\\W=s32'1000",
        "$paramod\\W=8\\old",
        "$paramod$0a1b\\hashed",
        "$paramod\\W=8",
    ]

    assert decl.split_used_modules(keys, [source], "top") == (
        ["top", "leaf"],
        ["$paramod\\W=8", "hashed", "inc", "leaf.x", "old", "twice"],
    )


def test_module_seed_keeps_the_top_on_the_seed_and_streams_each_other_module():
    assert decl.module_seed(5, "top", "top") == 5

    leaf = decl.module_seed(5, "leaf", "top")

    assert leaf == decl.module_seed(5, "leaf", "top")
    assert leaf not in (
        5,
        decl.module_seed(5, "mid", "top"),
        decl.module_seed(6, "leaf", "top"),
    )


def test_a_design_whose_only_module_is_the_top_is_permuted_as_before():
    lines, code, span = _lines()
    movable = decl.movable_reg_lines(code, span)
    (entry,) = _plan(_RTL, ["top"], 4)

    for index in range(3):
        assert entry.variant(index) == decl.permute(
            lines, movable, decl.variant_permutation(4, index, len(movable))
        )


def test_reorderings_move_each_used_module_within_its_own_body_only():
    lines = _HIER_RTL.split("\n")
    (entry,) = _plan(_HIER_RTL, ["top", "leaf"])

    assert entry.source == "top.v"
    assert [module.name for module in entry.modules] == ["top", "leaf"]
    assert entry.count() == 4
    assert entry.permutable()
    seen = set()
    for index in range(6):
        variant = entry.variant(index)
        assert decl.same_line_multiset(lines, variant)
        assert variant[0:4] == lines[0:4]
        assert variant[4:8] == lines[4:8]
        assert sorted(variant[8:14]) == sorted(lines[8:14])
        seen.add(tuple(variant[8:14]))
    assert seen != {tuple(lines[8:14])}


def test_reorderings_list_neither_an_unused_module_nor_one_without_eligible_lines():
    text = (
        "module top;\n    reg [7:0] a;\n    reg [7:0] b;\n    sub u ();\nendmodule\n"
        "module sub;\n    wire w;\nendmodule\n"
        "module idle;\n    reg [7:0] i1;\n    reg [7:0] i2;\nendmodule\n"
    )
    (entry,) = _plan(text, ["top", "sub"])
    assert [module.name for module in entry.modules] == ["top"]
    assert (entry.count(), entry.permutable()) == (2, True)

    (alone,) = _plan(_HIER_RTL, ["top"])
    assert [module.name for module in alone.modules] == ["top"]
    assert (alone.count(), alone.permutable()) == (1, False)


def test_a_variant_reorders_every_module_of_the_file():
    text = (
        "module top;\n    reg a1;\n    reg a2;\n    reg a3;\nendmodule\n"
        "module leaf;\n    reg b1;\n    reg b2;\n    reg b3;\nendmodule\n"
    )
    lines = text.split("\n")
    (entry,) = _plan(text, ["top", "leaf"])
    variants = [entry.variant(index) for index in range(6)]

    assert any(variant[1:4] != lines[1:4] for variant in variants)
    assert any(variant[6:9] != lines[6:9] for variant in variants)
    for index, variant in enumerate(variants):
        for module in entry.modules:
            order = decl.variant_permutation(module.stream, index, 3)
            assert [variant[slot] for slot in module.movable] == [
                lines[module.movable[source]] for source in order
            ]


def test_equal_sized_modules_do_not_move_in_lockstep():
    text = (
        "module a;\n"
        "    reg [7:0] a1;\n    reg [7:0] a2;\n    reg [7:0] a3;\nendmodule\n"
        "module b;\n"
        "    reg [7:0] b1;\n    reg [7:0] b2;\n    reg [7:0] b3;\nendmodule\n"
    )
    (entry,) = _plan(text, ["a", "b"])

    def names(lines: list[str]) -> list[str]:
        return [line.strip()[-2:] for line in lines]

    assert any(
        names(entry.variant(index)[1:4])
        != [name.replace("b", "a") for name in names(entry.variant(index)[5:8])]
        for index in range(4)
    )


def test_copy_names_keep_the_extension_and_never_collide():
    names = decl.copy_names(["a/top.v", "b/top.v", "c/top.v", "d/1_top.v", "e/leaf.sv"])

    assert names == {
        "a/top.v": "top.v",
        "b/top.v": "1_top.v",
        "c/top.v": "2_top.v",
        "d/1_top.v": "3_1_top.v",
        "e/leaf.sv": "leaf.sv",
    }
