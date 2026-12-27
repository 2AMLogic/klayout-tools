"""Areas and windows of ``klt fill --rules`` at the database unit: half dbu^2
along sloped edges, merges that lose area, and windows the dbu rounds."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.fill_rules_fixture import (
    DBU,
    FIN,
    FIN_FILL,
    GATE,
    entry,
    rules,
    run,
    write,
)
from klayout_tools.cli import main


def _shapes(path, *shapes):
    """Write (layer, vertices) pairs in database units."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    for lay, points in shapes:
        polygon = kdb.Polygon([kdb.Point(*point) for point in points])
        top.shapes(layout.layer(*lay)).insert(polygon)
    layout.write(str(path))
    return path


def _area2(path, layers, window):
    """Twice the area ``layers`` cover together in ``window`` of ``path``, as
    an integer: ``Polygon.area2`` keeps the halves."""
    layout = kdb.Layout()
    layout.read(str(path))
    level = kdb.Region()
    for lay in layers:
        if (index := layout.find_layer(*lay)) is not None:
            level.insert(layout.top_cell().begin_shapes_rec(index))
    level.merge()
    return sum(p.area2() for p in (level & kdb.Region(window)).each_merged())


@pytest.mark.parametrize(("cap", "tiles"), [(0.08, 0), (0.085, 1)])
def test_a_maximum_counts_the_half_dbu2_of_a_sloped_shape(tmp_path, cap, tiles):
    """The triangle covers 4.5 dbu^2 of the 100, so a 2 x 2 dbu tile takes the
    window to 8.5 %."""
    src = _shapes(tmp_path / "in.gds", (FIN, [(2, 3), (5, 3), (2, 6)]))
    path = rules(
        tmp_path,
        entry(
            fill_size_um=0.002,
            grid_um=[0.010, 0.010],
            max_density=cap,
            max_step_um=0.005,
        ),
    )
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 0.010, 0.010), window_um=0.010)["layers"]

    assert e["fill_shape_count"] == tiles
    assert _area2(out, [FIN, FIN_FILL], kdb.Box(0, 0, 10, 10)) == 9 + 8 * tiles
    assert e["density_before"]["max"] == 0.045
    assert e["density_after"]["max"] == (0.085 if tiles else 0.045)
    assert (e["misses"], e["target_reached"]) == ([], True)


@pytest.mark.parametrize("summed", [True, False], ids=["sum_min", "min"])
def test_a_minimum_a_merge_leaves_short_takes_further_sites(tmp_path, summed):
    """Merging the tiles with the slope loses area, so the tiles' own areas
    reach the minimum before the written geometry does."""
    shapes = [(FIN, [(0, 0), (13, 12), (0, 12)])]
    if summed:
        shapes.append((GATE, [(15, 15), (17, 15), (17, 17), (15, 17)]))
    src = _shapes(tmp_path / "in.gds", *shapes)
    minimum = (
        {"sum_min_density": {"layers": [list(GATE)], "min": 0.2}}
        if summed
        else {"min_density": 0.2}
    )
    path = rules(
        tmp_path,
        entry(
            fill_size_um=DBU,
            grid_um=[DBU, DBU],
            min_window_um=0.020,
            min_step_um=0.010,
            **minimum,
        ),
    )
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 0.020, 0.020), window_um=0.020)["layers"]

    assert (e["misses"], e["target_reached"]) == ([], True)
    for x in (0, 10):
        for y in (0, 10):
            window = kdb.Box(x, y, 20, 20)
            covered = _area2(out, [FIN, FIN_FILL], window)
            if summed:
                covered += _area2(out, [GATE], window)
            assert 10 * covered >= 2 * 2 * window.area(), (x, y)


def test_a_miss_reports_the_window_and_step_as_applied(tmp_path, capsys):
    """2.49 and 1.49 dbu are checked as 2 and 1; the entry keys keep what was
    asked for. The 1 um tile fits nowhere, so every window misses."""
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(min_density=0.5, min_window_um=0.00249, min_step_um=0.00149),
    )
    out = tmp_path / "out.gds"
    extent = (0, 0, 0.003, 0.001)

    [e] = run(src, path, out, extent_um=extent, window_um=0.010)["layers"]

    assert (e["min_window_um"], e["min_step_um"]) == (0.00249, 0.00149)
    assert [
        (m["applied_window_um"], m["applied_step_um"], m["window_um"]["left"])
        for m in e["misses"]
    ] == [(0.002, 0.001, x * DBU) for x in range(3)]

    argv = ["fill", str(src), "--rules", path, "-o", str(out), "--window", "0.010"]
    assert main([*argv, "--extent", ",".join(map(str, extent))]) == 0
    lines = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("miss: ")
    ]
    assert len(lines) == 3
    assert all(line.endswith(" window=0.002 step=0.001") for line in lines)
