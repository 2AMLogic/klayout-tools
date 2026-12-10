"""Route metal vs the declared nets inside a placed block (issue #9621).

The #9605 backstop (``test_gen_compose_net_contact.py``) compares route metal
with route metal. A leg that runs over a block's own strap of another net is no
other net's route, so it composed ``routed: true`` with an empty ``warnings[]``
while ``klt extract`` read two net labels on one node. These tests drive the
new pass two ways: through ``compose()`` with the issue's real nested blocks
(checked against ``klt extract``, the oracle for "is it a short"), and directly
on :func:`interior_contact_warnings` with a hand-built block, one decision rule
per test.
"""

from __future__ import annotations

import re

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import gen_compose_block_interiors as block_interiors
from klayout_tools.extract import run_extract
from klayout_tools.gen_compose import compose
from klayout_tools.gen_compose_base import _apply_orientation_um
from klayout_tools.gen_compose_block_interiors import (
    BlockInteriors,
    interior_contact_warnings,
)
from klayout_tools.gen_compose_net_contact import net_contact_warnings
from test_gen_compose import _gen_block
from test_gen_compose import pdk_root as pdk_root
from test_gen_compose_net_contact import DBU, SKY_M1, _pins, _regions_for, _route

pytestmark = pytest.mark.usefixtures("pdk_isolation")

LI1 = (67, 20)

# --- compose(): the issue's reproduction ---------------------------------- #

_MOS = {
    "w_um": 2,
    "l_um": 0.15,
    "rows": 1,
    "cols": 2,
    "dummy": 0,
    "add_guard_ring": True,
}
_SUPPLY_ROUTING = {
    "layer_role": "metal2",
    "width_um": 0.3,
    "cross_block_layer_role": "metal3",
}
# Routing role `metal3` is sky130's met2 plane (`metal` is li1, `metal2` met1).
SKY_MET2_TEXT = "69/20"

# (placement order, the pfet port the block exposes as VDD). The issue's m1 has
# its VDD tap-ring pin facing east with the nfet (GND) strap east of it; its m2
# has the nfet strap west of the pfet's U0_S, i.e. between the two blocks.
ISSUE_M1 = (["pa", "na"], "TAP_E")
ISSUE_M2 = (["na", "pa"], "U0_S")


def _supply_pins(block):
    """Every source and tap-ring port of a ``mos_array`` as one net's pins."""
    ports = ["U0_S", "U1_S", "TAP_N", "TAP_S", "TAP_E", "TAP_W"]
    return [{"block": block, "port": port} for port in ports]


def _supply_block(tmp_path, pdk_root, name, order, vdd_port):
    """One nested block (the issue's ``m1``/``m2``): an nfet and a pfet
    ``mos_array`` in ``order``, each supply net routed inside it, VDD exposed
    on the pfet's ``vdd_port`` and GND on the nfet's ``U0_S``."""
    na = _gen_block(tmp_path, pdk_root, "mos_array", "na", flavor="nfet", **_MOS)
    pa = _gen_block(tmp_path, pdk_root, "mos_array", "pa", flavor="pfet", **_MOS)
    width = na["bbox_um"]["x1"] - na["bbox_um"]["x0"]
    origins = {order[0]: {"x": 0.0, "y": 0.0}, order[1]: {"x": width + 3.0, "y": 0.0}}
    return compose(
        {
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "blocks": [
                {"id": "na", "generator_report": na},
                {"id": "pa", "generator_report": pa},
            ],
            "placement": {
                "strategy": "explicit",
                "order": order,
                "origins_um": origins,
            },
            "options": {"cell_name": name, "output": str(tmp_path / f"{name}.gds")},
            "routing": _SUPPLY_ROUTING,
            "connectivity": [
                {"net": "VDD", "layer_role": "metal3", "pins": _supply_pins("pa")},
                {"net": "GND", "layer_role": "metal3", "pins": _supply_pins("na")},
            ],
            "pins": [
                {"net": "VDD", "block": "pa", "port": vdd_port},
                {"net": "GND", "block": "na", "port": "U0_S"},
            ],
        }
    )


