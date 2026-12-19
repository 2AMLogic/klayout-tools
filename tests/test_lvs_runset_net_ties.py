"""``hints.short_nets.nets`` on the ``klayout-runset`` engine: the text-level
join of the reference (issue #9731).

The fixture is the issue's own: a leaf subcircuit places a poly-resistor body
terminal on ``body``, a net that is a port of no subcircuit and is declared
nowhere, while the layout draws that terminal on the rail labelled ``RAIL``.
This module pins the join itself as a pure function of the reference text --
the per-scope rename, the refusal of an interface net, the unknown net and the
request shapes the engine takes. The staged copy, the report's echo and its
replay are ``tests/test_lvs_runset_net_ties_report.py``.
"""

from __future__ import annotations

import pytest

from klayout_tools.lvs_base import LvsError
from klayout_tools.lvs_runset_net_ties import (
    _rewrite,
    parse_runset_short_nets,
    refuse_unsupported_fields,
    request_net_ties,
    tie_reference_nets,
)

#: The issue's minimal fixture, a flat xschem-style export.
FIXTURE = """\
.subckt LEAF RAIL A
R1 A body rppd
.ends
.subckt TOP RAIL A
X1 RAIL A LEAF
.ends
"""

TIE = [["RAIL", "body"]]
RENAMED = FIXTURE.replace("R1 A body rppd", "R1 A RAIL rppd")
ROW = {"scope": "LEAF", "from": "body", "to": "RAIL"}

_ENGINE = "klayout-runset"


def _tie(text: str, groups, **selectors):
    return tie_reference_nets(text, groups, "ref.sp", **selectors)


def _card_after_tie(card: str) -> str:
    """``card`` as the join leaves it, inside a subcircuit that declares the
    canonical ``RAIL`` as a port and names ``body`` on another card."""
    scope = f".subckt S RAIL\n{card}\nR9 p body 1k\n.ends\n"
    return _tie(scope, TIE).text.splitlines()[1]


# --------------------------------------------------------------------------- #
# The join: what the runset reads
# --------------------------------------------------------------------------- #


def test_body_terminal_is_rewritten_to_the_rail_port():
    """The pass case: ``body`` sits in ``LEAF``, whose port ``RAIL`` no card
    of ``LEAF`` names. Only the node changes; the headers do not."""
    tied = _tie(FIXTURE, TIE)
    assert tied.text == RENAMED
    assert tied.renames == [ROW]
    assert tied.groups == TIE and tied.groups is not TIE
    assert tied.echo == {"hints": {"short_nets": {"nets": [["RAIL", "body"]]}}}


def test_without_a_hint_the_text_is_the_callers_own_object():
    untied = _tie(FIXTURE, [])
    assert untied.text is FIXTURE
    assert (untied.groups, untied.renames, untied.echo) == ([], [], {})


def test_a_canonical_absent_from_a_scope_becomes_a_local_node():
    """Nothing in ``OTHER`` names ``RAIL``: the rewrite uses the name anyway,
    and that alone is never an error."""
    text = ".subckt OTHER\nR1 a body 1k\n.ends\n" + FIXTURE
    tied = _tie(text, TIE)
    assert tied.text == text.replace("body", "RAIL")
    assert tied.renames == [
        {"scope": "OTHER", "from": "body", "to": "RAIL"},
        ROW,
    ]


def test_three_member_group_rewrites_every_replaced_name():
    text = FIXTURE.replace("R1 A body rppd", "R1 A body rppd\nR2 A bulk rppd")
    tied = _tie(text, [["RAIL", "body", "bulk"]])
    assert tied.text == RENAMED.replace(
        "R1 A RAIL rppd", "R1 A RAIL rppd\nR2 A RAIL rppd"
    )
    assert tied.renames == [
        {"scope": "LEAF", "from": "body", "to": "RAIL"},
        {"scope": "LEAF", "from": "bulk", "to": "RAIL"},
    ]


