"""Physical geometry and minimum-span regressions from the review of #11322."""

from itertools import combinations, pairwise, product

import pytest

from klayout_tools.layout_plan_execute import _resolve_placement
from klayout_tools.placement_compaction import (
    ALREADY_TIGHT,
    INFEASIBLE,
    RIGID,
    Abutment,
    Alignment,
    ChannelFloor,
    FixedOffset,
    Obstacle,
    SymmetryGroup,
    solve_compaction,
)
from test_placement_compaction import (
    _assert_clear,
    _box,
    _origins,
    _single,
    requires_optimizer,
)

pytestmark = requires_optimizer


def _row(*xs, width=10, **options):
    boxes = {name: _box(width, width) for name in "ABC"[: len(xs)]}
    origins = _origins(**{name: (x, 0) for name, x in zip(boxes, xs, strict=True)})
    return solve_compaction(boxes, origins, dbu_um=1, **options)


@pytest.mark.parametrize(("edge", "axis"), [("left", "x"), ("bottom", "y")])
def test_abutment_preserves_the_physical_gap_on_a_coarse_grid(edge, axis):
    a = (8, 0) if axis == "x" else (0, 8)
    result = solve_compaction(
        {name: _box(3, 3) for name in "AB"},
        _origins(A=a, B=(0, 0)),
        dbu_um=1,
        grid_um=2,
        abutments=[Abutment("A", "B", edge, 0)],
    )
    candidate = _single(result)
    assert candidate.origins["A"][axis] - (candidate.origins["B"][axis] + 3) == 1


@pytest.mark.parametrize(
    ("offset", "options"),
    [
        (2, {}),
        (12, {"channel_floors": [ChannelFloor("A", "B", 6)]}),
        (12, {"clearance_um": {"A": 3}}),
    ],
)
def test_fixed_offset_preserves_collision_and_spacing_rules(offset, options):
    result = _row(0, 30, fixed_offsets=[FixedOffset("A", "B", offset, 0)], **options)
    assert (result.reason, result.candidates) == (INFEASIBLE, ())


def test_coincident_footprints_have_to_separate():
    result = _row(0, 0, 30)
    assert result.candidates
    for candidate in result.candidates:
        _assert_clear(dict.fromkeys("ABC", _box(10, 10)), candidate, 0)


def test_pin_on_the_right_can_pull_the_free_lower_edge_inward():
    candidate = _single(_row(0, 30, pinned={"B"}))
    assert candidate.origins == _origins(A=(20, 0), B=(30, 0))
    assert candidate.width_um == 20


MIRROR = SymmetryGroup("vertical", pairs=({"a": "A", "b": "B"},))


def test_centered_member_and_pair_share_an_exact_axis_on_grid():
    group = SymmetryGroup("vertical", pairs=({"a": "A", "b": "C"},), centered=("B",))
    candidate = _single(_row(0, 20, 40, grid_um=2, symmetry=[group]))
    assert candidate.origins == _origins(A=(0, 0), B=(10, 0), C=(20, 0))


def test_pinned_pair_sets_its_own_axis_and_spacing():
    candidate = _single(_row(0, 30, 60, pinned={"A", "B"}, symmetry=[MIRROR]))
    assert candidate.origins == _origins(A=(0, 0), B=(30, 0), C=(40, 0))


@pytest.mark.parametrize("offset", [5, 4.5])
def test_exact_offset_must_be_representable_on_both_lattices(offset):
    result = _row(
        0, 20, width=4, grid_um=2, fixed_offsets=[FixedOffset("A", "B", offset, 0)]
    )
    assert (result.reason, result.candidates) == (INFEASIBLE, ())


@pytest.mark.parametrize("pin", [1, 0.25])
def test_off_grid_pin_is_infeasible(pin):
    result = _row(pin, 20, width=4, grid_um=2, pinned={"A"})
    assert (result.reason, result.candidates) == (INFEASIBLE, ())


def test_fractional_manufacturing_grid_uses_the_common_lattice():
    candidate = _single(_row(0, 12, width=4, grid_um=1.5))
    assert candidate.origins == _origins(A=(0, 0), B=(6, 0))


@pytest.mark.parametrize("pin", "ABC")
def test_one_axis_optimum_matches_exhaustive_grid_placements(pin):
    widths = (3, 4, 2)
    initial = (0, 10, 18)
    boxes = {name: _box(w, 4) for name, w in zip("ABC", widths, strict=True)}
    result = solve_compaction(
        boxes,
        _origins(A=(0, 0), B=(10, 0), C=(18, 0)),
        dbu_um=1,
        grid_um=2,
        pinned={pin},
        clearance_um={"B": 1},
    )
    i = "ABC".index(pin)
    feasible = [
        xs
        for xs in product(range(0, 23, 2), repeat=3)
        if xs[i] == initial[i]
        and all(
            xs[b] - xs[a] >= widths[a] + int(1 in (a, b))
            for a, b in combinations(range(3), 2)
        )
    ]
    assert _single(result).width_um == min(xs[2] + widths[2] - xs[0] for xs in feasible)