def _strip_text_shapes(gds_path):
    """Rewrite ``gds_path`` without a single text shape, on any layer or cell.

    The geometry and the report's declared ``ports[]`` are untouched: only the
    drawn net labels go, so nothing but the ports can name a net inside it."""
    layout = kdb.Layout()
    layout.read(str(gds_path))
    for cell in layout.each_cell():
        for layer in layout.layer_indexes():
            shapes = cell.shapes(layer)
            for text in list(shapes.each(kdb.Shapes.STexts)):
                shapes.erase(text)
    layout.write(str(gds_path))


def _top_supply_compose(
    tmp_path,
    pdk_root,
    *,
    m1=ISSUE_M1,
    m2=ISSUE_M2,
    m1_x=0.0,
    m2_x=60.0,
    flip_m2=None,
    strip_labels=False,
):
    """The top compose: one VDD net between the nested blocks ``m1`` and ``m2``.

    ``strip_labels`` removes every text shape from the nested blocks' streams
    before the top compose reads them (#9634), so the #9620 pass cannot name a
    strap through "a text label inside the block" and only the #9621 pass's
    extraction from a declared port can."""
    m2_report = _supply_block(tmp_path, pdk_root, "m2", *m2)
    m1_report = _supply_block(tmp_path, pdk_root, "m1", *m1)
    if strip_labels:
        for nested in (m1_report, m2_report):
            _strip_text_shapes(nested["gds_path"])
    m2_entry = {"id": "m2", "generator_report": m2_report}
    if flip_m2:
        m2_entry["orientation"] = flip_m2
    report = compose(
        {
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "blocks": [
                {"id": "m1", "generator_report": m1_report},
                m2_entry,
            ],
            "placement": {
                "strategy": "explicit",
                "order": ["m1", "m2"],
                "origins_um": {
                    "m1": {"x": m1_x, "y": 0.0},
                    "m2": {"x": m2_x, "y": 0.0},
                },
            },
            "options": {"cell_name": "top", "output": str(tmp_path / "top.gds")},
            "routing": _SUPPLY_ROUTING,
            "connectivity": [
                {
                    "net": "VDD",
                    "layer_role": "metal3",
                    "pins": [
                        {"block": "m1", "port": "VDD"},
                        {"block": "m2", "port": "VDD"},
                    ],
                }
            ],
        }
    )
    return report


def _merged_labels(tmp_path):
    """What `klt extract` reads off the composed `top.gds`: the oracle."""
    report = run_extract(
        str(tmp_path / "top.gds"),
        "sky130",
        output=str(tmp_path / "top.spice"),
        top="top",
    )
    return [entry["net"] for entry in report["merged_net_labels"]]


def _site(warning):
    found = re.search(r"near \(([-\d.]+), ([-\d.]+)\) um", warning)
    assert found, warning
    return float(found.group(1)), float(found.group(2))


def test_compose_warns_for_each_block_whose_other_supply_strap_a_leg_runs_over(
    tmp_path, pdk_root
):
    report = _top_supply_compose(tmp_path, pdk_root)

    # The silent part of the short: the leg is reported fully routed.
    assert [(net["net"], net["routed"]) for net in report["nets"]] == [("VDD", True)]
    m1_warning, m2_warning = report["warnings"]
    for warning, block in ((m1_warning, "m1"), (m2_warning, "m2")):
        assert "net 'VDD'" in warning and f"block '{block}'" in warning
        assert "net 'GND'" in warning and SKY_MET2_TEXT in warning
    # Each site is on that block's GND strap (composed frame, y 0.79..1.57).
    assert 6.9 <= _site(m1_warning)[0] <= 11.62
    assert 58.93 <= _site(m2_warning)[0] <= 63.65
    # And it is the short `klt extract` reads, so the warning is not noise.
    assert _merged_labels(tmp_path) == ["GND|VDD"]