def test_the_canonical_is_spelled_as_the_request_gives_it():
    """SPICE names are case-insensitive: a replaced name is found in any
    case, a token already naming the canonical is left alone, and both sides
    of a rename row are spelled as the request spells them."""
    text = FIXTURE.replace("R1 A body rppd", "R1 RAIL Body rppd")
    tied = _tie(text, [["rail", "body"]])
    assert tied.text == FIXTURE.replace("R1 A body rppd", "R1 RAIL rail rppd")
    assert tied.renames == [{"scope": "LEAF", "from": "body", "to": "rail"}]
    assert _tie(FIXTURE, [["RAIL", "BODY"]]).renames == [
        {"scope": "LEAF", "from": "BODY", "to": "RAIL"}
    ]


def test_each_scope_with_a_replaced_name_gets_one_row():
    """A name in two scopes is renamed in both, a scope naming no replaced
    member keeps its text, and a card outside every ``.subckt`` is ``null``."""
    text = (
        "V1 body 0 dc 0\n.subckt QUIET\nR9 p q 1k\n.ends\n" + FIXTURE + "R8 body 0 1k\n"
    )
    tied = _tie(text, TIE)
    assert tied.text == (
        "V1 RAIL 0 dc 0\n.subckt QUIET\nR9 p q 1k\n.ends\n" + RENAMED + "R8 RAIL 0 1k\n"
    )
    assert tied.renames == [{"scope": None, "from": "body", "to": "RAIL"}, ROW]


def test_only_node_positions_change():
    """Never an instance name, a model, a parameter, a subcircuit's name or
    header, a directive or a comment."""
    text = """\
* body in a comment
.global body
.subckt body RAIL
.param p=body
.ends
.subckt CELL
Vbody RAIL 0 dc 1 $ body
R1 RAIL x 1k body
X1 RAIL body body
D1 RAIL x body
M1 RAIL g body b nmos W=body L=1
.ends
"""
    assert (
        _tie(text, TIE).text
        == """\
* body in a comment
.global body
.subckt body RAIL
.param p=body
.ends
.subckt CELL
Vbody RAIL 0 dc 1 $ body
R1 RAIL x 1k body
X1 RAIL RAIL body
D1 RAIL x body
M1 RAIL g RAIL b nmos W=body L=1
.ends
"""
    )


@pytest.mark.parametrize(
    ("card", "expected"),
    [
        # An X call: every token between the name and the subcircuit name.
        ("X1 d g s body sub W=1", "X1 d g s RAIL sub W=1"),
        ("X1 d g body W=1", "X1 d g body W=1"),
        # MOS: four nodes, or three, with the model name after them.
        ("M1 d g s body model W=1", "M1 d g s RAIL model W=1"),
        ("M1 d g s body W=1", "M1 d g s body W=1"),
        # A bipolar, a JFET and a MESFET: three or four nodes, the model last.
        ("Q1 c b e body model", "Q1 c b e RAIL model"),
        ("Q1 c b e body", "Q1 c b e body"),
        ("J1 d g body model", "J1 d g RAIL model"),
        ("Z1 d g body model", "Z1 d g RAIL model"),
        # Two-node elements.
        ("D1 a body model", "D1 a RAIL model"),
        ("V1 a body dc 0", "V1 a RAIL dc 0"),
        ("I1 a body dc 1", "I1 a RAIL dc 1"),
        ("R1 a body 1k", "R1 a RAIL 1k"),
        ("C1 a body 1f", "C1 a RAIL 1f"),
        ("L1 a body 1n", "L1 a RAIL 1n"),
        # IHP's native model-last cards carry a third or fourth node, and a
        # positional value may follow the model.
        ("R1 A B body rppd w=1u l=1u m=1", "R1 A B RAIL rppd w=1u l=1u m=1"),
        (
            "Rs1 net1 net2 body rsil 3.1583k w=1 l=1",
            "Rs1 net1 net2 RAIL rsil 3.1583k w=1 l=1",
        ),
        (
            "Rp2 net3 net4 520 $SUB=body $[rppd] m=1 l=1u w=0.5u",
            "Rp2 net3 net4 520 $SUB=RAIL $[rppd] m=1 l=1u w=0.5u",
        ),
        (
            "RR1 net8 net9 3.1583k $SUB=body $rhigh w=0.5 l=0.96 b=0",
            "RR1 net8 net9 3.1583k $SUB=RAIL $rhigh w=0.5 l=0.96 b=0",
        ),
        (
            "Rm1 net1 net2 20k $[res_metal1] l=1u w=5u",
            "Rm1 net1 net2 20k $[res_metal1] l=1u w=5u",
        ),
        ("L1 A B body inductor w=1 l=1", "L1 A B RAIL inductor w=1 l=1"),
        ("C1 a b c body sg13_hv_svaricap", "C1 a b c RAIL sg13_hv_svaricap"),
        (
            "C1 a b 74.620f $[cap_cmim] w=6.99u l=6.99u m=1",
            "C1 a b 74.620f $[cap_cmim] w=6.99u l=6.99u m=1",
        ),
        # A model after a value, and an instance name, are not nodes.
        ("R1 a b 1k body", "R1 a b 1k body"),
        ("Rbody a body 1k", "Rbody a RAIL 1k"),
    ],
)
def test_node_positions_of_each_card_type(card, expected):
    assert _card_after_tie(card) == expected


