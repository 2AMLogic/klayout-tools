"""The sky130 ``npc`` cap of a contact landed on a bare-poly gate port
(#11397, following #461 / #781).

sky130's ``licon.15`` asks ``npc`` 0.1 um around every ``licon`` on ``poly``,
which the curated deck enforces as ``licon.enclosed.npc.1``. ``klt gen`` caps
the poly contacts it draws -- the ``gate_contact`` stack, and every
``res_array`` end contact -- but a bare-poly gate landing pad carries none,
so the port contract is that whoever lands the contact caps it
(`docs/cli/gen.md`, ``gate_contact``). These tests pin that contract from
both sides: the landing with its cap is DRC-clean, and the same cut without
it is reported.
"""

from __future__ import annotations

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.sky130_drc_landings import insert_licon_with_li1_landing
from klayout_tools import gen
from klayout_tools.drc import run_drc
from klayout_tools.gen import generate
from test_gen import _layer_bbox, _mos_unit_gds
from test_gen import pdk_root as pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")

NPC_RULE = "licon.enclosed.npc.1"  # licon.15


def _land_gate_contacts(tmp_path, gds, ports, *, cap):
    """Write ``gds`` with a landed licon + li1 pad at every ``ports`` entry;
    with ``cap``, its ``npc`` cap too. Returns the path and the DRC report."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(gds))
    top = layout.top_cell()
    dbu = layout.dbu
    licon = layout.layer(66, 44)
    li1 = layout.layer(67, 20)
    npc = layout.layer(95, 20) if cap else None
    half = gen.cut_fixed_size_um("sky130", (66, 44)) / 2.0
    for x_um, y_um in ports:
        insert_licon_with_li1_landing(
            layout, top, licon, li1, x_um, y_um, half, dbu, npc_idx=npc
        )
    contacted = tmp_path / "contacted.gds"
    contacted.parent.mkdir(parents=True, exist_ok=True)
    layout.write(str(contacted))
    return contacted, run_drc(str(contacted), "sky130")


@pytest.mark.parametrize(
    ("generator", "params", "gate_prefix"),
    [
        ("mos_array", {"rows": 1, "cols": 1, "dummy": 0}, "U0_G"),
        # `finger_topology="series"` (#777) is the shape this landing pad was
        # designed for: the pad sits directly on the first finger, a
        # contact-enclosure height past the diffusion. The `"parallel"`
        # default routes the gate to a comb above the drain strap instead --
        # covered by test_gen.py's `test_mos_array_parallel_fingers_gate_comb_*`.
        # #781: with fingers > 1 in "series" mode every gate finger is its
        # own reported port (`U<i>_G<j>`), not just `U<i>_G` for the first.
        (
            "mos_array",
            {
                "rows": 2,
                "cols": 2,
                "dummy": 1,
                "fingers": 2,
                "finger_topology": "series",
            },
            "U0_G0",
        ),
        ("diff_pair", {"splits": 1, "add_guard_ring": False}, "Q1_1_G"),
        ("diff_pair", {"splits": 2, "add_guard_ring": True}, "Q1_1_G"),
    ],
)
def test_mos_gate_poly_extends_past_diff_and_contact_is_drc_clean(
    tmp_path, pdk_root, generator, params, gate_prefix
):
    """#461: the gate poly must extend past the diffusion's gate-side edge so a
    contact can land on the gate outside the channel. Verify the drawn poly
    (66/20) extends past the diff (65/20) by the landing-pad margin, that the
    reported gate port sits in that extension, and that a contact stack placed
    at the port is DRC-clean (no `poly.enclosing.licon.1`/
    `diff.enclosing.licon.1`). The stack carries an li1 landing pad at li.5's
    own 0.08 um enclosure (see the helper): since #5737 flipped
    `li1.enclosing.licon1.1` to required containment, a bare cut with no li1
    above it is itself a reported defect, not a legal contact. On sky130 it
    carries its `npc` cap too (#11397): the lander's, per the port contract."""
    from klayout_tools.gen import CONTACT_SIZE_UM, ENCLOSURE_MARGIN_UM
    from klayout_tools.gen_layer_params import _gate_pad_clearance_um

    output = tmp_path / f"{generator}_gate.gds"
    report = generate(
        {
            "generator": generator,
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )

    pad_um = CONTACT_SIZE_UM + 2 * ENCLOSURE_MARGIN_UM
    poly_bbox = _layer_bbox(output, 66, 20)
    diff_bbox = _layer_bbox(output, 65, 20)
    # Poly extends the sky130 stand-off (issue #3115) plus a full
    # landing-pad height past the diffusion's top edge.
    clearance_um = _gate_pad_clearance_um("sky130")
    assert poly_bbox["top"] == pytest.approx(diff_bbox["top"] + clearance_um + pad_um)

    gate = next(p for p in report["ports"] if p["name"] == gate_prefix)
    # The reported gate port reports the pad width (not the sub-contact-width
    # gate length); that it sits clear of the diffusion is proven by the
    # contact-DRC check below (no diff.enclosing.licon.1 at the port).
    assert gate["width_um"] == pytest.approx(pad_um)

    # A contact placed at the reported gate port location, capped, is clean.
    _, drc_report = _land_gate_contacts(
        tmp_path, output, [(gate["x_um"], gate["y_um"])], cap=True
    )
    offending = [
        v["rule"]
        for v in drc_report["violations"]
        if v["rule"] in ("poly.enclosing.licon.1", "diff.enclosing.licon.1")
    ]
    assert offending == [], drc_report["violations"]
    assert drc_report["status"] == "clean", drc_report["violations"]

    # The same cut without its cap is the lander's licon.15 finding: the
    # generator drew the bare pad and nothing to cap.
    _, bare = _land_gate_contacts(
        tmp_path / "bare", output, [(gate["x_um"], gate["y_um"])], cap=False
    )
    assert bare["rule_counts"].get(NPC_RULE, 0) >= 1, bare["violations"]
    assert set(bare["rule_counts"]) == {NPC_RULE}, bare["violations"]


def test_mos_array_series_fingers_gate_contacts_are_drc_clean(tmp_path, pdk_root):
    """#781's acceptance bar: a contact placed at *any* reported gate port
    (not just the first finger's, as before) is DRC-clean -- every finger
    is padded per #461, not just the first. Each contact carries an li1
    landing pad at li.5's 0.08 um enclosure (see the helper): since #5737
    flipped `li1.enclosing.licon1.1` to required containment, a bare cut is
    itself a reported defect, not a legal contact."""
    gds_path, report = _mos_unit_gds(
        tmp_path, pdk_root, "series3_contacts", fingers=3, finger_topology="series"
    )
    ports = [
        (p["x_um"], p["y_um"]) for p in report["ports"] if p["name"].startswith("U0_G")
    ]
    assert len(ports) == 3

    _, capped = _land_gate_contacts(tmp_path, gds_path, ports, cap=True)
    assert capped["status"] == "clean", capped["violations"]
    # One finding per landed finger without the cap.
    _, bare = _land_gate_contacts(tmp_path / "bare", gds_path, ports, cap=False)
    assert bare["rule_counts"] == {NPC_RULE: 3}, bare["violations"]
