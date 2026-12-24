"""Per-array placement limit for `klt draw` (issue #10412).

`klt draw` expands a `shapes[].array` into one inserted shape per placement,
so `count: [nx, ny]` costs `nx * ny` insertions whatever area the array covers:
a zero pitch stacks every placement on the same spot. The count used to be
bounded only by "positive integer", so an oversized request spent its time and
memory before any error could be reported. These tests pin the inclusive
ceiling on `nx * ny`, the refusal before any layout exists, and the counting of
coincident placements within the ceiling.

The boundary cases run against a small test-only ceiling so they take a few
placements instead of a million.
"""

import json

import klayout.db as kdb
import pytest

from klayout_tools import draw_validation
from klayout_tools.cli import main
from klayout_tools.draw import REQUEST_SCHEMA, DrawError, draw

#: Test-only ceiling: 5 x 1 is the last accepted array, 2 x 3 the first refused.
_CEILING = 5

_LAYER = [41, 0]
_GEOMETRIES = {
    "rect": {"rect_um": [0.0, 0.0, 0.2, 0.2]},
    "polygon": {"polygon_um": [[0, 0], [0.2, 0], [0.2, 0.2], [0, 0.2]]},
}
_PITCHES = {"zero_pitch": [0, 0], "nonzero_pitch": [1.0, 1.0]}

_BY_GEOMETRY_AND_PITCH = [
    pytest.param(geometry, pitch, id=f"{geometry_id}-{pitch_id}")
    for geometry_id, geometry in _GEOMETRIES.items()
    for pitch_id, pitch in _PITCHES.items()
]


@pytest.fixture
def small_ceiling(monkeypatch):
    monkeypatch.setattr(draw_validation, "MAX_ARRAY_PLACEMENTS", _CEILING)


def _array_shape(geometry, pitch, count):
    return {
        "layer": _LAYER,
        **geometry,
        "array": {"pitch_um": pitch, "count": count},
    }


def _valid_then(shape):
    """A request whose first shape is valid, so the array under test is second."""
    return {"shapes": [{"layer": [1, 0], "rect_um": [0, 0, 1, 1]}, shape]}


def _draw(tmp_path, params):
    output = tmp_path / "out.gds"
    request = {
        "schema": REQUEST_SCHEMA,
        "params": params,
        "options": {"output": str(output)},
    }
    return draw(request), output


def _shape_count_on_layer(path):
    layout = kdb.Layout()
    layout.read(str(path))
    return layout.top_cell().shapes(layout.layer(*_LAYER)).size()


def test_limit_is_one_million_placements():
    assert draw_validation.MAX_ARRAY_PLACEMENTS == 1_000_000


def test_documented_via_farm_fits_the_limit(tmp_path):
    """The 71 x 71 via farm of `docs/cli/draw.md` stays well inside the limit."""
    report, _ = _draw(
        tmp_path,
        {"shapes": [_array_shape(_GEOMETRIES["rect"], [0.86, 0.86], [71, 71])]},
    )
    assert report["shape_count"] == 5041


@pytest.mark.parametrize("count", [[1_000_001, 1], [1001, 1000], [10**5000, 10**5000]])
def test_array_above_the_limit_is_refused(tmp_path, count):
    """One placement over the limit is refused without being expanded. The last
    case is a count too large to print: it must still be a `DrawError`, not a
    `ValueError` from formatting the product into the message."""
    params = _valid_then(_array_shape(_GEOMETRIES["rect"], [0, 0], count))
    with pytest.raises(
        DrawError, match=r"shape\[1\]\.array\.count must satisfy nx \* ny <= 1000000 "
    ):
        _draw(tmp_path, params)
    assert not (tmp_path / "out.gds").exists()


@pytest.mark.usefixtures("small_ceiling")
@pytest.mark.parametrize("geometry, pitch", _BY_GEOMETRY_AND_PITCH)
@pytest.mark.parametrize("count", [[5, 1], [1, 5]])
def test_array_at_the_ceiling_counts_every_placement(tmp_path, geometry, pitch, count):
    """The ceiling is inclusive, and each placement is written and counted --
    at zero pitch all five are coincident and still five shapes."""
    report, output = _draw(tmp_path, {"shapes": [_array_shape(geometry, pitch, count)]})

    assert report["shape_count"] == _CEILING
    assert report["layers"] == [
        {"layer": 41, "datatype": 0, "name": None, "shapes": _CEILING}
    ]
    assert _shape_count_on_layer(output) == _CEILING


@pytest.mark.usefixtures("small_ceiling")
@pytest.mark.parametrize("geometry, pitch", _BY_GEOMETRY_AND_PITCH)
def test_array_above_the_ceiling_is_refused_by_index(tmp_path, geometry, pitch):
    """2 x 3 is one placement over a ceiling of five, for either geometry at
    either pitch. The error names the offending entry, which follows a valid
    shape, and the limit."""
    params = _valid_then(_array_shape(geometry, pitch, [2, 3]))
    with pytest.raises(
        DrawError, match=r"shape\[1\]\.array\.count must satisfy nx \* ny <= 5 "
    ):
        _draw(tmp_path, params)
    assert not (tmp_path / "out.gds").exists()


@pytest.mark.usefixtures("small_ceiling")
def test_oversized_array_is_refused_before_a_layout_exists(tmp_path, monkeypatch):
    """Every array count is checked during request validation, so the valid
    shape ahead of the oversized array is never inserted: the refusal comes
    before `draw` creates the layout it would insert into."""

    def _no_layout(*args, **kwargs):
        raise AssertionError("layout created before array counts were checked")

    monkeypatch.setattr(kdb, "Layout", _no_layout)
    params = _valid_then(_array_shape(_GEOMETRIES["rect"], [0, 0], [2, 3]))
    with pytest.raises(DrawError, match=r"shape\[1\]\.array\.count"):
        _draw(tmp_path, params)


@pytest.mark.usefixtures("small_ceiling")
@pytest.mark.parametrize("pitch", list(_PITCHES.values()), ids=list(_PITCHES))
def test_cli_oversized_array_is_a_single_error_envelope(tmp_path, capsys, pitch):
    """`klt draw --format json` exits 1 with empty stdout and one JSON envelope
    on stderr, and leaves an existing file at the output path as it was."""
    params_file = tmp_path / "p.json"
    params_file.write_text(
        json.dumps(_valid_then(_array_shape(_GEOMETRIES["rect"], pitch, [2, 3])))
    )
    output = tmp_path / "out.gds"
    output.write_bytes(b"previous contents")

    code = main(
        ["draw", "--params", str(params_file), "-o", str(output), "--format", "json"]
    )

    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    # Parsing the whole of stderr is the "single envelope" check.
    error = json.loads(captured.err)
    assert error["error"]["command"] == "draw"
    assert (
        "shape[1].array.count must satisfy nx * ny <= 5 " in error["error"]["message"]
    )
    assert output.read_bytes() == b"previous contents"
