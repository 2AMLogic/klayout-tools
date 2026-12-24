"""What the ``klt economy`` ``footprint_utilization`` block measures (issue
#10496): the merged bounding boxes of the selected placements -- every array
member and nesting level composed into top-cell coordinates -- clipped to a
boundary declared independently of the top bbox.

The flags, errors and output contract live in
``tests/test_economy_footprint_utilization_cli.py``; the fixtures are shared
from ``helpers/economy_footprint_utilization_fixtures.py``.
"""

import json

import klayout.db as kdb
import pytest

from helpers.economy_footprint_utilization_fixtures import (
    BOUNDARY,
    MEMBER_NAMES,
    SQUARE,
    block,
    rotated_array_layout,
    single_leaf_layout,
    two_wrapper_layout,
)
from klayout_tools.economy import EconomyError, economy_report
from klayout_tools.economy_footprint_utilization import FootprintRequest
from klayout_tools.economy_leaves import collect_placements

# --- the issue's examples ----------------------------------------------------


def test_single_leaf_is_a_quarter_of_the_boundary(tmp_path):
    gds = single_leaf_layout(tmp_path / "probe.gds")
    assert block(gds, ["LEAF[0]"]) == {
        "boundary_um": SQUARE,
        "boundary_area_um2": 400.0,
        "selectors": ["LEAF[0]"],
        "placement_count": 1,
        "union_area_um2": 100.0,
        "inside_area_um2": 100.0,
        "outside_area_um2": 0.0,
        "utilization": 0.25,
        "placements": [
            {
                "name": "LEAF[0]",
                "cell": "LEAF",
                "bbox_um": {
                    "left": 4.0,
                    "bottom": 5.0,
                    "right": 14.0,
                    "top": 15.0,
                    "width": 10.0,
                    "height": 10.0,
                },
                "bbox_area_um2": 100.0,
                "inside_um2": 100.0,
                "outside_um2": 0.0,
            }
        ],
    }


def test_rotated_wrapper_array_last_two_members(tmp_path):
    gds = rotated_array_layout(tmp_path / "nested.gds")
    result = block(gds, MEMBER_NAMES[1:])
    assert [p["name"] for p in result["placements"]] == MEMBER_NAMES[1:]
    assert [
        (p["bbox_um"]["left"], p["bbox_um"]["right"]) for p in result["placements"]
    ] == [
        (8.0, 18.0),
        (13.0, 23.0),
    ]
    assert all(
        (p["bbox_um"]["bottom"], p["bbox_um"]["top"]) == (5.0, 15.0)
        for p in result["placements"]
    )
    assert (
        result["union_area_um2"],
        result["inside_area_um2"],
        result["outside_area_um2"],
    ) == (150.0, 120.0, 30.0)
    assert result["utilization"] == 0.30
    assert [(p["inside_um2"], p["outside_um2"]) for p in result["placements"]] == [
        (100.0, 0.0),
        (70.0, 30.0),
    ]


# --- placement naming and selection ------------------------------------------


def test_every_placement_is_named_by_hierarchical_path(tmp_path):
    gds = rotated_array_layout(tmp_path / "nested.gds", count=2)
    layout = kdb.Layout()
    layout.read(gds)
    placements = collect_placements(kdb, layout.top_cell())
    assert [name for name, _, _ in placements] == [
        "WRAP[0]",
        *MEMBER_NAMES,
        "WRAP[1]",
        *(name.replace("WRAP[0]", "WRAP[1]", 1) for name in MEMBER_NAMES),
    ]
    assert [(cell, name) for name, cell, _ in placements][:2] == [
        ("WRAP", "WRAP[0]"),
        ("LEAF", "WRAP[0]/LEAF[0]"),
    ]
    boxes = {name: box for name, _, box in placements}
    assert (boxes["WRAP[0]/LEAF[0]"].left, boxes["WRAP[0]/LEAF[0]"].right) == (
        3000,
        13000,
    )
    assert (boxes["WRAP[1]/LEAF[2]"].left, boxes["WRAP[1]/LEAF[2]"].right) == (
        43000,
        53000,
    )
    first = block(gds, ["WRAP[1]/LEAF[0]"])["placements"][0]
    assert (first["cell"], first["bbox_um"]["left"]) == ("LEAF", 33.0)


