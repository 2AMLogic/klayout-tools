"""Landing a MiM `cap_array`'s met3/met4 terminals on the base li1 routing
plane through `klt gen-compose`'s own multi-level via ladder (#5556).

`klt gen cap_array` reports `C<i>_BOT` on the bottom-plate conductor (sky130
met3) and `C<i>_TOP` on the top-plate landing metal (met4), while every
sibling analog generator reports its terminals on li1 -- so a composed block
mixing a capacitor with any of them has its routing split across two layer
stacks. That split needs no hand-built riser and no new generator parameter:
`routing.layer_role: "metal"` plus one `connectivity[]` net draws the whole
ladder (#1567) down to li1. These tests pin that path, which
`docs/cli/gen.md` section `cap_array` ("Landing a terminal on another routing
level") now points callers at.

They also pin #8616: `C<i>_BOT`/`C_BOT` is inset into the bottom plate's left
margin (not on its edge) so the ladder's met3 landing pad stays inside the
plate -- the PDK's own `sky130A.lydrc` splits a pad straddling the edge off
as `non_huge_m3` touching `huge_m3` and flags it `m3.3ab` -- and `gen-compose`
inserts each identical landing-pad box once, however many hops or legs share
it.
"""

import klayout.db as kdb
import pytest

from helpers.drc_verdicts import assert_transcribed_rules_pass
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import extract
from klayout_tools.drc import run_drc
from klayout_tools.gen_compose import compose
from test_gen_compose import _gen_block, _gen_block_variant, _make_install
from test_gen_compose import pdk_root as pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")

#: sky130's MiM bottom-plate conductor (`met3.drawing`): the layer
#: `C<i>_BOT`/`C_BOT` are reported on and the one a via ladder's last hop
#: lands its pad on (#8616).
_MET3 = (70, 20)

#: Per `cap_array` terminal: the (layer, datatype) `klt gen` reports it on,
#: the `sky130_fd_pr__model__cap_mim` device terminal it *is*, that terminal's
#: opposite plate, and the via/metal layers a base-`"metal"` (li1) backbone
#: must ladder through to reach it. The device-terminal mapping follows the
#: curated deck's own LVS provenance (`{"P1" => met3_con, "P2" => capm}`):
#: `a` is the met3 bottom plate, `b` the `capm` top plate.
_CAP_LADDER_TERMINALS = {
    "C0_BOT": {
        "layer": (70, 20),  # met3.drawing -- the bottom-plate conductor
        "device_terminal": "a",
        "other_terminal": "b",
        # li1 -> met1 -> met2 -> met3: mcon, via1, via2.
        "vias": {(67, 44), (68, 44), (69, 44)},
        "metals": {(67, 20), (68, 20), (69, 20), (70, 20)},
    },
    "C0_TOP": {
        "layer": (71, 20),  # met4.drawing -- the top-plate landing/escape pad
        "device_terminal": "b",
        "other_terminal": "a",
        # One hop further: mcon, via1, via2, via3.
        "vias": {(67, 44), (68, 44), (69, 44), (70, 44)},
        "metals": {(67, 20), (68, 20), (69, 20), (70, 20), (71, 20)},
    },
}


def _top_cell_layers(output, cell_name):
    """(layer, datatype) -> shape count for shapes drawn **directly** in the
    composed top cell -- i.e. the routing this verb drew, excluding every
    placed block's own geometry (a recursive walk would fold that in, and
    `cap_array` draws some of the same via layers itself)."""
    layout = kdb.Layout()
    layout.read(str(output))
    top = layout.cell(cell_name)
    found = {}
    for layer_index in layout.layer_indexes():
        info = layout.get_info(layer_index)
        count = len(list(top.shapes(layer_index).each()))
        if count:
            found[(info.layer, info.datatype)] = count
    return found


def _read_top(output, cell_name):
    """``(layout, top_cell)`` for a written GDS (#8616 geometry probes)."""
    layout = kdb.Layout()
    layout.read(str(output))
    return layout, layout.cell(cell_name)


def _top_cell_boxes(layout, top, layer):
    """Bounding boxes of every non-text shape drawn **directly** in ``top``
    on ``layer`` -- one entry per inserted shape, so identical duplicates
    stay visible (``_top_cell_layers`` only counts per layer)."""
    return [
        shape.bbox()
        for shape in top.shapes(layout.layer(*layer)).each()
        if not shape.is_text()
    ]


