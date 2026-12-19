"""``klt route`` request parsing rejects non-finite / oversized numbers (#6227)
and parses N-pin nets, label pins and position pins (#8241)."""

import pytest

from klayout_tools.route_request import RouteError, parse_request

LAYERS = [{"layer": 68, "datatype": 5}]
WIDTH_MSG = r"request\.routing\.width_um is required \(a number > 0\)"
DIR_MSG = r"direction_deg must be one of 0, 90, 180, 270"
PINS_MSG = r"request\.nets\[0\]\.pins must have at least two pins"
X_MSG = r"pins\[0\]\.x_um is required \(a finite number"
COORD_MSG = r"pins\[0\]\.y_um is required \(a finite number"
MIXED_MSG = (
    r"pins\[0\] mixes label field\(s\) label with position field\(s\) x_um, y_um"
)
LAYER_MSG = r"pins\[0\]\.layer must be a JSON object with integer 'layer'/'datatype'"


def _label_pin(cell, label, **extra):
    return {"cell": cell, "label": label, "layers": LAYERS, **extra}


def _position_pin(cell="cell_b", **extra):
    return {"cell": cell, "x_um": 1.0, "y_um": 2.0, **extra}


def _pair(first):
    """``first`` plus a valid second pin, so a one-pin error is the pin's own."""
    return [first, _label_pin("cell_a", "OUT")]


def _request(*, width_um=0.14, direction_deg=90, pins=None):
    return {
        "layout": {"gds_path": "top.gds", "top_cell": "chip_top"},
        "pdk": {"variant": "sky130A"},
        "routing": {"layer_role": "metal2", "width_um": width_um},
        "nets": [
            {
                "net": "LINK",
                "pins": pins
                if pins is not None
                else [
                    _label_pin("cell_a", "OUT", direction_deg=direction_deg),
                    _label_pin("cell_b", "IN"),
                ],
            }
        ],
    }


def test_valid_values_unchanged(tmp_path):
    parsed = parse_request(_request(), str(tmp_path))
    assert parsed["width_um"] == 0.14


@pytest.mark.parametrize(
    "bad", [10**400, -(10**400), float("inf"), float("-inf"), float("nan")]
)
def test_non_finite_width_is_a_route_error(tmp_path, bad):
    with pytest.raises(RouteError, match=WIDTH_MSG):
        parse_request(_request(width_um=bad), str(tmp_path))


@pytest.mark.parametrize("bad", [10**400, -(10**400), float("inf"), float("nan")])
def test_non_finite_direction_is_a_route_error(tmp_path, bad):
    with pytest.raises(RouteError, match=DIR_MSG):
        parse_request(_request(direction_deg=bad), str(tmp_path))


# --- N-pin nets (#8241) -------------------------------------------------------


@pytest.mark.parametrize("count", [2, 3, 5])
def test_two_or_more_pins_accepted(tmp_path, count):
    pins = [_label_pin("cell_a", f"P{i}") for i in range(count)]
    parsed = parse_request(_request(pins=pins), str(tmp_path))
    assert [pin["port_key"] for pin in parsed["nets"][0]["pins"]] == [
        f"P{i}" for i in range(count)
    ]


@pytest.mark.parametrize("pins", ["missing", [], [_label_pin("cell_a", "ONLY")]])
def test_fewer_than_two_pins_is_a_route_error(tmp_path, pins):
    request = _request()
    if pins == "missing":
        del request["nets"][0]["pins"]
    else:
        request["nets"][0]["pins"] = pins
    with pytest.raises(RouteError, match=PINS_MSG):
        parse_request(request, str(tmp_path))


# --- position pins (#8241) ----------------------------------------------------


def test_position_pin_parsed_with_coordinate_port_key(tmp_path):
    pins = [_position_pin("cell_a", x_um=1, direction_deg=180), _position_pin()]
    parsed = parse_request(_request(pins=pins), str(tmp_path))
    assert parsed["nets"][0]["pins"] == [
        {
            "cell": "cell_a",
            "x_um": 1.0,
            "y_um": 2.0,
            "layer": None,
            "direction_deg": 180,
            "port_key": "(1.0, 2.0)",
        },
        {
            "cell": "cell_b",
            "x_um": 1.0,
            "y_um": 2.0,
            "layer": None,
            "direction_deg": None,
            "port_key": "(1.0, 2.0)",
        },
    ]


