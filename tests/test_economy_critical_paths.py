"""``klt economy --critical-paths``: the X/Y attribution of ``tight_bbox_um``
to ordered chains of child footprints, top-level drawn pieces and the gaps
between them, with per-contributor slack (issue #11305).

The fixtures live in ``helpers/economy_critical_paths_fixtures.py``; every
expected chain, gap and slack below is hand-calculated beside the geometry
that produces it.
"""

import json

import klayout.db as kdb

from helpers.economy_critical_paths_fixtures import (
    assert_accounts,
    cell,
    critical_paths,
    new_layout,
    place,
    row_layout,
    run_economy,
    slack,
    write,
)
from klayout_tools.cli import main
from klayout_tools.economy import economy_report

# --- the chain and its slack -----------------------------------------------


def test_known_chain_with_a_positive_slack_child(tmp_path):
    layout = new_layout()
    row_layout(layout, [("A", 0), ("B", 15000), ("C", 30000)])
    gds = write(tmp_path, layout)
    report = economy_report(gds, critical_paths=True)
    block = report["critical_paths"]

    assert block["critical_path_x"] == {
        "span_um": 40.0,
        "covered_um": 30.0,
        "gap_um": 10.0,
        "spans": [
            {"low_um": 0.0, "high_um": 10.0, "span_um": 10.0, "contributors": ["A[0]"]},
            {
                "low_um": 15.0,
                "high_um": 25.0,
                "span_um": 10.0,
                "contributors": ["B[0]"],
            },
            {
                "low_um": 30.0,
                "high_um": 40.0,
                "span_um": 10.0,
                "contributors": ["C[0]"],
            },
        ],
        "edges": [
            {"from": "A[0]", "to": "B[0]", "gap_um": 5.0},
            {"from": "B[0]", "to": "C[0]", "gap_um": 5.0},
        ],
    }
    # B floats between two 5 um gaps; A and C hold the bounds.
    assert slack(block) == {"A[0]": (0.0, 0.0), "B[0]": (5.0, 0.0), "C[0]": (0.0, 0.0)}
    y = block["critical_path_y"]
    assert y["span_um"] == 5.0 and y["gap_um"] == 0.0
    assert isinstance(y["gap_um"], float)
    assert y["edges"] == []
    assert y["spans"] == [
        {
            "low_um": 0.0,
            "high_um": 5.0,
            "span_um": 5.0,
            "contributors": ["A[0]", "B[0]", "C[0]"],
        }
    ]
    assert block["contributors"][1] == {
        "name": "B[0]",
        "kind": "instance",
        "cell": "B",
        "bbox_um": {
            "left": 15.0,
            "bottom": 0.0,
            "right": 25.0,
            "top": 5.0,
            "width": 10.0,
            "height": 5.0,
        },
        "slack_x_um": 5.0,
        "slack_y_um": 0.0,
    }
    assert_accounts(block, report["tight_bbox_um"])


def test_abutting_footprints_are_joined_by_zero_gap_edges(tmp_path):
    layout = new_layout()
    row_layout(layout, [("A", 0), ("B", 10000), ("C", 20000)])
    gds = write(tmp_path, layout)
    block = critical_paths(gds)

    path = block["critical_path_x"]
    assert [(s["low_um"], s["high_um"]) for s in path["spans"]] == [
        (0.0, 10.0),
        (10.0, 20.0),
        (20.0, 30.0),
    ]
    assert path["edges"] == [
        {"from": "A[0]", "to": "B[0]", "gap_um": 0.0},
        {"from": "B[0]", "to": "C[0]", "gap_um": 0.0},
    ]
    assert path == {**path, "span_um": 30.0, "covered_um": 30.0, "gap_um": 0.0}
    assert set(slack(block).values()) == {(0.0, 0.0)}


