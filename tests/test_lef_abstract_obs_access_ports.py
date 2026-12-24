"""Pin access through the obstruction where the ``PORT`` is not one plain
rectangle on a layer of its own: a 45-degree pin, whose ``PORT`` is a
``POLYGON`` with no rectangles (issue #10897), and a higher layer that carries
a ``PORT`` of its own next to metal drawn over a lower pin (issue #10902).
Fixtures are shared with ``tests/test_lef_abstract_obs_access.py``.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

import test_lef_abstract_obs_access as base
from klayout_tools.lef_abstract_obs_access import coarse_obstruction

_box_um = base._box_um

#: Pin A as 45-degree ``met1``: a 2 x 2 um square at (1, 2) without the
#: triangle above the diagonal from (3, 3) to (2, 4).
_ANGLED = kdb.Polygon(
    [
        kdb.Point(1000, 2000),
        kdb.Point(1000, 4000),
        kdb.Point(2000, 4000),
        kdb.Point(3000, 3000),
        kdb.Point(3000, 2000),
    ]
)


def _run_angled(tmp_path, monkeypatch, obs_mode, *extra) -> dict:
    drawn = base._with(*extra)
    del drawn[base.MET1_NET]
    layout = base._layout(drawn)
    layout.top_cell().shapes(layout.layer(*base.MET1_NET)).insert(_ANGLED)
    report = base._run(tmp_path, monkeypatch, obs_mode=obs_mode, layout=layout)
    pin = base._pin(report)
    assert pin["rects_um"] == []
    assert len(pin["polygons_um"]) == 1
    return report


def test_coarse_opens_a_window_over_a_45_degree_pin(tmp_path, monkeypatch):
    """The window is the polygon's bounding box grown by WIDTH + SPACING, and
    on the top layer its slot reaches the edge."""
    report = _run_angled(tmp_path, monkeypatch, "coarse")
    met2 = base._opening(report["_lef_text"], "met2")
    assert base._same(met2, kdb.Region(_box_um(0.6, 1.6, 3.4, 4.4)))
    met3 = base._opening(report["_lef_text"], "met3")
    assert base._same(met3, kdb.Region(_box_um(0.4, 0.0, 3.6, 4.6)))
    assert base._pin(report)["obs_covering_layers"] == []
    assert base._pin_warnings(report) == []


@pytest.mark.parametrize("obs_mode", ["detailed", "coarse"])
def test_metal_over_a_45_degree_pin_is_reported(tmp_path, monkeypatch, obs_mode):
    strip = (base.MET2_NET, (1.5, 2.5, 4.0, 2.8))
    report = _run_angled(tmp_path, monkeypatch, obs_mode, strip)
    assert base._pin(report)["obs_covering_layers"] == ["met2"]
    assert base._pin_warnings(report) == [
        "pin 'A': PORT on met1 is covered by OBS on higher layer(s): met2"
    ]


@pytest.mark.parametrize("obs_mode", ["detailed", "coarse"])
def test_metal_over_only_the_missing_corner_does_not_cover_a_45_degree_pin(
    tmp_path, monkeypatch, obs_mode
):
    """Inside the pin's bounding box but off its metal: not covered."""
    corner = (base.MET2_NET, (2.7, 3.7, 3.0, 4.0))
    report = _run_angled(tmp_path, monkeypatch, obs_mode, corner)
    assert base._pin(report)["obs_covering_layers"] == []
    assert base._pin_warnings(report) == []


def test_metal_over_a_lower_pin_survives_on_a_layer_with_its_own_pin(
    tmp_path, monkeypatch
):
    """``met2`` has its own pin B and a strip over ``met1`` pin A. Subtracting
    B's PORT must not lose the strip restored inside A's opening."""
    strip, port_b = (1.2, 2.5, 1.8, 3.5), (6.0, 6.0, 7.0, 7.0)
    pins = [
        {"name": "A", "layer": list(base.MET1_NET), "x": 1.5, "y": 3.0},
        {"name": "B", "layer": list(base.MET2_NET), "x": 6.5, "y": 6.5},
    ]
    report = base._run(
        tmp_path,
        monkeypatch,
        obs_mode="coarse",
        layout=base._layout(
            base._with((base.MET2_NET, strip), (base.MET2_NET, port_b))
        ),
        descriptor=base._descriptor(pins),
    )
    window = kdb.Region(_box_um(0.6, 1.6, 2.4, 4.4)) - kdb.Region(_box_um(*strip))
    opening = base._opening(report["_lef_text"], "met2")
    assert base._same(opening, window + kdb.Region(_box_um(*port_b)))
    assert base._pin(report, "A")["obs_covering_layers"] == ["met2"]
    assert base._pin(report, "B")["obs_covering_layers"] == []


def test_coarse_obstruction_subtracts_a_polygon_port_exactly():
    drawn = kdb.Region(_box_um(0.0, 0.0, 10.0, 10.0))
    region = coarse_obstruction(drawn=drawn, pin_shapes=[_ANGLED], opening=None)
    assert base._same(region, drawn - kdb.Region(_ANGLED))
