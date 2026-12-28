"""The minimal-ladder mode sizes the terminal pad on the port's own layer too
(issue #9526).

``routing.minimal_ladder`` (#6058) shrank a ladder's intermediate hop pads
and left both terminal pads at the contact-derived 0.42 um baseline. On a
lower plane with no area or enclosure floor -- sky130 li1 -- that baseline
is wider than a minimum-pitch pin, so a leg into such a pin composed
``routed: true`` with an ``li1.space.1`` violation, and the
``ports_from_labels`` access search, measuring the same pad, refused the
pin outright. The mode now sizes the port-layer terminal pad at the
port-layer deck floor, in the drawing loop, the check-side resolver and the
access search alike; the route-layer terminal pad keeps today's size and the
mode-off output is unchanged. This module covers the floor, the marking and
the three consumers; ``test_gen_compose_minimal_ladder_li1_pin.py`` runs the
issue's reproduction end to end.
"""

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import gen_compose_ladder_floors as ladder_floors
from klayout_tools import gen_compose_landing_pads as pads
from klayout_tools.gen_compose import GenComposeError
from klayout_tools.gen_compose_draw import draw_routed_entry
from klayout_tools.gen_compose_landing_pads import _marked_via_drop_entry
from klayout_tools.gen_compose_via_cuts import _stack_sizes, via_drop_cut_side_um

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_VARIANT = "sky130A"
_LI1 = (67, 20)
_MET1 = (68, 20)
_MET2 = (69, 20)
_MCON = (67, 44)
_VIA1 = (68, 44)
#: The baseline every terminal pad drew before the mode.
_BASELINE = pads._VIA_LANDING_SIZE_UM
_DBU = 0.001


def _cut(via):
    return via_drop_cut_side_um(_VARIANT, via)


def _side(box):
    return box[2] - box[0]


# --------------------------------------------------------------------------- #
# The port-layer floor (``_port_landing_pad_floor_um``)
# --------------------------------------------------------------------------- #


def test_port_floor_is_what_the_deck_declares_on_the_port_layer():
    # sky130 declares only li1.width.1 (0.17um) for a li1 pad over mcon: no
    # area rule, no li1-over-mcon enclosure rule. The port floor takes that
    # rule and the cut's own side, so the pad is exactly the 0.17um pin.
    floor, floors = ladder_floors._port_landing_pad_floor_um(
        _VARIANT, _LI1, _MCON, _cut(_MCON)
    )
    assert floor == pytest.approx(0.17)
    assert [rule for rule, _needed in floors] == ["li1.width.1"]
    # The same pair as an *intermediate* hop pad keeps the baseline (#6058:
    # no enclosure rule, no information to justify shrinking). The two
    # floors differ here on purpose -- the pin is already drawn on li1.
    intermediate, _floors = ladder_floors._intermediate_landing_pad_floor_um(
        _VARIANT, _LI1, _MCON, _cut(_MCON)
    )
    assert intermediate == pytest.approx(_BASELINE)


def test_port_floor_keeps_the_area_and_enclosure_floors():
    # Where the deck does floor the port layer, the port floor keeps it:
    # met1.area.1 squares at 0.2881um over an mcon cut, and m1.5's
    # two-adjacent-edges 0.06um (#10366) lifts that to 0.29um...
    floor, floors = ladder_floors._port_landing_pad_floor_um(
        _VARIANT, _MET1, _MCON, _cut(_MCON)
    )
    assert floor == pytest.approx(0.29)
    assert dict(floors)["met1.area.1"] == pytest.approx(0.2881, abs=1e-4)
    assert dict(floors)["met1.enclosing.mcon.1"] == pytest.approx(0.23)
    assert dict(floors)["met1.enclosing_adjacent.mcon.1"] == pytest.approx(0.29)
    # ...and met1.enclosing_adjacent.via.1 floors a met1 pad over via1 at
    # 0.32um, above the plain met1.enclosing.via.1 enclosure (0.26um).
    floor, floors = ladder_floors._port_landing_pad_floor_um(
        _VARIANT, _MET1, _VIA1, _cut(_VIA1)
    )
    assert floor == pytest.approx(0.32)
    assert dict(floors)["met1.enclosing.via.1"] == pytest.approx(0.26)
    assert dict(floors)["met1.enclosing_adjacent.via.1"] == pytest.approx(0.32)


