"""Shapes that database-grid rounding, or a shared cut layer, hides from the
abstract macro pruning passes (#12398).

A taper that ends in a tip thinner than one database unit still connects what
it touches, although ``Region.merged`` reduces it to the box beside it. Two cuts
on one sub-metal layer are separate nets, although they share a layer.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from test_abstract_interior_prune import _LI1, _MET1, _MET1_LABEL, _place, _write_lef
from test_abstract_interior_prune import traced as traced
from test_abstract_interior_prune_findings import (
    _design,
    _extract_both,
    _isolated_boxes,
    _label,
)

_LI1_PIN, _LICON, _POLY = (67, 5), (66, 44), (66, 20)

#: gf180mcu with a conductor level below metal1, whose "up" cut joins metal1.
_SUB_METAL_DECK = """
from dataclasses import replace
from klayout_tools.decks.extraction_sub_metal import SubMetalCut, SubMetalLevel
from klayout_tools.decks.gf180mcu import EXTRACTION_DECK as BASE

EXTRACTION_DECK = replace(BASE, sub_metals=(
    SubMetalLevel("gate_contact", (950, 0), (
        SubMetalCut("down", (951, 0), "poly"),
        SubMetalCut("up", (952, 0), 0),
    )),
))
"""


def _box(cell, pair, *bounds):
    cell.shapes(cell.layout().layer(*pair)).insert(kdb.Box(*bounds))


def _triangle(cell, pair, *points):
    polygon = kdb.Polygon([kdb.Point(x, y) for x, y in points])
    cell.shapes(cell.layout().layer(*pair)).insert(polygon)


def _taper(cell, pair, x=0, y=0, half_height=2000):
    """A tip at ``x + 10000`` reaching 40 DBU past the box it is drawn over."""
    _triangle(cell, pair, (x, y - 100), (x + 10000, y), (x, y + 100))
    _box(cell, pair, x, y - half_height, x + 9960, y + half_height)


def _lvs(tmp_path, reference, lef=None, deck_file=None):
    layout = {
        "file": str(tmp_path / "top.gds"),
        "top": "top",
        "abstract_cells": ["MAC"],
    }
    request = {"layout": layout, "reference": {"netlist": str(reference), "top": "top"}}
    if lef:
        layout["abstract_cell_lef"] = [lef]
    if deck_file:
        request["deck_file"] = str(deck_file)
    else:
        layout["deck"] = request["reference"]["deck"] = "sky130"
    return run_lvs(json.dumps(request))


def _cards(path):
    return [line for line in path.read_text().splitlines() if line.startswith("XMAC")]


def _header(path):
    lines = path.read_text().splitlines()
    return next(line for line in lines if line.startswith(".SUBCKT top"))


def _tapers_in_macro(layout, top, macro):
    _taper(macro, _MET1)
    for x in (0, 40000):
        for left, right, name in ((9965, 9980, "L"), (10000, 10500, "R")):
            _box(top, _MET1, x + left, -500, x + right, 500)
            _label(
                layout,
                top,
                _MET1_LABEL,
                f"{name}{x // 1000}",
                x + (left + right) // 2,
                0,
            )


def _tapers_in_parent(layout, top, macro):
    _box(macro, _MET1, 9970, -500, 9990, 1500)
    for x in (0, 40000):
        # A diagonal that survives merging, unlike the tips below.
        corner = (x, 400), (x + 100, 500), (x + 100, 400)
        _triangle(top, _MET1, *corner)
        for y, name in ((0, "L"), (1000, "R")):
            _taper(top, _MET1, x, y, half_height=200)
            _label(layout, top, _MET1_LABEL, f"{name}{x // 1000}", x + 1000, y)


@pytest.mark.parametrize("draw", [_tapers_in_macro, _tapers_in_parent])
def test_short_through_a_sub_dbu_tip_is_reported(tmp_path, monkeypatch, traced, draw):
    layout, top, macro = _design()
    _box(macro, _MET1, 0, 6000, 1000, 7000)
    lef = _write_lef(tmp_path / "mac.lef", {"Z": (0, 6, 1, 7)})
    _isolated_boxes(layout, macro, _LI1)
    draw(layout, top, macro)
    for x in (0, 40):
        _place(layout, top, macro, x)
    full, pruned, reference, result = _extract_both(
        tmp_path, monkeypatch, layout, "sky130", abstract_cell_lef_paths=(lef,)
    )
    header = _header(reference)
    assert set(header.split()[2:]) == {"L0|R0", "L40|R40"}
    assert set(_header(result).split()[2:]) == {"L0|R0", "L40|R40"}
    assert pruned["dead_metal"] == full["dead_metal"]
    assert traced[1]["metal0"] < traced[0]["metal0"]

    separate = tmp_path / "separate.spice"
    separate.write_text(
        reference.read_text().replace(header, ".SUBCKT top L0 R0 L40 R40")
    )
    verdict = _lvs(tmp_path, separate, lef)
    assert verdict["status"] == "mismatch"
    assert [m["category"] for m in verdict["mismatches"]].count("pin.short") == 2


def test_label_candidate_pass_follows_a_sub_dbu_tip(tmp_path, monkeypatch):
    """One placement and no LEF, so only the pre-erasure label pass prunes."""
    layout, top, macro = _design()
    _place(layout, top, macro)
    _isolated_boxes(layout, macro, _LI1)
    _taper(macro, _LI1)
    _label(layout, macro, _LI1_PIN, "P", 1000, 0)
    _box(macro, _LICON, 9990, -200, 10500, 200)
    _box(macro, _POLY, 9980, -300, 12950, 300)
    _box(macro, _LICON, 12200, -200, 12600, 200)
    _box(macro, _LI1, 12000, -300, 13000, 300)
    _label(layout, top, _LI1_PIN, "REMOTE", 12500, 0)
    _, _, reference, result = _extract_both(tmp_path, monkeypatch, layout, "sky130")
    assert _cards(reference) == _cards(result) == ["XMAC_0 REMOTE MAC"]
    assert _lvs(tmp_path, reference)["status"] == "match"


def test_two_cuts_on_one_layer_at_a_pin_keep_the_full_routing(tmp_path, monkeypatch):
    """The cuts meet at pin P with no metal there, and each reaches its own pad.
    Which one the probe returns depends on cluster order."""
    metal, label, cut = (34, 0), (34, 10), (952, 0)
    layout, top, macro = _design()
    deck = tmp_path / "subdeck.py"
    deck.write_text(_SUB_METAL_DECK)
    lef = _write_lef(tmp_path / "mac.lef", {"P": (-0.1, -0.1, 0.1, 0.1)})
    _isolated_boxes(layout, macro, metal)
    _label(layout, macro, label, "P", 0, 0)
    for y, name in ((1000, "B"), (-1000, "A")):  # the upper cut comes first
        _box(macro, cut, -100, min(y, 0), 100, max(y, 0))
        _box(macro, metal, -200, y - 200, 200, y + 200)
        for x in (0, 40000):
            _label(layout, top, label, f"{name}{x // 1000}", x, y)
    for x in (0, 40):
        _place(layout, top, macro, x)
    _, _, reference, result = _extract_both(
        tmp_path,
        monkeypatch,
        layout,
        None,
        abstract_cell_lef_paths=(lef,),
        deck_file=str(deck),
    )
    assert _cards(result) == _cards(reference)
    assert _lvs(tmp_path, reference, lef, deck)["status"] == "match"