def test_mirrored_wrapper_composes_member_transforms(tmp_path):
    """``M45`` swaps x and y: the array pitch (local y) runs along top x
    while the member's 10 um width (local x) becomes its top height."""
    gds = rotated_array_layout(
        tmp_path / "mirrored.gds", rot=kdb.Trans.M45, disp=(23000, 0)
    )
    result = block(gds, MEMBER_NAMES)
    assert [
        (p["bbox_um"]["left"], p["bbox_um"]["right"]) for p in result["placements"]
    ] == [
        (13.0, 23.0),
        (18.0, 28.0),
        (23.0, 33.0),
    ]
    assert all(p["bbox_um"]["top"] == 15.0 for p in result["placements"])


def test_names_match_flattened_attribution_children(tmp_path):
    gds = two_wrapper_layout(tmp_path / "w.gds")
    report = economy_report(gds, attribute=True, flatten_wrappers=True)
    children = {c["name"]: c["bbox_um"] for c in report["attribution"]["children"]}
    result = block(gds, list(children))
    assert {p["name"]: p["bbox_um"] for p in result["placements"]} == children
    assert result["placement_count"] == 3


def test_wrapper_and_its_member_count_overlap_once(tmp_path):
    gds = rotated_array_layout(tmp_path / "nested.gds")
    result = block(gds, ["WRAP[0]/LEAF[2]", "WRAP[0]"])
    assert [p["name"] for p in result["placements"]] == ["WRAP[0]", "WRAP[0]/LEAF[2]"]
    assert result["placements"][0]["bbox_area_um2"] == 200.0
    assert (
        result["union_area_um2"],
        result["inside_area_um2"],
        result["outside_area_um2"],
    ) == (200.0, 170.0, 30.0)


def test_glob_selects_every_match_and_duplicates_count_once(tmp_path):
    gds = rotated_array_layout(tmp_path / "nested.gds")
    result = block(gds, ["WRAP[[]0]/LEAF[[]*", "WRAP[0]/LEAF[2]"])
    assert [p["name"] for p in result["placements"]] == MEMBER_NAMES
    assert result["placement_count"] == 3
    assert result["selectors"] == ["WRAP[[]0]/LEAF[[]*", "WRAP[0]/LEAF[2]"]
    assert result["union_area_um2"] == 200.0

    below = block(gds, ["WRAP[[]0]/*"])["placements"]
    assert [p["name"] for p in below] == MEMBER_NAMES


# --- boundary semantics ------------------------------------------------------


def test_placement_outside_the_boundary_is_visible(tmp_path):
    gds = single_leaf_layout(tmp_path / "probe.gds")
    result = block(gds, ["LEAF[0]"], boundary=(20.0, 20.0, 30.0, 30.0))
    assert (
        result["union_area_um2"],
        result["inside_area_um2"],
        result["outside_area_um2"],
        result["utilization"],
    ) == (100.0, 0.0, 100.0, 0.0)
    assert result["placements"][0]["outside_um2"] == 100.0


def test_boundary_is_independent_of_the_top_bbox(tmp_path):
    gds = single_leaf_layout(tmp_path / "probe.gds")
    result = block(gds, ["LEAF[0]"], boundary=(-10.0, -10.0, 10.0, 10.0))
    assert (result["boundary_um"]["left"], result["boundary_um"]["width"]) == (
        -10.0,
        20.0,
    )
    assert (
        result["inside_area_um2"],
        result["outside_area_um2"],
        result["utilization"],
    ) == (30.0, 70.0, 0.075)


