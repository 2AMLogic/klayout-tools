"""``ties[].well_boxes`` beside ``well_complement_of`` (issue #10379): the
substrate region is the asserted boxes minus the named drawn layers.

The boxes partition the substrate (each piece needs its own tap) and the
subtraction is read from the stream, so a well that grows inside a box moves
the graded boundary without a spec edit.
"""

import klayout.db as kdb
import pytest

from test_erc import (
    _COMPLEMENT_ID,
    _SUBSTRATE_BAND,
    _WHOLE_EXTENT,
    _complement_tie,
    _run_complement,
    _substrate_tie,
    _tie_skips,
    _um,
)


def _combined_tie(box=_SUBSTRATE_BAND, complement="10/0"):
    return _complement_tie(complement, well_boxes=[list(box)])


def _missing_ties(report):
    return [f for f in report["erc_findings"] if f["rule"] == "erc.missing_tie"]


def _draw(nwell=None, *, right_tap=False):
    """Edit for the routed fixture: more n-well on 10/0, and optionally a
    second VSS tap at the right end of the VSS rail."""

    def edit(layout, top):
        if nwell is not None:
            top.shapes(layout.layer(10, 0)).insert(kdb.DBox(*nwell))
        if right_tap:
            top.shapes(layout.layer(11, 0)).insert(kdb.DBox(16, 1.2, 16.6, 1.8))
            top.shapes(layout.layer(12, 0)).insert(kdb.DBox(15.8, 1, 16.8, 2))

    return edit


@pytest.mark.parametrize("complement", ["10/0", ["10/0", "98/0"]])
def test_a_well_grown_over_the_tap_is_reported_with_the_same_spec(tmp_path, complement):
    tie = _combined_tie(complement=complement)
    grow = _draw((1, 0.5, 3, 9))

    before = _run_complement(tmp_path, "before", tie)
    after = _run_complement(tmp_path, "after", tie, edit=grow)

    assert _missing_ties(before) == []
    assert before["erc_coverage"]["skipped"] == []
    assert _COMPLEMENT_ID in before["erc_coverage"]["checked"]
    assert before["erc_coverage"]["checked_by_well_assertion"] == [_COMPLEMENT_ID]
    (finding,) = _missing_ties(after)
    assert finding["net"] == "VSS"
    assert _COMPLEMENT_ID in after["erc_coverage"]["checked"]
    # The control: the boxes alone cannot see the well move.
    boxes_only = _substrate_tie([_SUBSTRATE_BAND])
    assert (
        _missing_ties(_run_complement(tmp_path, "boxes", boxes_only, edit=grow)) == []
    )


@pytest.mark.parametrize(
    ("left_tap", "right_tap", "untapped"),
    [(True, False, [(11, 20)]), (False, True, [(0, 9)]), (True, True, [])],
    ids=["left-only", "right-only", "both"],
)
def test_each_piece_of_a_box_cut_by_a_well_needs_its_own_tap(
    tmp_path, left_tap, right_tap, untapped
):
    report = _run_complement(
        tmp_path,
        "split",
        _combined_tie(),
        vss_tap=left_tap,
        edit=_draw((9, 0, 11, 4.5), right_tap=right_tap),
    )

    assert [f["bbox"] for f in _missing_ties(report)] == [
        {"left": _um(left), "bottom": 0, "right": _um(right), "top": _um(4)}
        for left, right in untapped
    ]
    assert report["erc_coverage"]["skipped"] == []


def test_a_box_consumed_by_the_wells_is_skipped_not_passed(tmp_path):
    report = _run_complement(
        tmp_path, "consumed", _combined_tie(), edit=_draw((0, 0, 20, 4.5))
    )

    assert _tie_skips(report) == {_COMPLEMENT_ID: "degenerate_well_assertion"}
    assert _COMPLEMENT_ID not in report["erc_coverage"]["checked"]
    assert report["erc_coverage"]["well_assertion_coverage"] == []
    assert report["erc_status"] == "clean_partial"


@pytest.mark.parametrize(
    ("box", "complement", "degenerate"),
    [
        # The n-well cuts the claim, as under the complement alone.
        (_WHOLE_EXTENT, "10/0", False),
        # Nothing is cut out, so the boxes are held to their own test.
        (_WHOLE_EXTENT, "98/0", True),
        (_SUBSTRATE_BAND, "98/0", False),
    ],
)
def test_the_whole_die_test_applies_when_nothing_is_subtracted(
    tmp_path, box, complement, degenerate
):
    report = _run_complement(tmp_path, "die", _combined_tie(box, complement))

    skips = {_COMPLEMENT_ID: "degenerate_well_assertion"} if degenerate else {}
    assert _tie_skips(report) == skips
    assert _missing_ties(report) == []


def test_box_staleness_is_measured_over_the_substrate_side_only(tmp_path):
    """Three 11/0 shapes lie outside the n-well (0.68 um2); the right-hand
    NMOS contact (0.16 um2) is outside the box. The n-well's own tap-layer
    shapes are in neither figure."""
    report = _run_complement(tmp_path, "stale", _combined_tie((0, 0, 10, 4)))

    (entry,) = report["erc_coverage"]["well_assertion_coverage"]
    assert entry["id"] == _COMPLEMENT_ID
    assert entry["drawn_tap_area_um2"] == pytest.approx(0.68)
    assert entry["uncovered_tap_area_um2"] == pytest.approx(0.16)
