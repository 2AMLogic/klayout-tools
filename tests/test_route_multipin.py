"""``klt route`` -- N-pin nets and position pins (#8241).

Hand-built gf180mcuD layouts (open PDK layer numbers): macros holding 2x2 um
Metal1 pads, labelled at their centre on 34/10, instantiated in a top cell and
routed on Metal3 with via drops.
"""

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.route_labelled import RouteError, route

GF_M1 = (34, 0)
GF_M2 = (36, 0)
GF_M3 = (42, 0)
GF_VIA1 = (35, 0)
GF_M1_LABEL = (34, 10)
GF_LABELS = [{"layer": 34, "datatype": 10}]

CELLS_A_B = {"A": [("p1", 0, 0)], "B": [("p2", 0, 0), ("p3", 0, 10)]}
PLACED_A_B = [("A", kdb.Trans(0, False, 0, 0)), ("B", kdb.Trans(0, False, 60000, 0))]
#: ``A.p1`` east-facing, ``B``'s pads approached from the west.


def _gf_pads_cell(layout, name, pads):
    """``pads``: ``(label or None, x_um, y_um)`` -- a 2x2 um Metal1 pad with
    its text label at the centre (no text when ``label`` is ``None``)."""
    cell = layout.create_cell(name)
    for label, x, y in pads:
        cell.shapes(layout.layer(*GF_M1)).insert(kdb.DBox(x, y, x + 2, y + 2))
        if label is not None:
            cell.shapes(layout.layer(*GF_M1_LABEL)).insert(
                kdb.DText(label, x + 1, y + 1)
            )
    return cell


def _gf_layout(path, cells, placements, foreign=None):
    """Write ``{name: pads}`` placed per ``[(name, kdb.Trans)]`` into ``TOP``.
    ``foreign`` is an optional ``(layer, kdb.DBox)`` drawn on ``TOP`` itself."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for name, trans in placements:
        cell = _gf_pads_cell(layout, name, cells[name])
        top.insert(kdb.CellInstArray(cell.cell_index(), trans))
    if foreign is not None:
        top.shapes(layout.layer(*foreign[0])).insert(foreign[1])
    layout.write(str(path))
    return str(path)


def _directed(pin, direction_deg):
    if direction_deg is not None:
        pin["direction_deg"] = direction_deg
    return pin


def _gf_label(cell, label, direction_deg=None):
    return _directed({"cell": cell, "label": label, "layers": GF_LABELS}, direction_deg)


def _gf_position(cell, x_um, y_um, direction_deg=None, layer=None):
    pin = {"cell": cell, "x_um": x_um, "y_um": y_um}
    if layer is not None:
        pin["layer"] = {"layer": layer[0], "datatype": layer[1]}
    return _directed(pin, direction_deg)


def _gf_request(gds, nets, output=None, layer_role="metal3"):
    options = {} if output is None else {"output": output}
    return {
        "layout": {"gds_path": gds, "top_cell": "TOP"},
        "pdk": {"variant": "gf180mcuD"},
        "routing": {"layer_role": layer_role, "width_um": 0.28},
        "nets": nets,
        "options": options,
    }


def _gf_net(pins, name="n1"):
    return {"net": name, "pins": pins}


def _gf_extract_nets(gds, spice):
    """``run_extract`` on ``gds``: the label texts naming each extracted net.

    The extract deck only probes for a ``gf180mcuD/libs.tech`` install, so one
    is fabricated beside ``spice`` and passed as ``pdk_root`` -- the test must
    not depend on a real PDK being installed (CI has none)."""
    pdk_root = spice.parent / "pdk_install"
    (pdk_root / "gf180mcuD" / "libs.tech").mkdir(parents=True, exist_ok=True)
    report = run_extract(
        gds,
        "gf180mcu",
        top="TOP",
        pdk_variant="gf180mcuD",
        pdk_root=str(pdk_root),
        output=str(spice),
    )
    return [
        [label["text"] for label in net["label_positions_um"]] for net in report["nets"]
    ]


def _placed_centres(trans, pads):
    """KLayout's own instance transform applied to each pad centre, in um."""
    return [
        (p.x * 0.001, p.y * 0.001)
        for p in (
            trans * kdb.Point(int((x + 1) * 1000), int((y + 1) * 1000))
            for _l, x, y in pads
        )
    ]


