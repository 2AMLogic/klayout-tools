"""Tests for `klayout_tools.layout_plan_execute` (issue #1155, Phase C of
`docs/design/netlist-driven-layout-spike.md`).

PDK resolution is exercised against a fabricated open_pdks-layout install
under `tmp_path` (mirrors `test_gen.py`/`test_gen_compose.py`) -- CI never
downloads a real PDK.

Covers: per-group netlist-derived parameter resolution + override warning,
row-of-rows offset stacking (multi-row, all three `align` values), abutment
constraint solving (a never-row-placed group resolved purely via
`abutment[]`, and abutment overriding an already row-placed pair, with the
`warnings[]` entry it produces), derived connectivity feeding both the
two-pin and bundle (`route_bundle`) routing paths, `unmapped_netlist_nets[]`
reporting (a bulk-only net no device_groups[] port reaches), the exit-code
trichotomy (0/1/3), and the documented placement-coverage / empty-plan
error cases.
"""

from __future__ import annotations

import os

import pytest

from klayout_tools import pdk
from klayout_tools.extract import run_extract
from klayout_tools.layout_plan_execute import (
    LayoutPlanExecuteError,
    _resolve_group_params,
    execute_layout_plan_document,
    exit_code_for,
    partial_success,
)
from klayout_tools.layout_plan_ports import cap_array_draws_bank, cap_plate_from_digest


def _make_install(root, variant):
    variant_dir = root / variant
    (variant_dir / "libs.tech").mkdir(parents=True)
    return variant_dir


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root, "sky130A")
    return root


@pytest.fixture()
def gf180mcu_pdk_root(tmp_path):
    root = tmp_path / "gf180mcu_pdk_install"
    _make_install(root, "gf180mcuD")
    return root


def _write(tmp_path, name: str, text: str) -> str:
    path = tmp_path / name
    path.write_text(text)
    return str(path)


def _pdk_spec(pdk_root) -> dict:
    return {"variant": "sky130A", "root": str(pdk_root)}


def _gf180mcu_pdk_spec(gf180mcu_pdk_root) -> dict:
    return {"variant": "gf180mcuD", "root": str(gf180mcu_pdk_root)}


# A gate-rail netlist (mirrors `test_gen_compose.py`'s own
# `_gate_rail_blocks`/`_gate_rail_request` fixture shape, which is proven to
# route cleanly): three unit NFETs sharing one gate net (a 3-pin bundle),
# M1's drain wired to M2's source (a 2-pin net between adjacent blocks'
# facing ports), and every other terminal on its own unique net.
_GATE_RAIL_NETLIST = """
.subckt gate_rail VBIAS D1 D2 D3
M1 D1 VBIAS S1 S1 nfet L=0.28U W=0.42U
M2 D2 VBIAS D1 D1 nfet L=0.28U W=0.42U
M3 D3 VBIAS S3 S3 nfet L=0.28U W=0.42U
.ends
"""

# The same netlist, but M3's bulk ties to a net ("VNW") nothing else
# touches -- since a MOS `B`/bulk terminal is deliberately excluded from
# this module's per-device port map (scope decision 5), `VNW` has zero
# resolved pins and lands in `unmapped_netlist_nets[]`.
_GATE_RAIL_NETLIST_WITH_UNMAPPED_BULK = """
.subckt gate_rail VBIAS D1 D2 D3
M1 D1 VBIAS S1 S1 nfet L=0.28U W=0.42U
M2 D2 VBIAS D1 D1 nfet L=0.28U W=0.42U
M3 D3 VBIAS S3 VNW nfet L=0.28U W=0.42U
.ends
"""


def _gate_rail_groups() -> list[dict]:
    return [
        {
            "id": f"b{i}",
            "devices": [str(i)],
            "generator": "mos_array",
            "topology": "array",
            "params": {"rows": 1, "cols": 1, "dummy": 0, "gate_contact": True},
        }
        for i in (1, 2, 3)
    ]


def _gate_rail_request(tmp_path, pdk_root, netlist_text: str) -> dict:
    netlist_path = _write(tmp_path, "gate_rail.spice", netlist_text)
    return {
        "schema": "klt.layout_plan.request/1",
        "netlist": {"path": netlist_path, "top": "gate_rail"},
        "pdk": _pdk_spec(pdk_root),
        "device_groups": _gate_rail_groups(),
        "rows": [{"order": ["b1", "b2", "b3"], "spacing_um": 2.0, "align": "bottom"}],
        "routing": {"layer_role": "metal", "width_um": 0.42},
        "options": {
            "cell_name": "gate_rail_0",
            "output": str(tmp_path / "gate_rail_0.gds"),
        },
    }


# ---------------------------------------------------------------------------
# Full pipeline: connectivity (two-pin + bundle), exit-code trichotomy.
# ---------------------------------------------------------------------------


def test_execute_routes_two_pin_and_bundle_nets_full_success(tmp_path, pdk_root):
    request = _gate_rail_request(tmp_path, pdk_root, _GATE_RAIL_NETLIST)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["schema_version"] == 1
    assert os.path.isfile(response["gds_path"])
    assert response["unrouted_nets"] == []
    assert response["unmapped_netlist_nets"] == []
    assert partial_success(response) is False
    assert exit_code_for(response) == 0

    nets_by_name = {net["net"]: net for net in response["nets"]}
    assert set(nets_by_name) == {"D1", "VBIAS"}

    # D1: M1's drain (b1.U0_D) <-> M2's source (b2.U0_S) -- a 2-pin net.
    two_pin = nets_by_name["D1"]
    assert two_pin["routed"] is True
    assert {(p["block"], p["port"]) for p in two_pin["pins"]} == {
        ("b1", "U0_D"),
        ("b2", "U0_S"),
    }

    # VBIAS: all three gates -- a 3-pin bundle net, routed via
    # gen_compose.route_bundle() as a 2-leg spanning tree (issue #1073),
    # never a second, separate call from this module.
    bundle = nets_by_name["VBIAS"]
    assert bundle["routed"] is True
    assert len(bundle["legs"]) == 2
    assert all(leg["routed"] for leg in bundle["legs"])
    assert {(p["block"], p["port"]) for p in bundle["pins"]} == {
        ("b1", "U0_G"),
        ("b2", "U0_G"),
        ("b3", "U0_G"),
    }

    # device_groups[] response extends gen_compose's blocks[] shape with
    # resolved_params/devices, per the spike's response field table.
    by_id = {g["id"]: g for g in response["device_groups"]}
    assert by_id["b1"]["devices"] == [{"name": "1", "device_class": "NFET"}]
    assert by_id["b1"]["resolved_params"]["l_um"] == pytest.approx(0.28)
    assert by_id["b1"]["resolved_params"]["w_um"] == pytest.approx(0.42)
    # mos_array is one of the two generators that actually declares a
    # `params.topology` field (_TOPOLOGY_PARAM_GENERATORS) -- the plan's
    # declared `topology: "array"` must still reach `klt gen`'s params
    # unchanged (issue #1160's second acceptance criterion).
    assert by_id["b1"]["resolved_params"]["topology"] == "array"
    assert "offset_um" in by_id["b1"] and "bbox_um" in by_id["b1"]