def test_a_poly_resistor_substrate_riding_a_sub_parameter_is_a_node():
    """IHP's reader takes a poly resistor's substrate from a ``SUB=``
    parameter when the card carries a value (``rewrite_poly_with_sub_param``);
    the value token before the model is not a node."""
    for card in (
        "Rp1 net1 net2 260 $SUB=body $[rppd] m=1 l=0.5u w=0.5u",
        "RR1 net8 net9 3.1583k SUB=body $rhigh w=0.5e-6 l=0.96e-6 b=0",
    ):
        assert _card_after_tie(card) == card.replace("SUB=body", "SUB=RAIL")


@pytest.mark.parametrize(
    ("card", "node", "value"),
    [
        ("C1 a b 74.620f $[cap_cmim] w=6.99u l=6.99u m=1", "a", "74.620f"),
        ("Rm1 net1 net2 20k $[res_metal1] l=1u w=5u", "net1", "20k"),
    ],
)
def test_a_value_before_a_two_terminal_model_is_not_a_node(card, node, value):
    scope = f".subckt S RAIL\n{card}\n.ends\n"
    assert _tie(scope, [["RAIL", node]]).text == scope.replace(f" {node} ", " RAIL ", 1)
    with pytest.raises(LvsError, match=f"'{value}'.*names no node"):
        _tie(scope, [["RAIL", value]])


def test_the_cdl_separators_are_not_terminals():
    """IHP's CDL allows a standalone ``/`` or ``\\`` between pins and model."""
    scope = ".subckt S RAIL\nX1 a b / sub W=1\nR1 A C x \\ rppd w=1 l=1\n.ends\n"
    tied = _tie(scope, [["RAIL", "b", "x"]])
    assert tied.text == scope.replace(
        "X1 a b / sub W=1\nR1 A C x \\ rppd", "X1 a RAIL / sub W=1\nR1 A C RAIL \\ rppd"
    )


def test_a_card_letter_this_does_not_know_is_not_guessed_at():
    """An unfamiliar element keeps its text; a member it is the only place of
    is then reported unknown rather than half-joined."""
    scope = ".subckt S RAIL\nE1 body 0 c d 2\nR9 p body 1k\n.ends\n"
    assert _tie(scope, TIE).text == scope.replace("R9 p body", "R9 p RAIL")
    with pytest.raises(LvsError, match="'body'.*names no node"):
        _tie(".subckt S RAIL\nE1 body 0 c d 2\n.ends\n", TIE)


def test_the_rewrite_is_in_place():
    """Spacing, a continuation's line breaks, an inline comment and the line
    count survive; a node on a continuation line is rewritten there."""
    text = """\
.subckt LEAF RAIL A
* note: body
R1  A   body   rppd ; body
X1  A
+    body
+    LEAF W=1 $ body
.ends
"""
    tied = _tie(text, TIE)
    assert tied.text == text.replace(
        "R1  A   body   rppd", "R1  A   RAIL   rppd"
    ).replace("+    body\n", "+    RAIL\n")
    assert tied.text.count("\n") == text.count("\n")


def test_a_glued_dollar_is_a_name_and_a_lone_one_a_comment():
    """The package's shared inline-comment rule: ``$rppd`` is a model token,
    a ``$`` standing alone opens a comment."""
    scope = ".subckt S RAIL\nR1 a b body $rppd w=1 $ body\n.ends\n"
    assert _tie(scope, TIE).text == scope.replace("a b body", "a b RAIL")


