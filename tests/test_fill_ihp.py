"""The IHP fill presets, ``klt fill --pdk ihp-sg13g2`` / ``ihp-sg13cmos5l``.

Synthetic layouts only: no IHP PDK is needed. The expected values are written
out here as literals, from the PDK's layout rules (``MFil.*``, ``TM*Fil.*`` and
the global densities), so that a change to the preset table has to be made
twice on purpose.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.fill import FillError
from klayout_tools.fill_presets_ihp import ihp_rules, run_fill_ihp
from klayout_tools.fill_rules import run_fill_rules
from klayout_tools.fill_rules_sizes import _candidates, _complement, _Dims

G2_METALS = (8, 10, 30, 50, 67, 126, 134)
C5L_METALS = (8, 10, 30, 50, 126)
TOP_METALS = (126, 134)
DBU = 0.001

THIN_SIZES = {(5000, 2000), (2000, 5000), (2000, 2000), (1000, 1000)}
TOP_SIZES = {(5000, 10000), (10000, 5000), (5000, 5000)}


def _um(*values):
    return [round(v / DBU) for v in values]


def _write(path, shapes, *, boundary=(189, 4), die=(0, 0, 60, 60), dbu=DBU):
    """A ``TOP`` cell with its die area on ``boundary`` and ``shapes`` as
    ``{(layer, datatype): [box_um | DPolygon, ...]}``."""
    layout = kdb.Layout()
    layout.dbu = dbu
    top = layout.create_cell("TOP")
    if die is not None:
        top.shapes(layout.layer(*boundary)).insert(kdb.DBox(*die))
    for layer, items in shapes.items():
        for item in items:
            shape = kdb.DBox(*item) if isinstance(item, tuple) else item
            top.shapes(layout.layer(*layer)).insert(shape)
    layout.write(str(path))
    return str(path)


def _read(path):
    layout = kdb.Layout()
    layout.read(str(path))
    return layout


def _shapes(layout, layer, datatype):
    """The boxes written on a layer of the top cell, unmerged."""
    index = layout.find_layer(layer, datatype)
    if index is None:
        return []
    return [s.bbox() for s in layout.top_cell().shapes(index).each()]


def _region(layout, layer, datatype):
    region = kdb.Region()
    index = layout.find_layer(layer, datatype)
    if index is not None:
        region = kdb.Region(layout.top_cell().begin_shapes_rec(index))
        region.merge()
    return region


def _boxes(boxes):
    region = kdb.Region()
    for box in boxes:
        region.insert(box)
    return region


def _fill(tmp_path, shapes, pdk="ihp-sg13g2", die=(0, 0, 60, 60), **kwargs):
    source = _write(tmp_path / "in.gds", shapes, die=die)
    out = tmp_path / "out.gds"
    kwargs.setdefault("boundary", "prBoundary")
    report = run_fill_ihp(source, pdk, str(out), **kwargs)
    return report, _read(out)


def _entry(report, layer):
    return next(e for e in report["layers"] if e["layer"] == f"{layer}/0")


@pytest.mark.parametrize(
    "pdk, metals",
    [("ihp-sg13g2", G2_METALS), ("ihp-sg13cmos5l", C5L_METALS)],
)
def test_fills_every_routing_metal_on_datatype_22(tmp_path, pdk, metals):
    drawn = {(n, 0): [(0, 0, 10, 60)] for n in G2_METALS}
    report, out = _fill(tmp_path, drawn, pdk=pdk)

    assert [e["layer"] for e in report["layers"]] == [f"{n}/0" for n in metals]
    assert [e["fill_layer"] for e in report["layers"]] == [f"{n}/22" for n in metals]
    assert report["pdk"] == pdk
    assert "rules" not in report and "patterns" not in report
    for key in ("spacing_um", "fill_size_um", "fill_gap_um", "target_density"):
        assert report[key] is None
    added = {
        (info.layer, info.datatype)
        for info in (out.get_info(i) for i in out.layer_indexes())
        if info.datatype == 22
    }
    assert added == {(n, 22) for n in metals}
    for n in metals:
        assert _shapes(out, n, 22)
    # A metal the variant does not have is left exactly as drawn.
    for n in set(G2_METALS) - set(metals):
        assert not _shapes(out, n, 22)


def test_each_class_gets_its_own_size_gap_and_spacing(tmp_path):
    drawn = {(n, 0): [(20, 0, 24, 60)] for n in G2_METALS}
    report, out = _fill(tmp_path, drawn)

    for n in G2_METALS:
        top = n in TOP_METALS
        fill = _shapes(out, n, 22)
        sizes = {(b.width(), b.height()) for b in fill}
        assert sizes <= (TOP_SIZES if top else THIN_SIZES), n
        # The PDK's own tile is the one tried first.
        assert ((5000, 10000) if top else (5000, 2000)) in sizes, n
        spacing, gap = (3000, 3000) if top else (420, 600)
        region = _boxes(fill)
        # No two tiles merge, and none is closer than the gap.
        assert region.merged().count() == len(fill), n
        assert region.space_check(gap).count() == 0, n
        assert (region & _region(out, n, 0).sized(spacing - 1)).is_empty(), n
        entry = _entry(report, n)
        assert entry["spacing_um"] == spacing * DBU
        assert entry["fill_gap_um"] == [gap * DBU, gap * DBU]
        assert entry["fill_size_um"] == ([5.0, 10.0] if top else [5.0, 2.0])
        assert entry["min_density"] == (0.25 if top else 0.35)
        assert entry["max_density"] == (0.70 if top else 0.60)


@pytest.mark.parametrize("layer, spacing", [(30, 420), (126, 3000)])
def test_spacing_to_drawn_metal_is_reached_but_not_passed(tmp_path, layer, spacing):
    """A tight cap on the free area: the nearest tile sits exactly at the
    rule's distance, so the spacing assertion above is not vacuous."""
    wall = 30.0
    die = (0, 0, wall + spacing * DBU + 24, 20)
    drawn = {(layer, 0): [(0, 0, wall, 20)]}
    # The wall fills the window well past the minimum, so ask for one window
    # per side of it.
    _report, out = _fill(tmp_path, drawn, die=die, window_um=wall, layers=[(layer, 0)])
    nearest = min(b.left for b in _shapes(out, layer, 22))
    assert nearest == _um(wall)[0] + spacing


