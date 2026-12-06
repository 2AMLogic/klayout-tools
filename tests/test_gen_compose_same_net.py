"""Same-net leg spacing in ``klt gen-compose`` routing (issue #9156).

``SameNetLegLedger`` compares a candidate leg with the earlier legs of its
own net. The route-vs-route check skips those pairs -- an overlap inside one
net is the merge, not a short -- so a near miss between two of its legs
reached the composed stream as a notch every leg reported ``routed: true``
through. Pure ``klayout.db`` geometry, no PDK and no install: the end-to-end
case, through the plan executor and the emitted stream, is
``tests/test_layout_plan_execute_same_net_gap.py``.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.gen_compose_same_net import (
    SameNetLegLedger,
    _drawn_leg_parts,
    introduced_gap_um,
    leg_part_regions,
)

DBU = 0.001
MET1 = (34, 0)
MET2 = (36, 0)
RULE = (0.23, "metal1.space.1")


def _um(value: float) -> int:
    return round(value / DBU)


def _wire(*points: tuple[float, float], width: float = 0.23) -> kdb.Region:
    return kdb.Region(
        kdb.Path([kdb.Point(_um(x), _um(y)) for x, y in points], _um(width))
    )


def _box(x0: float, y0: float, x1: float, y1: float) -> kdb.Box:
    return kdb.Box(_um(x0), _um(y0), _um(x1), _um(y1))


def _spacing(layer):
    return RULE if layer == MET1 else None


def _ledger() -> SameNetLegLedger:
    return SameNetLegLedger(_spacing, DBU)


# #9156's two legs, at the coordinates the reduced plan draws them: the
# body-tie leg between two adjacent groups' TAP pads (a backbone jogged one
# route width below the row, with a pad-width stub box that ends at the jog's
# centreline) and a later feed leg taking the under-row detour lane one route
# width below that jog. The stub box is (0.42 - 0.23) / 2 = 0.095um wider
# than the backbone on each side, and its bottom edge sits the backbone's
# half width (0.115um) above the lane's top edge.
def _tap_leg() -> kdb.Region:
    region = _wire((13.61, 0.37), (13.61, -0.23), (19.33, -0.23), (19.33, 0.37))
    region.insert(_box(13.40, -0.23, 13.82, 0.37))
    region.insert(_box(19.12, -0.23, 19.54, 0.37))
    return region


def _lane_leg() -> kdb.Region:
    return _wire(
        (10.78, 1.22),
        (11.5, 1.22),
        (11.5, -0.46),
        (18.3, -0.46),
        (18.3, 5.23),
        (20.19, 5.23),
    )


def _deck_gaps(region: kdb.Region) -> list[int]:
    """What ``klt drc`` reports for a ``"space"`` rule: widths, in dbu."""
    return [pair.distance() for pair in region.merged().space_check(_um(0.23))]


def test_stub_overhang_over_an_under_lane_is_the_reported_notch():
    ledger = _ledger()
    assert ledger.verdict({MET1: _tap_leg()}) is None

    conflict = ledger.verdict({MET1: _lane_leg()})

    assert conflict is not None
    # The deck's own primitive finds the same gap on the same two legs.
    assert _deck_gaps(_tap_leg() + _lane_leg()) == [115]
    assert (
        "leaves a 0.115um gap against an earlier leg of this same net"
        in conflict.reason
    )
    assert "'metal1.space.1'" in conflict.reason
    assert "issue #9156" in conflict.reason
    # A higher plane can lift it: the climb must be attempted.
    assert conflict.climbable is True
    assert conflict.blocking_net is None


def test_the_verdict_does_not_depend_on_which_leg_came_first():
    lane_first = _ledger()
    lane_first.verdict({MET1: _lane_leg()})
    tap_conflict = lane_first.verdict({MET1: _tap_leg()})

    assert tap_conflict is not None
    assert tap_conflict.reason == _ledger_on(_tap_leg(), _lane_leg()).reason


def _ledger_on(first: kdb.Region, second: kdb.Region):
    ledger = _ledger()
    ledger.verdict({MET1: first})
    return ledger.verdict({MET1: second})


@pytest.mark.parametrize(
    "first, second",
    [
        pytest.param(
            _wire((0, 0), (0, -1.0)),
            _wire((0, -0.23), (3.0, -0.23)),
            id="T-junction",
        ),
        pytest.param(_wire((-5, 0), (5, 0)), _wire((0, -5), (0, 5)), id="X-crossing"),
        pytest.param(
            _wire((0, -0.23), (3, -0.23)),
            _wire((-5, -0.46), (5, -0.46)),
            id="touching-parallel-lanes",
        ),
        pytest.param(
            _wire((-5, -0.23), (-3, -0.23)),
            _wire((-5, 0.23), (-3, 0.23)),
            id="islands-exactly-one-rule-apart",
        ),
    ],
)
def test_merged_or_rule_clear_metal_is_not_a_gap(first, second):
    assert _ledger_on(first, second) is None


@pytest.mark.parametrize("gap, reported", [(0.229, "0.229um"), (0.115, "0.115um")])
def test_a_gap_between_two_islands_of_one_net_is_a_gap_too(gap, reported):
    """A notch test alone would pass both: these legs never touch."""
    conflict = _ledger_on(
        _wire((-5, -0.23), (-3, -0.23)),
        _wire((-5, -0.23 + 0.23 + gap), (-3, -0.23 + 0.23 + gap)),
    )

    assert conflict is not None
    assert f"leaves a {reported} gap against an earlier leg" in conflict.reason


def test_a_gap_the_candidate_carries_alone_is_not_introduced():
    """A U whose slot is narrower than the rule, overlapping the accepted
    metal: its slot is ``leg_pad_notch_conflict``'s to name, not this one's."""
    candidate = _wire((0.05, -2), (0.05, 2), (0.3, 2), (0.3, -2))
    assert min(_deck_gaps(candidate)) == 20

    assert _ledger_on(_wire((0, -2), (0, 2)), candidate) is None


def test_a_gap_the_accepted_metal_carries_alone_is_not_introduced_again():
    """The slot predates the candidate (it was reported when its own leg was
    the candidate); a leg that only touches the U's outside adds nothing."""
    accepted = _wire((0.0, -2), (0.0, 2), (0.25, 2), (0.25, -2))
    assert _deck_gaps(accepted) == [20]

    assert _ledger_on(accepted, _wire((-1, 0), (0, 0))) is None