def _placed_pin_um(layout, top, instance_prefix, xy_um):
    """Where a block-local point ``xy_um`` (um) ends up in ``top``'s frame
    under the transform of the first top-level instance named
    ``instance_prefix*`` -- a port's reported position once placed."""
    point = kdb.Point(*(int(round(v / layout.dbu)) for v in xy_um))
    for inst in top.each_inst():
        if inst.cell.name.startswith(instance_prefix):
            moved = inst.trans * point
            return (moved.x * layout.dbu, moved.y * layout.dbu)
    raise AssertionError(f"no instance named {instance_prefix}* in {top.name}")


def _boxes_containing(layout, top, layer, xy_um):
    """``_top_cell_boxes`` entries on ``layer`` whose box contains the point
    ``xy_um`` (um, top frame) -- the landing pads a via ladder drew at a pin
    reported at that position."""
    point = kdb.Point(*(int(round(v / layout.dbu)) for v in xy_um))
    return [box for box in _top_cell_boxes(layout, top, layer) if box.contains(point)]


def _placed_block_boxes(layout, top, instance_prefix, layer):
    """Bounding boxes (top frame) of every non-text shape on ``layer`` drawn
    anywhere below the top-level instances whose cell name starts with
    ``instance_prefix`` (``""``: all of them) -- a placed block's own
    geometry, with its orientation and offset applied, excluding anything
    drawn in ``top`` itself (i.e. the routing)."""
    layer_index = layout.layer(*layer)
    boxes = []
    for inst in top.each_inst():
        if not inst.cell.name.startswith(instance_prefix):
            continue
        it = inst.cell.begin_shapes_rec(layer_index)
        while not it.at_end():
            shape = it.shape()
            if not shape.is_text():
                boxes.append(
                    shape.bbox().transformed(it.trans()).transformed(inst.trans)
                )
            it.next()
    return boxes


def _assert_pad_inside_plate(pad, plate):
    """The landing pad lies wholly within the bottom plate: zero area of
    met3 outside it, so no `non_huge` sliver for `sky130A.lydrc`'s `m3.3ab`
    to find (#8616)."""
    assert pad.inside(plate), (pad, plate)
    assert (kdb.Region(pad) - kdb.Region(plate)).is_empty(), (pad, plate)


def _cap_ladder_request(tmp_path, pdk_root, terminal, cell_name):
    """The docs' own worked request (`docs/cli/gen.md` section `cap_array`):
    an li1-terminal `mos_array` plus a one-unit sky130 MiM `cap_array`, with
    one `connectivity[]` net tying the transistor's li1 drain pad to the
    named capacitor terminal on the base `"metal"` role.

    Placement is `"explicit"` at a 10um gap rather than a tight row so the
    backbone's midpoint jog lands in the channel *between* the two blocks:
    `C0_BOT` faces 180deg and `C0_TOP` 90deg, so a neighbour crowded up
    against the capacitor is rejected for routing topology (approaching a pin
    from behind / threading the neighbour's own drawn metal), which would be
    a placement failure rather than the layer-stack question under test.
    """
    caps = _gen_block(
        tmp_path,
        pdk_root,
        "cap_array",
        f"{cell_name}_caps",
        num=1,
        plate_w_um=7.07,
        plate_h_um=7.07,
    )
    mos = _gen_block(tmp_path, pdk_root, "mos_array", f"{cell_name}_mos")
    output = tmp_path / f"{cell_name}.gds"
    request = {
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "blocks": [
            {"id": "mos", "generator_report": mos},
            {"id": "caps", "generator_report": caps},
        ],
        "placement": {
            "strategy": "explicit",
            "order": ["mos", "caps"],
            "origins_um": {"mos": {"x": 0.0, "y": 0.0}, "caps": {"x": 10.0, "y": 0.0}},
        },
        "connectivity": [
            {
                "net": "CTERM",
                "pins": [
                    {"block": "mos", "port": "U0_D"},
                    {"block": "caps", "port": terminal},
                ],
            }
        ],
        "routing": {"layer_role": "metal", "width_um": 0.42},
        "options": {"cell_name": cell_name, "output": str(output)},
    }
    return request, output, caps, mos


