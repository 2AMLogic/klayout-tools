"""``klt fill --rules``: a window and a step per limit, exempt regions and a
minimum over a sum of layers (issue #11051). The process is invented
(``tests/helpers/fill_rules_fixture.py``); ``MARK`` (91/0) is a marker layer
an entry may name as exempt and ``WIRE`` (30/0) a layer with no entry.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.fill_rules_fixture import (
    FIN,
    FIN_FILL,
    GATE,
    GATE_FILL,
    NO_FILL,
    corners,
    density,
    entry,
    fill_in,
    gate_entry,
    region,
    rules,
    run,
    window,
    write,
)
from klayout_tools import fill_windows
from klayout_tools.cli import main
from klayout_tools.fill import FillError
from klayout_tools.fill_rules_file import load_fill_rules

MARK = (91, 0)
WIRE = (30, 0)
_REFERENCE = Path(__file__).resolve().parents[1] / "docs" / "cli" / "fill.md"

_BAD_ENTRIES = [
    (
        {"min_density": 0.2, "min_window_um": 0},
        "layers[0]: min_window_um must be > 0, got 0",
    ),
    (
        {"min_density": 0.2, "min_window_um": [5, 5]},
        "layers[0]: min_window_um must be a finite number",
    ),
    (
        {"max_density": 0.3, "max_window_um": "5"},
        "layers[0]: max_window_um must be a finite number",
    ),
    (
        {"max_density": 0.3, "max_step_um": 0},
        "layers[0]: max_step_um must be > 0, got 0",
    ),
    (
        {"min_window_um": 50},
        "layers[0]: min_window_um needs min_density or sum_min_density",
    ),
    (
        {"min_step_um": 10},
        "layers[0]: min_step_um needs min_density or sum_min_density",
    ),
    ({"max_step_um": 10}, "layers[0]: max_step_um needs max_density"),
    (
        {"min_density": 0.2, "min_window_um": 100, "min_step_um": 150},
        "layers[0]: min_step_um 150.0 is above min_window_um 100.0",
    ),
    (
        {"max_density": 0.3, "max_window_um": 20, "max_step_um": 25},
        "layers[0]: max_step_um 25.0 is above max_window_um 20.0",
    ),
    (
        {"max_density": 0.3, "exempt_layers": 91},
        "layers[0]: exempt_layers must be an array",
    ),
    (
        {"max_density": 0.3, "exempt_layers": [[91]]},
        "layers[0]: exempt_layers[0] must be a [layer, datatype] pair",
    ),
    ({"exempt_layers": [list(MARK)]}, "layers[0]: exempt_layers needs a density limit"),
    (
        {"min_density": 0.2, "sum_min_density": 0.3},
        "layers[0]: sum_min_density must be an object",
    ),
    (
        {"min_density": 0.2, "sum_min_density": [30]},
        "layers[0]: sum_min_density must be an object with 'layers' and 'min'",
    ),
    (
        {"min_density": 0.2, "sum_min_density": {"layers": [WIRE]}},
        "layers[0]: sum_min_density: missing min",
    ),
    (
        {"min_density": 0.2, "sum_min_density": {"min": 0.3}},
        "layers[0]: sum_min_density: missing layers",
    ),
    (
        {
            "min_density": 0.2,
            "sum_min_density": {"layers": [WIRE], "min": 0.3, "with_layers": []},
        },
        "layers[0]: sum_min_density: unknown key(s) with_layers",
    ),
    (
        {"min_density": 0.2, "sum_min_density": {"layers": [], "min": 0.3}},
        "layers[0]: sum_min_density: layers needs at least one [layer, datatype] pair",
    ),
    (
        {"min_density": 0.2, "sum_min_density": {"layers": 30, "min": 0.3}},
        "layers[0]: sum_min_density.layers must be an array",
    ),
    (
        {"min_density": 0.2, "sum_min_density": {"layers": [WIRE], "min": 1.2}},
        "layers[0]: sum_min_density.min must be in (0, 1], got 1.2",
    ),
    (
        {"min_density": 0.2, "sum_min_density": {"layers": [WIRE], "min": None}},
        "layers[0]: sum_min_density.min must be in (0, 1], got None",
    ),
    (
        {"sum_min_density": {"layers": [FIN], "min": 0.3}},
        "layers[0]: sum_min_density.layers[0] 10/0 is this entry's own layer",
    ),
    (
        {"sum_min_density": {"layers": [FIN_FILL], "min": 0.3}},
        "layers[0]: sum_min_density.layers[0] 10/4 is this entry's own fill_layer",
    ),
    (
        {"sum_min_density": {"layers": [WIRE, GATE, WIRE], "min": 0.3}},
        "layers[0]: sum_min_density.layers names 30/0 twice",
    ),
]

# (the first entry's overrides, the second entry's, the message)
_BAD_FILES = [
    (
        {"exempt_layers": [list(GATE_FILL)]},
        {},
        "layers[0]: exempt_layers[0] 20/4 is the fill_layer of layers[1]",
    ),
    (
        {},
        {"exempt_layers": [list(FIN_FILL)]},
        "layers[1]: exempt_layers[0] 10/4 is the fill_layer of layers[0]",
    ),
    (
        {"sum_min_density": {"layers": [GATE_FILL], "min": 0.3}},
        {},
        "layers[0]: sum_min_density.layers[0] 20/4 is the fill_layer of layers[1]",
    ),
    (
        {},
        {"sum_min_density": {"layers": [FIN_FILL], "min": 0.3}},
        "layers[1]: sum_min_density.layers[0] 10/4 is the fill_layer of layers[0]",
    ),
]


def _stepped(x0, y0, x1, y1, size, step):
    """Every ``size`` um window stepped by ``step`` from the lower-left
    corner of ``x0, y0, x1, y1``, clipped to it."""
    out = []
    y = y0
    while y < y1:
        x = x0
        while x < x1:
            out.append((x, y, min(x + size, x1), min(y + size, y1)))
            x += step
        y += step
    return out


def _sum(layers, minimum):
    return {
        "sum_min_density": {"layers": [list(lay) for lay in layers], "min": minimum}
    }


def _reference_json(heading):
    """The first ``json`` block under ``heading`` in ``docs/cli/fill.md``."""
    section = _REFERENCE.read_text(encoding="utf-8").split(f"\n{heading}\n", 1)[1]
    return section.split("\n```json\n", 1)[1].split("\n```\n", 1)[0]


@pytest.mark.parametrize(("overrides", "message"), _BAD_ENTRIES)
def test_a_bad_window_exempt_or_sum_value_is_refused(tmp_path, overrides, message):
    """Each case is a well-formed entry apart from the named value, so the
    limit a window key needs is given unless the case takes it away."""

    with pytest.raises(FillError, match=re.escape(message)):
        load_fill_rules(rules(tmp_path, entry(**overrides)))


@pytest.mark.parametrize(("first", "second", "message"), _BAD_FILES)
def test_no_entry_names_another_entries_fill_layer_in_the_new_roles(
    tmp_path, first, second, message
):
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path, entry(max_density=0.3, **first), gate_entry(max_density=0.3, **second)
    )
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, path, out)
    assert not out.exists()


def test_an_entry_may_exempt_its_own_fill_layer(tmp_path):
    path = rules(tmp_path, entry(exempt_layers=[list(FIN_FILL)], max_density=0.3))

    assert [r.exempt_layers for r in load_fill_rules(path)] == [(FIN_FILL,)]


def test_the_new_keys_are_read_and_echoed(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(
            min_density=0.2,
            max_density=0.3,
            min_window_um=50,
            min_step_um=10,
            max_window_um=20,
            max_step_um=5,
            exempt_layers=[list(MARK)],
            sum_min_density={"layers": [WIRE], "min": 0.3},
        ),
    )
    out = tmp_path / "out.gds"

    [rule] = load_fill_rules(path)
    assert (rule.min_window_um, rule.min_step_um) == (50.0, 10.0)
    assert (rule.max_window_um, rule.max_step_um) == (20.0, 5.0)
    assert rule.exempt_layers == (MARK,)
    assert (rule.sum_min.layers, rule.sum_min.min_density) == ((WIRE,), 0.3)

    [e] = run(src, path, out)["layers"]
    assert (e["min_window_um"], e["min_step_um"]) == (50.0, 10.0)
    assert (e["max_window_um"], e["max_step_um"]) == (20.0, 5.0)
    assert e["exempt_layers"] == ["91/0"]
    assert e["sum_min_density"] == {"layers": ["30/0"], "min": 0.3}


def test_without_the_keys_a_limit_uses_the_command_line_window(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(min_density=0.2, max_density=0.3))
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, window_um=7.0)["layers"]

    assert [
        e[k] for k in ("min_window_um", "min_step_um", "max_window_um", "max_step_um")
    ] == [
        7.0,
        7.0,
        7.0,
        7.0,
    ]
    assert (e["exempt_layers"], e["sum_min_density"]) == ([], None)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (
            {"min_density": 0.2, "min_step_um": 150},
            "--rules layer 10/0: min_step_um 150.0 is above min_window_um 100.0",
        ),
        (
            {"max_density": 0.3, "max_window_um": 0.0004},
            "--rules layer 10/0: max_window_um 0.0004 too small to represent",
        ),
        (
            {"min_density": 0.2, "min_window_um": 5, "min_step_um": 0.0004},
            "--rules layer 10/0: min_step_um 0.0004 too small to represent",
        ),
    ],
    ids=["step above --window", "window", "step"],
)
def test_a_window_the_run_cannot_hold_is_refused(tmp_path, overrides, message):
    """A step is also checked against ``--window``, which the file cannot
    see; nothing is written."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(**overrides))
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, path, out, window_um=100.0)
    assert not out.exists()


