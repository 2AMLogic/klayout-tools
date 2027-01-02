"""Cell-local pin tracing and parent contact geometry for abstract cells (#12497)."""

from __future__ import annotations

from unittest.mock import patch

import klayout.db as kdb
import pytest

from klayout_tools import extract_abstract
from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract import extract_netlist_from_layout
from klayout_tools.extract_abstract import (
    collect_abstract_instances,
    load_abstract_cell_lefs,
)
from klayout_tools.extract_abstract_contacts import (
    connected_layers,
    parent_contact_warnings,
)

M1, VIA1, M2, LABEL = (34, 0), (35, 0), (36, 0), (34, 10)
POLY, CONTACT = (30, 0), (33, 0)
# LEAF, cell-local: pin A's labelled pad reaches a second pad through poly;
# N carries a Via1 with no Metal2 above it; N2 is a bare pad. N, N2: no pin.
A_PAD, A_SECOND = (0, 0, 400, 400), (1900, 0, 2300, 400)
N_PAD, N_VIA, N2_PAD = (
    (0, 1000, 400, 1400),
    (100, 1100, 300, 1300),
    (1900, 1000, 2300, 1400),
)
PLACEMENTS = (  # sorted as extraction names them: LEAF_0, LEAF_1, LEAF_2
    kdb.Trans(kdb.Trans.M0, 0, -5000),
    kdb.Trans(0, 0),
    kdb.Trans(10000, 0),
)


def _rect(layout, cell, layer, *box):
    cell.shapes(layout.layer(*layer)).insert(kdb.Box(*box))


def _leaf_layout(parent=(), *, labelled=True) -> tuple[kdb.Layout, kdb.Cell]:
    """Three placements of ``LEAF`` -- one mirrored, one translated -- with a
    parent Metal1 stub abutting pin A's second pad in each, plus ``parent``:
    ``(layer, placement index, cell-local box)`` shapes drawn in the top."""
    layout = kdb.Layout()
    leaf, top = layout.create_cell("LEAF"), layout.create_cell("TOP")

    for layer, box in (
        (M1, A_PAD),
        (CONTACT, (140, 140, 260, 260)),
        (POLY, (100, 100, 2200, 300)),
        (CONTACT, (2040, 140, 2160, 260)),
        (M1, A_SECOND),
        (M1, N_PAD),
        (VIA1, N_VIA),
        (M1, N2_PAD),
    ):
        _rect(layout, leaf, layer, *box)
    if labelled:
        leaf.shapes(layout.layer(*LABEL)).insert(kdb.Text("A", kdb.Trans(200, 200)))
    stubs = [(M1, index, (2300, 100, 3000, 300)) for index in range(3)]
    for trans in PLACEMENTS:
        top.insert(kdb.CellInstArray(leaf.cell_index(), trans))
    for layer, index, box in (*stubs, *parent):
        top.shapes(layout.layer(*layer)).insert(PLACEMENTS[index] * kdb.Box(*box))
    return layout, top


def _warnings(layout, top, lef_paths=(), *, deck_name="gf180mcu") -> list[str]:
    deck = get_extraction_deck(deck_name)
    instances = collect_abstract_instances(layout, top, ("LEAF",))
    macros = load_abstract_cell_lefs(lef_paths)
    return parent_contact_warnings(layout, top, deck, instances, ("LEAF",), macros)


def test_pin_reached_through_local_wiring_is_legal_access():
    # Every placement's parent stub lands on A's second pad, which only the
    # cell's own poly ties to the labelled one. N and N2 are left untouched.
    assert _warnings(*_leaf_layout()) == []


def test_parent_reservation_cuts_poly_only_in_the_mirrored_placement():
    # The other two copies still reach A. Any reserved datatype cuts.
    layout, top = _leaf_layout([((999, 12), 0, (900, 0, 1100, 400))])
    (warning,) = _warnings(layout, top)
    assert "1 of 3 placement(s)" in warning and "LEAF_0 " in warning
    assert "parent 34/0 on internal 34/0 at (2.300, -5.200) um" in warning


