"""``device.deck_missing``: a pre-extracted ``layout.netlist`` read without a
``layout.deck`` whose ``X`` cards a curated deck would recover is diagnosed
instead of collapsing silently into abstract circuits (issue #9923, ask (c)).

Fixtures: ``tests/lvs_resistor_offset_support.py``. Kept apart from
``tests/test_lvs.py`` by the per-file size ratchet
(``scripts/check_file_size_baseline.py``).
"""

from __future__ import annotations

import gzip
import json
import shutil
from pathlib import Path
from urllib.parse import quote

import jsonschema
import pytest

import lvs_resistor_offset_support as fx
import lvs_tmp_repo
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs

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


@pytest.mark.parametrize("model", ["res_high_po", '"res_high_po"', "'res_high_po'"])
def test_deck_missing_diagnostic_ignores_a_defined_subcircuit(tmp_path, model):
    """An ``X`` card whose model the netlist itself defines is a real
    subcircuit instance, not a lost device."""
    layout = (
        ".SUBCKT TOP A B vsubs\n"
        "X1 A B vsubs res_high_po r=1\n"
        ".ENDS TOP\n"
        f".SUBCKT {model} a b w PARAMS: r=1\n"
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


@pytest.mark.parametrize(
    ("resistor", "suggested_deck"),
    # The `inductor` card is every curated deck's since #10072, so the deck
    # that recovers both cards is the resistor's own: `rsil` is both IHP
    # decks' (the lower name is the example) and `res_high_po` sky130's.
    [("rsil", "sg13cmos5l"), ("res_high_po", "sky130")],
)
def test_deck_missing_recommendation_accounts_for_all_cards(
    tmp_path, resistor, suggested_deck
):
    layout = (
        ".SUBCKT TOP A B vsubs\n"
        f"X$1 A B vsubs {resistor} r=10\n"
        "X$2 A B vsubs inductor\n"
        ".ENDS TOP\n"
    )
    report = fx.run_fixture(tmp_path, "mixed", layout, layout, {}, **_DECKLESS)
    (entry,) = fx.entries(report, _CATEGORY)
    assert entry["details"]["cards"] == ["X$1", "X$2"]
    assert entry["details"]["decks"] == ["gf180mcu", "sg13cmos5l", "sg13g2", "sky130"]
    assert f'"deck": "{suggested_deck}"' in entry["description"]
    recovered = fx.run_fixture(
        tmp_path, "mixed_recovered", layout, layout, {}, layout_deck=suggested_deck
    )
    assert recovered["counts"]["devices"]["layout"] == 2


def test_deck_missing_recommendation_names_disjoint_deck_subsets(tmp_path):
    """No deck recovers both cards: `res_high_po` is sky130's alone and
    `cap_cmomi` the two IHP decks', so no deck is suggested."""
    layout = (
        ".SUBCKT TOP A B vsubs\n"
        "X$1 A B vsubs res_high_po r=10\n"
        "XD2 A B cap_cmomi W=4U L=10U\n"
        ".ENDS TOP\n"
    )
    report = fx.run_fixture(tmp_path, "disjoint", layout, layout, {}, **_DECKLESS)
    (entry,) = fx.entries(report, _CATEGORY)
    assert entry["details"]["decks"] == ["sg13cmos5l", "sg13g2", "sky130"]
    assert "No single curated deck recovers all" in entry["description"]
    assert "different subsets" in entry["description"]
    assert '"deck":' not in entry["description"]


@pytest.mark.parametrize("params", ["PARAMS: r=10", "r = 10", "params: R = 10"])
def test_deck_missing_recognizes_spice_parameter_syntax(tmp_path, params):
    layout = f".SUBCKT TOP A B vsubs\nX1 A B vsubs res_high_po {params}\n.ENDS\n"
    ref = fx.reference_card(10.0, 1)
    report = fx.run_fixture(tmp_path, "parameters", layout, ref, {}, **_DECKLESS)
    (entry,) = fx.entries(report, _CATEGORY)
    assert entry["details"]["cards"] == ["X1"]
    recovered = fx.run_fixture(tmp_path, "parameters_recovered", layout, ref, {})
    assert recovered["status"] == "match"
    assert recovered["counts"]["devices"]["layout"] == 1


@pytest.mark.parametrize("node", ['"A;1"', '"A=1"', "'A;1'", "'A=1'", "A;1"])
@pytest.mark.parametrize(
    ("other_nodes", "model", "params", "deck"),
    [
        ("B BULK", "res_high_po", "r = 10", "sky130"),
        ("B BULK", "inductor", "", "sg13g2"),
        ("B", "cap_cmomi", "W=4U L=10U", "sg13g2"),
    ],
)
def test_deck_missing_preserves_node_punctuation(
    tmp_path, node, other_nodes, model, params, deck
):
    spice = (
        f".SUBCKT TOP {node} {other_nodes}\n"
        f'X"Dev 1" {node} {other_nodes} {model} {params} ; trailing comment\n'
        ".ENDS TOP\n"
    )
    bare = fx.run_fixture(tmp_path, "bare", spice, spice, {}, **_DECKLESS)
    assert bare["status"] == "match"
    assert bare["counts"]["devices"]["matched"] == 0
    (warning,) = fx.entries(bare, _CATEGORY)
    assert warning["details"]["cards"] == ['X"Dev 1"']
    assert warning["details"]["classes"] == [model]
    assert deck in warning["details"]["decks"]

    recovered = fx.run_fixture(
        tmp_path, "recovered", spice, spice, {}, layout_deck=deck, reference_deck=deck
    )
    assert recovered["status"] == "match"
    assert recovered["counts"]["devices"]["matched"] == 1
    assert not fx.entries(recovered, _CATEGORY)


def test_deck_missing_reads_a_gzip_compressed_root_netlist(tmp_path):
    (tmp_path / "layout.spice.gz").write_bytes(gzip.compress(_TWO_CARDS.encode()))
    (tmp_path / "reference.spice").write_text(_TWO_CARDS)
    request = {
        "layout": {"netlist": "layout.spice.gz"},
        "reference": {"netlist": "reference.spice"},
    }
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request))

    report = run_lvs(str(request_path))
    (entry,) = fx.entries(report, _CATEGORY)
    assert entry["details"]["cards"] == ["X$1", "X$2"]
    assert report["counts"]["devices"]["layout"] == 0

    request["layout"]["deck"] = "sky130"
    request_path.write_text(json.dumps(request))
    recovered = run_lvs(str(request_path))
    assert recovered["counts"]["devices"]["layout"] == 2


