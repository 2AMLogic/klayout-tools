"""`--def-net-names` with `--abstract-cells` on a hardened block placed in a
parent (issue #11488): the block's own DEF net names, still drawn on its pin
metal, must never rename the parent's nets.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools import extract_abstract
from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract import run_extract
from test_extract import (
    _make_abstract_leaf_cell,
    _wire_abstract_instance_pins,
    _write_gds,
)


def _hardened_macro_in_parent_layout(
    *, parent_li1_stub: bool = False, stamp_parent: bool = True
) -> kdb.Layout:
    """A block hardened by this flow, placed in a parent -- both DEF-merged
    (issue #11488's composition, shrunk to one pin pair).

    ``MACRO`` is :func:`_make_abstract_leaf_cell` with the *block's* own DEF
    net names stamped on its li1 pads: ``q[0]`` on the drain pad (pin ``A``)
    and ``zero`` on the source pad (pin ``Y``), exactly what the block's own
    `klt place-and-route` DEF->GDS merge leaves on its pin metal. ``TOP`` is
    the parent: it instantiates ``MACRO`` and wires both pins, and with
    ``stamp_parent`` the *parent's* own names (``count[0]``, ``count[1]``)
    are stamped on its met1 pads. The two names differ on purpose: on the
    same electrical net, which one the extracted net ends up with is the
    whole question.

    ``parent_li1_stub`` adds an li1 route landing on the ``A`` pad carrying
    the parent's name, which is where the two names' *collection order*
    flips. Within one layer the scan visits ``TOP``'s own shapes before the
    child's, and li1 is scanned before met1 -- so with the stub ``count[0]``
    is collected before ``q[0]``, and without it ``q[0]`` comes first.
    """
    layout = kdb.Layout()
    macro = _make_abstract_leaf_cell(layout, "MACRO")
    for shape in macro.shapes(layout.layer(67, 20)).each():
        shape.set_property(1, "q[0]" if shape.bbox().left == 1600 else "zero")

    top = layout.create_cell("TOP")
    trans = kdb.Trans(kdb.Vector(0, 0))
    top.insert(kdb.CellInstArray(macro.cell_index(), trans))
    _wire_abstract_instance_pins(top, layout, trans, "count[0]", "count[1]")
    if stamp_parent:
        for shape in top.shapes(layout.layer(68, 20)).each():
            name = "count[0]" if shape.bbox().left == 1600 else "count[1]"
            shape.set_property(1, name)
    if parent_li1_stub:
        stub = top.shapes(layout.layer(67, 20)).insert(kdb.Box(2000, 200, 2600, 800))
        stub.set_property(1, "count[0]")
    return layout


@pytest.mark.parametrize(
    "parent_li1_stub", [True, False], ids=["parent_name_first", "child_name_first"]
)
def test_def_net_names_ignores_the_names_inside_an_abstracted_macro(
    tmp_path, parent_li1_stub
):
    """Issue #11488: with `--abstract-cells` black-boxing the hardened block,
    a DEF net-name property drawn *inside* it must never rename the parent
    net wired to that pin. The block's pin pad lands on the parent's
    `count[0]` routing, so before the fix the block's own `q[0]` was written
    onto that net and the parent's SPEF could no longer annotate `count[0]`.
    The parent keeps its own name whichever of the two was collected first:
    the order is a property of the layout, not of what the layout means."""
    layout = _hardened_macro_in_parent_layout(parent_li1_stub=parent_li1_stub)
    layout_path = _write_gds(layout, tmp_path / "hardened_macro.gds")
    report = run_extract(
        layout_path,
        "sky130",
        output=str(tmp_path / "hardened_macro.spice"),
        def_net_names=True,
        abstract_cell_patterns=("MACRO",),
    )

    names = {net["name"] for net in report["nets"]}
    assert {"count[0]", "count[1]"} <= names
    assert "q[0]" not in names
    assert "zero" not in names
    # The block really was abstracted (a pin-only subcircuit, no device), so
    # the names survived through the black-box path, not around it.
    (entry,) = report["abstracted_cells"]
    assert entry["cell"] == "MACRO"
    assert report["device_count"] == 0
    assert not [w for w in report["warnings"] if "--def-net-names" in w]

    # The parametrization is real: an unfiltered scan collects the two
    # competing names in the order this case claims, and on their shared net
    # the *later* one is what `_apply_def_net_name_overrides` leaves behind.
    deck = get_extraction_deck("sky130")
    top = layout.cell("TOP")
    unfiltered = extract_abstract._def_net_name_probes(layout, top, deck.metals)
    assert set(unfiltered) == {"count[0]", "count[1]", "q[0]", "zero"}
    order = list(unfiltered)
    assert (order.index("count[0]") < order.index("q[0]")) is parent_li1_stub

    # With the block abstracted, none of its own names are collected at all.
    macro_index = layout.cell("MACRO").cell_index()
    filtered = extract_abstract._def_net_name_probes(
        layout, top, deck.metals, [(macro_index, kdb.ICplxTrans())]
    )
    assert set(filtered) == {"count[0]", "count[1]"}


def test_def_net_names_exclusion_is_keyed_on_abstraction_not_on_depth(tmp_path):
    """The other side of issue #11488: a direct child's DEF names are
    skipped only because the child is abstracted. The same block, left
    plain -- a `gen-compose`-style composed block (#1689) -- still has its
    names collected and applied to the nets its pads land on; black-boxed,
    the parent's nets keep the parent's own (label-derived) names, since the
    block's `q[0]` is never what the parent's design calls that net."""
    layout = _hardened_macro_in_parent_layout(stamp_parent=False)
    layout_path = _write_gds(layout, tmp_path / "block.gds")

    plain = run_extract(
        layout_path,
        "sky130",
        output=str(tmp_path / "plain.spice"),
        def_net_names=True,
    )
    assert plain["abstracted_cells"] == []
    assert plain["device_count"] == 1
    assert {"q[0]", "zero"} <= {net["name"] for net in plain["nets"]}

    abstracted = run_extract(
        layout_path,
        "sky130",
        output=str(tmp_path / "abstracted.spice"),
        def_net_names=True,
        abstract_cell_patterns=("MACRO",),
    )
    names = {net["name"] for net in abstracted["nets"]}
    assert abstracted["device_count"] == 0
    assert {"count[0]", "count[1]"} <= names
    assert {"q[0]", "zero"}.isdisjoint(names)
