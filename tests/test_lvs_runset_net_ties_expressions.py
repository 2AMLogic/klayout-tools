"""``hints.short_nets.nets`` on the ``klayout-runset`` engine: a card whose
parameters or terminals only look like something else (issue #9731).

Two ways the join read a card wrongly, each pinned here:

* A parameter that carries spaces -- ``w={ 1u + 2u }``, ``w='a * b'``,
  ``w = 1u`` -- split into several tokens, and every extra token counted as a
  positional field: an ``X`` card's callee, an ``M``/``Q`` card's model or a
  ``.subckt`` header's port was read as a node and renamed.
* A terminal spelled like one of IHP's native passive models (``R1 rppd body
  1k``) was taken for the card's model, which left no node to rewrite.

Same fixture and helpers as ``tests/test_lvs_runset_net_ties.py``; the join
as the application reads it is at the bottom.
"""

from __future__ import annotations

import shutil

import klayout.db as kdb
import pytest

import lvs_tmp_repo
from klayout_tools.lvs_base import LvsError
from klayout_tools.lvs_runset_net_tie_tokens import token_spans
from test_lvs_klayout_runset_xschem_top import MINIMAL_ALIGN_DECK
from test_lvs_runset_net_ties import TIE, _card_after_tie, _tie
from test_lvs_runset_net_ties_report import (
    HINT,
    ROW,
    _assert_everything_paired,
    _assert_verdict_is_the_controls,
    _capture,
    _request,
)

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

#: A subcircuit that names ``body`` on a card of its own, so the member is a
#: node of the reference whatever the card under test does.
SCOPE = ".subckt S RAIL\n{card}\nR9 p body 1k\n.ends\n"

#: Every way a parameter's text carries whitespace the join must not split on.
SPACED = [
    "w={ 1u + 2u }",
    "w='1u + 2u'",
    'w="1u + 2u"',
    "w=( 1u + 2u )",
    "w={ f( a, b ) + { c } }",
    "w='{ 1u + ' m=1",  # a quote holds a brace
    "w={ 1u + ) 2u }",  # a closer that does not match closes nothing
    "w = 1u",
    "w= 1u",
    "w =1u",
    "w={ 1u\n+ + 2u }",  # a group over a continuation line
    "w={ 1u $ the group is still open\n+ 2u }",
    "w =\n+ 1u",
]


# --------------------------------------------------------------------------- #
# A parameter with spaces in it is one token
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("params", SPACED)
def test_a_spaced_parameter_leaves_the_callee_of_a_call_alone(params):
    """The callee is named like the member, as in the review's reproducer
    (``.subckt body RAIL w=1`` called as ``X1 RAIL body w={ 1u + 2u }``): the
    one net before it is rewritten, the callee and the parameter are not."""
    text = SCOPE.format(card=f"X1 body body {params}")
    expected = text.replace("X1 body body", "X1 RAIL body").replace(
        "R9 p body", "R9 p RAIL"
    )
    assert _tie(text, TIE).text == expected


@pytest.mark.parametrize("params", SPACED)
def test_a_spaced_parameter_does_not_move_where_the_nodes_end(params):
    """The call's one node is still the only node, whatever the parameter
    holds: a name after it that is not a node (the callee) stays."""
    text = SCOPE.format(card=f"X1 a body {params}")
    assert _tie(text, TIE).text == text.replace("R9 p body", "R9 p RAIL")


@pytest.mark.parametrize("params", SPACED)
def test_a_parameter_naming_the_member_is_left_as_written(params):
    """A member inside an expression is no node, so it is neither rewritten
    nor counted as a node of the reference."""
    body = params.replace("1u", "body", 1)
    text = SCOPE.format(card=f"X1 body child {body}")
    assert _tie(text, TIE).text == text.replace("X1 body", "X1 RAIL").replace(
        "R9 p body", "R9 p RAIL"
    )
    with pytest.raises(LvsError, match="'body'.*names no node"):
        _tie(f".subckt S RAIL\nX1 a child {body}\n.ends\n", TIE)