def test_deck_missing_warning_survives_copy_to_a_new_checkout(tmp_path):
    original = tmp_path / "original"
    original.mkdir()
    (original / ".git").mkdir()
    (original / "layout.spice").write_text(_TWO_CARDS)
    (original / "reference.spice").write_text(fx.reference_card(fx.CHAINED_OHM, 2))
    request = {
        "layout": {"netlist": "layout.spice"},
        "reference": {"netlist": "reference.spice"},
    }
    request_path = original / "request.json"
    request_path.write_text(json.dumps(request))
    report = run_lvs(str(request_path))
    assert len(fx.entries(report, _CATEGORY)) == 1
    (original / "report.json").write_text(json.dumps(report))

    relocated = tmp_path / "relocated"
    shutil.copytree(original, relocated)
    result = rerun_lvs_report(str(relocated / "report.json"))
    assert result["status"] == "match", result["drift"]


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


@pytest.mark.parametrize(
    "card",
    [
        "X1 A B vsubs inductor",
        "X1 A B vsubs inductor L=2n",
        "X1 A B vsubs inductor PARAMS: L=2n",
    ],
)
def test_deck_missing_reports_an_inductor_card_whatever_its_parameters(tmp_path, card):
    """The reader recovers an inductor from its three nets alone and ignores
    any parameters, so a parameterized card must be reported too."""
    layout = f".SUBCKT TOP A B vsubs\n{card}\n.ENDS TOP\n"
    report = fx.run_fixture(tmp_path, "inductor", layout, layout, {}, **_DECKLESS)
    assert report["status"] == "match"
    assert report["counts"]["devices"]["layout"] == 0
    (entry,) = fx.entries(report, _CATEGORY)
    assert entry["details"]["cards"] == ["X1"]
    assert entry["details"]["classes"] == ["inductor"]
    recovered = fx.run_fixture(
        tmp_path, "inductor_deck", layout, layout, {}, layout_deck="sg13g2"
    )
    assert recovered["counts"]["devices"]["layout"] == 1