def test_the_rewrite_kernel_is_idempotent():
    """Applying the same join to its own output changes nothing. A whole
    second pass is an error instead: the joined text no longer names the
    replaced member (``test_a_member_naming_no_node_is_refused``)."""
    members, replaced = {"rail": "RAIL", "body": "body"}, {"body": "RAIL"}
    lines, seen, applied, order = _rewrite(FIXTURE, members, replaced, set())
    assert ("\n".join(lines), seen, applied, order) == (
        RENAMED,
        {"body", "rail"},  # the fixture's own RAIL tokens are members too
        {("LEAF", "body")},
        [None, "LEAF", "TOP"],
    )
    again = _rewrite(RENAMED, members, replaced, set())
    assert ("\n".join(again[0]), again[2]) == (RENAMED, set())
    with pytest.raises(LvsError, match="'body'.*names no node"):
        _tie(RENAMED, TIE)


@pytest.mark.parametrize("declared", [".subckt LEAF body\n.ends\n", ".global body\n"])
def test_a_member_only_declared_is_known(declared):
    """A ``.subckt`` port or a ``.global`` is a node of the reference even
    where no card uses it: the canonical is known without a card of its own."""
    text = declared + ".subckt CELL\nR1 a RAIL 1k\n.ends\n"
    assert _tie(text, [["body", "RAIL"]]).renames == [
        {"scope": "CELL", "from": "RAIL", "to": "body"}
    ]


def test_a_scope_defined_twice_is_reported_once():
    text = ".subckt D\nR1 a body 1k\n.ends\n" * 2 + FIXTURE
    assert [row["scope"] for row in _tie(text, TIE).renames] == ["D", "LEAF"]


def test_a_group_with_nothing_to_rewrite_renames_nothing():
    text = ".global x\n.subckt LEAF RAIL\n.ends\n"
    tied = _tie(text, [["RAIL", "x"]])
    assert tied.text is text and tied.renames == [] and tied.groups == [["RAIL", "x"]]


def test_an_included_file_is_not_read():
    text = ".include cells.sp\n" + FIXTURE.replace("R1 A body rppd", "R1 A RAIL rppd")
    with pytest.raises(
        LvsError, match=r"'body'.*names no node.*\.include lines pull in"
    ):
        _tie(text, TIE)


# --------------------------------------------------------------------------- #
# Refusals: never a silent no-op
# --------------------------------------------------------------------------- #


def test_a_replaced_name_that_is_a_port_is_refused():
    """The group written backwards: ``RAIL`` is ``LEAF``'s port, and renaming
    an interface net would leave that port dangling."""
    with pytest.raises(LvsError) as info:
        _tie(FIXTURE, [["body", "RAIL"]])
    message = str(info.value)
    assert "'RAIL'" in message and "['body', 'RAIL']" in message and "'LEAF'" in message
    assert "is a port of subckt" in message and "name the port first" in message


def test_a_port_declared_but_unused_is_still_refused():
    """The first subcircuit in the file declaring the port is the one named."""
    with pytest.raises(LvsError, match="'IDLE'"):
        _tie(".subckt IDLE rail\n.ends\n" + FIXTURE, [["body", "rail"]])


@pytest.mark.parametrize(
    ("group", "unknown"), [(["RAIL", "nope"], "nope"), (["midway", "body"], "midway")]
)
def test_a_member_naming_no_node_is_refused(group, unknown):
    """The replaced name and the canonical alike must be a node somewhere."""
    with pytest.raises(LvsError) as info:
        _tie(FIXTURE, [group])
    assert f"'{unknown}'" in str(info.value) and "names no node" in str(info.value)


@pytest.mark.parametrize("member", ["rppd", "LEAF"])
def test_a_member_named_only_as_something_else_is_unknown(member):
    """A model name or a subcircuit name is not a node."""
    with pytest.raises(LvsError, match=f"'{member}'.*names no node"):
        _tie(FIXTURE, [["RAIL", member]])


