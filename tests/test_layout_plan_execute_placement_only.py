"""Placement-only execution: ``request.routing.enabled: false`` (issue
#11244).

A consumer that routes a plan with its own router needs the executor to
generate and place the groups and derive ``connectivity[]`` without drawing
a wire. These tests pin that contract: no route/via/landing-pad geometry,
every derived net reported unrouted *by request* without the exit-3 partial
success, every port still labelled, the placement identical to a routed run,
and the rejected request shapes. The composed-frame ``ports[]`` each group
reports are covered by ``test_layout_plan_composed_frame.py``.

PDK resolution uses a fabricated install under ``tmp_path`` as in
``test_layout_plan_execute.py``.
"""

from __future__ import annotations

import collections
import json

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.layout_plan_execute import (
    LayoutPlanExecuteError,
    execute_layout_plan_document,
    exit_code_for,
    partial_success,
)
from test_layout_plan_execute import (
    _GATE_RAIL_NETLIST,
    _gate_rail_request,
    _make_install,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_PLACEMENT_ONLY = {"enabled": False}
_ROUTED = {"layer_role": "metal", "width_um": 0.17}
_NOT_REQUESTED = "routing not requested"

#: A CMOS inverter. `A` wires both gates and `Y` both drains, so both signal
#: ports sit on a 2-pin ``connectivity[]`` net -- the ports a routed run
#: labels through the router's own net label. The `p` group is mirrored so
#: the reported ports exercise a non-default orientation.
_INVERTER_NETLIST = """
.subckt inverter A Y VPWR VGND
M1 Y A VGND VGND nfet L=0.15U W=0.42U
M2 Y A VPWR VPWR pfet L=0.15U W=0.42U
.ends
"""

_INVERTER_NETLIST_WITH_UNMAPPED_BULK = _INVERTER_NETLIST.replace(
    "M1 Y A VGND VGND nfet", "M1 Y A VGND VNW nfet"
)

_PORTS = {"A", "Y", "VPWR", "VGND"}

#: KLayout's own ``Trans`` codes, built independently of ``gen_compose``'s
#: ``_ORIENTATION_KDB_ARGS``: ``M90`` mirrors about the y-axis (``x -> -x``,
#: the ``mirror_x`` orientation), ``M0`` about the x-axis.
_ORIENTATION_TRANS = {
    "none": kdb.Trans.R0,
    "mirror_x": kdb.Trans.M90,
    "mirror_y": kdb.Trans.M0,
    "rotate_180": kdb.Trans.R180,
}


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root, "sky130A")
    return root


def _inverter_request(
    tmp_path,
    pdk_root,
    routing: dict | list | None,
    netlist: str = _INVERTER_NETLIST,
    p_orientation: str | None = "mirror_x",
) -> dict:
    (tmp_path / "inverter.spice").write_text(netlist)
    p_group = {
        "id": "p",
        "devices": ["2"],
        "generator": "mos_array",
        "params": {"rows": 1, "cols": 1, "dummy": 0},
    }
    if p_orientation is not None:
        p_group["orientation"] = p_orientation
    request = {
        "schema": "klt.layout_plan.request/1",
        "netlist": {"path": "inverter.spice", "top": "inverter"},
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "device_groups": [
            {
                "id": "n",
                "devices": ["1"],
                "generator": "mos_array",
                "params": {"rows": 1, "cols": 1, "dummy": 0},
            },
            p_group,
        ],
        "rows": [{"order": ["n", "p"], "spacing_um": 1.0}],
        "options": {
            "cell_name": "inverter_0",
            "output": str(tmp_path / "inverter_0.gds"),
        },
    }
    if routing is not None:
        request["routing"] = routing
    return request


def _execute(tmp_path, request, work_dir="work"):
    """Execute with a kept ``work_dir`` so each group's own ``klt gen`` GDS
    stays readable beside the composed stream."""
    return execute_layout_plan_document(
        request, request_dir=str(tmp_path), work_dir=str(tmp_path / work_dir)
    )


def _groups(response: dict) -> dict[str, dict]:
    return {group["id"]: group for group in response["device_groups"]}


def _port(group: dict, name: str) -> dict:
    """The ``ports[]`` entry ``name`` of one ``device_groups[]`` response entry."""
    return {port["name"]: port for port in group["ports"]}[name]


def _orientations(request: dict) -> dict[str, str]:
    """``{group id: orientation}`` as the plan declared it -- a placement
    decision the request owns, so the response does not echo it."""
    return {
        group["id"]: group.get("orientation", "none")
        for group in request["device_groups"]
    }


def _placed_trans(group: dict, orientation: str, dbu: float) -> kdb.Trans:
    """The group's own cell moved into composed-cell coordinates the way the
    response describes: oriented about its origin, then translated."""
    offset = group["offset_um"]
    return kdb.Trans(
        _ORIENTATION_TRANS[orientation],
        round(offset["x"] / dbu),
        round(offset["y"] / dbu),
    )


