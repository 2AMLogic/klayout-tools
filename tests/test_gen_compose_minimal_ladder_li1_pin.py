"""The issue's minimum-pitch li1 pin, end to end: draw -> gen-compose -> drc
(issue #9526).

``routing.minimal_ladder`` now sizes the terminal pad on the port's own
layer (the floor, the marking and each consumer's unit coverage is in
``test_gen_compose_minimal_ladder_port_pad.py``). The pin is a 0.17um li1
wire with another net's li1 wire one deck-minimum away: the 0.42um baseline
pad on it broke ``li1.space.1`` while the leg still reported ``routed:
true``, and the ``ports_from_labels`` access search, measuring the same
pad, refused the pin. These tests run the reproduction through the real
``draw()``, ``compose()`` and ``run_drc()`` entry points.
"""

import hashlib

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.draw import REQUEST_SCHEMA as _DRAW_SCHEMA
from klayout_tools.draw import draw
from klayout_tools.drc import run_drc
from klayout_tools.gen_compose import GenComposeError, compose
from klayout_tools.gen_compose_base import _VIA_LANDING_SIZE_UM as _BASELINE
from test_gen_compose import pdk_root as pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_VARIANT = "sky130A"
_LI1 = (67, 20)
_MCON = (67, 44)
_MET1 = (68, 20)
_VIA1 = (68, 44)
_MET2 = (69, 20)
_DBU = 0.001


def _side(box):
    return box[2] - box[0]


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


def _compose(pdk_root, work, routing, access=None, q_gap_um=0.17, gds=None):
    """The issue's step 2: two instances 3um apart, net ``N`` a.P -- b.P."""
    work.mkdir(parents=True, exist_ok=True)
    gds = _pin_gds(work, q_gap_um) if gds is None else gds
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


def _mcon_pin_gds(work, *, with_mcon=True, li1_x1=0.70, met1_x1=0.75, extra=()):
    output = str(work / "mcon_pin.gds")
    shapes = [
        {"layer": [67, 20], "rect_um": [0.30, 0.30, li1_x1, 0.70]},
        {"layer": [68, 20], "rect_um": [0.25, 0.25, met1_x1, 0.75]},
        *extra,
    ]
    if with_mcon:
        shapes.append({"layer": [67, 44], "rect_um": [0.415, 0.415, 0.585, 0.585]})
    draw(
        {
            "schema": _DRAW_SCHEMA,
            "params": {
                "shapes": shapes,
                "labels": [{"layer": [67, 5], "text": "P", "at_um": [0.50, 0.50]}],
            },
            "options": {"cell_name": "pin", "output": output},
        }
    )
    return output


def _compose_mcon_pin(
    pdk_root, work, *, up_to, with_mcon=True, li1_x1=0.70, met1_x1=0.75, extra=()
):
    work.mkdir(parents=True, exist_ok=True)
    gds = _mcon_pin_gds(
        work, with_mcon=with_mcon, li1_x1=li1_x1, met1_x1=met1_x1, extra=extra
    )
    routing = {"layer_role": up_to, "width_um": 0.3, "minimal_ladder": True}
    return _compose(pdk_root, work, routing, {"up_to": up_to}, gds=gds)


