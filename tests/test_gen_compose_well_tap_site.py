"""Where a well tap may be drawn, and what a bad ``well_taps`` request says.

The site half of #8879: the deck-derived tie and its margins, the three
constraints that keep a tie from being drawn (outside the well, on device
diffusion, under a too-small landing pad), and the request validation.
Fixtures come from ``test_gen_compose_well_tap.py``.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.decks import get_extraction_deck
from klayout_tools.gen_compose import GenComposeError, compose
from klayout_tools.gen_compose_landing_pads import _make_landing_pad_side_um
from klayout_tools.gen_compose_well_tap_site import (
    enclosure_margin,
    stack_for,
    tap_floor,
)
from test_gen_compose import _make_install
from test_gen_compose_well_tap import (
    _FAMILIES,
    _TIE,
    _request,
    _run,
)
from test_gen_compose_well_tap import (
    _isolate as _isolate,
)


@pytest.mark.parametrize("family", sorted(_FAMILIES))
@pytest.mark.parametrize(
    ("port_x", "constraint"),
    [
        (3.0, "does not fit in the well under the pin"),
        (1.0, "device diffusion and gates"),
    ],
    ids=["well-too-small", "over-device-diffusion"],
)
def test_site_without_room_leaves_the_net_open_with_the_constraint(
    tmp_path, capsys, family, port_x, constraint
):
    request = _request(tmp_path, family, port_x=port_x)
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]

    report = _run(tmp_path, "tight.json", request, capsys, 3)
    assert report["unrouted_nets"] == ["N"]
    taps = report["well_taps"]
    assert taps["applied"] == {} and taps["suggested"] == {}
    (failed,) = taps["failed"]
    assert (failed["net"], failed["block"], failed["port"]) == ("N", "WELL", "B")
    assert constraint in failed["reason"]
    reason = report["nets"][0]["legs"][0]["reason"]
    assert "The well tap requested for 'WELL.B' was not drawn" in reason
    assert "The net stays open." in reason
    # Nothing was drawn for the net: no tie, no route.
    layout = kdb.Layout()
    layout.read(report["gds_path"])
    assert (
        layout.top_cell().shapes(layout.layer(*_FAMILIES[family]["metal"])).is_empty()
    )
    assert main(["gen-compose", str(tmp_path / "tight.json")]) == 3
    assert "not drawn: N -> WELL.B:" in capsys.readouterr().out


def test_well_too_small_constraint_names_the_rule_and_the_shortfall(tmp_path):
    request = _request(tmp_path, "gf180mcu", port_x=3.0)
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]
    (failed,) = compose(request)["well_taps"]["failed"]
    assert (
        "(21, 0) must enclose it by 0.12um (nwell.enclosing.comp.1)" in failed["reason"]
    )
    assert "the well falls 0.13um short" in failed["reason"]


@pytest.mark.parametrize(
    ("port_x", "extra", "constraint"),
    [
        (2.15, (), "would cover the block's own (31, 0) geometry"),
        (
            2.6,
            (("implant", 3.3, 0.6, 3.8, 1.4),),
            "would come within 0.4um of the block's own (32, 0) ('nplus.space.1')",
        ),
    ],
    ids=["over-the-opposite-implant", "implant-too-close"],
)
def test_site_needs_room_for_the_implant_too(tmp_path, port_x, extra, constraint):
    """gf180mcu's tie is Nplus-covered diffusion: the implant may cover no
    Pplus and keeps ``nplus.space.1`` from the block's own Nplus."""
    request = _request(tmp_path, "gf180mcu", port_x=port_x, extra=extra)
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]
    (failed,) = compose(request)["well_taps"]["failed"]
    assert constraint in failed["reason"]


def test_pin_outside_any_well_cannot_be_tied(tmp_path):
    request = _request(tmp_path, "sky130", port_x=5.0)
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]
    (failed,) = compose(request)["well_taps"]["failed"]
    assert failed["reason"] == "the pin does not lie on the block's well layer (64, 20)"


def test_stack_and_margins_are_read_off_the_decks(tmp_path):
    for family, f in _FAMILIES.items():
        _make_install(tmp_path / family, f["variant"])
    for family, f in _FAMILIES.items():
        deck = get_extraction_deck(family)
        stack = stack_for(deck, f["variant"])
        assert stack.well == deck.nwell and stack.contact == deck.contact
        assert stack.conductor == deck.metals[0]
        assert stack.tap == (deck.tap or deck.active)
        assert stack.implant == (None if deck.tap else deck.tap_nplus)
    # sky130A's dedicated tap needs no implant and has no curated well rule;
    # gf180mcu's and sg13g2's ties are scoped by their implants.
    sky130 = stack_for(get_extraction_deck("sky130"), "sky130A")
    assert sky130.implant is None and sky130.implant_margin_um == 0.0
    gf180 = stack_for(get_extraction_deck("gf180mcu"), "gf180mcuD")
    assert gf180.implant == (32, 0) and gf180.implant_margin_um == 0.16
    assert enclosure_margin("gf180mcuD", (21, 0), (22, 0)) == (
        0.12,
        "nwell.enclosing.comp.1",
    )
    assert enclosure_margin("sg13g2", (31, 0), (1, 0), (7, 0)) == (
        0.24,
        "nwell.enclosing.nactiv.1",
    )
    assert enclosure_margin("sky130A", (64, 20), (65, 44)) is None


def test_tap_floor_rejects_a_landing_pad_override_below_it(tmp_path):
    # sg13g2's activ-encloses-cont rule is a derived one the generic landing
    # floors skip, so only the well-tap floor stops a 0.17um tap around a
    # 0.16um contact -- a real activ.enclosing.cont.1 violation.
    request = _request(tmp_path, "sg13g2")
    variant = _FAMILIES["sg13g2"]["variant"]
    stack = stack_for(get_extraction_deck("sg13g2"), variant)
    floor, rule = tap_floor(variant, stack, _make_landing_pad_side_um(variant))
    assert (floor, rule) == (pytest.approx(0.3), "activ.enclosing.cont.1")
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]
    request["routing"]["landing_pad_size_um"] = 0.17
    with pytest.raises(GenComposeError, match="well-tie floor"):
        compose(request)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda taps: taps.append({"block": "PAD", "port": "P"}),
            "not on the PDK's well layer",
        ),
        (
            lambda taps: taps.append({"block": "TIED", "port": "V"}),
            "is not one of this net's pins",
        ),
        (lambda taps: taps.append(dict(_TIE)), "is named twice"),
        (lambda taps: taps.append("WELL.B"), "must be a JSON object"),
    ],
    ids=["not-a-well-pin", "not-a-net-pin", "twice", "malformed"],
)
def test_well_taps_must_name_this_nets_bare_well_pins(
    tmp_path, capsys, mutate, message
):
    request = _request(tmp_path, "sky130")
    taps = [dict(_TIE)]
    mutate(taps)
    request["connectivity"][0]["well_taps"] = taps
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(request))

    assert main(["gen-compose", str(path)]) == 1
    assert message in capsys.readouterr().err


def test_declare_only_request_reports_no_well_taps(tmp_path):
    request = _request(tmp_path, "sky130")
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]
    del request["routing"]
    report = compose(request)
    assert report["unrouted_nets"] == ["N"]
    assert "well_taps" not in report
