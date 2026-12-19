"""Same-net leg spacing in ``klt gen-compose`` routing (issue #9156).

``SameNetLegLedger`` compares a candidate leg with the earlier accepted legs of
its own net. The route-vs-route check skips those pairs -- an overlap inside
one net is the merge, not a short -- so a near miss between two of its legs
reached the composed stream as a notch every leg reported ``routed: true``
through. Covers both pure ``klayout.db`` ledger geometry and ``compose()``
regressions verifying rejected candidate attempts never leave phantom metal in
the ledger; the plan-executor end-to-end case is
``tests/test_layout_plan_execute_same_net_gap.py``.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.drc import run_drc
from klayout_tools.gen_compose import compose
from klayout_tools.gen_compose_plane_climb import PlaneClimbContext
from klayout_tools.gen_compose_same_net import (
    SameNetLegLedger,
    _drawn_leg_parts,
    introduced_gap_um,
    leg_part_regions,
)
from test_gen_compose import (
    _drain_bus_request,
    _gate_net_crossing_plane_change,
)
from test_gen_compose import (
    pdk_root as pdk_root,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")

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
    # verdict() is pure: probing a candidate does not commit it to the ledger.
    assert ledger.verdict({MET1: _tap_leg()}) is None
    assert ledger.verdict({MET1: _lane_leg()}) is None

    ledger.record({MET1: _tap_leg()})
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
    lane_first.record({MET1: _lane_leg()})
    tap_conflict = lane_first.verdict({MET1: _tap_leg()})

    assert tap_conflict is not None
    assert tap_conflict.reason == _ledger_on(_tap_leg(), _lane_leg()).reason


def _ledger_on(first: kdb.Region, second: kdb.Region):
    ledger = _ledger()
    ledger.record({MET1: first})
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
    ledger.record({MET2: _tap_leg()})

    assert ledger.verdict({MET1: _lane_leg()}) is None


def test_a_layer_with_no_space_rule_keeps_the_overlap_only_checks():
    ledger = SameNetLegLedger(lambda layer: None, DBU)
    ledger.record({MET1: _tap_leg()})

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


def test_leg_recorder_commits_accepted_segments_and_ignores_rejected_legs():
    ledger = SameNetLegLedger(
        lambda layer: RULE if layer in (MET1, MET2) else None, DBU
    )
    record_leg = ledger.leg_recorder(
        lambda pts, width, _drops, _widen, layer: {layer: _wire(*pts, width=width)},
        MET1,
        0.23,
    )

    record_leg({"routed": False, "points_um": [(0.0, 0.0), (2.0, 0.0)]})
    assert ledger.verdict({MET1: _wire((0.0, 0.35), (2.0, 0.35))}) is None

    record_leg(
        {
            "routed": True,
            "segments": [
                {
                    "points_um": [(0.0, 0.0), (2.0, 0.0)],
                    "via_drops": [],
                    "stub_widen": [],
                    "route_layer": MET1,
                    "width_um": 0.23,
                },
                {
                    "points_um": [(2.0, 0.0), (4.0, 0.0)],
                    "via_drops": [],
                    "stub_widen": [],
                    "route_layer": MET2,
                    "width_um": 0.23,
                },
            ],
        }
    )
    assert ledger.verdict({MET1: _wire((0.0, 0.35), (2.0, 0.35))}) is not None
    assert ledger.verdict({MET2: _wire((2.0, 0.35), (4.0, 0.35))}) is not None


@pytest.mark.parametrize(
    ("glink_role", "first_routed", "second_routed"),
    [
        # GLINK on met2 rejects leg 0's second segment after segment 0 passed
        # _leg_conflict on met1 at y=2.5; un-drawn segment 0 must not poison leg 1.
        ("metal3", False, True),
        # With GLINK staying on li1, leg 0 draws segment 0 on met1 at y=2.5 and
        # leg 1 (0.08um above it) is declined by the committed ledger.
        (None, True, False),
    ],
)
def test_rejected_plane_changing_leg_does_not_poison_later_same_net_leg(
    tmp_path, pdk_root, glink_role, first_routed, second_routed
):
    output = tmp_path / "plane_change_phantom.gds"
    request = _drain_bus_request(tmp_path, pdk_root, output, "plane_change_phantom")
    dbus = request["connectivity"][0]
    dbus["legs"] = [
        {
            "from_pin": {"block": "u1", "port": "U0_D"},
            "to_pin": {"block": "u2", "port": "U0_D"},
            "layer_role": "metal2",
            "waypoints_um": [
                [6.0, 2.5],
                [7.0, 2.5, "metal3"],
                [10.3, 2.5],
                [10.3, 0.21],
            ],
        },
        {
            "from_pin": {"block": "u0", "port": "U0_D"},
            "to_pin": {"block": "u1", "port": "U0_D"},
            "layer_role": "metal2",
            "waypoints_um": [[1.5, 2.75], [7.0, 2.75], [7.0, 2.0], [5.5, 2.0]],
        },
    ]
    request["connectivity"] = [_gate_net_crossing_plane_change(glink_role), dbus]

    report = compose(request)
    dbus_legs = report["nets"][1]["legs"]

    assert dbus_legs[0]["routed"] is first_routed
    assert dbus_legs[1]["routed"] is second_routed
    if not first_routed:
        assert "crosses already-routed net 'GLINK'" in dbus_legs[0]["reason"]
    if not second_routed:
        expected = (
            "leaves a 0.08um gap against an earlier leg of this same net "
            "on layer (68, 20)"
        )
        assert expected in dbus_legs[1]["reason"]
    assert run_drc(str(output), "sky130")["status"] == "clean"


def test_rejected_plane_climb_landing_does_not_pollute_same_net_ledger(
    tmp_path, pdk_root, monkeypatch
):
    """When ``PlaneClimbContext._attempt_on`` runs ``route_two_pin`` on met1
    (invoking ``leg_conflict`` inside ``_channel_track_retry``) and then rejects
    met1 via ``_landings_clear``, the discarded met1 backbone must never enter
    ``SameNetLegLedger._accepted`` or block a subsequent met1 leg of the net."""
    met1 = (68, 20)
    orig_landings_clear = PlaneClimbContext._landings_clear
    orig_verdict = SameNetLegLedger.verdict
    met1_probe_seen = False
    accepted_on_met1_reject: list[bool] = []
    ledgers: list[SameNetLegLedger] = []
    orig_init = SameNetLegLedger.__init__

    def spy_init(self, *args, **kwargs):
        orig_init(self, *args, **kwargs)
        ledgers.append(self)

    def spy_verdict(self, layer_regions):
        nonlocal met1_probe_seen
        if met1 in layer_regions and (69, 20) not in layer_regions:
            met1_probe_seen = True
        return orig_verdict(self, layer_regions)

    def reject_met1_landing(self, drops, plane):
        if plane == met1:
            accepted_on_met1_reject.append(met1 in ledgers[-1]._accepted)
            return False
        return orig_landings_clear(self, drops, plane)

    monkeypatch.setattr(SameNetLegLedger, "__init__", spy_init)
    monkeypatch.setattr(SameNetLegLedger, "verdict", spy_verdict)
    monkeypatch.setattr(PlaneClimbContext, "_landings_clear", reject_met1_landing)

    output = tmp_path / "climb_phantom.gds"
    request = _drain_bus_request(tmp_path, pdk_root, output, "climb_phantom")
    # OBST spans y=-0.8..30 on li1 at x=2.5, exhausting u0.U0_G -> u1.U0_G's li1
    # channel tracks so leg 0 climbs: met1 runs route_two_pin (calling verdict()
    # on its y_top=1.985um jog) and is then rejected by _landings_clear, landing
    # on met2. Leg 1 then routes on met1 with y_bot=2.065um (0.08um above the
    # discarded met1 jog) and must succeed cleanly.
    request["connectivity"] = [
        {
            "net": "OBST",
            "pins": [
                {"block": "u0", "port": "U0_S"},
                {"block": "u1", "port": "U0_S"},
            ],
            "waypoints_um": [
                [-0.8, -0.8],
                [2.5, -0.8],
                [2.5, 30.0],
                [3.5, 30.0],
                [3.5, 0.21],
            ],
        },
        {
            "net": "GBUS",
            "pins": [
                {"block": "u0", "port": "U0_G"},
                {"block": "u1", "port": "U0_G"},
                {"block": "u2", "port": "U0_G"},
            ],
            "legs": [
                {
                    "from_pin": {"block": "u0", "port": "U0_G"},
                    "to_pin": {"block": "u1", "port": "U0_G"},
                },
                {
                    "from_pin": {"block": "u1", "port": "U0_G"},
                    "to_pin": {"block": "u2", "port": "U0_G"},
                    "layer_role": "metal2",
                    "waypoints_um": [[4.93, 3.0], [2.0, 3.0], [2.0, 2.15], [9.3, 2.15]],
                },
            ],
        },
    ]

    report = compose(request)
    gbus = report["nets"][1]

    assert met1_probe_seen is True
    assert accepted_on_met1_reject == [False]
    assert [leg["routed"] for leg in gbus["legs"]] == [True, True]
    assert run_drc(str(output), "sky130")["status"] == "clean"
