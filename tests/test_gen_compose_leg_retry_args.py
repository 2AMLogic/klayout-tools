"""What a bundle leg's default-plane attempt and its conflict retry are handed (#8953).

``route_bundle()`` routes a caller-named leg that stays on the net's plane and
an auto-selected pair through one shared attempt: a full ``route_two_pin()``
pass, the ``leg_conflict`` gate, and ``PlaneClimbContext.retry_rejected_leg()``
on a rejection. A leg's own effective width and caller waypoints must reach
the retry exactly as they reached the first pass -- a retry that fell back to
the net-level ``width_um`` or lost the detour would evaluate a different leg
than the one that was rejected. Both are recorded on the two calls, for each
of the two callers.

A satellite of ``test_gen_compose.py`` (the established
``test_gen_compose_*.py`` pattern): that file sits exactly at its
file-size-ratchet ceiling, so these regressions live here instead.
"""

import pytest

from klayout_tools import gen_compose, gen_compose_routing
from klayout_tools.gen_compose_plane_climb import PlaneClimbContext
from test_gen_compose import _make_install, _route_bundle_row_fixture


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root, "sky130A")
    return root


def _record_leg_routing_calls(monkeypatch, pins):
    attempts, retries = [], []
    real_route_two_pin = gen_compose_routing.route_two_pin
    real_retry_rejected_leg = PlaneClimbContext.retry_rejected_leg

    def _recording_route_two_pin(
        pin_a, pin_b, _blocks, _offsets, _placed, width_um, *args, **kwargs
    ):
        attempts.append(
            (
                frozenset((pin_a["block"], pin_b["block"])),
                width_um,
                kwargs.get("waypoints_um"),
            )
        )
        return real_route_two_pin(
            pin_a, pin_b, _blocks, _offsets, _placed, width_um, *args, **kwargs
        )

    def _recording_retry_rejected_leg(self, i, j, waypoints, width_um, *args, **kwargs):
        retries.append(
            (frozenset((pins[i]["block"], pins[j]["block"])), waypoints, width_um)
        )
        return real_retry_rejected_leg(self, i, j, waypoints, width_um, *args, **kwargs)

    monkeypatch.setattr(gen_compose_routing, "route_two_pin", _recording_route_two_pin)
    monkeypatch.setattr(
        PlaneClimbContext, "retry_rejected_leg", _recording_retry_rejected_leg
    )
    return attempts, retries


def test_route_bundle_width_only_explicit_leg_keeps_its_width_through_a_conflict_retry(
    tmp_path, pdk_root, monkeypatch
):
    _ids, blocks, offsets, placed, pins, route_layer, gate_x = (
        _route_bundle_row_fixture(tmp_path, pdk_root, 3)
    )
    b1_x, b3_x = gate_x("b1"), gate_x("b3")
    detour_y = 5.0
    leg_waypoints = [[b1_x, detour_y], [b3_x, detour_y]]
    net_width_um, leg_width_um = 0.42, 0.3

    def _reject_the_b1_b3_pair(points_um, via_drops=None, stub_widen=None, layer=None):
        endpoints = {round(points_um[0][0], 6), round(points_um[-1][0], 6)}
        if endpoints == {b1_x, b3_x}:
            return "simulated collision with an already-routed net"
        return None

    attempts, retries = _record_leg_routing_calls(monkeypatch, pins)

    result = gen_compose.route_bundle(
        pins,
        blocks,
        offsets,
        placed,
        net_width_um,
        route_layer,
        leg_conflict=_reject_the_b1_b3_pair,
        explicit_legs=[
            {
                "from_pin": {"block": "b1", "port": "U0_G"},
                "to_pin": {"block": "b3", "port": "U0_G"},
                "waypoints_um": leg_waypoints,
                "width_um": leg_width_um,
            }
        ],
    )

    named_pair = frozenset({"b1", "b3"})
    assert attempts == [
        (named_pair, leg_width_um, leg_waypoints),
        (frozenset({"b1", "b2"}), net_width_um, None),
        (frozenset({"b2", "b3"}), net_width_um, None),
    ]
    assert retries == [(named_pair, leg_waypoints, leg_width_um)]

    assert result["routed"] is True
    assert result["status"] == "routed"
    by_blocks = {
        frozenset(pin["block"] for pin in leg["pins"]): leg for leg in result["legs"]
    }
    rejected = by_blocks[named_pair]
    assert rejected["routed"] is False
    assert "simulated collision" in rejected["reason"]
    assert set(by_blocks) == {
        named_pair,
        frozenset({"b1", "b2"}),
        frozenset({"b2", "b3"}),
    }
    assert result["route_length_um"] == pytest.approx(
        sum(leg["route_length_um"] for leg in result["legs"] if leg["routed"])
    )


def test_route_bundle_automatic_leg_carries_the_net_waypoints_into_a_conflict_retry(
    tmp_path, pdk_root, monkeypatch
):
    _ids, blocks, offsets, placed, pins, route_layer, gate_x = (
        _route_bundle_row_fixture(tmp_path, pdk_root, 2)
    )
    net_waypoints = [[gate_x("b1"), 5.0], [gate_x("b2"), 5.0]]
    net_width_um = 0.42

    def _reject_every_leg(points_um, via_drops=None, stub_widen=None, layer=None):
        return "simulated collision with an already-routed net"

    attempts, retries = _record_leg_routing_calls(monkeypatch, pins)

    result = gen_compose.route_bundle(
        pins,
        blocks,
        offsets,
        placed,
        net_width_um,
        route_layer,
        leg_conflict=_reject_every_leg,
        waypoints_um=net_waypoints,
    )

    pair = frozenset({"b1", "b2"})
    assert attempts == [(pair, net_width_um, net_waypoints)]
    assert retries == [(pair, net_waypoints, net_width_um)]
    assert result["routed"] is False
    assert result["status"] == "unrouted"
    assert [leg["routed"] for leg in result["legs"]] == [False]
    assert "simulated collision" in result["legs"][0]["reason"]


def test_route_bundle_attempts_an_explicit_leg_whose_pins_are_already_joined(
    tmp_path, pdk_root, monkeypatch
):
    _ids, blocks, offsets, placed, pins, route_layer, _gate_x = (
        _route_bundle_row_fixture(tmp_path, pdk_root, 3)
    )

    def _leg(a, b):
        return {
            "from_pin": {"block": a, "port": "U0_G"},
            "to_pin": {"block": b, "port": "U0_G"},
        }

    attempts, _retries = _record_leg_routing_calls(monkeypatch, pins)

    result = gen_compose.route_bundle(
        pins,
        blocks,
        offsets,
        placed,
        0.42,
        route_layer,
        explicit_legs=[_leg("b1", "b3"), _leg("b1", "b2"), _leg("b2", "b3")],
    )

    assert [pair for pair, _, _ in attempts] == [
        frozenset({"b1", "b3"}),
        frozenset({"b1", "b2"}),
        frozenset({"b2", "b3"}),
    ]
    assert [leg["routed"] for leg in result["legs"]] == [True, True, True]
    assert result["routed"] is True
    assert result["status"] == "routed"
    assert result["route_length_um"] == pytest.approx(
        sum(leg["route_length_um"] for leg in result["legs"])
    )
