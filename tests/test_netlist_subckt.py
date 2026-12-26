"""The ``.subckt`` selection scan behind ``klt netlist --check --subckt``
(issue #10851).

``klayout_tools.netlist_subckt`` finds the one top-level ``.subckt NAME``
definition a ``--subckt`` check compares. These cases pin the scan itself --
whole-token and case-insensitive matching, comments, ``+`` continuations,
``.macro``, nesting, ``.control`` blocks and the four ways a definition can
fail to be selected -- straight on deck text, without xschem. That ngspice
reads the spellings in :data:`OTHER_SPELLINGS` as ``cell`` is pinned live in
``tests/test_netlist_subckt_ngspice.py``. The verdict built on top of it is
``tests/test_netlist_check_subckt.py``.
"""

from __future__ import annotations

import pytest

from klayout_tools.netlist_subckt import (
    SELECTION_PROBLEMS,
    _named_definitions,
    _preceding_record,
    _selected_span,
    _selection_reason,
    _top_level_subckts,
)


def _select(deck: str, name: str = "cell"):
    return _selected_span(_named_definitions(deck.encode("utf-8"), name))


def _other(header: str, end: str = ".ends") -> str:
    return f"{header}\nR1 a b 9k\n{end}\n"


PLAIN = ".subckt cell a b\nR1 a b 1k\n.ends\n"

#: Definitions of ``cell`` that do not read as one token by token: a scan that
#: misses one reports ``match`` for a cell the simulator may not use.
OTHER_SPELLINGS = {
    "semicolon-glued": _other(".subckt cell; old\n+ a b"),
    "semicolon-glued-both-sides": _other(".subckt cell;old\n+ a b"),
    "slashes-glued": _other(".subckt cell//old\n+ a b"),
    "dollar-before-name": _other(".subckt $ x\n+ cell a b"),
    "dollar-glued-to-comment": _other(".subckt $x\n+ cell a b"),
    "slashes-before-name": _other(".subckt // x\n+ cell a b"),
    "split-by-star-line": _other(".subckt\n* note\n+ cell a b"),
    "split-by-indented-star-line": _other(".subckt\n  * note\n+ cell a b"),
    "split-by-dollar-line": _other(".subckt\n$note\n+ cell a b"),
    "split-by-hash-line": _other(".subckt\n#note\n+ cell a b"),
    "split-by-slash-line": _other(".subckt\n//note\n+ cell a b"),
    "split-by-blank-line": _other(".subckt\n\n+ cell a b"),
    "name-glued-to-plus": _other(".subckt\n+cell a b"),
    "macro": _other(".macro cell a b", ".eom"),
    "macro-upper-case": _other(".MACRO CELL a b", ".EOM"),
    "macro-commented-name": _other(".macro cell; x\n+ a b", ".eom"),
    "macro-split": _other(".macro\n* note\n+ cell a b", ".eom"),
    "ends-with-comment": _other(".subckt cell a b", ".ends;x"),
    "ends-by-prefix": _other(".subckt cell a b", ".endsx"),
}


@pytest.mark.parametrize("other", OTHER_SPELLINGS.values(), ids=OTHER_SPELLINGS)
@pytest.mark.parametrize("order", ["other-first", "other-last"])
def test_every_spelling_of_a_second_definition_is_a_duplicate(other, order):
    deck = other + PLAIN if order == "other-first" else PLAIN + other
    assert _select(deck) == "duplicate"


@pytest.mark.parametrize("name", ["cell$old", "cell$1", "cell$"])
def test_a_dollar_inside_a_token_is_part_of_the_name(name):
    """ngspice reads ``cell$old`` as its own name, not as ``cell`` plus a
    comment, so it neither makes ``cell`` ambiguous nor loses its tail."""
    other = _other(f".subckt {name} a b")
    assert _select(PLAIN + other) == (0, 2)
    assert _select(PLAIN + other, name) == (3, 5)


def test_a_byte_order_mark_does_not_hide_a_definition():
    assert _select("\ufeff" + PLAIN + PLAIN) == "duplicate"


@pytest.mark.parametrize("closer", ["* .ends", "; .ends", "$ .ends", "// .ends"])
def test_a_commented_out_ends_closes_nothing(closer):
    assert _select(f".subckt cell a\n{closer}\n") == "unterminated"


@pytest.mark.parametrize(
    ("deck", "closer"),
    [
        (".macro cell a b\n.ends\n", ".eom"),
        (".subckt cell a b\n.eom\n", ".ends"),
    ],
)
def test_only_its_own_kind_of_directive_closes_a_definition(deck, closer):
    definitions = _named_definitions(deck.encode("utf-8"), "cell")
    assert _selected_span(definitions) == "unterminated"
    assert _selection_reason("committed", "unterminated", "cell", definitions) == (
        "the committed deck's '.subckt cell' definition has no matching " + closer
    )


def test_a_nested_macro_belongs_to_its_parent():
    deck = ".subckt wrap x\n.macro cell a b\n.eom\n.ends\n"
    assert _select(deck) == "not_found"
    assert _select(deck, "wrap") == (0, 3)


def test_a_comment_of_any_kind_keeps_the_inputs_record_in_reach():
    deck = (
        b'** klt-netlist-inputs: {"xschem_version": "3.4.7"}\n'
        b"// note\n; note\n.subckt cell a\n.ends\n"
    )
    assert _preceding_record(deck, _named_definitions(deck, "cell")) == {
        "xschem_version": "3.4.7"
    }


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


def test_a_continuation_after_a_comment_still_continues_the_card():
    """The ``+ .ends`` belongs to the header above the comment, so it closes
    nothing."""
    assert _select(".subckt cell a\n** note\n+ .ends\n.ends\n") == (0, 3)
    assert _select(".subckt cell a\n** note\n+ .ends\n") == "unterminated"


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
