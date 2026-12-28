"""``klt route`` -- several pins on one cell, and ``direction_deg``'s frame
(#8241 review): pins whose resolved ports differ in point, ``layer``, landing
pad or ``direction_deg`` are distinct pins, each validated and routed on its
own; one pad spelled as a label and as a position is one pin (#8315); and
``direction_deg`` is in the top-cell frame.

Shares the hand-built gf180mcuD layout helpers of ``test_route_multipin``.
"""

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli.parser import create_parser
from klayout_tools.route_labelled import RouteError, route
from test_route_multipin import (
    CELLS_A_B,
    GF_M1,
    GF_M2,
    GF_M3,
    GF_VIA1,
    PLACED_A_B,
    _gf_label,
    _gf_layout,
    _gf_net,
    _gf_pads_cell,
    _gf_position,
    _gf_request,
)


def _stacked_metals_layout(tmp_path):
    """``A`` holds an unconnected Metal1 pad (labelled ``p1``) and a larger
    Metal2 shape over it, so ``A`` at (1, 1) is on both metals; ``B`` is a
    Metal1 pad (``p2``), ``C`` a Metal2 pad."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    a = _gf_pads_cell(layout, "A", [("p1", 0, 0)])
    a.shapes(layout.layer(*GF_M2)).insert(kdb.DBox(0.5, 0.5, 2.5, 2.5))
    b = _gf_pads_cell(layout, "B", [("p2", 0, 0)])
    c = layout.create_cell("C")
    c.shapes(layout.layer(*GF_M2)).insert(kdb.DBox(0, 0, 2, 2))
    top = layout.create_cell("TOP")
    for cell, (x, y) in ((a, (0, 0)), (b, (60000, 0)), (c, (60000, 20000))):
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(0, False, x, y)))
    gds = str(tmp_path / "top.gds")
    layout.write(gds)
    return gds


def _via_cuts_left_of(gds, via_layer, x_um):
    layout = kdb.Layout()
    layout.read(gds)
    shapes = layout.cell("TOP").shapes(layout.layer(*via_layer))
    return sum(1 for shape in shapes.each() if shape.bbox().right < x_um * 1000)


def test_position_pins_on_stacked_metals_each_get_their_own_port(tmp_path):
    """The same ``(cell, x_um, y_um)`` named on two metals is two pins: the
    Metal2 pin keeps its metal (no via drop down to Metal1) and its own
    ``direction_deg`` instead of inheriting the Metal1 pin's port."""
    gds = _stacked_metals_layout(tmp_path)
    out = tmp_path / "routed.gds"
    pins_m1 = [_gf_position("A", 1, 1, layer=GF_M1), _gf_position("B", 1, 1, 180)]
    pins_m2 = [_gf_position("A", 1, 1, 90, layer=GF_M2), _gf_position("C", 1, 1, 180)]
    report = route(
        _gf_request(
            gds,
            [_gf_net(pins_m1, "n_m1"), _gf_net(pins_m2, "n_m2")],
            output=str(out),
        )
    )
    assert report["unrouted_nets"] == []
    assert [r["net"] for r in report["routes"]] == ["n_m1", "n_m2"]
    # n_m2 leaves A north (its own direction_deg), not east like n_m1.
    assert report["routes"][0]["points_um"] == [[1.0, 1.0], [61.0, 1.0]]
    assert report["routes"][1]["points_um"][:2] == [[1.0, 1.0], [1.0, 21.0]]
    # Only n_m1 climbs from Metal1 at A (one Via1 drop); n_m2 starts on Metal2.
    assert _via_cuts_left_of(str(out), GF_VIA1, 30) == 1


def test_position_pins_on_stacked_metals_in_one_net_are_both_connected(tmp_path):
    gds = _stacked_metals_layout(tmp_path)
    pins = [
        _gf_position("A", 1, 1, layer=GF_M1),
        _gf_position("A", 1, 1, layer=GF_M2),
        _gf_position("B", 1, 1, 180),
    ]
    report = route(_gf_request(gds, [_gf_net(pins)]))
    assert report["unrouted_nets"] == []
    row = report["routes"][0]
    assert len(row["endpoints"]) == 3
    # Two distinct pins at A: each is an endpoint of a drawn leg.
    assert len(row["legs"]) == 2


