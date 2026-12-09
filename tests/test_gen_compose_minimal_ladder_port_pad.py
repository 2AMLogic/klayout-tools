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
mode-off output is unchanged.
"""

import hashlib

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import gen_compose_ladder_floors as ladder_floors
from klayout_tools import gen_compose_landing_pads as pads
from klayout_tools.draw import REQUEST_SCHEMA as _DRAW_SCHEMA
from klayout_tools.draw import draw
from klayout_tools.drc import run_drc
from klayout_tools.gen_compose import GenComposeError, compose
from klayout_tools.gen_compose_draw import draw_routed_entry
from klayout_tools.gen_compose_landing_pads import _marked_via_drop_entry
from klayout_tools.gen_compose_via_cuts import _stack_sizes, via_drop_cut_side_um
from test_gen_compose import pdk_root as pdk_root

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
    # met1.area.1 squares at 0.2881um over an mcon cut...
    floor, floors = ladder_floors._port_landing_pad_floor_um(
        _VARIANT, _MET1, _MCON, _cut(_MCON)
    )
    assert floor == pytest.approx(0.2881, abs=1e-4)
    assert dict(floors)["met1.area.1"] == pytest.approx(0.2881, abs=1e-4)
    assert dict(floors)["met1.enclosing.mcon.1"] == pytest.approx(0.23)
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
        (_MET1, _MCON): pytest.approx(0.2881, abs=1e-4),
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


# --------------------------------------------------------------------------- #
# The issue's reproduction, end to end: draw -> gen-compose -> drc
# --------------------------------------------------------------------------- #


def _pin_gds(tmp_path, q_gap_um):
    """The issue's step 1: one ``pin`` cell -- a 0.17um li1 wire labelled
    ``P`` and another net ``Q``'s li1 wire ``q_gap_um`` above it."""
    output = str(tmp_path / "pin.gds")
    q_y0 = 0.17 + q_gap_um
    draw(
        {
            "schema": _DRAW_SCHEMA,
            "params": {
                "shapes": [
                    {"layer": [67, 20], "rect_um": [0.0, 0.0, 2.0, 0.17]},
                    {"layer": [67, 20], "rect_um": [0.0, q_y0, 2.0, q_y0 + 0.17]},
                ],
                "labels": [
                    {"layer": [67, 5], "text": "P", "at_um": [0.5, 0.085]},
                    {"layer": [67, 5], "text": "Q", "at_um": [1.5, q_y0 + 0.085]},
                ],
            },
            "options": {"cell_name": "pin", "output": output},
        }
    )
    return output


#: The issue's routing block: a met1 backbone (role ``metal2``) at 0.3um.
_ISSUE_ROUTING = {"layer_role": "metal2", "width_um": 0.3}


def _compose(pdk_root, work, routing, access=None, q_gap_um=0.17):
    """The issue's step 2: two instances 3um apart, net ``N`` a.P -- b.P."""
    work.mkdir(parents=True, exist_ok=True)
    gds = _pin_gds(work, q_gap_um)
    from_labels = {"layers": [{"layer": 67, "datatype": 5}], "names": ["P"]}
    if access is not None:
        from_labels["access"] = access
    request = {
        "schema": "klt.gen_compose.request/1",
        "pdk": {"variant": _VARIANT, "root": str(pdk_root)},
        "blocks": [
            {
                "id": block_id,
                "cell": {
                    "gds_path": gds,
                    "cell_name": "pin",
                    "ports_from_labels": dict(from_labels),
                },
            }
            for block_id in ("a", "b")
        ],
        "placement": {
            "strategy": "explicit",
            "order": ["a", "b"],
            "origins_um": {"a": {"x": 0.0, "y": 0.0}, "b": {"x": 3.0, "y": 0.0}},
        },
        "options": {"cell_name": "top", "output": str(work / "top.gds")},
        "connectivity": [
            {
                "net": "N",
                "pins": [{"block": "a", "port": "P"}, {"block": "b", "port": "P"}],
            }
        ],
        "routing": routing,
    }
    report = compose(request, request_dir=str(work))
    return report, str(work / "top.gds")


