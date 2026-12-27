"""The cell-model readers of the conditional-path wrapper (issue #11246):
``functional_verification_sdf_cond_model``'s ports, ``specify`` paths and
the condition parser both a model's ``if`` and an SDF ``COND`` go through.

Every reader fails closed: a shape it cannot read exactly is ``None`` or
``_ConditionError``, never a guess, so the wrapper pass leaves the instance
to the #9513 refusal.
"""

from __future__ import annotations

import pytest

from klayout_tools import functional_verification_sdf_cond_model as model

_XOR = """\
module cellx(input A, input B, output Y);
  assign Y = A ^ B;
  specify
    if (~B) (A => Y) = (0, 0);
    if (B) (A => Y) = 0;
    if (~A) (B => Y) = (0:0:0, 0.0);
    if (A) (B => Y) = 0;
  endspecify
endmodule
"""
_INPUTS = {"A", "B"}


# -- text and module chunks ---------------------------------------------------


def test_strip_verilog_blanks_comments_strings_and_directives_in_place():
    text = (
        "module t; /* a\n comment */ wire w; // line\n"
        '  initial $display("begin end");\n  `timescale 1ns/1ps\nendmodule\n'
    )
    stripped = model.strip_verilog(text)
    assert len(stripped) == len(text)
    assert stripped[text.index("wire w")] == "w"
    assert "comment" not in stripped and "display" in stripped
    assert "begin" not in stripped and "timescale" not in stripped
    assert stripped[text.index("`timescale")] == " "


def test_module_chunk_is_the_one_declaration_up_to_its_endmodule():
    text = "module other; endmodule\nmodule cellx(A); endmodule\nmodule last; endmodule"
    assert model.module_chunk(text, "cellx") == "module cellx(A); endmodule"


@pytest.mark.parametrize(
    "text",
    [
        "module other; endmodule",
        "module cellx; endmodule module cellx; endmodule",
        "module cellx; module inner; endmodule endmodule",
        "module cellx; module cellx_x; endmodule",
        "module cellx; never closed",
    ],
)
def test_module_chunk_is_none_unless_declared_once_and_flat(text):
    assert model.module_chunk(text, "cellx") is None


# -- ports --------------------------------------------------------------------


def test_ports_of_a_non_ansi_header_with_comma_lists_and_net_types():
    chunk = (
        "module c (Y, A, B);\n\toutput wire Y;\n\tinput A, B;\nassign Y = A; endmodule"
    )
    assert model.module_ports(chunk) == [
        model._Port("Y", "output"),
        model._Port("A", "input"),
        model._Port("B", "input"),
    ]


def test_ports_of_an_ansi_header():
    assert model.module_ports("module c(input logic A, output reg Y); endmodule") == [
        model._Port("A", "input"),
        model._Port("Y", "output"),
    ]


def test_a_specify_block_does_not_hide_a_port_declaration():
    chunk = (
        "module c(A, Y); input A; output Y; specify (A => Y) = 0; endspecify endmodule"
    )
    assert model.module_ports(chunk) == [
        model._Port("A", "input"),
        model._Port("Y", "output"),
    ]


@pytest.mark.parametrize(
    "chunk",
    [
        "module c(input A, Y); output Y; endmodule",  # mixed conventions
        "module c(input [1:0] A, output Y); endmodule",  # a bus
        "module c(A, Y); input A; output [3:0] Y; endmodule",
        "module c(input A, inout Y); endmodule",  # an inout
        "module c(A, Y); input A; inout Y; endmodule",
        "module c(A, Y); input A; endmodule",  # a port with no direction
        "module c(A, Y); input A; output Y; output Y; endmodule",  # declared twice
        "module c(A, Y); input A; output Y;"
        " function f; input A; f = 1; endfunction endmodule",
        "module c #(parameter W = 1)(input A, output Y); endmodule",  # parameters
        "module c(input A, output reg Y = 1'b0); endmodule",  # a default
        "module c(input A, output); endmodule",
        "module c(, A); input A; endmodule",
    ],
)
def test_ports_are_none_for_every_shape_outside_scalar_inputs_and_outputs(chunk):
    assert model.module_ports(chunk) is None


