"""`erc_coverage.well_assertion_coverage` beside a drawn well (issue #9344).

A ``well_boxes`` assertion reports how much of the stream's drawn
``tap_layer`` lies outside the asserted substrate boxes. A block that
declares a drawn n-well tie beside its substrate assertion draws the
well-side taps and diffusion on that same ``tap_layer``, and none of it can
ever be covered by the substrate boxes -- so the entry measures the tap
geometry **outside every sibling tie's drawn well**, the part the assertion
could ever be expected to cover. Without a sibling drawn-well declaration
the denominator is still the whole ``tap_layer``.

The fixture is the issue's own mixed stream and the numbers below are its
reproduction: 1 um^2 of n-well tap and 2 um^2 of PMOS diffusion inside the
well, 1 um^2 of substrate tap and 2 um^2 of NMOS diffusion outside it.
"""

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from test_erc import DBU, _tie_skips, _um, _write_spec

_NWELL_ID = 'erc.missing_tie:["nwell_tap"]'
_SUBSTRATE_ID = 'erc.missing_tie:["substrate_tap"]'

_NWELL_TIE = {
    "name": "nwell_tap",
    "well_layer": "21/0",
    "tap_layer": "22/0",
    "tap_requires": ["32/0"],
    "connect_to": "Metal1",
    "net": "VDD",
}

#: The asserted native substrate: everything below the n-well, across the
#: whole 10 um width of the stream.
_FULL_SUBSTRATE_BOXES = [(0.0, 0.0, 10.0, 5.0)]


def _substrate_tie(boxes):
    return {
        "name": "substrate_tap",
        "well_layer": None,
        "well_boxes": [list(box) for box in boxes],
        "tap_layer": "22/0",
        "tap_requires": ["31/0"],
        "connect_to": "Metal1",
        "net": "VSS",
    }


def _mixed_well_layout(*, nwell=(1.0, 5.0, 9.0, 9.0), straddling_diffusion=False):
    """A 10 x 10 um ``TOP``: an n-well holding a VDD tap and PMOS diffusion,
    and a VSS tap and NMOS diffusion outside it, all diffusion on ``Comp``
    (22/0). The 99/0 frame only sets the top-cell extent.

    ``straddling_diffusion`` adds 1 um^2 of bare ``Comp`` across the well's
    right edge (x = 9): half inside the well, half outside and above the
    substrate boxes. It carries no implant, so it is a tap site of neither
    tie and moves no verdict.
    """
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    nwell_layer = layout.layer(21, 0)
    comp = layout.layer(22, 0)
    pplus = layout.layer(31, 0)
    nplus = layout.layer(32, 0)
    contact = layout.layer(33, 0)
    met1 = layout.layer(34, 0)
    label = layout.layer(34, 10)
    frame = layout.layer(99, 0)

    top.shapes(frame).insert(kdb.Box.new(_um(0), _um(0), _um(10), _um(10)))
    top.shapes(nwell_layer).insert(kdb.Box.new(*(_um(value) for value in nwell)))

    # Inside the well: a tap on VDD, then PMOS diffusion.
    for layer in (comp, nplus):
        top.shapes(layer).insert(kdb.Box.new(_um(2), _um(6), _um(3), _um(7)))
    top.shapes(contact).insert(kdb.Box.new(_um(2.3), _um(6.3), _um(2.7), _um(6.7)))
    top.shapes(met1).insert(kdb.Box.new(_um(1.5), _um(6.25), _um(4), _um(6.75)))
    top.shapes(label).insert(kdb.Text("VDD", kdb.Trans(_um(2), _um(6.5))))
    for layer in (comp, pplus):
        top.shapes(layer).insert(kdb.Box.new(_um(5), _um(6), _um(7), _um(7)))

    # Outside it: a tap on VSS, then NMOS diffusion in the substrate.
    for layer in (comp, pplus):
        top.shapes(layer).insert(kdb.Box.new(_um(2), _um(1), _um(3), _um(2)))
    top.shapes(contact).insert(kdb.Box.new(_um(2.3), _um(1.3), _um(2.7), _um(1.7)))
    top.shapes(met1).insert(kdb.Box.new(_um(1.5), _um(1.25), _um(4), _um(1.75)))
    top.shapes(label).insert(kdb.Text("VSS", kdb.Trans(_um(2), _um(1.5))))
    for layer in (comp, nplus):
        top.shapes(layer).insert(kdb.Box.new(_um(6), _um(1), _um(8), _um(2)))

    if straddling_diffusion:
        top.shapes(comp).insert(kdb.Box.new(_um(8.5), _um(6), _um(9.5), _um(7)))
    return layout


