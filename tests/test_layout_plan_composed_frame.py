"""``device_groups[].ports[]`` of the ``klt layout-plan-execute`` response, in
composed-cell coordinates (issue #11244).

A generated port's ``x_um``/``y_um`` are in its group's own cell; the response
moves each one by the group's ``orientation`` and ``offset_um`` exactly as
``compose()`` places the cell, so a caller driving its own router lands on
every ``nets[].pins[]`` ``{block, port}`` from the response alone. These
tests rebuild that expectation independently: from ``klt gen``'s own report
for the group's resolved params, and from the placed geometry in the stream.

Shares the inverter fixture of ``test_layout_plan_execute_placement_only.py``.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

import test_layout_plan_execute_placement_only
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.gen import generate
from klayout_tools.gen_compose_base import orient_port
from klayout_tools.layout_plan_composed_frame import composed_ports
from test_layout_plan_execute_placement_only import (
    _PLACEMENT_ONLY,
    _execute,
    _groups,
    _inverter_request,
    _orientations,
    _placed_trans,
    _port,
    _top,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")

# Re-bind the shared module's fixture/helper so pytest collects them here.
pdk_root = test_layout_plan_execute_placement_only.pdk_root


def test_device_groups_report_ports_in_composed_coordinates(tmp_path, pdk_root):
    request = _inverter_request(tmp_path, pdk_root, _PLACEMENT_ONLY)
    response = _execute(tmp_path, request)
    orientations = _orientations(request)
    pdk_spec = {"variant": "sky130A", "root": str(pdk_root)}

    for group_id, group in _groups(response).items():
        # The generator's own report for the very params the group resolved:
        # its ports are in the group's own cell, before orientation/offset.
        raw = generate(
            {
                "generator": group["generator"],
                "pdk": pdk_spec,
                "params": group["resolved_params"],
                "options": {
                    "cell_name": f"raw_{group_id}_0",
                    "output": str(tmp_path / f"raw_{group_id}.gds"),
                },
            }
        )
        assert {port["name"] for port in group["ports"]} == {
            port["name"] for port in raw["ports"]
        }
        offset = group["offset_um"]
        for reported, port in zip(group["ports"], raw["ports"], strict=True):
            oriented = orient_port(port, orientations[group_id])
            assert reported["x_um"] == pytest.approx(oriented["x_um"] + offset["x"])
            assert reported["y_um"] == pytest.approx(oriented["y_um"] + offset["y"])
            assert reported["layer"] == port["layer"]
            assert reported["width_um"] == port["width_um"]
            assert reported["direction_deg"] == oriented["direction_deg"]
            # Composed-cell coordinates: inside the group's composed bbox.
            bbox = group["bbox_um"]
            assert bbox["x0"] - 1e-9 <= reported["x_um"] <= bbox["x1"] + 1e-9
            assert bbox["y0"] - 1e-9 <= reported["y_um"] <= bbox["y1"] + 1e-9

    # The mirrored group's drain faces -x while the unmirrored one's faces
    # +x: the same generated cell, reported under its own orientation.
    groups = _groups(response)
    n_drain = _port(groups["n"], "U0_D")
    p_drain = _port(groups["p"], "U0_D")
    assert n_drain["direction_deg"] == 0
    assert p_drain["direction_deg"] == 180


def test_composed_ports_pass_through_what_has_no_position():
    # Nothing is invented for an entry that carries no placeable geometry:
    # a report entry that is not an object, or one without x_um/y_um, is
    # returned as it came, and never translated.
    port = {
        "name": "P",
        "x_um": 1.0,
        "y_um": 2.0,
        "layer": {"layer": 67, "datatype": 20},
    }
    assert composed_ports(
        [port, {"name": "Q"}, "junk"], "none", {"x": 10.0, "y": 0.5}
    ) == [
        {**port, "x_um": 11.0, "y_um": 2.5},
        {"name": "Q"},
        "junk",
    ]
    # The source entry is never mutated.
    assert port["x_um"] == 1.0


@pytest.mark.parametrize("p_orientation", [None, "mirror_y", "rotate_180"])
def test_reported_ports_follow_the_requested_orientation(
    tmp_path, pdk_root, p_orientation
):
    # Every reported port lies on its group's own placed geometry, whatever
    # the orientation: regenerate the cell, place it the way the response
    # says, and check each port position is inside the placed cell's bbox.
    request = _inverter_request(
        tmp_path, pdk_root, _PLACEMENT_ONLY, p_orientation=p_orientation
    )
    response = _execute(tmp_path, request)
    orientations = _orientations(request)
    assert orientations["p"] == (p_orientation or "none")
    for group_id, group in _groups(response).items():
        _, cell = _top(str(tmp_path / "work" / f"{group_id}.gds"))
        dbu = cell.layout().dbu
        placed = cell.bbox().transformed(
            _placed_trans(group, orientations[group_id], dbu)
        )
        for port in group["ports"]:
            assert placed.contains(
                kdb.Point(round(port["x_um"] / dbu), round(port["y_um"] / dbu))
            )
