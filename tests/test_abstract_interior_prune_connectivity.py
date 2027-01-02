"""Pin bindings and device terminals across a pruned macro boundary (#12398)."""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from test_abstract_interior_prune import (
    _CONTACT,
    _LI1,
    _LI1_LABEL,
    _MET1,
    _MET1_LABEL,
    _draw,
    _normalized,
    _place,
    _write_lef,
)
from test_abstract_interior_prune import traced as traced
from test_abstract_interior_prune_findings import (
    _design,
    _extract_both,
    _isolated_boxes,
    _label,
    _net_names,
)

_Z = {"Z": (0, 6, 1, 7)}


def _check_lvs(tmp_path, monkeypatch, layout, ports, deck="sky130", **options):
    """Compare with full-routing SPICE at the production pruning thresholds."""
    lef = _write_lef(tmp_path / "mac.lef", ports)
    full, pruned, reference, result = _extract_both(
        tmp_path, monkeypatch, layout, deck, abstract_cell_lef_paths=(lef,), **options
    )
    request = {
        **options,
        "layout": {
            "file": str(tmp_path / "top.gds"),
            "top": "top",
            "abstract_cells": ["MAC"],
            "abstract_cell_lef": [lef],
        },
        "reference": {"netlist": str(reference), "top": "top"},
    }
    if deck is not None:
        request["layout"]["deck"] = request["reference"]["deck"] = deck
    lvs = run_lvs(json.dumps(request))
    assert lvs["status"] == "match", lvs["mismatches"]
    assert full["device_count"] == pruned["device_count"]

    def bindings(path):
        cards = (line.split() for line in path.read_text().splitlines())
        return {
            card[0]: [_normalized(net) for net in card[1:-1]]
            for card in cards
            if card and card[0].startswith("XMAC_")
        }

    pins = bindings(result)
    assert len(pins) == 2
    assert pins == bindings(reference)
    return pruned, sorted(pins.values())


def _scaled(parent, child, mag, x, y=0):
    trans = kdb.ICplxTrans(mag, 0, False, x, y)
    parent.insert(kdb.CellInstArray(child.cell_index(), trans))


@pytest.mark.parametrize("offset", [1, 2])
def test_composed_placement_must_preserve_the_grid(
    tmp_path,
    monkeypatch,
    traced,
    offset,
):
    # Unit composed scale, but half a DBU of translation when offset=1.
    # The strap's right edge rounds to x=1000 alongside both parent wires.
    layout, top, macro = _design()
    _draw(layout, macro, _MET1, _Z["Z"])
    _isolated_boxes(layout, macro, _LI1)
    _draw(layout, macro, _MET1, (0.099, 0, 0.999, 4))
    _draw(layout, macro, _MET1, (3, -2, 4, -1))
    _label(layout, macro, _MET1_LABEL, "Q", 3500, -1500)
    parent = layout.create_cell("PARENT")
    _scaled(parent, macro, 2, offset)
    for x in (0, 40):
        _scaled(top, parent, 0.5, x * 1000)
        _draw(layout, top, _MET1, (x + 3.25, -1.5, x + 3.75, 0.5))
        _draw(layout, top, _MET1, (x + 0.5, 6.25, x + 5, 6.75))
        _draw(layout, top, _MET1, (x + 4.5, 3.25, x + 5, 6.75))
        for name, y in (("L", 0.5), ("R", 3.5)):
            _draw(layout, top, _MET1, (x + 1, y - 0.25, x + 5, y + 0.25))
            _label(
                layout, top, _MET1_LABEL, f"{name}{x}", x * 1000 + 4500, int(y * 1000)
            )

    _, pins = _check_lvs(tmp_path, monkeypatch, layout, _Z)
    assert pins == [["L0|R0"] * 2, ["L40|R40"] * 2]
    assert (traced[1]["metal0"] < traced[0]["metal0"]) == (offset == 2)