def test_the_minimum_and_the_maximum_have_their_own_windows(tmp_path):
    """Over one 10 um window 25 tiles reach 25 %, so filling stops there,
    although each 5 um window would still take two more below 30 %."""
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(min_density=0.25, min_window_um=10, max_density=0.3, max_window_um=5),
    )
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10)["layers"][0]

    fill, _ = fill_in(out, FIN_FILL)
    assert e["fill_shape_count"] == fill.count() == 25
    for x in (0, 5):
        for y in (0, 5):
            assert density(fill, x, y, x + 5, y + 5) <= 0.3
    assert (e["misses"], e["target_reached"]) == ([], True)
    assert e["density_after"] == {"min": 0.25, "max": 0.25, "mean": 0.25}


def test_a_miss_names_the_limit_and_its_window(tmp_path):
    """Each 5 um window takes 15 tiles below the 0.6 maximum; a keep-out
    leaves the 10 um window at 0.45, below its 0.5. Only the minimum's
    window, the 10 um one, is a miss."""
    src = write(tmp_path / "in.gds", [(NO_FILL, (0, 0, 5, 5))])
    path = rules(
        tmp_path,
        entry(
            exclude_layers=[list(NO_FILL)],
            min_density=0.5,
            min_window_um=10,
            max_density=0.6,
            max_window_um=5,
        ),
    )
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10)["layers"][0]

    assert e["fill_shape_count"] == 3 * 15
    assert e["misses"] == [
        {"window_um": window(0, 0, 10, 10), "missed": "min", "density_after": 0.45}
    ]
    assert e["target_reached"] is False


