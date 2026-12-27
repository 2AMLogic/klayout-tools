"""Tests for the sky130 Magic edge-direction disclosures on poly and met1 to
met5 (issue #10417), the follow-up to the `diff`/`tap`/`li1` cases in
`tests/test_drc_offgrid.py`.

That file sits at the 500-line size limit, so these cases live here.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.drc import run_drc
from test_drc_offgrid import _chamfer, _write


def _slope_two_to_one():
    """A 4x3um plate whose upper-right corner is cut on a 2:1 slope. Its
    narrowest interior angle is 90 degrees, so it passes a 45- or 90-degree
    corner bound, while the sloped edge is off the 45-degree directions Magic
    permits on metal."""
    return kdb.Polygon(
        [
            kdb.Point(0, 0),
            kdb.Point(4000, 0),
            kdb.Point(4000, 2000),
            kdb.Point(2000, 3000),
            kdb.Point(0, 3000),
        ]
    )


@pytest.mark.parametrize(
    ("stem", "layer", "polygon", "magic_rule", "magic_statement"),
    [
        ("poly", (66, 20), _chamfer, "x.2", "angles allpoly,polyfill 90"),
        ("met1", (68, 20), _slope_two_to_one, "x.3a", "angles allm1,m1fill 45"),
        ("met2", (69, 20), _slope_two_to_one, "x.3a", "angles allm2 45"),
        ("met3", (70, 20), _slope_two_to_one, "x.3a", "angles allm3 45"),
        ("met4", (71, 20), _slope_two_to_one, "x.3a", "angles allm4 45"),
        ("met5", (72, 20), _slope_two_to_one, "x.3a", "angles allm5 45"),
    ],
    ids=["poly", "met1", "met2", "met3", "met4", "met5"],
)
def test_sky130_poly_and_metal_angle_rules_disclose_unchecked_direction(
    tmp_path, stem, layer, polygon, magic_rule, magic_statement
):
    report = run_drc(_write(tmp_path / "edge.gds", {layer: [polygon()]}), "sky130")
    rule_id = f"{stem}.angle.1"
    assert report["status"] == "clean"
    assert rule_id in report["coverage"]["rules_checked"]
    (note,) = report["coverage"]["approximated_rules"]
    assert note["rule"] == rule_id
    assert note["class"] == "edge_orientation"
    for term in (
        magic_rule,
        stem,
        f"{layer[0]}/{layer[1]}",
        "corner bound",
        f"Magic sky130A.tech {magic_rule}",
        f"`{magic_statement}`",
    ):
        assert term in note["description"]