@pytest.mark.parametrize("tied", [False, True])
def test_child_rounding_cannot_short_or_open_a_strap(
    tmp_path,
    monkeypatch,
    traced,
    tied,
):
    layout, top, macro = _design()
    _draw(layout, macro, _MET1, _Z["Z"])
    _isolated_boxes(layout, macro, _LI1)
    child = layout.create_cell("CHILD")
    if tied:
        strap = (1, 1, 4005, 2001)
        wires = [(-21100, -400, -19900, 300), (-18300, -400, -17000, 300)]
    else:
        strap = (1, 1, 1005, 101)
        wires = [(-20250, -575, -19800, -550), (-19397, -575, -19150, -550)]
    child.shapes(layout.layer(*_MET1)).insert(kdb.Box(*strap))
    _scaled(macro, child, 0.5, 100, 10)
    _place(layout, top, macro, -20, -0.6)
    _place(layout, top, macro, 40)
    for name, wire in zip(("L", "R"), wires, strict=True):
        box = kdb.Box(*wire)
        top.shapes(layout.layer(*_MET1)).insert(box)
        _label(layout, top, _MET1_LABEL, name, box.center().x, box.center().y)
    report, _ = _check_lvs(tmp_path, monkeypatch, layout, _Z)
    assert ({"L|R"} if tied else {"L", "R"}) <= _net_names(report)
    assert traced[0] == traced[1]


@pytest.mark.parametrize("bipolar", [True, False], ids=["emitter", "cathode"])
def test_parent_device_terminals_join_through_the_macros_contacts(
    tmp_path,
    monkeypatch,
    traced,
    bipolar,
):
    layout, top, macro = _design()
    spec = tmp_path / "custom.py"
    devices = (
        "bipolars=(BipolarDevice(base=(64,20), emitter=(761,0), "
        "marker=(760,0), class_name='pnp'),)"
        if bipolar
        else "diodes=(DiodeDevice('buried_diode', marker=(760,0), cathode=(761,0)),)"
    )
    spec.write_text(
        "from dataclasses import replace\n"
        "from klayout_tools.decks.sky130 import EXTRACTION_DECK as D\n"
        "from klayout_tools.decks.extraction import BipolarDevice, DiodeDevice\n"
        f"EXTRACTION_DECK = replace(D, {devices})\n"
    )
    _draw(layout, macro, _MET1, _Z["Z"])
    _isolated_boxes(layout, macro, _LI1)
    _draw(layout, macro, _LI1, (3.2, 0.2, 6.8, 0.8))
    for left in (3.4, 6.2):
        _draw(layout, macro, _CONTACT, (left, 0.3, left + 0.3, 0.6))
    for x in (0, 40):
        _place(layout, top, macro, x)
        for name, dx, pad in (("L", x, x + 0.5), ("R", x + 6, x + 9.5)):
            terminal = (dx, 0, dx + 4, 1)
            _draw(layout, top, (761, 0), terminal)
            if bipolar:
                for layer in ((64, 20), (760, 0)):
                    _draw(layout, top, layer, (dx - 0.5, -0.5, dx + 4.5, 4.5))
                _label(layout, top, (64, 5), f"BASE{name}{x}", dx * 1000 + 2000, 3900)
            else:
                _draw(layout, top, (760, 0), terminal)
            _draw(layout, top, _LI1, (pad - 0.25, 0.25, pad + 0.25, 0.75))
            _draw(layout, top, _CONTACT, (pad - 0.15, 0.35, pad + 0.15, 0.65))
            _label(layout, top, _LI1_LABEL, f"{name}{x}", int(pad * 1000), 500)

    report, _ = _check_lvs(tmp_path, monkeypatch, layout, _Z, None, deck_file=str(spec))
    assert report["device_count"] == 4
    assert {"L0|R0", "L40|R40"} <= _net_names(report)
    assert traced[1]["metal0"] < traced[0]["metal0"]