def test_position_pin_with_and_without_a_resolving_layer_is_one_pin(tmp_path):
    """Where the metal is unambiguous, naming it or not is the same pin."""
    gds = _gf_layout(tmp_path / "top.gds", CELLS_A_B, PLACED_A_B)
    pins = [
        _gf_position("A", 1, 1),
        _gf_position("A", 1, 1, layer=GF_M1),
        _gf_position("B", 1, 1, 180),
    ]
    report = route(_gf_request(gds, [_gf_net(pins)]))
    assert report["status"] == "clean"
    assert len(report["routes"][0]["legs"]) == 1


@pytest.mark.parametrize(
    "layer, code, message",
    [
        pytest.param(None, "ambiguous_pin", "touches several unconnected metals"),
        pytest.param((46, 0), "unknown_pin", "sits on no metal"),
        pytest.param((99, 0), None, "is not a metal of the PDK deck's stack"),
    ],
)
def test_a_second_pin_at_the_same_position_is_still_validated(
    tmp_path, layer, code, message
):
    """A pin already placed at ``(cell, x_um, y_um)`` does not vouch for a
    later one there: omitting ``layer`` where metals overlap, or naming an
    empty or non-deck metal, fails exactly as it does alone."""
    gds = _stacked_metals_layout(tmp_path)
    nets = [
        _gf_net([_gf_position("A", 1, 1, layer=GF_M1), _gf_position("B", 1, 1, 180)]),
        _gf_net(
            [_gf_position("A", 1, 1, layer=layer), _gf_position("C", 1, 1, 180)],
            name="n2",
        ),
    ]
    with pytest.raises(RouteError, match=message) as info:
        route(_gf_request(gds, nets))
    assert info.value.code == code


def test_label_pins_on_one_label_keep_their_own_direction_and_layers(tmp_path):
    """The same ``(cell, label)`` named twice with a different
    ``direction_deg`` or ``layers`` is two pins, not the first one again."""
    cells = {"A": [("p1", 0, 0)], "B": [("p2", 0, 0)], "C": [("p3", 0, 0)]}
    placements = [
        ("A", kdb.Trans(0, False, 0, 0)),
        ("B", kdb.Trans(0, False, 60000, 0)),
        ("C", kdb.Trans(0, False, 60000, 20000)),
    ]
    gds = _gf_layout(tmp_path / "top.gds", cells, placements)
    nets = [
        _gf_net([_gf_label("A", "p1", 0), _gf_label("B", "p2", 180)], "east"),
        _gf_net([_gf_label("A", "p1", 90), _gf_label("C", "p3", 180)], "north"),
    ]
    report = route(_gf_request(gds, nets))
    assert report["unrouted_nets"] == []
    assert report["routes"][0]["points_um"][:2] == [[1.0, 1.0], [61.0, 1.0]]
    assert report["routes"][1]["points_um"][:2] == [[1.0, 1.0], [1.0, 21.0]]
    elsewhere = [{"layer": 99, "datatype": 0}]
    nets[1]["pins"][0] = {**_gf_label("A", "p1"), "layers": elsewhere}
    with pytest.raises(RouteError) as info:
        route(_gf_request(gds, nets))
    assert info.value.code == "unknown_label"


_ORIENTATIONS = [
    pytest.param(kdb.Trans(0, False, 60000, 60000), id="none"),
    pytest.param(kdb.Trans(0, True, 60000, 60000), id="mirror_y"),
    pytest.param(kdb.Trans(2, True, 60000, 60000), id="mirror_x"),
    pytest.param(kdb.Trans(2, False, 60000, 60000), id="rotate_180"),
]