@pytest.mark.parametrize("terminal", sorted(_CAP_LADDER_TERMINALS))
def test_compose_lands_cap_array_terminal_on_li1_via_ladder(
    tmp_path, pdk_root, terminal
):
    """#5556: a `cap_array` terminal sits on the MiM stack's own levels
    (met3/met4) while every sibling analog generator reports its ports on
    li1 -- but that layer split needs no hand-built riser and no new
    generator parameter: `routing.layer_role: "metal"` plus one
    `connectivity[]` net draws the whole ladder down to li1."""
    expected = _CAP_LADDER_TERMINALS[terminal]
    request, output, caps, mos = _cap_ladder_request(
        tmp_path, pdk_root, terminal, f"cap_ladder_{terminal.lower()}"
    )

    # The premise the issue reports: the capacitor terminal really is on the
    # MiM stack's own metal, not on the li1 plane the neighbour's port uses.
    cap_port = next(p for p in caps["ports"] if p["name"] == terminal)
    assert (cap_port["layer"]["layer"], cap_port["layer"]["datatype"]) == expected[
        "layer"
    ]
    mos_port = next(p for p in mos["ports"] if p["name"] == "U0_D")
    assert (mos_port["layer"]["layer"], mos_port["layer"]["datatype"]) == (67, 20)

    report = compose(request)

    # 1. The net routes, and the drop really lands on the capacitor block
    #    (`landed_on_block`) rather than stopping in free space.
    assert report["unrouted_nets"] == []
    net = report["nets"][0]
    assert net["status"] == "routed"
    assert net["landed_on_block"] is True
    assert [leg["landed_on_block"] for leg in net["legs"]] == [True]
    assert all(leg["routed"] is True for leg in net["legs"])

    # 2. The full ladder is drawn -- one via per hop and a landing pad on
    #    every level in between, in the composed top cell itself.
    drawn = _top_cell_layers(output, request["options"]["cell_name"])
    assert expected["vias"] <= set(drawn), drawn
    assert expected["metals"] <= set(drawn), drawn

    # 3. The composed stream passes every transcribed rule -- the
    #    met3/met4 minimum-*area* rules the issue calls out as the binding
    #    ones for these pads (`m3.6`/`m4.6`) included. (`clean_partial`, not
    #    `clean`: the MiM plates' own rule family is unmodeled, #10032.)
    drc_report = run_drc(str(output), "sky130")
    assert_transcribed_rules_pass(drc_report)
    assert drc_report["violation_count"] == 0

    # 4. ...and it is electrically connected, not merely clean: the issue's
    #    own failure mode is "a riser that misses the plate still produces a
    #    stream that passes DRC, and only shows up as an extra dangling node
    #    in the extracted netlist". So extract the composed layout and
    #    require the transistor's li1 drain and the MiM capacitor's named
    #    plate to come back as *one* node -- device terminal to device
    #    terminal, not a label match.
    extracted = extract.run_extract(
        str(output), "sky130", top=request["options"]["cell_name"]
    )
    caps_extracted = [
        d for d in extracted["devices"] if d["class"] == "sky130_fd_pr__model__cap_mim"
    ]
    assert len(caps_extracted) == 1, extracted["devices"]
    cap_device = caps_extracted[0]
    nfets = [d for d in extracted["devices"] if d["class"] == "nfet"]
    drain_nets = {d["nets"]["d"] for d in nfets}
    terminal_net = cap_device["nets"][expected["device_terminal"]]
    assert terminal_net in drain_nets, (cap_device, nfets)
    # The label rode the net through the ladder too, so the node is the
    # caller's own `connectivity[].net` name rather than an anonymous one.
    assert terminal_net == "CTERM"
    # The opposite plate stays its own, distinct node -- the ladder connected
    # one terminal, it did not merge the two plates.
    assert cap_device["nets"][expected["other_terminal"]] != terminal_net


