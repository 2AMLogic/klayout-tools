"""The one shared SPICE card tokenizer (issue #5461)."""

import pytest

from klayout_tools._spice_tokens import split_card_assignments, split_spice_tokens

NODES = ["XM1", "d", "g", "s", "b", "sky130_fd_pr__nfet_01v8"]


def test_plain_card_splits_on_whitespace():
    assert split_spice_tokens("M1 d g s b nfet L=0.15u W=1u") == [
        "M1",
        "d",
        "g",
        "s",
        "b",
        "nfet",
        "L=0.15u",
        "W=1u",
    ]


@pytest.mark.parametrize(
    "spelling",
    ["w=1 l=0.15", "w = 1 l = 0.15", "w= 1 l= 0.15", "w =1 l =0.15", "w=1 l = 0.15"],
)
def test_all_four_assignment_spellings_collapse_to_one_token(spelling):
    """ngspice accepts a space on either side of ``=``; every caller here
    goes on to ask "is this token a ``name=value`` parameter?"."""
    assert split_spice_tokens(
        " ".join(["XM1 d g s b sky130_fd_pr__nfet_01v8", spelling])
    ) == [
        *NODES,
        "w=1",
        "l=0.15",
    ]


@pytest.mark.parametrize(
    "value",
    ["(2 * 1u)", "{2 * wn}", "'int((nf+1)/2) * W/nf * 0.18u'", '"2 * 1u"'],
)
def test_expression_values_containing_spaces_stay_whole(value):
    assert split_spice_tokens(f"M1 d g s b nfet w={value}") == [
        "M1",
        "d",
        "g",
        "s",
        "b",
        "nfet",
        f"w={value}",
    ]


def test_spaced_assignment_of_an_expression_value():
    assert split_spice_tokens("M1 d g s b nfet w = (2 * 1u)") == [
        "M1",
        "d",
        "g",
        "s",
        "b",
        "nfet",
        "w=(2 * 1u)",
    ]


def test_nested_groups_do_not_close_early():
    assert split_spice_tokens("M1 a b nfet ad={int((nf+1)/2) * w}") == [
        "M1",
        "a",
        "b",
        "nfet",
        "ad={int((nf+1)/2) * w}",
    ]


def test_quote_shields_an_unbalanced_brace():
    assert split_spice_tokens("M1 a b nfet p='a } b' q=1") == [
        "M1",
        "a",
        "b",
        "nfet",
        "p='a } b'",
        "q=1",
    ]


def test_unbalanced_close_does_not_underflow():
    """A stray ``)`` clamps the depth at zero rather than going negative and
    swallowing the rest of the card."""
    assert split_spice_tokens("M1 a) b nfet w=1") == ["M1", "a)", "b", "nfet", "w=1"]


@pytest.mark.parametrize("line", ["", "   ", "\t\n"])
def test_blank_lines_yield_no_tokens(line):
    assert split_spice_tokens(line) == []


def test_tabs_separate_tokens():
    assert split_spice_tokens("M1\ta\tb\tnfet\tw\t=\t1") == [
        "M1",
        "a",
        "b",
        "nfet",
        "w=1",
    ]


@pytest.mark.parametrize("line", ["=", "= 1", "a =", "w = ", "="])
def test_dangling_equals_is_passed_through_not_dropped(line):
    """A card ending in a bare ``=`` (or starting with one) is malformed
    SPICE; the tokenizer neither raises nor silently drops the ``=``, so a
    caller still sees the text it was given."""
    tokens = split_spice_tokens(line)
    assert "".join(tokens).count("=") == line.count("=")


def _values(tail: str, **options) -> dict[str, str]:
    """``{name: value}`` of a KLayout card's parameter tail, each value with
    its spaces removed (how the pieces are re-joined is not the contract)."""
    tokens = split_spice_tokens(tail, semicolon_comments=True)
    pairs, _model = split_card_assignments(tokens, **options)
    return {name: value.replace(" ", "") for name, value in pairs}


@pytest.mark.parametrize(
    ("tail", "expected"),
    [
        ("L=6 * 1e-6 W=1U", {"L": "6*1e-6", "W": "1U"}),
        # A spaced comparison holds a `=` without starting a parameter.
        ("L=1 == 1 W=1U", {"L": "1==1", "W": "1U"}),
        ("L=6 >= 5 ? 6U : 7U W=1U", {"L": "6>=5?6U:7U", "W": "1U"}),
        ("L=6 <= 7 ? 6U : 7U W=1U", {"L": "6<=7?6U:7U", "W": "1U"}),
        ("W=1 L=6 != 5", {"W": "1", "L": "6!=5"}),
        ("L=6 * x==y W=1", {"L": "6*x==y", "W": "1"}),
        ("L=6 * x>=y W=1", {"L": "6*x>=y", "W": "1"}),
        # What does start one: a KLayout word (letters, digits, `_.$`) and `=`.
        ("L=6 a.b=3 $w=2 _x=1", {"L": "6", "a.b": "3", "$w": "2", "_x": "1"}),
        ("L=6 PARAMS: W=1", {"L": "6", "W": "1"}),
        ("L=6 PaRaMs:W=1", {"L": "6", "W": "1"}),
    ],
)
def test_unbraced_value_runs_to_the_next_parameter(tail, expected):
    assert _values(tail, unbraced_expressions=True) == expected


def test_unbraced_values_are_joined_only_on_request():
    # Every other caller reads ngspice cards, where a value is one token.
    assert _values("L=6 * 1e-6 W=1U") == {"L": "6", "W": "1U"}


@pytest.mark.parametrize("separator", ["PARAMS:", "params: "])
def test_params_separator_keeps_model_and_assignment_spelling(separator):
    tokens = split_spice_tokens(f"d g s b nfet {separator}MM_ok = 0 w=1u")
    assert split_card_assignments(tokens) == ([("MM_ok", "0"), ("w", "1u")], "nfet")
