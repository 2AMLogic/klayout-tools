"""Observable routing at coordinate limits, narrow probes and MiM vias (#12398)."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from test_abstract_interior_prune import (
    _LI1,
    _LI1_LABEL,
    _MCON,
    _MET1,
    _MET1_LABEL,
    _MET2,
    _MET2_LABEL,
    _VIA,
    _place,
    _write_lef,
)
from test_abstract_interior_prune import traced as traced
from test_abstract_interior_prune_findings import _design, _extract_both, _label
from test_abstract_interior_prune_tapers import _box, _cards, _header, _lvs, _triangle

_MAX = 2**31 - 1


def _filled_design(left=0):
    """Reach the production threshold with a 50 by 20 array of isolated li1."""
    layout, top, macro = _design()
    for i in range(1000):
        x = left + 500 * (i % 50)
        y = 10000 + 500 * (i // 50)
        _box(macro, _LI1, x, y, x + 300, y + 300)
    return layout, top, macro


@pytest.mark.parametrize("local", [False, True], ids=["placed", "local"])
def test_search_padding_cannot_hide_a_short(tmp_path, monkeypatch, traced, local):
    # The rightmost drawing fits by one DBU, but the search adds two.
    offset = _MAX - 30001
    origin = offset if local else 0
    layout, top, macro = _filled_design(origin + 5200)
    _box(macro, _MET1, origin, 0, origin + 1000, 1000)
    _box(macro, _MET1, origin + 2000, 2000, origin + 7000, 3000)
    x = 0 if local else offset
    for y in (0, 40000):
        top.insert(kdb.CellInstArray(macro.cell_index(), kdb.Trans(x - origin, y)))
        for name, dx, dy in [("L", 2100, 2500), ("R", 6900, 2500), ("X", 500, 500)]:
            a, b = x + dx, y + dy
            _box(top, _MET1, a - 500, b - 300, a + 500, b + 300)
            _label(layout, top, _MET1_LABEL, f"{name}{y // 1000}", a, b)
    lef = _write_lef(
        tmp_path / "mac.lef", {"P": (origin / 1000, 0, origin / 1000 + 1, 1)}
    )
    _, _, full, result = _extract_both(
        tmp_path, monkeypatch, layout, "sky130", abstract_cell_lef_paths=(lef,)
    )
    assert {"L0|R0", "L40|R40"} <= set(_header(full).split())
    separate = tmp_path / "separate.spice"
    separate.write_text(
        full.read_text().replace("L0|R0", "L0 R0").replace("L40|R40", "L40 R40")
    )
    verdict = _lvs(tmp_path, separate, lef)
    assert [m["category"] for m in verdict["mismatches"]].count("pin.short") == 2
    assert set(_header(result).split()) == set(_header(full).split())
    assert traced[1] == traced[0]


def test_label_at_coordinate_limit_before_size_check(tmp_path, monkeypatch):
    """A single placement without a LEF only goes through the label pass."""
    layout, top, macro = _design()
    _box(macro, _MET1, _MAX - 2000, 2000, _MAX, 3000)
    _label(layout, macro, _MET1_LABEL, "P", _MAX, 2500)
    top.insert(kdb.CellInstArray(macro.cell_index(), kdb.Trans(2000 - _MAX, 0)))
    _label(layout, top, _MET1_LABEL, "A", 1500, 2500)
    _, _, full, result = _extract_both(tmp_path, monkeypatch, layout, "sky130")
    assert _cards(result) == _cards(full) == ["XMAC_0 A MAC"]


@pytest.mark.parametrize("rotate", [False, True], ids=["max-x", "min-y"])
def test_placed_lef_probe_at_coordinate_limit(tmp_path, monkeypatch, traced, rotate):
    """A LEF point can land beyond the bounds of all the drawn geometry."""
    layout, top, macro = _filled_design()
    for offset in (0, 40000):
        if rotate:
            trans = kdb.Trans(3, False, offset, -(2**31) + 30000)
        else:
            trans = kdb.Trans(_MAX - 30000, offset)
        top.insert(kdb.CellInstArray(macro.cell_index(), trans))
    lef = _write_lef(tmp_path / "mac.lef", {"P": (29.9, 0, 30.1, 1)})
    _, _, full, result = _extract_both(
        tmp_path, monkeypatch, layout, "sky130", abstract_cell_lef_paths=(lef,)
    )
    assert _cards(result) == _cards(full)
    assert traced[1] == traced[0]


@pytest.mark.parametrize("shape", ["taper", "path", "pad"])
def test_only_solid_metal_resolves_competing_cuts(tmp_path, monkeypatch, traced, shape):
    layout, top, macro = _filled_design()
    _label(layout, macro, _MET1_LABEL, "P", 0, 0)
    for pair in (_MCON, _VIA):
        _box(macro, pair, -300, -100, 0, 100)
    _box(macro, _LI1, -240, -60, -140, 3000)
    _box(macro, _MET2, -240, -3000, -140, 60)
    if shape == "taper":
        _triangle(macro, _MET1, (0, 0), (10000, 100), (10000, -100))
        _box(macro, _MET1, 40, -2000, 10000, 2000)
    elif shape == "pad":
        _box(macro, _MET1, -300, -100, 300, 100)
    else:
        path = kdb.Path([kdb.Point(0, 0), kdb.Point(1000, 100)], 1)
        macro.shapes(layout.layer(*_MET1)).insert(path)
    for x in (0, 60000):
        _place(layout, top, macro, x / 1000)
        _label(layout, top, _LI1_LABEL, f"LOW{x // 1000}", x - 190, 1950)
        _label(layout, top, _MET2_LABEL, f"HIGH{x // 1000}", x - 190, -1950)
        if shape == "taper":
            # Subtracting even this distant resistor can snap away the tip.
            _box(top, (68, 13), x + 8000, -2500, x + 9000, 2500)
    lef = _write_lef(tmp_path / "mac.lef", {"P": (-0.001, -0.001, 0.001, 0.001)})
    _, _, full, result = _extract_both(
        tmp_path, monkeypatch, layout, "sky130", abstract_cell_lef_paths=(lef,)
    )
    assert _lvs(tmp_path, full, lef)["status"] == "match"
    assert _cards(result) == _cards(full)
    if shape == "pad":
        assert traced[1]["metal0"] < traced[0]["metal0"]
    else:
        assert traced[1] == traced[0]


def test_sub_metal_cut_bridges_parent_top_plates(tmp_path, monkeypatch, traced):
    layout, top, macro = _filled_design()
    spec = tmp_path / "custom.py"
    spec.write_text("""