@pytest.mark.parametrize("trans", _ORIENTATIONS)
@pytest.mark.parametrize(
    "direction, vector, pad_pair",
    [
        pytest.param(None, (1, 0), [(0, 0), (0, 10)], id="default"),
        pytest.param(0, (1, 0), [(0, 0), (0, 10)], id="east"),
        pytest.param(90, (0, 1), [(0, 0), (10, 0)], id="north"),
        pytest.param(180, (-1, 0), [(0, 0), (0, 10)], id="west"),
        pytest.param(270, (0, -1), [(0, 0), (10, 0)], id="south"),
    ],
)
def test_direction_deg_is_in_the_top_cell_frame(
    tmp_path, trans, direction, vector, pad_pair
):
    """The same escape direction applies to labels and local position pins."""
    pads = [(f"q{i}", x, y) for i, (x, y) in enumerate(pad_pair)]
    gds = _gf_layout(tmp_path / "top.gds", {"E": pads}, [("E", trans)])
    bare = _gf_layout(
        tmp_path / "bare.gds",
        {"E": [(None, x, y) for _label, x, y in pads]},
        [("E", trans)],
    )
    pins = {
        "position": [_gf_position("E", x + 1, y + 1, direction) for _l, x, y in pads],
        "label": [_gf_label("E", label, direction) for label, _x, _y in pads],
    }
    for kind, layout_gds in (("position", bare), ("label", gds)):
        report = route(_gf_request(layout_gds, [_gf_net(pins[kind])]))
        assert report["status"] == "clean", kind
        row = report["routes"][0]
        start = row["endpoints"][0]
        offsets = [
            (x - start["x_um"]) * vector[0] + (y - start["y_um"]) * vector[1]
            for x, y in row["points_um"]
        ]
        # Along the requested direction the path goes out and never behind it.
        assert max(offsets) > 0 and min(offsets) >= -1e-9, kind


def test_mirrored_two_pin_route_preserves_base_geometry(tmp_path):
    gds = _gf_layout(
        tmp_path / "top.gds",
        {"E": [("q0", 0, 0), ("q1", 0, 10)]},
        [("E", kdb.Trans(2, True, 60000, 60000))],
        foreign=(GF_M3, kdb.DBox(58.60, 65, 58.82, 66)),
    )
    output = str(tmp_path / "routed.gds")
    pins = [_gf_label("E", "q0"), _gf_label("E", "q1")]
    report = route(_gf_request(gds, [_gf_net(pins)], output))
    points = [[59, 61], [59.28, 61], [59.28, 71], [59, 71]]
    assert report["status"] == "clean"
    assert report["routes"][0]["points_um"] == points
    assert report["routes"][0]["length_um"] == pytest.approx(10.56)
    layout = kdb.Layout()
    layout.read(output)
    paths = [
        s.dpath
        for s in layout.top_cell().shapes(layout.layer(*GF_M3)).each()
        if s.is_path()
    ]
    assert [[[p.x, p.y] for p in path.each_point()] for path in paths] == [points]


def test_repeated_two_pin_label_writes_zero_length_route(tmp_path):
    gds = _gf_layout(
        tmp_path / "top.gds",
        {"E": [("q0", 0, 0)]},
        [("E", kdb.Trans(2, True, 60000, 60000))],
    )
    output = str(tmp_path / "routed.gds")
    pin = _gf_label("E", "q0")
    report = route(_gf_request(gds, [_gf_net([pin, pin])], output))
    assert report["status"] == "clean"
    row = report["routes"][0]
    assert row["length_um"] == 0 and row["points_um"] == [[59, 61], [59, 61]]
    assert (
        row["endpoints"] == [{"cell": "E", "label": "q0", "x_um": 59, "y_um": 61}] * 2
    )
    layout = kdb.Layout()
    layout.read(output)
    top = layout.top_cell()
    for via in (GF_VIA1, (38, 0)):
        cuts = [s.bbox() for s in top.shapes(layout.layer(*via)).each()]
        assert cuts == [kdb.Box(58870, 60870, 59130, 61130)] * 2
    labels = [s.text for s in top.shapes(layout.layer(42, 10)).each()]
    assert [(label.string, label.x, label.y) for label in labels] == [
        ("n1", 59000, 61000)
    ]


@pytest.mark.parametrize("count", [3, 4])
@pytest.mark.parametrize("kind", ["label", "position"])
def test_repeated_multipin_single_pad_writes_via_stack_and_label(tmp_path, count, kind):
    """When every entry in a 3+-pin net resolves to one port, it still draws
    the zero-length via stack and single net label and keeps all endpoints."""
    gds = _gf_layout(
        tmp_path / "top.gds",
        {"A": [("p1", 0, 0)]},
        [("A", kdb.Trans(0, False, 0, 0))],
    )
    output = str(tmp_path / f"routed_{kind}_{count}.gds")
    pin = _gf_label("A", "p1") if kind == "label" else _gf_position("A", 1, 1)
    expected_label = "p1" if kind == "label" else None
    report = route(_gf_request(gds, [_gf_net([pin] * count)], output))
    assert report["status"] == "clean"
    row = report["routes"][0]
    expected_ep = {"cell": "A", "label": expected_label, "x_um": 1.0, "y_um": 1.0}
    assert row["length_um"] == 0
    assert row["endpoints"] == [expected_ep] * count
    assert row["legs"] == [
        {
            "points_um": [[1.0, 1.0], [1.0, 1.0]],
            "length_um": 0,
            "endpoints": [expected_ep, expected_ep],
        }
    ]
    layout = kdb.Layout()
    layout.read(output)
    top = layout.top_cell()
    for via in (GF_VIA1, (38, 0)):
        cuts = [s.bbox() for s in top.shapes(layout.layer(*via)).each()]
        assert cuts == [kdb.Box(870, 870, 1130, 1130)] * 2
    assert top.shapes(layout.layer(*GF_M3)).size() == 3
    labels = [s.text for s in top.shapes(layout.layer(42, 10)).each()]
    assert [(label.string, label.x, label.y) for label in labels] == [
        ("n1", 1000, 1000)
    ]