def test_port_floor_takes_a_minimum_width_above_the_terminal_floor():
    # The terminal path never consulted the pad layer's minimum width: on
    # sg13g2 only topmetal1.enclosing.topvia1.1 (1.26um) reaches a topmetal1
    # pad, below topmetal1.width.1's 1.64um. The port floor is the deck's
    # requirement for the plane the pin sits on, width rule included, so it
    # is never below it -- even where that is above today's pad.
    topmetal1, topvia1 = (126, 0), (125, 0)
    floor, floors = ladder_floors._port_landing_pad_floor_um(
        "sg13g2", topmetal1, topvia1, via_drop_cut_side_um("sg13g2", topvia1)
    )
    assert floor == pytest.approx(1.64)
    assert dict(floors)["topmetal1.width.1"] == pytest.approx(1.64)
    assert dict(floors)["topmetal1.enclosing.topvia1.1"] == pytest.approx(1.26)


def test_port_floor_never_draws_below_the_cut(monkeypatch):
    # A deck rule below the cut side must not shrink the pad under the cut
    # it has to enclose: with only a 0.10um width rule declared, the pad is
    # the cut's own 0.17um footprint.
    monkeypatch.setattr(ladder_floors, "_landing_pad_floor_um", lambda *_a: (0.0, []))
    monkeypatch.setattr(
        ladder_floors, "min_width_um_for_layer", lambda *_a: (0.10, "x.width.1")
    )
    monkeypatch.setattr(
        ladder_floors, "_min_enclosing_adjacent_margin_um_for_layer", lambda *_a: None
    )
    floor, floors = ladder_floors._port_landing_pad_floor_um(
        _VARIANT, _LI1, _MCON, _cut(_MCON)
    )
    assert floors == [("x.width.1", 0.10)]
    assert floor == pytest.approx(_cut(_MCON))


def test_port_floor_keeps_the_baseline_where_the_deck_declares_no_rule(monkeypatch):
    # An unresolvable family: every lookup degrades to "no rule", and the
    # conservative answer is the #6058 baseline -- never an exception.
    assert ladder_floors._port_landing_pad_floor_um(
        "no-such-family", _LI1, _MCON, _cut(_MCON)
    ) == (pytest.approx(_BASELINE), [])
    # A resolvable deck that simply declares nothing for the pair: the same.
    monkeypatch.setattr(ladder_floors, "_landing_pad_floor_um", lambda *_a: (0.0, []))
    monkeypatch.setattr(ladder_floors, "min_width_um_for_layer", lambda *_a: None)
    monkeypatch.setattr(
        ladder_floors, "_min_enclosing_adjacent_margin_um_for_layer", lambda *_a: None
    )
    assert ladder_floors._port_landing_pad_floor_um(
        _VARIANT, _LI1, _MCON, _cut(_MCON)
    ) == (pytest.approx(_BASELINE), [])


# --------------------------------------------------------------------------- #
# The marking and the check-side resolver
# --------------------------------------------------------------------------- #


def test_pad_policy_parse_keeps_its_verdicts_outside_compose():
    # The request's two pad-sizing knobs, lifted verbatim out of compose().
    assert pads._parse_pad_policy({"minimal_ladder": "yes"}, False) == (None, False)
    assert pads._parse_pad_policy({}, True) == (None, False)
    assert pads._parse_pad_policy({"minimal_ladder": True}, True) == (None, True)
    assert pads._parse_pad_policy({"landing_pad_size_um": 0.3}, True) == (0.3, False)
    with pytest.raises(
        GenComposeError,
        match="^request.routing.minimal_ladder must be a boolean when given$",
    ):
        pads._parse_pad_policy({"minimal_ladder": 1}, True)
    with pytest.raises(
        GenComposeError, match="minimal_ladder and request.routing.landing_pad_size_um"
    ):
        pads._parse_pad_policy(
            {"minimal_ladder": True, "landing_pad_size_um": 0.5}, True
        )


def _port_drop():
    """A li1 pin's single mcon hop up to a met1 backbone, marked as the
    router marks it: both landings terminal, li1 the port's own layer."""
    return _marked_via_drop_entry(
        (1.0, 1.0), (_LI1, _MET1), (_MCON, _LI1, _MET1), None, "a", _LI1
    )


