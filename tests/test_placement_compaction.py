"""Constrained placement compaction proposes smaller child origins (#11306).

``solve_compaction`` is the geometry half of opt-in subcell compaction: it
takes oriented footprints, their current origins and explicit constraints,
and returns the smallest placements that keep them -- it never routes and
never writes a layout. ``tests/test_placement_compaction_constraints.py``
covers symmetry, obstacles, pins and grids;
``tests/test_placement_compaction_validation.py`` malformed input and the
placement validator.
"""

import ast
from importlib.util import find_spec
from pathlib import Path

import pytest

from klayout_tools import placement_compaction, placement_compaction_solver
from klayout_tools.placement_compaction import (
    ALREADY_TIGHT,
    COMPACTED,
    NO_CANDIDATE,
    RIGID,
    Abutment,
    Alignment,
    ChannelFloor,
    solve_compaction,
)

requires_optimizer = pytest.mark.skipif(
    find_spec("z3") is None, reason="placement optimizer needs the compaction extra"
)
pytestmark = requires_optimizer

DBU = 0.001
_EDGES, _AXES = ("x0", "y0", "x1", "y1"), ("x", "y", "x", "y")


def _box(width, height, x0=0.0, y0=0.0):
    return {"x0": x0, "y0": y0, "x1": x0 + width, "y1": y0 + height}


def _origins(**placements):
    return {name: {"x": x, "y": y} for name, (x, y) in placements.items()}


SQUARES = {"A": _box(10, 10), "B": _box(10, 10)}
GRID_ORIGINS = _origins(A=(0, 0), B=(20, 0), C=(20, 20), D=(0, 20))


def _gap(a, b, axis):
    """Signed gap between two placed boxes on ``axis``; negative is overlap."""
    i = 0 if axis == "x" else 1
    return max(b[i] - a[i + 2], a[i] - b[i + 2])


def _placed(footprints, origins):
    """``{name: (x0, y0, x1, y1)}`` of every footprint under ``origins``."""
    return {
        name: tuple(
            box[edge] + origins[name][axis]
            for edge, axis in zip(_EDGES, _AXES, strict=True)
        )
        for name, box in footprints.items()
    }


def _assert_clear(footprints, candidate, floor, linked=()):
    """Independent of the solver: no two footprints end up closer than
    ``floor`` on both axes at once."""
    placed = _placed(footprints, candidate.origins)
    for n, a in enumerate(sorted(placed)):
        for b in sorted(placed)[n + 1 :]:
            if (a, b) not in linked:
                gaps = _gap(placed[a], placed[b], "x"), _gap(placed[a], placed[b], "y")
                assert max(gaps) >= floor - 1e-9, (a, b, gaps)


def _single(result):
    assert result.status == COMPACTED and result.reason == result.detail == ""
    assert len(result.candidates) == 1
    return result.candidates[0]


# --------------------------------------------------------------------------- #
# Minimum spans: padded rows, columns, grids and rows of a layout plan
# --------------------------------------------------------------------------- #


def test_padded_row_compacts_to_the_clearance_floor():
    result = solve_compaction(
        SQUARES,
        _origins(A=(0, 0), B=(20, 0)),
        dbu_um=DBU,
        clearance_um={"A": 2, "B": 2},
    )
    candidate = _single(result)
    assert candidate.origins == {"A": {"x": 0.0, "y": 0.0}, "B": {"x": 12.0, "y": 0.0}}
    assert (candidate.width_um, candidate.height_um, candidate.area_um2) == (
        22.0,
        10.0,
        220.0,
    )
    assert (result.baseline.width_um, result.baseline.area_um2) == (30.0, 300.0)
    _assert_clear(SQUARES, candidate, 2)


def test_padded_column_compacts_upward():
    candidate = _single(
        solve_compaction(
            SQUARES,
            _origins(A=(0, 0), B=(0, 20)),
            dbu_um=DBU,
            clearance_um={"A": 2, "B": 2},
        )
    )
    assert candidate.origins == {"A": {"x": 0.0, "y": 0.0}, "B": {"x": 0.0, "y": 12.0}}
    assert (candidate.width_um, candidate.height_um, candidate.area_um2) == (
        10.0,
        22.0,
        220.0,
    )


