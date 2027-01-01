"""Connectivity regressions around the abstract macro pruning passes (#12398)."""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from helpers.parasitics_file_fixtures import curated_document, write_file
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from test_abstract_interior_prune import (
    _CONTACT,
    _LI1,
    _LI1_LABEL,
    _MCON,
    _MET1,
    _MET1_LABEL,
    _MET2,
    _MET2_LABEL,
    _POLY,
    _VIA,
    _draw,
    _full_routing,
    _normalized,
    _place,
    _write_lef,
)
from test_abstract_interior_prune import traced as traced


def _design():
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    macro = layout.create_cell("MAC")
    return layout, top, macro


def _isolated_boxes(layout, macro, layer):
    for i in range(1000):
        x, y = i % 25, 10 + i // 25
        _draw(layout, macro, layer, (x, y, x + 0.3, y + 0.3))


def _label(layout, cell, layer, name, x, y):
    cell.shapes(layout.layer(*layer)).insert(kdb.Text(name, kdb.Trans(x, y)))


def _extract_both(tmp_path, monkeypatch, layout, deck, patterns=("MAC",), **options):
    gds = tmp_path / "top.gds"
    layout.write(str(gds))
    full_path = tmp_path / "full.spice"
    pruned_path = tmp_path / "pruned.spice"
    with monkeypatch.context() as patched:
        _full_routing(patched)
        full = run_extract(
            str(gds),
            deck,
            output=str(full_path),
            top="top",
            abstract_cell_patterns=patterns,
            **options,
        )
    pruned = run_extract(
        str(gds),
        deck,
        output=str(pruned_path),
        top="top",
        abstract_cell_patterns=patterns,
        **options,
    )
    return full, pruned, full_path, pruned_path


def _net_names(report):
    return {net["name"] for net in report["nets"]}


def test_mom_ports_can_reach_macro_routing_outside_the_marker(
    tmp_path,
    monkeypatch,
    traced,
):
    layout, top, macro = _design()
    metal, port, label, marker = (8, 0), (8, 2), (8, 25), (99, 39)
    _draw(layout, macro, metal, (0, 6, 1, 7))
    _draw(layout, macro, metal, (2.1, 0.2, 3.9, 0.8))
    _isolated_boxes(layout, macro, metal)
    for x in (0, 40):
        _place(layout, top, macro, x)
    for name, mark, signal_port, signal_metal, p, other, q in (
        (
            "L",
            (0, 0, 2, 3),
            (1.85, 0.35, 2.15, 0.55),
            (1.8, 0.3, 1.98, 0.6),
            (1900, 500),
            (0.5, 2, 1, 2.5),
            (800, 2300),
        ),
        (
            "R",
            (4, 0, 6, 3),
            (3.85, 0.35, 4.15, 0.55),
            (4.02, 0.3, 4.2, 0.6),
            (4100, 500),
            (4.5, 2, 5, 2.5),
            (4800, 2300),
        ),
    ):
        _draw(layout, top, marker, mark)
        _draw(layout, top, port, signal_port)
        _draw(layout, top, metal, signal_metal)
        _label(layout, top, label, name, *p)
        for layer in (port, metal):
            _draw(layout, top, layer, other)
        _label(layout, top, label, name + "2", *q)

    lef = _write_lef(tmp_path / "mac.lef", {"Z": (0, 6, 1, 7)})
    full, pruned, reference, _ = _extract_both(
        tmp_path, monkeypatch, layout, "sg13g2", abstract_cell_lef_paths=(lef,)
    )
    assert full["device_count"] == pruned["device_count"] == 2
    assert "L|R" in _net_names(full)
    assert _normalized(pruned) == _normalized(full)
    assert traced[1]["metal0"] < traced[0]["metal0"]
    request = json.dumps(
        {
            "layout": {
                "file": str(tmp_path / "top.gds"),
                "deck": "sg13g2",
                "abstract_cells": ["MAC"],
                "abstract_cell_lef": [lef],
            },
            "reference": {"netlist": str(reference), "deck": "sg13g2", "top": "top"},
        }
    )
    assert run_lvs(request)["status"] == "match"


