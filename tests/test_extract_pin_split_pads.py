"""Nets whose pin labels stay joined in ``klt pex --resistance-network`` (#10720).

A label whose metal is exactly as wide as it is tall attaches to the resistance
graph at a point, which the mesh around it does not resolve. Such a net keeps
its joined pin. So does a net with a capacitor plate the graph cannot place.
"""

from dataclasses import replace

import klayout.db as kdb
import pytest

from klayout_tools import extract as extract_module
from test_extract_pin_split import DECK, METAL1, _draw, _label, _Run
from test_extract_resistance_network_plates import _bottom_plate_bus


def _pad_and_wire(pad_height, *labels):
    """A 60 um wide bond pad, labelled in its centre, with a 2 x 100 um wire
    that leaves near the pad's lower edge, out of line with the label."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("tiny")
    _draw(top, METAL1, 0, 0, 60000, pad_height)
    _draw(top, METAL1, 60000, 2000, 160000, 4000)
    for label in (("PAD", 30000, pad_height // 2), ("AIN", 159000, 3000), *labels):
        _label(top, *label)
    return layout


def test_a_label_on_a_square_pad_stays_joined(tmp_path, monkeypatch):
    """Such a label attaches at a point: the split read 162 ohm here, where a
    separate finite-difference solution gives 4.70 ohm."""
    run = _Run(tmp_path, _pad_and_wire(60000))
    assert run.ports == ["AIN|PAD"]
    assert run.labels("AIN|PAD") == {
        "labels": ["AIN", "PAD"],
        "separate_pins": False,
        "reason": "equal_span_label",
        "pins": [],
    }
    # The netlist is the one written before labels could be separate pins.
    before = tmp_path / "before"
    before.mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(extract_module, "pin_label_scope", lambda *_, **__: None)
        assert run.deck == _Run(before, _pad_and_wire(60000)).deck

    # Ties do not split the rest of the net around the pad.
    tied = tmp_path / "tied"
    tied.mkdir()
    run = _Run(
        tied,
        _pad_and_wire(60000, ("MID", 100000, 3000)),
        declared_pins=frozenset({"AIN", "MID", "PAD"}),
        tie_declared_pins=True,
    )
    assert sorted(run.ports) == ["AIN", "MID", "PAD"]
    assert sorted(card[1:3] for card in run.ties()) == [["MID", "AIN"], ["PAD", "AIN"]]
    assert run.labels("AIN")["reason"] == "equal_span_label"


def test_a_label_on_a_nearly_square_pad_is_a_pin(tmp_path):
    run = _Run(tmp_path, _pad_and_wire(60100))
    assert run.ports == ["AIN", "PAD"]
    # 4.70 ohm by finite differences (0.25 um cells, a 0.5 um probe at PAD).
    # The mesh in the pad is coarse, so the network reads up to 30 % high.
    assert run.ohms("AIN", "PAD")["AIN", "PAD"] == pytest.approx(4.70, rel=0.3)


@pytest.mark.parametrize(
    "plate_in_stack, reason",
    [(False, "terminal_mismatch"), (True, "sheet_resistance_unknown")],
    ids=["outside-stack", "unknown-sheet"],
)
def test_unattached_capacitor_plate_keeps_the_joined_pin(
    tmp_path, monkeypatch, plate_in_stack, reason
):
    """A plate that does not attach (#10577) must not be placed on a landing by
    distance just because its net's labels could be separate pins."""
    deck = extract_module.get_parasitics_deck(DECK)
    # A table ending below Metal4 gives the bottom plate no graph port. A
    # ``None`` Metal4 entry leaves the whole graph unsupported (#11236).
    metals = deck.metals[:3] + ((None, *deck.metals[4:]) if plate_in_stack else ())
    deck = replace(deck, metals=metals)
    monkeypatch.setattr(extract_module, "get_parasitics_deck", lambda name: deck)
    layout = _bottom_plate_bus()
    _label(layout.top_cell(), "AIN", 1000, 1650)
    run = _Run(tmp_path, layout)

    assert run.ports == ["AIN|G", "vsubs"]
    assert run.net("AIN|G")["network"]["written"] == "legacy"
    report = run.labels("AIN|G")
    assert report["separate_pins"] is False
    assert report["reason"] == reason
