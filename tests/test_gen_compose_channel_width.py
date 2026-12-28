"""Exact-width jog channels must route when bbox subtraction rounds down (#8661).

``gen_compose_routing._channel_width_reason`` (check 1 of ``route_two_pin``)
rejects a jog whose inter-block channel is narrower than the route width. The
channel is ``_block_gap_um``: a float subtraction of two *placed* bbox edges,
so a channel that is exactly the route width by construction can come out a
hair below it -- ``16.41 - 16.01 == 0.3999999999999986`` -- and be rejected as
"only 0.4um" wide for a channel that really is 0.4um. The comparison carries
the same ``1e-9`` absolute tolerance as the route-width floor checks in
``gen_compose``.

Each case below builds the placement the way ``klt layout-plan execute`` does
(``_resolve_placement`` with the manufacturing grid on), so the bboxes carry the
real float noise rather than hand-picked clean numbers. The boundary is pinned
on both sides: a channel one grid step *below* the width is still rejected with
the orientation-specific reason, and one grid step above still routes.
"""

from __future__ import annotations

import pytest

from klayout_tools import gen_compose
from klayout_tools.gen_compose_routing import _block_gap_um
from klayout_tools.layout_plan_execute import _resolve_placement

#: Edge length of both square blocks. 16.01 is deliberately not a multiple of
#: the grid, so ``16.01 + 0.40`` placed then re-subtracted leaves float noise.
_BLOCK_UM = 16.01
_WIDTH_UM = 0.40
_GRID_UM = 0.005


def _routed_pair(axis: str, channel_um: float):
    """Place two facing blocks ``channel_um`` apart along ``axis`` and route
    one net between their facing edge ports.

    ``axis="x"`` puts both blocks in one row (ports face x, y differs, so the
    route needs a *vertical* jog through the horizontal channel);
    ``axis="y"`` puts one block per row with an explicit ``margin_um`` (ports
    face y, x differs, so the route needs a *horizontal* jog).

    Returns ``(placed_bboxes, route_result)``.
    """
    bbox = {"x0": 0.0, "y0": 0.0, "x1": _BLOCK_UM, "y1": _BLOCK_UM}
    local_bboxes = {"a": bbox, "b": bbox}
    if axis == "x":
        rows = [{"order": ["a", "b"], "spacing_um": channel_um, "align": "bottom"}]
        ports = {"a": (_BLOCK_UM, 5.0, 0), "b": (0.0, 6.0, 180)}
    else:
        rows = [
            {"order": ["a"], "spacing_um": 0.0, "align": "bottom"},
            {
                "order": ["b"],
                "spacing_um": 0.0,
                "align": "bottom",
                "margin_um": channel_um,
            },
        ]
        ports = {"a": (5.0, _BLOCK_UM, 90), "b": (6.0, 0.0, 270)}

    offsets, _ = _resolve_placement(rows, [], local_bboxes, {"a", "b"}, {}, _GRID_UM)
    placed = {
        name: {
            "x0": bbox["x0"] + offsets[name]["x"],
            "y0": bbox["y0"] + offsets[name]["y"],
            "x1": bbox["x1"] + offsets[name]["x"],
            "y1": bbox["y1"] + offsets[name]["y"],
        }
        for name in local_bboxes
    }
    blocks = {
        name: {
            "id": name,
            "port_names": {"P"},
            "ports": {
                "P": {"x_um": x, "y_um": y, "direction_deg": direction},
            },
        }
        for name, (x, y, direction) in ports.items()
    }
    result = gen_compose.route_two_pin(
        {"block": "a", "port": "P"},
        {"block": "b", "port": "P"},
        blocks,
        offsets,
        placed,
        _WIDTH_UM,
        grid_um=_GRID_UM,
    )
    return placed, result


@pytest.mark.parametrize("axis", ["x", "y"])
def test_exact_width_channel_really_is_below_width_after_subtraction(axis):
    # Guards the fixture itself: if placement ever stops producing the noisy
    # bbox edges, the exact-width cases below would pass for the wrong reason
    # and stop pinning the tolerance.
    placed, _ = _routed_pair(axis, _WIDTH_UM)
    gap = _block_gap_um(placed["a"], placed["b"], axis=axis)
    assert gap < _WIDTH_UM
    assert _WIDTH_UM - gap < 1e-9


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize(
    ("channel_um", "routes"),
    [
        pytest.param(0.395, False, id="one-grid-step-below-width"),
        pytest.param(0.400, True, id="exact-width"),
        pytest.param(0.405, True, id="one-grid-step-above-width"),
    ],
)
def test_jog_channel_width_boundary(axis, channel_um, routes):
    _, result = _routed_pair(axis, channel_um)
    if routes:
        assert result["reason"] is None
        assert result["routed"] is True
        assert result["points_um"] is not None
    else:
        orientation = "vertical" if axis == "x" else "horizontal"
        assert result["routed"] is False
        assert result["points_um"] is None
        assert f"{orientation} jog needs a channel" in result["reason"]
