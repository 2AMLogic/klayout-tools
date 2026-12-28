"""Net-contact backstop for ``klt gen-compose`` (issue #9605).

``compose()``'s route-vs-route check only sees what each routing path
registers in ``accepted_route_regions``. :func:`net_contact_warnings` compares
the final ``routed_geometry`` per declared net instead, so two distinct nets
whose drawn metal meets are reported whichever path drew either leg.

The unit tests build ``routed_geometry`` directly -- no routing at all -- so
the contact the per-leg check never registered is exactly what they feed in.
The ``compose()`` tests blind the registration (``leg_part_regions`` returning
nothing: a path that draws metal without registering it) and need the
backstop to be what notices.
"""

from __future__ import annotations

from functools import partial

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import gen_compose
from klayout_tools import gen_compose_landing_pads as pads
from klayout_tools.gen_compose import compose
from klayout_tools.gen_compose_net_contact import (
    leg_regions,
    net_contact_warnings,
    net_pin_sets,
)
from klayout_tools.gen_compose_routing import drawn_leg_footprint_region
from test_gen_compose import _crossing_routes_fixture
from test_gen_compose import pdk_root as pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")

DBU = 0.001
MET1 = (34, 0)
MET2 = (36, 0)


def _regions_for(points, width, drops, stub_widen, layer):
    """The shape of ``compose()``'s own ``_leg_regions`` -- one drawn footprint
    on the entry's own layer -- without the PDK-derived pad sizing."""
    return {layer: drawn_leg_footprint_region(points, width, drops, stub_widen, DBU)}


def _route(net, *points, layer=MET1, width=0.2):
    return {
        "net": net,
        "points_um": list(points),
        "width_um": width,
        "via_drops": [],
        "stub_widen": [],
        "route_layer": layer,
        "label_layer": None,
        "label": False,
    }


def _warn(routes, net_pins=None, regions_for=_regions_for):
    return net_contact_warnings(routes, net_pins or {}, regions_for, DBU)


def _pins(*pins):
    return frozenset(pins)


# --------------------------------------------------------------------------- #
# Unit: the pairwise decision, on hand-built routed_geometry
# --------------------------------------------------------------------------- #


def test_two_nets_crossing_on_one_layer_warn_naming_both_nets_layer_and_site():
    routes = [
        _route("NET_H", (0.0, 5.0), (10.0, 5.0)),
        _route("NET_V", (4.0, 0.0), (4.0, 10.0)),
    ]

    (warning,) = _warn(routes)

    assert "'NET_H'" in warning and "'NET_V'" in warning
    assert "34/0" in warning
    # The crossing is at (4, 5); the reported site is that spot, not a backbone end.
    assert "(4.000, 5.000)" in warning
    assert "short" in warning


def test_the_earlier_net_is_named_first_whichever_pair_order_the_sweep_finds():
    routes = [
        _route("LATE_LEFT", (0.0, 0.0), (0.0, 10.0)),
        _route("EARLY_RIGHT", (-5.0, 5.0), (5.0, 5.0)),
    ]

    (warning,) = _warn(routes)
    assert warning.index("'LATE_LEFT'") < warning.index("'EARLY_RIGHT'")


def test_butt_ended_wires_that_only_share_an_edge_still_warn():
    # Zero-area contact: A ends exactly where B begins. Two shapes sharing an
    # edge merge into one polygon in the GDS, so `klt extract` reads one node.
    routes = [
        _route("NET_A", (0.0, 0.0), (5.0, 0.0)),
        _route("NET_B", (5.0, 0.0), (10.0, 0.0)),
    ]

    (warning,) = _warn(routes)
    assert "'NET_A'" in warning and "'NET_B'" in warning
    assert "(5.000, 0.000)" in warning


def test_a_corner_only_touch_warns():
    routes = [
        _route("NET_A", (0.0, 0.0), (5.0, 0.0), width=0.2),
        _route("NET_B", (5.1, 0.1), (5.1, 5.0), width=0.2),
    ]
    # A's box is x 0..5, y -0.1..0.1; B's is x 5.0..5.2, y 0.1..5.0 -> one corner.
    assert len(_warn(routes)) == 1


def test_a_positive_gap_is_the_spacing_rules_business_not_a_short():
    routes = [
        _route("NET_A", (0.0, 0.0), (5.0, 0.0)),
        _route("NET_B", (5.001, 0.0), (10.0, 0.0)),  # one dbu clear
    ]

    assert _warn(routes) == []


def test_nets_sharing_a_literal_pin_are_exempt():
    routes = [
        _route("NET_H", (0.0, 5.0), (10.0, 5.0)),
        _route("NET_V", (4.0, 0.0), (4.0, 10.0)),
    ]
    shared = {
        "NET_H": _pins(("a", "P1"), ("b", "P1")),
        "NET_V": _pins(("b", "P1"), ("c", "P1")),
    }
    disjoint = {
        "NET_H": _pins(("a", "P1"), ("b", "P1")),
        "NET_V": _pins(("c", "P1"), ("d", "P1")),
    }

    assert _warn(routes, shared) == []
    assert len(_warn(routes, disjoint)) == 1


