"""Substrate-continuity pass: which ties a body names (issue #9068).

``provenance.substrate_bodies[].ties`` used to name a tie only when its
``net`` was also a ``nets[]`` entry, so a passing tie on a labelled but
undeclared net left every body it graded at ``[]`` -- the listing of a tie
that reaches nothing. These pin the fix: a body names every live tie whose
own net reaches it, while an undeclared tie net never becomes a supply and
never changes a finding. Split out of ``tests/test_erc_substrate.py`` to
respect the per-file size ratchet; shared fixtures live in
:mod:`helpers.erc_substrate_fixtures`.

Issue #9117 is pinned here too: the *join* evidence of a substrate short
(``body.joins``) names the wrong-rail tap that welded the other supply to
the body -- the one site at fault, which the list used to omit.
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
    primary step's own ``erc.missing_tie`` id for the new tie -- plus, since
    issue #10122, the ``tap_class_coverage`` entries for the well it shares,
    the same evidence under the new tie's own id."""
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
    coverage["tap_class_coverage"] = [
        entry
        for entry in coverage["tap_class_coverage"]
        if entry["id"] != 'erc.missing_tie:["p3"]'
    ]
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


# --- Issue #9117: the wrong-rail tap is named in the short's ``body.joins``


def _asap7_taps(second_tap_net="VDD"):
    """The #9117 fixture on asap7 layers: an n-well over the upper half, two
    M1 straps crossing its edge into the shared substrate, an n-well tap on
    ``VDD`` inside the well and a substrate tap on ``VSS`` below it. A second
    substrate tap sits on the ``second_tap_net`` strap (``None`` drops it):
    on ``VDD`` it is the short, on ``VSS`` a second correct tap. The
    opposite-implant diffusions keep both ties' ``tap_requires`` narrowing."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TAPS")

    def box(layer, x0, y0, x1, y1):
        top.shapes(layout.layer(layer, 0)).insert(kdb.Box(x0, y0, x1, y1))

    def diffusion(x, y, implant, contact=True):
        box(11, x + 20, y, x + 40, y + 20)
        box(implant, x + 10, y - 5, x + 55, y + 25)
        if contact:
            box(88, x + 20, y, x + 40, y + 20)  # contact, touching the strap

    box(1, 0, 100, 300, 200)
    for net, x in (("VSS", 40), ("VDD", 200)):
        box(19, x, 10, x + 20, 190)
        top.shapes(layout.layer(19, 251)).insert(kdb.Text(net, kdb.Trans(x + 10, 180)))
    diffusion(200, 130, 12)  # n-well tap on VDD, inside the well
    diffusion(40, 40, 13)  # substrate tap on VSS: correct
    if second_tap_net == "VDD":
        diffusion(200, 40, 13)  # substrate tap on VDD: the short
    elif second_tap_net == "VSS":
        diffusion(40, 70, 13)
    diffusion(100, 150, 13, contact=False)
    diffusion(100, 60, 12, contact=False)
    return layout, top


def _asap7_spec():
    return {
        "common_native_substrate": True,
        "stackup": [
            {"name": "Gate", "role": "gate", "layer": "7/0"},
            {"name": "M1", "layer": "19/0", "label_layer": "19/251"},
        ],
        "nets": [{"name": n, "kind": "supply"} for n in ("VDD", "VSS")],
        "ties": [
            {
                "name": "nwell",
                "well_layer": "1/0",
                "tap_layer": "11/0",
                "tap_requires": ["12/0", "88/0"],
                "connect_to": "M1",
                "net": "VDD",
            },
            {
                "name": "psub",
                "well_layer": None,
                "well_complement_of": "1/0",
                "tap_layer": "11/0",
                "tap_requires": ["13/0", "88/0"],
                "connect_to": "M1",
                "net": "VSS",
            },
        ],
    }


def test_wrong_rail_substrate_tap_is_named_in_body_joins(tmp_path):
    """Issue #9117: the ``psub`` tap welded ``VDD`` to the substrate is the
    only site at fault, yet ``body.joins`` named only the correct ``VSS``
    site. The wrong-rail site now has its own entry: ``net`` is the net the
    tap actually reached and ``declared_net`` the net its tie declares. The
    matching entry is unchanged and carries no ``declared_net``."""
    layout, _ = _asap7_taps()
    report = _run(tmp_path, layout, _asap7_spec(), deck="asap7")
    (short,) = _shorts(report)
    assert (short["net"], short["other_net"], short["via"]) == (
        "VDD",
        "VSS",
        "substrate",
    )
    assert short["body"]["ties"] == ["psub"]
    assert short["body"]["joins"] == [
        {
            "net": "VDD",
            "tie": "psub",
            "declared_net": "VSS",
            "bbox": {"left": 220, "bottom": 40, "right": 240, "top": 60},
        },
        {
            "net": "VSS",
            "tie": "psub",
            "bbox": {"left": 60, "bottom": 40, "right": 80, "top": 60},
        },
    ]
    assert report["erc_status"] == "violations"


@pytest.mark.parametrize("second_tap_net", ["VSS", None], ids=["on-vss", "removed"])
def test_wrong_rail_fixture_without_the_short_stays_clean(tmp_path, second_tap_net):
    """The same fixture with the second substrate tap on ``VSS`` instead, or
    with it removed: no finding at all, as before the ``joins`` change."""
    layout, _ = _asap7_taps(second_tap_net)
    report = _run(tmp_path, layout, _asap7_spec(), deck="asap7")
    assert report["erc_findings"] == []
    assert report["erc_status"] == "clean"


def test_asserted_region_over_a_drawn_well_adds_no_join_for_its_taps(tmp_path):
    """The #5745 guarantee read off a short's ``body.joins``: ``a1``'s
    asserted ``well_boxes`` reach over ``b1``'s drawn well, so ``a1``'s
    net-agnostic tap region contains ``b1``'s own well tap. The asserted
    substrate does short ``VDD`` and ``VSS`` (``c1``'s tap sits inside it),
    but the finding's ``joins`` name only those two sites -- never the well's
    tap, which taps the well -- and ``VSS2`` is in no short."""
    layout, top = _two_rails()
    _box(top, layout, (10, 0), 0, 4, 12, 8)  # b1's drawn n-well over the VSS2 rail
    _rail(layout, top, -3, "VDD")
    ties = [
        _ptie("a1", "VSS", well_complement_of=None, well_boxes=[[-1, -4, 21, 7]]),
        _ptie("b1", "VSS2", well_layer="10/0", well_complement_of=None),
        _ptie("c1", "VDD"),
    ]
    report = _run(tmp_path, layout, _spec(ties, nets=("VSS", "VSS2", "VDD")))
    (short,) = _shorts(report)
    assert (short["net"], short["other_net"], short["body"]["id"]) == (
        "VDD",
        "VSS",
        "vsubs",
    )
    assert short["body"]["ties"] == ["a1", "c1"]
    assert short["body"]["joins"] == [
        {
            "net": "VDD",
            "tie": "c1",
            "bbox": {"left": 2000, "bottom": -2800, "right": 2600, "top": -2200},
        },
        {
            "net": "VSS",
            "tie": "a1",
            "bbox": {"left": 2000, "bottom": 200, "right": 2600, "top": 800},
            "well_box": 0,
        },
    ]
    assert _ties_by_id(report) == {
        "vsubs": ["a1", "c1"],
        "0,4000,12000,8000": ["b1"],
    }


@pytest.mark.parametrize("cut_first", [False, True])
def test_cut_tie_owns_only_its_connected_site(tmp_path, cut_first):
    layout, top = _two_rails()
    # A second tap on the VSS2 rail. Only this one connects through licon.
    _box(top, layout, (21, 0), 7, 5.2, 7.6, 5.8)
    _box(top, layout, (22, 0), 6.8, 5, 7.8, 6)
    _box(top, layout, (2, 0), 7.1, 5.3, 7.5, 5.7)
    ties = [_ptie("psub", "VSS"), _ptie("cut_tie", "VSS2", through="licon")]
    if cut_first:
        ties.reverse()
    report = _run(tmp_path, layout, _spec(ties))
    (short,) = _shorts(report)
    assert short["body"]["joins"] == [
        {
            "net": "VSS",
            "tie": "psub",
            "bbox": {"left": 2000, "bottom": 200, "right": 2600, "top": 800},
        },
        {
            "net": "VSS2",
            "tie": "cut_tie",
            "bbox": {"left": 7000, "bottom": 5200, "right": 7600, "top": 5800},
        },
        {
            "net": "VSS2",
            "tie": "psub",
            "declared_net": "VSS",
            "bbox": {"left": 2000, "bottom": 5200, "right": 2600, "top": 5800},
        },
    ]


def test_substrate_assertion_preserves_the_wrong_rail_join_inside_a_well(tmp_path):
    layout, top = _two_rails()
    _box(top, layout, (10, 0), 0, -1, 20, 7)  # drawn well over both rails
    well = _ptie("well", "VSS2", well_layer="10/0", well_complement_of=None)
    asserted = _ptie("sub", "VSS", well_complement_of=None, well_boxes=[[-1, 0, 21, 1]])
    (before,) = _shorts(_run(tmp_path, layout, _spec([well])))
    assert before["body"]["kind"] == "well"
    assert before["body"]["joins"][0] == {
        "net": "VSS",
        "tie": "well",
        "declared_net": "VSS2",
        "bbox": {"left": 2000, "bottom": 200, "right": 2600, "top": 800},
    }
    assert _shorts(_run(tmp_path, layout, _spec([well, asserted]))) == [before]


@pytest.mark.parametrize("shares_fault_cluster", [False, True])
def test_undeclared_tie_preserves_a_short_with_a_wrong_rail_join(
    tmp_path, shares_fault_cluster
):
    layout, top = _two_rails()
    if shares_fault_cluster:
        top.shapes(layout.layer(3, 5)).insert(
            kdb.Text("MID", kdb.Trans(_um(5), _um(5.5)))
        )
    else:
        _rail(layout, top, 10, "MID")
    psub = _ptie("psub", "VSS")
    (before,) = _shorts(_run(tmp_path, layout, _spec([psub])))
    assert before["body"]["joins"][1]["declared_net"] == "VSS"
    report = _run(tmp_path, layout, _spec([psub, _ptie("p_mid", "MID")]))
    assert _ties_by_id(report) == {"vsubs": ["p_mid", "psub"]}
    assert report["erc_findings"] == [before]