def _one_net_carries(gds, spice, *labels):
    nets = _gf_extract_nets(gds, spice)
    return sum(set(labels) <= set(texts) for texts in nets) == 1


def test_three_pin_net_across_two_children_routes_as_one_net(tmp_path):
    gds = _gf_layout(tmp_path / "top.gds", CELLS_A_B, PLACED_A_B)
    out = tmp_path / "routed.gds"
    pins = [_gf_label("A", "p1"), _gf_label("B", "p2", 180), _gf_label("B", "p3", 180)]
    report = route(_gf_request(gds, [_gf_net(pins)], output=str(out)))
    assert report["status"] == "clean"
    assert report["overlaps"] == [] and report["unrouted_nets"] == []
    row = report["routes"][0]
    assert row["status"] == "routed" and "points_um" not in row
    assert row["layer"] == {"layer": 42, "datatype": 0} and row["width_um"] == 0.28
    assert [e["label"] for e in row["endpoints"]] == ["p1", "p2", "p3"]
    assert [(e["x_um"], e["y_um"]) for e in row["endpoints"]] == [
        (1.0, 1.0),
        (61.0, 1.0),
        (61.0, 11.0),
    ]
    assert len(row["legs"]) == 2
    assert all(len(leg["endpoints"]) == 2 for leg in row["legs"])
    assert row["length_um"] == pytest.approx(
        sum(leg["length_um"] for leg in row["legs"])
    )
    assert _one_net_carries(str(out), tmp_path / "routed.spice", "p1", "p2", "p3")


def test_three_pin_net_inside_one_child_is_clean(tmp_path):
    cells = {"B": [("p1", 0, 0), ("p2", 0, 10), ("p3", 0, 20)]}
    gds = _gf_layout(
        tmp_path / "top.gds", cells, [("B", kdb.Trans(0, False, 5000, 5000))]
    )
    out = tmp_path / "routed.gds"
    pins = [_gf_label("B", "p1"), _gf_label("B", "p2"), _gf_label("B", "p3")]
    report = route(_gf_request(gds, [_gf_net(pins)], output=str(out)))
    assert report["status"] == "clean"
    assert report["overlaps"] == [] and report["unrouted_nets"] == []
    assert len(report["routes"][0]["legs"]) == 2
    assert _one_net_carries(str(out), tmp_path / "routed.spice", "p1", "p2", "p3")


