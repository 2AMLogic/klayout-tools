"""`klt mom` reads a winding with 45-degree segments as drawn (issue #9434).

Before this, the PEEC path inherited every shape's axis-aligned bounding
box, so an octagonal spiral became overlapping near-square boxes that were
refused as non-bar, and only a Manhattan variant of the same winding was
extractable. Now a non-box shape also sends its exact outline, and a single
constant-width polygon with 45-degree legs is one PEEC-eligible conductor.

Fixtures are built analytically: a centreline polyline plus a width, offset
by half the width on both sides with mitered (sharp) joins and square-cut
ends -- the one construction the decomposition must invert. The shared
two-turn square spiral of `tests/test_mom_pypeec_cross_validation.py`
(transcribed here, as `native/mom` does, because that module skips without
the external PyPEEC oracle) is the reference winding: chamfering its corners
gives the octagonal spiral, rotating its outline by 45 degrees gives the
rotation-invariance oracle against the same spiral drawn as boxes.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.mom import MomError, run_mom, solve_capacitance_matrix

pytest.importorskip(
    "klt_mom_native",
    reason=(
        "klt_mom_native is not built -- run `maturin develop --release` in "
        "native/mom/ (see docs/cli/mom.md#building-the-native-extension)"
    ),
)

# The shared spiral benchmark (same constants as the PyPEEC cross-check).
TURNS = 2
START_SIDE_UM = 60.0
PITCH_GROWTH_UM = 15.0
WIDTH_UM = 2.0
THICKNESS_UM = 2.0
RESISTIVITY_OHM_M = 1.75e-8
CONDUCTIVITY_S_PER_M = 1.0 / RESISTIVITY_OHM_M
CHAMFER_UM = 5.0

# How far the 45-degree-rotated spiral may deviate from the box-drawn one.
# Rotation leaves L and R exactly unchanged in exact arithmetic; the only
# difference is that a rotated 45-degree trace cannot place its diagonal
# sides on an integer grid of database units, so every vertex moves by up to
# half a database unit (0.0005 um). Measured on this fixture: R +4.2e-5
# (0.004%), L +4.7e-6. 1e-3 is 25x the measured R deviation and 200x the L
# one, and far below the ~1% corner-convention error of the 1-D model itself
# (docs/cli/mom.md, "Series windings").
ROTATION_TOLERANCE = 1e-3

# The octagonal spiral's resistance against `rho * L / (w * t)` with the
# exact (pre-rounding) centreline: the same vertex rounding moves the
# diagonal legs' measured width, hence R, by 1.2e-5 on this fixture.
RESISTANCE_TOLERANCE = 1e-3


def _spiral_vertices() -> list[tuple[float, float]]:
    """The square spiral's centreline vertices, in micrometres -- east,
    north, west, south, with the leg length growing by `PITCH_GROWTH_UM`
    after every second leg."""
    directions = [(1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0)]
    x, y = 0.0, 0.0
    side = START_SIDE_UM
    vertices = [(x, y)]
    for leg in range(TURNS * 4):
        dx, dy = directions[leg % 4]
        x, y = x + dx * side, y + dy * side
        vertices.append((x, y))
        if leg % 2 == 1:
            side += PITCH_GROWTH_UM
    return vertices


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1])


def _unit(d):
    n = math.hypot(*d)
    return (d[0] / n, d[1] / n)


def _left(d):
    return (-d[1], d[0])


def _mitered_outline(centerline, width):
    """The closed outline of a constant-width trace along `centerline`: both
    sides offset by half the width with mitered (sharp) joins, square-cut
    ends, counter-clockwise."""
    n = len(centerline) - 1
    half = width / 2.0

    def side(h):
        out = []
        for i, p in enumerate(centerline):
            d1 = _unit(_sub(centerline[min(i + 1, n)], centerline[min(i, n - 1)]))
            if i in (0, n):
                n1 = _left(d1)
                out.append((p[0] + h * n1[0], p[1] + h * n1[1]))
                continue
            d0 = _unit(_sub(p, centerline[i - 1]))
            n0, n1 = _left(d0), _left(d1)
            cross01 = d0[0] * d1[1] - d0[1] * d1[0]
            t = h * ((n1[0] - n0[0]) * d1[1] - (n1[1] - n0[1]) * d1[0]) / cross01
            out.append((p[0] + h * n0[0] + t * d0[0], p[1] + h * n0[1] + t * d0[1]))
        return out

    pts = side(-half)
    pts.extend(reversed(side(half)))
    return pts


def _chamfered(vertices, chamfer):
    """The same centreline with every interior 90-degree corner cut by a
    45-degree leg: an octagonal spiral's legs alternate axis-aligned and
    diagonal."""
    out = [vertices[0]]
    for i in range(1, len(vertices) - 1):
        d_in = _unit(_sub(vertices[i], vertices[i - 1]))
        d_out = _unit(_sub(vertices[i + 1], vertices[i]))
        out.append(
            (vertices[i][0] - chamfer * d_in[0], vertices[i][1] - chamfer * d_in[1])
        )
        out.append(
            (vertices[i][0] + chamfer * d_out[0], vertices[i][1] + chamfer * d_out[1])
        )
    out.append(vertices[-1])
    return out


def _octagonal_centreline():
    return _chamfered(_spiral_vertices(), CHAMFER_UM)


def _length(polyline):
    return sum(
        math.dist(a, b) for a, b in zip(polyline[:-1], polyline[1:], strict=True)
    )


def _rotated_45(points):
    c = math.sqrt(0.5)
    return [(c * (x - y), c * (x + y)) for x, y in points]


def _dbu(value_um: float) -> int:
    return int(round(value_um / 0.001))


def _write_polygons(path: Path, outlines) -> None:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    shapes = top.shapes(layout.layer(1, 0))
    for outline in outlines:
        shapes.insert(kdb.DPolygon([kdb.DPoint(x, y) for x, y in outline]))
    layout.write(str(path))


def _write_boxes(path: Path, boxes) -> None:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    shapes = top.shapes(layout.layer(1, 0))
    for x0, y0, x1, y1 in boxes:
        shapes.insert(kdb.Box.new(_dbu(x0), _dbu(y0), _dbu(x1), _dbu(y1)))
    layout.write(str(path))


def _spec(path: Path, **extra) -> None:
    path.write_text(
        json.dumps(
            {
                "background_permittivity": 1.0,
                "panel_size_um": 5.0,
                "compute_inductance": True,
                "filament_size_um": 1.0,
                "stackup": [
                    {
                        "layer": "1/0",
                        "conductor": "winding",
                        "z0_um": 0.0,
                        "z1_um": THICKNESS_UM,
                        "conductivity_S_per_m": CONDUCTIVITY_S_PER_M,
                    }
                ],
                **extra,
            }
        )
    )


def _solve(tmp_path: Path, name: str, *, outlines=(), boxes=(), **extra) -> dict:
    gds, spec = tmp_path / f"{name}.gds", tmp_path / f"{name}.mom.json"
    if outlines:
        _write_polygons(gds, outlines)
    else:
        _write_boxes(gds, boxes)
    _spec(spec, **extra)
    return run_mom(str(gds), str(spec))


def _tiled_spiral_boxes():
    """The benchmark spiral's eight tiled legs (`_leg_boxes_and_signs` of the
    PyPEEC cross-check): each corner square belongs to the leg leaving it."""
    vertices = _spiral_vertices()
    out = []
    last = len(vertices) - 2
    step = WIDTH_UM / 2.0
    for index, ((x0, y0), (x1, y1)) in enumerate(
        zip(vertices[:-1], vertices[1:], strict=True)
    ):
        if abs(x1 - x0) > abs(y1 - y0):
            sign = 1.0 if x1 > x0 else -1.0
            a = x0 + (sign * step if index > 0 else 0.0)
            b = x1 + (sign * step if index < last else 0.0)
            out.append((min(a, b), y0 - step, max(a, b), y0 + step))
        else:
            sign = 1.0 if y1 > y0 else -1.0
            a = y0 + (sign * step if index > 0 else 0.0)
            b = y1 + (sign * step if index < last else 0.0)
            out.append((x0 - step, min(a, b), x0 + step, max(a, b)))
    return out


# --- the octagonal spiral -----------------------------------------------------


def test_octagonal_spiral_is_solved_as_drawn(tmp_path):
    """Acceptance criterion 1 and 3: a two-turn, constant-width octagonal
    spiral drawn as one polygon returns finite L and R with
    `compute_inductance: true`, and its resistance is Ohm's law over the
    centreline length -- not a refusal, and not its bbox."""
    centreline = _octagonal_centreline()
    axis_legs = sum(
        1
        for a, b in zip(centreline[:-1], centreline[1:], strict=True)
        if a[0] == b[0] or a[1] == b[1]
    )
    # Eight legs, so seven corners chamfered: 15 legs alternating 8
    # axis-aligned and 7 diagonal.
    assert len(centreline) == 16 and axis_legs == 8
    report = _solve(
        tmp_path, "octagon", outlines=[_mitered_outline(centreline, WIDTH_UM)]
    )

    assert report["conductors"] == ["winding"]
    l_nh = report["inductance_matrix_nh"][0][0]
    assert math.isfinite(l_nh) and l_nh > 0.0
    expected_r = (
        RESISTIVITY_OHM_M
        * _length(centreline)
        * 1e-6
        / (WIDTH_UM * THICKNESS_UM * 1e-12)
    )
    assert report["resistance_ohm"][0] == pytest.approx(
        expected_r, rel=RESISTANCE_TOLERANCE
    )
    # 2 x 2 um cross-section at 1 um filament size: four per leg, 15 legs.
    assert report["filament_count"] == 60


def test_octagonal_spiral_is_shorter_than_the_square_one(tmp_path):
    """Physical sanity: chamfering the corners shortens the winding, so both
    its resistance and its inductance come out below the square spiral's
    (the same benchmark, drawn as its tiled boxes)."""
    centreline = _octagonal_centreline()
    octagon = _solve(
        tmp_path, "octagon", outlines=[_mitered_outline(centreline, WIDTH_UM)]
    )
    square = _solve(tmp_path, "square", boxes=_tiled_spiral_boxes())
    assert _length(centreline) < _length(_spiral_vertices())
    assert octagon["resistance_ohm"][0] < square["resistance_ohm"][0]
    assert octagon["inductance_matrix_nh"][0][0] < square["inductance_matrix_nh"][0][0]


def test_capacitance_still_comes_from_the_bbox(tmp_path):
    """Out of scope by design: the capacitance solve keeps discretising the
    bbox of each shape, so the octagonal spiral's C is exactly what its bbox
    gives (`solve_capacitance_matrix` on that box)."""
    outline = _mitered_outline(_octagonal_centreline(), WIDTH_UM)
    report = _solve(tmp_path, "octagon", outlines=[outline])
    xs, ys = [p[0] for p in outline], [p[1] for p in outline]
    bbox = {
        "x0_um": min(xs),
        "y0_um": min(ys),
        "x1_um": max(xs),
        "y1_um": max(ys),
        "z0_um": 0.0,
        "z1_um": THICKNESS_UM,
    }
    reference = solve_capacitance_matrix(
        [{"name": "winding", "boxes": [bbox]}], 1.0, panel_size_um=5.0
    )
    assert report["capacitance_matrix_ff"] == reference["capacitance_matrix_ff"]


def test_full_wave_sweep_accepts_a_45_degree_winding(tmp_path):
    """The retarded sweep consumes the same oriented path, so a 45-degree
    winding is accepted with `frequencies_hz` (it falls out, no new code):
    the series reactance scales with frequency and no line quantities are
    reported for a winding."""
    centreline = _octagonal_centreline()
    report = _solve(
        tmp_path,
        "octagon-fw",
        outlines=[_mitered_outline(centreline, WIDTH_UM)],
        frequencies_hz=[1.0e9, 2.0e9],
        segment_size_um=5.0,
    )
    first, second = report["full_wave_sweep"]
    x1 = first["impedance_matrix_imag_ohm"][0][0]
    x2 = second["impedance_matrix_imag_ohm"][0][0]
    assert math.isfinite(x1) and x1 > 0
    assert x2 / x1 == pytest.approx(2.0, rel=1e-3)
    assert "characteristic_impedance_real_ohm" not in first
    # Each leg meshes into round(length / 5 um) cells: the eight axis legs
    # are 55, 50, 65, 65, 80, 80, 95, 100 um (11, 10, 13, 13, 16, 16, 19, 20
    # cells) and each 7.07 um diagonal leg into one.
    assert report["full_wave_segment_count"] == 118 + 7


# --- the rotation oracle --------------------------------------------------------


def test_rotated_square_spiral_matches_the_box_drawn_one(tmp_path):
    """Acceptance criterion 2: the benchmark square spiral, supported today
    as eight tiled boxes, rotated by 45 degrees as one true polygon is the
    same winding -- its self L and R equal the unrotated ones."""
    boxes = _tiled_spiral_boxes()
    reference = _solve(tmp_path, "square", boxes=boxes)
    rotated = _solve(
        tmp_path,
        "rotated",
        outlines=[_rotated_45(_mitered_outline(_spiral_vertices(), WIDTH_UM))],
    )
    assert rotated["conductors"] == reference["conductors"] == ["winding"]
    assert rotated["resistance_ohm"][0] == pytest.approx(
        reference["resistance_ohm"][0], rel=ROTATION_TOLERANCE
    )
    assert rotated["inductance_matrix_nh"][0][0] == pytest.approx(
        reference["inductance_matrix_nh"][0][0], rel=ROTATION_TOLERANCE
    )


def test_octagonal_spiral_is_invariant_under_rotation_and_mirror(tmp_path):
    """The rotation oracle for the 45-degree joints themselves. The square
    spiral above only has 90-degree corners, where the mutual between the
    adjacent legs is exactly zero. Rotating the octagonal spiral by 45 degrees
    turns every axis-aligned leg into a diagonal one and vice versa, so each
    45-degree joint is solved with a different filament grid and a different
    skew-pair geometry; L and R must not move. A 90-degree rotation and a
    mirror keep the grids congruent and agree to round-off."""
    outline = _mitered_outline(_octagonal_centreline(), WIDTH_UM)
    reference = _solve(tmp_path, "octagon", outlines=[outline])
    variants = {
        "rot45": _rotated_45(outline),
        "rot90": [(-y, x) for x, y in outline],
        "mirror": [(-x, y) for x, y in reversed(outline)],
    }
    for name, points in variants.items():
        report = _solve(tmp_path, name, outlines=[points])
        assert report["filament_count"] == reference["filament_count"], name
        assert report["resistance_ohm"][0] == pytest.approx(
            reference["resistance_ohm"][0], rel=ROTATION_TOLERANCE
        ), name
        assert report["inductance_matrix_nh"][0][0] == pytest.approx(
            reference["inductance_matrix_nh"][0][0], rel=ROTATION_TOLERANCE
        ), name


def test_merged_square_spiral_outline_is_the_tiled_boxes(tmp_path):
    """The oracle's premise, checked at the solver: the eight tiled boxes
    merge into exactly the mitered outline of the spiral's centreline, so
    the outline (integer vertices, no rounding) decomposes to the identical
    electrical path and gives the same L and R to round-off."""
    reference = _solve(tmp_path, "square", boxes=_tiled_spiral_boxes())
    merged = _solve(
        tmp_path, "merged", outlines=[_mitered_outline(_spiral_vertices(), WIDTH_UM)]
    )
    assert merged["filament_count"] == reference["filament_count"]
    assert merged["resistance_ohm"][0] == pytest.approx(
        reference["resistance_ohm"][0], rel=1e-9
    )
    assert merged["inductance_matrix_nh"][0][0] == pytest.approx(
        reference["inductance_matrix_nh"][0][0], rel=1e-9
    )


# --- routing: the outline wins over a bar-shaped bbox ------------------------


def test_a_jog_is_not_read_as_its_bar_shaped_bbox(tmp_path):
    """60 um along x, a 45-degree jog, 8 um along y: the bbox is a 4.3:1
    bar, which the box route would have read as one straight conductor. With
    the outline present the winding is read as drawn, and R is the
    centreline sum -- 10% away from the bbox's."""
    centreline = [(0.0, 0.0), (60.0, 0.0), (66.0, 6.0), (66.0, 14.0)]
    report = _solve(tmp_path, "jog", outlines=[_mitered_outline(centreline, WIDTH_UM)])
    length = _length(centreline)
    expected_r = RESISTIVITY_OHM_M * length * 1e-6 / (WIDTH_UM * THICKNESS_UM * 1e-12)
    assert report["resistance_ohm"][0] == pytest.approx(
        expected_r, rel=RESISTANCE_TOLERANCE
    )
    bbox_r = (
        RESISTIVITY_OHM_M
        * (60.0 + 6.0 + 2.0)
        * 1e-6
        / (WIDTH_UM * THICKNESS_UM * 1e-12)
    )
    assert abs(bbox_r / expected_r - 1.0) > 0.05
    assert report["filament_count"] == 12