@pytest.mark.parametrize(
    ("card", "expected"),
    [
        # Three nodes and a model named like the member: the model stays.
        ("M1 d g s body W={ 1u + 2u }", "M1 d g s body W={ 1u + 2u }"),
        ("M1 d g s body W = 1u", "M1 d g s body W = 1u"),
        ("Q1 c b e body AREA={ 1 + 1 }", "Q1 c b e body AREA={ 1 + 1 }"),
        ("J1 d g body area='1 + 1'", "J1 d g body area='1 + 1'"),
        # Four nodes: the fourth is one, and the model after it is not.
        ("M1 d g s body nmos W={ 1u + 2u }", "M1 d g s RAIL nmos W={ 1u + 2u }"),
        ("Q1 c b e body npn AREA={ 1 + 1 }", "Q1 c b e RAIL npn AREA={ 1 + 1 }"),
        ("J1 d g body njf area='1 + 1'", "J1 d g RAIL njf area='1 + 1'"),
    ],
)
def test_a_spaced_parameter_does_not_make_a_model_a_node(card, expected):
    assert _card_after_tie(card) == expected


@pytest.mark.parametrize(
    "header",
    [
        ".subckt TOP RAIL w={ gain * body }",
        ".subckt TOP RAIL w = { gain * body }",
        ".subckt TOP RAIL\n+ w={ gain *\n+ body }",
        ".subckt TOP RAIL params: w='gain * body'",
    ],
)
def test_a_header_parameter_expression_declares_no_port(header):
    """The expression names ``body`` without declaring it: the join goes
    ahead where it used to be refused as a rename of an interface net."""
    text = f"{header}\nR9 p body 1k\n.ends\n"
    assert _tie(text, TIE).text == text.replace("R9 p body", "R9 p RAIL")


def test_a_port_beside_a_header_expression_is_still_refused():
    text = ".subckt TOP body w={ 1u + 2u }\nR9 p body 1k\n.ends\n"
    with pytest.raises(LvsError, match="'body'.*port of subckt 'TOP'"):
        _tie(text, TIE)


# --------------------------------------------------------------------------- #
# The tokens themselves
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("raw", "tokens"),
    [
        ("X1 a b w={ 1u + 2u } m=1", ["X1", "a", "b", "w={ 1u + 2u }", "m=1"]),
        ("X1 a w='1u + 2u' b", ["X1", "a", "w='1u + 2u'", "b"]),
        ('X1 a w="1u + 2u" b', ["X1", "a", 'w="1u + 2u"', "b"]),
        ("X1 a w=( 1u + ( 2u ) ) b", ["X1", "a", "w=( 1u + ( 2u ) )", "b"]),
        ("X1 a w='{ 1u' b", ["X1", "a", "w='{ 1u'", "b"]),
        ('X1 a w={ " } " } b', ["X1", "a", 'w={ " } " }', "b"]),
        ("X1 a w={ 1u ) 2u } b", ["X1", "a", "w={ 1u ) 2u }", "b"]),
        ("X1 a w = 1u b", ["X1", "a", "w = 1u", "b"]),
        ("X1 a w= 1u b", ["X1", "a", "w= 1u", "b"]),
        ("X1 a w =1u b", ["X1", "a", "w =1u", "b"]),
        ("X1 a w={ 1u +", ["X1", "a", "w={ 1u +"]),
        ("X1 a w={ 1 } $ note", ["X1", "a", "w={ 1 }"]),
        ("X1 a b\n+ c d", ["X1", "a", "b", "c", "d"]),
        ("X1 a b\n  +c", ["X1", "a", "b", "c"]),
        ("X1 a $ note\n+ b", ["X1", "a", "b"]),
        ("X1 a w={ 1u\n+ 2u } b", ["X1", "a", "w={ 1u\n+ 2u }", "b"]),
        ("X1 a w={ 1u $ x\n+ 2u } b", ["X1", "a", "w={ 1u $ x\n+ 2u }", "b"]),
        ("X1 a w =\n+ 1u b", ["X1", "a", "w =\n+ 1u", "b"]),
        ("X1 $1 $ note", ["X1", "$1"]),
    ],
)
def test_the_tokens_of_a_card(raw, tokens):
    """Each token is the card's own text at its span, and a line's comment and
    a continuation's ``+`` belong to none."""
    spans = token_spans(raw)
    assert [token for token, _, _ in spans] == tokens
    assert all(raw[begin:end] == token for token, begin, end in spans)