@pytest.mark.parametrize("layer, trans", [(10, 1000), (126, 4900), (134, 4900)])
def test_keep_outs(tmp_path, layer, trans):
    die = (0, 0, 100, 100)
    keep = {
        (160, 0): [(5, 5, 25, 25)],  # NoMetFiller
        (layer, 23): [(35, 5, 55, 25)],  # nofill
        (layer, 24): [(65, 5, 85, 25)],  # slit
        (27, 0): [(5, 45, 25, 65)],  # IND
        (26, 0): [(45, 45, 65, 65)],  # TRANS
    }
    _report, out = _fill(tmp_path, keep, die=die, layers=[(layer, 0)])
    fill = _boxes(_shapes(out, layer, 22))
    assert not fill.is_empty()
    for lay in keep:
        assert (fill & _region(out, *lay)).is_empty(), lay
    assert (fill & _region(out, 26, 0).sized(trans - 1)).is_empty()


def test_global_minimum_met_and_window_maximum_kept(tmp_path):
    die = (0, 0, 80, 80)
    drawn = {(n, 0): [(0, 0, 8, 80)] for n in G2_METALS}
    report, out = _fill(tmp_path, drawn, die=die, window_um=40.0)

    for n in G2_METALS:
        low, high = (0.25, 0.70) if n in TOP_METALS else (0.35, 0.60)
        metal = _region(out, n, 0) + _region(out, n, 22)
        metal.merge()
        for x in (0, 40):
            for y in (0, 40):
                window = kdb.Region(kdb.Box(*_um(x, y, x + 40, y + 40)))
                assert (metal & window).area() / window.area() <= high, n
        whole = _entry(report, n)["global_density"]
        assert whole["after"] == pytest.approx(metal.area() / (80000 * 80000), abs=1e-6)
        assert whole["before"] == pytest.approx(0.1)
        assert (whole["min"], whole["max"]) == (low, high)
        assert whole["after"] >= low
        assert whole["min_reached"] is True
        assert whole["max_exceeded"] is False
        assert _entry(report, n)["misses"] == []


