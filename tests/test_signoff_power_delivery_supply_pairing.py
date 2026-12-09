"""T1 item 11's LVS supply-pairing test through a declared
``nets[].same_net_as`` supply alias (issue #9563).

`docs/cli/erc.md` documents ``nets[].same_net_as`` as *the* way to declare a
deliberate tie between a sub-block's supply port name and the assembly's
name for the same node (issue #2463). Item 11's branch without a
`place-and-route` citation used to require every ``"kind": "supply"`` name
to appear in the cited LVS report's ``net_correspondence`` under its own
name, so the documented alias form graded ``lvs_supply_unproven`` wherever
the plainer spec that declares less graded ``met``.

The ERC half reads the same tie group back (issue #9576): an undrawn tie
anywhere in a declared supply's group is ``supply_not_continuous``, so the
pairing never crosses a link the layout does not draw.

Covers ``signoff_power_delivery_supply_pairing.py``, where that test lives
with its tie resolution. Its own file rather than ``test_signoff.py``: that
file sits at its per-file size ratchet entry (``scripts/README.md``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.erc_ties import _declared_same_net_pairs, _same_net_group_ids
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_power_delivery import _erc_supply_spec
from klayout_tools.signoff_power_delivery_supply_pairing import (
    _closed_over_tie_groups,
    _lvs_reference_carries_supplies,
    _same_net_groups,
)
from test_signoff import (
    ERC_CLEAN_ENVELOPE,
    ERC_SUPPLY_SPEC,
    LVS_MATCH_POWER_UNCHECKED_ENVELOPE,
    _erc_evidence,
    _item_11,
    _manifest,
    _power_delivery_evidence,
)

#: The shape the issue was reported on: a `subckt-call` SPICE reference,
#: pins promoted and anchored, so each supply's row is the pin row written
#: with the pin name alone -- the assembly's alias for the same node is in
#: no row at all.
PIN_ROW_REPORT = {
    **LVS_MATCH_POWER_UNCHECKED_ENVELOPE,
    "net_correspondence": [
        {"layout": "vdda", "reference": "VDDA", "pin": True},
        {"layout": "vssa", "reference": "VSSA", "pin": True},
    ],
}

#: `supply_nets` for a spec declaring the pin names and their aliases.
SUPPLIES = ["vdda", "vssa", "VDD", "GND"]


def _report(*layout_names: str) -> dict:
    """A passing SPICE-reference report pairing exactly ``layout_names``."""
    return {
        **LVS_MATCH_POWER_UNCHECKED_ENVELOPE,
        "net_correspondence": [
            {"layout": name, "reference": name.upper(), "pin": True}
            for name in layout_names
        ],
    }


# --------------------------------------------------------------------------- #
# `_lvs_reference_carries_supplies`: the pairing test with and without ties
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "same_net_as, carries",
    [
        (None, False),
        ({}, False),
        ({"VDD": "vdda"}, False),
        ({"VDD": "vdda", "GND": "vssa"}, True),
        ({"GND": "vssa", "VDD": "vddx"}, False),
    ],
    ids=[
        "no-ties-argument",
        "no-ties-declared",
        "one-alias-still-unproven",
        "the-documented-alias-form",
        "unpaired-target",
    ],
)
def test_a_supply_alias_is_proven_through_its_paired_target(same_net_as, carries):
    """``VDD ~ vdda`` is proven by the row that pairs ``vdda``; an alias
    whose target is in no row is not proven at all."""
    assert (
        _lvs_reference_carries_supplies(PIN_ROW_REPORT, SUPPLIES, same_net_as)
        is carries
    )


@pytest.mark.parametrize(
    "same_net_as",
    [
        {"B": "A", "C": "B"},
        {"C": "B", "B": "A"},
        {"B": "A", "C": "A"},
        {"A": "B", "C": "B"},
        {"A": "B", "B": "C"},
    ],
    ids=[
        "chain-in-declaration-order",
        "chain-reversed",
        "two-aliases-of-one-target",
        "tie-written-on-the-paired-side",
        "chain-through-the-paired-middle",
    ],
)
def test_a_tie_group_is_closed_transitively_in_either_direction(same_net_as):
    """Only ``A`` pairs; ``B`` and ``C`` are declared supplies. Any name
    reachable through the chain proves the whole group, whichever entry the
    relation was written on."""
    report = _report("A")

    assert _lvs_reference_carries_supplies(report, ["B", "C"], same_net_as) is True


def test_an_alias_whose_whole_tie_group_is_unpaired_is_unproven():
    """``VDD ~ X ~ Y`` and none of the three in a row: the declaration
    states an intent, not a pairing."""
    report = _report("vdda", "vssa")
    ties = {"VDD": "X", "Y": "X"}

    assert (
        _lvs_reference_carries_supplies(report, ["vdda", "vssa", "VDD"], ties) is False
    )
    # The pin names pair on their own; the unproven alias is the only gap.
    assert _lvs_reference_carries_supplies(report, ["vdda", "vssa"], ties) is True


def test_an_alias_tied_to_a_non_supply_name_is_proven_when_that_name_pairs():
    """The relation is about the pairing, not the ``kind``: ``X`` need not
    be declared ``"supply"`` for the name it is tied to to prove ``VDD``."""
    report = _report("X")

    assert _lvs_reference_carries_supplies(report, ["VDD"], {"VDD": "X"}) is True


def test_a_tie_proves_nothing_outside_its_own_group():
    """``vdda`` pairs and ``VDD ~ vdda``; ``GND ~ vssa`` names an unpaired
    node. The paired group must not carry the unpaired one with it."""
    report = _report("vdda")
    ties = {"VDD": "vdda", "GND": "vssa"}

    assert _lvs_reference_carries_supplies(report, ["VDD"], ties) is True
    assert _lvs_reference_carries_supplies(report, ["VDD", "GND"], ties) is False


def test_the_tie_resolution_keeps_the_case_insensitive_name_match():
    """`klt lvs` upper-cases what it reads; the tie group is matched to the
    rows the same way the declared name itself always was."""
    report = _report("VDDA")

    assert _lvs_reference_carries_supplies(report, ["VDD"], {"VDD": "vdda"}) is True


def test_a_disabled_power_connectivity_option_refuses_regardless_of_ties():
    """The option gate comes first: a tie cannot stand in for the check the
    caller turned off."""
    report = {**PIN_ROW_REPORT, "options": {"power_connectivity": False}}

    assert (
        _lvs_reference_carries_supplies(
            report, SUPPLIES, {"VDD": "vdda", "GND": "vssa"}
        )
        is False
    )


# --------------------------------------------------------------------------- #
# The closure `klt erc` grades through, and the one item 11 reads
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "ties",
    [
        {"B": "A"},
        {"B": "A", "C": "B"},
        {"C": "B", "B": "A"},
        {"B": "A", "C": "A"},
        {"A": "B", "B": "A"},
        {"D": "C", "B": "A"},
        {"E": "A", "F": "E", "G": "F", "H": "G"},
        {"B": "A", "D": "A", "C": "B", "E": "C"},
    ],
    ids=[
        "pair",
        "chain",
        "chain-reversed",
        "star",
        "written-on-both-entries",
        "two-groups",
        "long-chain",
        "tree",
    ],
)
def test_the_closure_agrees_with_klt_erc_s_own_tie_closure(ties):
    """`klt signoff` keeps its own reading of ``nets[].same_net_as``: verb
    modules do not share private helpers across groups
    (`scripts/check_import_boundaries.py`), so the closure is a second
    implementation -- pinned here to `klt erc`'s own
    (``erc_ties._same_net_group_ids``) so the two cannot drift apart.

    ERC closes over the validated declarations, so every name a tie names is
    one of them (``erc_spec._validate_same_net_refs``); the spec is written
    that way here too."""
    names = list(dict.fromkeys([*ties, *ties.values()]))
    nets_decl = [
        {"name": name, "kind": "supply", "same_net_as": ties.get(name)}
        for name in names
    ]
    erc_group = _same_net_group_ids(nets_decl, _declared_same_net_pairs(nets_decl))
    groups = _same_net_groups(ties)

    for name in ties:
        assert groups[name] == {
            other
            for other, group_id in erc_group.items()
            if group_id == erc_group[name]
        }


@pytest.mark.parametrize(
    "ties, closed",
    [
        ({}, {"VDD"}),
        ({"A": "B"}, {"VDD"}),
        ({"VDD": "x"}, {"VDD", "X"}),
        ({"x": "VDD", "y": "x"}, {"VDD", "X", "Y"}),
    ],
    ids=["no-ties", "another-group", "one-hop", "chain-toward-the-supply"],
)
def test_names_close_over_the_tie_group_that_reaches_them(ties, closed):
    """Both halves widen a name set the same way (issue #9576): every name
    sharing a tie group with one of them, whatever the case it was written
    in; a group none of them is in adds nothing."""
    assert _closed_over_tie_groups({"VDD"}, ties) == closed


def test_a_spec_without_ties_has_no_tie_group():
    assert _same_net_groups({}) == {}


# --------------------------------------------------------------------------- #
# `_erc_supply_spec`: which declarations are carried out of the document
# --------------------------------------------------------------------------- #


def test_the_spec_reader_carries_string_ties_whatever_their_kind(tmp_path):
    """Every ``nets[].same_net_as`` declaration is read, on entries of any
    ``kind``; ``null`` (the undeclared form a generator emits) and a
    non-string are not declarations."""
    spec = {
        **ERC_SUPPLY_SPEC,
        "nets": [
            {"name": "vdda", "kind": "supply"},
            {"name": "VDD", "kind": "supply", "same_net_as": None},
            {"name": "GND", "kind": "supply", "same_net_as": 7},
            {"name": "X", "kind": "signal", "same_net_as": "vdda"},
        ],
    }
    envelope = json.loads(Path(_erc_evidence(tmp_path, spec=spec)).read_text())

    supply_spec, reason = _erc_supply_spec({"envelope": envelope, "spec": {}})

    assert reason is None
    assert supply_spec["same_net_as"] == {"X": "vdda"}
    assert supply_spec["supply_nets"] == ["vdda", "VDD", "GND"]


# --------------------------------------------------------------------------- #
# The item, end to end: the issue's two specs over one LVS report
# --------------------------------------------------------------------------- #

#: The plainer spec: the pin names alone.
PLAIN_NETS = [
    {"name": "vdda", "kind": "supply"},
    {"name": "vssa", "kind": "supply"},
]

#: The alias form `docs/cli/erc.md` documents -- the same two pins, plus the
#: assembly's names for them, each declared one node with its pin.
ALIAS_NETS = [
    *PLAIN_NETS,
    {"name": "VDD", "kind": "supply", "same_net_as": "vdda"},
    {"name": "GND", "kind": "supply", "same_net_as": "vssa"},
]

#: A declared supply reached from a far name through further ties
#: (issue #9576): `VDD ~ A ~ B ~ C`, `VDD` the only `"kind": "supply"`.
CHAIN_TIES = {"VDD": "A", "A": "B", "B": "C"}


def _grade_item_11(tmp_path, nets, *, lvs_envelope=PIN_ROW_REPORT, erc=None):
    erc = erc or {}
    return _item_11(
        build_tier_report(
            _manifest(
                kind="analog",
                evidence={
                    "11": _power_delivery_evidence(
                        tmp_path,
                        kind="analog",
                        erc_spec={**ERC_SUPPLY_SPEC, "nets": nets},
                        erc_envelope={**ERC_CLEAN_ENVELOPE, **erc},
                        lvs_envelope=lvs_envelope,
                        prefix=f"pd{len(nets)}",
                    )
                },
            )
        )
    )


def test_item_11_grades_the_documented_alias_spec_like_the_plainer_one(tmp_path):
    """One layout, one LVS report, two specs differing only in ``nets[]``:
    both ``met``. Before #9563 the alias spec was ``unmet`` with
    ``lvs_supply_unproven`` -- the spec that asks `klt erc` to grade the tie
    could not cite the result."""
    plain = _grade_item_11(tmp_path, PLAIN_NETS)
    alias = _grade_item_11(tmp_path, ALIAS_NETS)

    assert plain["status"] == "met"
    assert alias["status"] == "met", alias
    assert alias["reason"] is None
    assert alias["citation"]["power_delivery"]["supply_nets"] == [
        "vdda",
        "vssa",
        "VDD",
        "GND",
    ]


def test_item_11_alias_spec_is_unproven_while_no_name_of_a_tie_group_pairs(
    tmp_path,
):
    """The alias rule widens the pairing test by a declared tie, no further:
    a report pairing none of the declared names still fails it."""
    item = _grade_item_11(tmp_path, ALIAS_NETS, lvs_envelope=_report("A"))

    assert item["status"] == "unmet"
    assert item["reason"] == "lvs_supply_unproven"


def _undrawn_tie(net: str, other_net: str) -> dict:
    """An `erc.expected_short_missing` finding: the spec declared
    ``net ~ other_net`` one net and the layout does not draw the tie."""
    return {
        "rule": "erc.expected_short_missing",
        "description": (
            f"declared nets {net!r} and {other_net!r} are declared one net "
            '("same_net_as") but the tie is not drawn: they resolve to '
            "separate electrical nets"
        ),
        "net": net,
        "other_net": other_net,
        "gate_id": None,
        "layer": None,
        "bbox": None,
        "islands": None,
    }


def _violations(*findings: dict) -> dict:
    """ERC-envelope overrides for a run reporting exactly ``findings``."""
    return {
        "status": "violations",
        "erc_findings": list(findings),
        "erc_finding_count": len(findings),
    }


def _tied_nets(supply: str, ties: dict[str, str]) -> list[dict]:
    """A spec's ``nets[]``: ``supply``, the only declared supply, and every
    name a tie mentions as a ``"signal"``, each entry carrying the
    ``same_net_as`` declaration written on it."""
    entries = {supply: {"name": supply, "kind": "supply"}}
    for name, other in ties.items():
        entries.setdefault(name, {"name": name, "kind": "signal"})
        entries[name]["same_net_as"] = other
        entries.setdefault(other, {"name": other, "kind": "signal"})
    return list(entries.values())


def test_item_11_undrawn_tie_blocks_before_the_alias_can_prove_anything(tmp_path):
    """The alias rule rests on the ERC half: a declared tie the layout does
    not draw is `erc.expected_short_missing`, and that is
    `supply_not_continuous` even though the pin name it names is paired."""
    item = _grade_item_11(
        tmp_path, ALIAS_NETS, erc=_violations(_undrawn_tie("VDD", "vdda"))
    )

    assert item["status"] == "unmet"
    assert item["reason"] == "supply_not_continuous"


# --------------------------------------------------------------------------- #
# The ERC half grades an undrawn tie for the same tie group (issue #9576)
# --------------------------------------------------------------------------- #


def test_item_11_undrawn_signal_to_signal_tie_blocks_the_alias_proof(tmp_path):
    """The reproduction issue #9576 was filed on: `VDD ~ X`, `Y ~ X`, only
    `Y` paired and `X ~ Y` not drawn. The finding names no declared supply,
    so the ERC half did not grade it and the pairing carried `VDD` to
    ``met``; the supply is not delivered to ``Y`` at all."""
    item = _grade_item_11(
        tmp_path,
        _tied_nets("VDD", {"VDD": "X", "Y": "X"}),
        lvs_envelope=_report("Y"),
        erc=_violations(_undrawn_tie("Y", "X")),
    )

    assert item["status"] == "unmet"
    assert item["reason"] == "supply_not_continuous"


@pytest.mark.parametrize(
    "undrawn",
    [("VDD", "A"), ("A", "B"), ("B", "C")],
    ids=["link-naming-the-supply", "signal-to-signal-link", "link-at-the-paired-name"],
)
@pytest.mark.parametrize(
    "ties",
    [CHAIN_TIES, {"A": "VDD", "B": "A", "C": "B"}],
    ids=["written-away-from-the-supply", "written-toward-the-supply"],
)
def test_item_11_blocks_a_supply_chain_wherever_the_undrawn_link_sits(
    tmp_path, undrawn, ties
):
    """`VDD ~ A ~ B ~ C` with only `C` paired: the link not drawn may name
    the supply, sit between two signal names, or touch the paired name, and
    the ties may be written in either direction."""
    item = _grade_item_11(
        tmp_path,
        _tied_nets("VDD", ties),
        lvs_envelope=_report("C"),
        erc=_violations(_undrawn_tie(*undrawn)),
    )

    assert item["status"] == "unmet"
    assert item["reason"] == "supply_not_continuous"


def test_an_undrawn_tie_in_a_group_no_supply_reaches_is_not_graded(tmp_path):
    """Issue #2463's filter keeps its purpose: the rule also names two
    *signal* nets, and a tie group holding no declared supply is not power
    delivery -- here beside a supply's own, fully drawn group."""
    nets = [
        *_tied_nets("VDD", {"VDD": "X"}),
        {"name": "A", "kind": "signal", "same_net_as": "B"},
        {"name": "B", "kind": "signal"},
    ]
    item = _grade_item_11(
        tmp_path,
        nets,
        lvs_envelope=_report("X"),
        erc=_violations(_undrawn_tie("A", "B")),
    )

    assert item["status"] == "met"
    assert item["reason"] is None


def test_a_drawn_chain_still_proves_its_supply_through_one_paired_name(tmp_path):
    """Issue #9563's rule is unchanged: every tie drawn, so no
    `erc.expected_short_missing`, and the row pairing `C` alone proves
    `VDD` through `VDD ~ A ~ B ~ C`."""
    item = _grade_item_11(
        tmp_path, _tied_nets("VDD", CHAIN_TIES), lvs_envelope=_report("C")
    )

    assert item["status"] == "met"
    assert item["reason"] is None