def test_existing_mcon_pin_starts_on_connected_met1_for_metal3(pdk_root, tmp_path):
    report, gds = _compose_mcon_pin(pdk_root, tmp_path / "m3", up_to="metal3")
    assert _routed(report) == [("N", True, True)]
    for block in report["blocks"]:
        derived = block["derived_ports"][0]
        assert derived["layer"] == {"layer": 68, "datatype": 20}
        landing = derived["landing"]
        assert landing["layer"] == {"layer": 68, "datatype": 20}
        assert landing["up_to"] == "metal3"
        assert landing["via_count"] == 1
        assert landing["pad_sides_um"] == {
            "68/20": pytest.approx(0.32),
            "69/20": pytest.approx(_BASELINE),
        }
    boxes = _top_boxes(gds)
    top_layers = {layer for layer, _, _ in boxes}
    assert _MCON not in top_layers
    assert _LI1 not in top_layers
    via1_boxes = [
        b for (layer, _, _), bs in boxes.items() if layer == _VIA1 for b in bs
    ]
    assert len(via1_boxes) == 2
    for block in report["blocks"]:
        lx = block["derived_ports"][0]["landing"]["x_composed_um"]
        ly = block["derived_ports"][0]["landing"]["y_composed_um"]
        (met1_pad,) = boxes[(_MET1, round(lx, 3), round(ly, 3))]
        (met2_pad,) = boxes[(_MET2, round(lx, 3), round(ly, 3))]
        assert _side(met1_pad) == pytest.approx(0.32)
        assert _side(met2_pad) == pytest.approx(_BASELINE)
    drc = _drc(gds)
    assert drc["status"] == "clean", drc["violations"]
    assert drc["violation_count"] == 0


def test_overlapping_separate_net_met1_is_not_used_and_label_layer_wins(
    pdk_root, tmp_path
):
    with pytest.raises(GenComposeError, match="no legal landing for port 'P'"):
        _compose_mcon_pin(
            pdk_root, tmp_path / "separate", up_to="metal3", with_mcon=False
        )
    report, gds = _compose_mcon_pin(
        pdk_root, tmp_path / "precedence", up_to="metal3", li1_x1=1.50, met1_x1=1.55
    )
    assert _routed(report) == [("N", True, True)]
    for block in report["blocks"]:
        derived = block["derived_ports"][0]
        assert derived["layer"] == {"layer": 67, "datatype": 20}
        landing = derived["landing"]
        assert landing["layer"] == {"layer": 67, "datatype": 20}
        assert landing["via_count"] == 2
        assert set(landing["pad_sides_um"]) == {"67/20", "68/20", "69/20"}
    drc = _drc(gds)
    assert drc["status"] == "clean", drc["violations"]


def test_existing_mcon_pin_lands_with_zero_cuts_when_met1_is_target(pdk_root, tmp_path):
    report, gds = _compose_mcon_pin(pdk_root, tmp_path / "m2", up_to="metal2")
    assert _routed(report) == [("N", True, True)]
    for block in report["blocks"]:
        derived = block["derived_ports"][0]
        assert derived["layer"] == {"layer": 68, "datatype": 20}
        landing = derived["landing"]
        assert landing["layer"] == {"layer": 68, "datatype": 20}
        assert landing["up_to"] == "metal2"
        assert landing["via_count"] == 0
        assert landing["pad_sides_um"] == {"68/20": 0.0}
    boxes = _top_boxes(gds)
    top_layers = {layer for layer, _, _ in boxes}
    assert _MCON not in top_layers
    assert _LI1 not in top_layers
    drc = _drc(gds)
    assert drc["status"] == "clean", drc["violations"]
    assert drc["violation_count"] == 0


def test_higher_layer_failure_reports_both_layers_and_climbs_to_met2(
    pdk_root, tmp_path
):
    met2_box = {"layer": [69, 20], "rect_um": [0.25, 0.25, 0.75, 0.75]}
    with pytest.raises(GenComposeError, match=r"67/20.*higher layer 68/20"):
        _compose_mcon_pin(
            pdk_root, tmp_path / "blocked", up_to="metal3", extra=[met2_box]
        )
    via1_box = {"layer": [68, 44], "rect_um": [0.425, 0.425, 0.575, 0.575]}
    report, _gds = _compose_mcon_pin(
        pdk_root, tmp_path / "climb", up_to="metal3", extra=[via1_box, met2_box]
    )
    for block in report["blocks"]:
        derived = block["derived_ports"][0]
        assert derived["layer"] == {"layer": 69, "datatype": 20}
        assert derived["landing"]["via_count"] == 0
        assert derived["landing"]["pad_sides_um"] == {"69/20": 0.0}