def test_label_layer_alias_preserves_conductors_outside_the_walk(
    tmp_path,
    monkeypatch,
    traced,
):
    layout, top, macro = _design()
    # The override exempts poly.drawing from erasure. A connection between
    # two parent poly wires runs through otherwise unobserved internal li1.
    _draw(layout, macro, _MET1, (0, 6, 1, 7))
    _draw(layout, macro, _POLY, (0, 0, 2, 1))
    _draw(layout, macro, _POLY, (4, 0, 6, 1))
    _draw(layout, macro, _CONTACT, (1.5, 0.3, 1.9, 0.7))
    _draw(layout, macro, _CONTACT, (4.1, 0.3, 4.5, 0.7))
    _draw(layout, macro, _LI1, (1.4, 0.2, 4.6, 0.8))
    _isolated_boxes(layout, macro, _LI1)
    for x in (0, 40):
        _place(layout, top, macro, x)
        _draw(layout, top, _POLY, (x - 1, 0, x + 0.5, 1))
        _draw(layout, top, _POLY, (x + 5.5, 0, x + 7, 1))
        _label(layout, top, _POLY, f"A{x}", x * 1000 - 500, 500)
        _label(layout, top, _POLY, f"B{x}", x * 1000 + 6500, 500)
    lef = _write_lef(tmp_path / "mac.lef", {"Z": (0, 6, 1, 7)})
    full, pruned, _, _ = _extract_both(
        tmp_path,
        monkeypatch,
        layout,
        "sky130",
        abstract_cell_lef_paths=(lef,),
        label_layers={"poly": _POLY},
    )
    assert {"A0|B0", "A40|B40"} <= _net_names(full)
    assert _normalized(pruned) == _normalized(full)
    assert traced[1] == traced[0]


def test_text_only_label_layer_alias_can_still_prune(tmp_path, monkeypatch, traced):
    layout, top, macro = _design()
    _draw(layout, macro, _MET1, (0, 6, 1, 7))
    _label(layout, macro, _POLY, "Z", 500, 6500)
    _isolated_boxes(layout, macro, _LI1)
    for x in (0, 40):
        _place(layout, top, macro, x)
    lef = _write_lef(tmp_path / "mac.lef", {"Z": (0, 6, 1, 7)})
    full, pruned, _, _ = _extract_both(
        tmp_path,
        monkeypatch,
        layout,
        "sky130",
        abstract_cell_lef_paths=(lef,),
        label_layers={"poly": _POLY},
    )
    assert _normalized(pruned) == _normalized(full)
    assert traced[1]["metal0"] < traced[0]["metal0"]


def test_label_probe_on_cut_next_to_unrelated_metal(tmp_path, monkeypatch):
    layout, top, macro = _design()
    # The label is on the edge of an mcon, with another met1 shape only
    # one DBU away. The label's actual metal pad is on the other end of li1.
    _draw(layout, macro, _MCON, (-0.2, -0.1, 0, 0.1))
    _draw(layout, macro, _LI1, (-3, -0.2, 0, 0.2))
    _draw(layout, macro, _MCON, (-2.9, -0.1, -2.7, 0.1))
    _draw(layout, macro, _MET1, (-3, -0.2, -2.6, 0.2))
    _draw(layout, macro, _MET1, (0.001, -0.2, 0.5, 0.2))
    _label(layout, macro, _MET1_LABEL, "P", 0, 0)
    _isolated_boxes(layout, macro, _LI1)
    _place(layout, top, macro)
    _label(layout, top, _MET1_LABEL, "ADJ", 250, 0)
    _, _, full, pruned = _extract_both(tmp_path, monkeypatch, layout, "sky130")
    full_card = next(
        line for line in full.read_text().splitlines() if line.startswith("XMAC_")
    )
    pruned_card = next(
        line for line in pruned.read_text().splitlines() if line.startswith("XMAC_")
    )
    assert "ADJ" not in full_card
    assert _normalized(pruned_card) == _normalized(full_card)


