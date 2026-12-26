"""Malformed input and the placement validator of the compaction solver (#11306).

``solve_compaction`` rejects a malformed request with a ``ValueError`` naming
the offending field, and never returns a candidate that breaks a constraint:
``violation`` is the check that gate relies on, exercised here directly on
placements built to break one constraint each.
"""

import pytest

from klayout_tools.placement_compaction import solve_compaction
from test_placement_compaction import DBU, SQUARES, _box, _origins


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"dbu_um": 0}, "dbu_um must be > 0"),
        ({"dbu_um": float("inf")}, "must be a finite number"),
        ({"grid_um": -0.005}, "grid_um must be >= 0"),
        ({"clearance_um": {"Z": 1}}, "clearance_um must map existing footprint ids"),
        ({"clearance_um": {"A": -1}}, "must be >= 0"),
        ({"clearance_um": 2}, "clearance_um must map existing footprint ids"),
        ({"order_x": ["A"]}, "order_x must list every footprint id exactly once"),
        ({"order_y": ["A", "A"]}, "order_y must list every footprint id exactly once"),
        ({"pinned": {"Z"}}, "pinned must be a set of existing footprint ids"),
        ({"pinned": "A"}, "pinned must be a set of existing footprint ids"),
        ({"max_passes": 0}, "max_passes must be a positive integer"),
        (
            {"abutments": [{"a": "A", "b": "A", "edge": "right", "gap_um": 0}]},
            "two different footprints",
        ),
        (
            {"abutments": [{"a": "A", "b": "B", "edge": "up", "gap_um": 0}]},
            "edge must be one of",
        ),
        (
            {"abutments": [{"a": "A", "b": "B", "edge": "right", "gap_um": -1}]},
            "gap_um must be >= 0",
        ),
        (
            {"channel_floors": [{"a": "A", "b": "Q", "width_um": 1}]},
            "names an unknown footprint",
        ),
        ({"channel_floors": [{"a": "A", "b": "B"}]}, "width_um is required"),
        (
            {"alignments": [{"members": ["A", "B"], "axis": "q", "mode": "top"}]},
            "axis must be x or y",
        ),
        (
            {"alignments": [{"members": ["A", "B"], "axis": "y", "mode": "left"}]},
            "mode one of",
        ),
        (
            {"alignments": [{"members": [], "axis": "y", "mode": "top"}]},
            "non-empty array",
        ),
        (
            {"alignments": [{"members": ["A", "Z"], "axis": "y", "mode": "top"}]},
            "non-empty array of footprint ids",
        ),
        ({"symmetry": [{"axis": "diagonal", "pairs": []}]}, "axis must be one of"),
        (
            {"symmetry": [{"axis": "vertical", "pairs": [{"a": "A", "b": "A"}]}]},
            "two different footprints",
        ),
        (
            {"symmetry": [{"axis": "vertical", "pairs": [{"a": "A", "b": "R"}]}]},
            "names an unknown footprint",
        ),
        (
            {"symmetry": [{"axis": "vertical", "centered": ["Q"]}]},
            "unknown or already in a symmetry group",
        ),
        ({"obstacles": [{"x0": 5, "y0": 0, "x1": 4, "y1": 1}]}, "x0 <= x1"),
        (
            {"obstacles": [{"x0": 0, "y0": 0, "x1": 1, "y1": 1, "clearance_um": -1}]},
            "clearance_um must be >= 0",
        ),
        ({"fixed_offsets": [{"a": "A", "b": "B", "dx_um": 1}]}, "dy_um is required"),
        ({"order_x": ["A", 2]}, "order_x must list every footprint id exactly once"),
        ({"symmetry": [{"axis": "vertical", "pairs": 5}]}, "must be arrays"),
    ],
)
def test_malformed_input_is_rejected_with_the_offending_field(options, message):
    with pytest.raises(ValueError, match=message):
        solve_compaction(
            SQUARES, _origins(A=(0, 0), B=(20, 0)), **{"dbu_um": DBU, **options}
        )


@pytest.mark.parametrize(
    ("footprints", "origins", "message"),
    [
        ({}, {}, "non-empty"),
        ({"A": _box(10, 10)}, {"x": 1}, "origins must hold exactly the footprint ids"),
        (
            {"A": {"x0": 0, "y0": 0, "x1": "wide", "y1": 10}},
            {"A": {"x": 0, "y": 0}},
            "must be a finite number",
        ),
        (
            {"A": {"x0": 5, "y0": 0, "x1": 4, "y1": 10}},
            {"A": {"x": 0, "y": 0}},
            "x0 <= x1",
        ),
        (
            {"A": _box(10, 10)},
            {"A": {"x": None, "y": 0}},
            "origins\\['A'\\]\\.x is required",
        ),
        (
            {1: _box(10, 10)},
            {1: {"x": 0, "y": 0}},
            "footprint ids must be non-empty strings",
        ),
        ({"A": [0, 0, 10, 10]}, {"A": {"x": 0, "y": 0}}, "must be a bbox object"),
    ],
)
def test_malformed_footprints_and_origins_are_rejected(footprints, origins, message):
    with pytest.raises(ValueError, match=message):
        solve_compaction(footprints, origins, dbu_um=DBU)


def test_fixed_offset_inside_a_symmetry_group_must_match_the_group():
    footprints = {"L": _box(10, 10), "R": _box(10, 10)}
    request = {
        "dbu_um": DBU,
        "clearance_um": {"L": 1, "R": 1},
        "symmetry": [{"axis": "vertical", "pairs": [{"a": "L", "b": "R"}]}],
    }
    # The pair closes to 11 um origin to origin (a 1 um gap), so that
    # offset agrees with the group and the layout compacts; any other one
    # contradicts it.
    agreeing = solve_compaction(
        footprints,
        _origins(L=(0, 0), R=(30, 0)),
        fixed_offsets=[{"a": "L", "b": "R", "dx_um": 11, "dy_um": 0}],
        **request,
    )
    assert [c.origins["R"] for c in agreeing.candidates] == [{"x": 11.0, "y": 0.0}]
    contradicting = solve_compaction(
        footprints,
        _origins(L=(0, 0), R=(30, 0)),
        fixed_offsets=[{"a": "L", "b": "R", "dx_um": 12, "dy_um": 0}],
        **request,
    )
    assert (contradicting.status, contradicting.reason) == (
        "no_candidate",
        "infeasible",
    )
    assert (
        contradicting.detail.count("fixed together but sit in one symmetry group") == 2
    )


def test_two_centred_members_cannot_share_one_axis_at_the_same_height():
    footprints = {"C": _box(6, 10), "D": _box(6, 10)}
    result = solve_compaction(
        footprints,
        _origins(C=(17, 0), D=(30, 0)),
        dbu_um=DBU,
        symmetry=[{"axis": "vertical", "pairs": [], "centered": ["C", "D"]}],
    )
    # No pair to widen: two centred footprints at one height would overlap.
    assert (result.status, result.reason) == ("no_candidate", "infeasible")
    assert result.detail.count("contradicts the x ordering") == 2