#: Every supported MiM family and the `C<i>_BOT`/`C_BOT` x offset #8616
#: requires: half the bottom plate's left margin
#: (`max(CAP_BOTTOM_PLATE_MARGIN_UM, cap_bottom_plate_margin_min_um)`),
#: which clears the family's own via-drop landing-pad half-width -- sky130
#: met3 0.245um < 0.25um, sg13g2 Metal5 and gf180mcu Metal4 0.21um < 0.30um
#: / 0.53um. The param sets cover every path that reports a bottom-plate
#: port: one unit, several independent units (`C<i>_BOT` per unit) and the
#: shared bank (`C_BOT`, sky130 only -- the generator rejects
#: `connect="parallel"` on the other families as unverified).
_BOT_INSET_CASES = [
    pytest.param("sky130A", 0.25, {"num": 1}, id="sky130-one-unit"),
    pytest.param("sky130A", 0.25, {"num": 2}, id="sky130-two-units"),
    pytest.param(
        "sky130A", 0.25, {"connect": "parallel", "num": 3}, id="sky130-parallel"
    ),
    pytest.param("ihp-sg13g2", 0.30, {"num": 1}, id="sg13g2-one-unit"),
    pytest.param("ihp-sg13g2", 0.30, {"num": 2}, id="sg13g2-two-units"),
    pytest.param("gf180mcuD", 0.53, {"num": 1}, id="gf180mcu-one-unit"),
    pytest.param("gf180mcuD", 0.53, {"num": 2}, id="gf180mcu-two-units"),
]


@pytest.mark.parametrize("variant,inset_um,params", _BOT_INSET_CASES)
def test_cap_array_bot_port_is_inset_into_the_bottom_plate_margin(
    tmp_path, variant, inset_um, params
):
    """#8616: `C<i>_BOT`/`C_BOT` sits `margin / 2` inside the bottom plate's
    left edge -- not on the edge itself -- still facing west.

    On the edge, `gen-compose`'s via-drop landing pad (centred on the port)
    straddled the plate's edge, and the PDK's `sky130A.lydrc` reports the
    outside half as `m3.3ab`. The inset is checked against the *drawn*
    bottom plates rather than a hard-coded unit pitch, so every unit's own
    port is measured from its own plate's left edge on every family.
    """
    root = tmp_path / "pdk_install"
    _make_install(root, variant)
    cell_name = "caps_inset"
    report = _gen_block_variant(
        tmp_path, root, variant, "cap_array", cell_name, **params
    )

    bot_ports = [p for p in report["ports"] if p["name"].endswith("_BOT")]
    assert len(bot_ports) == (
        1 if params.get("connect") == "parallel" else params["num"]
    )
    assert all(p["direction_deg"] == 180 for p in bot_ports), bot_ports

    layout, top = _read_top(report["gds_path"], cell_name)
    layer = (bot_ports[0]["layer"]["layer"], bot_ports[0]["layer"]["datatype"])
    plates = _placed_block_boxes(layout, top, "", layer)
    assert len(plates) == len(bot_ports), plates
    for port in bot_ports:
        point = kdb.Point(
            int(round(port["x_um"] / layout.dbu)), int(round(port["y_um"] / layout.dbu))
        )
        (plate,) = [box for box in plates if box.contains(point)]
        assert port["x_um"] == pytest.approx(plate.left * layout.dbu + inset_um), (
            port,
            plate,
        )
    # The first unit's / the bank's own left edge is the cell origin, so its
    # port is at exactly the family's `margin / 2`.
    assert bot_ports[0]["x_um"] == pytest.approx(inset_um)


def test_composed_c0_bot_landing_pad_sits_inside_the_bottom_plate(tmp_path, pdk_root):
    """#8616: the ladder's met3 landing pad at `C0_BOT` is wholly inside the
    placed capacitor's met3 bottom plate, and exactly one is drawn.

    Pre-fix, the pad was centred on the plate's left edge (0.245um of it
    outside) and drawn twice; `klt drc --deck sky130` called it clean while
    the PDK's own `sky130A.lydrc` flagged the outside half `m3.3ab`.
    """
    request, output, caps, _ = _cap_ladder_request(
        tmp_path, pdk_root, "C0_BOT", "cap_ladder_c0_bot"
    )
    assert compose(request)["unrouted_nets"] == []

    layout, top = _read_top(output, request["options"]["cell_name"])
    port = next(p for p in caps["ports"] if p["name"] == "C0_BOT")
    pin_xy = _placed_pin_um(layout, top, "caps__", (port["x_um"], port["y_um"]))
    (plate,) = _placed_block_boxes(layout, top, "caps__", _MET3)
    pads = _boxes_containing(layout, top, _MET3, pin_xy)
    assert len(pads) == 1, pads
    _assert_pad_inside_plate(pads[0], plate)


