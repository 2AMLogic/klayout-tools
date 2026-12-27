"""Marker-scoped diffusion and tap corner angles on sky130 (issue #10366)."""

import klayout.db as kdb
import pytest

from klayout_tools.drc import (
    INAPPLICABLE_REASON_EMPTY_CHECKED_REGION as _EMPTY_REGION,
)
from klayout_tools.drc import run_drc
from test_drc_offgrid import _write

_AREAID_EN, _UHVI = (81, 57), (74, 22)
# Two 45-degree corners: legal at a 45-degree limit, two findings at 90.
_WEDGE = kdb.Polygon([kdb.Point(0, 0), kdb.Point(2000, 0), kdb.Point(2000, 2000)])
# One 30-degree corner (under both limits) and one 60-degree corner.
_SLIVER = kdb.Polygon([kdb.Point(0, 0), kdb.Point(2000, 0), kdb.Point(2000, 1155)])
_MARKER = kdb.Box(-1000, -1000, 4000, 4000)


def _angle_counts(tmp_path, shapes) -> tuple[dict, dict]:
    report = run_drc(_write(tmp_path / "corner.gds", shapes), "sky130")
    counts = {k: v for k, v in report["rule_counts"].items() if ".angle." in k}
    return counts, report["coverage"]


@pytest.mark.parametrize(("stem", "layer"), [("diff", (65, 20)), ("tap", (65, 44))])
def test_diff_tap_corner_under_90_degrees_is_flagged_outside_the_marker(
    tmp_path, stem, layer
):
    """The reported gap: a 45-degree diff/tap corner with neither marker drawn
    passed the 45-degree floor the deck applied everywhere. `x.2` is 90
    degrees there, so both corners of the wedge are findings, as in
    `sky130A_mr.drc` (`diff_angle`/`tap_angle`: 2 on the same layout)."""
    counts, coverage = _angle_counts(tmp_path, {layer: [_WEDGE]})

    assert counts == {f"{stem}.angle.1": 2}
    assert {"id": f"{stem}.angle.2", "reason": _EMPTY_REGION} in coverage[
        "inapplicable"
    ]


@pytest.mark.parametrize(("stem", "layer"), [("diff", (65, 20)), ("tap", (65, 44))])
def test_diff_tap_keep_the_45_degree_limit_inside_areaid_en_and_uhvi(
    tmp_path, stem, layer
):
    """Inside `areaid_en & uhvi` the limit stays `x.2c`'s 45 degrees: the
    wedge is legal and only a sharper corner is a finding. 90 degrees is not
    applied there -- the outside rule's checked region is empty."""
    marked = {_AREAID_EN: [_MARKER], _UHVI: [_MARKER]}

    counts, coverage = _angle_counts(tmp_path, {layer: [_WEDGE], **marked})
    assert counts == {}
    assert f"{stem}.angle.2" in coverage["rules_checked"]
    assert {"id": f"{stem}.angle.1", "reason": _EMPTY_REGION} in coverage[
        "inapplicable"
    ]

    counts, _ = _angle_counts(tmp_path, {layer: [_SLIVER], **marked})
    assert counts == {f"{stem}.angle.2": 1}


@pytest.mark.parametrize("marker", [_AREAID_EN, _UHVI])
def test_one_marker_alone_does_not_relax_the_diff_tap_limit(tmp_path, marker):
    """The 45-degree scope is the *intersection* of the two markers, so
    either one drawn alone leaves the geometry under the 90-degree limit."""
    counts, _ = _angle_counts(tmp_path, {(65, 44): [_WEDGE], marker: [_MARKER]})

    assert counts == {"tap.angle.1": 2}


def test_corner_angle_limit_does_not_select_a_45_degree_chamfer(tmp_path):
    """Recorded limit of the primitive (#10366): `with_angle` bounds the
    interior corner angle, and an octagon's corners are 135 degrees, so its
    45-degree *edges* are not findings at a 90-degree limit -- here or in the
    PDK runsets. Magic rejects such an edge; that is not modelled."""
    octagon = kdb.Polygon(
        [
            kdb.Point(500, 0),
            kdb.Point(1500, 0),
            kdb.Point(2000, 500),
            kdb.Point(2000, 1500),
            kdb.Point(1500, 2000),
            kdb.Point(500, 2000),
            kdb.Point(0, 1500),
            kdb.Point(0, 500),
        ]
    )

    counts, coverage = _angle_counts(tmp_path, {(65, 44): [octagon]})

    assert counts == {}
    assert "tap.angle.1" in coverage["rules_checked"]