def test_the_xschem_wrapper_ports_count_exactly_when_it_is_promoted():
    """Top handling promotes the commented ``**.subckt`` wrapper for some
    selectors and not others; its ports are an interface in the first case,
    down to those on its ``*+`` continuation."""
    text = "**.subckt TB vdd\n*+ gnd\nX1 vdd gnd LEAF\n**.ends\n" + FIXTURE
    for port in ("vdd", "gnd"):
        for selectors in ({}, {"ref_top": "TB"}, {"ref_top": ".TOP"}):
            with pytest.raises(LvsError, match="'TB'"):
                _tie(text, [["body", port]], **selectors)
    tied = _tie(text, [["body", "vdd"]], ref_top="LEAF")
    assert tied.text == text.replace("X1 vdd gnd LEAF", "X1 body gnd LEAF")
    assert tied.renames == [{"scope": None, "from": "vdd", "to": "body"}]


def test_a_net_in_two_groups_is_refused():
    """A second group naming a net would make the join depend on group order."""
    with pytest.raises(LvsError) as info:
        _tie(FIXTURE, [["RAIL", "body"], ["A", "body"]])
    assert "'body' is named by two groups, ['RAIL', 'body'] and ['A', 'body']" in str(
        info.value
    )


@pytest.mark.parametrize(
    "hints",
    [
        [],
        "short_nets",
        {"same_nets": []},
        {"constant_nets": {"a": "b"}},
        {"equivalent_pins": {}},
        {"layout_short_nets": {"nets": [["a", "b"]]}},
        {"short_nets": {"devices": ["R1"]}},
        {"short_nets": {"nets": TIE, "devices": ["R1"]}},
    ],
)
def test_every_other_hint_stays_refused_with_the_engines_message(hints):
    with pytest.raises(
        LvsError, match="only supported for engine 'klayout' -- "
    ) as info:
        parse_runset_short_nets(hints, _ENGINE)
    assert "only hints.short_nets.nets is accepted here" in str(info.value)


@pytest.mark.parametrize(
    "hints",
    [
        {},
        {"short_nets": None},
        {"short_nets": {}},
        {"short_nets": {"nets": "RAIL"}},
        {"short_nets": {"nets": []}},
    ],
)
def test_hints_declaring_no_group_fail_naming_the_field(hints):
    with pytest.raises(LvsError, match='request.hints.short_nets must declare "nets"'):
        parse_runset_short_nets(hints, _ENGINE)


@pytest.mark.parametrize(
    ("group", "message"),
    [
        (["RAIL"], "entries must be a list of two or more reference net names"),
        (["RAIL", "rail"], "entries must name two or more distinct nets"),
        (["RAIL", 7], "entries must be a list of two or more reference net names"),
        (["RAIL", ""], "entries must be a list of two or more reference net names"),
        ("RAIL", "entries must be a list of two or more reference net names"),
    ],
)
def test_a_malformed_group_fails_naming_the_group(group, message):
    with pytest.raises(LvsError, match="hints.short_nets.nets " + message) as info:
        parse_runset_short_nets({"short_nets": {"nets": [group]}}, _ENGINE)
    assert repr(group) in str(info.value)


def test_an_absent_hint_and_a_well_formed_one():
    assert parse_runset_short_nets(None, _ENGINE) == []
    assert refuse_unsupported_fields({"hints": None}, _ENGINE) is None
    assert parse_runset_short_nets({"short_nets": {"nets": TIE}}, _ENGINE) == TIE


def test_parameter_tolerance_stays_refused():
    with pytest.raises(LvsError, match="request.parameter_tolerance is only supported"):
        refuse_unsupported_fields({"parameter_tolerance": 0.1}, _ENGINE)


def test_a_request_document_supplies_the_top_selectors():
    text = "**.subckt TB vdd\n*+ gnd\nX1 vdd gnd LEAF\n**.ends\n" + FIXTURE
    request = {
        "hints": {"short_nets": {"nets": [["body", "vdd"]]}},
        "layout": {"file": "l.gds"},
        "reference": {"netlist": "ref.sp"},
    }
    with pytest.raises(LvsError, match="'TB'"):
        request_net_ties(text, request, "ref.sp")
    request["reference"]["top"] = "LEAF"  # the wrapper is not promoted for it
    assert request_net_ties(text, request, "ref.sp").renames == [
        {"scope": None, "from": "vdd", "to": "body"}
    ]


def test_a_request_document_with_an_unsupported_hint_is_refused():
    with pytest.raises(LvsError, match="only supported for engine 'klayout'"):
        request_net_ties(FIXTURE, {"hints": {"same_nets": []}}, "ref.sp")