def _spec(ties):
    return {
        "stackup": [
            {"name": "poly2", "layer": "30/0", "role": "gate", "active_layer": "22/0"},
            {"name": "Metal1", "layer": "34/0", "label_layer": "34/10"},
        ],
        "vias": [{"name": "Contact", "layer": "33/0", "between": ["poly2", "Metal1"]}],
        "nets": [
            {"name": "VDD", "kind": "supply"},
            {"name": "VSS", "kind": "supply"},
        ],
        "ties": ties,
    }


def _run_mixed(tmp_path, capsys, stem, ties, **layout):
    """`klt erc mixed.gds spec.json --top TOP --format json` on the fixture."""
    gds = tmp_path / f"{stem}.gds"
    _mixed_well_layout(**layout).write(str(gds))
    spec = tmp_path / f"{stem}.erc.json"
    _write_spec(spec, _spec(ties))
    main(["erc", str(gds), str(spec), "--top", "TOP", "--format", "json"])
    return json.loads(capsys.readouterr().out)


def _assertion(report):
    """The substrate tie's one coverage entry."""
    (entry,) = report["erc_coverage"]["well_assertion_coverage"]
    return entry


def _expected_entry(drawn, uncovered, fraction, extent_uncovered):
    return {
        "id": _SUBSTRATE_ID,
        "tap_layer": "22/0",
        "drawn_tap_area_um2": drawn,
        "uncovered_tap_area_um2": uncovered,
        "uncovered_tap_fraction": fraction,
        "extent_uncovered_fraction": extent_uncovered,
    }


def _assert_clean_with_both_ties_checked(report):
    assert report["erc_status"] == "clean"
    coverage = report["erc_coverage"]
    assert {_NWELL_ID, _SUBSTRATE_ID} <= set(coverage["checked"])
    assert coverage["skipped"] == []


@pytest.mark.parametrize(
    "reverse", [False, True], ids=["drawn_first", "asserted_first"]
)
def test_a_sibling_drawn_well_is_not_uncovered_substrate(tmp_path, capsys, reverse):
    """The assertion spans every substrate-side um^2 of `Comp`, so nothing is
    uncovered -- where the whole-`tap_layer` reading reported the 3 um^2
    inside the n-well as a permanent offset. The entry is collected from the
    full `ties[]` list, so the declaration order changes nothing."""
    ties = [_NWELL_TIE, _substrate_tie(_FULL_SUBSTRATE_BOXES)]
    report = _run_mixed(
        tmp_path, capsys, f"full_{reverse}", ties[::-1] if reverse else ties
    )

    assert _assertion(report) == _expected_entry(3.0, 0.0, 0.0, 0.5)
    _assert_clean_with_both_ties_checked(report)


def test_substrate_diffusion_outside_the_boxes_counts_as_uncovered(tmp_path, capsys):
    """The box stopping at x = 7 leaves 1 um^2 of the NMOS diffusion outside,
    and it counts although it fails the substrate tap's `tap_requires`
    implant: source/drain area is device-bearing, and the assertion should
    cover it too -- the measure is deliberately not taken after the tap
    narrowing."""
    ties = [_NWELL_TIE, _substrate_tie([(0.0, 0.0, 7.0, 5.0)])]
    report = _run_mixed(tmp_path, capsys, "narrow", ties)

    assert _assertion(report) == _expected_entry(3.0, 1.0, 0.333333, 0.65)
    _assert_clean_with_both_ties_checked(report)


def test_without_a_drawn_well_tie_the_whole_tap_layer_is_measured(tmp_path, capsys):
    """The n-well is still drawn, but no `ties[]` entry declares it: there is
    no sibling, and the entry keeps its original whole-`tap_layer`
    denominator -- the 3 um^2 inside the well reads as uncovered."""
    report = _run_mixed(
        tmp_path, capsys, "alone", [_substrate_tie(_FULL_SUBSTRATE_BOXES)]
    )

    assert _assertion(report) == _expected_entry(6.0, 3.0, 0.5, 0.5)


