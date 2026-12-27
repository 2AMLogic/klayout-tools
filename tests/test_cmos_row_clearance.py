"""Physical spacing on the two row metals and their common cut."""

import pytest

from _cmos_row_grid_support import CENTRE, FAMILIES, build, dbu, points, via_points


@pytest.mark.parametrize(
    "pdk,extent,gap", [("sky130", 4000, 200), ("gf180mcu", 12000, 260)]
)
@pytest.mark.parametrize("metal", [0, 1])
def test_tiling_a_foreign_conductor_preserves_clearance(pdk, extent, gap, metal):
    fam = FAMILIES[pdk]
    layer = fam["layers"][metal]
    width = dbu(fam["width"][metal])
    if pdk == "gf180mcu" and metal == 1:
        gap = 290  # between M2.2a (280) and M2.2b (300)
    cx = cy = 15000
    x0 = cx + width // 2 + gap
    y0 = cy - extent // 2
    x1, y1 = x0 + extent, y0 + extent

    def route(boxes):
        obstacles = [dict(layer=layer, box_dbu=b, net="B") for b in boxes]
        return build(pdk, net="Z", bounds_dbu=[0, 0, 30000, 30000], obstacles=obstacles)

    single = route([[x0, y0, x1, y1]])
    assert (layer, cx, cy) not in points(single)
    # A seam in either orientation, a T-junction and an overlapping duplicate.
    tiled = route(
        [
            [x0, y0, x1, cy],
            [x0, cy, x0 + extent // 2, y1],
            [x0 + extent // 2, cy, x1, y1],
            [x0, y0, x1, cy],
        ]
    )
    assert tiled == single

    # An L of two narrow arms has the same bounding box but no wide area.
    narrow = route([[x0, y0, x0 + 100, y1], [x0, y0, x1, y0 + 100]])
    assert (layer, cx, cy) in points(narrow)

    # A real slit breaks the wide area. Neither half reaches the threshold.
    mx = x0 + extent // 2
    for boxes in (
        [[x0, y0, x1, cy - 5], [x0, cy + 5, x1, y1]],
        [[x0, y0, mx - 5, y1], [mx + 5, y0, x1, y1]],
    ):
        assert (layer, cx, cy) in points(route(boxes))


@pytest.mark.parametrize("pdk", FAMILIES)
def test_only_an_exact_owned_cut_can_be_reused(pdk):
    fam = FAMILIES[pdk]
    cx, cy = CENTRE
    cut, space = dbu(fam["via"]), dbu(fam["via_space"])
    x0, y0 = cx - cut // 2, cy - cut // 2

    def obstacle(dx, net="Z"):
        return dict(
            layer=fam["layers"][2],
            net=net,
            box_dbu=[x0 + dx, y0, x0 + dx + cut, y0 + cut],
        )

    def offered(*cuts, net="Z"):
        return CENTRE in via_points(build(pdk, obstacles=cuts, net=net))

    assert offered(obstacle(0))
    assert offered(obstacle(cut + space))
    assert not offered(obstacle(cut + space - 5))
    assert not offered(obstacle(5))
    assert not offered(obstacle(0), obstacle(cut + space - 5))
    assert not offered(obstacle(0), obstacle(0, "B"))
    assert not offered(obstacle(0, None), net=None)
