"""Acceptance test for issues #6920/#6912: the six-device mixed sky130 block
(xhigh ``res_array`` + MIM ``cap_array`` + four 5 V ``hvi`` ``mos_array``
units + two bulk-tie ``guard_ring`` groups) routes under *default* routing --
no ``waypoints_um``, no ``legs``, no ``cross_block_layer_role``: the router's
automatic metals-stack plane climb (#6920, extended to the ring-conflict and
self-net classes by #6912) lifts the legs the fixed one-jog li1 backbone
cannot route (the #1895 "reaches the pin from behind" class, cross-net
conflicts, and the #199/#434 ring classes an own-ringed pfet group's inner
ports hit) onto higher planes.

#6912's remaining acceptance, carried here: the written GDS is LVS-clean
against the block's own netlist as a *four-terminal* compare (the resistor
extracts as the declared ``res_xhigh_po`` class with its well tie on GND,
the pfet bodies on VDD33 and the nfet bodies on GND -- compared, never
ignored or waived), and DRC-clean under the curated sky130 deck as drawn,
with no rule waived.
"""

from __future__ import annotations

import collections
import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import pdk
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.layout_plan_execute import (
    execute_layout_plan_document,
    exit_code_for,
)
from klayout_tools.lvs import run_lvs
from test_gen_compose import _gen_block
from test_gen_compose_cap_ladder import (
    _MET3,
    _assert_pad_inside_plate,
    _boxes_containing,
    _placed_block_boxes,
    _placed_pin_um,
    _read_top,
    _top_cell_boxes,
)

_NETLIST = Path(__file__).parent / "data" / "glitch_filter_mixed_sky130.spice"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    (root / "sky130A" / "libs.tech").mkdir(parents=True)
    return root


def _request(tmp_path, pdk_root):
    groups = [
        {
            "id": "r1",
            "devices": [{"name": "1", "device_class": "RES_XHIGH_PO"}],
            "generator": "res_array",
            "params": {"num": 1, "dummy": 0, "flavor": "xhigh"},
        },
        {
            "id": "c1",
            "devices": [{"name": "1", "device_class": "SKY130_FD_PR__MODEL__CAP_MIM"}],
            "generator": "cap_array",
            # Pinned to the 5 x 5 default: the netlist sizes this capacitor
            # 9 x 9 (W=9 L=9), which #8615 now derives -- and at that size
            # the router leaves VDD33 unrouted at every row spacing tried
            # (#8625). The pin keeps this file's routing/LVS/DRC acceptance
            # on the case it was written for; the divergence warning it
            # produces is asserted in the routes test below.
            "params": {"num": 1, "plate_w_um": 5.0, "plate_h_um": 5.0},
        },
    ]
    for gid, cls, num, w in (
        ("p1", "PFET", "1", 2.0),
        ("n2", "NFET", "2", 1.0),
        ("p3", "PFET", "3", 2.0),
        ("n4", "NFET", "4", 1.0),
    ):
        params = {
            "rows": 1,
            "cols": 1,
            "dummy": 0,
            "voltage_flavor": "hvi",
            "w_um": w,
            "l_um": 0.5,
        }
        if cls == "PFET":
            # The pfet bulk tie (#6912): the array's own tap ring contacts
            # its (flavor-derived) well up to the routed VDD33 -- without
            # it, sky130's arrays draw no taps and the LVS bulk compare
            # leaves the body on the deck's synthesized substrate net.
            params["add_guard_ring"] = True
        groups.append(
            {
                "id": gid,
                "devices": [{"name": num, "device_class": cls}],
                "generator": "mos_array",
                "topology": "array",
                "params": params,
            }
        )
    groups.append(
        {"id": "vdd_ring", "devices": [], "generator": "guard_ring", "net": "VDD33"}
    )
    groups.append(
        {
            "id": "gnd_ring",
            "devices": [],
            "generator": "guard_ring",
            "net": "GND",
            # A substrate tie (#6912): without `add_well: false` the ring
            # draws its nwell enclosure, the deck classifies every tap as a
            # well tie, and the NFET bodies (and the resistor's W terminal)
            # stay on the synthesized `vsubs` global instead of GND.
            "params": {"add_well": False},
        }
    )
    return {
        "netlist": {
            "path": str(_NETLIST),
            "top": "glitch_filter",
            "form": "subckt-call",
            "deck": "sky130",
        },
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "device_groups": groups,
        "rows": [
            {
                "order": ["r1", "c1", "p1", "n2", "p3", "n4"],
                "spacing_um": 3.0,
                "align": "bottom",
            },
            {"order": ["vdd_ring", "gnd_ring"], "spacing_um": 3.0, "align": "bottom"},
        ],
        "options": {
            "cell_name": "glitch_filter_0",
            "output": str(tmp_path / "glitch_filter_0.gds"),
        },
    }


