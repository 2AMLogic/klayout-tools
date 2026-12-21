"""``device.deck_missing``: the inputs the diagnostic must read the way the
SPICE reader does -- inline ``data:`` includes, parameter values the deck's
reader cannot use, and an instance name the reader rejects (issue #9923,
ask (c)). Companion to ``tests/test_lvs_deck_missing.py``, which sits at the
per-file size ceiling.

Each case is checked against what the reader does with the same bytes: an
inline include must read like the file it stands for, and the advice to add
``layout.deck`` is made only when the deck read does not raise.
"""

from __future__ import annotations

import base64
import json
import re

import pytest

import lvs_resistor_offset_support as fx
import lvs_tmp_repo
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError
from klayout_tools.lvs_deck_x_cards import _card_order
from klayout_tools.netlist_normalize_scan import iter_scoped_x_cards
from test_lvs import _write, _write_request

tmp_path = lvs_tmp_repo.tmp_path

_CATEGORY = "device.deck_missing"
_DECKLESS = {"layout_deck": None, "reference_deck": None}
_FAMILIES = [
    pytest.param("res_high_po", "A B BULK", "r=10", "sky130", id="resistor"),
    pytest.param("inductor", "A B BULK", "", "sg13g2", id="inductor"),
    pytest.param("inductor3", "A B TAP BULK", "", "sg13g2", id="inductor3"),
    pytest.param("cap_cmomi", "A B", "W=4U L=10U", "sg13g2", id="capacitor"),
]


def _data_uri(text: str) -> str:
    """``data:<base64>`` for ``text``; newline-padded until the payload needs no
    ``=`` (an unquoted include cannot carry one)."""
    raw = text.encode()
    raw += b"\n" * (-len(raw) % 3)
    return "data:" + base64.b64encode(raw).decode()


def _outcome(report: dict) -> tuple:
    """What a caller sees of a run, without paths."""
    return (
        report["status"],
        report["counts"],
        report["category_counts"],
        [entry["details"] for entry in fx.entries(report, _CATEGORY)],
    )


def _run(tmp_path, name, layout, deck=None):
    return fx.run_fixture(
        tmp_path, name, layout, layout, {}, layout_deck=deck, reference_deck=deck
    )


@pytest.mark.parametrize(("model", "nets", "params", "deck"), _FAMILIES)
@pytest.mark.parametrize("quote", ["'", '"'])
def test_inline_data_include_reads_like_the_file_it_stands_for(
    tmp_path, model, nets, params, deck, quote
):
    """An active ``data:`` include is scanned for X cards: the deckless run
    reports the card, and every outcome equals the same text in a file."""
    cards = f"X1 {nets} {model} {params}\n"
    (tmp_path / "cards.inc").write_text(cards)
    template = f".SUBCKT TOP {nets}\n{{include}}\n.ENDS TOP\n"
    via_file = template.format(include=f".include '{tmp_path / 'cards.inc'}'")
    via_data = template.format(include=f".include {quote}{_data_uri(cards)}{quote}")
    for label, deck_name in (("bare", None), ("deck", deck)):
        expected = _run(tmp_path, f"file_{label}", via_file, deck_name)
        actual = _run(tmp_path, f"data_{label}", via_data, deck_name)
        assert _outcome(actual) == _outcome(expected)
    bare = _run(tmp_path, "data_check", via_data)
    assert bare["status"] == "match"
    assert bare["counts"]["devices"]["layout"] == 0
    (entry,) = fx.entries(bare, _CATEGORY)
    assert entry["details"]["cards"] == ["X1"]
    assert entry["details"]["classes"] == [model]
    recovered = _run(tmp_path, "data_deck", via_data, deck)
    assert recovered["counts"]["devices"]["layout"] == 1
    assert not fx.entries(recovered, _CATEGORY)