# -- specify paths ------------------------------------------------------------


def test_every_module_path_is_read_with_its_condition_and_delay():
    paths = model.model_paths(_XOR)
    assert paths == [
        model._ModelPath("~B", False, False, "A", "Y", "(0, 0)"),
        model._ModelPath("B", False, False, "A", "Y", "0"),
        model._ModelPath("~A", False, False, "B", "Y", "(0:0:0, 0.0)"),
        model._ModelPath("A", False, False, "B", "Y", "0"),
    ]


def test_timing_checks_and_specparams_are_not_paths():
    chunk = (
        "module c; specify specparam t = 1; $setup(A, posedge B, 1); "
        "(A => Y) = t; endspecify endmodule"
    )
    assert model.model_paths(chunk) == [
        model._ModelPath(None, False, False, "A", "Y", "t")
    ]


def test_ifnone_edge_and_undeclared_delay_shapes_are_read_as_such():
    chunk = (
        "module c; specify\nifnone (posedge A => (Y:B)) = 1;\n"
        "if (A && B) (A, B => Y) = 2;\n(A => Y);\nendspecify endmodule"
    )
    assert model.model_paths(chunk) == [
        model._ModelPath(None, True, True, "A", None, "1"),
        model._ModelPath("A && B", False, False, None, "Y", "2"),
        model._ModelPath(None, False, False, "A", "Y", None),
    ]


@pytest.mark.parametrize(
    "statement",
    [
        "if (A (B => Y) = 1;",  # an unclosed condition
        "(A => Y",  # an unclosed path
        "(A *> Y) = 1;",  # a full-connected path
    ],
)
def test_a_path_statement_outside_the_grammar_makes_the_whole_model_unreadable(
    statement,
):
    chunk = f"module c; specify {statement} endspecify endmodule"
    assert model.model_paths(chunk) is None


def test_a_delay_expression_is_read_as_text_for_the_zero_test_to_judge():
    chunk = "module c; specify (A => Y) = (1 + 2); endspecify endmodule"
    assert model.model_paths(chunk) == [
        model._ModelPath(None, False, False, "A", "Y", "(1 + 2)")
    ]
    assert not model.zero_delay(model.model_paths(chunk)[0].delay)


@pytest.mark.parametrize(
    ("delay", "zero"),
    [
        ("0", True),
        ("(0, 0)", True),
        ("(0:0:0, 0.0, 0e0)", True),
        ("0.000", True),
        (None, False),
        ("(1, 0)", False),
        ("t_rise", False),
        ("(0, 0, 0:0)", False),
        ("(0, )", False),
        ("((0))", False),
        ("(0)(0)", False),
    ],
)
def test_zero_delay_reads_literals_only(delay, zero):
    assert model.zero_delay(delay) is zero


# -- conditions ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("condition", "tree", "text"),
    [
        ("~B", ("not", ("sig", "B")), "~B"),
        ("!B", ("not", ("sig", "B")), "~B"),
        ("B==1'b1", ("==", ("sig", "B"), ("lit", 1)), "(B == 1'b1)"),
        ("1 == B", ("==", ("lit", 1), ("sig", "B")), "(1'b1 == B)"),
        ("B != 1", ("!=", ("sig", "B"), ("lit", 1)), "(B != 1'b1)"),
        ("B===1'b0", ("===", ("sig", "B"), ("lit", 0)), "(B === 1'b0)"),
        ("A !== 1'b1", ("!==", ("sig", "A"), ("lit", 1)), "(A !== 1'b1)"),
        ("(~A & B)", ("and", ("not", ("sig", "A")), ("sig", "B")), "(~A & B)"),
        ("A&&B", ("and", ("sig", "A"), ("sig", "B")), "(A & B)"),
        ("A || ~B", ("or", ("sig", "A"), ("not", ("sig", "B"))), "(A | ~B)"),
        ("A^B", ("xor", ("sig", "A"), ("sig", "B")), "(A ^ B)"),
        ("A == B", ("==", ("sig", "A"), ("sig", "B")), "(A == B)"),
        ("A != B", ("!=", ("sig", "A"), ("sig", "B")), "(A != B)"),
        ("1'b0", ("lit", 0), "1'b0"),
        ("1'b1 == 1", ("==", ("lit", 1), ("lit", 1)), "(1'b1 == 1'b1)"),
        ("~(A & B)", ("not", ("and", ("sig", "A"), ("sig", "B"))), "~((A & B))"),
        ("  B  ", ("sig", "B"), "B"),
    ],
)
def test_conditions_canonicalize_the_bitwise_ops_and_keep_each_equality(
    condition, tree, text
):
    parsed = model.parse_condition(condition, _INPUTS)
    assert parsed == tree and model.render(parsed) == text