def test_compose_names_the_strap_from_a_declared_port_when_no_label_can(
    tmp_path, pdk_root
):
    # The three compose() tests here once told the #9621 pass from its absence;
    # since #9628 the #9620 pass names these same straps from a text label
    # inside the block, so they pass with this pass deleted. With every text
    # shape stripped from the nested blocks, only extraction from a declared
    # port can name the strap: this is the compose-level test that fails if the
    # #9621 pass does (#9634).
    report = _top_supply_compose(tmp_path, pdk_root, strip_labels=True)

    assert [(net["net"], net["routed"]) for net in report["nets"]] == [("VDD", True)]
    m1_warning, m2_warning = report["warnings"]
    for warning, block in ((m1_warning, "m1"), (m2_warning, "m2")):
        assert "net 'VDD'" in warning and f"block '{block}'" in warning
        assert "net 'GND'" in warning and SKY_MET2_TEXT in warning
        # This pass's own wording, not #9620's "carries net 'GND' (a text label
        # inside the block, ...)": nothing else could have named the strap.
        assert "the block's own net 'GND', which 'VDD' does not name" in warning
    assert 6.9 <= _site(m1_warning)[0] <= 11.62
    assert 58.93 <= _site(m2_warning)[0] <= 63.65
    # No `_merged_labels()` oracle here, by construction: `klt extract` reads a
    # short as two net labels on one node, and the composed `top.gds` keeps only
    # its own `VDD` text once the blocks' `GND` text is gone, so it reads
    # nothing. That blind spot is what this pass covers. The geometry is the
    # one the unstripped test above checks against `klt extract`.


def test_compose_stays_quiet_when_the_leg_meets_only_its_own_net(tmp_path, pdk_root):
    # Same two blocks, but each exposes VDD on the side facing the other, so
    # nothing of GND lies between them: a clean composition gains no warning.
    report = _top_supply_compose(
        tmp_path, pdk_root, m1=(["na", "pa"], "TAP_E"), m2=(["pa", "na"], "TAP_W")
    )

    assert [(net["net"], net["routed"]) for net in report["nets"]] == [("VDD", True)]
    assert report["warnings"] == []
    assert _merged_labels(tmp_path) == []


def test_compose_warns_for_a_mirrored_block_in_the_composed_frame(tmp_path, pdk_root):
    # mirror_x puts m2's GND strap east of its VDD pin; m1 sits east of m2 with
    # its own VDD pin facing m2, so the leg crosses m2's mirrored GND strap and
    # m1's interior is untouched. m2's strap is x 16.35..21.07 once mirrored.
    report = _top_supply_compose(
        tmp_path,
        pdk_root,
        m1=(["pa", "na"], "TAP_W"),
        m1_x=40.0,
        m2_x=20.0,
        flip_m2="mirror_x",
    )

    assert [(net["net"], net["routed"]) for net in report["nets"]] == [("VDD", True)]
    (warning,) = report["warnings"]
    assert "block 'm2'" in warning and "net 'GND'" in warning
    assert 16.35 <= _site(warning)[0] <= 21.07
    assert _merged_labels(tmp_path) == ["GND|VDD"]


# --- interior_contact_warnings(): one decision rule per test ------------------- #

SKY_VARIANT = "sky130A"


def _write_strap_block(path):
    """``blk``: three li1 straps -- 0..4 (port GND), 6..10 (port VDD) and
    12..16, which no port reaches -- each 1um tall."""
    layout = kdb.Layout()
    layout.dbu = DBU
    cell = layout.create_cell("blk")
    li1 = layout.layer(*LI1)
    for x0, x1 in ((0, 4), (6, 10), (12, 16)):
        cell.shapes(li1).insert(kdb.Box(round(x0 / DBU), 0, round(x1 / DBU), 1000))
    layout.write(str(path))


def _strap_interiors(
    tmp_path,
    orientation="none",
    offset=(100.0, 0.0),
    variant=SKY_VARIANT,
    port_nets=None,
):
    """``(BlockInteriors, {port: composed (x, y)})`` for ``blk`` placed with
    ``orientation`` at ``offset``. ``ports`` are stored oriented and not yet
    offset, exactly as ``compose()``'s parsed blocks hold them. ``port_nets``
    maps a port to the ``net`` label it reports (default: none, so the port's
    name stands for it)."""
    gds = tmp_path / "blk.gds"
    _write_strap_block(gds)
    ports, composed = {}, {}
    for name, (x, y) in {"GND": (2.0, 0.5), "VDD": (8.0, 0.5)}.items():
        ox, oy = _apply_orientation_um(x, y, orientation)
        layer = {"layer": LI1[0], "datatype": LI1[1]}
        ports[name] = {"name": name, "x_um": ox, "y_um": oy, "layer": layer}
        if name in (port_nets or {}):
            ports[name]["net"] = port_nets[name]
        composed[name] = (offset[0] + ox, offset[1] + oy)
    block = {
        "gds_path": str(gds),
        "cell_name": "blk",
        "ports": ports,
        "orientation": orientation,
    }
    offsets = {"blk": {"x": offset[0], "y": offset[1]}}
    return BlockInteriors({"blk": block}, offsets, DBU, variant), composed


