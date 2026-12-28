"""T1 item 11's ERC half grades a per-name supply finding on any name of a
declared supply's ``nets[].same_net_as`` tie group (issue #9582).

The LVS half proves a declared supply through any paired name of its tie
group, whatever the ``kind`` of the other names (#9563), and #9576 made the
ERC half grade an undrawn tie for that same group. ``erc.unconnected_net``
and ``erc.unlabelled_conductor`` were still graded against the declared
supply names alone, so a spec declaring the supply's other name
``"kind": "signal"`` -- asking `klt erc` nothing supply-specific about it --
graded ``met`` over the very finding the ``"kind": "supply"`` spec graded
``supply_not_continuous``.

Its own file rather than ``test_signoff_power_delivery_supply_pairing.py``,
which sits just under the per-file size limit (``scripts/README.md``); the
item-11 grading helpers it builds on are imported from there.
"""

from __future__ import annotations

import pytest

from test_signoff_power_delivery_supply_pairing import (
    CHAIN_TIES,
    _grade_item_11,
    _report,
    _tied_nets,
    _violations,
)

#: ``VDD ~ A ~ B ~ C``, `VDD` the only declared supply (#9576's chain).
ONLY_C_PAIRED = _report("C")


def _unconnected(net: str) -> dict:
    """An `erc.unconnected_net` finding: the named entry resolved to two
    labelled islands where its own ``nets[]`` entry says to expect one."""
    return {
        "rule": "erc.unconnected_net",
        "description": (
            f"declared net {net!r} resolves to 2 disconnected electrical "
            "islands (expected exactly one)"
        ),
        "net": net,
        "other_net": None,
        "gate_id": None,
        "layer": None,
        "bbox": {"left": 10000, "bottom": 0, "right": 16000, "top": 1000},
        "islands": [
            {
                "bbox": {"left": 10000, "bottom": 0, "right": 12000, "top": 1000},
                "layer": "li1",
                "shape_count": 1,
            },
            {
                "bbox": {"left": 15000, "bottom": 0, "right": 16000, "top": 1000},
                "layer": "li1",
                "shape_count": 1,
            },
        ],
    }


def _unlabelled(net: str) -> dict:
    """An `erc.unlabelled_conductor` finding: conductor on the named entry's
    owned roles that no label reaches (#2524)."""
    return {
        "rule": "erc.unlabelled_conductor",
        "description": (
            f"declared net {net!r} owns role met4, carrying 1 unlabelled "
            "conductor island (812.5 um^2) reachable from no label"
        ),
        "net": net,
        "other_net": None,
        "gate_id": None,
        "layer": "met4",
        "bbox": {"left": 140000, "bottom": 0, "right": 145000, "top": 162500},
        "islands": None,
    }


def _split_alias_nets(alias_kind: str) -> list[dict]:
    """``VDD ~ X``, ``VDD`` the only declared supply: the issue's spec
    declares ``X`` a signal, the control a supply."""
    return [
        {"name": "VDD", "kind": "supply", "same_net_as": "X"},
        {"name": "X", "kind": alias_kind},
    ]


def _with_roles(nets: list[dict], name: str) -> list[dict]:
    """``nets`` with ``name`` owning ``met4`` -- the declaration that lets
    `klt erc` measure an unlabelled remainder for it at all (#2510)."""
    return [
        {**entry, "roles": ["met4"]} if entry["name"] == name else entry
        for entry in nets
    ]


@pytest.mark.parametrize(
    "alias_kind",
    ["signal", "supply"],
    ids=["the-issue-signal-kind-alias", "supply-kind-control"],
)
def test_item_11_grades_a_split_alias_whatever_its_kind(tmp_path, alias_kind):
    """The reproduction issue #9582 was filed on: `VDD ~ X`, `VDD` the only
    declared supply, `X` resolving to two labelled islands with `VDD` riding
    one of them. The tie is drawn, so `klt erc` reports no
    `erc.expected_short_missing`, and the row pairing `X` alone proves `VDD`
    (#9563); `X`'s own `erc.unconnected_net` was not graded, because `X` is
    no declared supply -- so the spec that asks `klt erc` *less* about the
    alias graded ``met`` where the ``"kind": "supply"`` control graded
    ``supply_not_continuous``. One finding, one report: one verdict."""
    item = _grade_item_11(
        tmp_path,
        _split_alias_nets(alias_kind),
        lvs_envelope=_report("X"),
        erc={
            **_violations(_unconnected("X")),
            "nets": [
                {"name": "VDD", "matched_islands": 1, "expected_islands": 1},
                {"name": "X", "matched_islands": 2, "expected_islands": 1},
            ],
        },
    )

    assert item["status"] == "unmet"
    assert item["reason"] == "supply_not_continuous"


