"""Input validation, incompatible geometry and optional-backend diagnostics."""

import sys

import pytest

from klayout_tools.placement_compaction import solve_compaction
from test_placement_compaction import DBU, SQUARES, _box, _origins, requires_optimizer


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (
            {"containments": [{"outer": "A", "inner": "Z"}]},
            "two different existing footprints",
        ),
        ({"containments": [{"outer": "A", "inner": "B"}]}, "must be inside"),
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
        ({"max_passes": True}, "max_passes must be a positive integer"),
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


@requires_optimizer
@pytest.mark.parametrize("offset", [11, 12])
def test_symmetry_pair_can_widen_to_honor_an_exact_offset(offset):
    result = solve_compaction(
        {"L": _box(10, 10), "R": _box(10, 10)},
        _origins(L=(0, 0), R=(30, 0)),
        dbu_um=DBU,
        clearance_um={"L": 1, "R": 1},
        symmetry=[{"axis": "vertical", "pairs": [{"a": "L", "b": "R"}]}],
        fixed_offsets=[{"a": "L", "b": "R", "dx_um": offset, "dy_um": 0}],
    )
    assert [c.origins["R"] for c in result.candidates] == [{"x": offset, "y": 0.0}]


@requires_optimizer
def test_two_centred_members_stack_to_share_one_axis():
    footprints = {"C": _box(6, 10), "D": _box(6, 10)}
    result = solve_compaction(
        footprints,
        _origins(C=(17, 0), D=(30, 0)),
        dbu_um=DBU,
        symmetry=[{"axis": "vertical", "pairs": [], "centered": ["C", "D"]}],
    )
    # Side by side cannot share a centre, so no axis pass alone finds this.
    assert result.status == "compacted"
    (candidate,) = result.candidates
    assert candidate.origins == _origins(C=(17, 0), D=(17, 10))
    assert (candidate.width_um, candidate.height_um) == (6.0, 20.0)


def test_missing_optimizer_names_the_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, "z3", None)
    with pytest.raises(RuntimeError, match=r"klayout-tools\[compaction\]"):
        solve_compaction(SQUARES, _origins(A=(0, 0), B=(20, 0)), dbu_um=1)