def test_label_touching_a_reserved_edge_no_longer_marks_the_pad():
    # In the mirrored copy, stop just short of A's label, then touch it.
    # Metal, contact and poly still reach the second pad in both cases.
    def check(end):
        return _warnings(*_leaf_layout([((994, 0), 0, (0, 0, end, 400))]))

    assert check(199) == []
    (warning,) = check(200)
    assert "1 of 3 placement(s)" in warning and "LEAF_0 " in warning
    assert "at (2.300, -5.200) um" in warning


def test_reserved_parent_contact_does_not_reach_internal_metal():
    stub = (CONTACT, 1, N2_PAD)
    assert _warnings(*_leaf_layout([stub]))
    assert _warnings(*_leaf_layout([stub, ((990, 0), 1, N2_PAD)])) == []


def test_mirrored_placement_is_told_apart_from_clean_copies():
    # Parent Metal1 abutting N's left edge, in the mirrored placement only.
    (warning,) = _warnings(*_leaf_layout([(M1, 0, (-500, 1100, 0, 1300))]))
    assert "1 of 3 placement(s) of cell 'LEAF'" in warning
    assert "LEAF_0 (m0 at (0.000, -5.000) um)" in warning
    assert "parent 34/0 on internal 34/0 at (0.000, -6.200) um" in warning
    assert "LEAF_1" not in warning and "LEAF_2" not in warning


@pytest.mark.parametrize(
    ("end", "second"),
    [(2100, "(2.000, 1.200)"), (1900, "(1.900, 1.200)"), (1899, None)],
)
def test_edge_contact_alongside_overlap_abutment_or_one_dbu_gap(end, second):
    (warning,) = _warnings(*_leaf_layout([(M1, 1, (400, 1100, end, 1300))]))
    assert "parent 34/0 on internal 34/0 at (0.400, 1.200) um" in warning
    assert warning.count("parent 34/0 on") == (2 if second else 1)
    if second:
        assert f"parent 34/0 on internal 34/0 at {second} um" in warning


def test_corner_touch_alongside_overlap():
    (warning,) = _warnings(
        *_leaf_layout([(M1, 1, (400, 1400, 800, 1600)), (M1, 1, N2_PAD)])
    )
    assert "parent 34/0 on internal 34/0 at (0.400, 1.400) um" in warning
    assert "parent 34/0 on internal 34/0 at (2.100, 1.200) um" in warning
    assert warning.count("parent 34/0 on") == 2


def test_via_abutting_an_overlap_is_part_of_the_same_contact():
    # Overlap the pad while just touching the right edge of its via.
    (warning,) = _warnings(*_leaf_layout([(M1, 1, (300, 1100, 600, 1300))]))
    assert "parent 34/0 on internal 34/0, 35/0 at (0.350, 1.200) um" in warning
    assert warning.count("parent 34/0 on") == 1


def test_parent_metal_over_an_internal_via_and_a_plain_overpass():
    found = _warnings(
        *_leaf_layout(
            [
                (M2, 2, (0, 1000, 400, 1400)),  # lands on N's Via1
                (M2, 1, (1900, 1000, 2300, 1400)),  # over N2: no via, no contact
            ]
        )
    )
    (warning,) = found
    assert "LEAF_2 (r0 at (10.000, 0.000) um)" in warning
    assert "parent 36/0 on internal 35/0 at (10.200, 1.200) um" in warning
    assert "LEAF_1" not in warning


def test_long_lists_are_cut_with_a_count():
    everywhere = [(M1, index, (-500, 1100, 0, 1300)) for index in range(3)]
    everywhere += [(M1, 1, (x, 1400, x + 50, 1500)) for x in range(0, 400, 80)]
    (warning,) = _warnings(*_leaf_layout(everywhere))
    assert "3 of 3 placement(s)" in warning
    assert "+2 more contact(s)" in warning  # LEAF_1: six contacts, four listed


