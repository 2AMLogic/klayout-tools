"""Constraints the placement compaction solver keeps (#11306).

Symmetry groups, obstacles, pins, fixed offsets, nested footprints and the
manufacturing grid for ``klayout_tools.placement_compaction.solve_compaction``.
The minimum-span behaviour itself is in ``tests/test_placement_compaction.py``.
"""

import pytest

from klayout_tools.placement_compaction import (
    INFEASIBLE,
    NO_CANDIDATE,
    Containment,
    FixedOffset,
    SymmetryGroup,
    solve_compaction,
)
from test_placement_compaction import (
    DBU,
    SQUARES,
    _box,
    _origins,
    _single,
    requires_optimizer,
)

pytestmark = requires_optimizer

MIRROR = {"L": _box(10, 10), "R": _box(10, 10)}
VERTICAL = SymmetryGroup("vertical", pairs=({"a": "L", "b": "R"},))


def _centers(footprints, candidate, axis):
    return {
        name: (box[f"{axis}0"] + box[f"{axis}1"]) / 2 + candidate.origins[name][axis]
        for name, box in footprints.items()
    }


# --------------------------------------------------------------------------- #
# Symmetry
# --------------------------------------------------------------------------- #


def test_symmetry_group_compacts_about_one_shared_axis():
    footprints = {**MIRROR, "C": _box(6, 10)}
    result = solve_compaction(
        footprints,
        _origins(L=(0, 0), C=(17, 0), R=(30, 0)),
        dbu_um=DBU,
        clearance_um=dict.fromkeys("LCR", 1),
        symmetry=[
            {"axis": "vertical", "pairs": [{"a": "L", "b": "R"}], "centered": ["C"]}
        ],
    )
    candidate = _single(result)
    # L | C | R at the 1 um floor, with C's centre on the pair's axis.
    assert candidate.origins == {
        "L": {"x": 0.0, "y": 0.0},
        "C": {"x": 11.0, "y": 0.0},
        "R": {"x": 18.0, "y": 0.0},
    }
    assert (candidate.width_um, candidate.height_um) == (28.0, 10.0)
    centres = _centers(footprints, candidate, "x")
    assert centres["C"] == (centres["L"] + centres["R"]) / 2 == 14.0


def test_symmetry_pair_makes_room_for_a_block_between():
    footprints = {**MIRROR, "m": _box(4, 6)}
    result = solve_compaction(
        footprints,
        _origins(L=(0, 2), m=(14, 4), R=(40, 2)),
        dbu_um=DBU,
        clearance_um=dict.fromkeys("LmR", 1),
        symmetry=[VERTICAL],
    )
    candidate = _single(result)
    # The pair's separation grows to the chain L -> m -> R, then the whole
    # group closes up against the anchor.
    assert candidate.origins == {
        "L": {"x": 0.0, "y": 2.0},
        "m": {"x": 11.0, "y": 2.0},
        "R": {"x": 16.0, "y": 2.0},
    }
    assert candidate.width_um == 26.0


def test_symmetry_pair_is_centre_aligned_across_its_axis():
    footprints = {**MIRROR, "x": _box(10, 4)}
    result = solve_compaction(
        footprints,
        _origins(L=(0, 0), R=(30, 3), x=(0, 20)),
        dbu_um=DBU,
        clearance_um=dict.fromkeys("LRx", 1),
        symmetry=[VERTICAL],
    )
    candidate = _single(result)
    assert candidate.origins == {
        "L": {"x": 0.0, "y": 0.0},
        "R": {"x": 11.0, "y": 0.0},
        "x": {"x": 0.0, "y": 11.0},
    }


def test_horizontal_symmetry_group_compacts_upward():
    footprints = {"lo": _box(10, 6), "C": _box(10, 4), "hi": _box(10, 6)}
    result = solve_compaction(
        footprints,
        _origins(lo=(0, 0), C=(0, 15), hi=(0, 30)),
        dbu_um=DBU,
        clearance_um=dict.fromkeys(footprints, 1),
        symmetry=[
            {"axis": "horizontal", "pairs": [{"a": "lo", "b": "hi"}], "centered": ["C"]}
        ],
    )
    candidate = _single(result)
    assert {name: at["y"] for name, at in candidate.origins.items()} == {
        "lo": 0.0,
        "C": 7.0,
        "hi": 12.0,
    }
    assert (candidate.width_um, candidate.height_um) == (10.0, 18.0)