def test_resolver_answers_the_port_floor_only_under_the_mode():
    drop = _port_drop()
    minimal = pads._make_landing_pad_side_um(_VARIANT, minimal_ladder=True)
    off = pads._make_landing_pad_side_um(_VARIANT)
    assert minimal(_LI1, _MCON, drop) == pytest.approx(0.17)
    assert minimal.drawn_side(_LI1, _MCON, drop) == pytest.approx(0.17)
    # The same drop's other terminal, on the route layer, keeps today's size.
    assert minimal(_MET1, _MCON, drop) == _BASELINE
    assert minimal.drawn_side(_MET1, _MCON, drop) == _BASELINE
    # Mode off: the marked landing is the baseline, as before.
    assert off(_LI1, _MCON, drop) == _BASELINE
    assert off.drawn_side(_LI1, _MCON, drop) == _BASELINE


def test_unmarked_drops_and_well_tap_ties_keep_the_terminal_size():
    minimal = pads._make_landing_pad_side_um(_VARIANT, minimal_ladder=True)
    # A caller-built drop (no port layer named)...
    unmarked = _marked_via_drop_entry(
        (1.0, 1.0), (_LI1, _MET1), (_MCON, _LI1, _MET1), None, "a"
    )
    assert unmarked["port_layer"] is None
    assert minimal(_LI1, _MCON, unmarked) == _BASELINE
    # ...a two-argument call (no drop at all)...
    assert minimal(_LI1, _MCON) == _BASELINE
    # ...and a well tap's diffusion tie, whose ladder the mode leaves alone.
    tap, contact = (65, 44), (66, 44)
    tie = _marked_via_drop_entry(
        (1.0, 1.0), (tap, _MET1), (contact, tap, _LI1), None, "a", None
    )
    assert minimal(tap, contact, tie) == _BASELINE
    assert minimal.drawn_side(tap, contact, tie) == _BASELINE


def test_check_footprints_measure_the_port_layer_pad_at_its_floor():
    drop = _port_drop()
    minimal = pads._make_landing_pad_side_um(_VARIANT, minimal_ladder=True)
    regions = pads._drawn_leg_intermediate_pad_regions([drop], _DBU, _MET1, minimal)
    assert set(regions) == {_LI1}
    assert regions[_LI1].bbox().width() * _DBU == pytest.approx(0.17)
    # The #1520 pad-box loop the own-block checks read: the same box.
    li1_box, met1_box = [
        entry[2]
        for entry in pads._landing_and_widen_pad_boxes([drop], [], _MET1, minimal, _DBU)
    ]
    assert li1_box == pytest.approx((0.915, 0.915, 1.085, 1.085))
    assert met1_box == pytest.approx(
        (1 - _BASELINE / 2, 1 - _BASELINE / 2, 1 + _BASELINE / 2, 1 + _BASELINE / 2)
    )
    # Mode off, the same footprints are the baseline, as before.
    off = pads._make_landing_pad_side_um(_VARIANT)
    regions = pads._drawn_leg_intermediate_pad_regions([drop], _DBU, _MET1, off)
    assert regions[_LI1].bbox().width() * _DBU == pytest.approx(_BASELINE)
    (li1_box, _met1_box) = [
        entry[2]
        for entry in pads._landing_and_widen_pad_boxes([drop], [], _MET1, off, _DBU)
    ]
    assert _side(li1_box) == pytest.approx(_BASELINE)


def _li1_spacing(_layer):
    return (0.17, "li1.space.1")


