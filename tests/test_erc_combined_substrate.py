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


def _draw(*nwells, right_tap=False, in_well_tap=False):
    """Edit for the routed fixture: more n-well on 10/0, and optionally a
    second VSS tap on the VSS rail. ``right_tap`` puts it at the right end.
    ``in_well_tap`` ends it on ``x = 11``, the right-hand edge of the
    ``(9, 0, 11, ...)`` wells that split the box."""

    def edit(layout, top):
        for nwell in nwells:
            top.shapes(layout.layer(10, 0)).insert(kdb.DBox(*nwell))
        if right_tap:
            top.shapes(layout.layer(11, 0)).insert(kdb.DBox(16, 1.2, 16.6, 1.8))
            top.shapes(layout.layer(12, 0)).insert(kdb.DBox(15.8, 1, 16.8, 2))
        if in_well_tap:
            top.shapes(layout.layer(11, 0)).insert(kdb.DBox(10.4, 1.2, 11, 1.8))
            top.shapes(layout.layer(12, 0)).insert(kdb.DBox(10.2, 1, 11, 2))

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


@pytest.mark.parametrize(
    ("tie", "nwell", "top"),
    [
        (_combined_tie(), (9, 0, 11, 4.5), 4),
        # Alone, the complement runs up to the n-well band at y = 8.
        (_complement_tie(), (9, 0, 11, 8), 8),
    ],
    ids=["boxes-minus-wells", "complement-only"],
)
def test_a_tap_in_the_well_touching_a_piece_does_not_tie_it(tmp_path, tie, nwell, top):
    """Issue #10410: the second VSS tap lies inside the well with one edge on
    the right-hand piece's boundary. It touches that piece and overlaps none
    of it, so only clipping the taps to the graded region tells it from a tap
    drawn in the piece."""
    report = _run_complement(tmp_path, "edge", tie, edit=_draw(nwell, in_well_tap=True))

    (finding,) = _missing_ties(report)
    assert finding["net"] == "VSS"
    assert finding["bbox"] == {
        "left": _um(11),
        "bottom": 0,
        "right": _um(20),
        "top": _um(top),
    }
    assert report["erc_coverage"]["skipped"] == []


@pytest.mark.parametrize(
    ("tie", "top"),
    [(_combined_tie(), 4), (_complement_tie(), 8)],
    ids=["boxes-minus-wells", "complement-only"],
)
@pytest.mark.parametrize(
    ("well_left", "untapped"),
    [(10, []), (9.999, [(10, 20)])],
    ids=["corner-touching", "1-dbu-apart"],
)
def test_pieces_meeting_only_at_a_corner_are_one_piece(
    tmp_path, tie, top, well_left, untapped
):
    """The wells leave ``(0, 0, 10, 2)``, which holds the VSS tap, and a
    piece above ``y = 2`` from ``x = 10`` on, which holds none. Meeting at
    ``(10, 2)`` they merge into one polygon and the one tap clears it."""
    report = _run_complement(
        tmp_path, "corner", tie, edit=_draw((0, 2, 10, 8), (well_left, 0, 20, 2))
    )

    assert [f["bbox"] for f in _missing_ties(report)] == [
        {"left": _um(left), "bottom": _um(2), "right": _um(right), "top": _um(top)}
        for left, right in untapped
    ]
    assert report["erc_coverage"]["skipped"] == []


def test_a_sliver_between_two_wells_needs_its_own_tap(tmp_path):
    """No piece is too small to grade: both outer pieces are tied, and the
    1-dbu strip left between the wells is still reported."""
    report = _run_complement(
        tmp_path,
        "sliver",
        _combined_tie(),
        edit=_draw((9, 0, 10, 4.5), (10.001, 0, 11, 4.5), right_tap=True),
    )

    (finding,) = _missing_ties(report)
    assert finding["bbox"] == {
        "left": _um(10),
        "bottom": 0,
        "right": _um(10.001),
        "top": _um(4),
    }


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