def test_tied_chains_print_one_representative_and_all_tied_members_have_zero_slack(
    tmp_path,
):
    # X (row 1) and Y (row 2) project to the same [0, 10]; Z follows at 20.
    layout = new_layout()
    top = layout.create_cell("TOP")
    place(top, cell(layout, "X", [(0, 0, 10000, 5000)]), 0, 0)
    place(top, cell(layout, "Y", [(0, 0, 10000, 5000)]), 0, 10000)
    place(top, cell(layout, "Z", [(0, 0, 10000, 5000)]), 20000, 0)
    gds = write(tmp_path, layout)
    block = critical_paths(gds)

    # Tie order: the lowest, then leftmost footprint is the representative.
    assert block["critical_path_x"]["spans"][0]["contributors"] == ["X[0]", "Y[0]"]
    assert block["critical_path_x"]["edges"] == [
        {"from": "X[0]", "to": "Z[0]", "gap_um": 10.0}
    ]
    assert block["critical_path_y"]["spans"] == [
        {
            "low_um": 0.0,
            "high_um": 5.0,
            "span_um": 5.0,
            "contributors": ["X[0]", "Z[0]"],
        },
        {"low_um": 10.0, "high_um": 15.0, "span_um": 5.0, "contributors": ["Y[0]"]},
    ]
    assert block["critical_path_y"]["edges"] == [
        {"from": "X[0]", "to": "Y[0]", "gap_um": 5.0}
    ]
    # Y[0] is on the other tied X chain; it has zero slack although the
    # printed edge names X[0].
    assert slack(block) == {"X[0]": (0.0, 0.0), "Y[0]": (0.0, 0.0), "Z[0]": (0.0, 0.0)}


def test_repeated_and_transformed_placements_get_distinct_stable_ids(tmp_path):
    # A 2 x 2 array of a 10 x 4 um LEAF, rotated 90 and mirrored, 15 x 12 um
    # pitch: members are 4 x 10 um at x in {0, 15}, y in {5, 17}.
    layout = new_layout()
    top = layout.create_cell("TOP")
    leaf = cell(layout, "LEAF", [(0, 0, 10000, 4000)])
    place(top, leaf, 0, 5000, rot=1, mirror=True, pitch=(15000, 0), rows=(2, 12000))
    gds = write(tmp_path, layout)
    report = economy_report(gds, critical_paths=True, attribute=True)
    block = report["critical_paths"]

    # Every member touches a bound or its neighbour in projection.
    assert set(slack(block).values()) == {(0.0, 0.0)}
    boxes = {c["name"]: c["bbox_um"] for c in block["contributors"]}
    assert (boxes["LEAF[0]"]["width"], boxes["LEAF[0]"]["height"]) == (4.0, 10.0)
    assert [(boxes[n]["left"], boxes[n]["bottom"]) for n in sorted(boxes)] == [
        (0.0, 5.0),
        (0.0, 17.0),
        (15.0, 5.0),
        (15.0, 17.0),
    ]
    # The names are the ones --attribute gives the same placements.
    assert sorted(c["name"] for c in report["attribution"]["children"]) == sorted(boxes)
    assert block["critical_path_x"]["edges"] == [
        {"from": "LEAF[0]", "to": "LEAF[2]", "gap_um": 11.0}
    ]
    assert block["critical_path_y"]["edges"] == [
        {"from": "LEAF[0]", "to": "LEAF[1]", "gap_um": 2.0}
    ]
    assert_accounts(block, report["tight_bbox_um"])