def _top_texts(gds_path: str) -> collections.Counter:
    """Every text on the written top cell itself, with multiplicity."""
    layout = kdb.Layout()
    layout.read(gds_path)
    top = layout.top_cell()
    texts: collections.Counter = collections.Counter()
    for index in layout.layer_indexes():
        for shape in top.shapes(index).each():
            if shape.is_text():
                texts[shape.text_string] += 1
    return texts


def test_mixed_block_top_cell_carries_exactly_the_subckt_ports(tmp_path, pdk_root):
    # #8617: the interface texts are the `.subckt glitch_filter flag_in vdd33
    # gnd flag_f` port list as the header spells it, once each -- the routed
    # internal nets rc/rcb write none, and the report agrees with the stream.
    request = _request(tmp_path, pdk_root)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    assert _top_texts(request["options"]["output"]) == {
        "flag_in": 1,
        "vdd33": 1,
        "gnd": 1,
        "flag_f": 1,
    }
    assert {pin["net"]: pin["labelled"] for pin in response["pins"]} == {
        "FLAG_F": True,
        "FLAG_IN": True,
        "GND": True,
        "VDD33": True,
    }
    # The internal nets still route: the JSON keeps their canonical names.
    assert {net["net"] for net in response["nets"] if net["routed"]} >= {"RC", "RCB"}


def test_mixed_six_device_block_routes_under_default_routing(tmp_path, pdk_root):
    request = _request(tmp_path, pdk_root)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    assert response["unrouted_nets"] == []
    assert response["unmapped_netlist_nets"] == []
    # The pinned 5 x 5 plate diverges from the netlist-derived 9 x 9 (#8615)
    # -- reported, never silent.
    assert [w for w in response["warnings"] if "plate_" in w] == [
        "device_groups (id 'c1').params.plate_w_um override (5.0) diverges from "
        "the netlist-derived value (9.0)",
        "device_groups (id 'c1').params.plate_h_um override (5.0) diverges from "
        "the netlist-derived value (9.0)",
    ], response["warnings"]


def test_mixed_block_rows_reordered_still_routes(tmp_path, pdk_root):
    # Edge case from the issue's test plan: the same block with `rows`
    # reordered (the tie-ring row placed first) still routes.
    request = _request(tmp_path, pdk_root)
    request["rows"] = list(reversed(request["rows"]))
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    assert response["unrouted_nets"] == []
    assert response["unmapped_netlist_nets"] == []


def test_mixed_block_netlist_sized_cap_names_the_failed_plane_climb(tmp_path, pdk_root):
    # #8625: with the MIM cap drawn at its netlist 9 x 9 um plate, VDD33 is
    # left unrouted (exit 3). The automatic plane climb does run for the
    # stranded leg, but every plane is rejected against the already-routed
    # `RC`, and the climb used to discard those rejections -- so the reason
    # carried only the pre-climb "route to a layer_role with a metal2/via
    # stack" advice the router had just followed and failed. The reason now
    # keeps that verdict *and* names, per plane, the conflict that rejected
    # the climb, on every surface the leg's reason flows to.
    request = _request(tmp_path, pdk_root)
    for group in request["device_groups"]:
        if group["id"] == "c1":
            group["params"] = {"num": 1, "plate_w_um": 9.0, "plate_h_um": 9.0}
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 3
    assert response["unrouted_nets"] == ["VDD33"]

    [net] = [n for n in response["nets"] if n["net"] == "VDD33"]
    [stranded] = [
        leg
        for leg in net["legs"]
        if not leg["routed"]
        and [(pin["block"], pin["port"]) for pin in leg["pins"]]
        == [("p1", "U0_S"), ("p1", "TAP_N")]
    ]
    verdict, climb = stranded["reason"].split("; plane climb: ", 1)
    assert verdict.startswith("self-net backbone crosses 1.545um through block 'p1'")
    # RC's met1 edge at y=5.085 leaves 0.085um to the pad's lower edge at
    # y=5.17, below the 0.14um rule. The 0.42um pad gives a 0.505um pitch.
    assert climb == (
        "(68, 20) rejected: crosses already-routed net 'RC'; "
        "(69, 20)..(72, 20) rejected: via-drop landing pad (0.42um square at "
        "(25.64, 5.38) on layer (68, 20)) sits 0.505um (terminal pitch, "
        "centre-to-centre) from already-routed net 'RC' on that plane ..."
    )
    # The nearest plane's already-routed net is the leg's structured blocker.
    assert stranded["blocking_net"] == "RC"
    [reported] = [r for r in response["unrouted_reasons"] if r["net"] == "VDD33"]
    assert f"'p1.U0_S' -> 'p1.TAP_N'): {stranded['reason']}" in reported["reason"]
    [hint] = [
        n
        for n in response["drc_hints"]["notes"]
        if n.startswith("net 'VDD33' could not be routed: ")
    ]
    assert hint.endswith(stranded["reason"])