def test_two_pinned_members_constrain_both_pairs_of_a_shared_axis():
    names = "ABCD"
    boxes = dict.fromkeys(names, _box(3, 3))
    result = solve_compaction(
        boxes,
        _origins(A=(0, 0), B=(6, 0), C=(18, 0), D=(24, 0)),
        dbu_um=1,
        grid_um=2,
        symmetry=[
            SymmetryGroup(
                "vertical", pairs=({"a": "A", "b": "D"}, {"a": "B", "b": "C"})
            )
        ],
        pinned={"B", "C"},
    )
    actual = _single(result)
    xs = tuple(actual.origins[name]["x"] for name in names)
    feasible = [
        candidate
        for candidate in combinations(range(0, 25, 2), 4)
        if candidate[1:3] == (6, 18)
        and candidate[0] + candidate[3] == sum(candidate[1:3])
        and all(b - a >= 3 for a, b in pairwise(candidate))
    ]
    assert xs == min(feasible, key=lambda row: row[-1] - row[0])


def test_abutment_uses_physical_edges_with_offset_local_boxes():
    boxes = {"A": _box(3, 3, x0=8), "B": _box(4, 3, x0=-6)}
    result = solve_compaction(
        boxes,
        _origins(A=(0, 0), B=(-10, 0)),
        dbu_um=1,
        grid_um=2,
        abutments=[Abutment("A", "B", "left", 1)],
    )
    at = _single(result).origins
    assert at["B"]["x"] > at["A"]["x"]
    assert at["A"]["x"] + 8 - (at["B"]["x"] - 2) == 2


@pytest.mark.parametrize(
    ("origins", "options", "detail"),
    [
        (_origins(A=(0, 0), B=(11, 0)), {"grid_um": 2}, "off grid"),
        (
            _origins(A=(0, 0), B=(11, 0)),
            {"fixed_offsets": [FixedOffset("A", "B", 12, 0)]},
            "not fixed",
        ),
        (
            _origins(A=(0, 0), B=(8, 0)),
            {"abutments": [Abutment("A", "B", "right", 0)]},
            "does not abut",
        ),
        (_origins(A=(0, 0), B=(10, 1)), {"symmetry": [MIRROR]}, "mirror axis"),
        (
            _origins(A=(0, 0), B=(12, 0), C=(22, 0)),
            {
                "symmetry": [
                    SymmetryGroup(
                        "vertical", pairs=({"a": "A", "b": "C"},), centered=("B",)
                    )
                ]
            },
            "mirror axis",
        ),
        (_origins(A=(0, 0), B=(10, 0)), {"order_x": ["B", "A"]}, "is not after"),
        (_origins(A=(0, 0), B=(10, 0)), {"obstacles": [_box(2, 2, x0=4)]}, "obstacle"),
    ],
)
def test_final_validator_identifies_invalid_rigid_geometry(origins, options, detail):
    result = solve_compaction(
        dict.fromkeys(origins, _box(10, 10)),
        origins,
        dbu_um=1,
        pinned=set(origins),
        **options,
    )
    assert (result.reason, result.candidates) == (INFEASIBLE, ())
    assert detail in result.detail


def test_even_a_declared_containment_cannot_waive_a_channel_floor():
    result = solve_compaction(
        {"ring": _box(14, 14), "dev": _box(2, 2), "C": _box(4, 4)},
        _origins(ring=(0, 0), dev=(6, 6), C=(40, 0)),
        dbu_um=1,
        containments=[{"outer": "ring", "inner": "dev"}],
        channel_floors=[ChannelFloor("ring", "dev", 1)],
    )
    assert (result.reason, result.candidates) == (INFEASIBLE, ())


def test_single_axis_candidate_cannot_keep_off_grid_perpendicular_coordinates():
    result = solve_compaction(
        dict.fromkeys("AB", _box(4, 4)),
        _origins(A=(0, 1), B=(20, 1)),
        dbu_um=1,
        grid_um=2,
        max_passes=1,
    )
    assert result.candidates
    for candidate in result.candidates:
        assert all(o[ax] % 2 == 0 for o in candidate.origins.values() for ax in "xy")


def test_fractional_centres_that_cannot_align_on_the_lattice_are_infeasible():
    result = solve_compaction(
        {"A": _box(4, 3), "B": _box(4, 4)},
        _origins(A=(0, 0), B=(16, 0)),
        dbu_um=1,
        symmetry=[MIRROR],
    )
    assert (result.reason, result.candidates) == (INFEASIBLE, ())


@pytest.mark.parametrize(
    "options",
    [
        {"pinned": {"A"}},
        {"fixed_offsets": [FixedOffset("A", "B", 5, 0)]},
    ],
)
def test_impossible_lattice_is_detected_even_with_one_pass(options):
    result = _row(1, 20, width=4, grid_um=2, max_passes=1, **options)
    assert (result.reason, result.candidates) == (INFEASIBLE, ())


