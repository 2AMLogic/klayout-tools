"""A ``generator_report`` port's ``direction_deg`` turns with its block however
the number is encoded (#11878): ``180`` and ``180.0`` are the same side.
"""

import json

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.gen_compose import compose
from klayout_tools.gen_compose_base import ORIENTATIONS, orient_port
from test_gen_compose import _gen_block
from test_gen_compose import pdk_root as pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")

CARDINALS = (0, 90, 180, 270)

#: Where ports stated facing ``CARDINALS`` face once their block is oriented.
FACING = {
    "none": (0, 90, 180, 270),
    "mirror_x": (180, 90, 0, 270),
    "mirror_y": (0, 270, 180, 90),
    "rotate_90": (90, 180, 270, 0),
    "rotate_180": (180, 270, 0, 90),
    "rotate_270": (270, 0, 90, 180),
}


@pytest.mark.parametrize("encode", [int, float])
@pytest.mark.parametrize("orientation", sorted(ORIENTATIONS))
def test_compose_reports_the_turned_direction_for_either_spelling(
    tmp_path, pdk_root, orientation, encode
):
    report = _gen_block(tmp_path, pdk_root, "resistor_strip", "r0")
    template = report["ports"][0]
    report["ports"] = [
        {**template, "name": f"P{angle}", "direction_deg": encode(angle)}
        for angle in CARDINALS
    ]
    response = compose(
        {
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "blocks": [
                {"id": "a", "generator_report": report, "orientation": orientation}
            ],
            "placement": {
                "strategy": "explicit",
                "order": ["a"],
                "origins_um": {"a": {"x": 0.0, "y": 0.0}},
            },
            "pins": [
                {"net": f"P{angle}", "block": "a", "port": f"P{angle}"}
                for angle in CARDINALS
            ],
            "options": {"output": str(tmp_path / "top.gds")},
        }
    )

    reported = [port["direction_deg"] for port in response["ports"]]
    # "none" turns nothing, so it hands each value back as it was spelled.
    spelled = encode if orientation == "none" else int
    # Compared as JSON text: `180 == 180.0` would hide a difference in spelling.
    assert json.dumps(reported) == json.dumps(
        [spelled(angle) for angle in FACING[orientation]]
    )


@pytest.mark.parametrize("orientation", sorted(ORIENTATIONS))
@pytest.mark.parametrize("direction", [90.5, 89.5, 45, 45.0, None])
def test_orient_port_leaves_a_non_cardinal_or_null_direction_as_stated(
    orientation, direction
):
    oriented = orient_port({"name": "D", "direction_deg": direction}, orientation)
    assert json.dumps(oriented["direction_deg"]) == json.dumps(direction)


@pytest.mark.parametrize("orientation", sorted(ORIENTATIONS))
def test_orient_port_adds_no_direction_to_a_port_that_states_none(orientation):
    assert "direction_deg" not in orient_port({"name": "D"}, orientation)