def test_facing_pair_and_two_device_group_stay_on_the_primary_plane(tmp_path, pdk_root):
    # Edge cases from the issue's test plan: a block where the pins face
    # each other across the channel (unchanged behaviour -- every leg stays
    # on the primary plane, the climb never fires), including a 2-device
    # `mos_array` group (two units in series, the shared strap carrying the
    # same net on both sides).
    netlist_path = tmp_path / "pair.spice"
    netlist_path.write_text(
        ".subckt pair A B MID S0\n"
        "M1 MID B S0 S0 nfet L=0.5U W=1U\n"
        "M2 A B MID MID nfet L=0.5U W=1U\n"
        ".ends\n"
    )
    request = {
        "netlist": {"path": str(netlist_path), "top": "pair"},
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "device_groups": [
            {
                "id": "m1",
                "devices": ["1"],
                "generator": "mos_array",
                "topology": "array",
                "params": {"rows": 1, "cols": 1, "dummy": 0},
            },
            {
                "id": "m2",
                "devices": ["2"],
                "generator": "mos_array",
                "topology": "array",
                "params": {"rows": 1, "cols": 2, "dummy": 0},
            },
        ],
        "rows": [{"order": ["m1", "m2"], "spacing_um": 2.0, "align": "bottom"}],
        "routing": {"layer_role": "metal", "width_um": 0.17},
        "options": {"cell_name": "pair_0", "output": str(tmp_path / "pair_0.gds")},
    }
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    assert response["unrouted_nets"] == []
    assert response["unmapped_netlist_nets"] == []


def test_mixed_block_derives_mos_flavor_from_the_declared_class(tmp_path, pdk_root):
    # #6912: a mos group whose params do not name a flavor reads it from the
    # declared device class (PFET -> pfet, NFET -> nfet), mirroring #6919's
    # res_array derivation -- pre-fix, a `device_class: "PFET"` group drew
    # the nfet default silently (no well, wrong polarity).
    request = _request(tmp_path, pdk_root)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    warnings = [w for w in response["warnings"] if "params.flavor" in w]
    assert warnings == [
        f"device_groups (id '{gid}'): derived params.flavor='{flavor}' "
        "from the declared MOS class"
        for gid, flavor in (
            ("p1", "pfet"),
            ("n2", "nfet"),
            ("p3", "pfet"),
            ("n4", "nfet"),
        )
    ], response["warnings"]