def _top(gds_path: str) -> tuple[kdb.Layout, kdb.Cell]:
    layout = kdb.Layout()
    layout.read(gds_path)
    return layout, layout.top_cell()


def _top_texts(top: kdb.Cell) -> list[tuple[str, kdb.Point]]:
    """``[(text, position)]`` of every text on the top cell itself, in stream
    order -- a list, so a duplicated label is visible too."""
    return [
        (shape.text_string, shape.text_trans.disp)
        for index in top.layout().layer_indexes()
        for shape in top.shapes(index).each()
        if shape.is_text()
    ]


def _layer_key(layout: kdb.Layout, index: int) -> tuple[int, int]:
    info = layout.get_info(index)
    return (info.layer, info.datatype)


def _cell_regions(cell: kdb.Cell, trans: kdb.Trans) -> dict:
    """Every drawn layer of ``cell`` (sub-cells included), transformed by
    ``trans``, as ``{(layer, datatype): Region}``; texts carry no polygon."""
    layout = cell.layout()
    regions: dict[tuple[int, int], kdb.Region] = {}
    for index in layout.layer_indexes():
        region = kdb.Region(cell.begin_shapes_rec(index)).transformed(trans)
        if not region.is_empty():
            regions[_layer_key(layout, index)] = region
    return regions


def _geometry_difference(a: dict, b: dict) -> int:
    """Total area (dbu^2) of the symmetric difference of two layer→Region
    maps. Region equality compares polygon sets literally, so one geometry
    read through two different transforms can differ there while being the
    same shape; the symmetric difference is empty exactly when it is."""
    area = 0
    for key in set(a) | set(b):
        area += (a.get(key, kdb.Region()) ^ b.get(key, kdb.Region())).area()
    return area


# ---------------------------------------------------------------------------
# The contract of a placement-only response
# ---------------------------------------------------------------------------


def test_placement_only_reports_every_derived_net_unrouted_by_request(
    tmp_path, pdk_root
):
    response = _execute(
        tmp_path, _inverter_request(tmp_path, pdk_root, _PLACEMENT_ONLY)
    )

    assert response["routing_enabled"] is False
    nets = {net["net"]: net for net in response["nets"]}
    # Both multi-pin nets are derived and listed with their pins, exactly as
    # a routed run would; nothing is routed, by request rather than failure.
    assert set(nets) == {"A", "Y"}
    assert nets["A"]["pins"] == [
        {"block": "n", "port": "U0_G"},
        {"block": "p", "port": "U0_G"},
    ]
    assert nets["Y"]["pins"] == [
        {"block": "n", "port": "U0_D"},
        {"block": "p", "port": "U0_D"},
    ]
    for net in nets.values():
        assert net["routed"] is False
        assert net["status"] == "unrouted"
        assert net["route_length_um"] is None
        assert [leg["reason"] for leg in net["legs"]] == [_NOT_REQUESTED]
    assert response["unrouted_nets"] == ["A", "Y"]
    assert response["unrouted_reasons"] == [
        {"net": "A", "reason": _NOT_REQUESTED},
        {"net": "Y", "reason": _NOT_REQUESTED},
    ]
    assert response["unmapped_netlist_nets"] == []
    # Unrouted on request is not a partial success.
    assert partial_success(response) is False
    assert exit_code_for(response) == 0


def test_placement_only_draws_nothing_but_the_placed_groups(tmp_path, pdk_root):
    request = _inverter_request(tmp_path, pdk_root, _PLACEMENT_ONLY)
    response = _execute(tmp_path, request)
    layout, top = _top(response["gds_path"])
    drawn = _cell_regions(top, kdb.Trans())

    # The composed top holds exactly the two generated cells, each oriented
    # and translated by its reported placement -- no route metal, via or
    # landing pad anywhere, on any layer.
    expected: dict[tuple[int, int], kdb.Region] = {}
    for group_id, group in _groups(response).items():
        group_layout, cell = _top(str(tmp_path / "work" / f"{group_id}.gds"))
        assert group_layout.dbu == layout.dbu
        trans = _placed_trans(group, _orientations(request)[group_id], layout.dbu)
        for key, region in _cell_regions(cell, trans).items():
            expected[key] = expected.get(key, kdb.Region()) + region
    assert set(drawn) == set(expected)
    assert not _geometry_difference(drawn, expected)
    assert drawn  # the comparison is over real geometry, not two empties

    # The top cell's own shapes are the port labels and nothing else.
    own_non_text = sum(
        1
        for index in layout.layer_indexes()
        for shape in top.shapes(index).each()
        if not shape.is_text()
    )
    assert own_non_text == 0
    assert response["drc_hints"]["min_spacing_um"] is None

    # The same request routed does draw on the top cell, so the empty top
    # above is the placement-only mode's doing, not the fixture's.
    routed = _execute(
        tmp_path,
        _inverter_request(tmp_path, pdk_root, _ROUTED),
        work_dir="work_routed",
    )
    assert routed["unrouted_nets"] == []
    _, routed_top = _top(routed["gds_path"])
    assert _geometry_difference(_cell_regions(routed_top, kdb.Trans()), drawn)