def test_symmetry_uses_the_smallest_on_grid_separation():
    result = solve_compaction(
        MIRROR,
        _origins(L=(0, 0), R=(30, 0)),
        dbu_um=DBU,
        grid_um=0.14,
        clearance_um={"L": 0.3, "R": 0.3},
        symmetry=[VERTICAL],
    )
    candidate = _single(result)
    # The first grid tick past 10.3 is 10.36. The mirror axis can lie
    # between grid ticks. Only the origins have to land on the grid.
    assert candidate.origins["R"] == {"x": 10.36, "y": 0.0}
    centres = _centers(MIRROR, candidate, "x")
    assert centres["R"] - centres["L"] == pytest.approx(10.36) and centres["L"] == 5.0


def test_pinned_symmetry_member_pins_the_shared_axis():
    footprints = {**MIRROR, "x": _box(10, 4)}
    result = solve_compaction(
        footprints,
        _origins(L=(5, 0), R=(35, 0), x=(0, 20)),
        dbu_um=DBU,
        clearance_um=dict.fromkeys("LRx", 1),
        symmetry=[VERTICAL],
        pinned={"L"},
    )
    candidate = _single(result)
    assert candidate.origins["L"] == {"x": 5.0, "y": 0.0}
    assert candidate.origins["R"] == {"x": 16.0, "y": 0.0}


def test_symmetry_group_contradicting_the_ordering_is_infeasible():
    footprints = {**MIRROR, "x": _box(10, 4)}
    # R declared before L on x, which no mirror pair can honour; x already sits
    # tight on L (a zero floor), so the y axis has nothing to offer.
    result = solve_compaction(
        footprints,
        _origins(L=(0, 0), R=(30, 0), x=(0, 10)),
        dbu_um=DBU,
        order_x=["R", "L", "x"],
        symmetry=[VERTICAL],
    )
    assert (result.status, result.reason) == (NO_CANDIDATE, INFEASIBLE)
    assert "symmetry group on the x axis" in result.detail
    assert result.candidates == ()


def test_footprint_in_two_symmetry_groups_is_rejected():
    with pytest.raises(ValueError, match="already in a symmetry group"):
        solve_compaction(
            {**MIRROR, "x": _box(10, 4), "y": _box(10, 4)},
            _origins(L=(0, 0), R=(30, 0), x=(0, 20), y=(40, 20)),
            dbu_um=DBU,
            symmetry=[
                {"axis": "vertical", "pairs": [{"a": "L", "b": "R"}]},
                {
                    "axis": "vertical",
                    "pairs": [{"a": "x", "b": "y"}],
                    "centered": ["R"],
                },
            ],
        )


# --------------------------------------------------------------------------- #
# Obstacles, pins and fixed offsets
# --------------------------------------------------------------------------- #


def test_obstacle_pushes_a_footprint_around_it():
    result = solve_compaction(
        SQUARES,
        _origins(A=(0, 0), B=(30, 0)),
        dbu_um=DBU,
        clearance_um={"A": 1, "B": 1},
        obstacles=[{"x0": 12, "y0": 0, "x1": 14, "y1": 10}],
    )
    candidate = _single(result)
    # Both clear the obstacle on the same side: narrower than straddling it.
    assert candidate.origins == {"A": {"x": 15.0, "y": 0.0}, "B": {"x": 26.0, "y": 0.0}}
    assert candidate.width_um == 21.0


def test_obstacle_clearance_overrides_the_footprint_clearances():
    result = solve_compaction(
        SQUARES,
        _origins(A=(0, 0), B=(30, 0)),
        dbu_um=DBU,
        clearance_um={"A": 1, "B": 1},
        obstacles=[{"x0": 14, "y0": 0, "x1": 15, "y1": 10, "clearance_um": 3}],
    )
    candidate = _single(result)
    assert candidate.origins == {"A": {"x": 18.0, "y": 0.0}, "B": {"x": 29.0, "y": 0.0}}


def test_obstacle_away_on_the_perpendicular_axis_is_ignored():
    result = solve_compaction(
        SQUARES,
        _origins(A=(0, 0), B=(30, 0)),
        dbu_um=DBU,
        clearance_um={"A": 1, "B": 1},
        obstacles=[{"x0": 12, "y0": 20, "x1": 14, "y1": 30}],
    )
    assert _single(result).origins["B"] == {"x": 11.0, "y": 0.0}


def test_pinned_footprint_inside_an_obstacle_is_infeasible():
    result = solve_compaction(
        SQUARES,
        _origins(A=(0, 0), B=(20, 0)),
        dbu_um=DBU,
        pinned={"A"},
        obstacles=[{"x0": 2, "y0": 0, "x1": 4, "y1": 10}],
    )
    assert (result.status, result.reason) == (NO_CANDIDATE, INFEASIBLE)
    assert result.detail == "obstacle near 'A', pinned 'A'"


def test_pinned_footprint_stays_while_its_neighbour_compacts():
    result = solve_compaction(
        SQUARES,
        _origins(A=(5, 0), B=(20, 0)),
        dbu_um=DBU,
        clearance_um={"A": 2, "B": 2},
        pinned={"A"},
    )
    candidate = _single(result)
    assert candidate.origins == {"A": {"x": 5.0, "y": 0.0}, "B": {"x": 17.0, "y": 0.0}}


