"""The ``.subckt`` selection scan behind ``klt netlist --check --subckt``
(issue #10851).

``klayout_tools.netlist_subckt`` finds the one top-level ``.subckt NAME``
definition a ``--subckt`` check compares. These cases pin the scan itself --
whole-token and case-insensitive matching, ``+`` continuations, nesting,
``.control`` blocks and the four ways a definition can fail to be selected --
straight on deck text, without xschem. The verdict built on top of it is
``tests/test_netlist_check_subckt.py``.
"""

from __future__ import annotations

import pytest

from klayout_tools.netlist_subckt import (
    SELECTION_PROBLEMS,
    _named_definitions,
    _preceding_record,
    _selected_span,
    _top_level_subckts,
)


def _select(deck: str, name: str = "cell"):
    return _selected_span(_named_definitions(deck.encode("utf-8"), name))


def test_problem_vocabulary_is_closed_and_ordered():
    assert SELECTION_PROBLEMS == (
        "missing_file",
        "not_found",
        "duplicate",
        "unterminated",
        "malformed",
    )


@pytest.mark.parametrize(
    ("deck", "expected"),
    [
        (".subckt cell a b\n.ends\n", (0, 1)),
        # The directive and the name are read case-insensitively, as SPICE
        # reads both, and the span covers every line of the definition.
        (".SUBCKT CELL a b\nR1 a b 1k\n.EnDs CELL\n", (0, 2)),
        ("* header\n\n.subckt cell a b\n.ends\n", (2, 3)),
        # xschem's informational comment is not a definition, and the deck
        # terminator is not an `.ends`.
        ("**.subckt cell a b\n**.ends\n.subckt other a\n.ends\n.end\n", "not_found"),
    ],
)
def test_a_closed_top_level_definition_is_its_line_span(deck, expected):
    assert _select(deck) == expected


@pytest.mark.parametrize(
    "deck", [".subckt cellx a b\n.ends\n", ".subckt cel a\n.ends\n"]
)
def test_the_name_is_a_whole_token_never_a_prefix(deck):
    assert _select(deck) == "not_found"


def test_a_continuation_line_is_part_of_the_card_it_continues():
    """A ``+`` line never starts a card, so a wrapped header is still one
    header, a wrapped device card stays inside the definition, and a
    continuation that merely spells `.ends` closes nothing."""
    deck = ".subckt cell\n+ a b c\nX1 a b c\n+ subckt\n.ends\n"
    assert _select(deck) == (0, 4)
    assert _select(".subckt cell a\n+ b\nX1 a b\n+ .ends\n") == "unterminated"


def test_a_continuation_after_a_comment_joins_nothing():
    """The rule the comparison folds by: a ``+`` joins only onto a non-blank,
    non-comment line."""
    assert _select(".subckt cell a\n** note\n+ .ends\n.ends\n") == (0, 3)


def test_a_nested_definition_belongs_to_its_parent():
    deck = ".subckt cell a\n.subckt leaf x\n.ends leaf\n.ends cell\n"
    assert _select(deck) == (0, 3)
    assert _select(deck, "leaf") == "not_found"


def test_a_duplicate_is_two_top_level_definitions():
    deck = ".subckt cell a\n.ends\n.subckt cell b\n.ends\n"
    assert _select(deck) == "duplicate"


def test_a_stray_ends_outside_every_definition_is_ignored():
    assert _select(".ends\n.subckt cell a\n.ends\n.ends\n") == (1, 2)


@pytest.mark.parametrize(
    "deck",
    [
        ".subckt cell a\n",
        # A nested definition left open leaves its parent open too.
        ".subckt cell a\n.subckt inner x\n",
    ],
)
def test_a_definition_no_ends_closes_is_unterminated(deck):
    assert _select(deck) == "unterminated"


def test_a_closed_control_block_hides_no_directive():
    deck = ".subckt cell a\n.control\nset filetype=ascii\n.endc\n.ends\n"
    assert _select(deck) == (0, 4)


def test_an_unclosed_control_block_is_malformed_not_unterminated():
    """The `.ends` is there but unreachable: an unclosed `.control` swallows
    it, which is a different repair from a missing `.ends`."""
    deck = ".subckt cell a\n.control\nrun\n.ends\n"
    assert _select(deck) == "malformed"


def test_crlf_line_endings_do_not_change_the_scan():
    assert _select(".subckt cell a\r\n.ends\r\n") == (0, 1)


def test_definitions_are_listed_in_file_order_with_their_names():
    lines = b"**.subckt fake\n.subckt b x\n.ends\n.subckt a y\n.ends\n".split(b"\n")
    assert [(d.name, d.start, d.end) for d in _top_level_subckts(lines)] == [
        (b"b", 1, 2),
        (b"a", 3, 4),
    ]


def test_the_inputs_record_is_the_one_directly_above_the_definition():
    """A concatenated deck has one record per cell; the selected definition's
    is the one in the comment run above its header, the nearest first."""
    deck = (
        b'** klt-netlist-inputs: {"xschem_version": "3.4.6"}\n'
        b".subckt other a\n.ends\n"
        b'** klt-netlist-inputs: {"xschem_version": "3.4.7"}\n'
        b"** sch_path: /checkout/cell.sch\n"
        b".subckt cell a\n.ends\n"
    )
    definitions = _named_definitions(deck, "cell")
    assert _preceding_record(deck, definitions) == {"xschem_version": "3.4.7"}
    assert _preceding_record(deck, _named_definitions(deck, "other")) == {
        "xschem_version": "3.4.6"
    }


def test_a_definition_with_no_record_above_it_has_none():
    """A card, not a comment, ends the run: a record above that card belongs
    to whatever precedes it, not to the definition below."""
    deck = (
        b'** klt-netlist-inputs: {"xschem_version": "3.4.7"}\n'
        b"R1 a b 1k\n.subckt cell a\n.ends\n"
    )
    assert _preceding_record(deck, _named_definitions(deck, "cell")) is None
    assert _preceding_record(b".subckt cell a\n.ends\n", []) is None
