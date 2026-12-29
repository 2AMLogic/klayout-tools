"""Regression coverage for gf180mcu `mim.space.1` at the join of a MiM bottom
plate and its own lead (issue #10796)."""

import klayout.db as kdb
import pytest

from helpers.gf180mcu_mim_join_fixtures import plate_layout_report
from klayout_tools.drc_plate_spacing import _spans_gap

_PLATE = kdb.Box(-1060, -1060, 11060, 11060)
_FUSE_TOP = kdb.Box(0, 0, 10000, 10000)


def _angled_lead(dx):
    """A lead leaving the plate's right edge 2um up and rising ``dx`` dbu over
    its 9um run beside the plate."""
    return kdb.Polygon(
        [
            kdb.Point(11060, 2000),
            kdb.Point(11060 + dx, 11000),
            kdb.Point(11660 + dx, 11000),
            kdb.Point(11660 + dx, 0),
            kdb.Point(11060, 0),
        ]
    )


@pytest.mark.parametrize(
    ("dx_um", "expected_bbox"),
    [
        pytest.param(0.5, (11060, 2000, 11560, 11060), id="dx-0.5"),
        pytest.param(1, (11060, 2000, 12060, 11060), id="dx-1"),
        pytest.param(3, (11060, 2000, 12260, 5795), id="dx-3"),
        pytest.param(9, (11060, 2000, 12260, 3697), id="dx-9"),
    ],
)
@pytest.mark.parametrize("rotation", [0, 30, 45])
def test_run_drc_gf180mcu_mim_space_angled_lead_reported(
    tmp_path, dx_um, expected_bbox, rotation
):
    """Regression for issue #10796: a lead that leaves the plate's right edge
    at an angle stays beside the plate, and the gap it opens there is spacing
    to the bottom plate however close to the edge it leaves from. The lead
    rises ``dx_um`` over its 9um run beside the plate, so the gap opens from
    0 at the join to ``dx_um``; the PDK's own deck reports `MIMTM.1` on each
    of the four layouts. #10759 measured the pair and dropped it for
    touching at the join.

    The pair spans the gap, not only the join: from the plate's right edge
    across to the lead's angled edge, up to where the wedge is 1.2um wide or
    the lead ends. The same layout turned by 30 and 45 degrees is still
    reported: a corner snapped to the database grid changes the wedge by a
    fraction of a degree, not into a right angle.
    """
    report = plate_layout_report(
        tmp_path / f"mim_space_angled_lead_{dx_um}_{rotation}.gds",
        [_PLATE, _angled_lead(round(dx_um * 1000))],
        fusetop=_FUSE_TOP,
        rotation=rotation,
    )

    assert "mim.space.1" not in report["coverage"]["rules_skipped"]
    violations = [v for v in report["violations"] if v["rule"] == "mim.space.1"]
    assert violations
    assert {v["check"] for v in violations} == {"separation"}
    assert {v["layer"] for v in violations} == {"Metal4"}
    if rotation == 0:
        (violation,) = violations
        bbox = violation["bbox"]
        assert (
            bbox["left"],
            bbox["bottom"],
            bbox["right"],
            bbox["top"],
        ) == expected_bbox


def _pair(first, second):
    return kdb.EdgePair(kdb.Edge(*first), kdb.Edge(*second))


@pytest.mark.parametrize(
    ("edge_pair", "expected"),
    [
        pytest.param(
            _pair(((11860, -1954), (11860, 7400)), ((11060, 8294), (11060, -1060))),
            True,
            id="lane-across-a-gap",
        ),
        pytest.param(
            _pair(((11060, 2000), (12260, 3200)), ((11060, 3697), (11060, 2000))),
            True,
            id="lead-at-45-degrees",
        ),
        pytest.param(
            _pair(((11060, 2000), (11560, 11000)), ((11060, 11060), (11060, 2000))),
            True,
            id="lead-at-3-degrees",
        ),
        pytest.param(
            _pair(((6560, 3000), (7560, 4000)), ((6560, 1000), (6560, 5000))),
            True,
            id="plate-edge-running-past-the-join",
        ),
        pytest.param(
            _pair(((6560, 3150), (7760, 3150)), ((6560, 4350), (6560, 3150))),
            False,
            id="lead-at-a-right-angle",
        ),
        pytest.param(
            _pair(((6560, 3150), (7760, 3160)), ((6560, 4350), (6560, 3150))),
            False,
            id="right-angle-half-a-degree-off",
        ),
        pytest.param(
            _pair(((6560, 6560), (7760, 6560)), ((5360, 6560), (6560, 6560))),
            False,
            id="lead-continuing-the-plate-edge-straight-on",
        ),
        pytest.param(
            _pair(((5360, 6560), (7760, 6560)), ((4160, 6560), (6560, 6560))),
            False,
            id="plate-edge-past-the-virtual-plate-corner",
        ),
        pytest.param(
            _pair(((5360, 6561), (7760, 6560)), ((4160, 6560), (6560, 6560))),
            False,
            id="plate-edge-kinked-where-the-lead-continues-it",
        ),
        pytest.param(
            _pair(((6338, 6485), (6327, 6785)), ((6327, 6785), (6379, 5286))),
            False,
            id="sliver-of-a-snapped-corner",
        ),
        pytest.param(
            _pair(((6560, 6560), (7760, 6560)), ((6560, 6560), (6560, 6560))),
            False,
            id="zero-length-edge-at-the-join",
        ),
        pytest.param(_pair(((0, 0), (0, 0)), ((0, 0), (0, 0))), False, id="two-points"),
        pytest.param(
            _pair(((0, 0), (1000, 1000)), ((0, 1000), (1000, 0))),
            False,
            id="edges-crossing",
        ),
    ],
)
def test_spans_gap_keeps_only_a_wedge(edge_pair, expected):
    """The pairs of one plate-bearing polygon with its own virtual plate are
    kept by the shape of their join. A wedge beside the plate is a gap, at
    any angle under a right angle and wherever the plate edge runs past the
    join. A right angle is not a gap, and neither is a right angle that
    snapping moved half a degree, a lead that continues a plate edge
    straight on, the sliver of a snapped corner, or an edge with no length
    (issue #10796)."""
    assert _spans_gap(edge_pair) is expected