def test_scan_follows_an_unquoted_inline_data_include(tmp_path):
    """The reader opens a bare ``.include data:<base64>`` too. Scan level
    only: ``klt lvs``'s own include-quoting rewrite turns such a line into a
    file path before the read, a separate behavior this work leaves as it was."""
    uri = _data_uri("X1 A B BULK res_high_po r=10\n")
    assert re.fullmatch(r"data:[A-Za-z0-9]+", uri), "an unquoted payload is bare"
    text = f".SUBCKT TOP A B BULK\n.include {uri}\n.ENDS TOP\n"
    path = str(tmp_path / "layout.spice")
    assert list(iter_scoped_x_cards(text, path)) == [
        ("TOP", "X1", "A B BULK res_high_po r=10")
    ]


def test_inline_data_library_reads_only_the_selected_section(tmp_path):
    library = (
        ".lib tt\nX1 A B BULK res_high_po r=10\n.endl\n"
        ".lib ff\nX2 A B BULK res_high_po r=20\n.endl\n"
    )
    layout = f".SUBCKT TOP A B BULK\n.lib '{_data_uri(library)}' tt\n.ENDS TOP\n"
    (tmp_path / "corners.lib").write_text(library)
    as_file = layout.replace(_data_uri(library), str(tmp_path / "corners.lib"))
    report = _run(tmp_path, "library", layout)
    (entry,) = fx.entries(report, _CATEGORY)
    assert entry["details"]["cards"] == ["X1"]
    assert _outcome(report) == _outcome(_run(tmp_path, "library_file", as_file))
    assert (
        _run(tmp_path, "library_deck", layout, "sky130")["counts"]["devices"]["layout"]
        == 1
    )


def test_a_subcircuit_defined_in_an_inline_include_is_not_a_lost_device(tmp_path):
    """The reverse direction: the include *defines* the model, so the card is
    a real instance and the deck would not recover it."""
    definition = ".SUBCKT res_high_po a b w PARAMS: r=1\nR1 a b 1\n.ENDS res_high_po\n"
    (tmp_path / "def.inc").write_text(definition)
    template = (
        "{include}\n.SUBCKT TOP A B BULK\nX1 A B BULK res_high_po r=10\n.ENDS TOP\n"
    )
    via_file = template.format(include=f".include '{tmp_path / 'def.inc'}'")
    via_data = template.format(include=f".include '{_data_uri(definition)}'")
    for label, deck in (("bare", None), ("deck", "sky130")):
        report = _run(tmp_path, f"def_{label}", via_data, deck)
        assert not fx.entries(report, _CATEGORY)
        assert _outcome(report) == _outcome(
            _run(tmp_path, f"def_file_{label}", via_file, deck)
        )


def test_inline_data_include_inside_inline_data_is_followed(tmp_path):
    inner = _data_uri("X1 A B BULK res_high_po r=10\n")
    outer = f".include '{inner}'\n"
    layout = f".SUBCKT TOP A B BULK\n.include '{_data_uri(outer)}'\n.ENDS TOP\n"
    (entry,) = fx.entries(_run(tmp_path, "nested", layout), _CATEGORY)
    assert entry["details"]["cards"] == ["X1"]


def test_relative_include_inside_inline_data_resolves_against_the_cwd(
    tmp_path, monkeypatch
):
    """The reader joins it to the working directory, not to the netlist's."""
    workdir = tmp_path / "work"
    workdir.mkdir()
    (workdir / "inner.inc").write_text("X1 A B BULK res_high_po r=10\n")
    monkeypatch.chdir(workdir)
    payload = ".include 'inner.inc'\n"
    layout = f".SUBCKT TOP A B BULK\n.include '{_data_uri(payload)}'\n.ENDS TOP\n"
    (entry,) = fx.entries(_run(tmp_path, "relative", layout), _CATEGORY)
    assert entry["details"]["cards"] == ["X1"]
    assert (
        _run(tmp_path, "relative_deck", layout, "sky130")["counts"]["devices"]["layout"]
        == 1
    )


def test_an_unreadable_inline_payload_is_the_readers_error_not_a_crash(tmp_path):
    layout = ".SUBCKT TOP A B BULK\n.include 'data:@@@@'\n.ENDS TOP\n"
    with pytest.raises(LvsError, match="could not parse layout netlist"):
        _run(tmp_path, "garbage", layout)


