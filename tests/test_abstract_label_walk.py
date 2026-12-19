"""`_texts_excluding_abstract_cells` returns the same labels as the Python
instance walk it replaced (issue #8453).

The old walk recursed through every instance in Python and matched every
abstract pattern per instance, so its cost grew with the instance count. It
now matches once per cell and lets KLayout's recursive iterator skip the
matched subtrees. `_reference_walk` below is a verbatim copy of the old walk,
kept as the oracle, and the fixture covers the cases where the two could
differ: a nested rotation, a mirror, a magnification, a repeated array, a
cell placed both inside and outside an abstracted subtree, an abstract cell
inside another abstract cell, and a top cell whose own name matches a pattern.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.extract_abstract import (
    _matches_abstract_pattern,
    _texts_excluding_abstract_cells,
)

LABEL = (68, 5)
OTHER = (69, 5)


def _reference_walk(layout, top_cell, layer, patterns):
    texts = kdb.Texts()
    if layer is None:
        return texts
    layer_index = layout.find_layer(*layer)
    if layer_index is None:
        return texts

    def walk(cell, trans):
        for text in kdb.Texts(cell.shapes(layer_index)).each():
            texts.insert(text.transformed(trans))
        for inst in cell.each_inst():
            target = layout.cell(inst.cell_index)
            if _matches_abstract_pattern(target.name, patterns):
                continue
            for element in inst.cell_inst.each_cplx_trans():
                walk(target, trans * element)

    walk(top_cell, kdb.ICplxTrans())
    return texts


def _snapshot(texts):
    """Every text placement with its attributes, order-independent."""
    return sorted(
        (
            text.string,
            text.x,
            text.y,
            text.trans.rot,
            text.trans.is_mirror(),
            text.size,
            text.font,
            int(text.halign),
            int(text.valign),
        )
        for text in texts.each()
    )


def _label(cell, layer_index, name, x, y, size=0):
    text = kdb.Text(name, kdb.Trans(x, y))
    text.size = size
    cell.shapes(layer_index).insert(text)


def _make_layout(top_name="TOP"):
    layout = kdb.Layout()
    layout.dbu = 0.001
    label = layout.layer(*LABEL)
    other = layout.layer(*OTHER)

    shared = layout.create_cell("SHARED")
    _label(shared, label, "shared", 10, 20, size=40)
    shared.shapes(label).insert(kdb.Box(0, 0, 100, 100))

    leaf = layout.create_cell("LEAF")
    _label(leaf, label, "leaf", 5, 7)
    _label(leaf, other, "other_layer", 1, 1)
    leaf.insert(
        kdb.CellInstArray(shared.cell_index(), kdb.Trans(kdb.Trans.R90, 300, 0))
    )

    inner_macro = layout.create_cell("MACRO_INNER")
    _label(inner_macro, label, "inner_pin", 3, 3)

    macro = layout.create_cell("MACRO_A")
    _label(macro, label, "pin", 50, 50)
    macro.insert(kdb.CellInstArray(shared.cell_index(), kdb.Trans()))
    macro.insert(kdb.CellInstArray(inner_macro.cell_index(), kdb.Trans(9, 9)))

    mid = layout.create_cell("MID")
    _label(mid, label, "mid", 0, 0)
    mid.insert(kdb.CellInstArray(macro.cell_index(), kdb.Trans(1000, 0)))
    mid.insert(
        kdb.CellInstArray(leaf.cell_index(), kdb.ICplxTrans(2.0, 270.0, True, 400, 800))
    )
    # An abstract cell placed directly in a non-abstract one, below a mirror.
    mid.insert(
        kdb.CellInstArray(inner_macro.cell_index(), kdb.Trans(kdb.Trans.M45, 0, 0))
    )

    top = layout.create_cell(top_name)
    _label(top, label, "top", -5, -5)
    _label(top, other, "top_other", 7, 7)
    top.insert(
        kdb.CellInstArray(
            leaf.cell_index(),
            kdb.Trans(kdb.Trans.M90, 0, 0),
            kdb.Vector(2000, 0),
            kdb.Vector(0, 3000),
            3,
            2,
        )
    )
    top.insert(kdb.CellInstArray(mid.cell_index(), kdb.Trans(kdb.Trans.R180, 10000, 0)))
    top.insert(kdb.CellInstArray(shared.cell_index(), kdb.Trans(-500, -500)))
    top.insert(kdb.CellInstArray(macro.cell_index(), kdb.Trans(20000, 0)))
    return layout, top


@pytest.mark.parametrize(
    "patterns",
    [
        ("MACRO_*",),
        ("MACRO_A",),
        ("MACRO_INNER",),
        ("LEAF", "MACRO_A"),
        ("SHARED",),
        ("NOTHING_MATCHES",),
    ],
)
@pytest.mark.parametrize("layer", [LABEL, OTHER])
def test_matches_the_python_instance_walk(patterns, layer):
    layout, top = _make_layout()
    expected = _snapshot(_reference_walk(layout, top, layer, patterns))
    actual = _snapshot(_texts_excluding_abstract_cells(layout, top, layer, patterns))

    assert actual == expected
    assert expected, "the fixture must place labels on every tested layer"


def test_fixture_exercises_exclusion_and_shared_cells():
    """Guard the oracle comparison: abstraction does drop labels here, and the
    cell shared inside and outside the abstract subtree keeps its outside
    placements."""
    layout, top = _make_layout()
    everything = _snapshot(_reference_walk(layout, top, LABEL, ()))
    kept = _snapshot(_texts_excluding_abstract_cells(layout, top, LABEL, ("MACRO_*",)))

    names = [entry[0] for entry in kept]
    assert "pin" not in names and "inner_pin" not in names
    assert names.count("shared") == 3 * 2 + 1 + 1
    assert len(kept) < len(everything)
    assert any(entry[5] == 80 for entry in kept), "magnified placement kept"


def test_top_cell_matching_a_pattern_keeps_its_own_labels():
    layout, top = _make_layout(top_name="MACRO_TOP")
    patterns = ("MACRO_*",)
    actual = _snapshot(_texts_excluding_abstract_cells(layout, top, LABEL, patterns))

    assert actual == _snapshot(_reference_walk(layout, top, LABEL, patterns))
    assert "top" in [entry[0] for entry in actual]


@pytest.mark.parametrize("layer", [None, (200, 0)])
def test_absent_label_layer_is_empty(layer):
    layout, top = _make_layout()
    assert (
        _texts_excluding_abstract_cells(layout, top, layer, ("MACRO_*",)).count() == 0
    )