def _through(net, at, layer=LI1):
    """A short horizontal route of ``net`` straight through the point ``at``."""
    x, y = at
    return _route(net, (x - 0.5, y), (x + 0.5, y), layer=layer)


def _warn_inside(routes, net_pins, interiors):
    return interior_contact_warnings(routes, net_pins, _regions_for, DBU, interiors)


BLK_PINS = {"VDD": _pins(("blk", "VDD")), "GND": _pins(("blk", "GND"))}


@pytest.mark.parametrize("orientation", ["none", "mirror_x", "mirror_y", "rotate_180"])
def test_a_route_over_the_blocks_other_declared_net_warns_in_every_orientation(
    tmp_path, orientation
):
    interiors, at = _strap_interiors(tmp_path, orientation)

    (over_gnd,) = _warn_inside([_through("VDD", at["GND"])], BLK_PINS, interiors)
    (over_vdd,) = _warn_inside([_through("GND", at["VDD"])], BLK_PINS, interiors)

    assert "net 'VDD'" in over_gnd and "block 'blk'" in over_gnd
    assert "own net 'GND'" in over_gnd and "67/20" in over_gnd
    assert "short" in over_gnd
    assert _site(over_gnd) == pytest.approx(at["GND"])
    assert "net 'GND'" in over_vdd and "own net 'VDD'" in over_vdd
    assert _site(over_vdd) == pytest.approx(at["VDD"])


@pytest.mark.parametrize("orientation", ["none", "mirror_x", "mirror_y", "rotate_180"])
def test_a_route_over_its_own_net_inside_the_block_is_not_a_short(
    tmp_path, orientation
):
    interiors, at = _strap_interiors(tmp_path, orientation)

    assert _warn_inside([_through("VDD", at["VDD"])], BLK_PINS, interiors) == []
    assert _warn_inside([_through("GND", at["GND"])], BLK_PINS, interiors) == []


def test_interior_metal_that_no_port_reaches_is_not_a_declared_net(tmp_path):
    interiors, _ = _strap_interiors(tmp_path)  # the 12..16 strap sits at x 112..116

    assert _warn_inside([_through("VDD", (114.0, 0.5))], BLK_PINS, interiors) == []


def test_a_route_on_a_layer_the_block_has_no_metal_on_is_quiet(tmp_path):
    interiors, at = _strap_interiors(tmp_path)

    assert (
        _warn_inside([_through("VDD", at["GND"], layer=SKY_M1)], BLK_PINS, interiors)
        == []
    )


def test_a_net_sharing_a_literal_pin_with_the_blocks_net_stays_exempt(tmp_path):
    interiors, at = _strap_interiors(tmp_path)
    route = [_through("X", at["GND"])]
    shared = {"X": _pins(("a", "p")), "GNDNET": _pins(("blk", "GND"), ("a", "p"))}
    disjoint = {"X": _pins(("a", "p")), "GNDNET": _pins(("blk", "GND"))}

    assert _warn_inside(route, shared, interiors) == []
    assert len(_warn_inside(route, disjoint, interiors)) == 1


def test_a_block_net_labelled_like_a_pin_the_leg_serves_is_one_node(tmp_path):
    # `klt extract` reads labels: the GND strap reports `VDD`, as the VDD pin
    # does, so a VDD leg across it joins two `VDD` labels -- no short.
    labelled, at = _strap_interiors(tmp_path, port_nets={"VDD": "VDD", "GND": "VDD"})
    plain, _ = _strap_interiors(tmp_path, port_nets={"VDD": "VDD", "GND": "GND"})
    route = [_through("VDD", at["GND"])]

    assert _warn_inside(route, BLK_PINS, labelled) == []
    assert len(_warn_inside(route, BLK_PINS, plain)) == 1


