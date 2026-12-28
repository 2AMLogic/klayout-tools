"""Non-rectangular pins (issue #10897) under pin access through the obstruction
(issue #10902) and antenna areas (issue #11330): ``coarse`` mode's openings and
own-layer subtraction, ``obs_covering_layers`` and the traced metal area all
follow the drawn outline, never its bounding box.

The fabricated install and stacked default layout are
``tests/test_lef_abstract_obs_access.py``'s."""

from __future__ import annotations

import klayout.db as kdb
import pytest

import test_lef_abstract_obs_access as base
from helpers.lef_antenna_fixtures import DIFF as ANTENNA_DIFF
from helpers.lef_antenna_fixtures import (
    IN_GATE,
    IN_LI1,
    IN_PIN,
    LI1,
    LICON1,
    MCON,
    MET1,
    POLY,
    _assert_block,
    _Block,
    _descriptor,
    _pin,
)
from helpers.lef_antenna_fixtures import _run as _run_antenna
from klayout_tools.lef_abstract_obs_access import (
    pin_access_openings,
    report_obs_coverage,
)

#: A 45-degree right triangle: no exact rectangular decomposition, and half of
#: its (1, 2) - (3, 4) bounding box is not metal. The label sits inside it.
_TRIANGLE = [(1.0, 2.0), (3.0, 2.0), (1.0, 4.0)]
_TRIANGLE_PIN = {"name": "A", "layer": list(base.MET1_NET), "x": 1.5, "y": 2.5}
_CORNERS = {pair: base._STACKED[pair] for pair in (base.MET2_NET, base.MET3_NET)}


def _poly(points: list[tuple[float, float]]) -> kdb.Polygon:
    return kdb.Polygon([kdb.Point(round(x * 1000), round(y * 1000)) for x, y in points])


def _region(points: list[tuple[float, float]]) -> kdb.Region:
    return kdb.Region(_poly(points))


def _triangle_layout(*extra: tuple) -> kdb.Layout:
    drawn = {pair: list(boxes) for pair, boxes in _CORNERS.items()}
    for pair, box in extra:
        drawn.setdefault(pair, []).append(box)
    layout = base._layout(drawn)
    layout.top_cell().shapes(layout.layer(*base.MET1_NET)).insert(_poly(_TRIANGLE))
    return layout


# --------------------------------------------------------------------------- #
# coarse mode
# --------------------------------------------------------------------------- #


def test_coarse_keeps_a_sloped_pins_empty_bbox_half_obstructed(tmp_path, monkeypatch):
    report = base._run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=_triangle_layout(),
        descriptor=base._descriptor([_TRIANGLE_PIN]),
    )

    assert report["self_check"]["status"] == "pass"
    assert base._pin(report)["rects_um"] == []
    assert len(base._pin(report)["polygons_um"]) == 1
    obs = base._obs_regions(report["_lef_text"])
    # Own layer: the other half of the bounding rectangle, and no ring of OBS
    # around the PORT.
    assert base._same(obs["met1"], _region([(3.0, 2.0), (3.0, 4.0), (1.0, 4.0)]))
    # met2: the outline itself grown by 0.40 um, not its bounding box.
    window = [(0.6, 1.6), (3.4, 1.6), (3.4, 2.4), (1.4, 4.4), (0.6, 4.4)]
    assert base._same(base._opening(report["_lef_text"], "met2"), _region(window))
    # met3, the top layer: grown by 0.60 um, then swept to the bottom edge.
    slot = [(0.4, 0.0), (3.6, 0.0), (3.6, 2.6), (1.6, 4.6), (0.4, 4.6)]
    assert base._same(base._opening(report["_lef_text"], "met3"), _region(slot))
    assert base._pin(report)["obs_covering_layers"] == []
    assert base._pin_warnings(report) == []


def test_coarse_keeps_a_dumbbell_pins_notch_obstructed(tmp_path, monkeypatch):
    strap = [(1.0, 2.0, 2.0, 3.0), (8.0, 2.0, 9.0, 3.0), (2.0, 2.34, 8.0, 2.66)]
    metal = kdb.Region()
    for box in strap:
        metal.insert(base._box_um(*box))
    metal.merge()
    layout = base._layout(_CORNERS)
    layout.top_cell().shapes(layout.layer(*base.MET1_NET)).insert(metal)
    report = base._run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=layout,
        descriptor=base._descriptor(
            [{"name": "A", "layer": list(base.MET1_NET), "x": 5.0, "y": 2.5}]
        ),
    )

    obs = base._obs_regions(report["_lef_text"])
    assert base._same(obs["met1"], kdb.Region(metal.bbox()) - metal)
    grown = metal.minkowski_sum(kdb.Box(-400, -400, 400, 400))
    assert base._same(base._opening(report["_lef_text"], "met2"), grown)
    # Above the strap, inside the grown bounding box: still obstructed.
    assert not (obs["met2"] & kdb.Region(base._box_um(4.0, 3.1, 6.0, 3.3))).is_empty()


@pytest.mark.parametrize("obs_mode", ["detailed", "coarse"])
@pytest.mark.parametrize(
    ("met2_box", "covering"),
    [
        pytest.param((1.2, 2.2, 1.6, 2.6), ["met2"], id="over_the_metal"),
        pytest.param((2.6, 3.6, 3.0, 4.0), [], id="over_the_empty_half"),
    ],
)
def test_sloped_pin_coverage_follows_its_outline(
    tmp_path, monkeypatch, obs_mode, met2_box, covering
):
    report = base._run(
        tmp_path,
        monkeypatch,
        obs_mode=obs_mode,
        layout=_triangle_layout((base.MET2_NET, met2_box)),
        descriptor=base._descriptor([_TRIANGLE_PIN]),
    )
    assert base._pin(report)["obs_covering_layers"] == covering