def _drc(gds):
    return run_drc(gds, "sky130")


def _top_boxes(gds):
    """``{(layer, cx_um, cy_um): [box in um, ...]}`` for the boxes the
    composed top cell itself owns, keyed by centre on a 1nm grid."""
    layout = kdb.Layout()
    layout.read(gds)
    found: dict[tuple[tuple[int, int], float, float], list[tuple[float, ...]]] = {}
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        for shape in layout.top_cell().shapes(index).each():
            if not shape.is_box():
                continue
            box = shape.bbox()
            key = (
                (info.layer, info.datatype),
                round(box.center().x * layout.dbu, 3),
                round(box.center().y * layout.dbu, 3),
            )
            found.setdefault(key, []).append(
                (
                    box.left * layout.dbu,
                    box.bottom * layout.dbu,
                    box.right * layout.dbu,
                    box.top * layout.dbu,
                )
            )
    return found


def _routed(report):
    return [
        (net["net"], net["routed"], net["landed_on_block"]) for net in report["nets"]
    ]


def test_issue_reproduction_default_composes_routed_with_a_li1_space_violation(
    pdk_root, tmp_path
):
    # Before the fix this was the whole gap: ``routed: true`` and
    # ``landed_on_block: true``, and only ``klt drc`` sees the pad.
    report, gds = _compose(pdk_root, tmp_path, dict(_ISSUE_ROUTING))
    assert report["unrouted_nets"] == []
    assert _routed(report) == [("N", True, True)]
    assert _drc(gds)["rule_counts"] == {"li1.space.1": 2}


def test_issue_reproduction_minimal_ladder_composes_clean(pdk_root, tmp_path):
    # AC 1: the same request with the mode on passes the curated deck.
    report, gds = _compose(
        pdk_root, tmp_path, {**_ISSUE_ROUTING, "minimal_ladder": True}
    )
    assert _routed(report) == [("N", True, True)]
    drc = _drc(gds)
    assert drc["status"] == "clean", drc["violations"]
    assert drc["violation_count"] == 0
    assert drc["rule_counts"] == {}
    # Readback: each landing's pad on the port's own layer is the 0.17um
    # floor -- inside the pin's own wire, adding nothing past it...
    boxes = _top_boxes(gds)
    for x_um in (0.5, 3.5):
        (li1_pad,) = boxes[(_LI1, x_um, 0.085)]
        assert li1_pad == pytest.approx((x_um - 0.085, 0.0, x_um + 0.085, 0.17))
        # ...while the terminal pad on the route layer keeps the baseline.
        (met1_pad,) = boxes[(_MET1, x_um, 0.085)]
        assert _side(met1_pad) == pytest.approx(_BASELINE)


def test_issue_reproduction_access_lands_under_the_mode(pdk_root, tmp_path):
    # AC 2: with ``access`` the mode off is still refused for this pin.
    access = {"up_to": "metal2"}
    with pytest.raises(GenComposeError, match="no legal landing for port 'P'"):
        _compose(pdk_root, tmp_path, dict(_ISSUE_ROUTING), access)
    # With the mode on the search measures the 0.17um port-layer pad the
    # router draws, so the same pin gets a legal landing.
    report, gds = _compose(
        pdk_root, tmp_path, {**_ISSUE_ROUTING, "minimal_ladder": True}, access
    )
    assert _routed(report) == [("N", True, True)]
    for block in report["blocks"]:
        landing = block["derived_ports"][0]["landing"]
        assert landing is not None
        assert landing["up_to"] == "metal2"
        assert landing["pad_sides_um"] == {
            "67/20": pytest.approx(0.17),
            "68/20": pytest.approx(_BASELINE),
        }
    drc = _drc(gds)
    assert drc["status"] == "clean", drc["violations"]
    assert drc["violation_count"] == 0


