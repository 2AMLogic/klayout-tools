"""The gf180mcu `res_array` salicide block clears `SB.13`'s minimum area
(issue #9085).

`SB.13` (`sab.area.1`, issue #9059) needs every SAB (49/0) polygon to be at
least 2um^2. A unit's SAB is `length_um` by `width_um + 2 * side_extension`
(0.1um longer at each end for the high-sheet flavours, issue #10214),
so at the 0.22um extension of `SB.9`/`SB.10` the default body drew 1.72um^2
and every unit was reported, by the curated deck and the PDK's own runset
alike. The generator now widens the extension until each unit clears the
floor, at any `length_um`/`width_um`."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from klayout_tools.drc import run_drc
from klayout_tools.gen import generate
from klayout_tools.gen_res_sab import (
    _deck_min_area_um2,
    _res_sab_geometry_um,
    _sab_area_side_extension_um,
)

_SAB = (49, 0)  # gf180mcu SAB (salicide block)
_FLAVORS = ("generic", "1k", "2k", "3k")
#: How far each flavour's SAB runs past the body into the contacted heads
#: (`HRES.10`, issue #10214); the area floor is met on the body alone.
_END_UM = {"generic": 0.0, "1k": 0.1, "2k": 0.1, "3k": 0.1}
# The high-sheet flavours retain a 0.42um default width.
_HRES_FLAVORS = ("1k", "2k", "3k")


@pytest.fixture()
def gf180mcu_root(tmp_path):
    root = tmp_path / "pdk_install"
    make_install(root, "gf180mcuD", assets=())
    return root


def _generate(tmp_path, gf180mcu_root, name, params):
    output = tmp_path / f"{name}.gds"
    generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "gf180mcuD", "root": str(gf180mcu_root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )
    return output


def _sab_boxes_um(gds_path):
    """Every drawn SAB shape as `(x0, y0, x1, y1)` in um -- one per unit, dummies
    included (the shapes are read unmerged, so folded rows stay per unit)."""
    layout = kdb.Layout()
    layout.read(str(gds_path))
    top = layout.top_cell()
    top.flatten(True)
    dbu = layout.dbu
    return sorted(
        (b.left * dbu, b.bottom * dbu, b.right * dbu, b.top * dbu)
        for b in (shape.box for shape in top.shapes(layout.layer(*_SAB)).each())
    )


@pytest.mark.parametrize("rows", (1, 3))
@pytest.mark.parametrize("flavor", _FLAVORS)
def test_res_array_sab_clears_sb13_minimum_area(tmp_path, gf180mcu_root, flavor, rows):
    """The default array, single-row and folded: no `sab.area.1` from the
    curated deck and no other finding (no other SAB rule moved), except that
    the high-sheet 0.42um default width is below `HRES.2`'s 1um (#11185)."""
    output = _generate(
        tmp_path, gf180mcu_root, "default", {"flavor": flavor, "rows": rows}
    )

    report = run_drc(str(output), "gf180mcu")

    assert "sab.area.1" in report["coverage"]["rules_checked"]
    narrow = {"hres.width.poly2.1"} if flavor in _HRES_FLAVORS else set()
    assert set(report["rule_counts"]) == narrow, report["violations"]


@pytest.mark.parametrize("flavor", _HRES_FLAVORS)
def test_res_array_default_sab_is_2p2um_by_1p01um(tmp_path, gf180mcu_root, flavor):
    """At the defaults (`length_um=2.0`, `width_um=0.42`) the SAB is 1.01um
    tall (2.02um^2 on the body): the 0.295um side extension is the area
    floor's 0.29um plus one 0.005um grid step of margin, and both long edges
    stay on the manufacturing grid. Its length is the 2.0um body plus the
    flavour's end extensions. (`generic` defaults to 0.8um, issue #10168.)"""
    boxes = _sab_boxes_um(
        _generate(tmp_path, gf180mcu_root, "size", {"flavor": flavor})
    )

    assert len(boxes) == 6  # 4 units + 1 dummy per end
    for x0, y0, x1, y1 in boxes:
        assert x1 - x0 == pytest.approx(2.0 + 2 * _END_UM[flavor])
        assert y1 - y0 == pytest.approx(1.01)
        assert -y0 == pytest.approx(0.295)
        assert y1 - 0.42 == pytest.approx(0.295)
        assert round(2.0 * (y1 - y0), 6) == pytest.approx(2.02)