def _routed_geometry(gds):
    """The written top cell's route geometry: via cuts, Metal3 shapes, labels."""
    layout = kdb.Layout()
    layout.read(gds)
    top = layout.top_cell()

    def boxes(layer):
        return sorted(
            (s.bbox().left, s.bbox().bottom, s.bbox().right, s.bbox().top)
            for s in top.shapes(layout.layer(*layer)).each()
        )

    labels = sorted(
        (s.text.string, s.text.x, s.text.y)
        for s in top.shapes(layout.layer(42, 10)).each()
    )
    return {
        "via1": boxes(GF_VIA1),
        "via2": boxes((38, 0)),
        "metal3": boxes(GF_M3),
        "labels": labels,
    }


@pytest.mark.parametrize("kind", ["label", "position"])
def test_omitted_direction_is_the_same_pin_as_an_explicit_default(tmp_path, kind):
    """``direction_deg`` defaults to 0, so a pin that omits it and a repeat of
    it that spells out ``0`` are one pin: one via stack, one net label and one
    connection in the spanning tree, whichever copy comes first."""
    gds = _gf_layout(tmp_path / "top.gds", CELLS_A_B, PLACED_A_B)

    def pin_a(direction):
        if kind == "label":
            return _gf_label("A", "p1", direction)
        return _gf_position("A", 1, 1, direction)

    def run(first, second):
        output = str(tmp_path / f"routed_{kind}_{first}_{second}.gds")
        pins = [pin_a(first), pin_a(second), _gf_label("B", "p2", 180)]
        report = route(_gf_request(gds, [_gf_net(pins)], output))
        assert report["status"] == "clean"
        return report["routes"], _routed_geometry(output)

    baseline_routes, baseline_geometry = run(None, None)
    row = baseline_routes[0]
    assert [leg["length_um"] for leg in row["legs"]] == [60]
    assert len(row["endpoints"]) == 3
    assert len(baseline_geometry["via1"]) == len(baseline_geometry["via2"]) == 2
    assert len(baseline_geometry["metal3"]) == 3
    assert len(baseline_geometry["labels"]) == 1
    for spelling in [(0, 0), (None, 0), (0, None)]:
        assert run(*spelling) == (baseline_routes, baseline_geometry), spelling


@pytest.mark.parametrize("x_um, y_um", [(1e308, 1), (1, -1e308), (4294968.296, 1)])
def test_off_layout_position_returns_json_error(tmp_path, capsys, x_um, y_um):
    gds = _gf_layout(tmp_path / "top.gds", CELLS_A_B, PLACED_A_B)
    pin = _gf_position("A", x_um, y_um)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(_gf_request(gds, [_gf_net([pin, _gf_label("B", "p2")])]))
    )
    args = create_parser().parse_args(["route", str(request), "--format", "json"])
    assert args.func(args) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "unknown_pin"
    assert {k: error[k] for k in pin} == pin