@pytest.mark.parametrize("terminal", sorted(_CAP_LADDER_TERMINALS))
def test_composed_ladder_inserts_each_landing_pad_once(tmp_path, pdk_root, terminal):
    """#8616: identical landing-pad boxes are inserted once, not once per
    neighbouring hop or per leg sharing the pin.

    The ladder's intermediate levels are landed by two neighbouring hops
    each, and every one of them drew the same box again -- two identical
    copies per intermediate pad in this single-leg case, and up to six in
    the mixed block (`test_layout_plan_mixed_sky130_block.py`). The li1
    backbone itself is excluded: it legitimately carries the route's own
    `kdb.Path` alongside its landing pad.
    """
    expected = _CAP_LADDER_TERMINALS[terminal]
    request, output, caps, _ = _cap_ladder_request(
        tmp_path, pdk_root, terminal, f"cap_ladder_once_{terminal.lower()}"
    )
    assert compose(request)["unrouted_nets"] == []

    layout, top = _read_top(output, request["options"]["cell_name"])
    for layer in expected["metals"] - {(67, 20)}:
        boxes = _top_cell_boxes(layout, top, layer)
        assert len(boxes) == len(set(boxes)), (layer, boxes)

    # The pin's own landing pad on its own layer, counted at the pin.
    pin = next(p for p in caps["ports"] if p["name"] == terminal)
    pin_xy = _placed_pin_um(layout, top, "caps__", (pin["x_um"], pin["y_um"]))
    pin_layer = expected["layer"]
    assert len(_boxes_containing(layout, top, pin_layer, pin_xy)) == 1
    # ...and the met3 pad a ladder through met3 draws at that same pin,
    # whether met3 is the pin's own level (`C0_BOT`) or the last intermediate
    # one below a met4 pin (`C0_TOP`).
    assert len(_boxes_containing(layout, top, _MET3, pin_xy)) == 1


#: Orientations that move `C0_BOT` off the plate's west edge: `mirror_x`
#: flips the port onto the plate's right edge (still facing out, now east);
#: `rotate_180` does the same and turns the cell upside down. Either way the
#: port stays inside the plate's margin and the neighbour must sit east.
_ORIENTED_CAP_ORIENTATIONS = ["mirror_x", "rotate_180"]


@pytest.mark.parametrize("orientation", _ORIENTED_CAP_ORIENTATIONS)
def test_composed_c0_bot_landing_pad_stays_inside_the_plate_when_oriented(
    tmp_path, pdk_root, orientation
):
    """#8616 edge case: an oriented `cap_array` keeps the landing pad inside
    the bottom plate -- the inset is a property of the port, not of the
    cell's absolute orientation."""
    caps = _gen_block(
        tmp_path,
        pdk_root,
        "cap_array",
        "cap_oriented_caps",
        num=1,
        plate_w_um=7.07,
        plate_h_um=7.07,
    )
    mos = _gen_block(tmp_path, pdk_root, "mos_array", "cap_oriented_mos")
    bbox = caps["bbox_um"]
    gap = 10.0
    request = {
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "blocks": [
            {"id": "mos", "generator_report": mos},
            {"id": "caps", "generator_report": caps, "orientation": orientation},
        ],
        "placement": {
            "strategy": "explicit",
            "order": ["caps", "mos"],
            "origins_um": {
                "caps": {"x": 0.0, "y": 0.0},
                "mos": {"x": (bbox["x1"] - bbox["x0"]) + gap, "y": 0.0},
            },
        },
        "connectivity": [
            {
                "net": "CTERM",
                "pins": [
                    {"block": "mos", "port": "U0_D"},
                    {"block": "caps", "port": "C0_BOT"},
                ],
            }
        ],
        "routing": {"layer_role": "metal", "width_um": 0.42},
        "options": {
            "cell_name": "cap_oriented",
            "output": str(tmp_path / "cap_oriented.gds"),
        },
    }
    assert compose(request)["unrouted_nets"] == []

    layout, top = _read_top(request["options"]["output"], "cap_oriented")
    port = next(p for p in caps["ports"] if p["name"] == "C0_BOT")
    pin_xy = _placed_pin_um(layout, top, "caps__", (port["x_um"], port["y_um"]))
    (plate,) = _placed_block_boxes(layout, top, "caps__", _MET3)
    pads = _boxes_containing(layout, top, _MET3, pin_xy)
    assert len(pads) == 1, pads
    _assert_pad_inside_plate(pads[0], plate)