def test_added_fill_never_exceeds_a_stepped_maximum(tmp_path):
    """4 um tiles over 5 um windows stepped by 2 um, so a tile lies in up to
    four windows on an axis; every window of the output is measured. A tile
    that only a shifted window refuses is left out, where the unstepped
    windows would take it."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(fill_size_um=4, max_density=0.7, max_window_um=5))
    out = tmp_path / "out.gds"

    [plain] = run(src, path, out, extent_um=(0, 0, 12, 12), window_um=12)["layers"]
    path = rules(
        tmp_path,
        entry(fill_size_um=4, max_density=0.7, max_window_um=5, max_step_um=2),
    )
    out = tmp_path / "stepped.gds"

    e = run(src, path, out, extent_um=(0, 0, 12, 12), window_um=12)["layers"][0]

    fill, _ = fill_in(out, FIN_FILL)
    windows = _stepped(0, 0, 12, 12, 5, 2)
    assert len(windows) == 6 * 6
    assert max(density(fill, *w) for w in windows) <= 0.7
    assert 0 < e["fill_shape_count"] < plain["fill_shape_count"]
    assert (e["misses"], e["target_reached"]) == ([], True)


def test_a_stepped_maximum_refuses_a_tile_that_only_a_shifted_window_sees(tmp_path):
    """1 um tiles, 4 um windows stepped by 2 um over a 6 um extent. The
    first eight tiles fill window (0, 0) to its cap; the ninth would pass
    it, although window (2, 0), which it also lies in, has room. Only rows
    0, 1 and 4 get tiles."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(max_density=0.5, max_window_um=4, max_step_um=2))
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 6, 6), window_um=6)["layers"][0]

    fill, _ = fill_in(out, FIN_FILL)
    assert e["fill_shape_count"] == 18
    assert sorted({c[1] for c in corners(out, FIN_FILL)}) == [0, 1, 4]
    assert all(c[2] - c[0] == c[3] - c[1] == 1 for c in corners(out, FIN_FILL))
    assert max(density(fill, *w) for w in _stepped(0, 0, 6, 6, 4, 2)) == 0.5
    assert (fill & region(0, 2, 6, 4)).is_empty()
    assert (fill & region(0, 5, 6, 6)).is_empty()
    assert e["misses"] == []