def test_iterator_order_is_preserved_while_it_is_validated():
    result = _row(0, 30, order_x=iter(["B", "A"]))
    assert _origins(B=(0, 0), A=(10, 0)) in [c.origins for c in result.candidates]


# Second review: exact edges, float noise, joint feasibility, directional
# separation and obstacle sides.


def test_exact_abutment_matches_layout_plan_on_off_grid_edges():
    boxes = {"A": _box(9.25, 10), "B": _box(10, 10, x0=0.75)}
    result = solve_compaction(
        boxes,
        _origins(A=(0, 0), B=(30, 0)),
        dbu_um=1,
        grid_um=1,
        abutments=[Abutment("A", "B", "right", 0.5)],
    )
    assert _single(result).origins == _origins(A=(0, 0), B=(9, 0))


@pytest.mark.parametrize(
    "options",
    [
        {"alignments": [Alignment(("A", "B"), "y", "bottom")]},
        {"symmetry": [MIRROR]},
    ],
)
def test_off_grid_edges_do_not_pass_as_aligned(options):
    boxes = {"A": _box(8, 8, y0=0.25), "B": _box(8, 8, y0=0.75)}
    origins = _origins(A=(0, 0), B=(20, 0))
    for pinned in (set(), {"A", "B"}):
        result = solve_compaction(
            boxes, origins, dbu_um=1, grid_um=1, pinned=pinned, **options
        )
        assert (result.reason, result.candidates) == (INFEASIBLE, ())


def test_off_grid_edge_outside_the_outer_footprint_is_not_contained():
    boxes = {"ring": _box(10, 10, x0=0.75), "dev": _box(2, 2, x0=0.25)}
    with pytest.raises(ValueError, match="must be inside"):
        solve_compaction(
            boxes,
            _origins(ring=(0, 0), dev=(0, 0)),
            dbu_um=1,
            containments=[{"outer": "ring", "inner": "dev"}],
        )


def test_layout_plan_float_origins_are_on_grid():
    boxes = dict.fromkeys("AB", _box(0.1, 0.1))
    origins, warnings = _resolve_placement(
        [{"order": ["A", "B"], "align": "bottom", "spacing_um": 0.2}],
        [],
        boxes,
        set(boxes),
        {},
        grid_um=0.001,
    )
    assert not warnings and origins["B"]["x"] != 0.3  # float noise is present
    result = solve_compaction(boxes, origins, dbu_um=0.001, grid_um=0.001, pinned={"B"})
    assert _single(result).width_um == 0.2


@pytest.mark.parametrize(
    ("mode", "axis", "second", "moved"),
    [("left", "x", (30, 0), (0, 10)), ("bottom", "y", (0, 30), (10, 0))],
)
def test_alignment_needing_a_move_on_the_other_axis(mode, axis, second, moved):
    result = solve_compaction(
        dict.fromkeys("AB", _box(10, 10)),
        _origins(A=(0, 0), B=second),
        dbu_um=1,
        alignments=[Alignment(("A", "B"), axis, mode)],
    )
    candidate = _single(result)
    assert candidate.origins == _origins(A=(0, 0), B=moved)
    assert candidate.area_um2 == 200


def test_unmet_alignment_with_only_larger_solutions_is_already_tight():
    result = solve_compaction(
        dict.fromkeys("AB", _box(10, 10)),
        _origins(A=(0, 0), B=(1, 0)),
        dbu_um=1,
        alignments=[Alignment(("A", "B"), "x", "left")],
    )
    assert (result.reason, result.candidates) == (ALREADY_TIGHT, ())


@pytest.mark.parametrize("pinned", [{"A", "C"}, {"A", "B", "C"}])
def test_pair_separated_against_its_order_stays_apart_on_the_other_axis(pinned):
    boxes = {"A": _box(10, 10), "B": _box(2, 2), "C": _box(2, 2)}
    at = 10 if len(pinned) == 3 else 30
    result = solve_compaction(
        boxes,
        _origins(A=(0, 0), B=(at, 10), C=(0, 10)),
        dbu_um=1,
        pinned=pinned,
        order_y=["B", "A", "C"],
        alignments=[Alignment(("B", "C"), "y", "bottom")],
    )
    if len(pinned) == 3:
        assert result.reason == RIGID
        return
    candidate = _single(result)
    assert candidate.origins == _origins(A=(0, 0), B=(10, 10), C=(0, 10))
    assert candidate.width_um == 12


def test_footprint_may_cross_an_obstacle_to_the_narrower_side():
    result = _row(0, 40, pinned={"B"}, obstacles=[Obstacle(10, 0, 30, 10)])
    candidate = _single(result)
    assert candidate.origins == _origins(A=(30, 0), B=(40, 0))
    assert candidate.width_um == 20


def test_pinned_neighbour_keeps_a_footprint_beyond_the_obstacle():
    result = _row(0, 30, pinned={"A"}, obstacles=[Obstacle(12, 0, 14, 10, 1)])
    assert _single(result).origins == _origins(A=(0, 0), B=(14 + 1, 0))
