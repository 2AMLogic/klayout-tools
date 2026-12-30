"""Coordinate-frame anchoring for the runset/curated net join (issue #12133).

The saved circuit boundary may extend past the source (a derived device
shape), so the metal islands themselves have to fix scale and translation.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from test_pex_correspondence_geometry import (
    _assert_coordinate_mismatch,
    _draw,
    _join,
    _pads,
)


@pytest.mark.parametrize("shift", [0, 1])
def test_device_boundary_overhang_with_omitted_metal_island(tmp_path, shift):
    # A derived device shape extends the saved circuit by 5 DBU. An entire
    # source island is absent, but the surviving metal still spans the layer.
    runset = _pads(["OTHER"])
    source = runset.dup()
    interior = kdb.Box(730, 50, 820, 350)
    _draw(runset, 8, interior.moved(shift, 0))
    _draw(source, 8, interior)
    for layout in [runset, source]:
        _draw(layout, 8, kdb.Text("INNER", kdb.Trans(770, 200)), 2)
    _draw(source, 8, kdb.Box(850, 50, 950, 350))
    boundary = kdb.Box(500, 0, 1405, 400)
    corr = _join(tmp_path, runset, labels=True, source=source, boundary=boundary)
    if shift:
        _assert_coordinate_mismatch(corr)
    else:
        assert {m["curated"] for m in corr["matched"]} == {"BUS", "INNER", "OTHER"}
        assert corr["incomplete_geometry"] == []


@pytest.mark.parametrize(
    "transform", [kdb.ICplxTrans(2), kdb.Trans(1000, 0)], ids=["scaled", "translated"]
)
def test_transformed_subset_can_land_exactly_on_other_islands(tmp_path, transform):
    runset = kdb.Layout()
    runset.create_cell("TOP")
    for pad in [kdb.Box(-200, -50, -150, 0), kdb.Box(150, 0, 200, 50)]:
        _draw(runset, 8, pad)
    # The enlarged pads reproduce the source layer bounds. The translated
    # pads reproduce the minimum area. Neither suffices on its own.
    source = runset.dup()
    runset.transform(transform)
    for shape in runset.top_cell().shapes(runset.layer(8, 0)).each():
        _draw(source, 8, shape.box)
    boundary = source.top_cell().bbox()
    boundary.right += 5
    corr = _join(tmp_path, runset, source=source, boundary=boundary)
    _assert_coordinate_mismatch(corr)


def test_different_database_units_with_identical_integer_islands(tmp_path):
    source = _pads(["OTHER"])
    runset = source.dup()
    runset.dbu = source.dbu / 2
    _draw(source, 233, kdb.Box(0, 0, 10, 10))
    corr = _join(tmp_path, runset, labels=True, source=source)
    _assert_coordinate_mismatch(corr)


def test_lvsdb_decimal_dbu_round_trip_preserves_matches(tmp_path):
    layout = _pads(["OTHER"])
    layout.dbu = 0.0021234567890145
    corr = _join(tmp_path, layout, labels=True)
    assert {m["curated"] for m in corr["matched"]} == {"BUS", "OTHER"}