def test_position_pin_layer_parsed_like_a_layers_item(tmp_path):
    pins = [_position_pin(layer={"layer": 68, "datatype": 20}), _position_pin()]
    parsed = parse_request(_request(pins=pins), str(tmp_path))
    assert parsed["nets"][0]["pins"][0]["layer"] == (68, 20)
    assert parsed["nets"][0]["pins"][1]["layer"] is None


@pytest.mark.parametrize(
    "layer",
    [68, "68/20", {"layer": 68}, {"layer": 68.0, "datatype": 20}, [68, 20]],
)
def test_position_pin_bad_layer_is_a_route_error(tmp_path, layer):
    with pytest.raises(RouteError, match=LAYER_MSG):
        parse_request(_request(pins=_pair(_position_pin(layer=layer))), str(tmp_path))


def test_position_pin_layer_unknown_field_is_a_route_error(tmp_path):
    layer = {"layer": 68, "datatype": 20, "bogus": 1}
    with pytest.raises(
        RouteError, match=r"pins\[0\]\.layer has unknown field\(s\): bogus"
    ):
        parse_request(_request(pins=_pair(_position_pin(layer=layer))), str(tmp_path))


@pytest.mark.parametrize(
    "bad", [10**400, -(10**400), float("inf"), float("nan"), None, "1.0", True]
)
def test_non_finite_position_is_a_route_error(tmp_path, bad):
    with pytest.raises(RouteError, match=X_MSG):
        parse_request(_request(pins=_pair(_position_pin(x_um=bad))), str(tmp_path))


def test_missing_y_um_is_a_route_error(tmp_path):
    with pytest.raises(RouteError, match=COORD_MSG):
        parse_request(
            _request(pins=_pair({"cell": "cell_b", "x_um": 1.0})), str(tmp_path)
        )


@pytest.mark.parametrize(
    "mixed",
    [
        {"label": "OUT", "x_um": 1.0, "y_um": 2.0},
        {"x_um": 1.0, "y_um": 2.0, "layers": LAYERS},
        {"x_um": 1.0, "y_um": 2.0, "access": {"up_to": "metal3"}},
        {"label": "OUT", "layers": LAYERS, "layer": {"layer": 68, "datatype": 20}},
    ],
)
def test_mixed_label_and_position_fields_rejected(tmp_path, mixed):
    with pytest.raises(RouteError, match=r"mixes label field\(s\) .* with position"):
        parse_request(_request(pins=_pair({"cell": "cell_b", **mixed})), str(tmp_path))


def test_mixed_fields_message_names_both_sides(tmp_path):
    with pytest.raises(RouteError, match=MIXED_MSG):
        parse_request(
            _request(
                pins=_pair({"cell": "cell_b", "label": "OUT", "x_um": 1, "y_um": 2})
            ),
            str(tmp_path),
        )


def test_pin_with_neither_label_nor_position_keeps_label_error(tmp_path):
    with pytest.raises(RouteError, match=r"pins\[0\]\.label is required"):
        parse_request(_request(pins=_pair({"cell": "cell_b"})), str(tmp_path))


def test_unknown_pin_field_is_rejected(tmp_path):
    with pytest.raises(RouteError, match=r"unknown field\(s\): x"):
        parse_request(
            _request(pins=_pair({"cell": "cell_b", "x": 1.0, "y_um": 2.0})),
            str(tmp_path),
        )


def test_position_port_key_never_collides_with_a_label(tmp_path):
    key = "(1.0, 2.0)"
    pins = [_position_pin("cell_a"), _label_pin("cell_a", key)]
    parsed = parse_request(_request(pins=pins), str(tmp_path))
    assert parsed["nets"][0]["pins"][0]["port_key"] == f"@{key}"
    assert parsed["nets"][0]["pins"][1]["port_key"] == key