def test_padded_grid_compacts_both_axes_by_alternating_passes():
    footprints = {name: _box(10, 10) for name in "ABCD"}
    result = solve_compaction(
        footprints, GRID_ORIGINS, dbu_um=DBU, clearance_um=dict.fromkeys("ABCD", 2)
    )
    candidate = _single(result)
    assert candidate.origins == {
        "A": {"x": 0.0, "y": 0.0},
        "B": {"x": 12.0, "y": 0.0},
        "C": {"x": 12.0, "y": 12.0},
        "D": {"x": 0.0, "y": 12.0},
    }
    assert (candidate.width_um, candidate.height_um, candidate.area_um2) == (
        22.0,
        22.0,
        484.0,
    )
    assert result.baseline.area_um2 == 900.0
    _assert_clear(footprints, candidate, 2)


def test_layout_plan_rows_map_onto_bottom_alignments():
    # A bottom-aligned row [A B C] over [D]: mixed heights, every group
    # claiming 1.5 um from its neighbours, 10 um of padding everywhere.
    footprints = {"A": _box(10, 4), "B": _box(6, 6), "C": _box(8, 4), "D": _box(5, 5)}
    result = solve_compaction(
        footprints,
        _origins(A=(0, 0), B=(20, 0), C=(40, 0), D=(0, 20)),
        dbu_um=DBU,
        clearance_um=dict.fromkeys("ABCD", 1.5),
        alignments=[Alignment(("A", "B", "C"), "y", "bottom")],
    )
    candidate = _single(result)
    assert candidate.origins == {
        "A": {"x": 0.0, "y": 0.0},
        "B": {"x": 11.5, "y": 0.0},
        "C": {"x": 19.0, "y": 0.0},
        "D": {"x": 0.0, "y": 5.5},
    }
    assert (candidate.width_um, candidate.height_um) == (27.0, 10.5)
    _assert_clear(footprints, candidate, 1.5)


@pytest.mark.parametrize(
    ("mode", "y"), [("bottom", 0.0), ("center", 3.0), ("top", 6.0)]
)
def test_row_alignment_keeps_the_shared_edge(mode, y):
    candidate = _single(
        solve_compaction(
            {"A": _box(4, 10), "B": _box(6, 4)},
            _origins(A=(0, 0), B=(20, 8)),
            dbu_um=DBU,
            clearance_um={"A": 1, "B": 1},
            alignments=[Alignment(("A", "B"), "y", mode)],
        )
    )
    # The alignment is an equality: B takes the row spacing in x and the
    # shared edge in y, whatever y the padded baseline gave it.
    assert candidate.origins == {"A": {"x": 0.0, "y": 0.0}, "B": {"x": 5.0, "y": y}}


@pytest.mark.parametrize(
    ("mode", "a_x"), [("left", 0.0), ("center", 1.0), ("right", 2.0)]
)
def test_column_alignment_keeps_the_shared_edge(mode, a_x):
    candidate = _single(
        solve_compaction(
            {"A": _box(4, 10), "B": _box(6, 4)},
            _origins(A=(0, 0), B=(8, 20)),
            dbu_um=DBU,
            clearance_um={"A": 1, "B": 1},
            alignments=[Alignment(("A", "B"), "x", mode)],
        )
    )
    # B is the wider footprint, so it lands on the anchor and the narrower A
    # takes the offset that shares the edge: none, half the width difference,
    # or the whole difference.
    assert candidate.origins == {"A": {"x": a_x, "y": 0.0}, "B": {"x": 0.0, "y": 11.0}}


# --------------------------------------------------------------------------- #
# Exact abutment and channel floors
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("edge", "origins", "expected"),
    [
        ("right", _origins(A=(0, 0), B=(20, 0)), {"A": (0.0, 0.0), "B": (11.0, 0.0)}),
        ("left", _origins(A=(20, 0), B=(0, 0)), {"A": (11.0, 0.0), "B": (0.0, 0.0)}),
        ("top", _origins(A=(0, 0), B=(0, 20)), {"A": (0.0, 0.0), "B": (0.0, 11.0)}),
        ("bottom", _origins(A=(0, 20), B=(0, 0)), {"A": (0.0, 11.0), "B": (0.0, 0.0)}),
    ],
)
def test_abutment_gap_is_exact_on_its_edge_axis(edge, origins, expected):
    candidate = _single(
        solve_compaction(
            SQUARES, origins, dbu_um=DBU, abutments=[Abutment("A", "B", edge, 1.0)]
        )
    )
    assert {
        name: (at["x"], at["y"]) for name, at in candidate.origins.items()
    } == expected
    assert candidate.area_um2 == 210.0


