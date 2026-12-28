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

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.decks import get_extraction_deck
from klayout_tools.drc import run_drc
from klayout_tools.gen_compose import GenComposeError, compose
from klayout_tools.gen_compose_landing_pads import _make_landing_pad_side_um
from klayout_tools.gen_compose_well_tap import (
    BARE_WELL_REASON,
    WellTapLog,
    report,
    with_report,
)
from klayout_tools.gen_compose_well_tap_site import (
    enclosure_margin,
    stack_for,
    tap_floor,
)
from klayout_tools.gen_layer_params import (
    _ring_implant_margin_um,
    _ring_tap_implant_layer,
)
from test_gen_compose import _make_install
from test_gen_compose_well_tap import (
    _FAMILIES,
    _TAP,
    _TIE,
    _request,
    _run,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")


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


@pytest.mark.parametrize(("port_x", "short"), [(3.0, "0.19"), (2.95, "0.14")])
def test_sky130_well_enclosure_is_read_off_the_deck(tmp_path, port_x, short):
    """Issue #9037: a sky130A tap flush with the well edge used to pass; the
    deck's ``difftap.10`` margin now bounds the site."""
    request = _request(tmp_path, "sky130", port_x=port_x)
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]
    (failed,) = compose(request)["well_taps"]["failed"]
    assert (
        "(64, 20) must enclose it by 0.18um (tap.enclosed.nwell.1)" in failed["reason"]
    )
    assert f"the well falls {short}um short" in failed["reason"]


@pytest.mark.parametrize(
    ("extra", "constraint"),
    [
        (
            ("pimplant", 2.9, 0.8, 3.4, 1.2),
            "would cover the block's own (94, 20) geometry",
        ),
        (
            ("implant", 3.135, 0.8, 3.6, 1.2),
            "would come within 0.38um of the block's own (93, 44) ('nsdm.space.1')",
        ),
    ],
    ids=["over-the-opposite-implant", "implant-too-close"],
)
def test_sky130_site_needs_room_for_the_nsdm_too(tmp_path, extra, constraint):
    """sky130A's tie carries ``nsdm`` (issue #9037): like gf180mcu's Nplus,
    it may cover no psdm and keeps ``nsdm.space.1`` from the block's own nsdm."""
    request = _request(tmp_path, "sky130", extra=(extra,))
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]
    (failed,) = compose(request)["well_taps"]["failed"]
    assert constraint in failed["reason"]


def test_sky130_tie_nsdm_may_touch_the_blocks_own_nsdm(tmp_path):
    """Touching merges two shapes of one doping, which is legal: the tie is
    drawn and the composed layout stays clean."""
    request = _request(tmp_path, "sky130", extra=(("implant", 2.935, 0.8, 3.4, 1.2),))
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]
    report = compose(request)

    assert report["well_taps"]["applied"] == {"N": [dict(_TIE)]}
    assert run_drc(report["gds_path"], "sky130")["violation_count"] == 0


def _cut_well(request, family, *cuts):
    """Remove each ``(x0, y0, x1, y1)`` um box from the WELL cell's well."""
    path = request["blocks"][0]["cell"]["gds_path"]
    layout = kdb.Layout()
    layout.read(path)
    shapes = layout.cell("WELL").shapes(layout.layer(*_FAMILIES[family]["well"]))
    well = kdb.Region(shapes)
    for cut in cuts:
        well -= kdb.Region(kdb.DBox(*cut).to_itype(layout.dbu))
    shapes.clear()
    shapes.insert(well)
    layout.write(path)


def _ring_corner(grow):
    """The upper-right corner (um) of the tap box the fixtures' ``WELL.B``
    ties at (2.6, 1.0), grown square by ``grow``."""
    return 2.6 + _TAP / 2 + grow, 1.0 + _TAP / 2 + grow


@pytest.mark.parametrize(
    ("family", "margin", "short"),
    [
        ("gf180mcu", 0.12, "0.054"),
        ("sg13g2", 0.24, "0.108"),
        ("sky130", 0.18, "0.081"),
    ],
)
def test_well_corner_inside_the_enclosure_ring_leaves_the_tap_short(
    tmp_path, family, margin, short
):
    """The well must enclose the tap by ``margin`` on every side, so the ring
    is a square: a notch whose corner is 0.55 * ``margin`` from the tap corner
    on both axes lies outside a 45-degree bevel of that ring, yet inside it."""
    request = _request(tmp_path, family)
    near = round(0.55 * margin, 3)
    x, y = _ring_corner(near)
    _cut_well(request, family, (x, y, 4.0, 3.0))
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]

    result = compose(request)
    assert result["unrouted_nets"] == ["N"]
    assert result["well_taps"]["applied"] == {}
    (failed,) = result["well_taps"]["failed"]
    assert "does not fit in the well under the pin" in failed["reason"]
    assert f"the well falls {short}um short" in failed["reason"]