def test_lef_port_marks_pin_metal(tmp_path):
    def lef(*pins: tuple[str, tuple[float, ...]]) -> str:
        lines = ["VERSION 5.7 ;", "MACRO LEAF", "  ORIGIN 0.000 0.000 ;"]
        for name, box in pins:
            rect = " ".join(f"{value:.3f}" for value in box)
            lines += [f"  PIN {name}", "    PORT", "      LAYER Metal1 ;"]
            lines += [f"        RECT {rect} ;", "    END", f"  END {name}"]
        path = tmp_path / f"leaf{len(pins)}.lef"
        path.write_text("\n".join([*lines, "END LEAF", ""]))
        return str(path)

    on_n = [(M1, 1, (-500, 1100, 0, 1300))]
    a_only = lef(("A", (0.0, 0.0, 0.4, 0.4)))
    with_n = lef(("A", (0.0, 0.0, 0.4, 0.4)), ("N", (0.0, 1.0, 0.4, 1.4)))
    # Unlabelled cell, pins from the LEF: N is internal until the LEF declares it.
    (warning,) = _warnings(*_leaf_layout(on_n, labelled=False), (a_only,))
    assert "LEAF_1 (r0 at (0.000, 0.000) um)" in warning
    assert _warnings(*_leaf_layout(on_n, labelled=False), (with_n,)) == []


def test_connected_layers_follow_the_deck_stack():
    joined = connected_layers(get_extraction_deck("gf180mcu"))
    assert joined[M1] == [M1, CONTACT, VIA1]
    assert joined[VIA1] == [VIA1, M1, M2]
    assert joined[CONTACT] == [CONTACT, M1]


def test_no_parent_routing_means_no_work():
    layout, top = _leaf_layout()
    for index in list(layout.layer_indexes()):
        top.shapes(index).clear()
    assert _warnings(layout, top) == []


def test_contact_check_and_extraction_share_one_lef_read(tmp_path):
    layout, _ = _leaf_layout(labelled=False)
    gds = tmp_path / "pads.gds"
    layout.write(str(gds))
    lef = tmp_path / "cells.lef"
    lef.write_text(
        "MACRO LEAF\n  PIN A\n    PORT\n      LAYER Metal1 ;\n"
        "        RECT 0 0 0.4 0.4 ;\n    END\n  END A\nEND LEAF\n"
    )
    warnings = []
    with patch.object(
        extract_abstract,
        "parse_lef_macro_pin_ports",
        wraps=extract_abstract.parse_lef_macro_pin_ports,
    ) as read:
        extract_netlist_from_layout(
            str(gds),
            "gf180mcu",
            abstract_cell_patterns=("LEAF",),
            abstract_cell_lef_paths=(str(lef),),
            abstract_contacts_out=warnings,
        )
    read.assert_called_once_with(lef.read_text())
    assert warnings == []


def test_drawn_sky130_tap_connects_a_second_pad_to_a_metal_pin():
    layout = kdb.Layout()
    leaf, top = layout.create_cell("LEAF"), layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
    _rect(layout, leaf, (64, 20), 0, 0, 3000, 1000)  # nwell
    _rect(layout, leaf, (65, 44), 100, 100, 2900, 900)  # tap
    for x in (500, 2500):
        _rect(layout, leaf, (66, 44), x - 100, 400, x + 100, 600)
        _rect(layout, leaf, (67, 20), x - 200, 300, x + 200, 700)
    leaf.shapes(layout.layer(67, 5)).insert(kdb.Text("VPWR", kdb.Trans(500, 500)))
    _rect(layout, top, (67, 20), 2400, 400, 3500, 600)
    assert _warnings(layout, top, deck_name="sky130") == []
    leaf.shapes(layout.layer(65, 44)).clear()
    (warning,) = _warnings(layout, top, deck_name="sky130")
    assert "parent 67/20 on internal" in warning
