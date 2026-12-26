"""Item 11's location check sees a LEF ``PORT`` polygon, not only its
rectangles (issue #10897).

A non-rectilinear matched pin is emitted as ``POLYGON`` and reported in the
additive ``polygons_um`` field. `_ports_touching_lef_rects` must test that
geometry as drawn: a polygon whose bounding box covers the port but whose
metal does not touch it is still a location mismatch.
"""

from __future__ import annotations

import pytest

from test_signoff import (
    _VGND_BOX,
    _VPWR_BOX,
    _lef_abstract_envelope,
    _lef_pin,
    _port_item,
)


def _polygon_pin(points) -> dict:
    return {
        **_lef_pin("VPWR", "POWER", _VPWR_BOX),
        "rects_um": [],
        "polygons_um": [points],
    }


def test_item_11_polygon_only_lef_port_touches_gds_port(tmp_path):
    lef = _lef_abstract_envelope(
        [
            _lef_pin("VGND", "GROUND", _VGND_BOX),
            _polygon_pin([[0.0, 2.0], [0.2, 2.0], [0.2, 3.0], [0.0, 3.0]]),
        ]
    )

    item = _port_item(tmp_path, lef=lef)

    assert item["status"] == "met", item


def test_item_11_polygon_bbox_covering_port_does_not_count_as_touching(tmp_path):
    """The polygon surrounds the port's bounding box but keeps clear of it."""
    covering = [
        [0.0, 1.9],
        [0.4, 1.9],
        [0.4, 3.1],
        [0.21, 3.1],
        [0.21, 1.99],
        [0.0, 1.99],
    ]
    lef = _lef_abstract_envelope(
        [
            _lef_pin("VGND", "GROUND", _VGND_BOX),
            _polygon_pin(covering),
        ]
    )

    item = _port_item(tmp_path, lef=lef)

    assert item["status"] == "unmet"
    assert item["reason"] == "lef_power_pin_mismatch"
    finding = item["detail"]["power_ports"]["findings"][0]
    assert (finding["net"], finding["aspect"]) == ("VPWR", "location")


@pytest.mark.parametrize(
    "points",
    [
        [[0.0, 2.0], [0.2, 3.0]],
        [[0.0, 2.0], [0.2, "x"], [0.2, 3.0]],
        "not-a-point-list",
    ],
    ids=["segment", "not-numeric", "not-a-list"],
)
def test_item_11_malformed_lef_polygon_does_not_count_as_touching(tmp_path, points):
    lef = _lef_abstract_envelope(
        [_lef_pin("VGND", "GROUND", _VGND_BOX), _polygon_pin(points)]
    )

    item = _port_item(tmp_path, lef=lef)

    assert item["status"] == "unmet"
    assert item["detail"]["power_ports"]["findings"][0]["aspect"] == "location"


def test_item_11_rect_still_counts_alongside_a_polygon(tmp_path):
    lef = _lef_abstract_envelope(
        [
            _lef_pin("VGND", "GROUND", _VGND_BOX),
            {
                **_lef_pin("VPWR", "POWER", _VPWR_BOX),
                "polygons_um": [[[4.0, 4.0], [4.5, 4.0], [4.5, 4.5]]],
            },
        ]
    )

    assert _port_item(tmp_path, lef=lef)["status"] == "met"