def test_disjoint_rows_with_overlapping_projections_count_shared_coverage_once(
    tmp_path,
):
    # Row 1: A at x 0..10 and C at x 20..30; row 2: B at x 5..15. A and B
    # overlap on [5, 10] although no row holds both: the first X span is
    # their 15 um union, not 20 um, and the only gap is the empty 5 um
    # between B and C.
    layout = new_layout()
    top = layout.create_cell("TOP")
    place(top, cell(layout, "A", [(0, 0, 10000, 5000)]), 0, 0)
    place(top, cell(layout, "B", [(0, 0, 10000, 5000)]), 5000, 10000)
    place(top, cell(layout, "C", [(0, 0, 10000, 5000)]), 20000, 0)
    gds = write(tmp_path, layout)
    report = economy_report(gds, critical_paths=True)
    block = report["critical_paths"]

    assert block["critical_path_x"] == {
        "span_um": 30.0,
        "covered_um": 25.0,
        "gap_um": 5.0,
        "spans": [
            {
                "low_um": 0.0,
                "high_um": 15.0,
                "span_um": 15.0,
                "contributors": ["A[0]", "B[0]"],
            },
            {
                "low_um": 20.0,
                "high_um": 30.0,
                "span_um": 10.0,
                "contributors": ["C[0]"],
            },
        ],
        "edges": [{"from": "B[0]", "to": "C[0]", "gap_um": 5.0}],
    }
    # B overlaps A, so A does not limit B: B has 5 um of room each way.
    assert slack(block) == {"A[0]": (0.0, 0.0), "B[0]": (5.0, 0.0), "C[0]": (0.0, 0.0)}
    assert block["critical_path_y"]["edges"] == [
        {"from": "A[0]", "to": "B[0]", "gap_um": 5.0}
    ]
    assert_accounts(block, report["tight_bbox_um"])


# --- what counts as a contributor ------------------------------------------


def test_footprints_follow_the_content_layers_not_the_cell_bbox(tmp_path):
    # A also draws a 99/0 shape from (-5, -5) to (35, 35) um; E draws nothing
    # on 1/0 at all. On 1/0 A's footprint is its 10 x 5 um content and E is
    # not a contributor; with the default selection both are back.
    layout = new_layout()
    top = layout.create_cell("TOP")
    overhang = cell(layout, "A", [(0, 0, 10000, 5000)])
    overhang.shapes(layout.find_layer(99, 0)).insert(
        kdb.Box(-5000, -5000, 35000, 35000)
    )
    place(top, overhang, 0, 0)
    place(top, cell(layout, "E", [(0, 0, 1000, 1000)], layer=99), 20000, 20000)
    gds = write(tmp_path, layout)

    selected = economy_report(gds, critical_paths=True, content_layers=[(1, 0)])
    assert selected["tight_bbox_um"]["width"] == 10.0
    assert [c["name"] for c in selected["critical_paths"]["contributors"]] == ["A[0]"]
    assert selected["critical_paths"]["contributors"][0]["bbox_um"]["left"] == 0.0
    assert_accounts(selected["critical_paths"], selected["tight_bbox_um"])

    default = economy_report(gds, critical_paths=True)
    assert default["tight_bbox_um"]["width"] == 40.0
    assert [c["name"] for c in default["critical_paths"]["contributors"]] == [
        "A[0]",
        "E[0]",
    ]
    assert default["critical_paths"]["contributors"][0]["bbox_um"]["left"] == -5.0
    assert default["critical_paths"]["critical_path_x"]["spans"] == [
        {
            "low_um": -5.0,
            "high_um": 35.0,
            "span_um": 40.0,
            "contributors": ["A[0]", "E[0]"],
        }
    ]
    assert_accounts(default["critical_paths"], default["tight_bbox_um"])