def test_boundary_rounds_to_the_database_grid(tmp_path):
    gds = single_leaf_layout(tmp_path / "probe.gds")
    result = block(gds, ["LEAF[0]"], boundary=(0.0004, 0.0, 20.0006, 20.0))
    assert (result["boundary_um"]["left"], result["boundary_um"]["right"]) == (
        0.0,
        20.001,
    )
    assert result["boundary_area_um2"] == pytest.approx(20.001 * 20.0)


def test_what_if_edits_are_measured(tmp_path):
    gds = single_leaf_layout(tmp_path / "probe.gds")
    moves = tmp_path / "moves.json"
    moves.write_text(
        json.dumps({"moves": [{"instance": "LEAF", "dx_um": -4, "dy_um": -5}]})
    )
    boundary = (0.0, 0.0, 5.0, 20.0)
    assert block(gds, ["LEAF[0]"], boundary)["inside_area_um2"] == 10.0
    assert (
        block(gds, ["LEAF[0]"], boundary, what_if=str(moves))["inside_area_um2"] == 50.0
    )


def test_block_absent_without_a_request(tmp_path):
    gds = single_leaf_layout(tmp_path / "probe.gds")
    assert "footprint_utilization" not in economy_report(gds)


# --- library errors ----------------------------------------------------------


def test_selector_matching_nothing_names_the_placement_list(tmp_path):
    gds = rotated_array_layout(tmp_path / "nested.gds")
    with pytest.raises(
        EconomyError,
        match=(
            r"selector 'LEAF\[9\]' matches no placement under top cell 'TOP' "
            r"\(placement names: WRAP\[0\], WRAP\[0\]/LEAF\[0\]"
        ),
    ):
        block(gds, ["LEAF[9]"])


def test_selector_in_a_top_without_instances(tmp_path):
    gds = single_leaf_layout(tmp_path / "probe.gds")
    with pytest.raises(
        EconomyError,
        match=r"selector 'LEAF\[0\]' matches no placement under top cell 'LEAF' "
        r"\(it has no child instances\)",
    ):
        economy_report(
            gds, top="LEAF", footprint=FootprintRequest(BOUNDARY, ("LEAF[0]",))
        )


@pytest.mark.parametrize(
    "boundary, message",
    [
        ((0.0, 0.0, 0.0, 20.0), "must have right > left and top > bottom"),
        ((0.0, 10.0, 20.0, 0.0), "must have right > left and top > bottom"),
        ((0.0, 0.0, 20.0, float("nan")), "must be finite, got nan"),
        ((0.0, 0.0, float("inf"), 20.0), "must be finite, got inf"),
        (
            (0.0, 0.0, 20.0, 1e308),
            r"\[0\.0, 0\.0, 20\.0, 1e\+308\] is too large to express in the "
            "layout's dbu",
        ),
        (
            (0.0, 0.0, 20.0, 1e12),
            r"\[0\.0, 0\.0, 20\.0, 1000000000000\.0\] is too large to express in "
            "the layout's dbu",
        ),
        (
            (0.0, 0.0, 0.0004, 20.0),
            r"\[0\.0, 0\.0, 0\.0004, 20\.0\] rounds to an empty rectangle at dbu "
            r"0\.001 um",
        ),
    ],
)
def test_unusable_boundary_is_an_error(tmp_path, boundary, message):
    gds = single_leaf_layout(tmp_path / "probe.gds")
    with pytest.raises(EconomyError, match="^--footprint-boundary " + message):
        block(gds, ["LEAF[0]"], boundary=boundary)


def test_request_without_selectors_is_an_error(tmp_path):
    gds = single_leaf_layout(tmp_path / "probe.gds")
    with pytest.raises(EconomyError, match="at least one --footprint-select"):
        economy_report(gds, footprint=FootprintRequest(BOUNDARY, ()))
