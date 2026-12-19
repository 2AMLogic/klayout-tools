"""Issue #9438, the reading side: the ``klayout-runset`` engine's text-layer
and label readers, and the zero-layout-pin disclosure built from them.

A PDK runset names nets from *its* own text layers (``labels(l, d)`` in the
deck), while the curated decks read port labels from another purpose of the
same conductor (IHP: the runsets read ``Metal1.text`` 8/25, the
``sg13cmos5l`` deck reads ``Metal1.pin`` 8/2). A stream drawn to the curated
convention extracts with no named net and no pin, and IHP's strict-port mode
then fails an otherwise-correct compare with one ``port.name_mismatch`` per
port. The report used to say only ``counts.pins.layout == 0``; it now names
the cause in the existing ``warnings`` channel, and touches nothing else.

This module unit-tests the readers and the wording (synthetic decks, layer
maps and streams under ``tmp_path``); the engine-level tests that share its
helpers live in ``tests/test_lvs_runset_pin_disclosure.py``, the PDK-gated
reproduction on the pinned IHP runset in
``tests/test_lvs_runset_pin_disclosure_pdk.py``.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.lvs_runset_findings import top_pin_coverage
from klayout_tools.lvs_runset_label_layers import (
    layout_pin_disclosure,
    layout_text_layers,
    runset_label_layers,
)

PORTS = ("D", "G", "S", "B")

#: The IHP shape: the runset's text layer is 8/25, the pin shapes 8/2, and
#: the other text layers arrive through a KLayout ``# %include``.
DECK = (
    "# runset\n"
    "metal1_pin = get_polygons(8, 2)\n"
    "# metal1_text = labels(8, 2)  # a commented-out earlier choice\n"
    "metal1_text = labels(8, 25)\n"
    "# %include rule_decks/layers.lvs\n"
)
DECK_INCLUDED = "metal2_text = labels(10 , 25)\nli = input_labels(67, 5)\n"

#: KLayout's XML layer map (the format all three pinned PDKs ship), with the
#: ``@1`` frame suffix on one source.
LYP_XML = (
    '<?xml version="1.0" encoding="utf-8"?>\n<layer-properties>\n'
    " <properties>\n  <source>8/25</source>\n  <name>Metal1.text</name>\n"
    " </properties>\n"
    " <properties>\n  <source>8/2@1</source>\n  <name>Metal1.pin</name>\n"
    " </properties>\n"
    " <properties>\n  <source>10/25</source>\n  <name>Metal2.text</name>\n"
    " </properties>\n"
    "</layer-properties>\n"
)
LYP_JSON = (
    '{"layers": [{"source": "8/25", "name": "Metal1.text"}, '
    '{"name": "Metal1.pin", "source": "8/2@1"}, {"source": "nolayer", "name": "x"}]}'
)


def _write_ihp_tree(tmp_path: Path) -> Path:
    """A deck laid out like an open_pdks install: ``tech/lvs/<pdk>.lvs``
    over ``tech/lvs/rule_decks/``, with ``tech/<pdk>.lyp`` beside it."""
    deck_dir = tmp_path / "tech" / "lvs"
    (deck_dir / "rule_decks").mkdir(parents=True)
    deck = deck_dir / "sg13g2.lvs"
    deck.write_text(DECK)
    (deck_dir / "rule_decks" / "layers.lvs").write_text(DECK_INCLUDED)
    (tmp_path / "tech" / "sg13g2.lyp").write_text(LYP_XML)
    return deck


def _gds(path: Path, texts: dict[tuple[int, int], list[str]], *, child=None) -> Path:
    ly = kdb.Layout()
    ly.dbu = 0.001
    top = ly.create_cell("TOP")
    for (layer, datatype), strings in texts.items():
        shapes = top.shapes(ly.layer(layer, datatype))
        for i, string in enumerate(strings):
            shapes.insert(kdb.Text(string, i * 1000, 0))
    if child:
        kid = ly.create_cell("KID")
        kid.shapes(ly.layer(*child[0])).insert(kdb.Text(child[1], 500, 500))
        top.insert(kdb.CellInstArray(kid.cell_index(), kdb.Trans()))
    ly.write(str(path))
    return path


# --- the deck's text layers -------------------------------------------------


def test_runset_label_layers_follow_includes_and_skip_comments(tmp_path):
    deck = _write_ihp_tree(tmp_path)
    assert runset_label_layers(str(deck)) == [
        {"layer": 8, "datatype": 25, "deck_name": "metal1_text"},
        {"layer": 10, "datatype": 25, "deck_name": "metal2_text"},
        {"layer": 67, "datatype": 5, "deck_name": "li"},
    ]


def test_runset_label_layers_without_declarations(tmp_path):
    deck = tmp_path / "pdk.lvs"
    deck.write_text("comp = active & poly\npins = get_polygons(8, 2)\n")
    assert runset_label_layers(str(deck)) == []


def test_runset_label_layers_dedup_and_survive_a_missing_deck(tmp_path):
    deck = tmp_path / "pdk.lvs"
    deck.write_text("a = labels(8, 25)\nb = labels(8, 25)\nc = labels(8, 2)\n")
    assert [(r["layer"], r["datatype"]) for r in runset_label_layers(str(deck))] == [
        (8, 25),
        (8, 2),
    ]
    assert runset_label_layers(str(tmp_path / "absent.lvs")) == []


# --- the layout's text ------------------------------------------------------


def test_layout_text_layers_count_under_the_top_only(tmp_path):
    gds = _gds(
        tmp_path / "l.gds",
        {(8, 2): ["VDD", "VSS", "VDD"], (63, 0): ["note"]},
        child=((8, 2), "inner"),
    )
    assert layout_text_layers(str(gds), "TOP") == [
        {"layer": 8, "datatype": 2, "count": 4, "names": ["VDD", "VSS", "inner"]},
        {"layer": 63, "datatype": 0, "count": 1, "names": ["note"]},
    ]
    # An unknown top falls back to every top cell; the texts are the same.
    assert layout_text_layers(str(gds), "NOPE") == layout_text_layers(str(gds), "TOP")


def test_layout_text_layers_sample_is_sorted_and_capped(tmp_path):
    names = [f"P{i:02d}" for i in range(12)]
    gds = _gds(tmp_path / "l.gds", {(8, 2): names})
    (row,) = layout_text_layers(str(gds), "TOP")
    assert row["count"] == 12
    assert len(row["names"]) == 8
    assert row["names"] == sorted(set(names))[:8]


def test_layout_text_layers_unreadable_layout(tmp_path):
    bad = tmp_path / "l.gds"
    bad.write_text("not a stream")
    assert layout_text_layers(str(bad), "TOP") is None
    assert layout_text_layers(str(tmp_path / "absent.gds"), None) is None


# --- the disclosure ---------------------------------------------------------


PINLESS = {"layout": 0, "reference": 4}


def _disclosure(
    tmp_path,
    *,
    coverage=PINLESS,
    deck=DECK,
    texts=None,
    top="TOP",
):
    deck_path = tmp_path / "pdk.lvs"
    if isinstance(deck, str):
        deck_path.write_text(deck)
    else:
        deck_path = deck
    gds = _gds(tmp_path / "l.gds", texts or {})
    return layout_pin_disclosure(
        coverage,
        deck_file=str(deck_path),
        layout_path=str(gds),
        top=top,
    )


def test_disclosure_names_the_runset_text_layer_and_the_unread_labels(tmp_path):
    text = _disclosure(tmp_path, texts={(8, 2): ["VDD", "VSS", "Y", "A"]})
    assert text is not None
    assert text.startswith(
        "the runset extracted 0 pins on layout top 'TOP' while the reference top "
        "declares 4"
    )
    assert "its own text layers (8/25 metal1_text)" in text
    assert "4 label(s) on 8/2 ('A', 'VDD', 'VSS', 'Y')" in text
    assert "does not read" in text and "were not read" in text
    assert "port.name_mismatch" in text and "pin.unmatched" in text
    assert "issue #9438" in text


def test_disclosure_resolves_layer_map_names(tmp_path):
    text = _disclosure(
        tmp_path, texts={(8, 2): ["VDD"]}, deck=_write_ihp_tree(tmp_path)
    )
    assert text is not None
    assert "8/25 Metal1.text" in text
    assert "1 label(s) on 8/2 Metal1.pin ('VDD')" in text
    assert "for layer 8 it reads 8/25 Metal1.text" in text
    assert "67/5 li" in text  # no layer-map entry: the deck's own name


def test_disclosure_on_a_layout_with_no_text(tmp_path):
    text = _disclosure(tmp_path, texts={})
    assert text is not None
    assert "the layout carries no text label" in text
    assert "8/25" in text
    assert "were not read" not in text


def test_disclosure_when_labels_sit_on_the_runset_layers(tmp_path):
    text = _disclosure(tmp_path, texts={(8, 25): ["A"]})
    assert text is not None
    assert "sit on the runset's own text layers (8/25 metal1_text: 'A')" in text
    assert "The text layer is not the cause" in text
    assert "were not read" not in text


def test_disclosure_when_the_layout_cannot_be_scanned(tmp_path):
    deck = tmp_path / "pdk.lvs"
    deck.write_text(DECK)
    bad = tmp_path / "bad.gds"
    bad.write_text("nope")
    text = layout_pin_disclosure(
        {"layout": 0, "reference": 2},
        deck_file=str(deck),
        layout_path=str(bad),
        top="TOP",
    )
    assert text is not None
    assert "could not be scanned" in text
    assert "declares 2" in text


def test_disclosure_when_the_deck_declares_no_text_layer(tmp_path):
    text = _disclosure(tmp_path, deck="# runset\n", texts={(8, 2): ["VDD"]})
    assert text is not None
    assert "declares no labels(...) text layer" in text
    assert "1 label(s) on 8/2" in text


def test_disclosure_lists_a_long_deck_compactly(tmp_path):
    deck = "# runset\n" + "\n".join(f"l{i} = labels({i}, 25)" for i in range(1, 15))
    text = _disclosure(tmp_path, deck=deck, texts={(8, 2): ["VDD"]})
    assert text is not None
    assert "14 text layers" in text
    assert "+4 more" in text
    assert "13/25" not in text


@pytest.mark.parametrize(
    "coverage",
    [
        {"layout": 4, "reference": 4},
        {"layout": 1, "reference": 4},
        {"layout": 0, "reference": 0},
        {"layout": 0, "reference": -1},
    ],
)
def test_no_disclosure_unless_the_layout_top_is_pinless(tmp_path, coverage):
    assert _disclosure(tmp_path, coverage=coverage, texts={(8, 2): ["VDD"]}) is None


def test_no_disclosure_without_a_compared_top_pair(tmp_path):
    assert _disclosure(tmp_path, coverage=None, texts={(8, 2): ["VDD"]}) is None


def test_disclosure_without_a_top_name(tmp_path):
    text = _disclosure(tmp_path, texts={(8, 2): ["VDD"]}, top=None)
    assert text is not None
    assert text.startswith(
        "the runset extracted 0 pins while the reference top declares 4"
    )


@pytest.mark.parametrize("lyp", [LYP_XML, LYP_JSON])
def test_layer_map_names_in_both_formats(tmp_path, lyp):
    deck = _write_ihp_tree(tmp_path)
    (tmp_path / "tech" / "sg13g2.lyp").write_text(lyp)
    text = _disclosure(tmp_path, texts={(8, 2): ["VDD"]}, deck=deck)
    assert text is not None
    assert "8/25 Metal1.text" in text and "8/2 Metal1.pin" in text


def test_layer_map_names_fall_back_to_a_sibling_map(tmp_path):
    deck_dir = tmp_path / "tech" / "lvs"
    deck_dir.mkdir(parents=True)
    deck = deck_dir / "sg13g2.lvs"
    deck.write_text(DECK)
    (tmp_path / "tech" / "tech").mkdir()
    (tmp_path / "tech" / "tech" / "sg13g2.lyp").write_text(LYP_XML)
    text = _disclosure(tmp_path, texts={(8, 2): ["VDD"]}, deck=deck)
    assert text is not None
    assert "8/2 Metal1.pin" in text


# --- the compared top pair --------------------------------------------------


class _Circuit:
    def __init__(self, name, pins):
        self.name = name
        self._pins = pins

    def pin_count(self):
        return self._pins


class _Pair:
    def __init__(self, first, second):
        self._first, self._second = first, second

    def first(self):
        return self._first

    def second(self):
        return self._second


class _Xref:
    def __init__(self, pairs):
        self._pairs = pairs

    def each_circuit_pair(self):
        return list(self._pairs)


def test_top_pin_coverage_reads_the_top_pair_not_the_children():
    xref = _Xref(
        [
            _Pair(_Circuit("CHILD", 2), _Circuit("CHILD", 2)),
            _Pair(_Circuit("TOP", 0), _Circuit("TOP", 4)),
            _Pair(_Circuit("ONLY_LAYOUT", 1), None),
        ]
    )
    assert top_pin_coverage(xref, "TOP") == {"layout": 0, "reference": 4}
    assert top_pin_coverage(xref, "OTHER") is None
    assert top_pin_coverage(xref, None) is None