def test_only_metal_on_the_candidates_own_layer_is_compared():
    ledger = _ledger()
    ledger.verdict({MET2: _tap_leg()})

    assert ledger.verdict({MET1: _lane_leg()}) is None


def test_a_layer_with_no_space_rule_keeps_the_overlap_only_checks():
    ledger = SameNetLegLedger(lambda layer: None, DBU)
    ledger.verdict({MET1: _tap_leg()})

    assert ledger.verdict({MET1: _lane_leg()}) is None


def test_introduced_gap_um_names_the_narrowest_added_gap():
    # The candidate touches the first accepted run and passes 0.07um under
    # the second: only that second gap is one the candidate introduces.
    accepted = _wire((-5, -0.23), (-3, -0.23)) | _wire((-2.9, 0.3), (-1, 0.3))
    candidate = _wire((-5, 0.0), (-1, 0.0))

    assert introduced_gap_um(accepted, candidate, _um(0.23), DBU) == pytest.approx(0.07)


def test_drawn_leg_parts_splits_a_plane_changing_leg_per_plane():
    routed = {"routed": True, "points_um": [(0, 0), (1, 1)]}
    changing = {
        "routed": True,
        "points_um": [(0, 0), (1, 1), (2, 2)],
        "segments": [
            {"points_um": [(0, 0), (1, 1)], "route_layer": MET1},
            {"points_um": [(1, 1), (2, 2)], "route_layer": MET2},
        ],
    }

    assert _drawn_leg_parts([routed, {"routed": False}, changing]) == [
        routed,
        *changing["segments"],
    ]


def test_leg_part_regions_reads_each_parts_own_plane_and_width():
    calls = []
    part = {
        "points_um": [(0, 0), (1, 1)],
        "via_drops": [{"drop": 1}],
        "stub_widen": [{"widen": 1}],
        "route_layer": MET2,
        "width_um": 0.28,
    }
    bare = {"points_um": [(2, 2), (3, 3)], "via_drops": [], "stub_widen": []}

    regions = leg_part_regions(
        part, lambda *args: calls.append(args) or {MET2: "region"}, MET1, 0.23
    )
    leg_part_regions(
        bare, lambda *args: calls.append(args) or {MET1: "region"}, MET1, 0.23
    )

    assert regions == {MET2: "region"}
    assert calls == [
        ([(0, 0), (1, 1)], 0.28, [{"drop": 1}], [{"widen": 1}], MET2),
        ([(2, 2), (3, 3)], 0.23, [], [], MET1),
    ]
