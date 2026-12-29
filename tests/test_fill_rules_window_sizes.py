"""``klt fill --rules``: several ``fill_size_um`` rectangles against limits that
have their own windows."""

from __future__ import annotations

import pytest

from helpers.fill_rules_fixture import (
    FIN_FILL,
    GATE,
    corners,
    density,
    entry,
    fill_in,
    rules,
    run,
    write,
)


@pytest.mark.parametrize("missed", ["min", "sum_min"])
def test_a_smaller_size_serves_a_minimum_over_its_own_windows(tmp_path, missed):
    """The minimum's 5 um windows differ from the 10 um ``--window``. The 4 um
    tiles leave the last one at 0.36, so the 2 um size listed after them goes
    there and only there, for the entry's own minimum and the summed one."""
    limit = (
        {"min_density": 0.5}
        if missed == "min"
        else {"sum_min_density": {"layers": [list(GATE)], "min": 0.5}}
    )
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(fill_size_um=[[4, 4], [2, 2]], min_window_um=5, **limit),
    )
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10)["layers"]

    assert e["fill_sizes_used"] == [
        {"fill_size_um": [4.0, 4.0], "fill_shape_count": 4},
        {"fill_size_um": [2.0, 2.0], "fill_shape_count": 2},
    ]
    assert corners(out, FIN_FILL)[-2:] == [(8, 4, 10, 6), (8, 6, 10, 8)]
    assert e["density_after"]["max"] == 0.72
    assert (e["misses"], e["target_reached"]) == ([], True)


def test_every_size_respects_a_stepped_maximum(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(
            fill_size_um=[[4, 4], [1, 1]],
            max_density=0.7,
            max_window_um=5,
            max_step_um=2.5,
        ),
    )
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10)["layers"]

    assert [used["fill_size_um"] for used in e["fill_sizes_used"]] == [
        [4.0, 4.0],
        [1.0, 1.0],
    ]
    fill, _ = fill_in(out, FIN_FILL)
    for x in (0, 2.5, 5, 7.5):
        for y in (0, 2.5, 5, 7.5):
            window = (x, y, min(x + 5, 10), min(y + 5, 10))
            assert density(fill, *window) <= 0.7, window
    assert e["misses"] == []