def test_manhattan_winding_drawn_as_polygons_keeps_its_box_result(tmp_path):
    """A Manhattan winding drawn as polygons rather than boxes is unchanged:
    rectangle polygons are their own bbox and keep the box route, and the
    three legs merged into one outline decompose to the same centreline.
    Both reproduce the tiled U's 0.08762 nH (tests/test_mom.py)."""
    boxes = [(1, -1, 51, 1), (49, 1, 51, 40), (-1, -1, 1, 40)]
    from_boxes = _solve(tmp_path, "u-boxes", boxes=boxes)
    assert from_boxes["inductance_matrix_nh"][0][0] == pytest.approx(0.08762, rel=1e-3)
    rectangles = [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)] for x0, y0, x1, y1 in boxes]
    as_rectangles = _solve(tmp_path, "u-rects", outlines=rectangles)
    assert as_rectangles["inductance_matrix_nh"] == from_boxes["inductance_matrix_nh"]
    as_one = _solve(
        tmp_path,
        "u-merged",
        outlines=[_mitered_outline([(0, 40), (0, 0), (50, 0), (50, 40)], 2.0)],
    )
    assert as_one["inductance_matrix_nh"][0][0] == pytest.approx(
        from_boxes["inductance_matrix_nh"][0][0], rel=1e-9
    )