def test_stepped_windows_start_at_the_boundary_corner_and_are_clipped(tmp_path):
    """Over 5..11 the windows of 4 um start at 5, 7 and 9; the last is
    clipped to 2 um, and a 1 um shape fills a quarter of it."""
    src = write(tmp_path / "in.gds", [(FIN, (10, 10, 11, 11))])
    path = rules(tmp_path, entry(max_density=0.2, max_window_um=4, max_step_um=2))
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(5, 5, 11, 11), window_um=6)["layers"][0]

    assert e["misses"] == [
        {"window_um": window(9, 9, 11, 11), "missed": "max", "density_after": 0.25}
    ]
    assert e["target_reached"] is False


@pytest.mark.parametrize(
    ("window_dbu", "step_dbu"), [(3000, 3000), (3000, 700), (2500, 1000)]
)
def test_a_tiles_area_in_each_window_is_its_clipped_area(window_dbu, step_dbu):
    """The window lattice and the tile-to-windows arithmetic, against the
    booleans they stand in for."""
    left, bottom, right, top = 1000, 2000, 10_000, 9000
    bounds = kdb.Region(kdb.Box(left, bottom, right, top))
    tiling = fill_windows.Tiling(kdb, bounds, window_dbu, step_dbu)

    expected = [
        (x, y, min(x + window_dbu, right), min(y + window_dbu, top))
        for y in range(bottom, top, step_dbu)
        for x in range(left, right, step_dbu)
    ]
    assert [(w.left, w.bottom, w.right, w.top) for w in tiling.windows] == expected
    assert tiling.covered(bounds) == [
        float(w.width() * w.height()) for w in tiling.windows
    ]
    for x, y in ((1000, 2000), (1999, 2001), (4000, 4000), (8700, 4600), (7000, 2000)):
        tile = kdb.Box(x, y, x + 1234, y + 4321)
        exact = {
            index: (kdb.Region(tile) & window_).area()
            for index, window_ in enumerate(tiling.regions)
        }
        assert dict(tiling.overlapped(tile)) == {i: a for i, a in exact.items() if a}
        assert tiling.covered(kdb.Region(tile)) == [float(a) for a in exact.values()]


def test_windows_in_a_hole_of_the_boundary_hold_nothing_and_empty_rows_are_skipped():
    """A boundary with a hole: the windows inside it have no area, so a tile
    there lies in no window. Two squares far apart leave the rows between
    them empty, which costs no boolean against the windows."""
    bounds = kdb.Region(kdb.Box(0, 0, 20_000, 20_000)) - kdb.Region(
        kdb.Box(5000, 5000, 15_000, 15_000)
    )
    tiling = fill_windows.Tiling(kdb, bounds, 4000, 2000)
    assert not bounds.is_box()
    assert len(tiling.windows) == 10 * 10
    assert tiling.areas == [
        float((kdb.Region(w) & bounds).area()) for w in tiling.windows
    ]
    assert tiling.areas.count(0.0) > 0

    in_hole = kdb.Box(9000, 9000, 11_000, 11_000)
    assert tiling.overlapped(in_hole) == []
    assert tiling.covered(kdb.Region(in_hole)) == [0.0] * 100

    apart = kdb.Region(kdb.Box(2000, 2000, 4000, 4000)) + kdb.Region(
        kdb.Box(18_000, 18_000, 20_000, 20_000)
    )
    apart.merge()
    exact = [(apart & window_).area() for window_ in tiling.regions]
    assert sum(exact) == 2 * 4 * 2000 * 2000 and 0 < exact.count(0) < 100
    assert tiling.covered(apart) == [float(a) for a in exact]


