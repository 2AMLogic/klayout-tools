"""Guard/collector rings of quarter-turned blocks (#11831).

A port's name keeps the generator's own side (``TAP_E``/``GAP_E``) while a
``rotate_90``/``rotate_270`` block carries it to another axis, so the ring
checks must judge a turned ring on its placed sides.
"""

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.gen_compose import compose
from klayout_tools.gen_compose_base import (
    ORIENTATIONS,
    _apply_orientation_um,
    orient_port,
    ring_side_as_generated,
    ring_side_as_placed,
)
from klayout_tools.gen_compose_routing import _ring_gap_ports, _ring_side_lines
from test_gen_compose import _DIFF_PAIR_GAP_E, _DIFF_PAIR_GAP_W, _gen_block
from test_gen_compose import pdk_root as pdk_root
from test_gen_compose_quarter_turns import (
    QUARTER_TURNS,
    _layer_region,
    _reason,
    _turn,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.mark.parametrize("orientation", sorted(ORIENTATIONS))
def test_ring_side_mapping_follows_the_side_axis(orientation):
    outward = {"E": (1, 0), "N": (0, 1), "W": (-1, 0), "S": (0, -1)}
    for side, vector in outward.items():
        placed = ring_side_as_placed(side, orientation)
        x, y = _apply_orientation_um(*vector, orientation)
        assert (placed in ("E", "W")) == (y == 0)
        if orientation in QUARTER_TURNS:
            assert outward[placed] == (x, y)
        else:
            assert placed == side  # mirrors / 180 keep the port name's side
        assert ring_side_as_generated(placed, orientation) == side


@pytest.mark.parametrize(
    "orientation,lines,gap_side",
    [
        ("none", {"E": 5.0, "W": -5.0, "N": 2.0, "S": -2.0}, "E"),
        ("rotate_90", {"N": 5.0, "S": -5.0, "W": -2.0, "E": 2.0}, "N"),
        ("rotate_270", {"S": -5.0, "N": 5.0, "E": 2.0, "W": -2.0}, "S"),
    ],
)
def test_ring_side_lines_of_a_turned_ring(orientation, lines, gap_side):
    ring = {
        "TAP_W": (-5.0, 0.0),
        "TAP_N": (0.0, 2.0),
        "TAP_S": (0.0, -2.0),
        "GAP_E": (5.0, 0.0),
    }
    block = {
        "orientation": orientation,
        "ports": {
            name: orient_port(
                {"name": name, "x_um": x, "y_um": y, "width_um": 1.0}, orientation
            )
            for name, (x, y) in ring.items()
        },
    }
    assert _ring_side_lines(block) == lines
    assert list(_ring_gap_ports(block)) == [gap_side]


# -- guard rings --------------------------------------------------------------


def _ringed_pair(tmp_path, pdk_root, orientation, a_params, b_params, name):
    """#434's two ringed pairs, a row wired drain to source, with the whole
    arrangement turned by ``orientation``. ``net.layer_role`` pins the route
    to the ring's own plane unless ``a_params`` is ``None``."""
    pinned = a_params is not None
    a = _gen_block(
        tmp_path,
        pdk_root,
        "diff_pair",
        f"a_{name}",
        mirror=True,
        splits=2,
        **(a_params or {}),
    )
    b = _gen_block(
        tmp_path, pdk_root, "diff_pair", f"b_{name}", mirror=False, splits=2, **b_params
    )
    # The unturned row: b sits 1um to the right of a.
    b_offset = (a["bbox_um"]["x1"] - b["bbox_um"]["x0"] + 1.0, 0.0)
    offsets = {"a": (0.0, 0.0), "b": b_offset}
    origins = {
        key: dict(zip("xy", _turn((round(x, 3), y), orientation), strict=True))
        for key, (x, y) in offsets.items()
    }
    net = {
        "net": "N1",
        "pins": [{"block": "a", "port": "M1_1_D"}, {"block": "b", "port": "Q1_1_S"}],
    }
    if pinned:
        net["layer_role"] = "metal"
    output = tmp_path / f"{name}.gds"
    report = compose(
        {
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "blocks": [
                {"id": key, "generator_report": gen, "orientation": orientation}
                for key, gen in (("a", a), ("b", b))
            ],
            "placement": {
                "strategy": "explicit",
                "order": ["a", "b"],
                "origins_um": origins,
            },
            "connectivity": [net],
            "pins": [{"net": "VSS", "block": "a", "port": _a_tap(a)}],
            "routing": {"layer_role": "metal", "width_um": 0.17},
            "options": {"cell_name": name, "output": str(output)},
        }
    )
    return a, report, output


def _a_tap(report):
    return next(p["name"] for p in report["ports"] if p["name"].startswith("TAP_"))


@pytest.mark.parametrize("orientation", ("none",) + QUARTER_TURNS)
def test_route_passes_through_the_turned_ring_opening(tmp_path, pdk_root, orientation):
    a, report, output = _ringed_pair(
        tmp_path, pdk_root, orientation, _DIFF_PAIR_GAP_E, _DIFF_PAIR_GAP_W, "gap"
    )
    assert report["unrouted_nets"] == [], _reason(report)
    # Reported names are the port's own, whatever side the turn moved it to.
    assert [p["name"] for p in report["ports"]] == ["VSS"]
    assert a["ports"][-1]["name"] == "GAP_E"

    # The drawn wire stays clear of block a's ring metal.
    layout = kdb.Layout()
    layout.read(str(output))
    top = layout.cell("gap")
    merged = _layer_region(layout, top, 67, 20).merged()
    offsets = {b["id"]: b["offset_um"] for b in report["blocks"]}

    def polygon_at(name):
        port = next(p for p in a["ports"] if p["name"] == name)
        x, y = _turn((port["x_um"], port["y_um"]), orientation)
        x, y = x + offsets["a"]["x"], y + offsets["a"]["y"]
        at = (round(x / layout.dbu), round(y / layout.dbu))
        return merged.interacting(
            kdb.Region(kdb.Box(at[0] - 1, at[1] - 1, at[0] + 1, at[1] + 1))
        )

    ring, drain = polygon_at("TAP_N"), polygon_at("M1_1_D")
    assert not ring.is_empty() and not drain.is_empty()
    assert (ring & drain).is_empty()


@pytest.mark.parametrize(
    "orientation,placed_side",
    [("none", "E"), ("rotate_90", "N"), ("rotate_270", "S")],
)
def test_route_across_turned_ring_metal_is_rejected(
    tmp_path, pdk_root, orientation, placed_side
):
    # The opening is cut on a's north side; the route still leaves east.
    wrong = dict(_DIFF_PAIR_GAP_E, ring_gap_side="N", ring_gap_offset_um=0.0)
    _a, report, _output = _ringed_pair(
        tmp_path, pdk_root, orientation, wrong, _DIFF_PAIR_GAP_W, "wrong"
    )
    assert report["unrouted_nets"] == ["N1"]
    reason = _reason(report)
    assert f"block 'a''s ring on its {placed_side} side" in reason
    assert "params.ring_gap_side: 'E'" in reason


@pytest.mark.parametrize("orientation", QUARTER_TURNS)
def test_closed_turned_ring_is_still_rejected(tmp_path, pdk_root, orientation):
    _a, report, _output = _ringed_pair(
        tmp_path, pdk_root, orientation, {}, {}, "closed"
    )
    assert report["unrouted_nets"] == ["N1"]
    assert "has a closed guard/collector ring" in _reason(report)


@pytest.mark.parametrize("orientation", ("none",) + QUARTER_TURNS)
def test_higher_plane_still_flies_over_a_turned_closed_ring(
    tmp_path, pdk_root, orientation
):
    # Unpinned (#1960 / #6912): the clearance test reads all four ring lines.
    _a, report, _output = _ringed_pair(
        tmp_path, pdk_root, orientation, None, {}, "over"
    )
    assert report["unrouted_nets"] == [], _reason(report)