def test_placement_only_labels_multi_pin_ports_at_their_ports(tmp_path, pdk_root):
    response = _execute(
        tmp_path, _inverter_request(tmp_path, pdk_root, _PLACEMENT_ONLY)
    )
    layout, top = _top(response["gds_path"])
    groups = _groups(response)

    # Every declared port has a label, `A` and `Y` included: a routed run
    # gets those from the router's net label, which a placement-only run
    # does not draw, so `compose` labels them at their own port instead.
    labels = _top_texts(top)
    assert collections.Counter(text for text, _ in labels) == collections.Counter(
        _PORTS
    )
    pins = {pin["net"]: pin for pin in response["pins"]}
    assert set(pins) == _PORTS
    assert all(pin["labelled"] for pin in pins.values())
    assert not any("could not be routed" in w for w in response["warnings"])

    # Each label sits exactly where the response says its port is, in the
    # composed frame -- the position an external router lands on.
    positions = dict(labels)
    for net, pin in pins.items():
        port = _port(groups[pin["block"]], pin["port"])
        assert positions[net].x == pytest.approx(port["x_um"] / layout.dbu)
        assert positions[net].y == pytest.approx(port["y_um"] / layout.dbu)


def test_placement_only_reports_a_three_pin_bundle_port(tmp_path, pdk_root):
    # The gate-rail fixture: `VBIAS` is a 3-pin bundle net and a port, `D1`
    # a 2-pin net and a port. Neither is routed; all four ports labelled.
    request = _gate_rail_request(tmp_path, pdk_root, _GATE_RAIL_NETLIST)
    request["routing"] = dict(_PLACEMENT_ONLY)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    nets = {net["net"]: net for net in response["nets"]}
    assert set(nets) == {"D1", "VBIAS"}
    assert len(nets["VBIAS"]["pins"]) == 3
    assert all(net["status"] == "unrouted" for net in nets.values())
    assert sorted(response["unrouted_nets"]) == ["D1", "VBIAS"]
    assert {r["reason"] for r in response["unrouted_reasons"]} == {_NOT_REQUESTED}
    assert {pin["net"] for pin in response["pins"]} == {"VBIAS", "D1", "D2", "D3"}
    assert all(pin["labelled"] for pin in response["pins"])
    _, top = _top(response["gds_path"])
    assert {text for text, _ in _top_texts(top)} == {"VBIAS", "D1", "D2", "D3"}
    assert exit_code_for(response) == 0


# ---------------------------------------------------------------------------
# Relation to a routed run
# ---------------------------------------------------------------------------


def test_placement_only_matches_the_routed_placement(tmp_path, pdk_root):
    placed = _execute(tmp_path, _inverter_request(tmp_path, pdk_root, _PLACEMENT_ONLY))
    routed = _execute(
        tmp_path, _inverter_request(tmp_path, pdk_root, _ROUTED), work_dir="work_routed"
    )

    assert routed["routing_enabled"] is True
    assert routed["unrouted_nets"] == []
    for group_id, group in _groups(placed).items():
        other = _groups(routed)[group_id]
        assert group["offset_um"] == other["offset_um"]
        assert group["bbox_um"] == other["bbox_um"]
        assert group["ports"] == other["ports"]
    # `ports[]` is additive and present in the routed response too.
    assert all("ports" in group for group in routed["device_groups"])
    assert exit_code_for(routed) == 0


def test_enabled_true_routes_like_an_omitted_field(tmp_path, pdk_root):
    explicit = _execute(
        tmp_path, _inverter_request(tmp_path, pdk_root, {**_ROUTED, "enabled": True})
    )
    omitted = _execute(
        tmp_path, _inverter_request(tmp_path, pdk_root, None), work_dir="work_omitted"
    )
    assert explicit["routing_enabled"] is True
    for response in (explicit, omitted):
        assert response["unrouted_nets"] == []
        assert {net["net"] for net in response["nets"]} == {"A", "Y"}
        assert all(net["routed"] for net in response["nets"])
        assert exit_code_for(response) == 0
    assert _groups(explicit)["n"]["offset_um"] == _groups(omitted)["n"]["offset_um"]


