"""Plan-stage ``metal1.space.1`` between two legs of one net (issue #9156).

Reduction of the reporter's gf180mcu plans: at 0.9.2 their plan-stage streams
were DRC-clean, at 0.10.0 three of five carried one ``metal1.space.1`` marker
before any downstream completion. Neither the stream dbu nor the deck causes
it. The group body-tie binding (#5546) adds a leg between two adjacent
groups' ``TAP_PAD0`` pads, and a later leg of the same net -- the feed from a
resistor's far end to the second group's source -- takes the under-row detour
lane one route width below that leg's jog. The first leg's stub-widen box
(#496) is pad-wide and ends at the jog's centreline, so its overhang sits
0.115um above the lane: a notch ``metal1.space.1`` reports while every leg
says ``routed: true``.

Three devices reproduce it (one ``res_array``, two adjacent ``pfet``
``mos_array`` units). PDK resolution runs against a fabricated
open_pdks-layout install under ``tmp_path`` -- CI never downloads a real PDK
-- and ``klt drc`` reads the curated in-tree gf180mcu deck. The ledger that
rejects the notching leg is unit-tested in ``tests/test_gen_compose_same_net.py``.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.drc import run_drc
from klayout_tools.layout_plan_execute import (
    execute_layout_plan_document,
    exit_code_for,
)
from klayout_tools.pdk_output_dbu import required_stream_dbu
from test_layout_plan_execute import _make_install

pytestmark = pytest.mark.usefixtures("pdk_isolation")

# A bias resistor between BIAS and VDD (its well on VSS) and two PMOS units
# whose sources and bodies are VDD, the shape of the reporter's `mp_p_b1` /
# `mp_p_b2` neighbours. `form: "subckt-call"` names the gf180mcu models.
_TAP_GAP_NETLIST = """
.subckt tap_gap VDD VSS BIAS OUT1 OUT2
XR1 BIAS VDD VSS ppolyf_u_1k r_width=2u r_length=10u m=1
MP1 OUT1 BIAS VDD VDD pfet_03v3 L=0.28u W=8u nf=1
MP2 OUT2 BIAS VDD VDD pfet_03v3 L=0.28u W=8u nf=1
.ends
"""


def _group(group_id, device, device_class, generator, params):
    return {
        "id": group_id,
        "devices": [{"name": device, "device_class": device_class}],
        "generator": generator,
        "params": params,
    }


def _tap_gap_request(tmp_path, pdk_root):
    netlist = tmp_path / "tap_gap.spice"
    netlist.write_text(_TAP_GAP_NETLIST)
    groups = [
        _group(
            "r1",
            "1",
            "PPOLYF_U_1K",
            "res_array",
            {"num": 1, "dummy": 0, "flavor": "1k"},
        ),
        _group(
            "mp1",
            "P1",
            "PFET",
            "mos_array",
            {"rows": 1, "cols": 1, "dummy": 0, "gate_contact": True, "flavor": "pfet"},
        ),
        _group(
            "mp2",
            "P2",
            "PFET",
            "mos_array",
            {"rows": 1, "cols": 1, "dummy": 0, "gate_contact": True, "flavor": "pfet"},
        ),
    ]
    return {
        "schema": "klt.layout_plan.request/1",
        "netlist": {
            "path": str(netlist),
            "top": "tap_gap",
            "form": "subckt-call",
            "deck": "gf180mcu",
        },
        "pdk": {"variant": "gf180mcuD", "root": str(pdk_root)},
        "device_groups": groups,
        "rows": [
            {"order": [g["id"] for g in groups], "spacing_um": 2.0, "align": "bottom"}
        ],
        "routing": {"layer_role": "metal", "width_um": 0.23},
        "options": {"cell_name": "tap_gap", "output": str(tmp_path / "tap_gap.gds")},
    }


@pytest.fixture()
def response(tmp_path):
    pdk_root = tmp_path / "gf180mcuD_install"
    _make_install(pdk_root, "gf180mcuD")
    request = _tap_gap_request(tmp_path, pdk_root)
    return request, execute_layout_plan_document(request, request_dir=str(tmp_path))


def _net(response, name):
    return next(net for net in response["nets"] if net["net"] == name)


def _leg(net, *pins):
    wanted = sorted(pins)
    return next(
        leg
        for leg in net["legs"]
        if sorted((pin["block"], pin["port"]) for pin in leg["pins"]) == wanted
    )


def test_plan_stage_stream_passes_the_gf180_deck_at_the_required_dbu(
    tmp_path, response
):
    """The 0.10.0 stream of the reporter's plans carried exactly one
    ``metal1.space.1`` marker before any consumer geometry was added."""
    request, result = response

    layout = kdb.Layout()
    layout.read(result["gds_path"])
    assert layout.dbu == required_stream_dbu(request["pdk"]) == 0.001

    drc = run_drc(result["gds_path"], "gf180mcu")
    assert drc["status"] == "clean"
    assert drc["violation_count"] == 0
    assert drc["rule_counts"] == {}


def test_the_feed_that_would_notch_the_body_tie_leg_is_declined(response):
    """Both legs are VDD's, so no route-vs-route check compared them: the
    tie leg's pad-wide stub overhangs the feed's lane by half a route
    width. The tie leg is drawn; the feed is declined with the measured gap
    and the rule, after the plane climb the rejection asks for."""
    _, result = response
    vdd = _net(result, "VDD")
    pins = [(pin["block"], pin["port"]) for pin in vdd["pins"]]

    # #5546: each group's body tie is a pin of its own, so VDD spans both taps.
    assert ("mp1", "TAP_PAD0") in pins and ("mp2", "TAP_PAD0") in pins
    assert _leg(vdd, ("mp1", "TAP_PAD0"), ("mp2", "TAP_PAD0"))["routed"] is True

    feed = _leg(vdd, ("r1", "R0_B"), ("mp2", "U0_S"))
    assert feed["routed"] is False
    assert (
        "leaves a 0.115um gap against an earlier leg of this same net on layer (34, 0)"
    ) in feed["reason"]
    assert "'metal1.space.1' minimum same-layer spacing rule" in feed["reason"]
    assert "plane climb:" in feed["reason"]


def test_every_leg_is_drawn_or_declined_and_the_net_accounts_for_it(response):
    """A partial plan is the honest outcome: ``VDD`` reports the pins the
    declined feed leaves apart, and exits 3 like every partial layout."""
    _, result = response

    for net in result["nets"]:
        for leg in net["legs"]:
            assert leg["routed"] or leg["reason"], (net["net"], leg["pins"])

    assert _net(result, "VDD")["status"] == "partial"
    assert [entry["net"] for entry in result["unrouted_reasons"]] == ["VDD"]
    assert (
        "could not be connected into one net" in result["unrouted_reasons"][0]["reason"]
    )
    assert exit_code_for(result) == 3