def test_a_well_under_every_tap_leaves_a_null_fraction(tmp_path, capsys):
    """Zero eligible drawn area -- here a well covering the whole stream --
    gives two zero areas and the same `null` fraction as a stream that draws
    no tap geometry at all.

    The well also covers the stream's only VSS tap, so no substrate tap is
    left for the assertion to claim (issue #9659). The tie is still graded --
    nothing is skipped, and the entry above stands -- and reports the missing
    tap, where it used to pass on diffusion the well itself owns."""
    ties = [_NWELL_TIE, _substrate_tie(_FULL_SUBSTRATE_BOXES)]
    report = _run_mixed(
        tmp_path, capsys, "all_well", ties, nwell=(0.0, 0.0, 10.0, 10.0)
    )

    assert _assertion(report) == _expected_entry(0.0, 0.0, None, 0.5)
    coverage = report["erc_coverage"]
    assert {_NWELL_ID, _SUBSTRATE_ID} <= set(coverage["checked"])
    assert coverage["skipped"] == []
    assert [(f["rule"], f["layer"]) for f in report["erc_findings"]] == [
        ("erc.missing_tie", "substrate_tap")
    ]


def test_a_polygon_crossing_the_well_edge_is_clipped_not_dropped(tmp_path, capsys):
    """A `tap_layer` polygon half under the well contributes only its
    substrate-side half to the denominator; being above the boxes, that
    half is uncovered."""
    ties = [_NWELL_TIE, _substrate_tie(_FULL_SUBSTRATE_BOXES)]
    report = _run_mixed(tmp_path, capsys, "straddle", ties, straddling_diffusion=True)

    assert _assertion(report) == _expected_entry(3.5, 0.5, 0.142857, 0.5)
    _assert_clean_with_both_ties_checked(report)


def test_an_ungraded_siblings_drawn_well_still_bounds_the_measurement(tmp_path, capsys):
    """A sibling tie the run skips is still a sibling: this n-well tie
    declares no `tap_requires`, so it is `degenerate_tap_declaration` --
    and its drawn well is still the boundary, whatever the tie's grading."""
    ungraded = {**_NWELL_TIE}
    del ungraded["tap_requires"]
    ties = [ungraded, _substrate_tie(_FULL_SUBSTRATE_BOXES)]
    report = _run_mixed(tmp_path, capsys, "ungraded", ties)

    assert _assertion(report) == _expected_entry(3.0, 0.0, 0.0, 0.5)
    assert _tie_skips(report) == {_NWELL_ID: "degenerate_tap_declaration"}
    assert _SUBSTRATE_ID in report["erc_coverage"]["checked"]


def test_a_sibling_layer_without_geometry_contributes_nothing(tmp_path, capsys):
    """A sibling naming a well layer the stream does not draw adds an empty
    region to the union: the drawn n-well still bounds the measurement."""
    ties = [
        _NWELL_TIE,
        {**_NWELL_TIE, "name": "deep_tub_tie", "well_layer": "98/0", "net": "VSS"},
        _substrate_tie(_FULL_SUBSTRATE_BOXES),
    ]
    report = _run_mixed(tmp_path, capsys, "empty_sibling", ties)

    assert _assertion(report) == _expected_entry(3.0, 0.0, 0.0, 0.5)
    assert _tie_skips(report) == {
        'erc.missing_tie:["deep_tub_tie"]': "empty_well_region"
    }


def test_a_degenerate_assertion_is_still_not_reported_beside_a_drawn_well(
    tmp_path, capsys
):
    """The existing degeneracy filter is unchanged by the sibling context: a
    die-sized assertion is skipped and emits no coverage entry."""
    whole_extent = [(-5.0, -5.0, 15.0, 15.0)]
    report = _run_mixed(
        tmp_path, capsys, "degenerate", [_NWELL_TIE, _substrate_tie(whole_extent)]
    )

    assert report["erc_coverage"]["well_assertion_coverage"] == []
    assert _tie_skips(report) == {_SUBSTRATE_ID: "degenerate_well_assertion"}
