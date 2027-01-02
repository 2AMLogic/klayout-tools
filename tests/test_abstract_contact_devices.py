"""The parent-contact check sees the nets the flat extractor sees (#12497).

A recognised device in an abstracted cell ends a net: a resistor body and an
inductor winding do not conduct, and a MiM top-plate via does not reach the
bottom plate under it. A tap does the opposite and joins pads through its
well or the substrate. Each case here compares the warning against what
``klt lvs`` says of the same layout without abstraction.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import extract as extract_module
from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract import run_extract
from klayout_tools.extract_abstract import collect_abstract_instances
from klayout_tools.extract_abstract_contacts import parent_contact_warnings
from klayout_tools.lvs import run_lvs
from test_abstract_capacitor_top_via import _mim_macro_layout
from test_extract_sg13g2_inductor import TOPMETAL2, TOPMETAL2_TEXT, _add_winding
from test_lvs_abstract_contact_check import _lvs, _nets
from test_lvs_gf180mcu_efuse import _draw_fuse

FIELD = "abstract_cell_contact_check"
NWELL, ACTIVE, NPLUS, PPLUS = (21, 0), (22, 0), (32, 0), (31, 0)
CONTACT, M1, M1_LABEL = (33, 0), (34, 0), (34, 10)


def _rect(layout, cell, layer, *box):
    cell.shapes(layout.layer(*layer)).insert(kdb.Box(*box))


def _label(layout, cell, layer, name, x, y):
    cell.shapes(layout.layer(*layer)).insert(kdb.Text(name, kdb.Trans(x, y)))


def _warnings(layout, top, deck_name, cell="LEAF") -> list[str]:
    instances = collect_abstract_instances(layout, top, (cell,))
    deck = get_extraction_deck(deck_name)
    return parent_contact_warnings(layout, top, deck, instances, (cell,))


class _Compare:
    """Flat and abstracted ``klt lvs`` of one layout against references
    extracted from it as it was when this object was made."""

    def __init__(self, tmp_path, layout, deck, pattern):
        self.path, self.layout, self.deck = tmp_path, layout, deck
        self.pattern = pattern
        layout.write(str(tmp_path / "top.gds"))
        for ref, patterns in (("flat.spice", ()), ("stub.spice", (pattern,))):
            run_extract(
                str(tmp_path / "top.gds"),
                deck,
                top=layout.top_cell().name,
                top_cell_pins_only=True,
                output=str(tmp_path / ref),
                abstract_cell_patterns=patterns,
            )

    def __call__(self, *, abstract):
        """``(status, (layout nets, reference nets), warnings)``."""
        self.layout.write(str(self.path / "top.gds"))
        top = self.layout.top_cell().name
        spec = {"file": "top.gds", "deck": self.deck, "top": top}
        spec["top_cell_pins"] = True
        if abstract:
            spec.update({"abstract_cells": [self.pattern], FIELD: True})
        reference = {"netlist": "stub.spice" if abstract else "flat.spice", "top": top}
        request = self.path / "request.json"
        request.write_text(json.dumps({"layout": spec, "reference": reference}))
        report = run_lvs(str(request))
        nets = report["counts"]["nets"]
        return report["status"], (nets["layout"], nets["reference"]), report["warnings"]


def test_abutting_diffusions_across_a_well_do_not_join_q_to_vss(tmp_path):
    # The n+ diffusion on Q abuts the p+ diffusion on VSS exactly at the
    # well edge. Only the parent's Metal1 bridge shorts them.
    left = (-6200, 6800, -5500, 8200)
    right = (-5500, 6800, -4800, 8200)
    shapes = [
        ((22, 0), left),
        ((32, 0), left),
        ((22, 0), right),
        ((31, 0), right),
        ((21, 0), (-5500, 6500, -4500, 8500)),
        ((33, 0), (-6060, 7940, -5940, 8060)),
        ((33, 0), (-5060, 6940, -4940, 7060)),
    ]
    for fault, expected in (
        ("clean", ("match", (16, 16))),
        ("q_vss", ("mismatch", (15, 16))),
    ):
        flat = _lvs(tmp_path, fault, abstract=False, at=(1, 1), leaf_shapes=shapes)
        assert (flat["status"], _nets(flat)) == expected
        report = _lvs(tmp_path, fault, abstract=True, at=(1, 1), leaf_shapes=shapes)
        assert (report["status"], _nets(report)) == ("match", (8, 8))
        if fault == "clean":
            assert report["warnings"] == []
        else:
            (warning,) = report["warnings"]
            assert "1 of 4 placement(s)" in warning and "BITCELL_3 " in warning
            assert "at (29.025, 19.975) um" in warning


def _subtract(layout, cell, layer, *box):
    shapes = cell.shapes(layout.layer(*layer))
    kept = kdb.Region(shapes) - kdb.Region(kdb.Box(*box))
    shapes.clear()
    shapes.insert(kept)


def _flat_probe_labels(tmp_path, layout, leaf, point):
    """Which pin shares the second pad's net in the unabstracted cell?

    A floating stub alone does not change the flat verdict. Label the pad
    in a separate copy so the probe never becomes an abstract pin.
    """
    copy = layout.dup()
    cell = copy.cell(leaf.name)
    _label(copy, cell, M1_LABEL, "PROBE", *point)
    gds = tmp_path / "probe.gds"
    cell.write(str(gds))
    report = run_extract(str(gds), "gf180mcu", output=str(tmp_path / "probe.spice"))
    labels = [{p["text"] for p in net["label_positions_um"]} for net in report["nets"]]
    (probed,) = [names for names in labels if "PROBE" in names]
    return probed


@pytest.mark.parametrize("device", ["schottky", "efuse"])
def test_two_pads_on_one_device_terminal_share_the_pin_only_with_contacts(
    tmp_path, device
):
    layout = kdb.Layout()
    if device == "schottky":
        layout.read(str(Path(__file__).parent / "fixtures/gf180mcu_sc_diode/m1.oas"))
        leaf = layout.top_cell()
        # Cut the strap between the cathode pickups, leaving the deep well.
        _subtract(layout, leaf, M1, 400, -500, 1500, 0)
        pins = [("K", 180, 12000), ("A", 950, 12000)]
        for pin in pins:
            _label(layout, leaf, M1_LABEL, *pin)
        probe, terminal = (1720, 12000), "K"
        stub = (1600, 19600, 1800, 21000)
        contacts = (1500, 0, 1900, 20000)
        location = "(1.700, 19.800)"
    else:
        leaf = layout.create_cell("FUSE")
        _draw_fuse(layout, leaf, 0, ("A", "C"))
        # Two separate Metal1 pads on the same poly anode.
        _subtract(layout, leaf, M1, 1200, 700, 1450, 1600)
        _rect(layout, leaf, CONTACT, 600, 785, 820, 1005)
        pins = [("A", 1000, 1100), ("C", 4500, 1100)]
        probe, terminal = (1700, 1200), "A"
        stub = (1500, 1100, 1900, 2200)
        contacts = (1500, 700, 1900, 1100)
        location = "(1.700, 1.317)"

    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
    for name, x, y in pins:
        _rect(layout, top, M1, x - 50, y - 50, x + 50, y + 50)
        _label(layout, top, M1_LABEL, name, x, y)
    compare = _Compare(tmp_path, layout, "gf180mcu", leaf.name)
    assert compare(abstract=True) == ("match", (2, 2), [])
    _rect(layout, top, M1, *stub)
    assert compare(abstract=False)[:2] == ("match", (2, 2))
    assert _flat_probe_labels(tmp_path, layout, leaf, probe) == {"PROBE", terminal}
    assert compare(abstract=True) == ("match", (2, 2), [])

    # Without the pickup contacts the same parent wire lands on an island.
    _subtract(layout, leaf, CONTACT, *contacts)
    assert _flat_probe_labels(tmp_path, layout, leaf, probe) == {"PROBE"}
    status, nets, warnings = compare(abstract=True)
    assert (status, nets) == ("match", (2, 2))
    (warning,) = warnings
    assert f"parent 34/0 on internal 34/0 at {location} um" in warning


def _coil(*, marked: bool = True, leads: bool = True) -> tuple[kdb.Layout, kdb.Cell]:
    """One placement of ``COIL``, an ``inductor2`` winding with only its left
    lead a pin. The parent reaches that pin; the right lead is internal."""
    layout = kdb.Layout()
    coil, top = layout.create_cell("COIL"), layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(coil.cell_index(), kdb.Trans()))
    _add_winding(coil, 0, ("A", "B"))
    texts = coil.shapes(layout.layer(*TOPMETAL2_TEXT))
    for text in [s for s in texts.each() if s.text_string == "B"]:
        texts.erase(text)
    if not marked:
        coil.shapes(layout.layer(27, 0)).clear()
    if not leads:
        metal = coil.shapes(layout.layer(*TOPMETAL2))
        for lead in [s for s in metal.each() if s.bbox().top == 0]:
            metal.erase(lead)
        texts.clear()
        _label(layout, coil, TOPMETAL2_TEXT, "A", 3000, 1000)
    _rect(layout, top, TOPMETAL2, 2000, -10000, 4000, 0)
    _label(layout, top, TOPMETAL2_TEXT, "A", 3000, -5000)
    return layout, top


def test_a_winding_does_not_make_its_far_lead_pin_metal(tmp_path):
    layout, top = _coil()
    compare = _Compare(tmp_path, layout, "sg13g2", "COIL")
    _rect(layout, top, TOPMETAL2, 3000, -7000, 37000, -6000)
    assert compare(abstract=False)[:2] == ("mismatch", (2, 3))
    status, nets, warnings = compare(abstract=True)
    assert (status, nets) == ("match", (1, 1))
    (warning,) = warnings
    assert "parent 134/0 on internal 134/0 at (36.500, -6.500) um" in warning
    assert warning.count("parent 134/0 on") == 1


@pytest.mark.parametrize(("marked", "end"), [(True, 35000), (False, 37000)])
def test_no_warning_short_of_the_far_lead_or_on_a_plain_wire(marked, end):
    layout, top = _coil(marked=marked)
    _rect(layout, top, TOPMETAL2, 3000, -7000, end, -6000)
    assert _warnings(layout, top, "sg13g2", "COIL") == []


def test_a_winding_port_is_reported_where_only_the_parent_draws_the_lead():
    # The winding ends at its pins, so the parent's own leads abut them.
    layout, top = _coil(leads=False)
    assert _warnings(layout, top, "sg13g2", "COIL") == []
    _rect(layout, top, TOPMETAL2, 36000, -10000, 38000, 0)
    (warning,) = _warnings(layout, top, "sg13g2", "COIL")
    assert "parent 134/0 on internal 134/0 at (37.000, 0.000) um" in warning


@pytest.mark.parametrize("marked", [True, False])
def test_a_metal_resistor_does_not_make_its_far_head_pin_metal(marked):
    # sky130 res_generic_m1: met1 with its body under the 68/13 marker.
    layout = kdb.Layout()
    leaf, top = layout.create_cell("LEAF"), layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
    _rect(layout, leaf, (68, 20), 0, 0, 10000, 1000)
    if marked:
        _rect(layout, leaf, (68, 13), 3000, 0, 7000, 1000)
    _label(layout, leaf, (68, 5), "A", 500, 500)
    _rect(layout, top, (68, 20), -2000, 200, 200, 800)
    _rect(layout, top, (68, 20), 4000, 400, 5000, 2000)  # on the body only
    assert _warnings(layout, top, "sky130") == []
    _rect(layout, top, (68, 20), 9000, 200, 12000, 800)
    warnings = _warnings(layout, top, "sky130")
    assert len(warnings) == (1 if marked else 0)
    if marked:
        assert "parent 68/20 on internal 68/20 at (9.500, 0.500) um" in warnings[0]


def test_a_parent_via_on_a_mim_top_plate_does_not_touch_the_bottom(tmp_path):
    layout = _mim_macro_layout()
    macro, top = layout.cell("mylib__mimmacro"), layout.top_cell()
    macro.shapes(layout.layer(70, 5)).clear()
    for datatype in (5, 20):
        top.shapes(layout.layer(70, datatype)).clear()
    compare = _Compare(tmp_path, layout, "sky130", "mylib__*")
    via = layout.layer(70, 44)
    top.shapes(via).insert(macro.shapes(via))
    macro.shapes(via).clear()
    assert compare(abstract=False)[:2] == ("match", (3, 3))
    assert compare(abstract=True) == ("match", (2, 2), [])

    # Beside the plate the same via does reach the bottom metal.
    plate = kdb.Region(macro.begin_shapes_rec(layout.layer(89, 44))).bbox()
    _rect(layout, top, (70, 44), 800, plate.top - 50, 1200, plate.top + 50)
    (warning,) = _warnings(layout, top, "sky130", "mylib__mimmacro")
    assert warning.count("parent 70/44 on internal 70/20") == 1


def _two_ties(deck: str, *, well: str) -> tuple[kdb.Layout, kdb.Cell]:
    """``LEAF``: two contacted ties, each under its own Metal1 pad, with the
    left pad the VDD pin and a parent wire on the right one. ``well`` is
    ``"joined"``, ``"split"`` or ``"none"`` (ties in the substrate)."""
    layout = kdb.Layout()
    leaf, top = layout.create_cell("LEAF"), layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
    extraction = get_extraction_deck(deck)
    if well == "joined":
        _rect(layout, leaf, extraction.nwell, -1000, -1000, 6000, 2000)
    elif well == "split":
        _rect(layout, leaf, extraction.nwell, -1000, -1000, 2000, 2000)
        _rect(layout, leaf, extraction.nwell, 3000, -1000, 6000, 2000)
    implant = extraction.tap_pplus if well == "none" else extraction.tap_nplus
    for x in (0, 4000):
        for layer in (extraction.active, implant):
            if layer is not None:
                _rect(layout, leaf, layer, x, 0, x + 1000, 1000)
        _rect(layout, leaf, extraction.contact, x + 400, 400, x + 600, 600)
        _rect(layout, leaf, extraction.metals[0], x + 200, 200, x + 800, 800)
    _label(layout, leaf, extraction.metal_labels[0], "VDD", 500, 500)
    _rect(layout, top, extraction.metals[0], 4600, 400, 8000, 600)
    return layout, top


@pytest.mark.parametrize("deck", ["gf180mcu", "sg13cmos5l", "sg13g2"])
@pytest.mark.parametrize("well", ["joined", "split", "none"])
def test_derived_ties_join_pads_through_one_well_or_the_substrate(deck, well):
    warnings = _warnings(*_two_ties(deck, well=well), deck)
    assert len(warnings) == (1 if well == "split" else 0)
    if warnings:
        assert "at (4.700, 0.500) um" in warnings[0]


def test_a_well_tie_verdict_matches_flat_extraction(tmp_path):
    layout, top = _two_ties("gf180mcu", well="joined")
    _label(layout, top, M1_LABEL, "VDD", 7000, 500)
    compare = _Compare(tmp_path, layout, "gf180mcu", "LEAF")
    assert compare(abstract=False)[0] == "match"
    status, _nets, warnings = compare(abstract=True)
    assert (status, warnings) == ("match", [])


def test_isolated_and_shared_substrate_ties_stay_apart():
    # A deep n-well around the right tie gives it a substrate of its own.
    layout, top = _two_ties("gf180mcu", well="none")
    assert _warnings(layout, top, "gf180mcu") == []
    deck = get_extraction_deck("gf180mcu")
    assert deck.substrate_isolation is not None
    leaf = layout.cell("LEAF")
    _rect(layout, leaf, deck.substrate_isolation, 3000, -1000, 6000, 2000)
    ring = kdb.Region(kdb.Box(2800, -1200, 6200, 2200)) - kdb.Region(
        kdb.Box(3200, -800, 5800, 1800)
    )
    leaf.shapes(layout.layer(*NWELL)).insert(ring)
    (warning,) = _warnings(layout, top, "gf180mcu")
    assert "at (4.700, 0.500) um" in warning


def test_a_lef_edited_only_while_it_is_parsed_does_not_resume(tmp_path, monkeypatch):
    # The file holds one port before and after the run, and two while the
    # extraction reads it, so its warnings are those of the two-port LEF.
    layout = kdb.Layout()
    leaf, top = layout.create_cell("LEAF"), layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
    for x in (0, 2000):
        _rect(layout, leaf, M1, x, 0, x + 400, 400)
    _rect(layout, top, M1, 0, 100, 2400, 300)
    _label(layout, top, M1_LABEL, "P", 200, 200)
    layout.write(str(tmp_path / "pads.gds"))
    (tmp_path / "ref.spice").write_text(
        ".SUBCKT TOP P\nX1 P LEAF\n.ENDS TOP\n.SUBCKT LEAF P\n.ENDS LEAF\n"
    )
    rects = ["        RECT 0 0 0.4 0.4 ;\n", "        RECT 2 0 2.4 0.4 ;\n"]
    one, two = (
        "MACRO LEAF\n  PIN P\n    PORT\n      LAYER Metal1 ;\n"
        + "".join(rects[:count])
        + "    END\n  END P\nEND LEAF\n"
        for count in (1, 2)
    )
    lef = tmp_path / "leaf.lef"
    lef.write_text(one)
    spec = {"file": "pads.gds", "deck": "gf180mcu", "top": "TOP", FIELD: True}
    spec.update(abstract_cells=["LEAF"], abstract_cell_lef="leaf.lef")

    def run(**options):
        request = {"layout": {**spec, "top_cell_pins": True}, "options": options}
        request["reference"] = {"netlist": "ref.spice", "top": "TOP"}
        (tmp_path / "request.json").write_text(json.dumps(request))
        return run_lvs(str(tmp_path / "request.json"))

    load = extract_module.load_abstract_cell_lefs

    def load_during_an_edit(*args):
        lef.write_text(two)
        try:
            return load(*args)
        finally:
            lef.write_text(one)

    with monkeypatch.context() as patched:
        patched.setattr(extract_module, "load_abstract_cell_lefs", load_during_an_edit)
        assert run(keep_extracted=True)["warnings"] == []
    fresh = run(resume_extract=True, keep_extracted=True)
    assert fresh["layout_checkpoint"]["resumed"] is False
    (warning,) = fresh["warnings"]
    assert "parent 34/0 on internal 34/0 at (2.200, 0.200) um" in warning
    assert run(resume_extract=True)["layout_checkpoint"]["resumed"] is True


def _mim_pads(spec, cap, cut):
    # Only the left pad carries pin T. The right pad reaches it through
    # the plate unless a gap or a dummy strip divides the plate in two.
    plate, upper = cap.top_plate, cap.top_plate_via_metal
    top_label = spec.metal_labels[spec.metals.index(upper)]
    layout = kdb.Layout()
    leaf, top = layout.create_cell("LEAF"), layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
    _rect(layout, leaf, cap.bottom_plate, 0, 0, 6000, 2000)
    if cut == "gap":
        _rect(layout, leaf, plate, 500, 500, 2500, 1500)
        _rect(layout, leaf, plate, 3500, 500, 5500, 1500)
    else:
        _rect(layout, leaf, plate, 500, 500, 5500, 1500)
    if cut == "dummy":
        _rect(layout, leaf, spec.dummy, 2500, 0, 3500, 2000)
    for x in (1000, 4000):
        _rect(layout, leaf, cap.top_plate_via, x, 800, x + 400, 1200)
        _rect(layout, leaf, upper, x - 100, 700, x + 500, 3500)
    _label(layout, leaf, top_label, "T", 1200, 1000)
    _rect(layout, top, upper, 1000, 2700, 1400, 3600)
    _label(layout, top, top_label, "T", 1200, 3400)
    return layout, leaf, top


@pytest.mark.parametrize("deck", ["sky130", "sg13g2"])
@pytest.mark.parametrize("cut", ["none", "gap", "dummy"])
def test_a_mim_top_plate_joins_the_metal_over_it(tmp_path, deck, cut):
    spec = get_extraction_deck(deck)
    cap = spec.capacitors[0]
    layout, leaf, top = _mim_pads(spec, cap, cut)
    bottom_label = spec.metal_labels[spec.metals.index(cap.bottom_plate)]
    _label(layout, leaf, bottom_label, "B", 150, 1000)
    _rect(layout, top, cap.bottom_plate, -2500, 800, 200, 1200)
    _label(layout, top, bottom_label, "B", -2000, 1000)
    compare = _Compare(tmp_path, layout, deck, "LEAF")
    assert compare(abstract=True) == ("match", (2, 2), [])

    # Both ends of the bridge land on ordinary metal outside the plate.
    _rect(layout, top, cap.top_plate_via_metal, 1200, 2800, 4200, 3200)
    flat = compare(abstract=False)
    status, nets, warnings = compare(abstract=True)
    assert (status, nets) == ("match", (2, 2))
    if cut == "none":
        assert flat[:2] == ("match", (2, 2))
        assert warnings == []
    else:
        assert flat[:2] == ("mismatch", (2, 3))
        (warning,) = warnings
        assert "at (4.050, 3.000) um" in warning


def test_only_a_declared_top_via_connects_pads_above_an_isolated_plate():
    # A custom deck can put the bottom plate outside its routing stack and
    # leave the top unwired. Neither plate alone connects the upper pads.
    spec = get_extraction_deck("sg13g2")
    cap = replace(spec.capacitors[0], bottom_plate=(400, 0))
    layout, _, top = _mim_pads(spec, cap, "none")
    _rect(layout, top, cap.top_plate_via_metal, 1200, 2800, 4200, 3200)
    instances = collect_abstract_instances(layout, top, ("LEAF",))

    def check(device):
        deck = replace(spec, capacitors=(device,))
        return parent_contact_warnings(layout, top, deck, instances, ("LEAF",))

    assert check(cap) == []
    (warning,) = check(replace(cap, top_plate_via=None, top_plate_via_metal=None))
    assert "parent 126/0 on internal 126/0 at (4.050, 3.000) um" in warning
