"""Independent inductor windings keep their devices and terminal assignments."""

from dataclasses import replace

import klayout.db as kdb
import pytest

from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract_inductors import cut_inductor_windings
from test_extract_sg13g2_inductor import (
    IND,
    IND_PIN,
    TOPMETAL2,
    UM,
    _add_winding,
    _extract,
)
from test_extract_sg13g2_inductor3 import _add_tapped

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.mark.parametrize(
    ("family", "draw", "terminals"),
    [("inductor", _add_winding, "ab"), ("inductor3", _add_tapped, "abc")],
)
def test_pin_overhanging_adjacent_marker_preserves_both_devices(
    tmp_path, family, draw, terminals
):
    def build(top):
        for index, offset in enumerate((0, 42 * UM), 1):
            draw(top, offset, tuple(f"{end}{index}" for end in terminals))
        # Extend the first LB pin into the next marker, short of its winding.
        top.shapes(top.layout().layer(*IND_PIN)).insert(
            kdb.Box(36 * UM, 0, 43 * UM, 2 * UM)
        )

    report = _extract(tmp_path, build)

    assert report["device_counts"] == {family: 2}
    assert {device["nets"]["a"]: device["nets"] for device in report["devices"]} == {
        f"a{index}": {**{end: f"{end}{index}" for end in terminals}, "sub": "vsubs"}
        for index in (1, 2)
    }


@pytest.mark.parametrize("offset", [40 * UM, 0], ids=["touching", "coincident"])
def test_markers_on_different_layers_are_both_recognised(offset):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    _add_winding(top, 0, ("a1", "b1"))
    if offset:
        _add_winding(top, offset, ("a2", "b2"))
    markers = top.shapes(layout.layer(*IND))
    markers.clear()
    markers.insert(kdb.Box(0, 0, 40 * UM, 40 * UM))
    other_layer, other_text = (28, 0), (64, 0)
    top.shapes(layout.layer(*other_layer)).insert(
        kdb.Box(offset, 0, offset + 40 * UM, 40 * UM)
    )
    top.shapes(layout.layer(*other_text)).insert(
        kdb.Text("inductor4", kdb.Trans(offset + 20 * UM, 20 * UM))
    )

    deck = get_extraction_deck("sg13g2")
    first = deck.inductors[0]
    second = replace(
        first,
        name="inductor4",
        marker=other_layer,
        device_text=other_text,
        device_text_glob="inductor4*",
    )
    deck = replace(deck, inductors=(first, second))
    metals = [kdb.Region() for _ in deck.metals]
    metals[deck.metals.index(TOPMETAL2)] = kdb.Region(
        top.shapes(layout.layer(*TOPMETAL2))
    )

    _, _, recognitions = cut_inductor_windings(
        layout, top, deck, metals, [kdb.Region() for _ in deck.vias]
    )

    assert [recognition.markers.count() for recognition in recognitions] == [1, 1]
    assert not any(recognition.warnings for recognition in recognitions)