def test_placement_only_with_unmapped_net_is_still_partial_success(tmp_path, pdk_root):
    # M1's bulk touches a net no port reaches: still exit 3, as in a run
    # that routes.
    request = _inverter_request(
        tmp_path,
        pdk_root,
        _PLACEMENT_ONLY,
        netlist=_INVERTER_NETLIST_WITH_UNMAPPED_BULK,
    )
    response = _execute(tmp_path, request)

    assert response["routing_enabled"] is False
    assert response["unmapped_netlist_nets"] == ["VNW"]
    assert response["unrouted_nets"] == ["A", "Y"]
    assert partial_success(response) is True
    assert exit_code_for(response) == 3


def test_partial_success_without_routing_enabled_keeps_its_meaning():
    # A response that predates the field, or a hand-built dict, still counts
    # every unrouted net.
    assert partial_success({"unrouted_nets": ["A"], "unmapped_netlist_nets": []})
    assert partial_success({"unrouted_nets": [], "unmapped_netlist_nets": ["VNW"]})
    assert not partial_success({"unrouted_nets": [], "unmapped_netlist_nets": []})


def test_placement_only_skips_the_route_fallback(tmp_path, pdk_root, monkeypatch):
    # Every net is unrouted, which a routed run would send to the verified
    # layer-assignment fallback; a placement-only run has nothing to retry.
    from klayout_tools import layout_plan_route_fallback

    def forbidden(*args, **kwargs):
        raise AssertionError("retry_partial_route must not run for placement only")

    monkeypatch.setattr(layout_plan_route_fallback, "retry_partial_route", forbidden)
    response = _execute(
        tmp_path, _inverter_request(tmp_path, pdk_root, _PLACEMENT_ONLY)
    )
    assert response["unrouted_nets"] == ["A", "Y"]


def test_placement_only_forwards_no_routing_to_compose(tmp_path, pdk_root, monkeypatch):
    from klayout_tools import layout_plan_ports as mod

    seen = {}
    real_compose = mod.compose

    def spy(compose_request, *args, **kwargs):
        seen["request"] = compose_request
        return real_compose(compose_request, *args, **kwargs)

    monkeypatch.setattr(mod, "compose", spy)
    _execute(tmp_path, _inverter_request(tmp_path, pdk_root, _PLACEMENT_ONLY))

    # `connectivity[]` still reaches compose (so `nets[]` is reported from
    # the derived pins); `routing` does not, which is compose's declare-only
    # request.
    assert seen["request"]["connectivity"]
    assert "routing" not in seen["request"]


# ---------------------------------------------------------------------------
# Rejected request shapes and the shell verb
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "routing",
    [
        {"enabled": False, "layer_role": "metal"},
        {"enabled": False, "width_um": 0.17},
        {"enabled": False, "cross_block_layer_role": "metal2"},
        {"enabled": False, "cross_block_width_um": 0.3},
        {"enabled": False, "nets": {"A": {"width_um": 0.2}}},
    ],
)
def test_placement_only_rejects_every_other_routing_key(tmp_path, pdk_root, routing):
    request = _inverter_request(tmp_path, pdk_root, routing)
    with pytest.raises(LayoutPlanExecuteError, match="cannot be combined with"):
        execute_layout_plan_document(request, request_dir=str(tmp_path))


@pytest.mark.parametrize("enabled", ["false", 0, 1, None, [], {}])
def test_enabled_must_be_a_boolean(tmp_path, pdk_root, enabled):
    request = _inverter_request(tmp_path, pdk_root, {"enabled": enabled})
    with pytest.raises(LayoutPlanExecuteError, match="enabled must be a boolean"):
        execute_layout_plan_document(request, request_dir=str(tmp_path))


def test_routing_must_still_be_a_json_object(tmp_path, pdk_root):
    request = _inverter_request(tmp_path, pdk_root, ["enabled", False])
    with pytest.raises(LayoutPlanExecuteError, match="routing must be a JSON object"):
        execute_layout_plan_document(request, request_dir=str(tmp_path))


def test_unknown_routing_key_is_still_rejected_beside_enabled(tmp_path, pdk_root):
    request = _inverter_request(tmp_path, pdk_root, {"enabled": False, "bogus": 1})
    with pytest.raises(LayoutPlanExecuteError, match="unknown field"):
        execute_layout_plan_document(request, request_dir=str(tmp_path))


def test_cli_placement_only_exits_0_and_says_so(tmp_path, pdk_root, capsys):
    request = _inverter_request(tmp_path, pdk_root, _PLACEMENT_ONLY)
    path = tmp_path / "req.json"
    path.write_text(json.dumps(request))

    code = main(["layout-plan", "execute", str(path), "--format", "json"])
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["routing_enabled"] is False
    assert payload["unrouted_nets"] == ["A", "Y"]
    assert payload == json.loads(json.dumps(_execute(tmp_path, request, "work_cli")))

    code = main(["layout-plan", "execute", str(path)])
    captured = capsys.readouterr()
    assert code == 0
    assert "routing: disabled (placement only)" in captured.out
