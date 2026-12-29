"""``rows[]``/``abutment[]`` placement of an *oriented* device group (issue
#11844).

``compose()`` orients a block about its own origin before ``offset_um``
translates it. A mirrored or ``rotate_180`` group whose generated bbox does
not sit symmetrically about that origin therefore lands with its edges
shifted from where the un-oriented ``klt gen`` report put them. The executor
used to lay rows and abutments out from the report's own bbox and hand the
resulting offset to the oriented block: a ``mirror_x`` successor overlapped
its neighbour by the bbox's asymmetry, and a ``mirror_y``/``rotate_180`` one
lost its bottom alignment by its whole height.

Every test here measures gaps and alignment from the response's own placed
``bbox_um`` (the composed frame), with ``none`` as the control. Shares the
inverter fixture of ``test_layout_plan_execute_placement_only.py``: its 1x1
``mos_array`` bbox runs ``-0.125..1.215`` in x, so ``mirror_x`` moves both x
edges by 1.09um and ``mirror_y``/``rotate_180`` move the y ones by 1.54um.
Each case is the distinct one for its axis: a mirror only moves the edges
on its own axis, so on the other axis it is the ``none`` control.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

import test_layout_plan_execute as base
import test_layout_plan_execute_placement_only
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.layout_plan_execute import execute_layout_plan_document
from test_layout_plan_execute_placement_only import (
    _PLACEMENT_ONLY,
    _ROUTED,
    _cell_regions,
    _execute,
    _geometry_difference,
    _groups,
    _inverter_request,
    _orientations,
    _placed_trans,
    _top,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")

# Re-bind the shared modules' fixtures so pytest collects them here.
pdk_root = test_layout_plan_execute_placement_only.pdk_root
gf180mcu_pdk_root = base.gf180mcu_pdk_root
empty_netlist = base.empty_netlist

#: Every orientation against each alignment that reads a different oriented
#: edge: ``bottom`` (the default) for all four; ``top`` and ``center`` for
#: the y-moving ``rotate_180`` and its control.
_ROW_CASES = [
    ("none", "bottom"),
    ("mirror_x", "bottom"),
    ("mirror_y", "bottom"),
    ("rotate_180", "bottom"),
    ("none", "top"),
    ("rotate_180", "top"),
    ("none", "center"),
    ("rotate_180", "center"),
]

#: ``(edge, orientation)``: both gap axes, each mirror on the axis it moves,
#: each of the four edge branches, and the control.
_ABUTMENT_CASES = [
    ("right", "none"),
    ("right", "mirror_x"),
    ("right", "rotate_180"),
    ("left", "mirror_x"),
    ("top", "none"),
    ("top", "mirror_y"),
    ("top", "rotate_180"),
    ("bottom", "mirror_y"),
]

_GAP_UM = 1.0


def _pair(response: dict, a: str, b: str) -> tuple[dict, dict]:
    groups = _groups(response)
    return groups[a]["bbox_um"], groups[b]["bbox_um"]


def _gap(anchor: dict, target: dict, edge: str) -> float:
    """Distance from ``anchor``'s ``edge`` to ``target`` along that axis;
    negative when they overlap on it."""
    if edge == "right":
        return target["x0"] - anchor["x1"]
    if edge == "left":
        return anchor["x0"] - target["x1"]
    if edge == "top":
        return target["y0"] - anchor["y1"]
    return anchor["y0"] - target["y1"]


def _center(bbox: dict, axis: str) -> float:
    return (bbox[f"{axis}0"] + bbox[f"{axis}1"]) / 2


def _perpendicular(edge: str) -> str:
    return "y" if edge in ("right", "left") else "x"


# ---------------------------------------------------------------------------
# rows[]
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("orientation, align", _ROW_CASES)
def test_row_places_an_oriented_successor_from_its_final_edges(
    tmp_path, pdk_root, orientation, align
):
    request = _inverter_request(
        tmp_path, pdk_root, _PLACEMENT_ONLY, p_orientation=orientation
    )
    request["rows"][0]["align"] = align
    response = _execute(tmp_path, request)
    n_bbox, p_bbox = _pair(response, "n", "p")

    # Request order, the requested horizontal spacing between the *placed*
    # edges, and the selected alignment measured from the final bboxes.
    assert p_bbox["x0"] > n_bbox["x0"]
    assert _gap(n_bbox, p_bbox, "right") == pytest.approx(_GAP_UM)
    if align == "bottom":
        assert p_bbox["y0"] == pytest.approx(n_bbox["y0"])
    elif align == "top":
        assert p_bbox["y1"] == pytest.approx(n_bbox["y1"])
    else:
        assert _center(p_bbox, "y") == pytest.approx(_center(n_bbox, "y"))
    # Nothing overlaps, so compose's clearance advisory has nothing to say.
    assert not any("closer than" in w for w in response["warnings"])


def test_row_measures_both_neighbours_from_their_oriented_edges(tmp_path, pdk_root):
    request = _inverter_request(
        tmp_path, pdk_root, _PLACEMENT_ONLY, p_orientation="rotate_180"
    )
    request["device_groups"][0]["orientation"] = "mirror_y"
    response = _execute(tmp_path, request)
    n_bbox, p_bbox = _pair(response, "n", "p")

    assert _gap(n_bbox, p_bbox, "right") == pytest.approx(_GAP_UM)
    assert p_bbox["y0"] == pytest.approx(n_bbox["y0"])


# ---------------------------------------------------------------------------
# abutment[]
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("edge, orientation", _ABUTMENT_CASES)
def test_abutment_places_an_oriented_target_from_its_final_edges(
    tmp_path, pdk_root, orientation, edge
):
    request = _inverter_request(
        tmp_path, pdk_root, _PLACEMENT_ONLY, p_orientation=orientation
    )
    request["rows"] = [{"order": ["n"]}]
    request["abutment"] = [{"a": "n", "b": "p", "gap_um": _GAP_UM, "edge": edge}]
    response = _execute(tmp_path, request)
    n_bbox, p_bbox = _pair(response, "n", "p")

    assert _gap(n_bbox, p_bbox, edge) == pytest.approx(_GAP_UM)
    # Never placed by a row: centered on the anchor across the gap axis
    # (sky130's deck declares no ongrid rule, so nothing snaps).
    axis = _perpendicular(edge)
    assert _center(p_bbox, axis) == pytest.approx(_center(n_bbox, axis))


@pytest.mark.parametrize("edge, orientation", _ABUTMENT_CASES)
def test_abutment_measures_from_the_oriented_anchor_s_final_edges(
    tmp_path, pdk_root, orientation, edge
):
    request = _inverter_request(
        tmp_path, pdk_root, _PLACEMENT_ONLY, p_orientation=orientation
    )
    request["rows"] = [{"order": ["p"]}]
    request["abutment"] = [{"a": "p", "b": "n", "gap_um": _GAP_UM, "edge": edge}]
    response = _execute(tmp_path, request)
    n_bbox, p_bbox = _pair(response, "n", "p")

    assert _gap(p_bbox, n_bbox, edge) == pytest.approx(_GAP_UM)
    axis = _perpendicular(edge)
    assert _center(n_bbox, axis) == pytest.approx(_center(p_bbox, axis))


# ---------------------------------------------------------------------------
# Manufacturing grid: the configured spacing and gap stay lower bounds
# ---------------------------------------------------------------------------

#: gf180mcu's deck declares a 0.005um ``ongrid`` grid, and its default
#: ``mos_array`` bbox runs ``-2.72..5.68`` in x, so an oriented neighbour is
#: both snapped and shifted. Off-grid by exactly one 0.003 ask.
_OFF_GRID_UM = 1.003
_GRID_UM = 0.005


def _gf180_request(
    tmp_path, gf180mcu_pdk_root, empty_netlist, orientation, rows, abutment
):
    groups = [
        {"id": "a", "devices": [], "generator": "mos_array"},
        {
            "id": "b",
            "devices": [],
            "generator": "mos_array",
            "orientation": orientation,
        },
    ]
    request = base._geometry_request(
        tmp_path, gf180mcu_pdk_root, empty_netlist, groups, rows, abutment
    )
    request["pdk"] = base._gf180mcu_pdk_spec(gf180mcu_pdk_root)
    return request


def _assert_on_grid(offset: dict) -> None:
    for value in offset.values():
        assert round(value / _GRID_UM) * _GRID_UM == pytest.approx(value, abs=1e-9)


@pytest.mark.parametrize("orientation", ["none", "mirror_x", "rotate_180"])
def test_row_spacing_stays_a_lower_bound_for_an_oriented_successor_on_grid(
    tmp_path, gf180mcu_pdk_root, empty_netlist, orientation
):
    request = _gf180_request(
        tmp_path,
        gf180mcu_pdk_root,
        empty_netlist,
        orientation,
        [{"order": ["a", "b"], "spacing_um": _OFF_GRID_UM}],
        [],
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    a_bbox, b_bbox = _pair(response, "a", "b")

    assert _gap(a_bbox, b_bbox, "right") >= _OFF_GRID_UM - 1e-9
    assert b_bbox["y0"] == pytest.approx(a_bbox["y0"])
    for group in response["device_groups"]:
        _assert_on_grid(group["offset_um"])
    assert any("snapped by" in w and "'b'" in w for w in response["warnings"])


@pytest.mark.parametrize(
    "edge, orientation",
    [
        ("right", "mirror_x"),
        ("left", "mirror_x"),
        ("top", "mirror_y"),
        ("bottom", "mirror_y"),
        ("top", "rotate_180"),
    ],
)
def test_abutment_gap_stays_a_lower_bound_for_an_oriented_target_on_grid(
    tmp_path, gf180mcu_pdk_root, empty_netlist, edge, orientation
):
    request = _gf180_request(
        tmp_path,
        gf180mcu_pdk_root,
        empty_netlist,
        orientation,
        [{"order": ["a"]}],
        [{"a": "a", "b": "b", "gap_um": _OFF_GRID_UM, "edge": edge}],
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    a_bbox, b_bbox = _pair(response, "a", "b")

    assert _gap(a_bbox, b_bbox, edge) >= _OFF_GRID_UM - 1e-9
    # Centered, to within the one grid step the perpendicular snap can move it.
    axis = _perpendicular(edge)
    assert abs(_center(b_bbox, axis) - _center(a_bbox, axis)) <= _GRID_UM + 1e-9
    for group in response["device_groups"]:
        _assert_on_grid(group["offset_um"])


# ---------------------------------------------------------------------------
# Agreement with the routed path and with the emitted instances
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("orientation", ["mirror_y", "rotate_180"])
def test_placement_only_and_routed_share_the_oriented_placement(
    tmp_path, pdk_root, orientation
):
    # ``mirror_x`` is ``test_layout_plan_execute_placement_only.py``'s own.
    placed = _execute(
        tmp_path,
        _inverter_request(
            tmp_path, pdk_root, _PLACEMENT_ONLY, p_orientation=orientation
        ),
    )
    routed = _execute(
        tmp_path,
        _inverter_request(tmp_path, pdk_root, _ROUTED, p_orientation=orientation),
        work_dir="work_routed",
    )

    for group_id, group in _groups(placed).items():
        other = _groups(routed)[group_id]
        assert group["offset_um"] == other["offset_um"]
        assert group["bbox_um"] == other["bbox_um"]
        assert group["ports"] == other["ports"]


@pytest.mark.parametrize("orientation", ["none", "mirror_x", "mirror_y", "rotate_180"])
def test_response_placement_matches_the_emitted_instances(
    tmp_path, pdk_root, orientation
):
    request = _inverter_request(
        tmp_path, pdk_root, _PLACEMENT_ONLY, p_orientation=orientation
    )
    response = _execute(tmp_path, request)
    layout, top = _top(response["gds_path"])
    drawn = _cell_regions(top, kdb.Trans())

    # The composed top is exactly each generated cell, oriented about its own
    # origin and then translated by the response's ``offset_um``.
    expected: dict[tuple[int, int], kdb.Region] = {}
    for group_id, group in _groups(response).items():
        _, cell = _top(str(tmp_path / "work" / f"{group_id}.gds"))
        trans = _placed_trans(group, _orientations(request)[group_id], layout.dbu)
        for key, region in _cell_regions(cell, trans).items():
            expected[key] = expected.get(key, kdb.Region()) + region
    assert not _geometry_difference(drawn, expected)
    assert drawn