def test_abutment_gap_overrides_the_clearance_floor():
    # 1 um apart although both footprints claim 2 um: the exact gap wins, as
    # it does in layout-plan's own placement pass, and on either axis.
    candidate = _single(
        solve_compaction(
            SQUARES,
            _origins(A=(0, 0), B=(20, 0)),
            dbu_um=DBU,
            clearance_um={"A": 2, "B": 2},
            abutments=[{"a": "A", "b": "B", "edge": "right", "gap_um": 1.0}],
        )
    )
    assert candidate.origins["B"] == {"x": 11.0, "y": 0.0}
    assert candidate.area_um2 == 210.0


def test_channel_floor_is_a_hard_lower_bound_over_the_clearances():
    candidate = _single(
        solve_compaction(
            SQUARES,
            _origins(A=(0, 0), B=(20, 0)),
            dbu_um=DBU,
            clearance_um={"A": 2, "B": 2},
            channel_floors=[ChannelFloor("A", "B", 6.0)],
        )
    )
    assert candidate.origins["B"] == {"x": 16.0, "y": 0.0}
    assert candidate.area_um2 == 260.0


def test_channel_floor_below_the_clearances_changes_nothing():
    candidate = _single(
        solve_compaction(
            SQUARES,
            _origins(A=(0, 0), B=(20, 0)),
            dbu_um=DBU,
            clearance_um={"A": 2, "B": 2},
            channel_floors=[{"a": "B", "b": "A", "width_um": 0.5}],
        )
    )
    assert candidate.origins["B"] == {"x": 12.0, "y": 0.0}


def test_pair_floor_is_the_larger_of_the_two_clearances():
    candidate = _single(
        solve_compaction(
            SQUARES,
            _origins(A=(0, 0), B=(20, 0)),
            dbu_um=DBU,
            clearance_um={"A": 3, "B": 1},
        )
    )
    assert candidate.origins["B"] == {"x": 13.0, "y": 0.0}


# --------------------------------------------------------------------------- #
# Candidate set: ties, both starting axes, tightness, rigidity, termination
# --------------------------------------------------------------------------- #


def test_tied_candidates_are_returned_smallest_width_first():
    # One pass from each axis: 22 x 30 and 30 x 22 tie on area, so width
    # breaks the tie, then height, then the origins themselves.
    footprints = {name: _box(10, 10) for name in "ABCD"}
    result = solve_compaction(
        footprints,
        GRID_ORIGINS,
        dbu_um=DBU,
        clearance_um=dict.fromkeys("ABCD", 2),
        max_passes=1,
    )
    assert result.status == COMPACTED
    assert [(c.width_um, c.height_um, c.area_um2) for c in result.candidates] == [
        (22.0, 30.0, 660.0),
        (30.0, 22.0, 660.0),
    ]
    for candidate in result.candidates:
        _assert_clear(footprints, candidate, 2)


def test_pair_far_apart_on_both_axes_interlocks_from_either_starting_axis():
    # B sits diagonally off A with 10 um on both axes. Starting from X, B
    # slides under A and the Y pass then stacks it above A (a 10 x 22
    # column); starting from Y it stays beside A (22 x 10). Same area, so
    # the narrower column leads.
    result = solve_compaction(
        SQUARES,
        _origins(A=(0, 0), B=(20, 20)),
        dbu_um=DBU,
        clearance_um={"A": 2, "B": 2},
    )
    assert [(c.width_um, c.height_um) for c in result.candidates] == [
        (10.0, 22.0),
        (22.0, 10.0),
    ]
    assert [c.origins["B"] for c in result.candidates] == [
        {"x": 0.0, "y": 12.0},
        {"x": 12.0, "y": 0.0},
    ]
    for candidate in result.candidates:
        _assert_clear(SQUARES, candidate, 2)