# --- explicit refusals ------------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "outline", "condition"),
    [
        # A T: one leg leaves the middle of another.
        (
            "branch",
            [(0, 0), (30, 0), (30, 4), (20, 4), (20, 20), (16, 20), (16, 4), (0, 4)],
            "constant-width",
        ),
        # A 2 um leg turning into a 4 um leg.
        (
            "width-step",
            [(0, -1), (22, -1), (22, 20), (18, 20), (18, 1), (0, 1)],
            "constant width",
        ),
        # One edge at atan2(3, 1) = 71.57 degrees.
        ("angle", [(0, -1), (20, -1), (21, 2), (0, 2)], "edge at 71.57 degrees"),
        # A square pad: a rectangle, so the box route refuses it as before.
        ("pad", [(0, 0), (10, 0), (10, 10), (0, 10)], "elongated"),
        # A trace whose end is cut at 45 degrees.
        ("angled-end", [(-1, 1), (21, 1), (21, -1), (1, -1)], "not perpendicular"),
    ],
)
def test_unsupported_polygons_are_refused_by_name(tmp_path, label, outline, condition):
    """Acceptance criterion 5: branching, varying-width, non-45-degree and
    otherwise unsupported outlines are refused with a message naming the
    condition -- never silently read as their bbox."""
    with pytest.raises(MomError, match=condition):
        _solve(tmp_path, label, outlines=[outline])