def test_mixed_six_device_block_lvs_matches_four_terminal(tmp_path, pdk_root):
    """#6912's LVS acceptance: `klt lvs` of the written GDS against the
    block's own netlist reports `match` as a four-terminal compare.

    The layout-side evidence first: the resistor extracts as the *declared*
    xhigh class with its well tie on the real GND net, the pfet bodies on
    VDD33 and the nfet bodies on GND -- none on the deck's synthesized
    `vsubs` global, nothing left floating. Then the compare itself: every
    net (bulk nets included) matched by name, no error-severity mismatch,
    and the body check `verified` (all four MOS bodies inspected against
    real schematic nets). The request sets no `ignore_mos_bulk`-style
    option and no waiver -- the bulk nets are compared, not waved through.
    """
    request = _request(tmp_path, pdk_root)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    gds = request["options"]["output"]

    extracted = run_extract(gds, "sky130")
    # The four interface nets come back named as the block spells its ports;
    # rc/rcb carry no label, so they extract as anonymous internal nets.
    nets = {n["name"]: n["pin"] for n in extracted["nets"]}
    pin_names = sorted(name for name, is_pin in nets.items() if is_pin)
    assert pin_names == ["flag_f", "flag_in", "gnd", "vdd33"]
    assert sum(1 for is_pin in nets.values() if not is_pin) == 2
    by_class: dict[str, list[dict]] = {}
    for device in extracted["devices"]:
        by_class.setdefault(device["class"], []).append(device["nets"])
    assert set(by_class) == {
        "nfet",
        "pfet",
        "res_xhigh_po",
        "sky130_fd_pr__model__cap_mim",
    }
    assert len(by_class["nfet"]) == 2 and len(by_class["pfet"]) == 2
    for nets_map in by_class["pfet"]:
        assert nets_map["b"] == "vdd33", nets_map
    for nets_map in by_class["nfet"]:
        assert nets_map["b"] == "gnd", nets_map
    # Device-terminal connectivity, with the anonymous nets identified by
    # what they join: rc is the cap's top plate (and the resistor's far end,
    # and both first-stage gates); rcb is the first stage's drain and the
    # second stage's gate.
    [cap] = by_class["sky130_fd_pr__model__cap_mim"]
    rc = cap["a"]
    assert cap == {"a": rc, "b": "gnd"}
    assert by_class["res_xhigh_po"] == [{"a": rc, "b": "flag_in", "w": "gnd"}]
    first_stage = [d for d in by_class["nfet"] + by_class["pfet"] if d["d"] != "flag_f"]
    second_stage = [
        d for d in by_class["nfet"] + by_class["pfet"] if d["d"] == "flag_f"
    ]
    assert len(first_stage) == 2 and len(second_stage) == 2
    rcb = first_stage[0]["d"]
    assert rc != rcb and not nets[rc] and not nets[rcb]
    assert all(d["g"] == rc and d["d"] == rcb for d in first_stage)
    assert all(d["g"] == rcb for d in second_stage)

    report = run_lvs(
        json.dumps(
            {
                "layout": {"file": gds, "deck": "sky130"},
                "reference": {
                    "netlist": str(_NETLIST),
                    "top": "glitch_filter",
                    "form": "subckt-call",
                    "deck": "sky130",
                },
            }
        )
    )
    assert report["status"] == "match", report["mismatches"]
    assert not [m for m in report["mismatches"] if m.get("severity") == "error"]
    counts = report["counts"]["devices"]
    assert (counts["layout"], counts["reference"], counts["matched"]) == (6, 6, 6)
    # #8617: four layout pins against four reference pins, no pin difference
    # either way -- the layout-only pins RC/RCB the internal labels used to
    # add are gone.
    pins = report["counts"]["pins"]
    assert (pins["layout"], pins["reference"], pins["matched"]) == (4, 4, 4)
    difference = report["pin_set_difference"]
    assert difference["layout_only_pins"] == []
    assert difference["reference_only_pins"] == []
    assert difference["deck_synthesized_layout_pins"] == []
    # The anonymous layout nets are matched to rc/rcb by topology, as non-pins.
    correspondence = {
        n["reference"]: n.get("pin") for n in report["net_correspondence"]
    }
    assert correspondence == {
        "FLAG_F": True,
        "FLAG_IN": True,
        "GND": True,
        "RC": False,
        "RCB": False,
        "VDD33": True,
    }
    body = report["body_verification"]
    assert body["status"] == "verified"
    assert body["inspected_count"] == 4
    assert body["finding_count"] == 0


def test_mixed_six_device_block_drc_clean_curated_sky130(tmp_path, pdk_root):
    """#6912's DRC acceptance: `klt drc --deck sky130` on the written GDS is
    reported. The block is clean as drawn -- no rule waived, no waivers
    document passed (the call has no such argument), and #5704's 2.16um
    xhigh end heads landed, so the historic end-head finding no longer
    fires. The layers_checked assertion pins the clean verdict as real
    coverage of the drawn stack, not a vacuous empty-deck pass.
    """
    request = _request(tmp_path, pdk_root)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0

    report = run_drc(request["options"]["output"], "sky130")
    assert report["status"] == "clean", report["violations"]
    assert report["violation_count"] == 0
    checked = set(report["coverage"]["layers_checked"])
    assert {
        "64/20",  # nwell (the pfet wells and the VDD33 ring)
        "65/20",  # active
        "65/44",  # tap (both rings' ties)
        "66/44",  # licon
        "67/20",  # li1
        "68/20",  # met1 (the primary routing plane)
    } <= checked, sorted(checked)


