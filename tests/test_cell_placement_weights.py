"""Tests for ``klayout_tools._layout.cell_placement_weights``.

The helper is the one placement-multiplicity calculator shared by ``klt
precheck``'s ``layer_whitelist`` shape counts (issue #452) and ``klt stats``'s
instance-weighted area/density numerator (issue #1105) -- consolidated in
issue #8718 from two parallel implementations that had drifted apart. These
tests pin every branch of the shared walk directly: weights multiply along an
instantiation chain, add across diamond paths, and ``scope_cell_indices`` (a
``--top`` cell's hierarchy, issue #554) cuts both the cells visited and the
instance edges followed. Fixtures are built programmatically with
``klayout.db`` -- no external corpus.
"""

from __future__ import annotations

import klayout.db as kdb

from klayout_tools._layout import cell_placement_weights, cells_in_hierarchy

_IDENTITY = kdb.Trans()


def _by_name(layout: kdb.Layout) -> dict[str, kdb.Cell]:
    return {cell.name: cell for cell in layout.each_cell()}


def _indices(layout: kdb.Layout, *names: str) -> set[int]:
    return {_by_name(layout)[name].cell_index() for name in names}


def _named(layout: kdb.Layout, weights: dict[int, int]) -> dict[str, int]:
    """Weights keyed by cell name, so assertions do not depend on cell order."""
    names = {cell.cell_index(): cell.name for cell in layout.each_cell()}
    return {names[index]: weight for index, weight in weights.items()}


def _diamond_layout() -> kdb.Layout:
    """``TOP`` places ``MID`` x2 (1-D array) and ``SHARED`` x4 (2-D array);
    ``MID`` places ``LEAF`` x3 and ``SHARED`` once; ``TOP`` also places
    ``OTHER`` once. ``ORPHAN`` is never instantiated (a second top cell).

    Expected whole-layout weights: ``TOP`` 1, ``MID`` 2, ``LEAF`` 2*3 = 6,
    ``SHARED`` 2*1 + 1*4 = 6 (two diamond paths, additive), ``OTHER`` 1,
    ``ORPHAN`` 1.
    """
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    mid = layout.create_cell("MID")
    leaf = layout.create_cell("LEAF")
    shared = layout.create_cell("SHARED")
    other = layout.create_cell("OTHER")
    layout.create_cell("ORPHAN")
    mid.insert(
        kdb.CellInstArray(
            leaf.cell_index(), _IDENTITY, kdb.Vector(100, 0), kdb.Vector(0, 0), 3, 1
        )
    )
    mid.insert(kdb.CellInstArray(shared.cell_index(), _IDENTITY))
    top.insert(
        kdb.CellInstArray(
            mid.cell_index(), _IDENTITY, kdb.Vector(0, 200), kdb.Vector(0, 0), 2, 1
        )
    )
    top.insert(
        kdb.CellInstArray(
            shared.cell_index(), _IDENTITY, kdb.Vector(50, 0), kdb.Vector(0, 50), 2, 2
        )
    )
    top.insert(kdb.CellInstArray(other.cell_index(), _IDENTITY))
    return layout


def test_empty_layout_has_no_weights():
    assert cell_placement_weights(kdb.Layout()) == {}


def test_lone_cell_weighs_one():
    layout = kdb.Layout()
    layout.create_cell("TOP")

    assert _named(layout, cell_placement_weights(layout)) == {"TOP": 1}


def test_weights_multiply_along_a_chain_and_add_across_diamond_paths():
    layout = _diamond_layout()

    assert _named(layout, cell_placement_weights(layout)) == {
        "TOP": 1,
        "MID": 2,
        "LEAF": 6,
        "SHARED": 6,
        "OTHER": 1,
        "ORPHAN": 1,
    }


def test_nested_two_dimensional_arrays_multiply():
    """``A`` places ``B`` as a 3x4 array and ``B`` places ``C`` as a 2x5
    array: ``C`` is placed 12 * 10 = 120 times overall."""
    layout = kdb.Layout()
    a = layout.create_cell("A")
    b = layout.create_cell("B")
    c = layout.create_cell("C")
    b.insert(
        kdb.CellInstArray(
            c.cell_index(), _IDENTITY, kdb.Vector(10, 0), kdb.Vector(0, 10), 2, 5
        )
    )
    a.insert(
        kdb.CellInstArray(
            b.cell_index(), _IDENTITY, kdb.Vector(100, 0), kdb.Vector(0, 100), 3, 4
        )
    )

    assert _named(layout, cell_placement_weights(layout)) == {"A": 1, "B": 12, "C": 120}


def test_scope_re_roots_a_mid_hierarchy_cell():
    """``--top MID``: ``MID`` becomes the scope's root (1), ``LEAF`` keeps
    its x3 array, and ``SHARED`` keeps only ``MID``'s single placement --
    ``TOP``'s direct x4 array is out of scope (issue #554)."""
    layout = _diamond_layout()
    mid = _by_name(layout)["MID"]

    weights = cell_placement_weights(layout, _indices(layout, "MID", "LEAF", "SHARED"))

    assert _named(layout, weights) == {"MID": 1, "LEAF": 3, "SHARED": 1}
    # The real callers' scope -- cells_in_hierarchy(top) -- yields the same.
    hierarchy_indices = {cell.cell_index() for cell in cells_in_hierarchy(layout, mid)}
    assert cell_placement_weights(layout, hierarchy_indices) == weights


def test_scope_leaf_cell_is_its_own_root():
    layout = _diamond_layout()

    for name in ("LEAF", "SHARED", "OTHER", "ORPHAN"):
        (index,) = _indices(layout, name)
        assert cell_placement_weights(layout, {index}) == {index: 1}


def test_partial_scope_follows_only_in_scope_instance_edges():
    """With ``MID`` excluded, ``LEAF`` is unreachable from ``TOP`` (its only
    parent is out of scope) and starts at 1 as a scope root, while
    ``SHARED`` keeps only ``TOP``'s direct x4 array -- so both out-of-scope
    cells and out-of-scope instance edges are skipped, and no out-of-scope
    cell leaks a key into the result."""
    layout = _diamond_layout()

    top_leaf = cell_placement_weights(layout, _indices(layout, "TOP", "LEAF"))
    assert _named(layout, top_leaf) == {"TOP": 1, "LEAF": 1}

    top_shared = cell_placement_weights(layout, _indices(layout, "TOP", "SHARED"))
    assert _named(layout, top_shared) == {"TOP": 1, "SHARED": 4}