@pytest.mark.parametrize(
    ("marker", "exempt"),
    [
        ((6, 6, 7, 7), True),
        ((10, 6, 12, 7), True),
        ((10, 10, 12, 12), True),
        ((11, 6, 12, 7), False),
    ],
    ids=["inside", "edge", "corner", "clear"],
)
def test_a_window_touching_an_exempt_layer_is_held_to_no_limit(
    tmp_path, marker, exempt
):
    """The drawn square already fills window (5, 5) past the maximum. Where
    the marker touches that window it is neither a miss nor refused fill."""
    src = write(tmp_path / "in.gds", [(FIN, (5, 5, 8, 8)), (MARK, marker)])
    path = rules(tmp_path, entry(max_density=0.3, exempt_layers=[list(MARK)]))
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["layers"][0]

    fill, _ = fill_in(out, FIN_FILL)
    assert e["exempt_layers"] == ["91/0"]
    assert density(fill, 5, 5, 10, 10) == (16 / 25 if exempt else 0.0)
    assert e["fill_shape_count"] == (21 + 16 if exempt else 21)
    assert e["misses"] == (
        []
        if exempt
        else [
            {"window_um": window(5, 5, 10, 10), "missed": "max", "density_after": 0.36}
        ]
    )
    assert e["target_reached"] is exempt


def test_an_exempt_window_is_not_filled_for_a_minimum_but_counts_in_the_densities(
    tmp_path,
):
    src = write(tmp_path / "in.gds", [(MARK, (6, 6, 7, 7))])
    path = rules(tmp_path, entry(min_density=0.5, exempt_layers=[list(MARK)]))
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["layers"][0]

    fill, _ = fill_in(out, FIN_FILL)
    assert (fill & region(5, 5, 10, 10)).is_empty()
    assert e["fill_shape_count"] == 3 * 13
    assert (e["misses"], e["target_reached"]) == ([], True)
    assert e["density_after"] == {"min": 0.0, "max": 0.52, "mean": 0.39}


def test_only_the_touching_windows_of_a_stepped_maximum_are_exempt(tmp_path):
    src = write(tmp_path / "in.gds", [(MARK, (0, 0, 1, 1))])
    path = rules(
        tmp_path,
        entry(
            max_density=0.3, max_window_um=5, max_step_um=2, exempt_layers=[list(MARK)]
        ),
    )
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10)["layers"][0]

    fill, _ = fill_in(out, FIN_FILL)
    held = [w for w in _stepped(0, 0, 10, 10, 5, 2) if w[:2] != (0, 0)]
    assert held
    assert max(density(fill, *w) for w in held) == pytest.approx(0.3)
    assert e["misses"] == []


def test_an_exclusion_covering_everything_leaves_no_tile_to_check(tmp_path):
    """With nothing free there is no candidate: every minimum window is a
    miss, the maximum is never passed, and the output is still written."""
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(min_density=0.5, min_window_um=5, min_step_um=2, max_density=0.6),
    )
    out = tmp_path / "out.gds"

    e = run(
        src,
        path,
        out,
        extent_um=(0, 0, 10, 10),
        exclude_um=[(0, 0, 10, 10)],
        window_um=5,
    )["layers"][0]

    assert e["fill_shape_count"] == 0
    assert fill_in(out, FIN_FILL)[0].is_empty()
    assert [m["missed"] for m in e["misses"]] == ["min"] * 5 * 5
    assert e["target_reached"] is False


def test_a_summed_minimum_counts_the_other_layers_drawing(tmp_path):
    """Window (0, 0) starts at 0.4 from WIRE, so it needs three tiles for
    0.5; the others need thirteen each."""
    src = write(tmp_path / "in.gds", [(WIRE, (0, 0, 5, 2))])
    path = rules(tmp_path, entry(**_sum([WIRE], 0.5)))
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["layers"][0]

    assert e["fill_shape_count"] == 3 + 3 * 13
    assert (e["misses"], e["target_reached"]) == ([], True)
    assert e["min_density"] is None