def test_fixed_offset_keeps_a_pair_rigid():
    result = solve_compaction(
        SQUARES,
        _origins(A=(0, 0), B=(20, 3)),
        dbu_um=DBU,
        fixed_offsets=[FixedOffset("A", "B", 12.0, 3.0)],
    )
    candidate = _single(result)
    assert candidate.origins == {"A": {"x": 0.0, "y": 0.0}, "B": {"x": 12.0, "y": 3.0}}


def test_nested_footprint_moves_with_its_ring():
    # A device inside a ring is fixed to it: the floor must not push the
    # device out of the ring, and the ring carries it when it compacts. x is
    # free on y, so it also drops to the anchor.
    footprints = {"ring": _box(30, 30), "dev": _box(10, 10), "x": _box(10, 10)}
    result = solve_compaction(
        footprints,
        _origins(ring=(0, 0), dev=(10, 10), x=(50, 10)),
        dbu_um=DBU,
        containments=[Containment("ring", "dev")],
        clearance_um=dict.fromkeys(footprints, 2),
    )
    candidate = _single(result)
    assert candidate.origins == {
        "ring": {"x": 0.0, "y": 0.0},
        "dev": {"x": 10.0, "y": 10.0},
        "x": {"x": 32.0, "y": 0.0},
    }
    assert candidate.width_um == 42.0


def test_explicit_ordering_decides_which_footprint_leads():
    result = solve_compaction(
        SQUARES,
        _origins(A=(0, 0), B=(20, 0)),
        dbu_um=DBU,
        order_x=["B", "A"],
        order_y=["A", "B"],
        clearance_um={"A": 2, "B": 2},
    )
    # Starting on y stacks A under B; starting on x keeps one row, B leading.
    assert [c.origins for c in result.candidates] == [
        _origins(A=(0, 0), B=(0, 12)),
        _origins(A=(12, 0), B=(0, 0)),
    ]


# --------------------------------------------------------------------------- #
# Manufacturing grid and infeasible constraint sets
# --------------------------------------------------------------------------- #


def test_origins_land_on_the_manufacturing_grid_without_shrinking_a_floor():
    result = solve_compaction(
        SQUARES,
        _origins(A=(0, 0), B=(20, 0)),
        dbu_um=DBU,
        grid_um=0.005,
        clearance_um={"A": 2.004, "B": 1},
    )
    assert _single(result).origins["B"] == {"x": 12.005, "y": 0.0}


def test_abutment_gap_rounds_up_to_the_grid():
    result = solve_compaction(
        SQUARES,
        _origins(A=(0, 0), B=(20, 0)),
        dbu_um=DBU,
        grid_um=0.14,
        abutments=[{"a": "A", "b": "B", "edge": "right", "gap_um": 0.3}],
    )
    # layout-plan snaps the origin: 10.3 um is not on the 0.14 um grid, so
    # the next grid line, 10.36 um, keeps the declared gap a lower bound.
    assert _single(result).origins["B"] == {"x": 10.36, "y": 0.0}


def test_off_grid_footprint_edge_keeps_its_floor():
    footprints = {
        "A": {"x0": 0.0, "y0": 0.0, "x1": 9.9985, "y1": 10.0},
        "B": _box(10, 10),
    }
    result = solve_compaction(
        footprints,
        _origins(A=(0, 0), B=(20, 0)),
        dbu_um=DBU,
        clearance_um={"A": 2, "B": 2},
    )
    # 11.999 um is the first DBU keeping 2 um from A's edge at 9.9985 um.
    assert _single(result).origins["B"] == {"x": 11.999, "y": 0.0}


def test_contradictory_equalities_are_infeasible():
    result = solve_compaction(
        SQUARES,
        _origins(A=(0, 0), B=(20, 5)),
        dbu_um=DBU,
        abutments=[{"a": "A", "b": "B", "edge": "top", "gap_um": 5}],
        alignments=[{"members": ["A", "B"], "axis": "y", "mode": "bottom"}],
    )
    assert (result.status, result.reason) == (NO_CANDIDATE, INFEASIBLE)
    assert result.detail == "'B' abuts 'A', 'B' fixed to 'A'"


def test_baseline_below_a_floor_yields_no_bigger_candidate():
    result = solve_compaction(
        SQUARES,
        _origins(A=(0, 0), B=(11, 0)),
        dbu_um=DBU,
        clearance_um={"A": 2, "B": 2},
    )
    assert (result.status, result.reason, result.candidates) == (
        NO_CANDIDATE,
        "already_tight",
        (),
    )