# --------------------------------------------------------------------------- #
# openings and coverage helpers on polygon ports
# --------------------------------------------------------------------------- #


def _mirrored(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    return [(10.0 - x, 10.0 - y) for x, y in points]


_DOWN = [(0.6, 0.0), (3.4, 0.0), (3.4, 2.4), (1.4, 4.4), (0.6, 4.4)]
_LEFT = [(0.0, 1.6), (3.4, 1.6), (3.4, 2.4), (1.4, 4.4), (0.0, 4.4)]


@pytest.mark.parametrize(
    ("direction", "port", "want"),
    [
        ("VERTICAL", _TRIANGLE, _DOWN),
        ("VERTICAL", _mirrored(_TRIANGLE), _mirrored(_DOWN)),
        ("HORIZONTAL", _TRIANGLE, _LEFT),
        ("HORIZONTAL", _mirrored(_TRIANGLE), _mirrored(_LEFT)),
    ],
    ids=["down", "up", "left", "right"],
)
def test_sloped_window_is_swept_to_the_nearer_edge(direction, port, want):
    openings, unopenable = pin_access_openings(
        pin_boxes_by_layer={},
        pin_polygons_by_layer={"met1": [_poly(port)]},
        routing_layers={"met2": {**base._STACK_LAYERS["met2"], "direction": direction}},
        routing_stack=("met1", "met2"),
        dbu_um=base.DBU_UM,
        width_dbu=10000,
        height_dbu=10000,
    )
    assert unopenable == ()
    assert base._same(openings["met2"], _region(want))


def test_sloped_window_already_past_the_edge_needs_no_sweep():
    openings, _ = pin_access_openings(
        pin_boxes_by_layer={},
        pin_polygons_by_layer={"met1": [_poly([(0.0, 0.0), (2.0, 0.0), (0.0, 2.0)])]},
        routing_layers={"met2": base._STACK_LAYERS["met2"]},
        routing_stack=("met1", "met2"),
        dbu_um=base.DBU_UM,
        width_dbu=10000,
        height_dbu=10000,
    )
    window = [(-0.4, -0.4), (2.4, -0.4), (2.4, 0.4), (0.4, 2.4), (-0.4, 2.4)]
    assert base._same(openings["met2"], _region(window))


def _dbu_polygon(points: list[tuple[int, int]]) -> kdb.Polygon:
    return kdb.Polygon([kdb.Point(x, y) for x, y in points])


def _covering(port: kdb.Polygon, obs: kdb.Box) -> list[str]:
    pin = {"name": "A", "lef_layer": "met1", "rects_dbu": [], "polygons_dbu": [port]}
    report_obs_coverage(
        pins_report=[pin],
        obs_regions={"met2": kdb.Region(obs)},
        routing_stack=("met1", "met2"),
        width_dbu=100,
        height_dbu=100,
        obs_mode="detailed",
        warnings=[],
    )
    return pin["obs_covering_layers"]


def test_sliver_over_a_sloped_port_edge_is_reported():
    """The overlap rounds away in a region boolean; the report keeps it."""
    port = _dbu_polygon([(0, 0), (0, 3), (10, 0)])
    sliver = kdb.Box(3, 2, 5, 5)
    assert (kdb.Region(port) & kdb.Region(sliver)).is_empty()
    assert _covering(port, sliver) == ["met2"]
    assert _covering(port, kdb.Box(10, 0, 12, 3)) == []  # touches a corner
    assert _covering(port, kdb.Box(5, 2, 8, 3)) == []  # past the sloped edge


def test_concave_and_holed_sloped_ports_cover_only_their_metal():
    concave = _dbu_polygon([(0, 0), (0, 100), (50, 30), (100, 100), (100, 0)])
    assert _covering(concave, kdb.Box(45, 70, 55, 90)) == []  # in the V notch
    assert _covering(concave, kdb.Box(45, 5, 55, 20)) == ["met2"]
    holed = _dbu_polygon([(0, 0), (0, 100), (80, 100), (100, 80), (100, 0)])
    holed.insert_hole([kdb.Point(30, 30), kdb.Point(70, 30), kdb.Point(50, 70)])
    assert _covering(holed, kdb.Box(45, 35, 55, 45)) == []
    assert _covering(holed, kdb.Box(5, 5, 15, 15)) == ["met2"]


# --------------------------------------------------------------------------- #
# antenna areas
# --------------------------------------------------------------------------- #


def test_antenna_metal_area_leaves_out_a_sloped_port(tmp_path, monkeypatch):
    block = _Block()
    block.top.shapes(block.layout.layer(*MET1)).insert(
        _poly([(0.0, 0.5), (0.5, 0.5), (0.5, 1.2), (0.2, 1.5), (0.0, 1.5)])
    )
    for layer, rect in [
        (MCON, (0.2, 0.9, 0.37, 1.07)),
        (LI1, (0.2, 0.9, 2.5, 1.07)),
        (LICON1, (2.26, 0.9, 2.43, 1.07)),
        (POLY, (2.2, 0.5, 2.5, 2.6)),
        (ANTENNA_DIFF, (1.4, 1.4, 3.3, 2.2)),
    ]:
        block.add(layer, rect)

    report, _lef = _run_antenna(tmp_path, monkeypatch, block, _descriptor(IN_PIN))

    pin = _pin(report, "IN")
    assert len(pin["polygons_um"]) == 1
    _assert_block(pin, gate=IN_GATE, diff=0.0, metal={"li1": IN_LI1})
