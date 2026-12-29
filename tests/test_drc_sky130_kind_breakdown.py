"""The `sky130` deck's rule count per check kind.

Kept out of `tests/test_drc.py`, which the file-size ratchet holds at its
current size.
"""

from __future__ import annotations

from collections import Counter

from klayout_tools.decks import get_deck


def test_sky130_deck_check_kind_breakdown():
    """Structural regression for the deck's own `docs/cli/drc.md` "Coverage"
    kind-breakdown table (#1976, extended by #2321, #2594, #2642, #2934,
    #2936, #3030, #3031, #3316, #4282, #9037, #10366, #10367, #11358 and
    #11397 -- that table's paragraph says which rule each issue added). Fails
    loudly if a rule addition/removal drifts from it."""
    deck = get_deck("sky130")

    assert len(deck) == 168
    counts = Counter(rule.check for rule in deck)
    assert counts == {
        "width": 23,
        "space": 16,
        "isolated": 4,
        "enclosing": 17,
        "enclosed": 4,
        "enclosing_adjacent": 7,
        "separation": 3,
        "area": 10,
        "ongrid": 38,
        "angle": 39,
        "operand_enclosed": 3,
        "operand_separation": 2,
        "edge_length_space": 1,
        "edge_straddle": 1,
    }