@pytest.mark.parametrize("flavor", _FLAVORS)
@pytest.mark.parametrize("length_um", (1.0, 0.7, 0.42))
def test_res_array_short_body_sab_keeps_sb13_area(
    tmp_path, gf180mcu_root, flavor, length_um
):
    """A body shorter than the 2.33um at which `width_um + 0.44` would already
    clear 2um^2: every unit's SAB is still at least 2um^2, on the 0.005um
    manufacturing grid, and reports no `sab.area.1`."""
    output = _generate(
        tmp_path, gf180mcu_root, "short", {"flavor": flavor, "length_um": length_um}
    )

    report = run_drc(str(output), "gf180mcu")

    assert "sab.area.1" not in report["rule_counts"], report["violations"]
    boxes = _sab_boxes_um(output)
    assert len(boxes) == 6
    for x0, y0, x1, y1 in boxes:
        assert x1 - x0 == pytest.approx(length_um + 2 * _END_UM[flavor])
        assert (x1 - x0) * (y1 - y0) >= 2.0
        for edge in (y0, y1):
            assert abs(edge / 0.005 - round(edge / 0.005)) < 1e-6


@pytest.mark.parametrize(
    ("params", "expected_ext_um"),
    [
        # Defaults: (2.0 / 2.0 - 0.42) / 2 = 0.29, plus a grid step.
        (({"length_um": 2.0, "width_um": 0.42}), 0.295),
        # A 1.0um body: (2.0 - 0.42) / 2 = 0.79, plus a grid step.
        (({"length_um": 1.0, "width_um": 0.42}), 0.795),
        # Not on the grid: (2.0 / 0.7 - 0.42) / 2 + 0.005 = 1.2236 -> 1.225.
        (({"length_um": 0.7, "width_um": 0.42}), 1.225),
        # The SAB width floor itself (0.42um): 2.1709 + 0.005 -> 2.18.
        (({"length_um": 0.42, "width_um": 0.42}), 2.18),
        # A wider body needs less: (2.0 / 2.0 - 0.8) / 2 + 0.005 = 0.105 ->
        # the table's HRES.9 minimum governs.
        (({"length_um": 2.0, "width_um": 0.8}), 0.28),
        # Long enough that the body alone clears the floor: unchanged.
        (({"length_um": 4.0, "width_um": 0.42}), 0.28),
        (({"length_um": 2.5, "width_um": 0.42}), 0.28),
    ],
)
def test_res_sab_side_extension_follows_the_area_floor(params, expected_ext_um):
    assert _res_sab_geometry_um("gf180mcu", "1k", 0, **params) == (
        0.32,
        expected_ext_um,
    )


def test_res_sab_side_extension_needs_a_body_length():
    """Without a body length (the describe callers) only the table's rule
    minimum applies; the area floor raises the extension, never lowers it."""
    assert _res_sab_geometry_um("gf180mcu", "1k") == (0.32, 0.28)
    assert _res_sab_geometry_um("gf180mcu", "1k", 0, 0.1, 0.42)[1] > 2.18


@pytest.mark.parametrize(
    ("family", "flavor"),
    [("sky130", "generic"), ("sky130", "high"), ("sg13g2", "generic")],
)
def test_res_sab_geometry_stays_absent_off_gf180mcu(family, flavor):
    assert _res_sab_geometry_um(family, flavor, 0, 1.0, 0.42) == (0.0, 0.0)


def test_res_sab_side_extension_is_not_drawn_for_a_metal_body():
    assert _res_sab_geometry_um("gf180mcu", "generic", 1, 1.0, 0.42) == (0.0, 0.0)


def test_sab_area_floor_is_absent_without_a_registered_deck():
    """No deck to read an area rule from: the floor adds no extension."""
    assert _deck_min_area_um2("no-such-family", _SAB) is None
    assert _sab_area_side_extension_um("no-such-family", _SAB, 2.0, 0.42) == 0.0


def test_sab_area_side_extension_is_unrounded_without_an_ongrid_rule(monkeypatch):
    """A SAB layer with no `ongrid` rule has no grid to round up to or to pad
    by, so the extension is the bare `(area / length - width) / 2`."""
    monkeypatch.setattr(
        "klayout_tools.gen_layer_params.mfg_grid_um", lambda family, layer: 0.0
    )

    extension_um = _sab_area_side_extension_um("gf180mcu", _SAB, 2.0, 0.42)

    assert extension_um == pytest.approx(0.29)