# --------------------------------------------------------------------------- #
# A terminal named like a native passive model is a terminal
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("card", "expected"),
    [
        # The review's three: the first terminal is spelled like the model.
        ("R1 rppd body 1k", "R1 rppd RAIL 1k"),
        ("C1 cap_cmim body 1p", "C1 cap_cmim RAIL 1p"),
        ("L1 inductor body 1n", "L1 inductor RAIL 1n"),
        # The rest of the family, and the terminal the other way round.
        ("R1 rhigh body 1k", "R1 rhigh RAIL 1k"),
        ("R1 rsil body 1k", "R1 rsil RAIL 1k"),
        ("L1 inductor3 body 1n", "L1 inductor3 RAIL 1n"),
        ("R1 body rppd 1k", "R1 RAIL rppd 1k"),
        ("C1 body cap_cmim 1p", "C1 RAIL cap_cmim 1p"),
        ("L1 body inductor 1n", "L1 RAIL inductor 1n"),
        # A substrate riding a parameter.
        (
            "Rp2 rppd body 520 $SUB=body $[rppd] m=1",
            "Rp2 rppd RAIL 520 $SUB=RAIL $[rppd] m=1",
        ),
        (
            "Rp2 rppd body 520 $SUB = body $[rppd] m=1",
            "Rp2 rppd RAIL 520 $SUB = RAIL $[rppd] m=1",
        ),
        # The model where a model belongs is still the model.
        ("R1 rppd body body rppd w=1u l=1u", "R1 rppd RAIL RAIL rppd w=1u l=1u"),
        ("R1 a body rppd w=1u l=1u", "R1 a RAIL rppd w=1u l=1u"),
    ],
)
def test_a_terminal_spelled_like_a_native_model_is_a_node(card, expected):
    assert _card_after_tie(card) == expected


@pytest.mark.parametrize(
    "card", ["R1 rppd body 1k", "C1 cap_cmim body 1p", "L1 inductor body 1n"]
)
def test_the_reader_finds_both_cards_on_the_rail(card, tmp_path):
    """The staged text as KLayout's own reader reads it: the second terminal
    of the resistor, capacitor or inductor sits on the port, like the one of
    the plain card before it -- not on a net of its own named ``BODY``."""
    text = f".subckt TOP RAIL\nR0 p body 2k\n{card}\n.ends\n"
    staged = tmp_path / "joined.sp"
    staged.write_text(_tie(text, TIE).text)
    netlist = kdb.Netlist()
    netlist.read(str(staged), kdb.NetlistSpiceReader())
    top = netlist.circuit_by_name("TOP")
    assert [d.net_for_terminal(1).name for d in top.each_device()] == ["RAIL"] * 2


# --------------------------------------------------------------------------- #
# The application itself
# --------------------------------------------------------------------------- #

#: The reproducer of the review: the leaf subcircuit is named ``body``, like
#: the net it keeps its bulk terminal on, and is called with a parameter that
#: has spaces in it.
CALLS = """\
.subckt body RAIL w=1
M1 n1 n2 n3 body NMOS L=0.2u W=0.4u
.ends
.subckt TOP
X1 RAIL body w={ 1u + 2u }
X2 RAIL body w={ 1u + 2u }
.ends
"""

#: What the hint is to do for the caller: the bulk terminal on the rail, every
#: call as written.
HAND_JOINED = CALLS.replace("n3 body NMOS", "n3 RAIL NMOS")


@pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout binary absent")
def test_real_runset_keeps_the_callee_of_a_call_with_a_spaced_parameter(
    tmp_path, monkeypatch
):
    """The standalone application, reading the staged copy with KLayout's own
    reader: the hinted reference is the hand-joined one, call for call, and
    compares to the same verdict -- where a renamed callee left both layout
    devices without a counterpart."""
    control, control_seen = _capture(
        monkeypatch, _request(tmp_path, HAND_JOINED, runset=MINIMAL_ALIGN_DECK)
    )
    report, seen = _capture(
        monkeypatch, _request(tmp_path, CALLS, hints=HINT, runset=MINIMAL_ALIGN_DECK)
    )

    assert seen["text"] == control_seen["text"] == HAND_JOINED
    assert seen["text"].count("X1 RAIL body w={ 1u + 2u }") == 1
    _assert_everything_paired(report)
    assert report["counts"]["devices"] == {"layout": 2, "reference": 2, "matched": 2}
    _assert_verdict_is_the_controls(report, control)
    # The scope is the subcircuit as the reference spells it.
    assert report["reference_conversion"]["net_ties"] == [{**ROW, "scope": "body"}]
    assert report["hints"] == HINT