@pytest.mark.parametrize(
    "spelling",
    [
        "{rel}",
        "file://{pct}",
        "file:{pct}",
        "file://localhost{pct}",
        "~/{rel}",
    ],
)
def test_deck_missing_follows_every_include_spelling_the_reader_opens(
    tmp_path, monkeypatch, spelling
):
    """One fixture, each spelling of the same include: the plain relative
    path, local ``file:`` URIs and a home-relative path. The directory name
    holds a space, which a ``file:`` URI must percent-encode (a raw space is
    a read error)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    device = tmp_path / "with space" / "dev.spice"
    device.parent.mkdir()
    device.write_text("X1 A B vsubs res_high_po r=10\n")
    target = spelling.format(rel="with space/dev.spice", pct=quote(device.as_posix()))
    layout = f".SUBCKT TOP A B vsubs\n.include '{target}'\n.ENDS TOP\n"
    ref = fx.reference_card(10.0, 1)
    report = fx.run_fixture(tmp_path, "include", layout, ref, {}, **_DECKLESS)
    (entry,) = fx.entries(report, _CATEGORY)
    assert entry["details"]["cards"] == ["X1"]
    recovered = fx.run_fixture(tmp_path, "include_deck", layout, ref, {})
    assert recovered["counts"]["devices"]["layout"] == 1


def test_deck_missing_follows_a_file_uri_library_reference(tmp_path):
    cards = tmp_path / "cards.lib"
    cards.write_text(".lib tt\nX1 A B vsubs res_high_po r=10\n.endl\n")
    layout = f".SUBCKT TOP A B vsubs\n.lib 'file://{cards.as_posix()}' tt\n.ENDS TOP\n"
    ref = fx.reference_card(10.0, 1)
    report = fx.run_fixture(tmp_path, "library", layout, ref, {}, **_DECKLESS)
    assert fx.entries(report, _CATEGORY)[0]["details"]["cards"] == ["X1"]
    recovered = fx.run_fixture(tmp_path, "library_deck", layout, ref, {})
    assert recovered["counts"]["devices"]["layout"] == 1


@pytest.mark.parametrize(
    ("tail", "recoverable"),
    [
        ("", True),
        (" ; note", True),
        (" ;note", True),
        (" $ note", False),
        (" $note", False),
        (" $", False),
    ],
)
def test_deck_missing_reads_inline_comments_the_way_the_reader_does(
    tmp_path, tail, recoverable
):
    """KLayout ends a card at ``;`` but reads a ``$`` as part of it, so the
    warning appears exactly when giving the deck recovers the device."""
    layout = f".SUBCKT TOP A B vsubs\nX1 A B vsubs res_high_po r=10{tail}\n.ENDS TOP\n"
    ref = fx.reference_card(10.0, 1)
    report = fx.run_fixture(tmp_path, "comment", layout, ref, {}, **_DECKLESS)
    assert bool(fx.entries(report, _CATEGORY)) is recoverable
    recovered = fx.run_fixture(tmp_path, "comment_deck", layout, ref, {})
    assert (recovered["counts"]["devices"]["layout"] == 1) is recoverable