from dataclasses import replace
from klayout_tools.decks.extraction_sub_metal import SubMetalCut, SubMetalLevel
from klayout_tools.decks.sky130 import EXTRACTION_DECK as D

cuts = (SubMetalCut("down", (951, 0), "poly"), SubMetalCut("up", (952, 0), 0))
cap = replace(D.capacitors[0], top_plate_via=(952, 0), top_plate_via_metal=D.metals[0])
EXTRACTION_DECK = replace(
    D, sub_metals=(SubMetalLevel("gate_contact", (950, 0), cuts),), capacitors=(cap,)
)
""")
    _box(macro, _MET1, 0, 0, 1000, 1000)
    _box(macro, (952, 0), 3750, 3750, 5250, 4250)
    for x in (0, 60000):
        _place(layout, top, macro, x / 1000)
        for name, dx, via in [("L", 1000, 2000), ("R", 5000, 7000)]:
            _box(top, (89, 44), x + dx, 2500, x + dx + 3000, 5500)
            _box(top, (70, 20), x + dx - 100, 2400, x + dx + 3100, 5600)
            _label(layout, top, (70, 5), f"B{name}{x}", x + dx + 750, 3500)
            _box(top, (952, 0), x + via - 100, 3500, x + via + 100, 4500)
            _box(top, _LI1, x + via - 200, 3300, x + via + 200, 4700)
            _label(layout, top, _LI1_LABEL, f"{name}{x}", x + via, 4000)
    lef = _write_lef(tmp_path / "mac.lef", {"P": (0, 0, 1, 1)})
    before, after, full, result = _extract_both(
        tmp_path,
        monkeypatch,
        layout,
        None,
        abstract_cell_lef_paths=(lef,),
        deck_file=str(spec),
    )
    assert before["device_count"] == after["device_count"] == 4
    assert _lvs(tmp_path, full, lef, spec)["status"] == "match"
    assert {"L0|R0", "L60000|R60000"} <= set(_header(result).split())
    assert traced[1]["metal0"] < traced[0]["metal0"]