def test_the_sum_adds_per_layer_areas_and_the_fill_goes_to_the_entry(tmp_path):
    """Overlapping shapes on two layers count twice; the fill lands on the
    stating entry's fill layer only."""
    src = write(tmp_path / "in.gds", [(WIRE, (0, 0, 5, 2)), (GATE, (0, 0, 5, 2))])
    path = rules(tmp_path, entry(**_sum([WIRE, GATE], 0.6)))
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["layers"][0]

    assert e["fill_shape_count"] == 3 * 15
    assert (e["misses"], e["target_reached"]) == ([], True)
    fill, layout = fill_in(out, FIN_FILL)
    assert fill.count() == e["fill_shape_count"]
    assert layout.find_layer(*GATE_FILL) is None


def test_the_sum_sees_the_fill_the_other_entries_add_in_the_run(tmp_path):
    """GATE's entry fills its layer first, which meets the sum on its own:
    FIN adds nothing while GATE is in the run, and everything without it."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(**_sum([GATE], 0.5)), gate_entry())
    out = tmp_path / "out.gds"

    fin, gate = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["layers"]
    assert [(e["layer"], e["fill_shape_count"]) for e in (fin, gate)] == [
        ("10/0", 0),
        ("20/0", 100),
    ]
    assert (fin["misses"], gate["misses"]) == ([], [])

    [narrowed] = run(
        src, path, out, extent_um=(0, 0, 10, 10), window_um=5, layers=[FIN]
    )["layers"]
    assert narrowed["fill_shape_count"] == 4 * 13
    assert narrowed["misses"] == []


def test_a_summed_layer_left_out_by_layers_counts_its_input_fill_only(tmp_path):
    """With GATE's entry out of the run the sum sees GATE's drawing and the
    fill already in the input, 2 of 25 in one window, and nothing is added
    for it."""
    src = write(tmp_path / "in.gds", [(GATE_FILL, (0, 0, 2, 1))])
    path = rules(tmp_path, entry(**_sum([GATE], 0.5)), gate_entry())
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5, layers=[FIN])[
        "layers"
    ]

    assert e["fill_shape_count"] == 11 + 3 * 13
    assert e["misses"] == []
    assert fill_in(out, GATE_FILL)[0].count() == 1


def test_a_window_below_the_summed_minimum_is_a_sum_miss(tmp_path):
    src = write(tmp_path / "in.gds", [(NO_FILL, (5, 5, 10, 10))])
    path = rules(tmp_path, entry(exclude_layers=[list(NO_FILL)], **_sum([WIRE], 0.5)))
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["layers"][0]

    assert e["misses"] == [
        {"window_um": window(5, 5, 10, 10), "missed": "sum_min", "density_after": 0.0}
    ]
    assert e["target_reached"] is False
    assert e["fill_shape_count"] == 3 * 13


def test_the_minimums_and_the_maximum_are_listed_per_window(tmp_path):
    """Window (0, 0) is kept out and fails both minimums, at 0.0 of its own
    and 0.4 summed. Window (5, 0) is drawn past the maximum, so it gets no
    fill and fails the sum and the maximum; the sum pulls the rest up to
    the maximum's seven tiles, 0.28, and they still fail it. Within a window
    the minimums come before the maximum."""
    src = write(
        tmp_path / "in.gds",
        [(NO_FILL, (0, 0, 5, 5)), (WIRE, (0, 0, 5, 2)), (FIN, (5, 0, 8, 3))],
    )
    path = rules(
        tmp_path,
        entry(
            exclude_layers=[list(NO_FILL)],
            min_density=0.2,
            max_density=0.3,
            **_sum([WIRE], 0.6),
        ),
    )
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["layers"][0]

    assert [
        (m["missed"], m["window_um"]["left"], m["window_um"]["bottom"])
        for m in e["misses"]
    ] == [
        ("min", 0, 0),
        ("sum_min", 0, 0),
        ("sum_min", 5, 0),
        ("max", 5, 0),
        ("sum_min", 0, 5),
        ("sum_min", 5, 5),
    ]
    assert [m["density_after"] for m in e["misses"]] == [
        0.0,
        0.4,
        0.36,
        0.36,
        0.28,
        0.28,
    ]
    assert e["fill_shape_count"] == 2 * 7
    assert e["target_reached"] is False


def test_a_minimum_and_a_maximum_with_different_windows_list_their_own(tmp_path):
    """Over 10 um the layer stops at 0.55, below its 0.6; the 5 um window
    the drawn square fills is past its 0.6. Each miss names its own window."""
    src = write(tmp_path / "in.gds", [(NO_FILL, (0, 0, 5, 5)), (FIN, (5, 5, 10, 10))])
    path = rules(
        tmp_path,
        entry(
            exclude_layers=[list(NO_FILL)],
            min_density=0.6,
            min_window_um=10,
            max_density=0.6,
            max_window_um=5,
        ),
    )
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10)["layers"][0]

    assert e["fill_shape_count"] == 2 * 15
    assert e["misses"] == [
        {"window_um": window(0, 0, 10, 10), "missed": "min", "density_after": 0.55},
        {"window_um": window(5, 5, 10, 10), "missed": "max", "density_after": 1.0},
    ]
    assert e["target_reached"] is False


@pytest.mark.parametrize(
    "heading",
    ["### A window per limit", "### A minimum over a sum of layers"],
)
def test_the_documented_examples_fill_and_meet_their_limits(tmp_path, heading):
    src = write(
        tmp_path / "in.gds", [((2, 0), (10, 10, 14, 12)), ((1, 0), (2, 2, 4, 4))]
    )
    path = rules(tmp_path, text=_reference_json(heading))
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 60, 60), window_um=30)["layers"]

    assert e["layer"] == "2/0"
    assert e["fill_shape_count"] > 0
    assert (e["misses"], e["target_reached"]) == ([], True)


def test_the_documented_window_example_holds_in_every_stepped_window(tmp_path):
    src = write(tmp_path / "in.gds", [((2, 0), (10, 10, 14, 12))])
    path = rules(tmp_path, text=_reference_json("### A window per limit"))
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 60, 60), window_um=30)["layers"]

    both = fill_in(out, (2, 4))[0] + fill_in(out, (2, 0))[0]
    minimums = [density(both, *w) for w in _stepped(0, 0, 60, 60, 50, 10)]
    assert len(minimums) == 6 * 6
    assert min(minimums) >= 0.2 - 1e-9
    maximums = [density(both, *w) for w in _stepped(0, 0, 60, 60, 20, 20)]
    assert max(maximums) <= 0.6 + 1e-9
    assert (e["min_window_um"], e["min_step_um"], e["max_window_um"]) == (
        50.0,
        10.0,
        20.0,
    )


def test_the_documented_sum_example_counts_the_named_layer(tmp_path):
    src = write(tmp_path / "in.gds", [((1, 0), (2, 2, 4, 4))])
    path = rules(tmp_path, text=_reference_json("### A minimum over a sum of layers"))
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 20, 20), window_um=10)["layers"]

    assert e["sum_min_density"] == {"layers": ["1/0"], "min": 0.3}
    assert e["misses"] == []
    wire, layout = fill_in(out, (1, 0))
    fill, _ = fill_in(out, (2, 4))
    assert density(wire + fill, 0, 0, 10, 10) >= 0.3
    assert layout.find_layer(1, 4) is None


def test_cli_text_names_the_window_of_each_miss(tmp_path, capsys):
    """The minimum is judged over 10 um windows stepped by 5 um, the maximum
    over 5 um ones; only the minimum's window, with a keep-out in it, is a
    miss, and the line says which window it was judged in."""
    src = write(tmp_path / "in.gds", [(NO_FILL, (0, 0, 5, 5))])
    path = rules(
        tmp_path,
        entry(
            exclude_layers=[list(NO_FILL)],
            min_density=0.5,
            min_window_um=10,
            min_step_um=5,
            max_density=0.6,
            max_window_um=5,
        ),
    )
    out = tmp_path / "out.gds"
    argv = [
        "fill",
        str(src),
        "--rules",
        path,
        "--extent",
        "0,0,10,10",
        "--window",
        "10",
        "-o",
        str(out),
    ]

    assert main(argv) == 0
    text = capsys.readouterr().out
    assert "window_um: 10.0" in text
    assert text.count("\nmiss: ") == 1
    assert (
        "miss: 10/0 [0.0, 0.0, 10.0, 10.0] min density_after=0.45 "
        "window=10.0 step=5.0" in text
    )

    assert main([*argv, "--format", "json"]) == 0
    [e] = json.loads(capsys.readouterr().out)["layers"]
    assert (
        e["min_window_um"],
        e["min_step_um"],
        e["max_window_um"],
        e["max_step_um"],
    ) == (
        10.0,
        5.0,
        5.0,
        5.0,
    )
    assert e["misses"] == [
        {"window_um": window(0, 0, 10, 10), "missed": "min", "density_after": 0.45}
    ]
