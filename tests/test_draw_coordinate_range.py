"""Database-unit coordinate range for `klt draw` (issue #10296).

KLayout keeps a coordinate as a signed 32-bit database unit. A finite micron
coordinate whose rounded database unit falls outside that range used to
escape `draw()` as an uncaught `TypeError`/`RuntimeError`/`OverflowError`,
and an `array` whose instances left the range wrapped silently in the
written stream. These tests pin each refusal to field validation -- a
`DrawError` naming the field, before any geometry is built or placed -- and
keep the int32 boundary values accepted. Erase windows, which take a tighter
bound, are in `test_draw_erase_range.py`.
"""

import json
import re

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.draw import REQUEST_SCHEMA, DrawError, draw

_LAYER = [66, 20]

#: Micron values that round to the last database unit KLayout accepts, and to
#: the first it refuses, at the default `dbu_um` of 0.001.
_AT_MAX, _PAST_MAX = 2147483.647, 2147483.648
_AT_MIN, _PAST_MIN = -2147483.648, -2147483.649

_INT32_RANGE = "signed 32-bit database-unit range"


def _rect(**geometry):
    return {"shapes": [{"layer": _LAYER, **geometry}]}


#: One request template per coordinate field, with a single argument for the
#: value under test, and the ``DrawError`` text that must name that slot.
_SITES = {
    "rect_um": (
        lambda x: _rect(rect_um=[0, 0, x, 2.0]),
        r"shape\[0\]\.rect_um\[2\]",
    ),
    "polygon_um": (
        lambda x: _rect(polygon_um=[[x, 1], [0, 0], [1, 0]]),
        r"shape\[0\]\.polygon_um\[0\]\[0\]",
    ),
    "array_pitch_um": (
        lambda x: _rect(
            rect_um=[0, 0, 1, 1], array={"pitch_um": [x, 0.86], "count": [1, 1]}
        ),
        r"shape\[0\]\.array\.pitch_um\[0\]",
    ),
    "label_at_um": (
        lambda x: {
            "shapes": [{"layer": _LAYER, "rect_um": [0, 0, 1, 1]}],
            "labels": [{"layer": _LAYER, "text": "IN", "at_um": [x, 0.5]}],
        },
        r"label\[0\]\.at_um\[0\]",
    ),
}


def _request(params, output):
    return {
        "schema": REQUEST_SCHEMA,
        "params": params,
        "options": {"output": str(output)},
    }


def _draw(tmp_path, params):
    output = tmp_path / "out.gds"
    return draw(_request(params, output)), output


def _widest(path):
    """The coordinate of greatest magnitude written in the top cell."""
    layout = kdb.Layout()
    layout.read(str(path))
    extents = []
    for shape in layout.top_cell().shapes(layout.layer(*_LAYER)).each():
        if shape.is_text():
            point = shape.text.position()
            extents += [abs(point.x), abs(point.y)]
        else:
            box = shape.bbox()
            extents += [abs(box.left), abs(box.bottom), abs(box.right), abs(box.top)]
    return max(extents)