def test_tops_up_past_the_window_goal_to_reach_the_global_minimum(tmp_path):
    """One window in four is closed to fill, so filling the other three to
    the minimum each would leave the whole block under it."""
    die = (0, 0, 80, 80)
    shapes = {(160, 0): [(0, 0, 40, 40)]}
    report, out = _fill(tmp_path, shapes, die=die, window_um=40.0, layers=[(30, 0)])

    entry = _entry(report, 30)
    assert entry["global_density"]["min_reached"] is True
    assert entry["global_density"]["after"] == pytest.approx(0.35, abs=0.002)
    # The closed window is still reported, and it is the only one.
    assert [m["missed"] for m in entry["misses"]] == ["min"]
    assert entry["target_reached"] is False
    fill = _boxes(_shapes(out, 30, 22))
    for x, y in ((40, 0), (0, 40), (40, 40)):
        window = kdb.Region(kdb.Box(*_um(x, y, x + 40, y + 40)))
        assert (fill & window).area() / window.area() <= 0.60

    # The same values as a rules file stop at the window goal: the top-up
    # belongs to the preset.
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps(ihp_rules("ihp-sg13g2")))
    plain = run_fill_rules(
        str(tmp_path / "in.gds"),
        str(rules),
        str(tmp_path / "plain.gds"),
        [(30, 0)],
        extent_um=die,
        window_um=40.0,
    )
    assert "global_density" not in plain["layers"][0]
    assert plain["layers"][0]["fill_shape_count"] < entry["fill_shape_count"]


def test_slits_do_not_count_towards_the_global_density(tmp_path):
    shapes = {(10, 0): [(0, 0, 40, 60)], (10, 24): [(5, 5, 15, 55)]}
    report, out = _fill(tmp_path, shapes, layers=[(10, 0)])
    metal = (_region(out, 10, 0) + _region(out, 10, 22)) - _region(out, 10, 24)
    whole = _entry(report, 10)["global_density"]
    assert whole["before"] == pytest.approx((40 * 60 - 10 * 50) / 3600, abs=1e-6)
    assert whole["after"] == pytest.approx(metal.area() / 60000**2, abs=1e-6)


@pytest.mark.parametrize("blocked", [False, True])
def test_chip_minimum_uses_unrounded_density(tmp_path, blocked):
    # A 5 nm slit puts the chip less than a window's tolerance below 35%.
    die = (0, 0, 200, 200)
    shapes = {(8, 0): [(0, 0, 70, 200)], (8, 24): [(5, 5, 5.005, 5.005)]}
    if blocked:
        shapes[(160, 0)] = [die]
    report, _out = _fill(tmp_path, shapes, die=die, window_um=200, layers=[(8, 0)])
    entry = _entry(report, 8)
    assert entry["global_density"]["before"] == 0.35
    assert entry["global_density"]["min_reached"] == (not blocked)
    assert entry["fill_shape_count"] == (0 if blocked else 1)


def test_unreachable_global_minimum_is_reported(tmp_path, capsys):
    shapes = {(160, 0): [(0, 0, 60, 45)]}
    source = _write(tmp_path / "in.gds", shapes)
    argv = ["fill", source, "--pdk", "ihp-sg13g2", "--boundary", "prBoundary"]
    argv += ["--layers", "[[8, 0]]", "-o", str(tmp_path / "out.gds")]

    assert main([*argv, "--format", "json"]) == 0
    entry = json.loads(capsys.readouterr().out)["layers"][0]
    whole = entry["global_density"]
    assert whole["min_reached"] is False
    assert 0 < whole["after"] <= 0.25 * 0.70
    assert entry["misses"]

    assert main(argv) == 0
    text = capsys.readouterr().out
    assert f"miss: 8/0 global min density_after={whole['after']}" in text
    assert "global: 8/0 density_before=0.0" in text
    assert "spacing_um" not in text


def test_drawn_metal_over_the_global_maximum_is_reported(tmp_path):
    report, _out = _fill(
        tmp_path, {(8, 0): [(0, 0, 121, 100)]}, die=(0, 0, 200, 100), layers=[(8, 0)]
    )
    entry = _entry(report, 8)
    assert entry["global_density"]["max_exceeded"] is True
    assert entry["fill_shape_count"] == 0
    assert [m["missed"] for m in entry["misses"]] == ["max", "min"]


@pytest.mark.parametrize("pdk", ["ihp-sg13g2", "ihp-sg13cmos5l"])
def test_global_cap_stops_an_underfilled_window(tmp_path, pdk):
    report, out = _fill(
        tmp_path,
        {(8, 0): [(0, 0, 90, 100)]},
        pdk=pdk,
        die=(0, 0, 200, 100),
        layers=[(8, 0)],
    )
    entry = _entry(report, 8)
    metal = _region(out, 8, 0) + _region(out, 8, 22)
    assert metal.area() / (200000 * 100000) == pytest.approx(0.6)
    assert entry["global_density"]["after"] == 0.6
    assert entry["global_density"]["max_exceeded"] is False
    assert [(m["missed"], m["density_after"]) for m in entry["misses"]] == [
        ("max", 0.9),
        ("min", 0.3),
    ]