def test_one_nets_own_legs_overlapping_is_the_merge_not_a_short():
    routes = [
        _route("NET_H", (0.0, 5.0), (10.0, 5.0)),
        _route("NET_H", (4.0, 0.0), (4.0, 10.0)),
    ]

    assert _warn(routes) == []


def test_nets_on_different_layers_with_no_via_do_not_warn():
    routes = [
        _route("NET_H", (0.0, 5.0), (10.0, 5.0), layer=MET1),
        _route("NET_V", (4.0, 0.0), (4.0, 10.0), layer=MET2),
    ]

    assert _warn(routes) == []


def test_a_net_on_two_layers_warns_only_where_another_net_meets_it():
    routes = [
        _route("NET_H", (0.0, 5.0), (10.0, 5.0), layer=MET1),
        _route("NET_H", (0.0, 8.0), (10.0, 8.0), layer=MET2),
        _route("NET_V", (4.0, 0.0), (4.0, 6.0), layer=MET1),  # meets MET1 only
    ]

    (warning,) = _warn(routes)
    assert "34/0" in warning and "36/0" not in warning


def test_a_pad_on_a_layer_other_than_the_routes_own_is_compared_there():
    # The case the per-leg check had to learn path by path (#1913): a via
    # ladder's intermediate pad lands on a plane neither net's own route names.
    pad = kdb.Region(kdb.Box(3900, 4900, 4100, 5100))  # 0.2um square at (4, 5)

    def regions_for(points, width, drops, stub_widen, layer):
        regions = _regions_for(points, width, drops, stub_widen, layer)
        if drops:
            regions[MET2] = pad
        return regions

    ladder = _route("NET_V", (4.0, 0.0), (4.0, 5.0), layer=MET1)
    ladder["via_drops"] = [{"x_um": 4.0, "y_um": 5.0}]
    routes = [ladder, _route("NET_H", (0.0, 5.0), (10.0, 5.0), layer=MET2)]

    (warning,) = _warn(routes, regions_for=regions_for)
    assert "36/0" in warning and "'NET_V'" in warning and "'NET_H'" in warning


def test_one_warning_per_net_pair_and_layer_however_many_places_they_meet():
    routes = [
        _route("NET_H", (0.0, 5.0), (10.0, 5.0)),
        _route("NET_V", (2.0, 0.0), (2.0, 10.0)),
        _route("NET_V", (8.0, 0.0), (8.0, 10.0)),
    ]

    assert len(_warn(routes)) == 1


def test_warnings_are_ordered_by_layer_then_first_appearance():
    routes = [
        _route("A", (0.0, 0.0), (10.0, 0.0), layer=MET2),
        _route("B", (5.0, -5.0), (5.0, 5.0), layer=MET2),
        _route("C", (0.0, 20.0), (10.0, 20.0), layer=MET1),
        _route("D", (5.0, 15.0), (5.0, 25.0), layer=MET1),
    ]

    first, second = _warn(routes)
    assert "34/0" in first and "'C'" in first and "'D'" in first
    assert "36/0" in second and "'A'" in second and "'B'" in second


def test_an_entry_under_two_points_draws_nothing_and_never_warns():
    routes = [
        _route("NET_H", (0.0, 5.0), (10.0, 5.0)),
        _route("NET_V", (4.0, 5.0)),
    ]

    assert _warn(routes) == []


def test_no_routes_and_clean_routes_are_quiet():
    assert _warn([]) == []
    assert (
        _warn(
            [_route("A", (0.0, 0.0), (1.0, 0.0)), _route("B", (0.0, 2.0), (1.0, 2.0))]
        )
        == []
    )


def test_net_pin_sets_unions_the_entries_of_one_net_label():
    connectivity = [
        {
            "net": "N",
            "pins": [{"block": "a", "port": "P1"}, {"block": "b", "port": "P1"}],
        },
        {"net": "M", "pins": [{"block": "c", "port": "P1"}]},
        {"net": "N", "pins": [{"block": "d", "port": "P2"}]},
    ]

    assert net_pin_sets(connectivity) == {
        "N": _pins(("a", "P1"), ("b", "P1"), ("d", "P2")),
        "M": _pins(("c", "P1")),
    }


# --------------------------------------------------------------------------- #
# leg_regions(): the one footprint builder the check, the registration and the
# backstop share (hoisted verbatim from compose()'s _leg_regions closure)
# --------------------------------------------------------------------------- #

SKY_M1, SKY_M2, SKY_VIA1 = (68, 20), (69, 20), (68, 44)


def _ladder_drop(x_um, y_um):
    return {
        "x_um": x_um,
        "y_um": y_um,
        "via_layer": SKY_VIA1,
        "landing_layers": (SKY_M1, SKY_M2),
        "block_id": "a",
    }