def test_verilog_precedence_equality_binds_tighter_than_the_bitwise_ops():
    assert model.parse_condition("A == 1'b1 & B", _INPUTS) == (
        "and",
        ("==", ("sig", "A"), ("lit", 1)),
        ("sig", "B"),
    )
    assert model.parse_condition("A | B & ~A", _INPUTS) == (
        "or",
        ("sig", "A"),
        ("and", ("sig", "B"), ("not", ("sig", "A"))),
    )
    assert model.parse_condition("A && B || B", _INPUTS)[0] == "or"


@pytest.mark.parametrize(
    "condition",
    [
        "C",  # not a port
        "Y",  # an output
        "A[0]",
        "SEL == 2'b01",
        "1'bx",
        "A &",
        "&A",
        "(A",
        "A)",
        "A B",
        "",
        "   ",
        "A + B",
        "A ? B : ~B",
        "A == ",
        "(A))",
    ],
)
def test_a_condition_outside_the_grammar_is_refused(condition):
    with pytest.raises(model._ConditionError):
        model.parse_condition(condition, _INPUTS | {"SEL"})


@pytest.mark.parametrize(
    ("left", "right", "same"),
    [
        ("~B", "B==1'b0", True),
        ("B==1'b1", "B", True),
        ("B != 1'b1", "~B", True),
        ("A ^ B", "A != B", True),
        # Four-state: an unknown input tells these apart (issue #11246).
        ("B !== 1'b1", "~B", False),
        ("B === 1'b1", "B", False),
        ("B === 1'b0", "~B", False),
        ("(A & B) | (A & ~B)", "A", False),
        ("(B == 1'b1) === A", "B === A", False),
        ("~(A | B)", "~A & ~B", True),
        ("A ^ B", "~(A == B)", True),
        ("A & B", "A | B", False),
        ("A", "B", False),
        ("A", "1'b1", False),
    ],
)
def test_equivalence_is_agreement_on_every_four_state_assignment(left, right, same):
    assert (
        model.equivalent(
            model.parse_condition(left, _INPUTS), model.parse_condition(right, _INPUTS)
        )
        is same
    )


def test_equivalence_is_refused_beyond_the_signal_budget():
    wide = {name: 0 for name in "ABCDEFGH"}
    other = "A & B & C & D & E & F & G & H"
    assert not model.equivalent(
        model.parse_condition(other, set(wide)),
        model.parse_condition("I", set(wide) | {"I"}),
    )
    assert model.equivalent(
        model.parse_condition(other, set(wide)), model.parse_condition(other, set(wide))
    )


def test_a_flat_module_has_no_block_or_procedural_construct():
    flat = "module top(input a, output y); cellx u(.A(a), .Y(y)); endmodule"
    assert model.is_flat_module(flat)
    assert not model.is_flat_module("module top; if (a) begin cellx u(); end endmodule")
    assert not model.is_flat_module("module top; always @(*) y = a; endmodule")
    assert not model.is_flat_module("module top; generate endgenerate endmodule")
