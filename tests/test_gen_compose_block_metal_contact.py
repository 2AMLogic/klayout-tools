"""Block-interior net-contact backstop for ``klt gen-compose`` (issue #9620).

#9605/#9607 compares *drawn route geometry* per net, and #1904's own-block
spacing check deliberately skips every shape a route overlaps inside a
``generator_report`` block (an overlap with unreported dummy metal is not a
short). So a leg that lands on a nested composition's interior pin through
metal that block owns for a *different* net composes ``routed: true`` with an
empty ``warnings[]`` while ``klt extract`` reads both labels on one node.

The ``compose()`` tests draw that case reduced to its essential shape: block
``tgt`` is a hand-drawn nested composition whose pin ``PA`` sits half its width
in from the west edge it faces, with a vertical met2 bar owned by net ``B``
between the edge and the pin; a route from ``src`` to ``PA`` must cross the
bar. Each one that expects a warning also asks ``klt extract`` about the same
stream, so the warning is checked against the short it claims. The unit tests
feed :func:`block_metal_contact_warnings` hand-built geometry to pin the
attribution rules one at a time.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.extract import run_extract
from klayout_tools.gen_compose import compose
from klayout_tools.gen_compose_net_contact import block_metal_contact_warnings
from test_gen_compose_net_contact import DBU, MET1, MET2, _regions_for, _route

pytestmark = pytest.mark.usefixtures("pdk_isolation")

SKY_MET2 = (69, 20)
SKY_MET2_LABEL = (69, 5)
SKY_MET1_LABEL = (68, 5)


# --------------------------------------------------------------------------- #
# compose(): a hand-drawn nested composition on sky130A
# --------------------------------------------------------------------------- #


def _nested_block(tmp_path, name, bbox, shapes, ports, labels=()):
    """A hand-drawn block's ``generator_report`` plus its GDS.

    ``shapes`` is ``[(x0, y0, x1, y1)]`` of met2 in um; ``ports`` is
    ``[(name, net, (x, y), direction_deg)]`` on met2, a ``None`` net meaning a
    port that reports none. Every named net is also written as a text label --
    what ``klt extract`` reads a net from. ``labels`` is ``[(text, (x, y),
    label layer)]``: further text labels no port reports (#9628).
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell(name)
    for rect in shapes:
        cell.shapes(layout.layer(*SKY_MET2)).insert(
            kdb.DBox(*rect).to_itype(layout.dbu)
        )
    for text, (x, y), label_layer in labels:
        label = kdb.DText(text, x, y).to_itype(layout.dbu)
        cell.shapes(layout.layer(*label_layer)).insert(label)
    report_ports = []
    for port, net, (x, y), direction in ports:
        if net is not None:
            label = kdb.DText(net, x, y).to_itype(layout.dbu)
            cell.shapes(layout.layer(*SKY_MET2_LABEL)).insert(label)
        report_ports.append(
            {
                "name": port,
                "x_um": x,
                "y_um": y,
                "width_um": 0.6,
                "direction_deg": direction,
                "layer": {"layer": SKY_MET2[0], "datatype": SKY_MET2[1]},
                **({"net": net} if net is not None else {}),
            }
        )
    path = tmp_path / f"{name}.gds"
    layout.write(str(path))
    x0, y0, x1, y1 = bbox
    return {
        "generator": "gen-compose",
        "cell_name": name,
        "gds_path": str(path),
        "bbox_um": {"x0": x0, "y0": y0, "x1": x1, "y1": y1},
        "ports": report_ports,
    }


#: ``src.PS`` (net A) faces east; ``tgt.PA`` (net A) sits half the block's
#: width in from the west edge it faces.
SRC = {
    "bbox": (0.0, 0.0, 4.0, 4.0),
    "shapes": [(3.4, 1.7, 4.0, 2.3)],
    "ports": [("PS", "A", (3.7, 2.0), 0)],
}
TGT_PA_PAD = (5.0, 1.7, 5.6, 2.3)
TGT_PA = ("PA", "A", (5.3, 2.0), 180)
#: A vertical bar between ``tgt``'s west edge and ``PA``, with a port on it.
B_BAR = (1.0, 0.2, 1.6, 3.8)
B_PORT = ("PB", "B", (1.3, 3.5), 90)
#: ``tgt`` is placed at x = 20, so the bar lands at x 21.0..21.6.
B_SITE = "(21.300, 2.000)"


def _compose(tmp_path, tgt_shapes, tgt_ports, *, src=SRC, tgt_labels=()):
    """``src`` (west) -> ``tgt`` (east); net ``A`` joins ``src.PS`` to ``tgt.PA``."""
    blocks = {
        "src": _nested_block(tmp_path, "src", src["bbox"], src["shapes"], src["ports"]),
        "tgt": _nested_block(
            tmp_path, "tgt", (0.0, 0.0, 10.0, 4.0), tgt_shapes, tgt_ports, tgt_labels
        ),
    }
    (tmp_path / "pdk" / "sky130A" / "libs.tech").mkdir(parents=True)
    request = {
        "pdk": {"variant": "sky130A", "root": str(tmp_path / "pdk")},
        "blocks": [{"id": bid, "generator_report": rep} for bid, rep in blocks.items()],
        "placement": {
            "strategy": "explicit",
            "order": ["src", "tgt"],
            "origins_um": {"src": {"x": 0.0, "y": 0.0}, "tgt": {"x": 20.0, "y": 0.0}},
        },
        "connectivity": [
            {
                "net": "A",
                "pins": [
                    {"block": "src", "port": "PS"},
                    {"block": "tgt", "port": "PA"},
                ],
            }
        ],
        # sky130's "metal3" role is met2 (69/20); "metal2" is met1.
        "routing": {"layer_role": "metal3", "width_um": 0.3},
        "options": {"cell_name": "top", "output": str(tmp_path / "top.gds")},
    }
    report = compose(request, request_dir=str(tmp_path))
    extracted = run_extract(request["options"]["output"], "sky130", top="top")
    return report, extracted


def test_a_route_through_another_nets_block_metal_warns_naming_both_nets(tmp_path):
    report, extracted = _compose(tmp_path, [TGT_PA_PAD, B_BAR], [TGT_PA, B_PORT])

    # The silent short: the net composed cleanly, and `klt extract` reads the
    # route's label and the block's own `B` label on one node.
    assert [net["routed"] for net in report["nets"]] == [True]
    assert report["unrouted_nets"] == []
    assert [net["net"] for net in extracted["merged_net_labels"]] == ["A|B"]

    (warning,) = report["warnings"]
    assert "net 'A'" in warning and "net 'B'" in warning
    assert "block 'tgt'" in warning and "port 'PB'" in warning
    assert "69/20" in warning
    assert B_SITE in warning  # where the route crosses the bar
    assert "'PA'" in warning  # the pin the net actually serves
    assert "short" in warning


def test_every_endpoint_block_is_checked_not_only_the_target(tmp_path):
    # `src.PS` is interior too, with net C's bar between it and the east edge:
    # a leg whose both endpoints are nested blocks crosses a foreign bar at
    # each end, and each is its own warning, in block order.
    src = {
        "bbox": (0.0, 0.0, 8.0, 4.0),
        "shapes": [SRC["shapes"][0], (5.0, 0.2, 5.6, 3.8)],
        "ports": [SRC["ports"][0], ("PX", "C", (5.3, 3.5), 90)],
    }

    report, extracted = _compose(
        tmp_path, [TGT_PA_PAD, B_BAR], [TGT_PA, B_PORT], src=src
    )

    first, second = report["warnings"]
    assert "block 'src'" in first and "net 'C'" in first and "(5.300, 2.000)" in first
    assert "block 'tgt'" in second and "net 'B'" in second and B_SITE in second
    assert [net["net"] for net in extracted["merged_net_labels"]] == ["A|B|C"]


def test_a_block_with_several_pins_on_the_route_layer_warns_once_per_other_net(
    tmp_path,
):
    # `tgt` has four met2 ports. The route touches the bar carrying two of them
    # (both net B) and nothing else: one warning, not one per port, and none for
    # the pad of net D the route never reaches.
    tgt_shapes = [TGT_PA_PAD, B_BAR, (7.0, 0.2, 7.6, 0.8)]
    tgt_ports = [
        TGT_PA,
        B_PORT,
        ("PB2", "B", (1.3, 1.0), 270),
        ("PD", "D", (7.3, 0.5), 270),
    ]

    report, _ = _compose(tmp_path, tgt_shapes, tgt_ports)

    (warning,) = report["warnings"]
    assert "net 'B'" in warning and "'D'" not in warning


def test_metal_reporting_the_pins_own_net_raises_nothing(tmp_path):
    # The bar reports the same net as the pin the leg serves (`A` inside the
    # block): crossing it is no short, however the block named the port.
    report, extracted = _compose(
        tmp_path, [TGT_PA_PAD, B_BAR], [TGT_PA, ("PB", "A", (1.3, 3.5), 90)]
    )

    assert report["nets"][0]["routed"] is True
    assert report["warnings"] == []
    assert extracted["merged_net_labels"] == []


def test_anonymous_block_metal_raises_nothing(tmp_path):
    # Unreported metal (a generator's dummy column): no port sits on the bar,
    # so there is no net to attribute it to, and #1904 is right to skip it.
    report, _ = _compose(tmp_path, [TGT_PA_PAD, B_BAR], [TGT_PA])

    assert report["nets"][0]["routed"] is True
    assert report["warnings"] == []


# --------------------------------------------------------------------------- #
# Unit: the attribution rules, on hand-built geometry
# --------------------------------------------------------------------------- #

#: Block ``b`` draws a bar (x 4..6, y 3..7) and a pad (x 7.5..8.5, y 4.5..5.5)
#: on MET1; the route runs y = 5 from x = 0 to 10, so it touches both.
BAR = (4000, 3000, 6000, 7000)
PAD = (7500, 4500, 8500, 5500)
WEST_BAR = (1000, 3000, 2000, 7000)
LAYER_FIELD = {"layer": MET1[0], "datatype": MET1[1]}


def _port(x, y, *, net=None, layer=LAYER_FIELD):
    port = {"x_um": x, "y_um": y, "layer": dict(layer)}
    if net is not None:
        port["net"] = net
    return port


def _warn(
    ports,
    net_pins,
    *,
    source="generator_report",
    shapes=(BAR, PAD),
    route=("A", (0.0, 5.0), (10.0, 5.0)),
):
    region = kdb.Region()
    for shape in shapes:
        region.insert(kdb.Box(*shape))
    region.merge()
    net, *points = route
    return block_metal_contact_warnings(
        [_route(net, *points)],
        net_pins,
        {"b": {"source": source, "ports": ports}},
        {"b": {"x": 0.0, "y": 0.0}},
        _regions_for,
        lambda block_id, layer, dbu: (
            {"region": region, "dbu": DBU}
            if layer == MET1 and not region.is_empty()
            else None
        ),
        DBU,
    )


PINS = {"A": frozenset({("b", "PA")})}
OWN_PAD = _port(8.0, 5.0)  # PA, on the pad the route lands on


def test_the_foreign_ports_net_is_named_with_block_layer_and_site():
    (warning,) = _warn({"PA": OWN_PAD, "PB": _port(5.0, 6.5, net="B")}, PINS)

    assert "net 'A'" in warning and "net 'B'" in warning
    assert "block 'b'" in warning and "port 'PB'" in warning
    assert "34/0" in warning
    assert "(5.000, 5.000)" in warning


def test_a_polygon_carrying_the_pins_own_port_is_the_nets_own_metal():
    # PA sits on the bar. Another net's port on that same bar would be a short
    # inside the block, not one this route made.
    ports = {"PA": _port(5.0, 6.5), "PB": _port(5.0, 3.5, net="B")}

    assert _warn(ports, PINS) == []


def test_a_port_sharing_the_pins_internal_net_label_is_the_same_node():
    ports = {"PA": _port(8.0, 5.0, net="VSS"), "PB": _port(5.0, 6.5, net="VSS")}

    assert _warn(ports, PINS) == []


def test_a_declared_pin_of_another_net_is_named_by_that_net_not_its_label():
    ports = {"PA": OWN_PAD, "PB": _port(5.0, 6.5, net="b_internal")}
    pins = {**PINS, "TOP_B": frozenset({("b", "PB"), ("c", "P")})}

    (warning,) = _warn(ports, pins)

    assert "net 'TOP_B'" in warning and "b_internal" not in warning


def test_a_declared_pin_needs_no_label_to_be_attributed():
    ports = {"PA": OWN_PAD, "PB": _port(5.0, 6.5)}
    pins = {**PINS, "TOP_B": frozenset({("b", "PB")})}

    (warning,) = _warn(ports, pins)

    assert "net 'TOP_B'" in warning


def test_a_declared_net_sharing_a_pin_with_this_net_is_exempt():
    ports = {"PA": OWN_PAD, "PB": _port(5.0, 6.5, net="B")}
    pins = {
        "A": frozenset({("b", "PA"), ("c", "P")}),
        "TOP_B": frozenset({("b", "PB"), ("c", "P")}),
    }

    assert _warn(ports, pins) == []


def test_metal_with_no_port_on_it_is_anonymous():
    assert _warn({"PA": OWN_PAD}, PINS) == []


def test_an_undeclared_unlabelled_port_does_not_attribute_its_metal():
    assert _warn({"PA": OWN_PAD, "PB": _port(5.0, 6.5)}, PINS) == []


@pytest.mark.parametrize("label", [7, ["B"], {"n": "B"}, ""])
def test_a_net_label_that_is_not_a_name_is_ignored(label):
    port = _port(5.0, 6.5)
    port["net"] = label

    assert _warn({"PA": OWN_PAD, "PB": port}, PINS) == []


def test_a_port_on_another_layer_does_not_attribute_this_layers_metal():
    other_layer = {"layer": MET2[0], "datatype": MET2[1]}
    ports = {"PA": OWN_PAD, "PB": _port(5.0, 6.5, net="B", layer=other_layer)}

    assert _warn(ports, PINS) == []


def test_a_port_without_geometry_is_skipped():
    assert _warn({"PA": OWN_PAD, "PB": {"net": "B"}}, PINS) == []


def test_a_blocks_cell_block_is_left_to_the_interior_check():
    ports = {"PA": OWN_PAD, "PB": _port(5.0, 6.5, net="B")}

    assert _warn(ports, PINS, source="cell") == []


def test_a_positive_gap_to_the_blocks_metal_is_the_spacing_rules_business():
    ports = {"PA": OWN_PAD, "PB": _port(5.0, 6.5, net="B")}

    # y 7.9..8.1: 0.9um above the bar, which tops out at y = 7.
    assert _warn(ports, PINS, route=("A", (0.0, 8.0), (10.0, 8.0))) == []


def test_a_block_that_draws_nothing_on_the_layer_is_skipped():
    ports = {"PA": OWN_PAD, "PB": _port(5.0, 6.5, net="B")}

    assert _warn(ports, PINS, shapes=()) == []


def test_two_polygons_of_one_other_net_are_one_warning_at_the_lowest_site():
    ports = {
        "PA": OWN_PAD,
        "PB": _port(5.0, 6.5, net="B"),
        "PB2": _port(1.5, 6.5, net="B"),
    }

    (warning,) = _warn(ports, PINS, shapes=(BAR, PAD, WEST_BAR))

    assert "(1.500, 5.000)" in warning and "(5.000, 5.000)" not in warning


def test_two_other_nets_on_one_layer_are_two_warnings_in_a_stable_order():
    ports = {
        "PA": OWN_PAD,
        "PB": _port(5.0, 6.5, net="B"),
        "PC": _port(1.5, 6.5, net="C"),
    }

    first, second = _warn(ports, PINS, shapes=(BAR, PAD, WEST_BAR))

    assert "net 'B'" in first and "net 'C'" in second


def test_a_net_with_no_pin_on_the_block_is_not_checked_against_it():
    ports = {"PA": OWN_PAD, "PB": _port(5.0, 6.5, net="B")}

    assert _warn(ports, {"A": frozenset({("c", "P")})}) == []


# --------------------------------------------------------------------------- #
# compose(): metal only a text label names (#9628)
# --------------------------------------------------------------------------- #

#: The bar of net ``B`` with no port on it, only a label -- what a nested
#: composition's internal net looks like in its own stream.
B_LABEL = ("B", (1.3, 3.5), SKY_MET2_LABEL)


def test_a_label_alone_names_the_metal_it_sits_on(tmp_path):
    report, extracted = _compose(
        tmp_path, [TGT_PA_PAD, B_BAR], [TGT_PA], tgt_labels=[B_LABEL]
    )

    assert [net["net"] for net in extracted["merged_net_labels"]] == ["A|B"]
    (warning,) = report["warnings"]
    assert "net 'A'" in warning and "carries net 'B'" in warning
    assert "block 'tgt'" in warning and "69/20" in warning and B_SITE in warning
    assert "text label" in warning and "port 'B'" not in warning
    assert "'PA'" in warning


def test_a_reported_port_names_a_polygon_before_a_label_does(tmp_path):
    # The bar's port says `B`; a label on it says `C`. The port is the block's
    # own report, so it wins and the warning still names the port.
    report, _ = _compose(
        tmp_path,
        [TGT_PA_PAD, B_BAR],
        [TGT_PA, B_PORT],
        tgt_labels=[("C", (1.3, 1.0), SKY_MET2_LABEL)],
    )

    (warning,) = report["warnings"]
    assert "carries net 'B'" in warning and "port 'PB'" in warning


def test_a_label_on_another_planes_label_layer_names_nothing(tmp_path):
    # `B` sits at the bar's position but on met1's label layer: it names met1
    # metal (there is none), not the met2 bar the route crosses -- which
    # `klt extract` agrees with, reading no net there.
    report, extracted = _compose(
        tmp_path,
        [TGT_PA_PAD, B_BAR],
        [TGT_PA],
        tgt_labels=[("B", (1.3, 3.5), SKY_MET1_LABEL)],
    )

    assert report["nets"][0]["routed"] is True
    assert report["warnings"] == []
    assert extracted["merged_net_labels"] == []


def test_two_labels_on_one_polygon_warn_once_naming_the_first(tmp_path):
    # Both labels sit on the one bar (a short inside the block already); the
    # route crosses it once, so one entry, named by the first label in text
    # order whichever order the stream wrote them in.
    report, _ = _compose(
        tmp_path,
        [TGT_PA_PAD, B_BAR],
        [TGT_PA],
        tgt_labels=[
            ("B2", (1.3, 3.5), SKY_MET2_LABEL),
            ("B1", (1.3, 0.5), SKY_MET2_LABEL),
        ],
    )

    (warning,) = report["warnings"]
    assert "carries net 'B1'" in warning and "B2" not in warning


def test_a_label_naming_the_pins_own_internal_net_is_the_same_node(tmp_path):
    # `PA` reports (and is labelled) `VSS` inside the block; the bar carries a
    # `VSS` label too. One node by construction, as for a port reporting it.
    report, _ = _compose(
        tmp_path,
        [TGT_PA_PAD, B_BAR],
        [("PA", "VSS", (5.3, 2.0), 180)],
        tgt_labels=[("VSS", (1.3, 3.5), SKY_MET2_LABEL)],
    )

    assert report["nets"][0]["routed"] is True
    assert report["warnings"] == []
