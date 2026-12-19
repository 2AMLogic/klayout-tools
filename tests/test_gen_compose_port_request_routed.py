"""A direction-only ``pins[].request`` on a port ``connectivity[]`` routes (#9629).

Split out of ``test_gen_compose_port_request.py`` to keep that file under the
per-file size limit; it shares that module's request builders and fixtures.
"""

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.gen_compose import GenComposeError, compose
from test_gen_compose_port_request import LI1, _digest, _request
from test_gen_compose_port_request import pdk_root as pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")


def _routed_request(tmp_path, pdk_root, pin, name="routed"):
    """Compose ``b1.P1`` -- ``b2.P2`` into one routed net ``A`` and promote
    ``pin`` (a ``pins[]`` entry on one of those two ports)."""
    request = _request(tmp_path, pdk_root, [pin], name=name)
    request["connectivity"] = [
        {
            "net": "A",
            "pins": [{"block": "b1", "port": "P1"}, {"block": "b2", "port": "P2"}],
        }
    ]
    request["routing"] = {"layer_role": "metal", "width_um": 0.17}
    return request


def _routed_pin(block, port, **request):
    pin = {"net": "A", "block": block, "port": port}
    return {**pin, "request": request} if request else pin


@pytest.mark.parametrize(
    ("block", "port", "direction", "inherited"),
    [
        # ``b1.P1`` is b1's west end, which reports west: stating north
        # replaces the inherited direction for the level above.
        ("b1", "P1", 90, 180),
        # ``b2.P2`` is the composed cell's east edge: restating what it
        # already faces is accepted too.
        ("b2", "P2", 0, 0),
    ],
)
def test_a_direction_only_request_is_accepted_on_a_connectivity_port(
    tmp_path, pdk_root, block, port, direction, inherited
):
    stated = compose(
        _routed_request(
            tmp_path, pdk_root, _routed_pin(block, port, direction_deg=direction)
        )
    )
    stated_digest = _digest(stated)
    bare = compose(_routed_request(tmp_path, pdk_root, _routed_pin(block, port)))

    # The net is still routed, and the promoted port reports the stated side
    # where the same composition without `request` reports the inherited one.
    assert stated["unrouted_nets"] == bare["unrouted_nets"] == []
    assert bare["ports"][0]["direction_deg"] == inherited
    assert stated["ports"][0]["direction_deg"] == direction
    assert stated["pins"][0]["requested"] == {"direction_deg": direction, "layer": LI1}
    achieved = stated["pins"][0]["achieved"]
    assert achieved["direction_deg"] == direction
    assert (achieved["x_um"], achieved["y_um"]) == (
        bare["ports"][0]["x_um"],
        bare["ports"][0]["y_um"],
    )
    assert stated["ports"][0]["achieved"] == achieved

    # No extra label and no extra geometry: the router's own label stays the
    # only one, so the stream is the one the bare composition writes.
    assert stated["pins"][0]["labelled"] is bare["pins"][0]["labelled"] is True
    assert stated_digest == _digest(bare)


def test_the_inward_guard_still_applies_on_a_connectivity_port(tmp_path, pdk_root):
    # ``b1.P1`` sits on b1's west edge: facing east points into b1 and across
    # the composed cell, a routed port or not.
    exc = _code_for(
        _routed_request(tmp_path, pdk_root, _routed_pin("b1", "P1", direction_deg=0))
    )
    assert exc.code == "port_request_direction_inward"


@pytest.mark.parametrize(
    "req",
    [
        {"x_um": 10.0},
        {"y_um": 0.3},
        {"layer_role": "metal"},
        {"x_um": 10.0, "direction_deg": 90},
        {"y_um": 0.3, "direction_deg": 90},
        {"layer_role": "metal", "direction_deg": 90},
        {"x_um": 10.0, "y_um": 0.3, "layer_role": "metal", "direction_deg": 90},
    ],
)
def test_a_coordinate_or_layer_request_is_still_refused_on_a_connectivity_port(
    tmp_path, pdk_root, req
):
    exc = _code_for(_routed_request(tmp_path, pdk_root, _routed_pin("b1", "P1", **req)))
    assert exc.code == "port_request_on_connectivity_port"
    assert "cannot move a routed port" in str(exc)


@pytest.mark.parametrize("req", [{"direction_deg": 45}, {"direction_deg": 90, "z": 1}])
def test_a_malformed_direction_request_is_invalid_on_a_connectivity_port(
    tmp_path, pdk_root, req
):
    exc = _code_for(_routed_request(tmp_path, pdk_root, _routed_pin("b1", "P1", **req)))
    assert exc.code == "port_request_invalid"


def _code_for(request):
    with pytest.raises(GenComposeError) as info:
        compose(request)
    return info.value