@pytest.mark.parametrize(
    "a_trans",
    [
        pytest.param(kdb.Trans(0, False, 0, 0), id="none"),
        pytest.param(kdb.Trans(0, True, 0, 2000), id="mirror_y"),
    ],
)
@pytest.mark.parametrize("order", ["label_first", "position_first"])
@pytest.mark.parametrize(
    "others",
    [
        pytest.param([], id="two_pin"),
        pytest.param([_gf_label("B", "p2", 180)], id="three_pin"),
        pytest.param(
            [_gf_label("B", "p2", 180), _gf_label("B", "p3", 180)], id="four_pin"
        ),
    ],
)
def test_label_and_position_spellings_of_one_pad_are_one_pin(
    tmp_path, a_trans, order, others
):
    """``A.p1`` named once by its label and once by its child-local point is
    one pin, like the same spelling twice: no zero-length leg, no second via
    stack, and the net label stays where the single-spelling net puts it.
    Each endpoint still reports the spelling it was requested with."""
    gds = _gf_layout(tmp_path / "top.gds", CELLS_A_B, [("A", a_trans), PLACED_A_B[1]])
    by_label, by_position = _gf_label("A", "p1"), _gf_position("A", 1, 1)

    def run(name, pins_a):
        output = str(tmp_path / f"routed_{name}.gds")
        report = route(_gf_request(gds, [_gf_net(pins_a + others)], output))
        assert report["status"] == "clean", name
        return report["routes"], _routed_geometry(output)

    def without_labels(routes):
        rows = json.loads(json.dumps(routes))
        for row in rows:
            for endpoint in row["endpoints"] + [
                e for leg in row.get("legs", []) for e in leg["endpoints"]
            ]:
                del endpoint["label"]
        return rows

    mixed = [by_label, by_position]
    if order == "position_first":
        mixed.reverse()
    baseline_routes, baseline_geometry = run("label_twice", [by_label, by_label])
    routes, geometry = run(order, mixed)
    assert geometry == baseline_geometry
    assert without_labels(routes) == without_labels(baseline_routes)
    row = routes[0]
    if others:
        assert len(row["legs"]) == len(others)
        assert all(leg["length_um"] > 0 for leg in row["legs"])
    assert len(geometry["labels"]) == 1
    assert [e["label"] for e in row["endpoints"][:2]] == [
        pin.get("label") for pin in mixed
    ]


def test_route_access_port_keeps_four_cuts_per_layer(tmp_path):
    gds = _gf_layout(tmp_path / "pads.gds", CELLS_A_B, PLACED_A_B)
    output = str(tmp_path / "routed.gds")
    access = {
        **_gf_label("A", "p1"),
        "access": {"up_to": "metal3", "via_array": [2, 2]},
    }
    pins = [access, _gf_label("B", "p2", 180)]
    report = route(_gf_request(gds, [_gf_net(pins)], output))
    assert report["status"] == "clean"
    geometry = _routed_geometry(output)
    for layer in ("via1", "via2"):
        cuts_at_a = [tuple(box) for box in geometry[layer] if box[2] < 10000]
        assert len(cuts_at_a) == len(set(cuts_at_a)) == 4


@pytest.mark.parametrize("order", ["label_first", "position_first"])
def test_access_landing_and_a_bare_position_pin_there_are_two_pins(tmp_path, order):
    """A label with ``access`` lands on a pad of its own, so a bare position pin
    at that landing point is a second pin, not a second spelling of the first:
    the net writes the array's four corner cuts *and* the bare pin's one centre
    cut on every via layer, whichever spelling comes first. The router may write
    a cut both pins ask for twice, so the cuts are compared as a set."""
    gds = _gf_layout(tmp_path / "pads.gds", CELLS_A_B, PLACED_A_B)
    access = {
        **_gf_label("A", "p1"),
        "access": {"up_to": "metal3", "via_array": [2, 2]},
    }
    others = [_gf_label("B", "p2", 180)]

    def run(name, pins_a):
        output = str(tmp_path / f"routed_{name}.gds")
        report = route(_gf_request(gds, [_gf_net(pins_a + others)], output))
        assert report["status"] == "clean", name
        return report["routes"][0], _routed_geometry(output)

    def cuts_at_a(geometry, layer):
        return {tuple(box) for box in geometry[layer] if box[2] < 10000}

    array_row, array_only = run("array_only", [access])
    landing = next(e for e in array_row["endpoints"] if e["cell"] == "A")
    position = _gf_position("A", landing["x_um"], landing["y_um"])
    _row, bare_only = run("bare_only", [position])

    mixed = [access, position]
    if order == "position_first":
        mixed.reverse()
    row, geometry = run(order, mixed)

    for layer in ("via1", "via2"):
        corners, centre = cuts_at_a(array_only, layer), cuts_at_a(bare_only, layer)
        assert len(corners) == 4 and len(centre) == 1
        assert cuts_at_a(geometry, layer) == corners | centre
        assert len(cuts_at_a(geometry, layer)) == 5
    assert [e["label"] for e in row["endpoints"]] == [
        pin.get("label") for pin in mixed + others
    ]