@pytest.mark.parametrize(
    "origins",
    [_origins(A=(0, 0), B=(20, 0)), _origins(A=(0, 0), B=(0, 20))],
    ids=["row", "column"],
)
def test_one_placement_reached_from_both_axes_is_returned_once(origins):
    # Both starting axes reach the same padded row or column: one candidate.
    result = solve_compaction(
        SQUARES, origins, dbu_um=DBU, clearance_um={"A": 2, "B": 2}
    )
    assert len(result.candidates) == 1


def test_candidate_keeps_the_baseline_frame():
    # The anchor is the baseline's lower-left corner: A does not move, so
    # the compacted layout keeps the frame the caller placed it in.
    candidate = _single(
        solve_compaction(
            SQUARES,
            _origins(A=(5, 7), B=(25, 7)),
            dbu_um=DBU,
            clearance_um={"A": 2, "B": 2},
        )
    )
    assert candidate.origins == {"A": {"x": 5.0, "y": 7.0}, "B": {"x": 17.0, "y": 7.0}}
    assert (candidate.width_um, candidate.height_um) == (22.0, 10.0)


def test_already_tight_placement_yields_no_candidate():
    origins = _origins(A=(0, 0), B=(12, 0))
    result = solve_compaction(
        SQUARES, origins, dbu_um=DBU, clearance_um={"A": 2, "B": 2}
    )
    assert (result.status, result.reason, result.candidates) == (
        NO_CANDIDATE,
        ALREADY_TIGHT,
        (),
    )
    assert result.baseline.origins == origins


def test_rigid_placement_of_pinned_footprints_yields_no_candidate():
    origins = _origins(A=(5, 0), B=(20, 0))
    result = solve_compaction(SQUARES, origins, dbu_um=DBU, pinned=frozenset("AB"))
    assert (result.status, result.reason, result.candidates) == (
        NO_CANDIDATE,
        RIGID,
        (),
    )
    assert result.baseline.origins == origins and result.baseline.origins is not origins


def test_repeated_solves_are_identical():
    footprints = {
        name: _box(w, h)
        for name, (w, h) in zip("ABCD", [(10, 4), (6, 6), (8, 4), (5, 5)], strict=True)
    }
    request = {
        "clearance_um": dict.fromkeys("ABCD", 1.5),
        "alignments": [Alignment(("A", "B", "C"), "y", "bottom")],
    }
    runs = [
        solve_compaction(
            footprints,
            _origins(A=(0, 0), B=(20, 0), C=(40, 0), D=(0, 20)),
            dbu_um=DBU,
            **request,
        )
        for _ in range(3)
    ]
    assert all(run == runs[0] for run in runs)


def test_passes_are_bounded_by_max_passes(monkeypatch):
    calls = []
    real = placement_compaction_solver.compact_axis

    def counting(problem, axis, pos):
        calls.append(axis)
        return real(problem, axis, pos)

    monkeypatch.setattr(placement_compaction_solver, "compact_axis", counting)
    footprints = {name: _box(10, 10) for name in "ABCD"}
    result = solve_compaction(
        footprints,
        GRID_ORIGINS,
        dbu_um=DBU,
        clearance_um=dict.fromkeys("ABCD", 2),
        max_passes=2,
    )
    assert result.status == COMPACTED
    # One run per starting axis, each of at most ``max_passes`` passes.
    assert len(calls) <= 2 * 2


def test_geometry_stage_writes_nothing_and_loads_no_engine(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    solve_compaction(
        SQUARES,
        _origins(A=(0, 0), B=(20, 0)),
        dbu_um=DBU,
        clearance_um={"A": 2, "B": 2},
    )
    assert list(tmp_path.iterdir()) == []
    sources = sorted(
        Path(placement_compaction.__file__).parent.glob("placement_compaction*.py")
    )
    assert len(sources) == 4
    for source in sources:
        tree = ast.parse(source.read_text())
        modules = [
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        ]
        modules += [
            node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
        ]
        assert not any(
            m.startswith(("klayout", "pya")) or "gen_compose" in m for m in modules
        ), source