def test_mode_off_output_is_byte_for_byte_unchanged(pdk_root, tmp_path):
    # AC 3: omitted and explicit false compose the identical stream, and the
    # port-layer pad in it is still the baseline.
    _report, omitted = _compose(pdk_root, tmp_path / "omitted", dict(_ISSUE_ROUTING))
    _report, explicit = _compose(
        pdk_root, tmp_path / "false", {**_ISSUE_ROUTING, "minimal_ladder": False}
    )
    with open(omitted, "rb") as fh_a, open(explicit, "rb") as fh_b:
        assert (
            hashlib.sha256(fh_a.read()).digest() == hashlib.sha256(fh_b.read()).digest()
        )
    boxes = _top_boxes(omitted)
    (li1_pad,) = boxes[(_LI1, 0.5, 0.085)]
    assert li1_pad == pytest.approx((0.5 - 0.21, -0.125, 0.5 + 0.21, 0.295))


def test_wider_pitch_pin_lands_in_both_modes(pdk_root, tmp_path):
    # Edge: with 0.34um to the neighbour net the baseline pad is legal too,
    # so every mode routes and passes the deck -- the mode only shrinks the
    # port-layer pad, it never widens one.
    for name, minimal in (("omitted", None), ("on", True), ("off", False)):
        routing = dict(_ISSUE_ROUTING)
        if minimal is not None:
            routing["minimal_ladder"] = minimal
        report, gds = _compose(pdk_root, tmp_path / name, routing, q_gap_um=0.34)
        assert _routed(report) == [("N", True, True)]
        assert _drc(gds)["violation_count"] == 0
        expected = 0.17 if minimal else _BASELINE
        (pad,) = _top_boxes(gds)[(_LI1, 0.5, 0.085)]
        assert _side(pad) == pytest.approx(expected)
    # The access search finds a landing on the pin either way.
    for minimal in (None, True):
        routing = dict(_ISSUE_ROUTING)
        if minimal is not None:
            routing["minimal_ladder"] = minimal
        report, gds = _compose(
            pdk_root,
            tmp_path / f"access-{minimal}",
            routing,
            {"up_to": "metal2"},
            q_gap_um=0.34,
        )
        assert _routed(report) == [("N", True, True)]
        for block in report["blocks"]:
            assert block["derived_ports"][0]["landing"] is not None
        assert _drc(gds)["violation_count"] == 0


def test_one_pair_key_drawn_at_each_of_its_roles_in_one_request(pdk_root, tmp_path):
    """``(met1, mcon)`` is the route-side terminal of net ``p`` and an
    intermediate plane of net ``q``; ``(met1, via1)`` is intermediate for
    ``q`` and the terminal pad on net ``r``'s own port layer -- all in one
    minimal-ladder request. Each landing draws its own size from its drop's
    marking, never from the pair alone."""
    work = tmp_path / "mixed"
    work.mkdir()
    request = _mixed_request(pdk_root, _write_pins_gds(work))
    report = compose(request, request_dir=str(work))
    assert report["unrouted_nets"] == []
    gds = str(work / "top.gds")
    boxes = _top_boxes(gds)
    # p: li1 pins on a met1 backbone. The mcon hop's met1 landing is the
    # route-side terminal (baseline); its li1 landing is the port-layer pad.
    (pad,) = boxes[(_MET1, 1.0, 0.5)]
    assert _side(pad) == pytest.approx(_BASELINE)
    (pad,) = boxes[(_LI1, 1.0, 0.5)]
    assert _side(pad) == pytest.approx(0.17)
    # q: li1 pins on a met2 backbone. Met1 is intermediate: the two
    # concentric squares -- 0.2881 over mcon, rounded outward to the grid,
    # and 0.32 over via1 -- are both drawn and merge to the larger.
    lower, upper = boxes[(_MET1, 1.0, 3.0)]
    assert sorted([_side(lower), _side(upper)]) == pytest.approx([0.29, 0.32])
    (pad,) = boxes[(_LI1, 1.0, 3.0)]
    assert _side(pad) == pytest.approx(0.17)
    (pad,) = boxes[(_MET2, 1.0, 3.0)]
    assert _side(pad) == pytest.approx(_BASELINE)
    # r: met1 pins on a met2 backbone. The met1 landing is the terminal pad
    # on the port's own layer, at the port-layer floor for (met1, via1).
    (pad,) = boxes[(_MET1, 1.0, 5.5)]
    assert _side(pad) == pytest.approx(0.32)
    (pad,) = boxes[(_MET2, 1.0, 5.5)]
    assert _side(pad) == pytest.approx(_BASELINE)
    drc = _drc(gds)
    assert drc["violation_count"] == 0, drc["rule_counts"]