def test_mode_on_port_layer_pad_conflict_names_the_mode_as_already_applied():
    # A neighbour the 0.17um port-layer pad overlaps at (1, 1)um.
    neighbour = kdb.Region(kdb.Box(1050, 900, 1400, 1100))
    minimal = pads._make_landing_pad_side_um(_VARIANT, minimal_ladder=True)
    reason = pads._landing_pad_conflict_reason(
        _VARIANT, [_port_drop()], _LI1, "other", neighbour, _DBU, minimal, _li1_spacing
    )
    assert reason is not None
    assert "(0.17um square at (1, 1) on layer (67, 20))" in reason
    assert (
        "this pad on the port's own layer is already at its "
        "routing.minimal_ladder (issue #9526) deck floor"
    ) in reason
    assert "landing_pad_size_um" not in reason  # rejected together with the mode
    # Mode off the same conflict keeps the generic note, unchanged.
    off = pads._make_landing_pad_side_um(_VARIANT)
    reason = pads._landing_pad_conflict_reason(
        _VARIANT, [_port_drop()], _LI1, "other", neighbour, _DBU, off, _li1_spacing
    )
    assert reason is not None
    assert "(0.42um square at (1, 1) on layer (67, 20))" in reason
    assert "request routing.landing_pad_size_um (issue #5803)" in reason
    assert "minimal_ladder" not in reason


# --------------------------------------------------------------------------- #
# Drawing and the access search answer the same size
# --------------------------------------------------------------------------- #


def _sides(drawn, layer):
    return [box.width() * _DBU for box in drawn[layer]]


def _draw_pads(drop, **sizes):
    """``{layer: [box, ...]}`` for the pads ``draw_routed_entry`` inserts."""
    layout = kdb.Layout()
    layout.dbu = _DBU
    top = layout.create_cell("top")
    draw_routed_entry(
        layout,
        top,
        {
            "net": "N",
            "points_um": [(0.0, 1.0), (2.0, 1.0)],
            "width_um": 0.3,
            "via_drops": [drop],
        },
        _DBU,
        _MET1,
        None,
        {_MCON: _cut(_MCON)},
        **sizes,
    )
    return {
        (layout.get_info(index).layer, layout.get_info(index).datatype): [
            shape.bbox() for shape in top.shapes(index).each() if shape.is_box()
        ]
        for index in layout.layer_indexes()
    }


def test_drawing_loop_picks_the_port_dict_by_the_drop_marking():
    terminal = {(_MET1, _MCON): _BASELINE, (_LI1, _MCON): _BASELINE}
    drawn = _draw_pads(
        _port_drop(), landing_pad_size_um=terminal, port_landing_pad_size_um=None
    )
    assert _sides(drawn, _LI1) + _sides(drawn, _MET1) == pytest.approx(
        [_BASELINE, _BASELINE]
    )
    # With the mode's dict beside the terminal one, the marked landing takes
    # its size from it and the route-layer terminal from the terminal dict.
    drawn = _draw_pads(
        _port_drop(),
        landing_pad_size_um=terminal,
        port_landing_pad_size_um={(_LI1, _MCON): 0.17},
    )
    assert _sides(drawn, _LI1) + _sides(drawn, _MET1) == pytest.approx(
        [0.17, _BASELINE]
    )


def test_search_stack_sizes_the_ladder_as_the_mode_draws_it():
    # A li1 -> met2 ladder: li1 is the port layer, met1 intermediate, met2
    # the route-side terminal.
    ladder = ((_MCON, _LI1, _MET1), (_VIA1, _MET1, _MET2))
    stack, _cuts = _stack_sizes(
        _VARIANT, ladder, minimal_ladder=True, terminals=(_LI1, _MET2)
    )
    assert stack == {
        (_LI1, _MCON): pytest.approx(0.17),
        (_MET1, _MCON): pytest.approx(0.29),  # met1.enclosing_adjacent.mcon.1
        (_MET1, _VIA1): pytest.approx(0.32),
        (_MET2, _VIA1): pytest.approx(_BASELINE),
    }
    # Without the flag every pad keeps today's terminal sizing.
    plain, _cuts = _stack_sizes(_VARIANT, ladder)
    assert set(plain) == set(stack)
    assert all(side == pytest.approx(_BASELINE) for side in plain.values())
    # Each entry is what the router's own resolver answers for the matching
    # marked drop: the search cannot certify a size compose does not draw.
    minimal = pads._make_landing_pad_side_um(_VARIANT, minimal_ladder=True)
    drops = [
        _marked_via_drop_entry((0.0, 0.0), (_LI1, _MET2), hop, None, "a", _LI1)
        for hop in ladder
    ]
    for drop in drops:
        for metal in drop["landing_layers"]:
            assert minimal.drawn_side(metal, drop["via_layer"], drop) == pytest.approx(
                stack[metal, drop["via_layer"]]
            )