def _fill_below_probe(layout, macro, layer):
    """Isolated fill positioned to expose a change in native cluster ordering."""
    for i in range(1000):
        a, b = -7000 + 20 * (i % 30), -7000 + 20 * (i // 30)
        macro.shapes(layout.layer(*layer)).insert(kdb.Box(a, b, a + 10, b + 10))


def test_probe_between_mom_port_and_via_keeps_native_choice(
    tmp_path,
    monkeypatch,
    traced,
):
    layout, top, macro = _design()
    metal, port = (8, 0), (8, 2)
    _label(layout, macro, (8, 25), "P", 0, 0)
    _draw(layout, macro, (19, 0), (-0.3, -0.1, 0, 0.1))
    _draw(layout, macro, (10, 0), (-0.24, -3, -0.14, 0.06))
    _fill_below_probe(layout, macro, metal)
    for x in (0, 40):
        _place(layout, top, macro, x)
        _draw(layout, top, (99, 39), (x - 2.2, -0.5, x + 0.25, 2.5))
        _draw(layout, top, port, (x - 1.8, -0.1, x, 0.1))
        _draw(layout, top, metal, (x - 1.85, -0.15, x - 1.5, 0.15))
        for layer in (metal, port):
            _draw(layout, top, layer, (x - 1.8, 1.5, x - 1.5, 2))
        _label(layout, top, (10, 25), f"HIGH{x}", x * 1000 - 190, -1950)
        _label(layout, top, (8, 25), f"LOW{x}", x * 1000 - 1650, 0)
        _label(layout, top, (8, 25), f"OTHER{x}", x * 1000 - 1650, 1750)

    ports = {"P": (-0.001, -0.001, 0.001, 0.001)}
    report, pins = _check_lvs(tmp_path, monkeypatch, layout, ports, "sg13g2")
    assert report["device_count"] == 2
    assert {net for (net,) in pins} <= {"HIGH0", "HIGH40", "LOW0", "LOW40"}
    assert traced[0] == traced[1]


@pytest.mark.parametrize("plate", [True, False])
def test_single_via_layer_can_answer_a_probe_twice(
    tmp_path, monkeypatch, traced, plate
):
    # The same via3 touches met3 and a MiM top plate at opposite ends.
    # The ordinary via and the separately registered top via can answer
    # the met4 probe with different nets. Without the plate only one can.
    layout, top, macro = _design()
    met3, met4, via3 = (70, 20), (71, 20), (70, 44)
    _label(layout, macro, (71, 5), "P", 0, 0)
    _draw(layout, macro, via3, (-0.3, -0.1, 0, 0.1))
    _draw(layout, macro, met3, (-0.24, -0.06, -0.14, 3))
    _fill_below_probe(layout, macro, _LI1)
    for x in (0, 40):
        _place(layout, top, macro, x)
        if plate:
            _draw(layout, top, (89, 44), (x - 0.4, -2, x + 0.4, -0.08))
        _draw(layout, top, via3, (x - 0.2, -1.9, x + 0.2, -1.5))
        _draw(layout, top, met4, (x - 0.3, -3, x + 0.3, -1.4))
        _label(layout, top, (71, 5), f"HIGH{x}", x * 1000, -2250)
        _label(layout, top, (70, 5), f"LOW{x}", x * 1000 - 190, 1950)
    ports = {"P": (-0.001, -0.001, 0.001, 0.001)}
    _check_lvs(tmp_path, monkeypatch, layout, ports)
    assert (traced[1]["metal0"] == traced[0]["metal0"]) == plate


@pytest.mark.parametrize("complete", [False, True])
def test_remote_mim_plate_connections_survive_pruning(
    tmp_path,
    monkeypatch,
    traced,
    complete,
):
    layout, top, macro = _design()
    met3, met4, via3 = (70, 20), (71, 20), (70, 44)
    _draw(layout, macro, met4, _Z["Z"])
    _isolated_boxes(layout, macro, met3)
    plate = (18, 0, 23, 3)
    _draw(layout, top, (89, 44), plate)
    if complete:
        _draw(layout, top, met3, plate)
    # Without a local bottom plate, distant macro fill is the only reason
    # the extractor registers the top plate and both of its vias.
    for name, x, a in (("L", 0, 19), ("R", 40, 22)):
        _place(layout, top, macro, x)
        pad = x + 0.5
        _draw(layout, top, met4, (a - 0.4, 0.1, a + 0.4, 6.9))
        _draw(layout, top, met4, (min(a, pad), 6.1, max(a, pad), 6.9))
        _draw(layout, top, via3, (a - 0.2, 0.3, a + 0.2, 0.7))
        _label(layout, top, (71, 5), name, a * 1000, 3500)

    report, pins = _check_lvs(tmp_path, monkeypatch, layout, _Z)
    assert pins == [["L|R"], ["L|R"]]
    assert report["device_count"] == int(complete)
    assert traced[1]["metal3"] < traced[0]["metal3"]