def test_directly_drawn_geometry_and_a_perimeter_ring_are_contributors(tmp_path):
    # TOP draws a 40 x 40 um perimeter ring on 1/0 around A at (10, 10):
    # the ring alone spans both axes, so each chain is one span with no
    # edge, and A has 10 um of slack each way.
    layout = new_layout()
    top = layout.create_cell("TOP")
    place(top, cell(layout, "A", [(0, 0, 10000, 5000)]), 10000, 10000)
    layer = layout.find_layer(1, 0)
    for box in (
        (0, 0, 40000, 2000),
        (0, 38000, 40000, 40000),
        (0, 2000, 2000, 38000),
        (38000, 2000, 40000, 38000),
    ):
        top.shapes(layer).insert(kdb.Box(*box))
    gds = write(tmp_path, layout)
    report = economy_report(gds, critical_paths=True)
    block = report["critical_paths"]

    ring = block["contributors"][0]
    assert (ring["name"], ring["kind"], ring["cell"]) == (
        "TOP.drawn[0]",
        "drawn",
        "TOP",
    )
    assert (ring["bbox_um"]["width"], ring["bbox_um"]["height"]) == (40.0, 40.0)
    for axis in ("critical_path_x", "critical_path_y"):
        assert block[axis]["spans"] == [
            {
                "low_um": 0.0,
                "high_um": 40.0,
                "span_um": 40.0,
                "contributors": ["TOP.drawn[0]", "A[0]"],
            }
        ]
        assert block[axis]["edges"] == []
        assert block[axis]["gap_um"] == 0.0
    assert slack(block) == {"TOP.drawn[0]": (0.0, 0.0), "A[0]": (10.0, 10.0)}
    assert_accounts(block, report["tight_bbox_um"])


def test_a_drawn_piece_beyond_the_children_holds_the_bound(tmp_path):
    # A at x 0..10 um, then a 25..30 um box TOP draws itself: it, not A,
    # ends the X chain, 15 um past A.
    layout = new_layout()
    top = row_layout(layout, [("A", 0)])
    top.shapes(layout.find_layer(1, 0)).insert(kdb.Box(25000, 0, 30000, 5000))
    block = critical_paths(write(tmp_path, layout))

    assert block["critical_path_x"]["edges"] == [
        {"from": "A[0]", "to": "TOP.drawn[0]", "gap_um": 15.0}
    ]
    assert block["critical_path_x"]["covered_um"] == 15.0
    assert slack(block) == {"A[0]": (0.0, 0.0), "TOP.drawn[0]": (0.0, 0.0)}


def test_zero_area_shapes_are_excluded_exactly_as_they_are_from_tight_bbox(tmp_path):
    # FLAT draws only zero-height boxes: the merged selection drops them, so
    # tight_bbox_um ignores FLAT and the chain must too, rather than account
    # for an extent tight_bbox_um does not have.
    layout = new_layout()
    top = layout.create_cell("TOP")
    place(top, cell(layout, "A", [(0, 0, 10000, 5000)]), 0, 0)
    place(
        top,
        cell(layout, "FLAT", [(0, 0, 1000, 0), (0, 1000, 1000, 1000)]),
        20000,
        2000,
    )
    report = economy_report(write(tmp_path, layout), critical_paths=True)
    block = report["critical_paths"]

    assert report["tight_bbox_um"]["right"] == 10.0
    assert [c["name"] for c in block["contributors"]] == ["A[0]"]
    assert block["critical_path_x"]["spans"] == [
        {"low_um": 0.0, "high_um": 10.0, "span_um": 10.0, "contributors": ["A[0]"]}
    ]
    assert block["critical_path_x"]["edges"] == []
    assert_accounts(block, report["tight_bbox_um"])


# --- the flag's contract ----------------------------------------------------


def test_an_empty_content_selection_reports_null_like_tight_bbox(tmp_path):
    layout = new_layout()
    row_layout(layout, [("A", 0)])
    gds = write(tmp_path, layout)

    report = economy_report(gds, critical_paths=True, content_layers=[(5, 0)])
    assert report["tight_bbox_um"] is None
    assert report["critical_paths"] is None
    assert "critical_paths" in report


def test_without_the_flag_the_report_is_unchanged(tmp_path):
    layout = new_layout()
    top = row_layout(layout, [("A", 0), ("B", 15000)])
    top.shapes(layout.find_layer(1, 0)).insert(kdb.Box(0, 10000, 5000, 15000))
    gds = write(tmp_path, layout)

    baseline = economy_report(gds)
    assert "critical_paths" not in baseline
    assert economy_report(gds, critical_paths=False) == baseline
    with_flag = economy_report(gds, critical_paths=True)
    assert list(with_flag) == [*list(baseline)[:-1], "critical_paths", "provenance"]
    assert {k: v for k, v in with_flag.items() if k != "critical_paths"} == baseline


