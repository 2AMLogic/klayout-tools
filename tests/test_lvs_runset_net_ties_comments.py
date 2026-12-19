"""``hints.short_nets.nets`` on the ``klayout-runset`` engine: a full-line
comment is no card (issue #9731).

The CDL/HSPICE dialects the reference may be written in open a comment with
``$`` or ``;`` as well as ``*``, and the package's shared inline-comment rule
(:func:`klayout_tools._spice_text.strip_spice_inline_comment`) says so. A line
that rule leaves empty has no token to read as an element letter, so the join
must treat it as the comment it is -- not crash on it, and not let a member
named only in it pass for a node of the reference. Same fixture and helpers as
``tests/test_lvs_runset_net_ties.py``; the same text through ``run_lvs`` is
``tests/test_lvs_runset_net_ties_report.py``.
"""

from __future__ import annotations

import pytest

from klayout_tools.lvs_base import LvsError
from test_lvs_runset_net_ties import FIXTURE, TIE, _tie

#: The first four name the member ``body``, so the rewrite's substring
#: prefilter fires on them (a ``VSS``-style group meets ``$ substrate ...``).
COMMENTS = [
    "$ body sits on the rail",
    "; body sits on the rail",
    "   $ body",
    "\t;body",
    "$",
    ";",
]


@pytest.mark.parametrize("comment", COMMENTS)
def test_a_full_line_dollar_or_semicolon_comment_is_no_card(comment):
    """The join is identical to that of the same reference without the line,
    wherever it sits, and the line itself is kept as written."""
    expected = _tie(FIXTURE, TIE)
    lines = FIXTURE.split("\n")
    for position in range(len(lines)):
        commented = "\n".join([*lines[:position], comment, *lines[position:]])
        tied = _tie(commented, TIE)
        assert tied.renames == expected.renames, position
        assert tied.groups == expected.groups, position
        kept = tied.text.split("\n")
        assert kept.pop(position) == comment, position
        assert "\n".join(kept) == expected.text, position


@pytest.mark.parametrize("comment", COMMENTS[:2])
def test_a_comment_names_no_node_and_so_leaves_a_member_unknown(comment):
    """The comment mentioning ``body`` is not a card, so it does not make
    ``body`` a node of the reference: the typo guard still fires."""
    text = f".subckt S RAIL a\n{comment}\nR1 a RAIL 1k\n.ends\n"
    with pytest.raises(LvsError, match="'body'.*names no node"):
        _tie(text, TIE)