@pytest.mark.parametrize(
    "split",
    ["A", "B", "C"],
    ids=["the-supplys-own-alias", "middle-of-the-chain", "the-paired-name"],
)
def test_item_11_grades_a_split_supply_chain_wherever_the_split_name_sits(
    tmp_path, split
):
    """`VDD ~ A ~ B ~ C` with only `C` paired: every name but `VDD` is a
    signal, and a split at any of them leaves the supply delivered to only
    part of what the spec says it is one net with."""
    item = _grade_item_11(
        tmp_path,
        _tied_nets("VDD", CHAIN_TIES),
        lvs_envelope=ONLY_C_PAIRED,
        erc=_violations(_unconnected(split)),
    )

    assert item["status"] == "unmet"
    assert item["reason"] == "supply_not_continuous"


@pytest.mark.parametrize(
    "ties, paired",
    [({"VDD": "X"}, "X"), (CHAIN_TIES, "C")],
    ids=["the-supplys-own-alias", "the-far-end-of-a-supply-chain"],
)
def test_item_11_grades_unlabelled_conductor_on_a_tie_group_name(
    tmp_path, ties, paired
):
    """The severed-rail rule (issue #2524) reads the widened filter too:
    conductor on a signal-kind name's owned roles that no label reaches is
    ``supply_not_continuous``, whether the name is the supply's own alias or
    one reached through further ties."""
    item = _grade_item_11(
        tmp_path,
        _with_roles(_tied_nets("VDD", ties), paired),
        lvs_envelope=_report(paired),
        erc=_violations(_unlabelled(paired)),
    )

    assert item["status"] == "unmet"
    assert item["reason"] == "supply_not_continuous"


@pytest.mark.parametrize(
    "finding",
    [_unconnected("A"), _unlabelled("A")],
    ids=["erc.unconnected_net", "erc.unlabelled_conductor"],
)
def test_a_finding_in_a_group_no_supply_reaches_is_not_graded(tmp_path, finding):
    """Issues #2463/#2524's declared-name filter keeps its purpose: a split or
    severed *signal* net is a real defect, but a tie group holding no
    declared supply is not power delivery, and must not block this item --
    here beside a supply's own, fully delivered group."""
    nets = [
        *_tied_nets("VDD", {"VDD": "X"}),
        {"name": "A", "kind": "signal", "same_net_as": "B", "roles": ["met4"]},
        {"name": "B", "kind": "signal"},
    ]
    item = _grade_item_11(
        tmp_path, nets, lvs_envelope=_report("X"), erc=_violations(finding)
    )

    assert item["status"] == "met"
    assert item["reason"] is None


def test_an_alias_declaring_its_own_island_count_is_not_newly_blocked(tmp_path):
    """The widening is gated by the finding, never by the tie itself: `klt
    erc` reports `erc.unconnected_net` only when a name resolves to a count
    other than its own declared ``nets[].islands`` (issue #2400), so an alias
    that legitimately declares its two islands produces no finding, and item
    11 states no opinion of its own over the cited run's clean answer."""
    nets = [
        {"name": "VDD", "kind": "supply", "same_net_as": "X"},
        {"name": "X", "kind": "signal", "islands": 2},
    ]
    item = _grade_item_11(
        tmp_path,
        nets,
        lvs_envelope=_report("X"),
        erc={"nets": [{"name": "X", "matched_islands": 2, "expected_islands": 2}]},
    )

    assert item["status"] == "met"
    assert item["reason"] is None