@pytest.mark.parametrize(
    "trans, direction_b",
    [
        pytest.param(kdb.Trans(0, False, 60000, 5000), 180, id="translated"),
        pytest.param(kdb.Trans(0, True, 60000, 0), 180, id="mirror_y"),
        pytest.param(kdb.Trans(2, True, 60000, 0), 0, id="mirror_x"),
        pytest.param(kdb.Trans(2, False, 60000, 0), 0, id="rotate_180"),
    ],
)
def test_position_pins_route_like_labels(tmp_path, trans, direction_b):
    placements = [("A", kdb.Trans(0, False, 0, 0)), ("B", trans)]
    labelled = _gf_layout(tmp_path / "labelled.gds", CELLS_A_B, placements)
    bare = _gf_layout(
        tmp_path / "bare.gds",
        {
            name: [(None, x, y) for _label, x, y in pads]
            for name, pads in CELLS_A_B.items()
        },
        placements,
    )
    by_label = route(
        _gf_request(
            labelled,
            [
                _gf_net(
                    [
                        _gf_label("A", "p1"),
                        _gf_label("B", "p2", direction_b),
                        _gf_label("B", "p3", direction_b),
                    ]
                )
            ],
        )
    )
    by_position = route(
        _gf_request(
            bare,
            [
                _gf_net(
                    [
                        _gf_position("A", 1, 1),
                        _gf_position("B", 1, 1, direction_b),
                        _gf_position("B", 1, 11, direction_b),
                    ]
                )
            ],
        )
    )
    assert by_label["status"] == by_position["status"] == "clean"
    assert by_label["overlaps"] == by_position["overlaps"] == []
    assert [e["label"] for e in by_label["routes"][0]["endpoints"]] == [
        "p1",
        "p2",
        "p3",
    ]
    assert [e["label"] for e in by_position["routes"][0]["endpoints"]] == [
        None,
        None,
        None,
    ]
    for row in by_label["routes"] + by_position["routes"]:
        for endpoint in row["endpoints"] + [
            e for leg in row["legs"] for e in leg["endpoints"]
        ]:
            del endpoint["label"]
    assert by_label["routes"] == by_position["routes"]
    expected = _placed_centres(kdb.Trans(), CELLS_A_B["A"]) + _placed_centres(
        trans, CELLS_A_B["B"]
    )
    assert [
        (e["x_um"], e["y_um"]) for e in by_position["routes"][0]["endpoints"]
    ] == expected
    leg = by_position["routes"][0]["legs"][0]  # B's own 10 um leg, accepted first
    xs = [x for x, _y in leg["points_um"]]  # direction_deg is B-local: exits west
    assert min(xs) < leg["endpoints"][0]["x_um"] == max(xs)


@pytest.mark.parametrize(
    "x_um, y_um, layer",
    [
        pytest.param(20, 20, None, id="empty-space"),
        pytest.param(1, 1, GF_M2, id="named-layer-misses"),
    ],
)
def test_position_pin_on_no_metal_is_unknown_pin(tmp_path, x_um, y_um, layer):
    gds = _gf_layout(tmp_path / "top.gds", CELLS_A_B, PLACED_A_B)
    with pytest.raises(RouteError) as info:
        route(
            _gf_request(
                gds,
                [
                    _gf_net(
                        [
                            _gf_position("A", x_um, y_um, layer=layer),
                            _gf_position("B", 1, 1, 180),
                        ]
                    )
                ],
            )
        )
    assert info.value.code == "unknown_pin"
    assert info.value.details == {"cell": "A", "x_um": float(x_um), "y_um": float(y_um)}


def test_position_pin_on_unconnected_metals_needs_a_layer(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.001
    a = _gf_pads_cell(layout, "A", [("p1", 0, 0)])
    a.shapes(layout.layer(*GF_M2)).insert(kdb.DBox(0.5, 0.5, 2.5, 2.5))
    b = _gf_pads_cell(layout, "B", [("p2", 0, 0)])
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(a.cell_index(), kdb.Trans(0, False, 0, 0)))
    top.insert(kdb.CellInstArray(b.cell_index(), kdb.Trans(0, False, 60000, 0)))
    gds = str(tmp_path / "top.gds")
    layout.write(gds)
    pins = [_gf_position("A", 1, 1), _gf_position("B", 1, 1, 180)]
    with pytest.raises(RouteError, match="touches several unconnected metals") as info:
        route(_gf_request(gds, [_gf_net(pins)], layer_role="metal"))
    assert info.value.code == "ambiguous_pin"
    pins[0] = _gf_position("A", 1, 1, layer=GF_M1)
    assert (
        route(_gf_request(gds, [_gf_net(pins)], layer_role="metal"))["status"]
        == "clean"
    )


