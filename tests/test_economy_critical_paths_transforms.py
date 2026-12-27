"""``klt economy --critical-paths`` under complex transforms: placements
magnified or rotated off the 90-degree grid must still account for exactly
``tight_bbox_um`` (issue #11305).
"""

import klayout.db as kdb
import pytest

from helpers.economy_critical_paths_fixtures import (
    assert_accounts,
    cell,
    new_layout,
    place,
    write,
)
from klayout_tools.economy import economy_report


def _diamond(layout, name, radius):
    """``name`` drawing a diamond, which does not fill its own bbox."""
    diamond = layout.create_cell(name)
    diamond.shapes(layout.find_layer(1, 0)).insert(
        kdb.Polygon(
            [
                kdb.Point(-radius, 0),
                kdb.Point(0, radius),
                kdb.Point(radius, 0),
                kdb.Point(0, -radius),
            ]
        )
    )
    return diamond


def test_a_45_degree_placement_boxes_the_rotated_shape_not_the_rotated_box(tmp_path):
    # A 20 x 20 um diamond turned 45 degrees is a 14.142 um square about the
    # origin; rotating its bbox instead would give 28.284 um and swallow A,
    # which starts 5 um to the right of the square.
    layout = new_layout()
    top = layout.create_cell("TOP")
    turned = kdb.ICplxTrans(1.0, 45.0, False, 0, 0)
    top.insert(kdb.CellInstArray(_diamond(layout, "D", 10000).cell_index(), turned))
    place(top, cell(layout, "A", [(0, 0, 10000, 5000)]), 12071, 0)
    report = economy_report(write(tmp_path, layout), critical_paths=True)
    block = report["critical_paths"]

    diamond = next(c for c in block["contributors"] if c["name"] == "D[0]")
    assert diamond["bbox_um"] == {
        "left": -7.071,
        "bottom": -7.071,
        "right": 7.071,
        "top": 7.071,
        "width": 14.142,
        "height": 14.142,
    }
    assert block["critical_path_x"]["edges"] == [
        {"from": "D[0]", "to": "A[0]", "gap_um": 5.0}
    ]
    assert_accounts(block, report["tight_bbox_um"])


@pytest.mark.parametrize(
    "trans",
    [
        kdb.ICplxTrans(1.5, 0.0, False, 0, 0),
        kdb.ICplxTrans(0.7, 30.0, True, 123, 457),
    ],
    ids=["magnified", "rotated-mirrored-magnified"],
)
def test_a_complex_placement_has_exactly_the_tight_bbox(tmp_path, trans):
    layout = new_layout()
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(_diamond(layout, "D", 10000).cell_index(), trans))
    report = economy_report(write(tmp_path, layout), critical_paths=True)
    block = report["critical_paths"]

    assert block["contributors"][0]["bbox_um"] == report["tight_bbox_um"]
    assert_accounts(block, report["tight_bbox_um"])


def test_magnification_below_a_child_is_rounded_once_like_tight_bbox(tmp_path):
    # MID holds a 1001 dbu LEAF at half size and sits at x = -1000: flattened,
    # the right edge is -499.5 -> -500 dbu. Rounding in MID first (500.5 ->
    # 501) and then moving would give -499.
    layout = new_layout()
    top = layout.create_cell("TOP")
    mid = layout.create_cell("MID")
    leaf = cell(layout, "LEAF", [(0, 0, 1001, 1001)])
    half = kdb.ICplxTrans(0.5, 0.0, False, 0, 0)
    mid.insert(kdb.CellInstArray(leaf.cell_index(), half))
    place(top, mid, -1000, 0)
    report = economy_report(write(tmp_path, layout), critical_paths=True)

    assert report["tight_bbox_um"]["right"] == -0.5
    contributor = report["critical_paths"]["contributors"][0]
    assert contributor["bbox_um"] == report["tight_bbox_um"]


def test_a_member_magnified_to_nothing_is_left_out_and_keeps_its_ordinal(tmp_path):
    # At a tenth of its size S's 4 dbu box has no area, as in tight_bbox_um.
    # It still takes ordinal 0, so the full-size member is S[1].
    layout = new_layout()
    top = layout.create_cell("TOP")
    speck = cell(layout, "S", [(0, 0, 4, 4)])
    tenth = kdb.ICplxTrans(0.1, 0.0, False, 0, 0)
    top.insert(kdb.CellInstArray(speck.cell_index(), tenth))
    place(top, speck, 20000, 0)
    report = economy_report(write(tmp_path, layout), critical_paths=True)
    block = report["critical_paths"]

    assert [c["name"] for c in block["contributors"]] == ["S[1]"]
    assert_accounts(block, report["tight_bbox_um"])


def test_a_child_with_no_shapes_is_not_a_contributor(tmp_path):
    layout = new_layout()
    top = layout.create_cell("TOP")
    place(top, cell(layout, "A", [(0, 0, 10000, 5000)]), 0, 0)
    place(top, layout.create_cell("HOLLOW"), 20000, 0)
    report = economy_report(write(tmp_path, layout), critical_paths=True)
    block = report["critical_paths"]

    assert [c["name"] for c in block["contributors"]] == ["A[0]"]
    assert_accounts(block, report["tight_bbox_um"])