def _write_pins_gds(work):
    """``pins``: three nets' pads as centred squares -- li1 for p and q, met1
    for r -- on layer/20 at 0.001um dbu."""
    layout = kdb.Layout()
    layout.dbu = _DBU
    cell = layout.create_cell("pins")
    for layer, x_um, y_um, side in (
        (67, 1.0, 0.5, 0.42),
        (67, 5.0, 0.5, 0.42),
        (67, 1.0, 3.0, 0.42),
        (67, 5.0, 3.0, 0.42),
        (68, 1.0, 5.5, 0.30),
        (68, 5.0, 5.5, 0.30),
    ):
        cx, cy, half = (
            round(x_um / _DBU),
            round(y_um / _DBU),
            round(side / 2.0 / _DBU),
        )
        cell.shapes(layout.layer(layer, 20)).insert(
            kdb.Box(cx - half, cy - half, cx + half, cy + half)
        )
    path = str(work / "pins.gds")
    layout.write(path)
    return path


#: ``(net, backbone role, row y, pin layer, pin side)`` of the mixed request.
_MIXED_NETS = (
    ("p", "metal2", 0.5, 67, 0.42),
    ("q", "metal3", 3.0, 67, 0.42),
    ("r", "metal3", 5.5, 68, 0.30),
)


def _mixed_request(pdk_root, pins):
    def port(name, x_um, direction, y, layer, width):
        return {
            "name": name,
            "layer": {"layer": layer, "datatype": 20},
            "x_um": x_um,
            "y_um": y,
            "direction_deg": direction,
            "width_um": width,
        }

    return {
        "pdk": {"variant": _VARIANT, "root": str(pdk_root)},
        "blocks": [
            {
                "id": "p",
                "cell": {
                    "gds_path": pins,
                    "cell_name": "pins",
                    "bbox_um": {"x0": 0.0, "y0": 0.0, "x1": 6.0, "y1": 6.0},
                    "ports": [
                        port(f"{net}{index}", x_um, direction, y, layer, width)
                        for net, _role, y, layer, width in _MIXED_NETS
                        for index, x_um, direction in ((1, 1.0, 0), (2, 5.0, 180))
                    ],
                },
            }
        ],
        "placement": {
            "strategy": "explicit",
            "order": ["p"],
            "origins_um": {"p": {"x": 0.0, "y": 0.0}},
        },
        "connectivity": [
            {
                "net": net,
                "pins": [
                    {"block": "p", "port": f"{net}1"},
                    {"block": "p", "port": f"{net}2"},
                ],
                "layer_role": role,
            }
            for net, role, _y, _layer, _width in _MIXED_NETS
        ],
        "routing": {"layer_role": "metal3", "width_um": 0.300, "minimal_ladder": True},
        "options": {"cell_name": "top", "output": pins.rsplit("/", 1)[0] + "/top.gds"},
    }