def test_position_pin_prefers_the_route_layer_when_the_stack_reaches_it(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.001
    a = _gf_pads_cell(layout, "A", [("p1", 0, 0)])
    a.shapes(layout.layer(*GF_VIA1)).insert(kdb.DBox(1.0, 1.0, 1.5, 1.5))
    a.shapes(layout.layer(*GF_M2)).insert(kdb.DBox(0.5, 0.5, 2.5, 2.5))
    b = _gf_pads_cell(layout, "B", [("p2", 0, 0)])
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(a.cell_index(), kdb.Trans(0, False, 0, 0)))
    top.insert(kdb.CellInstArray(b.cell_index(), kdb.Trans(0, False, 60000, 0)))
    out = tmp_path / "routed.gds"
    layout.write(str(tmp_path / "top.gds"))
    report = route(
        _gf_request(
            str(tmp_path / "top.gds"),
            [_gf_net([_gf_position("A", 1, 1), _gf_position("B", 1, 1, 180)])],
            output=str(out),
            layer_role="metal2",
        )
    )
    assert report["status"] == "clean"
    routed = kdb.Layout()
    routed.read(str(out))
    via_cuts = kdb.Region(routed.cell("TOP").shapes(routed.layer(*GF_VIA1)))
    assert not via_cuts.is_empty()
    assert via_cuts.bbox().left >= 60000


def test_position_pin_layer_outside_the_deck_stack_is_an_error(tmp_path):
    gds = _gf_layout(tmp_path / "top.gds", CELLS_A_B, PLACED_A_B)
    with pytest.raises(
        RouteError, match="is not a metal of the PDK deck's stack"
    ) as info:
        route(
            _gf_request(
                gds,
                [
                    _gf_net(
                        [
                            _gf_position("A", 1, 1, layer=(99, 0)),
                            _gf_position("B", 1, 1, 180),
                        ]
                    )
                ],
            )
        )
    assert info.value.code is None


def test_foreign_metal_crossing_one_leg_of_a_three_pin_net_is_reported(tmp_path):
    foreign = (GF_M3, kdb.DBox(30, -10, 31, 10))
    gds = _gf_layout(tmp_path / "top.gds", CELLS_A_B, PLACED_A_B, foreign=foreign)
    report = route(
        _gf_request(
            gds,
            [
                _gf_net(
                    [
                        _gf_label("A", "p1"),
                        _gf_label("B", "p2", 180),
                        _gf_label("B", "p3", 180),
                    ]
                )
            ],
        )
    )
    assert report["status"] == "overlaps"
    assert len(report["overlaps"]) == 1
    overlap = report["overlaps"][0]
    assert overlap["net"] == "n1"
    assert overlap["foreign_owner"] == {"cell": None, "net": None}
    assert overlap["overlap_area_um2"] > 0
    assert 29.9 <= overlap["overlap_bbox_um"]["x0"] <= 31.1


def test_second_net_crossing_a_three_pin_net_reports_that_net(tmp_path):
    cells = {**CELLS_A_B, "C": [("p4", 0, 0)], "D": [("p5", 0, 0)]}
    placements = [
        *PLACED_A_B,
        ("C", kdb.Trans(0, False, 30000, 20000)),
        ("D", kdb.Trans(0, False, 30000, -22000)),
    ]
    gds = _gf_layout(tmp_path / "top.gds", cells, placements)
    report = route(
        _gf_request(
            gds,
            [
                _gf_net(
                    [
                        _gf_label("A", "p1"),
                        _gf_label("B", "p2", 180),
                        _gf_label("B", "p3", 180),
                    ]
                ),
                _gf_net(
                    [_gf_label("C", "p4", 270), _gf_label("D", "p5", 90)], name="n2"
                ),
            ],
        )
    )
    assert report["status"] == "overlaps"
    assert report["unrouted_nets"] == []
    assert [(o["net"], o["foreign_owner"]) for o in report["overlaps"]] == [
        ("n2", {"cell": None, "net": "n1"})
    ]
    assert [(r["net"], r["status"]) for r in report["routes"]] == [
        ("n1", "routed"),
        ("n2", "routed"),
    ]


