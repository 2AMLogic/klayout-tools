"""Substrate-continuity pass: which ties a body names (issue #9068).

``provenance.substrate_bodies[].ties`` used to name a tie only when its
``net`` was also a ``nets[]`` entry, so a passing tie on a labelled but
undeclared net left every body it graded at ``[]`` -- the listing of a tie
that reaches nothing. These pin the fix: a body names every live tie whose
own net reaches it, while an undeclared tie net never becomes a supply and
never changes a finding. Split out of ``tests/test_erc_substrate.py`` to
respect the per-file size ratchet; shared fixtures live in
:mod:`helpers.erc_substrate_fixtures`.
"""

from __future__ import annotations

import copy

import klayout.db as kdb
import pytest

from helpers.erc_substrate_fixtures import (
    DBU,
    _box,
    _ptie,
    _rail,
    _run,
    _shorts,
    _spec,
    _two_rails,
    _um,
)

_BLANKET_WELL_ID = "0,8000,20000,12000"


def _blanket_well(well_rail, outside_rail=None):
    """One blanket n-well holding ``well_rail``, its tap inside the well;
    ``outside_rail`` is a labelled rail below it whose tap sits outside."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    _box(top, layout, (10, 0), 0, 8, 20, 12)
    _rail(layout, top, 10, well_rail)
    if outside_rail is not None:
        _rail(layout, top, 0, outside_rail)
    return layout, top


def _well_tie():
    return _ptie("n1", "VDD", well_layer="10/0", well_complement_of=None)


def _three_ties():
    return [_ptie("p1", "VSS"), _ptie("p2", "VSS2"), _ptie("p3", "MID")]


def _ties_by_id(report):
    return {b["id"]: b["ties"] for b in report["provenance"]["substrate_bodies"]}


@pytest.mark.parametrize(
    "nets", [("VDD", "VSS"), ("VSS",)], ids=["declared", "undeclared"]
)
def test_passing_well_tie_is_named_whether_or_not_nets_declares_its_net(tmp_path, nets):
    """Issue #9068: a drawn-well tie whose net reaches the well is named in
    the well body's ``ties`` whether or not ``nets[]`` declares that net. On
    a labelled but undeclared net it used to leave the well at ``[]`` -- the
    listing a well no tie reaches also gets."""
    layout, _ = _blanket_well("VDD", outside_rail="VSS")
    ties = [_well_tie(), _ptie("p1", "VSS")]
    report = _run(tmp_path, layout, _spec(ties, nets=nets))
    assert _ties_by_id(report) == {_BLANKET_WELL_ID: ["n1"], "vsubs": ["p1"]}
    assert report["erc_status"] == "clean"


def test_failing_well_tie_on_undeclared_net_keeps_empty_ties_and_its_finding(
    tmp_path,
):
    """The same tie with no well reaching its net (``VDD`` is labelled on a
    rail outside the well): the well keeps ``ties: []`` and ``erc.missing_tie``
    still names the tie, so a failing tie is still told apart by its finding."""
    layout, _ = _blanket_well("VSS2", outside_rail="VDD")
    report = _run(tmp_path, layout, _spec([_well_tie()], nets=("VSS2",)))
    assert report["provenance"]["substrate_bodies"] == [
        {"kind": "well", "id": _BLANKET_WELL_ID, "ties": []}
    ]
    assert [(f["rule"], f["net"], f["layer"]) for f in report["erc_findings"]] == [
        ("erc.missing_tie", "VDD", "n1")
    ]
    assert report["erc_status"] == "violations"


def test_passing_substrate_tie_on_undeclared_net_is_named_in_vsubs(tmp_path):
    """The ``substrate`` form reads the same way: ``vsubs`` names a complement
    tie whose net is labelled but absent from ``nets[]``."""
    layout, _ = _two_rails()
    ties = [_ptie("p1", "VSS"), _ptie("p2", "VSS2")]
    report = _run(tmp_path, layout, _spec(ties, nets=("VSS",)))
    assert report["provenance"]["substrate_bodies"] == [
        {"kind": "substrate", "id": "vsubs", "ties": ["p1", "p2"]}
    ]
    assert report["erc_status"] == "clean"


def test_isolation_assertion_echo_names_the_body_of_an_undeclared_tie_net(
    tmp_path,
):
    """``isolation_assertions[].bodies`` is read off the same ``ties`` list:
    an assertion on an undeclared tie net reports the body it isolated
    instead of an empty effect."""
    spec = _spec(
        [_ptie("p1", "VSS"), _ptie("p2", "VSS2", isolation_boxes=[[-1, 4, 21, 7]])],
        nets=("VSS",),
    )
    report = _run(tmp_path, _two_rails()[0], spec, deck="sky130")
    (echo,) = report["provenance"]["isolation_assertions"]
    assert echo == {
        "tie": "p2",
        "boxes": 1,
        "bodies": ["isolation_box[-1000,4000,21000,7000]"],
    }


def test_undeclared_tie_net_tapping_the_shorted_body_changes_no_finding(tmp_path):
    """A third tie on a labelled but undeclared net that taps the ``vsubs``
    the declared pair is shorted through is named on the body in provenance
    and changes nothing else: every finding is the two-tie run's byte for
    byte (``body.ties`` still names the declared pair's ties only), there is
    no ``substrate_declared_joins`` entry, and ``erc_coverage`` gains only the
    primary step's own ``erc.missing_tie`` id for the new tie."""
    layout, top = _two_rails()
    _rail(layout, top, 10, "MID")
    two = _run(tmp_path, layout, _spec(_three_ties()[:2]), stem="two")
    three = _run(tmp_path, layout, _spec(_three_ties()), stem="three")
    assert _ties_by_id(three) == {"vsubs": ["p1", "p2", "p3"]}
    assert three["erc_findings"] == two["erc_findings"]
    (short_three,) = _shorts(three)
    assert short_three["body"]["ties"] == ["p1", "p2"]
    assert [join["net"] for join in short_three["body"]["joins"]] == ["VSS", "VSS2"]
    assert "substrate_declared_joins" not in three["provenance"]
    coverage = copy.deepcopy(three["erc_coverage"])
    for key in ("checked", "checked_by_well_assertion"):
        coverage[key].remove('erc.missing_tie:["p3"]')
    assert coverage == two["erc_coverage"]


@pytest.mark.parametrize("same_net_as", [False, True], ids=["plain", "same_net_as"])
def test_undeclared_tie_net_sharing_a_supply_cluster_never_becomes_a_supply(
    tmp_path, same_net_as
):
    """``MID`` is a second label on the ``VSS`` rail, so the third tie's net
    shares a tie-graph cluster with a declared supply. The tie is named on
    ``vsubs`` but its net never becomes a supply: the declared pair is
    shorted, or joined, exactly as without the third tie, and the short's
    ``body.ties`` still names the declared pair's ties only."""
    layout, top = _two_rails()
    top.shapes(layout.layer(3, 5)).insert(kdb.Text("MID", kdb.Trans(_um(5), _um(0.5))))
    spec = _spec(_three_ties())
    if same_net_as:
        spec["nets"] = [
            {"name": "VSS", "kind": "supply"},
            {"name": "VSS2", "kind": "supply", "same_net_as": "VSS"},
        ]
    report = _run(tmp_path, layout, spec)
    assert _ties_by_id(report) == {"vsubs": ["p1", "p2", "p3"]}
    if same_net_as:
        assert _shorts(report) == []
        assert report["provenance"]["substrate_declared_joins"] == [
            {"net": "VSS", "other_net": "VSS2", "via": "substrate"}
        ]
    else:
        (short,) = _shorts(report)
        assert (short["net"], short["other_net"], short["via"]) == (
            "VSS",
            "VSS2",
            "substrate",
        )
        assert short["body"]["ties"] == ["p1", "p2"]
        assert "substrate_declared_joins" not in report["provenance"]


def test_degenerate_tie_on_an_undeclared_net_is_still_not_named(tmp_path):
    """A degenerate tie contributes no body and no name, whatever its net."""
    layout, _ = _two_rails()
    ties = [
        _ptie("p1", "VSS"),
        _ptie("p2", "VSS2", tap_requires=[], tap_is_dedicated=False),
    ]
    report = _run(tmp_path, layout, _spec(ties, nets=("VSS",)))
    assert report["provenance"]["substrate_bodies"] == [
        {"kind": "substrate", "id": "vsubs", "ties": ["p1"]}
    ]