@pytest.mark.parametrize("resistor", [False, True], ids=["adjacent", "removed"])
def test_metal_beside_an_ambiguous_probe_keeps_the_full_routing(
    tmp_path, monkeypatch, traced, resistor
):
    """An `mcon` and a `via` meet pin `P` with no met1 between them. A met1 pad
    starting one DBU away touches the probe's search box but not the point
    itself. Metal under a resistor marker covers the point only until device
    recognition. Neither resolves which cut answers the probe."""
    layout, top, macro = _design()
    _draw(layout, macro, _MCON, (-0.3, -0.1, 0, 0.1))
    _draw(layout, macro, _VIA, (-0.3, -0.1, 0, 0.1))
    left = -0.4 if resistor else 0.001
    _draw(layout, macro, _MET1, (left, -0.5, 0.3, 0.5))
    _label(layout, macro, _MET1_LABEL, "P", 0, 0)
    _draw(layout, macro, _LI1, (-0.24, -0.06, -0.14, 3.0))
    _draw(layout, macro, _MET2, (-0.24, -3.0, -0.14, 0.06))
    _isolated_boxes(layout, macro, _LI1)
    for offset in (0, 40):
        _place(layout, top, macro, float(offset))
        if resistor:
            _draw(layout, top, (68, 13), (offset - 0.6, -0.3, offset + 0.6, 0.3))
        _label(layout, top, _LI1_LABEL, f"LOW{offset}", offset * 1000 - 190, 1950)
        _label(layout, top, _MET2_LABEL, f"HIGH{offset}", offset * 1000 - 190, -1950)
    lef = tmp_path / "mac.lef"
    _write_lef(lef, ports={"P": (-0.001, -0.001, 0.001, 0.001)})
    full, pruned, full_path, pruned_path = _extract_both(
        tmp_path,
        monkeypatch,
        layout,
        "sky130",
        abstract_cell_lef_paths=(str(lef),),
    )
    assert _normalized(pruned) == _normalized(full)
    assert {"LOW0", "HIGH0", "LOW40", "HIGH40"} <= _net_names(full)
    assert traced[0] == traced[1]
    assert _normalized(pruned_path.read_text()) == _normalized(full_path.read_text())


def test_scaled_neighbour_probes_keep_their_shared_anonymous_net(
    tmp_path, monkeypatch, traced
):
    layout, top, macro = _design()
    _draw(layout, macro, _MET1, (0, 6, 1, 7))
    _draw(layout, macro, _MET1, (-1, -1, 7, 4))
    _isolated_boxes(layout, macro, _LI1)
    for x in (0, 40):
        _place(layout, top, macro, x)
    tiny = layout.create_cell("TINY")
    _label(layout, tiny, _MET1_LABEL, "P", 0, 0)
    _label(layout, tiny, _MET1_LABEL, "Q", 5000, 2000)
    top.insert(
        kdb.CellInstArray(tiny.cell_index(), kdb.ICplxTrans(0.1, 0, False, 0, 0))
    )
    lef = _write_lef(tmp_path / "mac.lef", {"Z": (0, 6, 1, 7)})
    _, _, full, pruned = _extract_both(
        tmp_path,
        monkeypatch,
        layout,
        "sky130",
        patterns=("MAC", "TINY"),
        abstract_cell_lef_paths=(lef,),
    )
    for path in (full, pruned):
        row = next(
            line for line in path.read_text().splitlines() if line.startswith("XTINY_")
        )
        _, p, q, _ = row.split()
        assert p == q
        assert "$" in p
    assert traced[1]["metal0"] < traced[0]["metal0"]


def test_restored_poly_terminals_join_through_declared_sub_metal_cuts(
    tmp_path, monkeypatch, traced
):
    layout, top, macro = _design()
    poly, label, metal = (30, 0), (30, 10), (34, 0)
    _draw(layout, macro, metal, (0, 6, 1, 7))
    _isolated_boxes(layout, macro, metal)
    _draw(layout, macro, poly, (0, 0, 3, 1))
    _draw(layout, macro, poly, (5, 0, 8, 1))
    _label(layout, macro, label, "P", 500, 500)
    _label(layout, macro, label, "Q", 7500, 500)
    _draw(layout, macro, (950, 0), (2, 0.2, 6, 0.8))
    for a in (2.2, 5.2):
        _draw(layout, macro, (951, 0), (a, 0.3, a + 0.3, 0.6))
    for x in (0, 40):
        _place(layout, top, macro, x)
        _draw(layout, top, poly, (x - 1, 0, x + 1, 1))
        _draw(layout, top, poly, (x + 7, 0, x + 9, 1))
        _label(layout, top, label, f"L{x}", x * 1000 - 500, 500)
        _label(layout, top, label, f"R{x}", x * 1000 + 8500, 500)

    level = {
        "name": "gate_contact",
        "layer": "950/0",
        "cuts": [
            {"name": "down", "layer": "951/0", "joins": "poly"},
            {"name": "up", "layer": "952/0", "joins": 0},
        ],
    }
    coeff = write_file(tmp_path, curated_document("gf180mcu", sub_metals=[level]))
    lef = _write_lef(tmp_path / "mac.lef", {"Z": (0, 6, 1, 7)})
    full, pruned, _, _ = _extract_both(
        tmp_path,
        monkeypatch,
        layout,
        "gf180mcu",
        abstract_cell_lef_paths=(lef,),
        parasitics_file=str(coeff),
    )
    assert {"L0|R0", "L40|R40"} <= _net_names(full)
    assert _normalized(pruned) == _normalized(full)
    assert traced[1]["metal0"] < traced[0]["metal0"]
