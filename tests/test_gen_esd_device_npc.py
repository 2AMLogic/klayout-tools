"""``klt gen esd_device`` caps its ``gate_contact`` poly licons with ``npc``
(issue #11397).

The grounded-gate clamp draws the same contacted gate stack ``mos_array`` does,
so sky130's ``licon.15`` (``licon.enclosed.npc.1``) asks the same cap of it.
The bare-poly default has no poly licon and draws no ``npc``; a contact landed
on that gate port is the lander's to cap (``tests/test_gen_gate_port_npc.py``).
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.drc import run_drc
from klayout_tools.gen import generate
from klayout_tools.gen_npc import _PDK_NPC_MARGIN_UM

pytestmark = pytest.mark.usefixtures("pdk_isolation")

LICON, POLY, NPC = (66, 44), (66, 20), (95, 20)
NPC_RULE = "licon.enclosed.npc.1"  # licon.15


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    make_install(root, "sky130A", assets=())
    return root


def _generate(tmp_path, pdk_root, params):
    output = tmp_path / "esd.gds"
    generate(
        {
            "generator": "esd_device",
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )
    layout = kdb.Layout()
    layout.read(str(output))
    top = layout.top_cell()
    regions = {
        pair: kdb.Region(top.begin_shapes_rec(layout.layer(*pair))).merged()
        for pair in (LICON, POLY, NPC)
    }
    return output, layout.dbu, regions


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"fingers": 1},
        {"fingers": 8},
        {"add_guard_ring": False},
        {"salicide_block": True},
    ],
    ids=["default", "one_finger", "eight_fingers", "no_ring", "block"],
)
def test_every_sky130_gate_contact_is_capped_with_npc(tmp_path, pdk_root, params):
    output, dbu, regions = _generate(
        tmp_path, pdk_root, {"gate_contact": True, **params}
    )
    poly_licons = regions[LICON] & regions[POLY]
    assert poly_licons.count() == params.get("fingers", 4)  # one per finger

    caps = poly_licons.sized(round(_PDK_NPC_MARGIN_UM["sky130"] / dbu))
    assert (caps - regions[NPC]).is_empty()

    report = run_drc(str(output), "sky130")
    assert report["status"] == "clean", report["violations"]
    assert NPC_RULE in report["coverage"]["rules_checked"]


def test_a_bare_gate_draws_no_npc(tmp_path, pdk_root):
    _, _, regions = _generate(tmp_path, pdk_root, {})

    assert (regions[LICON] & regions[POLY]).is_empty()
    assert regions[NPC].is_empty()