def test_unroutable_three_pin_net_is_reported_and_draws_nothing(tmp_path):
    """``A`` sits 0.1 um from ``B``: every ``A`` leg needs a vertical jog
    through a channel narrower than the route, while ``B``'s two pins route
    on their own -- so the net is partly routable, and nothing is drawn."""
    cells = {"A": [("p1", 0, 0)], "B": [("p2", 0, 10), ("p3", 0, 20)]}
    placements = [("A", kdb.Trans(0, False, 0, 0)), ("B", kdb.Trans(0, False, 2100, 0))]
    gds = _gf_layout(tmp_path / "top.gds", cells, placements)
    out = tmp_path / "routed.gds"
    inside_b = [_gf_label("B", "p2", 180), _gf_label("B", "p3", 180)]
    assert route(_gf_request(gds, [_gf_net(inside_b)]))["status"] == "clean"
    report = route(
        _gf_request(gds, [_gf_net([_gf_label("A", "p1"), *inside_b])], output=str(out))
    )
    assert report["status"] == "unrouted"
    assert report["routes"] == [] and report["overlaps"] == []
    assert len(report["unrouted_nets"]) == 1
    assert report["unrouted_nets"][0]["net"] == "n1"
    assert "could not be connected into one net" in report["unrouted_nets"][0]["reason"]
    routed = kdb.Layout()
    routed.read(str(out))
    assert routed.cell("TOP").shapes(routed.layer(*GF_M3)).is_empty()


def test_three_pin_net_with_a_duplicate_pin_connects_cleanly(tmp_path):
    gds = _gf_layout(tmp_path / "top.gds", CELLS_A_B, PLACED_A_B)
    report = route(
        _gf_request(
            gds,
            [
                _gf_net(
                    [
                        _gf_label("A", "p1"),
                        _gf_label("B", "p2", 180),
                        _gf_label("B", "p2", 180),
                    ]
                )
            ],
        )
    )
    assert report["status"] == "clean"
    row = report["routes"][0]
    assert len(row["legs"]) == 1 and len(row["endpoints"]) == 3
    assert [e["label"] for e in row["endpoints"]] == ["p1", "p2", "p2"]
    assert report["overlaps"] == []


def test_label_and_position_pins_share_a_net_and_a_child(tmp_path):
    gds = _gf_layout(tmp_path / "top.gds", CELLS_A_B, PLACED_A_B)
    report = route(
        _gf_request(
            gds,
            [
                _gf_net(
                    [
                        _gf_label("A", "p1"),
                        _gf_position("B", 1, 1, 180),
                        _gf_label("B", "p3", 180),
                    ]
                )
            ],
        )
    )
    assert report["status"] == "clean"
    row = report["routes"][0]
    assert len(row["legs"]) == 2
    assert [e["label"] for e in row["endpoints"]] == ["p1", None, "p3"]


def test_two_pin_report_row_is_unchanged(tmp_path):
    gds = _gf_layout(tmp_path / "top.gds", CELLS_A_B, PLACED_A_B)
    by_label = route(
        _gf_request(
            gds, [_gf_net([_gf_label("A", "p1"), _gf_label("B", "p2", 180)], "LINK")]
        )
    )
    assert by_label["schema_version"] == 1 and by_label["status"] == "clean"
    row = by_label["routes"][0]
    assert list(row) == [
        "net",
        "status",
        "layer",
        "width_um",
        "length_um",
        "points_um",
        "endpoints",
    ]
    assert row["net"] == "LINK" and row["status"] == "routed"
    assert row["layer"] == {"layer": 42, "datatype": 0} and row["width_um"] == 0.28
    assert row["points_um"] == [[1.0, 1.0], [61.0, 1.0]] and row["length_um"] == 60.0
    assert row["endpoints"] == [
        {"cell": "A", "label": "p1", "x_um": 1.0, "y_um": 1.0},
        {"cell": "B", "label": "p2", "x_um": 61.0, "y_um": 1.0},
    ]
    by_position = route(
        _gf_request(
            gds,
            [_gf_net([_gf_position("A", 1, 1), _gf_position("B", 1, 1, 180)], "LINK")],
        )
    )
    assert list(by_position["routes"][0]) == list(row)
    assert by_position["routes"][0]["points_um"] == row["points_um"]
    assert [e["label"] for e in by_position["routes"][0]["endpoints"]] == [None, None]