@pytest.mark.parametrize(
    ("model", "nets", "params", "deck", "deck_fails"),
    [
        ("res_high_po", "A B BULK", "r={value}", "sky130", True),
        ("res_high_po", "A B BULK", "r=value", "sky130", True),
        ("res_high_po", "A B BULK", "r='value*2'", "sky130", True),
        ("res_high_po", "A B BULK", "r=10 W={value}", "sky130", True),
        ("res_high_po", "A B BULK", "r=10 L={value}", "sky130", True),
        ("res_high_po", "A B BULK", "r=10 B={value}", "sky130", False),
        ("res_high_po", "A B BULK", "r=10 FOO={value}", "sky130", False),
        ("cap_cmomi", "A B", "W={value} L=10U", "sg13g2", True),
        ("cap_cmomi", "A B", "W=4U L=10U MMIN={value}", "sg13g2", True),
        ("cap_cmomi", "A B", "W=4U L=10U FEED=same", "sg13g2", False),
        ("cap_cmomi", "A B", "W=4U L=10U FEED={value}", "sg13g2", False),
        ("inductor", "A B BULK", "L={value}", "sg13g2", False),
    ],
)
def test_deck_advice_holds_only_where_the_deck_can_read_the_card(
    tmp_path, model, nets, params, deck, deck_fails
):
    """The card degrades without a deck either way, so it is always reported;
    the advice to add the deck is qualified exactly when the deck read raises."""
    layout = f".param value=10\n.SUBCKT TOP {nets}\nX1 {nets} {model} {params}\n.ENDS\n"
    bare = _run(tmp_path, "bare", layout)
    assert bare["counts"]["devices"]["layout"] == 0
    (entry,) = fx.entries(bare, _CATEGORY)
    assert entry["details"]["cards"] == ["X1"]
    assert ("cannot evaluate a parameter value" in entry["description"]) is deck_fails
    # The advice names the first of the decks declaring the class.
    assert deck in entry["details"]["decks"]
    assert 'Add `layout.deck` (e.g. "deck": ' in entry["description"]
    if deck_fails:
        assert "on X1:" in entry["description"]
        with pytest.raises(LvsError, match="could not parse layout netlist"):
            _run(tmp_path, "with_deck", layout, deck)
    else:
        assert (
            _run(tmp_path, "with_deck", layout, deck)["counts"]["devices"]["layout"]
            == 1
        )


def test_deck_advice_names_only_the_cards_the_deck_cannot_read(tmp_path):
    layout = (
        ".param value=10\n.SUBCKT TOP A B BULK\n"
        "X1 A B BULK res_high_po r=10\n"
        "X2 A B BULK res_high_po r={value}\n"
        ".ENDS TOP\n"
    )
    (entry,) = fx.entries(_run(tmp_path, "mixed", layout), _CATEGORY)
    assert entry["details"]["cards"] == ["X1", "X2"]
    assert "on X2:" in entry["description"]
    assert "X1:" not in entry["description"]


def test_card_order_sorts_digits_numerically_and_never_raises():
    names = ["X$12", "X²", "Xb", "X$2", "X٣"]  # superscript two, Arabic-Indic 3
    assert sorted(names, key=_card_order) == ["X$2", "X٣", "X$12", "Xb", "X²"]


def test_an_instance_name_the_reader_rejects_keeps_its_structured_error(
    tmp_path, capsys
):
    """``X²`` passes ``str.isdigit`` but not ``int``; the diagnostic must not
    pre-empt the reader's parse error with a traceback."""
    layout = ".SUBCKT TOP A B BULK\nX² A B BULK res_high_po r=10\n.ENDS TOP\n"
    request = {
        "layout": {"netlist": _write(tmp_path / "lay.spice", layout)},
        "reference": {"netlist": _write(tmp_path / "ref.spice", layout)},
    }
    request_path = _write_request(tmp_path / "request.json", request)
    assert main(["lvs", request_path, "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["command"] == "lvs"
    assert "could not parse layout netlist" in error["message"]
    assert "line 2" in error["message"]