def test_cli_json_is_deterministic_and_additive(tmp_path, capsys):
    layout = new_layout()
    row_layout(layout, [("A", 0), ("B", 15000), ("C", 30000)])
    gds = write(tmp_path, layout)

    rc, payload, first = run_economy(capsys, gds, "--critical-paths")
    assert rc == 0
    assert list(payload)[-2:] == ["critical_paths", "provenance"]
    assert slack(payload["critical_paths"]) == {
        "A[0]": (0.0, 0.0),
        "B[0]": (5.0, 0.0),
        "C[0]": (0.0, 0.0),
    }
    rc, again, second = run_economy(capsys, gds, "--critical-paths")
    assert (rc, second) == (0, first)

    rc, plain, without = run_economy(capsys, gds)
    assert rc == 0 and "critical_paths" not in plain
    stripped = json.loads(first)
    del stripped["critical_paths"]
    assert stripped == plain
    assert json.dumps(stripped) == json.dumps(plain)


def test_cli_null_block_and_text_output(tmp_path, capsys):
    layout = new_layout()
    row_layout(layout, [("A", 0), ("B", 15000)])
    gds = write(tmp_path, layout)

    rc, payload, _ = run_economy(
        capsys, gds, "--critical-paths", "--content-layers", "5/0"
    )
    assert rc == 0
    assert payload["tight_bbox_um"] is None
    assert payload["critical_paths"] is None

    assert main(["economy", gds, "--top", "TOP", "--critical-paths"]) == 0
    out = capsys.readouterr().out
    assert (
        "critical_path_x: span=25.000 um  covered=20.000 um  gap=5.000 um\n"
        "  [0, 10]  A[0]\n"
        "  A[0] -> B[0]  gap=5.000 um\n"
        "  [15, 25]  B[0]\n"
        "critical_path_y: span=5.000 um  covered=5.000 um  gap=0.000 um\n"
        "  [0, 5]  A[0], B[0]\n"
        "slack_um:\n"
        "  A[0]: x=0.000  y=0.000\n"
        "  B[0]: x=0.000  y=0.000\n"
    ) in out

    assert (
        main(
            [
                "economy",
                gds,
                "--top",
                "TOP",
                "--critical-paths",
                "--content-layers",
                "5/0",
            ]
        )
        == 0
    )
    assert "critical_paths: null (no selected content)\n" in capsys.readouterr().out

    assert main(["economy", gds, "--top", "TOP"]) == 0
    assert "critical_path" not in capsys.readouterr().out


def test_cli_composes_with_other_blocks_and_what_if(tmp_path, capsys):
    layout = new_layout()
    row_layout(layout, [("A", 0), ("B", 15000)])
    gds = write(tmp_path, layout)

    rc, payload, _ = run_economy(capsys, gds, "--critical-paths", "--attribute")
    assert rc == 0
    assert set(payload) >= {"critical_paths", "attribution", "provenance"}
    assert [c["name"] for c in payload["critical_paths"]["contributors"]] == [
        c["name"] for c in payload["attribution"]["children"]
    ]

    # A what-if move is applied first: B 10 um further right widens the
    # chain's gap, and tight_bbox_um follows.
    moves = tmp_path / "moves.json"
    moves.write_text(json.dumps({"moves": [{"instance": "B", "dx_um": 10}]}))
    rc, payload, _ = run_economy(
        capsys, gds, "--critical-paths", "--what-if", str(moves)
    )
    assert rc == 0
    assert payload["tight_bbox_um"]["right"] == 35.0
    path = payload["critical_paths"]["critical_path_x"]
    assert path["span_um"] == 35.0
    assert path["edges"] == [{"from": "A[0]", "to": "B[0]", "gap_um": 15.0}]
    assert slack(payload["critical_paths"]) == {"A[0]": (0.0, 0.0), "B[0]": (0.0, 0.0)}
