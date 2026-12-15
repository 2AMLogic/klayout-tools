"""``device.deck_missing``: a pre-extracted ``layout.netlist`` read without a
``layout.deck`` whose ``X`` cards a curated deck would recover is diagnosed
instead of collapsing silently into abstract circuits (issue #9923, ask (c)).

Fixtures: ``tests/lvs_resistor_offset_support.py``. Kept apart from
``tests/test_lvs.py`` by the per-file size ratchet
(``scripts/check_file_size_baseline.py``).
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

import lvs_resistor_offset_support as fx
import lvs_tmp_repo
from klayout_tools.lvs import LvsError

tmp_path = lvs_tmp_repo.tmp_path

_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"
    ).read_text()
)
_CATEGORY = "device.deck_missing"
#: Two default-extracted cards naming sky130's `res_high_po`.
_TWO_CARDS = fx.x_card_chain(2, deferred=False)
_DECKLESS = {"layout_deck": None, "reference_deck": None}


def test_deckless_layout_netlist_with_deck_x_cards_is_diagnosed(tmp_path):
    """AC (c): the bare ``{"netlist", "top"}`` shape still degrades (the
    cards are not recovered, `status` unchanged) but now says why, naming the
    missing ``layout.deck`` and the deck that would recover them."""
    report = fx.run_fixture(
        tmp_path,
        "bare",
        _TWO_CARDS,
        fx.reference_card(fx.CHAINED_OHM, 2),
        {"combine_devices": True},
        **_DECKLESS,
    )
    assert report["status"] == "mismatch"
    assert report["counts"]["devices"]["layout"] == 0
    assert fx.entries(report, "topology")
    (entry,) = fx.entries(report, _CATEGORY)
    assert entry["severity"] == "warning"
    assert entry["side"] == "layout"
    assert "`layout.deck`" in entry["description"]
    assert "2 resistor X card(s) naming res_high_po" in entry["description"]
    assert '"deck": "sky130"' in entry["description"]
    assert "options.apply_resistor_fixed_offset: false" in entry["description"]
    assert entry["details"] == {
        "cards": ["X$1", "X$2"],
        "occurrences": [
            {"card": "X$1", "circuit": "TOP"},
            {"card": "X$2", "circuit": "TOP"},
        ],
        "classes": ["res_high_po"],
        "decks": ["sky130"],
    }
    assert report["category_counts"][_CATEGORY] == 1
    assert report["category_error_counts"].get(_CATEGORY) is None
    jsonschema.validate(report, _SCHEMA, cls=jsonschema.Draft202012Validator)


def test_deck_missing_diagnostic_absent_when_a_deck_recovers_the_cards(tmp_path):
    report = fx.run_fixture(
        tmp_path,
        "recovered",
        _TWO_CARDS,
        fx.reference_card(fx.CHAINED_OHM, 2),
        {"combine_devices": True},
    )
    assert report["status"] == "mismatch"  # the chained value plus one head
    assert fx.entries(report, _CATEGORY) == []


def test_deck_missing_diagnostic_ignores_a_defined_subcircuit(tmp_path):
    """An ``X`` card whose model the netlist itself defines is a real
    subcircuit instance, not a lost device."""
    layout = (
        ".SUBCKT TOP A B vsubs\n"
        "X1 A B vsubs res_high_po r=1\n"
        ".ENDS TOP\n"
        ".SUBCKT res_high_po a b w\n"
        "R1 a b 1\n"
        ".ENDS res_high_po\n"
    )
    report = fx.run_fixture(tmp_path, "defined", layout, layout, {}, **_DECKLESS)
    assert report["status"] == "match"
    assert fx.entries(report, _CATEGORY) == []


def test_deck_missing_diagnostic_ignores_an_unknown_model(tmp_path):
    layout = ".SUBCKT TOP A B vsubs\nX1 A B vsubs no_such_class r=1\n.ENDS TOP\n"
    report = fx.run_fixture(tmp_path, "unknown", layout, layout, {}, **_DECKLESS)
    assert fx.entries(report, _CATEGORY) == []


def test_deck_missing_diagnostic_ignores_a_card_the_deck_could_not_recover(
    tmp_path,
):
    """The readers' own shape rules decide: a resistor card without ``r=``
    degrades to an abstract circuit even *with* the deck, so a deck is not
    the remedy and nothing is reported."""
    layout = ".SUBCKT TOP A B vsubs\nX1 A B vsubs res_high_po L=1U W=1U\n.ENDS TOP\n"
    report = fx.run_fixture(tmp_path, "norparam", layout, layout, {}, **_DECKLESS)
    assert fx.entries(report, _CATEGORY) == []


def test_deck_missing_diagnostic_names_every_deck_that_declares_the_class(tmp_path):
    """A class two curated decks share names both, since either deck
    recovers the card; a MoM capacitor gets no resistor advice."""
    report = fx.run_fixture(
        tmp_path,
        "shared",
        ".SUBCKT TOP A B\nXD1 A B cap_cmomi W=4U L=10U\n.ENDS TOP\n",
        ".SUBCKT TOP A B\nCD1 A B 1f\n.ENDS TOP\n",
        {},
        **_DECKLESS,
    )
    (entry,) = fx.entries(report, _CATEGORY)
    assert entry["details"] == {
        "cards": ["XD1"],
        "occurrences": [{"card": "XD1", "circuit": "TOP"}],
        "classes": ["cap_cmomi"],
        "decks": ["sg13cmos5l", "sg13g2"],
    }
    assert "1 capacitor X card(s) naming cap_cmomi" in entry["description"]
    assert "apply_resistor_fixed_offset" not in entry["description"]


def test_deck_missing_diagnostic_lists_cards_in_numeric_order(tmp_path):
    report = fx.run_fixture(
        tmp_path,
        "order",
        fx.x_card_chain(11, deferred=False),
        ".SUBCKT TOP A B vsubs\n.ENDS TOP\n",
        {},
        **_DECKLESS,
    )
    (entry,) = fx.entries(report, _CATEGORY)
    assert entry["details"]["cards"] == [f"X${i}" for i in range(1, 12)]


def test_reference_deck_guard_still_refuses_before_the_diagnostic(tmp_path):
    """#3078 is unchanged: when ``reference.deck`` names the deck and
    ``layout.deck`` is missing, the request is refused outright rather than
    compared with a warning attached."""
    with pytest.raises(LvsError, match=r"layout\.deck"):
        fx.run_fixture(
            tmp_path,
            "refdeck",
            _TWO_CARDS,
            fx.reference_card(fx.CHAINED_OHM, 2),
            {"combine_devices": True},
            layout_deck=None,
            reference_deck="sky130",
        )


def test_deck_missing_reports_cards_in_the_selected_library_and_its_include(tmp_path):
    (tmp_path / "cards.lib").write_text(
        ".lib tt\n.include 'body.spice'\n.endl\n"
        ".lib ff\n.SUBCKT IGNORED A B vsubs\n"
        "Xunused A B vsubs res_high_po r=1\n.ENDS\n.endl\n"
    )
    (tmp_path / "body.spice").write_text(_TWO_CARDS)
    layout = ".lib 'cards.lib' tt\n"
    ref = fx.reference_card(2 * (fx.BODY_OHM + fx.HEAD_OHM), 2)
    report = fx.run_fixture(tmp_path, "include", layout, ref, {}, **_DECKLESS)
    (entry,) = fx.entries(report, _CATEGORY)
    assert entry["details"]["cards"] == ["X$1", "X$2"]
    assert report["counts"]["devices"]["layout"] == 0
    recovered = fx.run_fixture(
        tmp_path,
        "recovered",
        layout,
        ref,
        {"combine_devices": True, "apply_resistor_fixed_offset": False},
    )
    assert recovered["status"] == "match"


def test_deck_missing_locates_repeated_names_in_each_enclosing_circuit(tmp_path):
    (tmp_path / "res.spice").write_text("X$1 A B vsubs res_high_po r=1\n")
    layout = (
        ".SUBCKT LEFT A B vsubs\n.include 'res.spice'\n.ENDS\n"
        ".SUBCKT RIGHT A B vsubs\n.include 'res.spice'\n.ENDS\n"
        ".SUBCKT TOP A B vsubs\nXl A B vsubs LEFT\nXr A B vsubs RIGHT\n.ENDS\n"
    )
    report = fx.run_fixture(tmp_path, "reused", layout, layout, {}, **_DECKLESS)
    (entry,) = fx.entries(report, _CATEGORY)
    assert "2 resistor X card(s)" in entry["description"]
    assert entry["details"]["occurrences"] == [
        {"card": "X$1", "circuit": "LEFT"},
        {"card": "X$1", "circuit": "RIGHT"},
    ]


def test_deckless_match_discloses_loss_of_device_comparison(tmp_path):
    report = fx.run_fixture(tmp_path, "match", _TWO_CARDS, _TWO_CARDS, {}, **_DECKLESS)
    assert report["status"] == "match"
    assert report["counts"]["devices"]["layout"] == 0
    (entry,) = fx.entries(report, _CATEGORY)
    assert "device parameters" in entry["description"]
    assert "mismatch" not in entry["description"]