def test_closed_ring_is_refused(tmp_path):
    """A ring drawn with a hole: GDS has no holes, so KLayout writes it as one
    boundary with a zero-width cut and reads it back that way -- a closed
    loop whose two cut edges overlap, not an open trace."""
    ring = kdb.DPolygon(
        [kdb.DPoint(0, 0), kdb.DPoint(40, 0), kdb.DPoint(40, 40), kdb.DPoint(0, 40)]
    )
    ring.insert_hole(
        [kdb.DPoint(4, 4), kdb.DPoint(36, 4), kdb.DPoint(36, 36), kdb.DPoint(4, 36)]
    )
    gds, spec = tmp_path / "ring.gds", tmp_path / "ring.mom.json"
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("TOP").shapes(layout.layer(1, 0)).insert(ring)
    layout.write(str(gds))
    _spec(spec)
    with pytest.raises(MomError, match="touches itself"):
        run_mom(str(gds), str(spec))


def test_a_mixed_box_and_polygon_conductor_is_refused(tmp_path):
    """One conductor drawn as a box and a polygon: neither route reads it,
    and the message says so rather than solving the box alone."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    shapes = layout.create_cell("TOP").shapes(layout.layer(1, 0))
    shapes.insert(kdb.Box.new(_dbu(0), _dbu(-1), _dbu(60), _dbu(1)))
    jog = _mitered_outline([(60.0, 0.0), (70.0, 10.0)], WIDTH_UM)
    shapes.insert(kdb.DPolygon([kdb.DPoint(x, y) for x, y in jog]))
    gds, spec = tmp_path / "mixed.gds", tmp_path / "mixed.mom.json"
    layout.write(str(gds))
    _spec(spec)
    with pytest.raises(MomError, match="ONE polygon shape"):
        run_mom(str(gds), str(spec))
