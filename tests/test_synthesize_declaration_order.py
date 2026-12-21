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