@pytest.mark.parametrize("pdk", ["ihp-sg13g2", "ihp-sg13cmos5l"])
def test_global_density_counts_metal_outside_prboundary(tmp_path, pdk):
    # Include a crossing box, plus filler and a slit wholly outside the chip.
    shapes = {
        (8, 0): [(90, 0, 130, 100)],
        (8, 22): [(125, 0, 140, 100)],
        (8, 24): [(125, 0, 130, 100)],
    }
    die = (0, 0, 100, 100)
    source = _write(tmp_path / "in.gds", shapes, boundary=(189, 0), die=die)
    output = tmp_path / "out.gds"
    report = run_fill_ihp(source, pdk, str(output), [(8, 0)], boundary="prBoundary")
    entry = _entry(report, 8)
    out = _read(output)
    fill = _region(out, 8, 22)
    new_fill = fill - _region(_read(source), 8, 22)
    assert not new_fill.is_empty()
    assert (new_fill - _region(out, 189, 0)).is_empty()
    metal = (_region(out, 8, 0) + fill) - _region(out, 8, 24)
    assert metal.area() / (100000**2) == pytest.approx(0.6)
    assert entry["global_density"]["before"] == 0.45
    assert entry["global_density"]["after"] == 0.6
    assert [m["missed"] for m in entry["misses"]] == ["min"]

    # An explicit extent measures only its requested area.
    report = run_fill_ihp(source, pdk, str(output), [(8, 0)], extent_um=die)
    assert _entry(report, 8)["global_density"]["before"] == 0.1


@pytest.mark.parametrize("dbu, grid_dbu", [(0.001, 5), (0.002, 5), (0.01, 1)])
def test_sloped_blocker_keeps_new_tiles_on_the_manufacturing_grid(
    tmp_path, dbu, grid_dbu
):
    vertices = [(0, 0), (1, 0), (2, 1), (2, 100), (0, 100)]
    shoulder = kdb.DPolygon([kdb.DPoint(x, y) for x, y in vertices])
    source = _write(
        tmp_path / "in.gds", {(8, 0): [shoulder]}, die=(0, 0, 100, 100), dbu=dbu
    )
    output = tmp_path / "out.gds"
    run_fill_ihp(source, "ihp-sg13g2", str(output), [(8, 0)], boundary="prBoundary")
    out = _read(output)
    tiles = _region(out, 8, 22)
    assert not tiles.is_empty()
    assert tiles.grid_check(grid_dbu, grid_dbu).is_empty()
    assert tiles.separation_check(_region(out, 8, 0), round(0.42 / dbu)).is_empty()


@pytest.mark.parametrize("datatype, spacing", [(0, 420), (22, 600)])
def test_clearance_depends_on_existing_metal_datatype(tmp_path, datatype, spacing):
    obstacle = (5.42, 0, 10.42, 2)
    _report, out = _fill(tmp_path, {(8, datatype): [obstacle]}, layers=[(8, 0)])
    old = kdb.Region(kdb.Box(*_um(*obstacle)))
    new = _region(out, 8, 22) - old
    assert not new.is_empty()
    assert new.separation_check(old, spacing).is_empty()
    if datatype == 0:
        assert not new.separation_check(old, spacing + 1).is_empty()


@pytest.mark.parametrize("dbu, channel_x", [(0.001, 10.4), (0.0625, 10.5)])
def test_small_tiles_reach_a_channel_the_shared_lattice_steps_over(
    tmp_path, dbu, channel_x
):
    """The 1 um tile fits in the channel only on a shifted lattice.

    At 62.5 nm per DBU the 5 nm grid is representable every two DBU. The
    0.6 um gap and half-pitch shift both need to land on that common grid.
    """
    closed = [(2, 0, 10.3, 20), (11.6, 0, 20, 20), (0, 2, 2, 20)]
    source = _write(
        tmp_path / "in.gds", {(160, 0): closed}, die=(0, 0, 20, 20), dbu=dbu
    )
    output = tmp_path / "out.gds"
    run_fill_ihp(source, "ihp-sg13g2", str(output), [(10, 0)], boundary="prBoundary")
    fill = _shapes(_read(output), 10, 22)
    in_channel = [b for b in fill if b.left * dbu >= 10.3]
    assert in_channel
    assert all(
        (b.left * dbu, b.right * dbu) == (channel_x, channel_x + 1) for b in in_channel
    )