def test_execute_reports_unmapped_netlist_net_as_partial_success(tmp_path, pdk_root):
    request = _gate_rail_request(
        tmp_path, pdk_root, _GATE_RAIL_NETLIST_WITH_UNMAPPED_BULK
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    # Every net that *does* resolve still routes cleanly -- only the
    # bulk-only net is affected.
    assert response["unrouted_nets"] == []
    assert response["unmapped_netlist_nets"] == ["VNW"]
    assert partial_success(response) is True
    assert exit_code_for(response) == 3


def test_execute_reports_same_facing_pins_as_unrouted_partial_success(
    tmp_path, pdk_root
):
    # `routing.nets` pins this net's plane: no #6920 climb (#1655).
    netlist = """
.subckt gate_rail VBIAS D1 D2 D3
M1 D1 VBIAS VSS VSS nfet L=0.28U W=0.42U
M2 D2 VBIAS VSS VSS nfet L=0.28U W=0.42U
M3 D3 VBIAS VSS VSS nfet L=0.28U W=0.42U
.ends
"""
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    request["routing"]["nets"] = {"VSS": {"layer_role": "metal"}}
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert "VSS" in response["unrouted_nets"]
    assert partial_success(response) is True
    assert exit_code_for(response) == 3


# device_groups[].orientation (#1166) must actually reach compose() through
# this module's Phase C execution path, not just be validated/echoed by Phase
# B (`layout_plan.validate_layout_plan`) -- the same same-facing-drain
# scenario `test_gen_compose.py`'s
# `test_compose_same_facing_drain_net_is_unrouted_without_orientation` /
# `test_compose_mirrored_block_routes_same_facing_drain_net_and_is_drc_clean`
# pair exercises directly against `compose()`, driven here end to end from a
# netlist-derived `klt.layout_plan.request/1` document instead.
_SAME_FACING_DRAIN_NETLIST = """
.subckt inverter VOUT
M1 VOUT G1 S1 S1 nfet L=0.28U W=0.42U
M2 VOUT G2 S2 S2 nfet L=0.28U W=0.42U
.ends
"""


def _same_facing_drain_groups(p_orientation=None) -> list[dict]:
    p_group = {
        "id": "p",
        "devices": ["2"],
        "generator": "mos_array",
        "params": {"rows": 1, "cols": 1, "dummy": 0},
    }
    if p_orientation is not None:
        p_group["orientation"] = p_orientation
    return [
        {
            "id": "n",
            "devices": ["1"],
            "generator": "mos_array",
            "params": {"rows": 1, "cols": 1, "dummy": 0},
        },
        p_group,
    ]


def _same_facing_drain_request(tmp_path, pdk_root, p_orientation=None) -> dict:
    netlist_path = _write(tmp_path, "inverter.spice", _SAME_FACING_DRAIN_NETLIST)
    return {
        "netlist": {"path": netlist_path, "top": "inverter"},
        "pdk": _pdk_spec(pdk_root),
        "device_groups": _same_facing_drain_groups(p_orientation),
        "rows": [{"order": ["n", "p"], "spacing_um": 1.0}],
        "routing": {"layer_role": "metal", "width_um": 0.17},
        "options": {
            "cell_name": "inverter_0",
            "output": str(tmp_path / "inverter_0.gds"),
        },
    }


def test_execute_same_facing_drain_net_routes_via_plane_climb_without_orientation(
    tmp_path, pdk_root
):
    # Same-facing drains now route via #6920's plane climb by default.
    request = _same_facing_drain_request(tmp_path, pdk_root)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    nets_by_name = {net["net"]: net for net in response["nets"]}
    assert nets_by_name["VOUT"]["routed"] is True


def test_execute_group_orientation_reaches_compose_and_routes_same_facing_drain_net(
    tmp_path, pdk_root
):
    request = _same_facing_drain_request(tmp_path, pdk_root, p_orientation="mirror_x")
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    nets_by_name = {net["net"]: net for net in response["nets"]}
    assert nets_by_name["VOUT"]["routed"] is True


# ---------------------------------------------------------------------------
# request.routing (#1502): `_resolve_routing_spec()` forwards
# `cross_block_layer_role` through to `gen_compose.compose()` instead of
# silently dropping it, and rejects an unrecognised `request.routing` key.
# ---------------------------------------------------------------------------

# An 8-unit bjt_array bussing three emitters (devices 0/1/2) into one shared
# node "EBUS" -- a real netlist-derived reproduction of the same self-net
# same-block pad crossing `test_gen_compose.py`'s own
# `test_compose_rejects_self_net_that_crosses_another_pad_on_same_block` /
# `test_compose_cross_block_layer_role_routes_the_exact_433_reproduction`
# pair exercises directly against `compose()`: `route_bundle()` (issue #1073)
# resolves this 3-pin bundle net into two adjacent legs (0-1, 1-2), each one
# routed via `route_two_pin`, and each one's backbone jogs directly over the
# base pad sitting between the two emitters it connects. Every other
# terminal (base, collector) is unique/shared-but-unmapped so no other net
# competes for the same routing.
_BJT_BUS_NETLIST = """
.subckt bjt_bus C B0 B1 B2 B3 B4 B5 B6 B7 Q3E Q4E Q5E Q6E Q7E EBUS
Q0 C B0 EBUS qnpn
Q1 C B1 EBUS qnpn
Q2 C B2 EBUS qnpn
Q3 C B3 Q3E qnpn
Q4 C B4 Q4E qnpn
Q5 C B5 Q5E qnpn
Q6 C B6 Q6E qnpn
Q7 C B7 Q7E qnpn
.ends
"""


def _bjt_bus_request(tmp_path, pdk_root, routing: dict) -> dict:
    netlist_path = _write(tmp_path, "bjt_bus.spice", _BJT_BUS_NETLIST)
    return {
        "schema": "klt.layout_plan.request/1",
        "netlist": {"path": netlist_path, "top": "bjt_bus"},
        "pdk": _pdk_spec(pdk_root),
        "device_groups": [
            {
                "id": "arr",
                "devices": [str(i) for i in range(8)],
                "generator": "bjt_array",
                "topology": "array",
                "params": {
                    "rows": 1,
                    "cols": 8,
                    "dummy": 0,
                    "add_collector_ring": False,
                },
            }
        ],
        "rows": [{"order": ["arr"], "spacing_um": 1.0}],
        "routing": routing,
        "options": {
            "cell_name": "bjt_bus_0",
            "output": str(tmp_path / "bjt_bus_0.gds"),
        },
    }


def test_execute_self_net_crossing_leg_routes_via_the_automatic_climb(
    tmp_path, pdk_root
):
    # #1502's fixture: the climb (#6912) lifts the #433 self-net class, so
    # default routing succeeds (same-plane pins: self_net_climb tests).
    request = _bjt_bus_request(
        tmp_path, pdk_root, {"layer_role": "metal", "width_um": 0.17}
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert response["unrouted_nets"] == []
    nets_by_name = {net["net"]: net for net in response["nets"]}
    assert nets_by_name["EBUS"]["routed"] is True
    assert all(leg["routed"] for leg in nets_by_name["EBUS"]["legs"])


def test_execute_cross_block_layer_role_routes_the_self_net_crossing_leg(
    tmp_path, pdk_root
):
    # Byte-identical request to the test above except for
    # `routing.cross_block_layer_role: "metal2"` -- before issue #1502 this
    # field was silently dropped by `_resolve_routing_spec()` and never
    # reached `compose()` at all, so this request produced the identical
    # `unrouted_nets == ["EBUS"]` result as the unqualified request above.
    request = _bjt_bus_request(
        tmp_path,
        pdk_root,
        {
            "layer_role": "metal",
            "width_um": 0.17,
            "cross_block_layer_role": "metal2",
        },
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    nets_by_name = {net["net"]: net for net in response["nets"]}
    ebus = nets_by_name["EBUS"]
    assert ebus["routed"] is True
    assert all(leg["routed"] for leg in ebus["legs"])


def test_resolve_routing_spec_rejects_unknown_key(tmp_path, pdk_root):
    request = _bjt_bus_request(
        tmp_path,
        pdk_root,
        {"layer_role": "metal", "width_um": 0.17, "bogus_key": "oops"},
    )
    with pytest.raises(LayoutPlanExecuteError, match="unknown field"):
        execute_layout_plan_document(request, request_dir=str(tmp_path))


def test_resolve_routing_spec_rejects_non_string_cross_block_layer_role(
    tmp_path, pdk_root
):
    request = _bjt_bus_request(
        tmp_path,
        pdk_root,
        {"layer_role": "metal", "width_um": 0.17, "cross_block_layer_role": 42},
    )
    with pytest.raises(LayoutPlanExecuteError, match="cross_block_layer_role"):
        execute_layout_plan_document(request, request_dir=str(tmp_path))


# ---------------------------------------------------------------------------
# request.routing.cross_block_width_um (#1620): a second, independent width
# knob for legs that fall back to cross_block_layer_role -- `width_um` no
# longer has to satisfy the cross layer's own (possibly stricter) deck
# minimum just because a cross_block_layer_role is named.
# ---------------------------------------------------------------------------


def test_resolve_routing_spec_rejects_non_positive_cross_block_width_um(
    tmp_path, pdk_root
):
    request = _bjt_bus_request(
        tmp_path,
        pdk_root,
        {
            "layer_role": "metal",
            "width_um": 0.17,
            "cross_block_layer_role": "metal2",
            "cross_block_width_um": 0,
        },
    )
    with pytest.raises(LayoutPlanExecuteError, match="cross_block_width_um"):
        execute_layout_plan_document(request, request_dir=str(tmp_path))


def test_resolve_routing_spec_rejects_non_numeric_cross_block_width_um(
    tmp_path, pdk_root
):
    request = _bjt_bus_request(
        tmp_path,
        pdk_root,
        {
            "layer_role": "metal",
            "width_um": 0.17,
            "cross_block_layer_role": "metal2",
            "cross_block_width_um": "0.3",
        },
    )
    with pytest.raises(LayoutPlanExecuteError, match="cross_block_width_um"):
        execute_layout_plan_document(request, request_dir=str(tmp_path))


def test_execute_cross_block_width_um_is_forwarded_and_used(tmp_path, pdk_root):
    # Byte-identical to test_execute_cross_block_layer_role_routes_the_self_
    # net_crossing_leg above except for the explicit `cross_block_width_um`
    # -- before issue #1620 this key did not exist at all (a usage error, see
    # test_resolve_routing_spec_rejects_unknown_key); it must now reach
    # `gen_compose.compose()` and actually govern the cross-block leg's own
    # drawn width, independent of `routing.width_um`.
    request = _bjt_bus_request(
        tmp_path,
        pdk_root,
        {
            "layer_role": "metal",
            "width_um": 0.17,
            "cross_block_layer_role": "metal2",
            "cross_block_width_um": 0.3,
        },
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    nets_by_name = {net["net"]: net for net in response["nets"]}
    ebus = nets_by_name["EBUS"]
    assert ebus["routed"] is True
    assert all(leg["routed"] for leg in ebus["legs"])


# ---------------------------------------------------------------------------
# Per-group parameter resolution: netlist-derived sizing + override warning.
# ---------------------------------------------------------------------------


def test_resolve_group_params_netlist_derived_and_override_warning(tmp_path, pdk_root):
    netlist = """
.subckt one_fet D G
M1 D G VSS VSS nfet L=0.5U W=2U
.ends
"""
    netlist_path = _write(tmp_path, "one_fet.spice", netlist)
    request = {
        "netlist": {"path": netlist_path, "top": "one_fet"},
        "pdk": _pdk_spec(pdk_root),
        "device_groups": [
            {
                "id": "m1",
                "devices": ["1"],
                "generator": "mos_array",
                "params": {"rows": 1, "cols": 1, "dummy": 0, "w_um": 3.0},
            }
        ],
        "rows": [{"order": ["m1"], "spacing_um": 0.0}],
        "options": {"output": str(tmp_path / "one_fet_0.gds")},
    }
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    group = response["device_groups"][0]
    # l_um is netlist-derived (no override); w_um is the caller's override,
    # which diverges from the netlist's own W=2U -- flagged, not silent.
    assert group["resolved_params"]["l_um"] == pytest.approx(0.5)
    assert group["resolved_params"]["w_um"] == pytest.approx(3.0)
    assert any(
        "params.w_um override" in warning and "diverges" in warning
        for warning in response["warnings"]
    )


# --- cap_array plate derived from the netlist capacitor's A/P (issue #8615) --- #

#: The issue's own capacitor (``tests/data/glitch_filter_mixed_sky130.spice``):
#: ``netlist_normalize`` carries its ``W``/``L`` onto ``A=81``, ``P=36`` and
#: the digest keeps only that pair.
_MIM_CAP_W9_L9 = "XC1 RC GND sky130_fd_pr__cap_mim_m3_1 W=9 L=9 MF=1 m=1"
_MIM_CAP_CLASS = "SKY130_FD_PR__MODEL__CAP_MIM"


def _one_cap_request(
    tmp_path,
    pdk_root,
    cap_card: str,
    params: dict | None = None,
    *,
    device_class: str = _MIM_CAP_CLASS,
    subckt_call: bool = True,
) -> dict:
    netlist_path = _write(
        tmp_path, "one_cap.spice", f".subckt one_cap RC GND\n{cap_card}\n.ends\n"
    )
    group: dict = {
        "id": "c1",
        "devices": [{"name": "1", "device_class": device_class}],
        "generator": "cap_array",
    }
    if params:
        group["params"] = params
    netlist: dict = {"path": netlist_path, "top": "one_cap"}
    if subckt_call:
        netlist.update({"form": "subckt-call", "deck": "sky130"})
    return {
        "netlist": netlist,
        "pdk": _pdk_spec(pdk_root),
        "device_groups": [group],
        "rows": [{"order": ["c1"], "spacing_um": 0.0}],
        "options": {"output": str(tmp_path / "one_cap_0.gds")},
    }


def _cap_plate_warnings(response) -> list[str]:
    return [w for w in response["warnings"] if "plate" in w]


_BANK_WARNING = (
    "device_groups (id 'c1'): plate size not derived from the netlist -- "
    "cap_array with connect='parallel' or stack > 1 draws its declared "
    "device(s) as one shared-plate bank whose A/P describe the whole bank, "
    "not a unit plate; set params.plate_w_um/plate_h_um explicitly (the "
    "generator default applies otherwise)"
)


def test_cap_array_plate_is_derived_from_the_netlist_capacitor(tmp_path, pdk_root):
    # Pre-fix, `resolved_params` was `{"num": 1}` and the generator's 5 x 5
    # default was drawn for an 81 um^2 netlist device -- silently.
    request = _one_cap_request(tmp_path, pdk_root, _MIM_CAP_W9_L9, {"num": 1})
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    resolved = response["device_groups"][0]["resolved_params"]
    assert resolved["plate_w_um"] == pytest.approx(9.0)
    assert resolved["plate_h_um"] == pytest.approx(9.0)
    assert _cap_plate_warnings(response) == []
    extracted = run_extract(request["options"]["output"], "sky130")
    cap = [
        d for d in extracted["devices"] if d["class"] == "sky130_fd_pr__model__cap_mim"
    ]
    assert len(cap) == 1
    assert cap[0]["params"]["area_um2"] == pytest.approx(81.0)
    assert cap[0]["params"]["perimeter_um"] == pytest.approx(36.0)


def test_cap_array_non_square_plate_takes_the_larger_root_as_width(tmp_path, pdk_root):
    # `W=4 L=10` digests as A=40, P=28, which carries no orientation; the
    # documented convention puts the larger root on `plate_w_um`.
    request = _one_cap_request(
        tmp_path,
        pdk_root,
        "XC1 RC GND sky130_fd_pr__cap_mim_m3_1 W=4 L=10 MF=1 m=1",
        {"num": 1},
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    resolved = response["device_groups"][0]["resolved_params"]
    assert resolved["plate_w_um"] == pytest.approx(10.0)
    assert resolved["plate_h_um"] == pytest.approx(4.0)
    assert _cap_plate_warnings(response) == []


def test_cap_array_plate_override_wins_and_warns_on_divergence(tmp_path, pdk_root):
    request = _one_cap_request(
        tmp_path,
        pdk_root,
        _MIM_CAP_W9_L9,
        {"num": 1, "plate_w_um": 5.0, "plate_h_um": 5.0},
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    resolved = response["device_groups"][0]["resolved_params"]
    assert resolved["plate_w_um"] == pytest.approx(5.0)
    assert resolved["plate_h_um"] == pytest.approx(5.0)
    assert _cap_plate_warnings(response) == [
        "device_groups (id 'c1').params.plate_w_um override (5.0) diverges from "
        "the netlist-derived value (9.0)",
        "device_groups (id 'c1').params.plate_h_um override (5.0) diverges from "
        "the netlist-derived value (9.0)",
    ], response["warnings"]


def test_cap_array_unsized_netlist_capacitor_keeps_the_default_and_warns(
    tmp_path, pdk_root
):
    # A bare `C1 n1 n2 <farads>` card digests as A=0, P=0 (KLayout's "unset"
    # zero): nothing to solve, so the generator default stays -- never a
    # zero-sized plate -- and the omission is named instead of silent.
    request = _one_cap_request(
        tmp_path,
        pdk_root,
        "C1 RC GND 1p",
        {"num": 1},
        device_class="CAP",
        subckt_call=False,
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    resolved = response["device_groups"][0]["resolved_params"]
    assert "plate_w_um" not in resolved and "plate_h_um" not in resolved
    assert _cap_plate_warnings(response) == [
        "device_groups (id 'c1'): plate size not derived for cap_array device '1' "
        "-- the netlist capacitor reports A=0.0, P=0.0, which carries no plate "
        "geometry; the generator default (or a params override) applies"
    ], response["warnings"]


def test_cap_array_parallel_bank_gets_no_derived_plate_and_warns(tmp_path, pdk_root):
    # connect='parallel' draws ONE two-terminal bank of num x C_unit, so the
    # netlist A/P describe the bank, not a unit plate: nothing is derived.
    request = _one_cap_request(
        tmp_path, pdk_root, _MIM_CAP_W9_L9, {"num": 2, "connect": "parallel"}
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    resolved = response["device_groups"][0]["resolved_params"]
    assert "plate_w_um" not in resolved and "plate_h_um" not in resolved
    assert _cap_plate_warnings(response) == [_BANK_WARNING], response["warnings"]


def _mim_digest_devices(
    area: float = 81.0, perimeter: float = 36.0, name: str = "1"
) -> dict:
    return {
        (name, _MIM_CAP_CLASS): {
            "terminals": {"A": "RC", "B": "GND"},
            "params": {"C": 0.0, "A": area, "P": perimeter},
        }
    }


def _cap_group(devices=None) -> dict:
    return {
        "id": "c1",
        "generator": "cap_array",
        "devices": devices
        if devices is not None
        else [{"name": "1", "device_class": _MIM_CAP_CLASS}],
    }


def test_resolve_group_params_stack_bank_skips_the_plate_and_warns():
    # stack=2 needs a real second-level PDK family to generate, so the skip
    # itself is checked on the resolver.
    resolved, warnings = _resolve_group_params(
        _cap_group(), _mim_digest_devices(), {"num": 1, "stack": 2}
    )
    assert resolved == {"num": 1, "stack": 2}
    assert warnings == [_BANK_WARNING]


def test_resolve_group_params_bank_with_no_declared_device_is_silent():
    # Nothing is netlist-derived for a device-less group anyway, so the bank
    # notice would only be noise.
    resolved, warnings = _resolve_group_params(
        _cap_group([]), _mim_digest_devices(), {"connect": "parallel"}
    )
    assert resolved == {"connect": "parallel"}
    assert warnings == []


def test_resolve_group_params_cap_devices_disagreeing_on_the_plate():
    # Two capacitors of different sizes in one matched group: the first
    # device's plate wins and the existing disagreement warning fires.
    digest_devices = {
        **_mim_digest_devices(81.0, 36.0, "1"),
        **_mim_digest_devices(25.0, 20.0, "2"),
    }
    group = _cap_group(
        [
            {"name": "1", "device_class": _MIM_CAP_CLASS},
            {"name": "2", "device_class": _MIM_CAP_CLASS},
        ]
    )
    resolved, warnings = _resolve_group_params(group, digest_devices, {"num": 2})
    assert resolved == {"plate_w_um": 9.0, "plate_h_um": 9.0, "num": 2}
    assert warnings == [
        "device_groups (id 'c1'): devices disagree on netlist-derived 'plate_w_um' "
        "(device '2' reports 5.0, an earlier device in this group already resolved "
        "9.0) -- using 9.0",
        "device_groups (id 'c1'): devices disagree on netlist-derived 'plate_h_um' "
        "(device '2' reports 5.0, an earlier device in this group already resolved "
        "9.0) -- using 9.0",
    ]


@pytest.mark.parametrize(
    ("device_params", "expected"),
    [
        ({"A": 81.0, "P": 36.0}, {"plate_w_um": 9.0, "plate_h_um": 9.0}),
        ({"A": 40.0, "P": 28.0}, {"plate_w_um": 10.0, "plate_h_um": 4.0}),
        # A discriminant a hair negative from float rounding is clamped to
        # the square rather than rejected...
        ({"A": 81.0 * (1 + 1e-12), "P": 36.0}, {"plate_w_um": 9.0, "plate_h_um": 9.0}),
    ],
)
def test_cap_plate_from_digest_solves_the_rectangle(device_params, expected):
    params, reason = cap_plate_from_digest(device_params)
    assert reason is None
    assert params == pytest.approx(expected)


@pytest.mark.parametrize(
    "device_params",
    [
        {"C": 1e-12, "A": 0.0, "P": 0.0},  # a bare `C1 n1 n2 <farads>` card
        {"A": 81.0, "P": 0.0},  # P unset
        {"A": 0.0, "P": 36.0},  # A unset
        {},  # a class whose digest exposes neither
        {"A": "81", "P": "36"},  # non-numeric
        {"A": 100.0, "P": 10.0},  # no rectangle: A above the square's (P/4)**2
        {"A": 81.0 * (1 + 1e-6), "P": 36.0},  # ...but a real one is rejected
    ],
)
def test_cap_plate_from_digest_names_why_no_plate_is_derived(device_params):
    params, reason = cap_plate_from_digest(device_params)
    assert params == {}
    assert reason is not None
    assert f"A={device_params.get('A')!r}, P={device_params.get('P')!r}" in reason


@pytest.mark.parametrize(
    ("params", "draws_bank"),
    [
        ({}, False),
        ({"connect": "independent", "stack": 1}, False),
        ({"connect": "parallel"}, True),
        ({"stack": 2}, True),
        ({"connect": "parallel", "stack": 2}, True),
    ],
)
def test_cap_array_draws_bank(params, draws_bank):
    assert cap_array_draws_bank(params) is draws_bank


# --- device_class vs. resolved-generator-output consistency (issue #1731) --- #


#: `rm1`/`ppolyf_u` (unlike sky130's `res_generic_m1`/`res_generic_po`) are
#: themselves real gf180mcu subcircuit names `netlist_normalize.py` already
#: auto-resolves with no `reference.deck`/`device_map` override needed (see
#: `klayout_tools.decks.gf180mcu`'s own `ResistorDevice(name="rm1", ...)`
#: comment -- "gf180mcu_fd_pr__rm1 (subckt \"rm1\")") -- using them keeps
#: these fixtures minimal.
def _one_res_request(
    tmp_path, gf180mcu_pdk_root, model: str, params: dict | None = None
) -> dict:
    netlist = f"""
.subckt one_res A B
XR1 A B {model} l=4u w=1u
.ends
"""
    netlist_path = _write(tmp_path, "one_res.spice", netlist)
    group: dict = {
        "id": "r1",
        "devices": [{"name": "1", "device_class": model.upper()}],
        "generator": "res_array",
    }
    if params:
        group["params"] = params
    return {
        "netlist": {"path": netlist_path, "top": "one_res", "form": "subckt-call"},
        "pdk": _gf180mcu_pdk_spec(gf180mcu_pdk_root),
        "device_groups": [group],
        "rows": [{"order": ["r1"], "spacing_um": 0.0}],
        "options": {"output": str(tmp_path / "one_res_0.gds")},
    }


def test_metal_resistor_device_class_with_no_metal_level_override_warns(
    tmp_path, gf180mcu_pdk_root
):
    """A `device_groups[]` entry declaring a metal-layer resistor
    `device_class` (`rm1`, gf180mcu's `metal_level=1` device) but routed
    through `res_array` with no `params.metal_level` override used to
    silently draw the generator's default poly-body resistor (`ppolyf_u`)
    instead -- no error, no `warnings[]` entry (issue #1731). This must now
    surface a `warnings[]` entry naming both the declared and the
    actually-drawn class."""
    request = _one_res_request(tmp_path, gf180mcu_pdk_root, "rm1")

    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert any(
        "device_class 'RM1'" in w and "draw 'ppolyf_u' instead" in w
        for w in response["warnings"]
    )
    # The layout really was drawn poly-body (the silent-substitution bug's
    # own symptom) -- confirms the warning describes the *actual* mismatch,
    # not a false alarm.
    assert "metal_level" not in response["device_groups"][0]["resolved_params"]


def test_metal_resistor_device_class_with_matching_metal_level_no_warning(
    tmp_path, gf180mcu_pdk_root
):
    """The same plan as above, but with the required `params.metal_level: 1`
    override -- the resolved generator output now matches the declared
    `device_class`, so no mismatch warning fires."""
    request = _one_res_request(
        tmp_path, gf180mcu_pdk_root, "rm1", params={"metal_level": 1}
    )

    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert not any("device_class" in w and "draw" in w for w in response["warnings"])
    assert response["device_groups"][0]["resolved_params"]["metal_level"] == 1


def test_poly_device_class_with_default_params_no_warning(tmp_path, gf180mcu_pdk_root):
    """A plan whose declared `device_class` already matches the default
    poly-body device (`ppolyf_u`, `params.metal_level` omitted) must not
    warn -- the guard only fires on a genuine mismatch."""
    request = _one_res_request(tmp_path, gf180mcu_pdk_root, "ppolyf_u")

    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert not any("device_class" in w and "draw" in w for w in response["warnings"])


def test_plain_element_resistor_device_class_never_warns(tmp_path, gf180mcu_pdk_root):
    """A `form: "plain-element"` netlist's bare `R1 A B 1k` digests to
    KLayout's own generic `"RES"` class, which names a device *kind*, not a
    PDK device class -- it can neither confirm nor contradict what
    `res_array` drew, so the issue-#1731 guard must stay silent rather than
    warn "declares RES, draws ppolyf_u" on every plain-element plan."""
    netlist_path = _write(
        tmp_path,
        "plain_res.spice",
        """
.subckt plain_res A B
R1 A B 1k
.ends
""",
    )
    request = {
        "netlist": {"path": netlist_path, "top": "plain_res"},
        "pdk": _gf180mcu_pdk_spec(gf180mcu_pdk_root),
        "device_groups": [
            {
                "id": "r1",
                "devices": [{"name": "1", "device_class": "RES"}],
                "generator": "res_array",
            }
        ],
        "rows": [{"order": ["r1"], "spacing_um": 0.0}],
        "options": {"output": str(tmp_path / "plain_res_0.gds")},
    }

    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert not any("device_class" in w and "draw" in w for w in response["warnings"])


def test_metal_level_explicit_invalid_override_still_hard_rejects(
    tmp_path, gf180mcu_pdk_root
):
    """An explicitly-invalid `params.metal_level` override must continue to
    hard-reject exactly as before this issue's guard was added (no
    regression to `gen.py`'s own `_metal_res_layers`/structural-bound
    checks) -- the new warnings[]-based guard is additive, never a
    replacement for an existing hard error."""
    request = _one_res_request(
        tmp_path, gf180mcu_pdk_root, "rm1", params={"metal_level": 99}
    )

    with pytest.raises(LayoutPlanExecuteError, match="metal_level"):
        execute_layout_plan_document(request, request_dir=str(tmp_path))


def test_diff_pair_group_with_declared_topology_executes_successfully(
    tmp_path, pdk_root
):
    """`diff_pair` declares no `params.topology` of its own -- Phase B's
    `_GENERATOR_TOPOLOGY_SUPPORT` nonetheless accepts `topology:
    "common_centroid"` on a `diff_pair` group as a plan-level assertion
    that already matches what the generator always draws. Before issue
    #1160, `_resolve_group_params` injected that declared topology into
    every group's `params` unconditionally, so this exact plan reached
    `klt gen` with an unknown `params.topology` and died with
    `LayoutPlanExecuteError` in Phase C despite passing Phase B validation.

    `W=1U` (rather than the PDK's minimum-size `0.42U`) is deliberate: with
    the default `splits=2`, the netlist-derived `w_um` is auto-divided
    (issue #1165) to `0.5`, which must still clear `diff_pair`'s own
    `UNIT_MIN_W_UM=0.42` structural floor.
    """
    netlist = """
.subckt one_fet D G
M1 D G VSS VSS nfet L=0.28U W=1U
.ends
"""
    netlist_path = _write(tmp_path, "one_fet.spice", netlist)
    request = {
        "netlist": {"path": netlist_path, "top": "one_fet"},
        "pdk": _pdk_spec(pdk_root),
        "device_groups": [
            {
                "id": "dp",
                "devices": ["1"],
                "generator": "diff_pair",
                "topology": "common_centroid",
            }
        ],
        "rows": [{"order": ["dp"], "spacing_um": 0.0}],
        "options": {"output": str(tmp_path / "diff_pair_0.gds")},
    }

    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["schema_version"] == 1
    assert os.path.isfile(response["gds_path"])

    group = response["device_groups"][0]
    # The declared topology is accepted (no error, no warning -- it already
    # matches diff_pair's always-common-centroid layout) but never injected
    # into `params`, since `diff_pair` has no `params.topology` field for
    # `klt gen` to accept.
    assert "topology" not in group["resolved_params"]
    assert not any("topology" in warning for warning in response["warnings"])


def _one_fet_diff_pair_request(tmp_path, pdk_root, w_spice: str, params: dict) -> dict:
    netlist = f"""
.subckt one_fet D G
M1 D G VSS VSS nfet L=0.28U {w_spice}
.ends
"""
    netlist_path = _write(tmp_path, "one_fet.spice", netlist)
    return {
        "netlist": {"path": netlist_path, "top": "one_fet"},
        "pdk": _pdk_spec(pdk_root),
        "device_groups": [
            {
                "id": "dp",
                "devices": ["1"],
                "generator": "diff_pair",
                "params": params,
            }
        ],
        "rows": [{"order": ["dp"], "spacing_um": 0.0}],
        "options": {"output": str(tmp_path / "diff_pair_0.gds")},
    }


def test_diff_pair_w_um_auto_divided_by_default_splits(tmp_path, pdk_root):
    """`diff_pair`'s `w_um` is a *unit* sub-instance width -- the generator
    draws each matched device as `splits` (default 2) unit instances wide.
    A netlist device with `W=20U` must resolve `w_um=10.0`, not `20.0`, so
    the drawn device (both unit instances together) reproduces the netlist
    `W` -- and the auto-division must always be reported in `warnings[]`.
    """
    request = _one_fet_diff_pair_request(tmp_path, pdk_root, "W=20U", {})
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    group = response["device_groups"][0]
    assert group["resolved_params"]["w_um"] == pytest.approx(10.0)
    assert group["resolved_params"]["l_um"] == pytest.approx(0.28)
    assert any(
        "dp" in warning and "splits" in warning and "10.0" in warning
        for warning in response["warnings"]
    )


def test_diff_pair_w_um_auto_divided_by_overridden_splits(tmp_path, pdk_root):
    """An explicit `params.splits` override changes the divisor used to
    derive `w_um` from the netlist `W`."""
    request = _one_fet_diff_pair_request(tmp_path, pdk_root, "W=20U", {"splits": 4})
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    group = response["device_groups"][0]
    assert group["resolved_params"]["w_um"] == pytest.approx(5.0)
    assert any(
        "dp" in warning and "splits" in warning and "5.0" in warning
        for warning in response["warnings"]
    )


def test_diff_pair_splits_of_one_is_a_silent_no_op(tmp_path, pdk_root):
    """`params.splits: 1` makes the division a no-op (`w_um` unchanged from
    the netlist `W`) -- and since nothing was actually auto-divided, no
    `warnings[]` entry is expected."""
    request = _one_fet_diff_pair_request(tmp_path, pdk_root, "W=20U", {"splits": 1})
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    group = response["device_groups"][0]
    assert group["resolved_params"]["w_um"] == pytest.approx(20.0)
    assert not any("splits" in warning for warning in response["warnings"])


def test_diff_pair_zero_netlist_w_falls_back_to_generator_default(tmp_path, pdk_root):
    """A netlist `W == 0.0` (KLayout's structural default for an unset
    device-class param) is "the netlist did not specify a geometric size,"
    not a real value to divide -- it must fall through to `diff_pair`'s own
    default `w_um`, untouched by the split-division logic."""
    request = _one_fet_diff_pair_request(tmp_path, pdk_root, "W=0", {})
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    group = response["device_groups"][0]
    assert "w_um" not in group["resolved_params"]
    assert not any("auto-divided" in warning for warning in response["warnings"])


# ---------------------------------------------------------------------------
# Row-of-rows placement + abutment (pure geometry -- resistor_strip, which
# has no per-device netlist mapping, keeps these tests decoupled from
# connectivity concerns).
# ---------------------------------------------------------------------------


@pytest.fixture()
def empty_netlist(tmp_path):
    return _write(tmp_path, "empty.spice", ".subckt empty\n.ends\n")


def _geometry_request(tmp_path, pdk_root, empty_netlist, groups, rows, abutment=None):
    return {
        "netlist": {"path": empty_netlist, "top": "empty"},
        "pdk": _pdk_spec(pdk_root),
        "device_groups": groups,
        "rows": rows,
        "abutment": abutment or [],
        "options": {"output": str(tmp_path / "geom_0.gds")},
    }


def _strip_group(
    group_id: str, length_um: float, width_um: float, *, spacing_um: float = 0.0
) -> dict:
    # ``spacing_um`` also feeds ``resistor_strip``'s own declared
    # ``drc_hints.min_spacing_um`` (gen_describe.py's ``_resistor_strip_describe``) --
    # explicitly zeroed by default so the row-offset/align/abutment tests
    # below stay decoupled from the inter-row-margin behavior covered by the
    # dedicated tests in "Inter-row margin" below (issue #1170). With
    # ``num=1`` a nonzero ``spacing_um`` has no effect on this group's own
    # drawn geometry (there is only one unit resistor to space).
    return {
        "id": group_id,
        "devices": [],
        "generator": "resistor_strip",
        "params": {
            "length_um": length_um,
            "width_um": width_um,
            "num": 1,
            "spacing_um": spacing_um,
        },
    }


def test_row_of_rows_offset_stacking_bottom_align(tmp_path, pdk_root, empty_netlist):
    groups = [
        _strip_group("a", 2.0, 1.0),
        _strip_group("b", 2.0, 3.0),
        _strip_group("c", 2.0, 1.0),
    ]
    rows = [
        {"order": ["a", "b"], "spacing_um": 1.0, "align": "bottom"},
        {"order": ["c"], "spacing_um": 0.0, "align": "bottom"},
    ]
    request = _geometry_request(tmp_path, pdk_root, empty_netlist, groups, rows)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0

    offsets = {g["id"]: g["offset_um"] for g in response["device_groups"]}
    # Row 1 ("a","b"): compute_row_offsets places "a" at x=0, "b" one
    # spacing_um past "a"'s right edge; "bottom" align keeps both at y=0.
    assert offsets["a"] == pytest.approx({"x": 0.0, "y": 0.0})
    assert offsets["b"] == pytest.approx({"x": 3.0, "y": 0.0})
    # Row 2 ("c"): stacked above row 1 by row 1's tallest group ("b",
    # height 3.0um) -- no inter-row margin here since every group's own
    # declared drc_hints.min_spacing_um is 0.0 (see `_strip_group`'s default
    # `spacing_um=0.0`); the dedicated "Inter-row margin" tests below cover
    # the nonzero-default and explicit-override cases (issue #1170).
    assert offsets["c"] == pytest.approx({"x": 0.0, "y": 3.0})


def test_row_align_top_and_center(tmp_path, pdk_root, empty_netlist):
    groups = [_strip_group("short", 1.0, 1.0), _strip_group("tall", 1.0, 4.0)]

    top_request = _geometry_request(
        tmp_path,
        pdk_root,
        empty_netlist,
        groups,
        [{"order": ["short", "tall"], "spacing_um": 0.5, "align": "top"}],
    )
    top_response = execute_layout_plan_document(top_request, request_dir=str(tmp_path))
    offsets = {g["id"]: g["offset_um"] for g in top_response["device_groups"]}
    # "top" align: both groups' top edges land at the row height (4.0um).
    assert offsets["short"]["y"] == pytest.approx(3.0)  # 4.0 - 1.0 (own height)
    assert offsets["tall"]["y"] == pytest.approx(0.0)  # 4.0 - 4.0

    center_request = _geometry_request(
        tmp_path,
        pdk_root,
        empty_netlist,
        groups,
        [{"order": ["short", "tall"], "spacing_um": 0.5, "align": "center"}],
    )
    center_response = execute_layout_plan_document(
        center_request, request_dir=str(tmp_path)
    )
    offsets = {g["id"]: g["offset_um"] for g in center_response["device_groups"]}
    # "center" align: each group's own vertical center lands at half the
    # row height (2.0um).
    assert offsets["short"]["y"] == pytest.approx(1.5)  # 2.0 - 0.5 (half own height)
    assert offsets["tall"]["y"] == pytest.approx(0.0)  # 2.0 - 2.0


def test_abutment_places_a_group_never_listed_in_rows(
    tmp_path, pdk_root, empty_netlist
):
    groups = [_strip_group("a", 2.0, 1.0), _strip_group("ring", 1.0, 1.0)]
    rows = [{"order": ["a"], "spacing_um": 0.0, "align": "bottom"}]
    abutment = [{"a": "a", "b": "ring", "edge": "right", "gap_um": 0.5}]
    request = _geometry_request(
        tmp_path, pdk_root, empty_netlist, groups, rows, abutment
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0

    offsets = {g["id"]: g["offset_um"] for g in response["device_groups"]}
    # "ring" never appears in rows[] -- it is placed purely via the
    # abutment[] chain anchored to "a" (already row-placed): "a"'s bbox is
    # (0,0,2,1); "ring"'s right-abuts with a 0.5um gap -> x = 2.0 + 0.5.
    assert offsets["ring"]["x"] == pytest.approx(2.5)
    # No offset hint existed for "ring" on the perpendicular (y) axis, so it
    # centers on "a"'s own vertical center (both groups are 1.0um tall
    # here, so this is 0.0 either way -- see the "diverging heights"
    # variant below for a test that actually distinguishes centering from
    # a coincidental match).
    assert offsets["ring"]["y"] == pytest.approx(0.0)


def test_abutment_centers_a_freshly_placed_group_on_the_anchor(
    tmp_path, pdk_root, empty_netlist
):
    groups = [_strip_group("a", 2.0, 4.0), _strip_group("tab", 1.0, 1.0)]
    rows = [{"order": ["a"], "spacing_um": 0.0, "align": "bottom"}]
    abutment = [{"a": "a", "b": "tab", "edge": "right", "gap_um": 0.0}]
    request = _geometry_request(
        tmp_path, pdk_root, empty_netlist, groups, rows, abutment
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    offsets = {g["id"]: g["offset_um"] for g in response["device_groups"]}
    # "a"'s bbox is (0,0,2,4), vertical center 2.0; "tab" (height 1.0,
    # raw center 0.5) has never been placed before, so its y offset centers
    # its own vertical center on "a"'s: 2.0 - 0.5 = 1.5.
    assert offsets["tab"]["y"] == pytest.approx(1.5)


def test_abutment_overrides_row_derived_placement_with_warning(
    tmp_path, pdk_root, empty_netlist
):
    groups = [
        _strip_group("a", 2.0, 1.0),
        _strip_group("b", 2.0, 3.0),
    ]
    rows = [{"order": ["a", "b"], "spacing_um": 1.0, "align": "bottom"}]
    # "b" is already row-placed (x=3.0 from compute_row_offsets); the
    # abutment constraint below re-anchors it much farther away and must
    # win, per this module's documented precedence (scope decision 4).
    abutment = [{"a": "a", "b": "b", "edge": "right", "gap_um": 9.0}]
    request = _geometry_request(
        tmp_path, pdk_root, empty_netlist, groups, rows, abutment
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    offsets = {g["id"]: g["offset_um"] for g in response["device_groups"]}
    assert offsets["b"]["x"] == pytest.approx(11.0)  # 2.0 (a.x1) + 9.0
    # The perpendicular (y) axis is untouched by the override -- still the
    # row-derived value.
    assert offsets["b"]["y"] == pytest.approx(0.0)
    assert any(
        "overrides device_groups 'b'" in warning for warning in response["warnings"]
    )


# ---------------------------------------------------------------------------
# Inter-row margin (issue #1170): `_resolve_placement()` no longer stacks
# `rows[]` at exactly the running height total with 0.00um separation by
# default -- it now adds a margin before every row after the first.
# ---------------------------------------------------------------------------


def test_multi_row_default_margin_uses_larger_declared_min_spacing_um(
    tmp_path, pdk_root, empty_netlist
):
    """With no explicit `rows[].margin_um`, the default vertical gap between
    two rows is the larger of the two rows' groups' own declared
    `drc_hints.min_spacing_um` -- not the previous, always-0.00um default.
    """
    groups = [
        _strip_group("a", 2.0, 1.0, spacing_um=0.3),
        _strip_group("b", 2.0, 1.0, spacing_um=0.6),
    ]
    rows = [
        {"order": ["a"], "spacing_um": 0.0, "align": "bottom"},
        {"order": ["b"], "spacing_um": 0.0, "align": "bottom"},
    ]
    request = _geometry_request(tmp_path, pdk_root, empty_netlist, groups, rows)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0

    offsets = {g["id"]: g["offset_um"] for g in response["device_groups"]}
    # Row 1 ("a") sits at y=0, height 1.0um. Row 2 ("b") stacks on top with
    # the larger of the two rows' declared min_spacing_um (0.6, from "b")
    # as the default inter-row margin.
    assert offsets["a"]["y"] == pytest.approx(0.0)
    assert offsets["b"]["y"] == pytest.approx(1.0 + 0.6)

    # The advisory clearance warning that fired by default before this fix
    # (gen_compose's "closer than ... declared drc_hints.min_spacing_um")
    # must not fire now that the gap satisfies both groups' declared minimum.
    assert not any("closer than" in warning for warning in response["warnings"])


def test_multi_row_explicit_margin_um_overrides_default(
    tmp_path, pdk_root, empty_netlist
):
    groups = [
        _strip_group("a", 2.0, 1.0, spacing_um=0.3),
        _strip_group("b", 2.0, 1.0, spacing_um=0.6),
    ]
    rows = [
        {"order": ["a"], "spacing_um": 0.0, "align": "bottom"},
        {
            "order": ["b"],
            "spacing_um": 0.0,
            "align": "bottom",
            "margin_um": 2.0,
        },
    ]
    request = _geometry_request(tmp_path, pdk_root, empty_netlist, groups, rows)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0

    offsets = {g["id"]: g["offset_um"] for g in response["device_groups"]}
    # An explicit rows[].margin_um wins outright over the declared-spacing
    # default (2.0um here, larger than the 0.6um default would have been).
    assert offsets["b"]["y"] == pytest.approx(1.0 + 2.0)


def test_multi_row_explicit_margin_um_zero_forces_flush_stack(
    tmp_path, pdk_root, empty_netlist
):
    """An explicit `margin_um: 0.0` is a deliberate caller choice, distinct
    from leaving it unset, and is honored even when the declared-spacing
    default would otherwise add a gap -- the clearance check stays advisory
    only (#692), never a hard error."""
    groups = [
        _strip_group("a", 2.0, 1.0, spacing_um=0.3),
        _strip_group("b", 2.0, 1.0, spacing_um=0.6),
    ]
    rows = [
        {"order": ["a"], "spacing_um": 0.0, "align": "bottom"},
        {"order": ["b"], "spacing_um": 0.0, "align": "bottom", "margin_um": 0.0},
    ]
    request = _geometry_request(tmp_path, pdk_root, empty_netlist, groups, rows)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0

    offsets = {g["id"]: g["offset_um"] for g in response["device_groups"]}
    assert offsets["b"]["y"] == pytest.approx(1.0)  # flush -- no margin added


def test_single_row_plan_is_unaffected_by_margin_default(
    tmp_path, pdk_root, empty_netlist
):
    """A single-row plan has no "previous row" to add a margin after, so a
    nonzero declared min_spacing_um must not shift anything -- regression
    guard for existing single-row plans (issue #1170's acceptance
    criteria)."""
    groups = [_strip_group("a", 2.0, 1.0, spacing_um=0.6)]
    rows = [{"order": ["a"], "spacing_um": 0.0, "align": "bottom"}]
    request = _geometry_request(tmp_path, pdk_root, empty_netlist, groups, rows)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    offsets = {g["id"]: g["offset_um"] for g in response["device_groups"]}
    assert offsets["a"] == pytest.approx({"x": 0.0, "y": 0.0})


# ---------------------------------------------------------------------------
# Error paths.
# ---------------------------------------------------------------------------


def test_execute_rejects_empty_device_groups(tmp_path, pdk_root, empty_netlist):
    request = _geometry_request(tmp_path, pdk_root, empty_netlist, [], [])
    with pytest.raises(LayoutPlanExecuteError, match="nothing to generate"):
        execute_layout_plan_document(request, request_dir=str(tmp_path))


def test_execute_rejects_a_group_with_no_placement_path(
    tmp_path, pdk_root, empty_netlist
):
    groups = [_strip_group("a", 2.0, 1.0), _strip_group("b", 2.0, 1.0)]
    rows = [{"order": ["a"], "spacing_um": 0.0}]
    request = _geometry_request(tmp_path, pdk_root, empty_netlist, groups, rows)
    with pytest.raises(LayoutPlanExecuteError, match="'b'"):
        execute_layout_plan_document(request, request_dir=str(tmp_path))


def test_execute_wraps_a_generation_failure_as_exit_1(
    tmp_path, pdk_root, empty_netlist
):
    groups = [
        {
            "id": "a",
            "devices": [],
            "generator": "resistor_strip",
            "params": {"length_um": -1.0},
        }
    ]
    rows = [{"order": ["a"], "spacing_um": 0.0}]
    request = _geometry_request(tmp_path, pdk_root, empty_netlist, groups, rows)
    with pytest.raises(LayoutPlanExecuteError, match="generation failed"):
        execute_layout_plan_document(request, request_dir=str(tmp_path))


def test_execute_propagates_phase_b_validation_errors_unchanged(
    tmp_path, pdk_root, empty_netlist
):
    # An unresolvable device_groups[].devices reference is Phase B's own
    # LayoutPlanError -- this module must never swallow or re-wrap it.
    from klayout_tools.layout_plan import LayoutPlanError

    groups = [
        {
            "id": "a",
            "devices": ["does-not-exist"],
            "generator": "resistor_strip",
        }
    ]
    rows = [{"order": ["a"], "spacing_um": 0.0}]
    request = _geometry_request(tmp_path, pdk_root, empty_netlist, groups, rows)
    with pytest.raises(LayoutPlanError):
        execute_layout_plan_document(request, request_dir=str(tmp_path))


# Issue #4202: row placement used to leave group origins off the PDK
# manufacturing grid, so every shape in a downstream group failed *.ongrid.1.
def test_resolved_group_origins_snap_up_onto_mfg_grid(
    tmp_path, gf180mcu_pdk_root, empty_netlist
):
    groups = [
        {
            "id": "r1",
            "devices": [],
            "generator": "res_array",
            "params": {"width_um": 4.0, "length_um": 0.343, "snap": False},
        },
        {"id": "m1", "devices": [], "generator": "mos_array"},
    ]
    request = _geometry_request(
        tmp_path,
        gf180mcu_pdk_root,
        empty_netlist,
        groups,
        [{"order": ["r1", "m1"], "spacing_um": 2.003}],
    )
    request["pdk"] = _gf180mcu_pdk_spec(gf180mcu_pdk_root)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    offsets = {g["id"]: g["offset_um"] for g in response["device_groups"]}
    for offset in offsets.values():
        for value in offset.values():
            assert round(value / 0.005) * 0.005 == pytest.approx(value, abs=1e-9)
    assert any("snapped by" in w and "'m1'" in w for w in response["warnings"])


# Issue #4666: a group's `snap`/`short_length` overrides reach `generate()`.
def test_res_array_group_forwards_snap_and_short_length(
    tmp_path, gf180mcu_pdk_root, empty_netlist
):
    def run(params):
        groups = [
            {
                "id": "r1",
                "devices": [],
                "generator": "res_array",
                "params": {"width_um": 4.0, **params},
            }
        ]
        request = _geometry_request(
            tmp_path, gf180mcu_pdk_root, empty_netlist, groups, [{"order": ["r1"]}]
        )
        request["pdk"] = _gf180mcu_pdk_spec(gf180mcu_pdk_root)
        return execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert exit_code_for(run({"length_um": 1.343})) == 0
    # snap=false skips the refuse path (verbatim draw, warning only).
    assert exit_code_for(run({"length_um": 0.3, "snap": False})) == 0
    with pytest.raises(LayoutPlanExecuteError, match="minimum mask width"):
        run({"length_um": 0.3})
    assert exit_code_for(run({"length_um": 0.3, "short_length": "lengthen"})) == 0


def test_on_grid_origins_are_left_unchanged_and_unwarned(
    tmp_path, pdk_root, empty_netlist
):
    groups = [_strip_group("a", 2.0, 1.0), _strip_group("b", 2.0, 3.0)]
    request = _geometry_request(
        tmp_path,
        pdk_root,
        empty_netlist,
        groups,
        [{"order": ["a", "b"], "spacing_um": 1.0, "align": "bottom"}],
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    offsets = {g["id"]: g["offset_um"] for g in response["device_groups"]}
    assert offsets["b"] == pytest.approx({"x": 3.0, "y": 0.0})
    assert not any("snapped by" in w for w in response["warnings"])


def _bbox(width, height=1.0):
    return {"x0": 0.0, "y0": 0.0, "x1": width, "y1": height}


def test_row_snap_keeps_spacing_a_lower_bound_for_every_adjacent_pair():
    from klayout_tools.layout_plan_execute import _resolve_placement

    widths = {"a": 1.003, "b": 1.001, "c": 1.002}
    offsets, warnings = _resolve_placement(
        [{"order": ["a", "b", "c"], "spacing_um": 0.1, "align": "bottom"}],
        [],
        {k: _bbox(w) for k, w in widths.items()},
        set(widths),
        {},
        0.005,
    )
    for left, right in (("a", "b"), ("b", "c")):
        gap = offsets[right]["x"] - (offsets[left]["x"] + widths[left])
        assert gap >= 0.1 - 1e-6
    for offset in offsets.values():
        for value in offset.values():
            assert round(value / 0.005) * 0.005 == pytest.approx(value, abs=1e-9)
    assert len(warnings) == 2


def test_stack_and_abutment_snap_keep_margin_and_gap_lower_bounds():
    from klayout_tools.layout_plan_execute import _resolve_placement

    bboxes = {k: _bbox(1.003, 1.001) for k in ("a", "b", "c", "d")}
    offsets, _ = _resolve_placement(
        [
            {"order": ["a"], "spacing_um": 0.0, "align": "center"},
            {"order": ["b"], "spacing_um": 0.0, "align": "bottom", "margin_um": 0.1},
        ],
        [
            {"a": "a", "b": "c", "edge": "left", "gap_um": 0.1},
            {"a": "b", "b": "d", "edge": "top", "gap_um": 0.1},
        ],
        bboxes,
        set(bboxes),
        {},
        0.005,
    )
    assert offsets["b"]["y"] - (offsets["a"]["y"] + 1.001) >= 0.1 - 1e-6
    assert offsets["a"]["x"] - (offsets["c"]["x"] + 1.003) >= 0.1 - 1e-6
    assert offsets["d"]["y"] - (offsets["b"]["y"] + 1.001) >= 0.1 - 1e-6
    for offset in offsets.values():
        for value in offset.values():
            assert round(value / 0.005) * 0.005 == pytest.approx(value, abs=1e-9)


def test_snap_is_disabled_without_a_grid():
    from klayout_tools.layout_plan_execute import _resolve_placement

    offsets, warnings = _resolve_placement(
        [{"order": ["a", "b"], "spacing_um": 0.1, "align": "bottom"}],
        [],
        {"a": _bbox(1.003), "b": _bbox(1.001)},
        {"a", "b"},
        {},
    )
    assert offsets["b"]["x"] == pytest.approx(1.103)
    assert warnings == []
