"""GF180D native MIM-B / MetalTop floors measured on the written bank."""

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.gen import GenError
from test_gen import (
    _GF180_CAP_BOTTOM_PLATE_LAYER,
    _GF180_CAP_TOP_PLATE_LAYER,
    _GF180_CAP_TOP_VIA_LAYER,
    _GF180_CAP_TOP_VIA_METAL_LAYER,
)
from test_gen import both_pdk_root as both_pdk_root
from test_gen_cap_bank import _L_SITES, _gen_bank, _read, _region

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.mark.parametrize(
    "params",
    [
        {"num": 3},
        {"sites": _L_SITES},
        {"sites": _L_SITES, "plate_w_um": 1.06, "plate_h_um": 25.0},
        {"sites": _L_SITES, "plate_w_um": 5.0, "plate_h_um": 5.0},
        {"num": 7, "top_via_pitch_um": 0.76},
        {"num": 2, "top_via_pitch_um": 0.765, "plate_w_um": 5.005},
    ],
)
def test_cap_bank_native_geometry(tmp_path, both_pdk_root, params):
    layout, top = _read(_gen_bank(tmp_path, both_pdk_root, **params)[0])
    fuse = _region(layout, top, _GF180_CAP_TOP_PLATE_LAYER)
    bottom = _region(layout, top, _GF180_CAP_BOTTOM_PLATE_LAYER)
    vias = _region(layout, top, _GF180_CAP_TOP_VIA_LAYER)
    metal = _region(layout, top, _GF180_CAP_TOP_VIA_METAL_LAYER).merged()
    on_top = vias.inside(fuse)
    on_bottom = vias - on_top
    assert on_top.count() >= fuse.count() == on_bottom.count()
    if params.get("num") == 3:
        assert on_top.count() == 3 * 52 * 52  # Default 0.76um pitch on 40um plates
    assert on_top.space_check(round(0.50 / layout.dbu)).is_empty()  # MIMTM.9
    enclosure = round(0.40 / layout.dbu)
    assert (on_top.sized(enclosure) - fuse).is_empty()  # MIMTM.4
    assert (on_bottom.sized(enclosure) - bottom).is_empty()  # MIMTM.2
    assert (on_bottom.sized(enclosure) & fuse).is_empty()  # MIMTM.5
    assert metal.count() == 2
    assert metal.width_check(round(0.44 / layout.dbu)).is_empty()  # MT.1
    assert metal.space_check(round(0.46 / layout.dbu)).is_empty()  # MT.2a


@pytest.mark.parametrize(
    "params,message",
    [
        ({"plate_w_um": 2, "plate_h_um": 2}, "MIMTM.8a"),
        ({"plate_w_um": 1.055, "plate_h_um": 30}, "MIMTM.4"),
        ({"plate_w_um": 30, "plate_h_um": 1.055}, "MIMTM.4"),
        ({"top_via_pitch_um": 0.62}, "0.76"),
        ({"top_via_pitch_um": 0.40}, "0.76"),
        ({"top_via_pitch_um": 0.755}, "0.76"),
        ({"top_via_pitch_um": 0.761}, "0.005um"),
        ({"plate_w_um": 5.001}, "0.005um"),
        ({"sites": [[0, 0], [128, 128]]}, "4096"),
        ({"sites": [[0, 0], [4096, 0]]}, "4096"),
    ],
)
def test_cap_bank_refuses_invalid_request_before_writing(
    tmp_path, both_pdk_root, params, message
):
    with pytest.raises(GenError, match=message):
        _gen_bank(tmp_path, both_pdk_root, **params)
    assert not (tmp_path / "bank.gds").exists()


def test_cap_bank_site_limit_uses_bounding_span(tmp_path, both_pdk_root):
    _, report = _gen_bank(tmp_path, both_pdk_root, sites=[[9000, 9000], [9063, 9063]])
    assert len(report["navigable_regions"]) == 4096 - 2


def test_cap_bank_rounds_routing_corridor_up_to_grid(tmp_path, both_pdk_root):
    output, report = _gen_bank(
        tmp_path, both_pdk_root, sites=_L_SITES, spacing_um=1.367
    )
    assert report["drc_hints"]["min_spacing_um"] == 1.37
    layout, top = _read(output)
    metal = _region(layout, top, _GF180_CAP_TOP_VIA_METAL_LAYER).merged()
    assert metal.space_check(round(0.46 / layout.dbu)).is_empty()
