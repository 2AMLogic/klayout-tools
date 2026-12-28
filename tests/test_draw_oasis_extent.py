"""Read back integer geometry at the OASIS span limit and GDS2 extremes."""

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main

_LIMIT = 2**31 - 1


def _shape(kind, axis, lo, hi):
    def point(along, across):
        return (along, across) if axis == "x" else (across, along)

    if kind == "rect_um":
        coords = [*point(lo, 0), *point(hi, 10)]
    else:
        coords = [point(lo, 0), point(lo + 1, 10), point(hi, 3)]
    return {"layer": [66, 20], kind: coords}


def _run(output, shapes, **params):
    request = {"dbu_um": 1, "shapes": shapes, **params}
    return main(
        ["draw", "--params", json.dumps(request), "-o", str(output), "--format", "json"]
    )


def _read_geometry(output):
    layout = kdb.Layout()
    layout.read(str(output))
    (shape,) = layout.top_cell().shapes(layout.find_layer(66, 20)).each()
    if shape.is_box():
        box = shape.box
        return [box.left, box.bottom, box.right, box.top]
    return sorted((p.x, p.y) for p in shape.polygon.each_point_hull())


@pytest.mark.parametrize("kind", ["rect_um", "polygon_um"])
@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize(
    ("filename", "lo", "hi"),
    [("out.oas", -100, _LIMIT - 100), ("out.gds", -(2**31), _LIMIT)],
)
def test_exact_geometry(tmp_path, kind, axis, filename, lo, hi):
    output = tmp_path / filename
    shape = _shape(kind, axis, lo, hi)
    assert _run(output, [shape]) == 0
    expected = shape[kind] if kind == "rect_um" else sorted(shape[kind])
    assert _read_geometry(output) == expected


@pytest.mark.parametrize("kind", ["rect_um", "polygon_um"])
@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("seeded", [False, True])
def test_first_excess_span_preserves_output(tmp_path, capsys, kind, axis, seeded):
    output = tmp_path / "out.oas.gz"
    small = _shape("rect_um", axis, 0, 10)
    if seeded:
        assert _run(output, [small]) == 0
        original = output.read_bytes()
        capsys.readouterr()

    large = _shape(kind, axis, -100, _LIMIT - 99)
    assert _run(output, [small, large]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "draw"
    assert "shape[1]" in error["message"]
    assert "OASIS" in error["message"]
    if seeded:
        assert output.read_bytes() == original
        assert _read_geometry(output) == small["rect_um"]
    else:
        assert not output.exists()


@pytest.mark.parametrize(
    "shapes",
    [
        [_shape("rect_um", "x", -(2**31), -(2**31) + 8)],
        [_shape("rect_um", "x", -_LIMIT, -_LIMIT + 3), _shape("rect_um", "x", 1, 4)],
        [
            {
                **_shape("rect_um", "y", 0, 1),
                "array": {"count": [1, 3], "pitch_um": [0, -(2**30)]},
            }
        ],
    ],
)
def test_origin_and_relative_displacements(tmp_path, capsys, shapes):
    output = tmp_path / "out.oas"
    assert _run(output, shapes) == 1
    assert (
        f"shape[{len(shapes) - 1}]"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )
    assert not output.exists()


def test_array_and_label_at_limit(tmp_path, capsys):
    output = tmp_path / "out.oas"
    unit = _shape("rect_um", "x", 0, 10)
    unit["array"] = {"count": [2, 1], "pitch_um": [-(_LIMIT - 10), 0]}
    label = {"layer": [20, 0], "at_um": [10, 0], "text": "A"}
    assert _run(output, [unit], labels=[label]) == 0
    layout = kdb.Layout()
    layout.read(str(output))
    shapes = layout.top_cell().shapes(layout.find_layer(66, 20))
    assert sorted((s.box.left, s.box.right) for s in shapes.each()) == [
        (10 - _LIMIT, 20 - _LIMIT),
        (0, 10),
    ]
    (text,) = layout.top_cell().shapes(layout.find_layer(20, 0)).each()
    assert text.text_trans.disp == kdb.Vector(10, 0)
    original = output.read_bytes()
    capsys.readouterr()
    label["at_um"][0] += 1
    assert _run(output, [unit], labels=[label]) == 1
    assert "label[0]" in json.loads(capsys.readouterr().err)["error"]["message"]
    assert output.read_bytes() == original


@pytest.mark.parametrize("keep_hierarchy", [False, True])
def test_oversize_shape_in_base(tmp_path, capsys, keep_hierarchy):
    base = tmp_path / "base.gds"
    assert _run(base, [_shape("rect_um", "x", -100, _LIMIT - 99)]) == 0
    capsys.readouterr()
    output = tmp_path / "out.oas"
    small = _shape("rect_um", "x", 0, 1)
    assert _run(output, [small], base_gds=str(base), keep_hierarchy=keep_hierarchy) == 1
    err = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "base cell 'TOP'" in err and "shape[0]" in err
    assert not output.exists()


def _path_base(tmp_path, axis, start):
    """A base whose negative end extensions keep both end points off its box."""
    ends = [(start, 0), (start + 160, 0)]
    points = [kdb.Point(*(p if axis == "x" else p[::-1])) for p in ends]
    layout = kdb.Layout()
    layout.dbu = 1
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(66, 20)).insert(kdb.Path(points, 4, -20, -20))
    base = tmp_path / "base.gds"
    layout.write(str(base))
    return base, points