def test_mixed_block_cap_landing_pads_sit_inside_the_plate_once_each(
    tmp_path, pdk_root
):
    """#8616: the capacitor's `C0_BOT` met3 landing pad is wholly inside the
    placed bottom plate, and each pin's met3 landing pad is drawn once.

    Pre-fix the pad was centred on `C0_BOT` at the plate's very edge
    (0.245um of it outside -- one `m3.3ab` under the PDK's own
    `sky130A.lydrc`, which the curated deck does not model), and the top
    cell carried 2 identical copies of it and 6 of the `C0_TOP` pad (one
    per hop, per leg sharing the pin).
    """
    request = _request(tmp_path, pdk_root)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    gds = request["options"]["output"]

    # Where the block's own capacitor terminals ended up in the composed
    # frame: a real `klt gen cap_array` with the group's resolved params,
    # placed like the block was.
    caps_group = next(g for g in response["device_groups"] if g["id"] == "c1")
    caps = _gen_block(
        tmp_path, pdk_root, "cap_array", "c1_ports", **caps_group["resolved_params"]
    )

    layout, top = _read_top(gds, request["options"]["cell_name"])
    pins = {
        p["name"]: _placed_pin_um(layout, top, "c1", (p["x_um"], p["y_um"]))
        for p in caps["ports"]
    }
    (plate,) = _placed_block_boxes(layout, top, "c1", _MET3)
    bot_pads = _boxes_containing(layout, top, _MET3, pins["C0_BOT"])
    assert len(bot_pads) == 1, bot_pads
    _assert_pad_inside_plate(bot_pads[0], plate)

    # One met3 landing pad at `C0_TOP` too (down from six), and no met3
    # landing pad in the composed top cell duplicates another.
    top_pads = _boxes_containing(layout, top, _MET3, pins["C0_TOP"])
    assert len(top_pads) == 1
    met3_boxes = _top_cell_boxes(layout, top, _MET3)
    assert len(met3_boxes) == len(set(met3_boxes)), met3_boxes

    # #8914: that one `C0_TOP` met3 pad keeps the PDK deck's `capm.2b_a`
    # clearance from the deck-derived bottom plate.
    _assert_top_pad_clears_derived_bottom_plate(layout, top, top_pads[0])


#: sky130's MiM top-plate mark (`capm.drawing`).
_CAPM = (89, 44)

#: sky130A_mr.drc's `capm.2b_a` (libs.tech/klayout/drc, `m3_bot_plate =
#: (capm.and(m3)).sized(0.14)`): every met3 shape that does not overlap the
#: derived plate stays this far (um, euclidean) from it.
_CAPM_2B_A_SIZE_UM = 0.14
_CAPM_2B_A_SEPARATION_UM = 1.2


def _assert_top_pad_clears_derived_bottom_plate(layout, top, pad):
    """#8914: ``pad`` (the composed top cell's met3 landing pad at `C0_TOP`)
    is farther than `capm.2b_a`'s 1.2um from the bottom plate as the PDK's own
    deck derives it -- the *placed* capacitor's `capm` and `met3` overlap,
    grown by 0.14um -- measured in layout dbu on the 1nm grid.

    The curated sky130 deck does not model `capm.*` (`capm.2b_a` is in its
    `coverage.unmodeled_rules`), so a geometry assertion is what holds this
    line in the default suite. Pre-fix the gap was 825 dbu (0.50um escape
    clearance: 0.465 pad edge + 0.50 capm margin - 0.14).
    """
    dbu = layout.dbu
    size = round(_CAPM_2B_A_SIZE_UM / dbu)
    keepout = round(_CAPM_2B_A_SEPARATION_UM / dbu)
    capm = kdb.Region([b for b in _placed_block_boxes(layout, top, "c1", _CAPM)])
    plate = kdb.Region([b for b in _placed_block_boxes(layout, top, "c1", _MET3)])
    derived = (capm & plate).sized(size)
    assert not derived.is_empty()

    pad_region = kdb.Region(pad)
    # The deck only measures met3 that does not overlap the derived plate.
    assert pad_region.interacting(derived).is_empty(), (pad, derived.bbox())
    # The escape pad sits north of the capacitor; the gap is the vertical run
    # from the derived plate's top edge to the pad's bottom edge.
    assert pad.bottom >= derived.bbox().top, (pad, derived.bbox())
    gap = pad.bottom - derived.bbox().top
    assert gap > keepout, f"{gap} dbu from the derived bottom plate; need > {keepout}"
    # ...and the deck's own euclidean separation check finds nothing.
    assert pad_region.separation_check(derived, keepout).is_empty()