def _sky_regions_for():
    side_for_pair = pads._make_landing_pad_side_um("sky130A")
    return partial(leg_regions, dbu=DBU, side_for_pair=side_for_pair)


def test_leg_regions_keys_a_ladders_pad_on_the_other_plane_under_its_own_layer():
    regions = _sky_regions_for()(
        [(0.0, 5.0), (4.0, 5.0)], 0.3, [_ladder_drop(4.0, 5.0)], [], SKY_M2
    )

    assert set(regions) == {SKY_M2, SKY_M1}
    # The route layer carries the backbone *and* its own pad; the other plane
    # carries just the pad, centred on the drop.
    assert regions[SKY_M2].bbox().left == 0
    pad = regions[SKY_M1].bbox()
    assert ((pad.left + pad.right) / 2, (pad.bottom + pad.top) / 2) == (4000, 5000)
    assert pad.width() * DBU >= 0.3  # a landing pad, not the 0.3um backbone


def test_backstop_catches_a_ladder_pad_meeting_another_net_on_a_third_plane():
    # NET_V routes on met2 and ladders down to met1 at (4, 5); NET_H runs on
    # met1 straight through that spot. Neither net's own *route* layer pair
    # overlaps -- only the ladder's met1 pad does (#1913's shape).
    ladder = _route("NET_V", (4.0, 0.0), (4.0, 5.0), layer=SKY_M2, width=0.3)
    ladder["via_drops"] = [_ladder_drop(4.0, 5.0)]
    routes = [ladder, _route("NET_H", (0.0, 5.0), (10.0, 5.0), layer=SKY_M1, width=0.3)]

    (warning,) = net_contact_warnings(routes, {}, _sky_regions_for(), DBU)

    assert "68/20" in warning and "69/20" not in warning
    assert "'NET_V'" in warning and "'NET_H'" in warning
    assert "(4.000, 5.000)" in warning


# --------------------------------------------------------------------------- #
# compose(): the backstop is what notices when the per-leg registration cannot
# --------------------------------------------------------------------------- #


def _compose_crossing(tmp_path, pdk_root, name):
    request = _crossing_routes_fixture(tmp_path, pdk_root)
    request["options"] = {"cell_name": name, "output": str(tmp_path / f"{name}.gds")}
    return compose(request)


def test_compose_warns_when_a_path_draws_metal_it_never_registered(
    tmp_path, pdk_root, monkeypatch
):
    # NET_H and NET_V are forced to cross at (16, ~15.21). The per-leg check
    # normally refuses NET_V (tests/test_gen_compose.py, #1057); with
    # registration blinded -- a path that draws without registering -- both nets
    # compose `routed: true`, exactly the silent short this backstop reports.
    monkeypatch.setattr(gen_compose, "leg_part_regions", lambda *a, **k: {})

    report = _compose_crossing(tmp_path, pdk_root, "blind")

    assert [net["routed"] for net in report["nets"]] == [True, True]
    assert report["unrouted_nets"] == []
    (warning,) = report["warnings"]
    assert "'NET_H'" in warning and "'NET_V'" in warning
    assert "67/20" in warning
    assert "(16.000," in warning


def test_compose_adds_no_warning_when_the_per_leg_check_already_refused(
    tmp_path, pdk_root
):
    # The per-leg check stays the gate: NET_V is refused, never drawn, so there
    # is no contact left to report -- and no double report of a refused net.
    report = _compose_crossing(tmp_path, pdk_root, "gated")

    assert report["unrouted_nets"] == ["NET_V"]
    assert report["warnings"] == []


def test_compose_exempts_distinct_nets_that_share_a_pin_even_when_blinded(
    tmp_path, pdk_root, monkeypatch
):
    # NET_V starts at NET_H's own west pin, so the two backbones converge on a
    # pin they share: the caller's intended merge, not a short.
    monkeypatch.setattr(gen_compose, "leg_part_regions", lambda *a, **k: {})
    request = _crossing_routes_fixture(tmp_path, pdk_root)
    request["connectivity"][1] = {
        "net": "NET_V",
        "pins": [{"block": "bw", "port": "P2"}, {"block": "bs", "port": "P1"}],
    }
    request["options"] = {"cell_name": "shared", "output": str(tmp_path / "shared.gds")}

    report = compose(request)

    assert [net["routed"] for net in report["nets"]] == [True, True]
    assert report["warnings"] == []

    # Without the exemption the same drawn geometry is a reported contact, so
    # the assertion above is the exemption working, not two nets that never met.
    monkeypatch.setattr(gen_compose, "net_pin_sets", lambda connectivity: {})
    request["options"] = {"cell_name": "unshared", "output": str(tmp_path / "u.gds")}
    # Blinding the pin sets also drops every net's own pins, which the
    # route-vs-block pass (#9621) reads, so pick out the route-vs-route entry.
    (warning,) = [w for w in compose(request)["warnings"] if "'NET_H' and 'NET_V'" in w]
    assert "67/20" in warning