def test_refuses_unrepresentable_preset_tile_without_writing(tmp_path):
    source = _write(tmp_path / "in.gds", {}, dbu=0.003)
    output = tmp_path / "out.gds"
    with pytest.raises(
        FillError, match="cannot be represented on the 0.005 um manufacturing grid"
    ):
        run_fill_ihp(source, "ihp-sg13g2", str(output), [(8, 0)], boundary="prBoundary")
    assert not output.exists()


def test_complement_test_picks_the_same_sites():
    """The presets' quicker inside test and containment agree, including on
    sites that touch an edge."""
    free = kdb.Region(kdb.Box(0, 0, 30000, 30000))
    for i in range(12):
        x = 1000 + i * 2300
        free -= kdb.Region(kdb.Box(x, 500 + i * 700, x + 600, 20000 + i * 300))
    free -= kdb.Region(kdb.Box(3000, 25000, 27000, 26000))
    free.merge()
    dims = _Dims(1000, 1000, 1600, 1600)
    outside = _complement(kdb, free)
    assert outside is not None
    for origin in ((0, 0), (600, 100), (800, 800)):
        slow = _candidates(kdb, free, kdb.Region(), dims, origin)
        fast = _candidates(kdb, free, kdb.Region(), dims, origin, outside)
        assert fast == slow and slow

    sloped = free - kdb.Region(
        kdb.Polygon([kdb.Point(0, 0), kdb.Point(9000, 0), kdb.Point(0, 7001)])
    )
    assert _complement(kdb, sloped) is None


def test_boundary_prefers_prboundary_drawing(tmp_path):
    shapes = {(189, 0): [(0, 0, 30, 30)]}
    report, _out = _fill(tmp_path, shapes, layers=[(8, 0)])
    assert report["boundary_um"]["width"] == 30.0


def test_boundary_ignores_cell_outlines_below_the_top(tmp_path):
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    cell = layout.create_cell("STD")
    cell.shapes(layout.layer(189, 4)).insert(kdb.DBox(0, 0, 5, 5))
    top.insert(kdb.DCellInstArray(cell.cell_index(), kdb.DTrans()))
    source = str(tmp_path / "in.gds")
    layout.write(source)
    with pytest.raises(FillError, match="189/0, or 189/4 drawn in the top cell"):
        run_fill_ihp(
            source, "ihp-sg13g2", str(tmp_path / "out.gds"), boundary="prBoundary"
        )


def test_extent_and_exclude(tmp_path):
    source = _write(tmp_path / "in.gds", {}, die=None)
    out = tmp_path / "out.gds"
    run_fill_ihp(
        source,
        "ihp-sg13cmos5l",
        str(out),
        [(8, 0)],
        extent_um=(0, 0, 40, 40),
        exclude_um=[(0, 0, 20, 40)],
    )
    fill = _shapes(_read(out), 8, 22)
    assert fill
    assert all(b.left >= 20000 and b.right <= 40000 for b in fill)


@pytest.mark.parametrize("layer, name", [(67, "Metal5"), (134, "TopMetal2")])
def test_sg13cmos5l_names_the_metal_it_does_not_have(tmp_path, capsys, layer, name):
    source = _write(tmp_path / "in.gds", {})
    out = tmp_path / "out.gds"
    code = main(
        ["fill", source, "--pdk", "ihp-sg13cmos5l", "--boundary", "prBoundary"]
        + ["--layers", f"[[8, 0], [{layer}, 0]]", "-o", str(out), "--format", "json"]
    )
    assert code == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert f"{name} ({layer}/0)" in message
    assert not out.exists()


@pytest.mark.parametrize(
    "flag, value",
    [
        ("--spacing", "1"),
        ("--fill-size", "2"),
        ("--fill-gap", "1"),
        ("--target-density", "0.4"),
    ],
)
def test_value_flags_are_refused(tmp_path, capsys, flag, value):
    source = _write(tmp_path / "in.gds", {})
    code = main(
        ["fill", source, "--pdk", "ihp-sg13g2", "--boundary", "prBoundary"]
        + [flag, value, "-o", str(tmp_path / "out.gds"), "--format", "json"]
    )
    assert code == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert f"--pdk ihp-sg13g2 does not take {flag}" in message


def test_unknown_preset():
    with pytest.raises(FillError, match="ihp-sg13g2, ihp-sg13cmos5l"):
        ihp_rules("ihp-sg13s")