@pytest.mark.parametrize(
    ("family", "margin"),
    [("gf180mcu", 0.12), ("sg13g2", 0.24), ("sky130", 0.18)],
)
def test_well_shortfall_is_measured_square_not_bevelled(tmp_path, family, margin):
    """A well ending 0.03um inside the ring on both axes must grow 0.03um --
    not the 0.06um a 45-degree-bevelled growth would need to reach the ring's
    corner."""
    request = _request(tmp_path, family)
    x, y = _ring_corner(margin - 0.03)
    _cut_well(request, family, (x, 0.0, 4.0, 3.0), (0.0, y, 4.0, 3.0))
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]

    (failed,) = compose(request)["well_taps"]["failed"]
    assert "the well falls 0.03um short" in failed["reason"]


@pytest.mark.parametrize(("family", "margin"), [("gf180mcu", 0.16), ("sg13g2", 0.15)])
def test_opposite_implant_in_the_corner_of_the_drawn_implant_is_covered(
    tmp_path, family, margin
):
    """``draw_implant`` draws a square: a p+ shape that overlaps only its
    corner (outside a 45-degree bevel of it) would be doped n+ and p+."""
    f = _FAMILIES[family]
    x, y = _ring_corner(margin)
    corner = ("pimplant", x - 0.07, y - 0.07, x + 0.5, y + 0.5)
    request = _request(tmp_path, family, extra=(corner,))
    stack = stack_for(get_extraction_deck(family), f["variant"])
    # the 0.07um overlap per axis lies outside a bevel of the square
    assert stack.implant_margin_um == margin > 0.14
    request["connectivity"][0]["well_taps"] = [dict(_TIE)]

    result = compose(request)
    assert result["unrouted_nets"] == ["N"]
    assert result["well_taps"]["applied"] == {}
    (failed,) = result["well_taps"]["failed"]
    assert f"would cover the block's own {f['pimplant']} geometry" in failed["reason"]


def test_a_family_with_no_well_tie_offers_no_repair():
    """``arm`` refuses such a family; ``report`` must not suggest what it
    would refuse (and ``with_report`` has no tie to describe)."""
    deck = get_extraction_deck("asap7")
    assert deck.tap is None and deck.tap_nplus is None
    port = {
        "x_um": 1.0,
        "y_um": 1.0,
        "layer": {"layer": deck.nwell[0], "datatype": deck.nwell[1]},
    }
    reason = f"unroutable: {BARE_WELL_REASON}"
    leg = {"routed": False, "reason": reason, "pins": [{"block": "W", "port": "B"}]}
    result = {"reason": reason, "legs": [leg]}
    log = WellTapLog(deck, "asap7", None, None, 0.001)

    report(log, "N", 0, result, {"W": {"ports": {"B": port}}})
    assert log.suggested == {} and leg["reason"] == reason
    assert with_report({"nets": []}, log) == {"nets": []}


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
        # An implant-derived tie carries the extraction deck's own tap
        # implant; sky130A's dedicated `tap` carries the `nsdm` a `klt gen`
        # ring tie gets, at the ring's margin (issue #9037).
        assert stack.implant == ((93, 44) if deck.tap else deck.tap_nplus)
    sky130 = stack_for(get_extraction_deck("sky130"), "sky130A")
    assert sky130.implant_margin_um == _ring_implant_margin_um("sky130") == 0.125
    implant = _ring_tap_implant_layer("sky130", well_tie=True)
    assert (implant.layer, implant.datatype) == sky130.implant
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
    # sky130A's well enclosure is difftap.10, scoped to the tap's nsdm; the
    # p+ doping has no transcribed rule.
    expected = (0.18, "tap.enclosed.nwell.1")
    assert enclosure_margin("sky130A", (64, 20), (65, 44), (93, 44)) == expected
    assert enclosure_margin("sky130A", (64, 20), (65, 44)) == expected
    assert enclosure_margin("sky130A", (64, 20), (65, 44), (94, 20)) is None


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