def test_a_block_net_labelled_like_the_routes_own_net_is_one_label(tmp_path):
    # The route's pins are on another block, so no port of `blk` is one the leg
    # serves -- yet the GND strap reports the route's own net name. Two `VDD`
    # labels on one node are no merge (`merged_net_labels` lists *distinct*
    # labels), so this is not a short; a differently labelled strap still is.
    labelled, at = _strap_interiors(tmp_path, port_nets={"GND": "VDD", "VDD": "VDD"})
    plain, _ = _strap_interiors(tmp_path, port_nets={"GND": "GND", "VDD": "VDD"})
    elsewhere = {"VDD": _pins(("other", "P"))}
    route = [_through("VDD", at["GND"])]

    assert _warn_inside(route, elsewhere, labelled) == []
    assert len(_warn_inside(route, elsewhere, plain)) == 1


def test_a_block_net_labelled_like_a_net_sharing_a_pin_with_the_leg_is_one_node(
    tmp_path,
):
    # X and VDD share the literal pin a.p, so they are one node by construction
    # (the same reason `_own_pins` widens the pin set): a strap labelled `VDD`
    # that X's leg crosses adds no label the node did not already carry.
    interiors, at = _strap_interiors(tmp_path, port_nets={"GND": "VDD"})
    route = [_through("X", at["GND"])]
    shared = {"X": _pins(("a", "p")), "VDD": _pins(("a", "p"))}
    disjoint = {"X": _pins(("a", "p")), "VDD": _pins(("b", "q"))}

    assert _warn_inside(route, shared, interiors) == []
    assert len(_warn_inside(route, disjoint, interiors)) == 1


def test_a_net_with_no_pin_on_the_block_is_still_checked_against_it(tmp_path):
    interiors, at = _strap_interiors(tmp_path)

    (warning,) = _warn_inside([_through("OTHER", at["GND"])], {}, interiors)
    assert "net 'OTHER'" in warning and "own net 'GND'" in warning


def test_without_interiors_only_route_metal_is_compared(tmp_path):
    _, at = _strap_interiors(tmp_path)

    assert (
        net_contact_warnings([_through("VDD", at["GND"])], BLK_PINS, _regions_for, DBU)
        == []
    )


def test_a_block_the_routes_never_near_is_never_extracted(tmp_path, monkeypatch):
    built = []
    real = block_interiors.MacroNets
    monkeypatch.setattr(
        block_interiors,
        "MacroNets",
        lambda *a, **k: built.append(a) or real(*a, **k),
    )
    interiors, at = _strap_interiors(tmp_path)

    assert (
        _warn_inside(
            [_route("VDD", (0.0, 0.5), (10.0, 0.5), layer=LI1)], BLK_PINS, interiors
        )
        == []
    )
    assert built == []

    # Near it: extracted once, however many nets and layers consult the block.
    routes = [_through("VDD", at["GND"]), _through("OTHER", at["VDD"])]
    assert len(_warn_inside(routes, BLK_PINS, interiors)) == 2
    assert len(built) == 1


def test_a_pdk_without_an_extraction_deck_gives_no_interior_warning(tmp_path):
    interiors, at = _strap_interiors(tmp_path, variant="nosuchpdk")

    assert _warn_inside([_through("VDD", at["GND"])], BLK_PINS, interiors) == []


@pytest.mark.parametrize(
    "poison",
    [
        pytest.param({"x_um": float("nan"), "y_um": 0.5}, id="nan"),
        pytest.param({"x_um": float("inf"), "y_um": 0.5}, id="inf"),
        pytest.param({"x_um": 10**400, "y_um": 0.5}, id="huge-int"),
        pytest.param({"x_um": 1e30, "y_um": 0.5}, id="beyond-int32"),
        pytest.param({"y_um": 0.5}, id="no-x"),
    ],
)
def test_a_bystander_port_with_no_usable_position_neither_fails_nor_hides_others(
    tmp_path, poison
):
    # A poisoned port is "no geometry" (#6539); the pass is warning-only, so it
    # must skip that port rather than raise, and still find the good ones.
    interiors, at = _strap_interiors(tmp_path)
    block = interiors._blocks["blk"]
    block["ports"]["BAD"] = {
        "name": "BAD",
        **poison,
        "layer": block["ports"]["GND"]["layer"],
    }

    (warning,) = _warn_inside([_through("VDD", at["GND"])], BLK_PINS, interiors)
    assert "own net 'GND'" in warning