def _read_path(stream):
    layout = kdb.Layout()
    layout.read(str(stream))
    (shape,) = layout.top_cell().shapes(layout.find_layer(66, 20)).each()
    path = shape.path
    return list(path.each_point()), path.width, path.bgn_ext, path.end_ext


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("keep_hierarchy", [False, True])
@pytest.mark.parametrize("seeded", [False, True])
def test_base_path_point_beyond_its_box(tmp_path, capsys, axis, keep_hierarchy, seeded):
    base, points = _path_base(tmp_path, axis, -(2**31))
    assert _read_path(base) == (points, 4, -20, -20)
    output = tmp_path / "existing.oas"
    small = {**_shape("rect_um", "x", -1, 0), "layer": [2, 0]}
    if seeded:
        assert _run(output, [small]) == 0
        original = output.read_bytes()
        capsys.readouterr()

    assert _run(output, [small], base_gds=str(base), keep_hierarchy=keep_hierarchy) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert "base cell 'TOP' layer 66/20 shape[0]" in message
    assert f"OASIS {axis} span 2147483648 database units" in message
    if seeded:
        assert output.read_bytes() == original
    else:
        assert not output.exists()


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("start", [-_LIMIT, _LIMIT - 160])
def test_base_path_points_at_limit(tmp_path, axis, start):
    base, points = _path_base(tmp_path, axis, start)
    output = tmp_path / "out.oas"
    # Stay on the path's side of the origin so the path alone sets the span.
    corners = [0, 0, 1, 1] if start > 0 else [-1, -1, 0, 0]
    small = {"layer": [2, 0], "rect_um": corners}
    assert _run(output, [small], base_gds=str(base)) == 0
    assert _read_path(output) == (points, 4, -20, -20)


def test_base_array_checks_placement_origins(tmp_path, capsys):
    base = tmp_path / "base.gds"
    layout = kdb.Layout()
    layout.dbu = 1
    parent = layout.create_cell("TOP")
    child = layout.create_cell("CHILD")
    child.shapes(layout.layer(1, 0)).insert(kdb.Box(30, 30, 31, 31))
    parent.insert(
        kdb.CellInstArray(
            child.cell_index(),
            kdb.Trans(-_LIMIT, 0),
            kdb.Vector(0, 2),
            kdb.Vector(-1, 0),
            2,
            2,
        )
    )
    layout.write(str(base))
    output = tmp_path / "out.oas"
    assert (
        _run(
            output,
            [_shape("rect_um", "x", 0, 1)],
            base_gds=str(base),
            keep_hierarchy=True,
        )
        == 1
    )
    assert "instance[0]" in json.loads(capsys.readouterr().err)["error"]["message"]
    assert not output.exists()


def test_default_dbu_large_rectangle(tmp_path, capsys):
    output = tmp_path / "out.oas"
    params = {"shapes": [{"layer": [66, 20], "rect_um": [-1100000, 0, 1100000, 1]}]}
    assert (
        main(
            [
                "draw",
                "--params",
                json.dumps(params),
                "-o",
                str(output),
                "--format",
                "json",
            ]
        )
        == 1
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert "shape[0]" in message and "2200000000 database units" in message
    assert not output.exists()


@pytest.mark.parametrize("keep_hierarchy", [False, True])
def test_base_polygon_wider_than_int32(tmp_path, capsys, keep_hierarchy):
    """Read from GDS2, a polygon whose box is too wide for int32 reports an
    empty box; it is measured by the polygon's own box."""
    base = tmp_path / "base.gds"
    layout = kdb.Layout()
    layout.dbu = 1
    layout.create_cell("TOP").shapes(layout.layer(66, 20)).insert(
        kdb.Polygon(
            [kdb.Point(-(2**31), 0), kdb.Point(_LIMIT, 3), kdb.Point(-(2**31), 10)]
        )
    )
    layout.write(str(base))
    output = tmp_path / "out.oas"
    assert (
        _run(
            output,
            [_shape("rect_um", "x", 0, 1)],
            base_gds=str(base),
            keep_hierarchy=keep_hierarchy,
        )
        == 1
    )
    assert json.loads(capsys.readouterr().err)["error"]["message"] == (
        "base cell 'TOP' layer 66/20 shape[0] makes the OASIS x span 4294967295 "
        "database units (maximum 2147483647, including the cell origin)"
    )
    assert not output.exists()
