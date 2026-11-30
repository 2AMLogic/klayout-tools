"""``klt route`` -- several pins on one cell, and ``direction_deg``'s frame
(#8241 review): pins that name the same place with a different ``layer``,
``direction_deg``, ``layers`` or ``access`` are distinct pins, each validated
and routed on its own, and ``direction_deg`` is in the cell's own frame.

Shares the hand-built gf180mcuD layout helpers of ``test_route_multipin``.
"""

import klayout.db as kdb
import pytest

from klayout_tools.route_labelled import RouteError, route
from test_route_multipin import (
    CELLS_A_B,
    GF_M1,
    GF_M2,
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


# --- direction_deg is in the cell's own frame ---------------------------------

_ORIENTATIONS = [
    pytest.param(kdb.Trans(0, False, 60000, 60000), id="none"),
    pytest.param(kdb.Trans(0, True, 60000, 60000), id="mirror_y"),
    pytest.param(kdb.Trans(2, True, 60000, 60000), id="mirror_x"),
    pytest.param(kdb.Trans(2, False, 60000, 60000), id="rotate_180"),
]


@pytest.mark.parametrize("trans", _ORIENTATIONS)
@pytest.mark.parametrize(
    "local_direction, local_vector, pad_pair",
    [
        pytest.param(0, (1, 0), [(0, 0), (0, 10)], id="east"),
        pytest.param(90, (0, 1), [(0, 0), (10, 0)], id="north"),
    ],
)
def test_direction_deg_is_in_the_cells_own_frame(
    tmp_path, trans, local_direction, local_vector, pad_pair
):
    """Both pins face ``local_direction`` of the cell; the route must leave
    them along that direction as the *instance's* transform (KLayout's own)
    carries it into the top cell -- for a position pin and a label pin."""
    pads = [(f"q{i}", x, y) for i, (x, y) in enumerate(pad_pair)]
    gds = _gf_layout(tmp_path / "top.gds", {"E": pads}, [("E", trans)])
    placed = trans * kdb.Vector(*local_vector)
    bare = _gf_layout(
        tmp_path / "bare.gds",
        {"E": [(None, x, y) for _label, x, y in pads]},
        [("E", trans)],
    )
    pins = {
        "position": [
            _gf_position("E", x + 1, y + 1, local_direction) for _l, x, y in pads
        ],
        "label": [_gf_label("E", label, local_direction) for label, _x, _y in pads],
    }
    for kind, layout_gds in (("position", bare), ("label", gds)):
        report = route(_gf_request(layout_gds, [_gf_net(pins[kind])]))
        assert report["status"] == "clean", kind
        row = report["routes"][0]
        start = row["endpoints"][0]
        offsets = [
            (x - start["x_um"]) * placed.x + (y - start["y_um"]) * placed.y
            for x, y in row["points_um"]
        ]
        # Along the placed direction the path goes out and never behind it.
        assert max(offsets) > 0 and min(offsets) >= -1e-9, kind
