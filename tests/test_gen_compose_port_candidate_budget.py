"""The access candidate budget follows each port across connected metal layers."""

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.gen_compose import GenComposeError
from test_gen_compose import pdk_root as pdk_root
from test_gen_compose_minimal_ladder_li1_pin import _compose, _mcon_pin_gds

pytestmark = pytest.mark.usefixtures("pdk_isolation")


def _compose_with_cap(pdk_root, tmp_path, cap, *, met1_x1=2.0):
    # At 0.5 um grid pitch the existing mcon blocks the only li1 point.
    # On met1, foreign met2 blocks x = 0.5 and 1.0. The first legal x is 1.5.
    gds = _mcon_pin_gds(
        tmp_path,
        met1_x1=met1_x1,
        extra=[{"layer": [69, 20], "rect_um": [0.25, 0.25, 0.75, 0.75]}],
    )
    routing = {"layer_role": "metal3", "width_um": 0.3, "minimal_ladder": True}
    access = {"up_to": "metal3", "grid_um": 0.5, "max_candidates": cap}
    report, _ = _compose(pdk_root, tmp_path, routing, access, gds=gds)
    return report


@pytest.mark.parametrize("cap, truncated", [(4, True), (5, False)])
def test_fallback_succeeds_within_port_budget(pdk_root, tmp_path, cap, truncated):
    report = _compose_with_cap(pdk_root, tmp_path, cap)
    for block in report["blocks"]:
        landing = block["derived_ports"][0]["landing"]
        assert landing["layer"] == {"layer": 68, "datatype": 20}
        assert (landing["x_um"], landing["y_um"]) == pytest.approx((1.5, 0.5))
        assert landing["candidates_evaluated"] == 4
        assert landing["truncated"] is truncated


@pytest.mark.parametrize("cap", [1, 2, 3])
def test_fallback_stops_at_port_budget(pdk_root, tmp_path, cap):
    with pytest.raises(GenComposeError, match=r"\[candidate cap reached\]") as exc:
        _compose_with_cap(pdk_root, tmp_path, cap)
    message = str(exc.value)
    assert "'metal3' -- 1 candidate(s) rejected" in message
    assert "via_spacing: 1" in message
    if cap == 1:
        assert "higher layer" not in message
    else:
        assert f"higher layer 68/20: {cap - 1} candidate(s) rejected" in message


def test_exhaustive_failure_at_exact_limit_has_no_cap_notice(pdk_root, tmp_path):
    with pytest.raises(
        GenComposeError, match=r"higher layer 68/20: 1 candidate"
    ) as exc:
        _compose_with_cap(pdk_root, tmp_path, 2, met1_x1=0.75)
    assert "candidate cap reached" not in str(exc.value)
