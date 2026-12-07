"""MiM capacitor top-terminal escape geometry (issue #8914)."""

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import gen
from klayout_tools.gen import generate
from test_gen import (
    _SKY130_CAP_BOTTOM_PLATE_LAYER,
    _SKY130_CAP_TOP_VIA_METAL_LAYER,
)
from test_gen import pdk_root as pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.mark.parametrize(
    "params,port_names",
    [
        ({"num": 2}, ("C0_TOP", "C1_TOP")),
        ({"num": 3, "connect": "parallel"}, ("C_TOP",)),
        ({"num": 2, "connect": "parallel", "stack": 2}, ("C_MID",)),
    ],
    ids=["independent", "parallel", "stacked"],
)
def test_cap_array_sky130_top_escape_pad_is_one_micron_above_the_plate(
    tmp_path, pdk_root, params, port_names
):
    """Issue #8914: on every sky130 top-terminal escape path (independent
    units' `C<i>_TOP`, the shared bank's `C_TOP`, the stacked bank's `C_MID`)
    the reported port is the centre of the drawn met4 escape pad, and that
    pad's near edge is at least 1.0um above the met3 bottom plate's top edge.

    A via ladder centred on the port puts its 0.49um met3 pad 0.245um below
    it; the PDK deck's `capm.2b_a` wants that pad >= 1.2um from
    `(capm and met3).sized(0.14)`, which ends 0.36um under the plate's top
    edge. At the old 0.5um clearance the ladder was 0.825um away (the curated
    sky130 deck does not model `capm.*`, so `klt drc --deck sky130` was
    `clean`); at 1.0um it is 1.325um.
    """
    import klayout.db as kdb

    output = tmp_path / "cap_array_escape_clearance.gds"
    report = generate(
        {
            "generator": "cap_array",
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )

    layout = kdb.Layout()
    layout.read(str(output))
    dbu = layout.dbu
    top_cell = layout.top_cell()
    plate_top = (
        kdb.Region(
            top_cell.begin_shapes_rec(layout.layer(*_SKY130_CAP_BOTTOM_PLATE_LAYER))
        )
        .bbox()
        .top
    )
    met4 = kdb.Region(
        top_cell.begin_shapes_rec(layout.layer(*_SKY130_CAP_TOP_VIA_METAL_LAYER))
    )
    ports = {p["name"]: p for p in report["ports"]}
    assert set(port_names) <= set(ports), sorted(ports)

    for name in port_names:
        port = ports[name]
        half = round(port["width_um"] / 2.0 / dbu)
        cx, cy = round(port["x_um"] / dbu), round(port["y_um"] / dbu)
        pad = kdb.Box(cx - half, cy - half, cx + half, cy + half)
        # The drawn met4 covers the whole reported pad (1 dbu of slack for
        # the generator's grid snap of an off-grid centre).
        assert (kdb.Region(pad.enlarged(-1, -1)) - met4).is_empty(), (name, pad)
        assert pad.bottom - plate_top >= round(1.0 / dbu), (
            name,
            pad.bottom - plate_top,
        )


def test_cap_array_top_escape_clearance_floor_is_sky130_only():
    """Issue #8914: the escape-clearance floor is `max(generic, floor)` like
    every other `_PDK_CAP_GEOMETRY_MIN_UM` key -- only sky130 sets it, the
    other families keep the generic `CAP_TOP_ESCAPE_CLEARANCE_UM`, and a floor
    below the generic clearance changes nothing."""
    key = "cap_top_escape_clearance_min_um"
    assert gen._cap_geometry_min_um("sky130")[key] == 1.0
    for family in ("sg13g2", "sg13cmos5l", "gf180mcu"):
        assert gen._cap_geometry_min_um(family)[key] == 0.0

    # Escape pad centre: plate top (6.0) + clearance + half the 0.42um pad.
    generic = gen._cap_unit_layout(5.0, 5.0)["top_escape_xy"][1]
    assert generic == pytest.approx(6.0 + gen.CAP_TOP_ESCAPE_CLEARANCE_UM + 0.21)
    below = gen._cap_unit_layout(5.0, 5.0, top_escape_clearance_min_um=0.2)
    assert below["top_escape_xy"][1] == pytest.approx(generic)
    raised = gen._cap_unit_layout(5.0, 5.0, top_escape_clearance_min_um=1.0)
    assert raised["top_escape_xy"][1] == pytest.approx(6.0 + 1.0 + 0.21)