def _error_message(params, tmp_path, capsys):
    """Run ``klt draw --format json``; return the lone envelope's message."""
    params_file = tmp_path / "p.json"
    params_file.write_text(json.dumps(params))
    output = tmp_path / "out.gds"
    code = main(
        ["draw", "--params", str(params_file), "-o", str(output), "--format", "json"]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert not output.exists()
    error = json.loads(captured.err)
    assert error["error"]["command"] == "draw"
    return error["error"]["message"]


# --------------------------------------------------------------------------- #
# Coordinate fields: the bound is on the rounded database unit
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("site", list(_SITES))
@pytest.mark.parametrize(
    "value, dbu", [(_AT_MAX, 2**31 - 1), (_AT_MIN, 2**31)], ids=["max", "min"]
)
def test_int32_boundary_value_is_written(tmp_path, site, value, dbu):
    """Both boundary values stay accepted for ordinary geometry and labels."""
    params, _ = _SITES[site]

    report, output = _draw(tmp_path, params(value))

    assert report["shape_count"] == 1
    assert _widest(output) == (1000 if site == "array_pitch_um" else dbu)


@pytest.mark.parametrize("site", list(_SITES))
@pytest.mark.parametrize("value", [_PAST_MAX, _PAST_MIN], ids=["past_max", "past_min"])
def test_one_database_unit_beyond_int32_is_a_draw_error(tmp_path, site, value):
    params, match = _SITES[site]

    with pytest.raises(DrawError, match=match) as excinfo:
        _draw(tmp_path, params(value))

    assert _INT32_RANGE in str(excinfo.value)
    assert not (tmp_path / "out.gds").exists()


@pytest.mark.parametrize("site", list(_SITES))
@pytest.mark.parametrize("value", [4e6, -4e6, 1e9, 1e18, 1e308], ids=repr)
def test_every_escape_class_is_a_draw_error_naming_the_field(tmp_path, site, value):
    """`4e6` to `1e9` raised TypeError, `1e18` a RuntimeError and `1e308` an
    OverflowError from the division itself, each as a traceback."""
    params, match = _SITES[site]

    with pytest.raises(DrawError, match=match):
        _draw(tmp_path, params(value))

    assert not (tmp_path / "out.gds").exists()


def test_the_bound_is_on_the_rounded_database_unit(tmp_path):
    """`2147483.6475` is below the limit as a float quotient but rounds, half
    to even, onto 2**31; `2147483.6465` rounds down and is written."""
    params, match = _SITES["rect_um"]

    with pytest.raises(DrawError, match=match):
        _draw(tmp_path, params(2147483.6475))
    assert not (tmp_path / "out.gds").exists()

    _, output = _draw(tmp_path, params(2147483.6465))
    assert _widest(output) == 2147483646


@pytest.mark.parametrize("site", list(_SITES))
def test_tiny_dbu_reaches_the_bound_with_ordinary_coordinates(tmp_path, site):
    """`1e-30` is encodable in the GDS2 UNITS record, and `1 um` is `1e30`
    database units there: the first non-zero coordinate is refused."""
    params, _ = _SITES[site]
    request = params(1)
    request["dbu_um"] = 1e-30

    with pytest.raises(DrawError) as excinfo:
        _draw(tmp_path, request)

    message = str(excinfo.value)
    assert re.match(r"(shape|label)\[\d+\]", message)
    assert _INT32_RANGE in message
    assert message.endswith("at dbu_um 1e-30")
    assert not (tmp_path / "out.gds").exists()


@pytest.mark.parametrize("site", list(_SITES))
@pytest.mark.parametrize(
    "value", [_PAST_MAX, 4e6], ids=["one_database_unit_beyond", "far_beyond"]
)
def test_cli_out_of_range_coordinate_is_a_single_error_envelope(
    tmp_path, capsys, site, value
):
    """The whole of stderr is one envelope: a traceback line is not JSON."""
    params, match = _SITES[site]

    message = _error_message(params(value), tmp_path, capsys)

    assert re.search(match, message)


def _bar(x):
    return {"layer": _LAYER, "rect_um": [0, 0, x, 1]}


def test_base_dbu_decides_the_range(tmp_path):
    """With a base, its database unit bounds the coordinates: `1e7 um` is `2e9`
    database units at 0.005 and in range, but `1e10` at the default."""

    def base(dbu_um):
        path = tmp_path / f"base-{dbu_um}.gds"
        draw(_request({"dbu_um": dbu_um, "shapes": [_bar(10 * dbu_um)]}, path))
        return str(path)

    _, output = _draw(tmp_path, {"base_gds": base(0.005), "shapes": [_bar(1e7)]})
    assert _widest(output) == 2_000_000_000
    output.unlink()

    params = {"base_gds": base(0.0005), "shapes": [_bar(1.5e6)]}
    with pytest.raises(DrawError, match=r"shape\[0\]\.rect_um\[2\].*at dbu_um 0\.0005"):
        _draw(tmp_path, params)
    assert not (tmp_path / "out.gds").exists()


# --------------------------------------------------------------------------- #
# Arrays: instance offsets and placed geometry, from the extremes
# --------------------------------------------------------------------------- #

_GEOMETRY = "instance geometry coordinate of {} dbu on the {} axis".format
_OFFSET = "instance offset of {} dbu on the {} axis".format
_MAX, _MIN = 2**31 - 1, 2**31
_UNIT = (0, 0, 1, 1)
_MIRROR = (-1, 0, 0, 1)
_ORIGIN = (0, 0, 0, 0)

#: The issue's silent-wrap input: every coordinate fits int32, and only the
#: geometry the third instance is moved to leaves it. The ``wrap`` rows vary
#: it by sign and axis.
_WRAP_RECT = (2000000, 0, 2100000, 1)
_WRAP_MIRROR = (-2100000, 0, -2000000, 1)
_WRAP_PITCH = (100000, 2)

#: ``id: (rect_um, pitch_um, count, expected)``. ``expected`` is the
#: ``DrawError`` text, or the widest coordinate of the instances written.
_ARRAYS = {
    "geometry_x_at_limit": (_UNIT, (2147482.647, 0), (2, 1), _MAX),
    "geometry_x_beyond": (_UNIT, (2147482.648, 0), (2, 1), _GEOMETRY(_MAX + 1, "x")),
    "geometry_x_negative_at_limit": (_MIRROR, (-2147482.648, 0), (2, 1), _MIN),
    "geometry_x_negative_beyond": (
        _MIRROR,
        (-2147482.649, 0),
        (2, 1),
        _GEOMETRY(-_MIN - 1, "x"),
    ),
    "geometry_y_at_limit": (_UNIT, (0, 2147482.647), (1, 2), _MAX),
    "geometry_y_beyond": (_UNIT, (0, 2147482.648), (1, 2), _GEOMETRY(_MAX + 1, "y")),
    "offset_x_at_limit": (_ORIGIN, (2147483.647, 0), (2, 1), _MAX),
    "offset_x_beyond": (_ORIGIN, (1073741.824, 0), (3, 1), _OFFSET(_MAX + 1, "x")),
    "offset_negative_pitch": (
        _ORIGIN,
        (-2147483.647, 0),
        (3, 1),
        _OFFSET(-2 * _MAX, "x"),
    ),
    "wrap": (_WRAP_RECT, _WRAP_PITCH, (3, 1), _GEOMETRY(2300000000, "x")),
    "wrap_negative_pitch": (
        _WRAP_MIRROR,
        (-100000, 2),
        (3, 1),
        _GEOMETRY(-2300000000, "x"),
    ),
    "wrap_y_axis": (
        (0, 2000000, 1, 2100000),
        (2, 100000),
        (1, 3),
        _GEOMETRY(2300000000, "y"),
    ),
}


@pytest.mark.parametrize(
    "rect, pitch, count, expected", list(_ARRAYS.values()), ids=list(_ARRAYS)
)
def test_array_placement_is_bounded_by_int32(tmp_path, rect, pitch, count, expected):
    """An array is refused, naming ``shape[i].array``, when an instance offset
    or the geometry it places would leave int32; nothing is wrapped."""
    array = {"pitch_um": list(pitch), "count": list(count)}
    params = {"shapes": [{"layer": _LAYER, "rect_um": list(rect), "array": array}]}

    if isinstance(expected, int):
        report, output = _draw(tmp_path, params)
        assert report["shape_count"] == count[0] * count[1]
        assert _widest(output) == expected
        return

    with pytest.raises(DrawError, match=r"shape\[0\]\.array") as excinfo:
        _draw(tmp_path, params)
    assert expected in str(excinfo.value)
    assert not (tmp_path / "out.gds").exists()


def test_polygon_array_wrap_is_refused(tmp_path):
    params = {
        "shapes": [
            {
                "layer": _LAYER,
                "polygon_um": [[2000000, 0], [2100000, 0], [2100000, 1]],
                "array": {"pitch_um": list(_WRAP_PITCH), "count": [3, 1]},
            }
        ]
    }

    with pytest.raises(DrawError, match=r"shape\[0\]\.array") as excinfo:
        _draw(tmp_path, params)

    assert _GEOMETRY(2300000000, "x") in str(excinfo.value)
    assert not (tmp_path / "out.gds").exists()


def test_cli_array_wrap_is_a_single_error_envelope(tmp_path, capsys):
    array = {"pitch_um": list(_WRAP_PITCH), "count": [3, 1]}
    shape = {"layer": _LAYER, "rect_um": _WRAP_RECT, "array": array}

    message = _error_message({"shapes": [shape]}, tmp_path, capsys)

    assert message.startswith("shape[0].array places an instance")
