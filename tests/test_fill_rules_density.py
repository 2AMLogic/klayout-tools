"""``klt fill --rules``: the per-layer minimum and maximum density (issues
#10983, #11049, #11052), and how ``enclosed_by`` limits them (issue #11066).
Every tile counts its clipped area in each window it overlaps, so the
edge-crossing tests use 4 x 4 um tiles over 5 um windows; the totals carry
from one listed size to the next. The process is invented
(``tests/helpers/fill_rules_fixture.py``).
"""

from __future__ import annotations

import pytest

from helpers.fill_rules_fixture import (
    FIN,
    FIN_FILL,
    FIN_FILL2,
    NO_FILL,
    VIA_FILL,
    corners,
    density,
    entry,
    fill_in,
    gap_holds,
    gate_entry,
    miss,
    region,
    rules,
    run,
    split_entry,
    via_entry,
    write,
)


def _square(tmp_path, shapes=(), size=1, **limits):
    """Fill a 10 x 10 um extent of four 5 um windows with ``size`` um tiles;
    ``(the layer's report entry, the output path)``."""
    src = write(tmp_path / "in.gds", shapes)
    path = rules(tmp_path, entry(fill_size_um=size, **limits))
    out = tmp_path / "out.gds"
    report = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)
    return report["layers"][0], out


def _split_square(tmp_path, shapes=(), **overrides):
    """``_square`` with the fin layer's fill split over its two
    destinations (issue #11052)."""
    src = write(tmp_path / "in.gds", shapes)
    path = rules(tmp_path, split_entry(**overrides))
    out = tmp_path / "out.gds"
    report = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)
    return report["layers"][0], out


def _both(out):
    """The output's fill on both fin destinations, as one region."""
    return fill_in(out, FIN_FILL)[0] + fill_in(out, FIN_FILL2)[0]


def test_a_tile_crossing_window_edges_counts_in_each_and_respects_the_maximum(
    tmp_path,
):
    e, out = _square(tmp_path, size=4, max_density=0.7)

    fill, _ = fill_in(out, FIN_FILL)
    assert e["fill_shape_count"] == 2
    assert corners(out, FIN_FILL) == [(0, 0, 4, 4), (4, 4, 8, 8)]
    densities = [density(fill, x, y, x + 5, y + 5) for y in (0, 5) for x in (0, 5)]
    assert densities == pytest.approx([0.68, 0.12, 0.12, 0.36])
    assert max(densities) <= 0.7
    assert e["density_after"] == {"min": 0.12, "max": 0.68, "mean": 0.32}
    assert (e["misses"], e["target_reached"]) == ([], True)


def test_a_window_already_above_the_maximum_is_a_miss_and_gets_no_fill(tmp_path):
    e, out = _square(tmp_path, [(FIN, (6, 6, 9, 9))], max_density=0.3)

    fill, _ = fill_in(out, FIN_FILL)
    assert e["misses"] == [miss((5, 5, 10, 10), "max", 0.36, 5)]
    assert e["target_reached"] is False
    assert (fill & region(5, 5, 10, 10)).is_empty()
    assert e["fill_shape_count"] == 3 * 7
    assert e["density_after"] == {"min": 0.28, "max": 0.36, "mean": 0.3}


def test_drawn_area_counts_toward_the_maximum(tmp_path):
    e, out = _square(tmp_path, [(FIN, (0, 0, 2, 2))], max_density=0.3)

    assert e["fill_shape_count"] == 3 + 3 * 7
    assert e["density_after"] == {"min": 0.28, "max": 0.28, "mean": 0.28}
    assert (e["misses"], e["target_reached"]) == ([], True)


def test_a_window_that_cannot_reach_the_minimum_is_a_miss(tmp_path):
    e, out = _square(tmp_path, size=4, min_density=0.5)

    assert e["fill_shape_count"] == 4
    assert e["misses"] == [miss((5, 5, 10, 10), "min", 0.36, 5)]
    assert e["target_reached"] is False


def test_fill_stops_once_each_window_reaches_the_minimum(tmp_path):
    e, out = _square(tmp_path, min_density=0.2)

    assert e["fill_shape_count"] == 4 * 5
    assert e["density_after"] == {"min": 0.2, "max": 0.2, "mean": 0.2}
    assert (e["misses"], e["target_reached"]) == ([], True)


def test_without_density_limits_every_free_tile_is_used(tmp_path):
    e, out = _square(tmp_path)

    assert e["fill_shape_count"] == 100
    assert e["density_after"] == {"min": 1.0, "max": 1.0, "mean": 1.0}
    assert (e["min_density"], e["max_density"], e["target_reached"]) == (
        None,
        None,
        None,
    )
    assert e["misses"] == []


def test_misses_are_listed_per_layer_by_window_and_limit(tmp_path):
    src = write(tmp_path / "in.gds", [(FIN, (6, 6, 9, 9)), (NO_FILL, (0, 20, 10, 30))])
    path = rules(
        tmp_path,
        entry(min_density=0.2, max_density=0.3, exclude_layers=[[90, 5]]),
        gate_entry(min_density=0.2),
    )
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 10, 30), window_um=5)

    fin, gate = report["layers"]
    located = [
        (m["missed"], m["window_um"]["left"], m["window_um"]["bottom"])
        for m in fin["misses"]
    ]
    assert located == [
        ("max", 5, 5),
        ("min", 0, 20),
        ("min", 5, 20),
        ("min", 0, 25),
        ("min", 5, 25),
    ]
    assert fin["target_reached"] is False
    assert (gate["misses"], gate["target_reached"]) == ([], True)


def test_the_maximum_carries_from_one_listed_size_to_the_next(tmp_path):
    """The 4 x 4 tile fills a window to the maximum exactly. The 2 x 2 tiles
    listed after it count toward the same total, so none goes into that
    window, and no window passes the maximum."""
    e, out = _square(tmp_path, size=[[4, 4], [2, 2]], max_density=0.64)

    fill, _ = fill_in(out, FIN_FILL)
    tiles = corners(out, FIN_FILL)
    assert e["fill_sizes_used"] == [
        {"fill_size_um": [4.0, 4.0], "fill_shape_count": 1},
        {"fill_size_um": [2.0, 2.0], "fill_shape_count": 12},
    ]
    assert e["fill_shape_count"] == len(tiles) == 13
    assert (fill & region(0, 0, 5, 5)).area() == 16 * 10**6
    assert gap_holds(tiles, 0, 0)
    densities = [density(fill, x, y, x + 5, y + 5) for y in (0, 5) for x in (0, 5)]
    assert densities == pytest.approx([0.64] * 4)
    assert e["density_after"] == {"min": 0.64, "max": 0.64, "mean": 0.64}
    assert (e["misses"], e["target_reached"]) == ([], True)


def test_a_smaller_size_reaches_the_minimum_where_the_larger_cannot(tmp_path):
    """Alone, 4 x 4 tiles leave the last window at 0.36, below the minimum.
    The 2 x 2 tiles listed after them go where the 4 x 4 ones left room and
    bring it past the minimum, and only there: the totals carry, so windows
    already at the minimum get no more."""
    alone, _out = _square(tmp_path, size=4, min_density=0.5)
    assert alone["fill_sizes_used"] == [
        {"fill_size_um": [4.0, 4.0], "fill_shape_count": 4}
    ]
    assert alone["misses"] == [miss((5, 5, 10, 10), "min", 0.36, 5)]

    e, out = _square(tmp_path, size=[[4, 4], [2, 2]], min_density=0.5)

    assert corners(out, FIN_FILL) == [
        (0, 0, 4, 4),
        (0, 4, 4, 8),
        (4, 0, 8, 4),
        (4, 4, 8, 8),
        (8, 4, 10, 6),
        (8, 6, 10, 8),
    ]
    assert e["fill_sizes_used"] == [
        {"fill_size_um": [4.0, 4.0], "fill_shape_count": 4},
        {"fill_size_um": [2.0, 2.0], "fill_shape_count": 2},
    ]
    assert e["density_after"] == {"min": 0.6, "max": 1.0, "mean": 0.72}
    assert (e["misses"], e["target_reached"]) == ([], True)


def _left_half(tmp_path, enclosed=True, **limits):
    """A 10 x 10 um extent of four 5 um windows whose left half a producer
    fills, and an entry of 1 um tiles that must (``enclosed``) lie inside
    that fill; ``(the entry's report, the output path)``."""
    src = write(tmp_path / "in.gds", [(NO_FILL, (5, 0, 10, 10))])
    producer = via_entry(fill_size_um=5, exclude_layers=[list(NO_FILL)])
    group = {"fill_layer": list(VIA_FILL), "margin_um": 0}
    dependent = entry(
        layer=[40, 0],
        fill_layer=[40, 4],
        enclosed_by=[group] if enclosed else [],
        **limits,
    )
    path = rules(tmp_path, producer, dependent)
    out = tmp_path / "out.gds"
    report = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)
    return report["layers"][1], out


def test_a_window_enclosure_leaves_short_of_the_minimum_is_a_miss(tmp_path):
    """Only the left windows hold candidates, so the right ones stay empty:
    each is reported, and the refused tiles add no density."""
    e, out = _left_half(tmp_path, min_density=0.5)

    fill, _ = fill_in(out, (40, 4))
    assert corners(out, VIA_FILL) == [(0, 0, 5, 5), (0, 5, 5, 10)]
    assert e["fill_shape_count"] == 26
    assert (fill & region(5, 0, 10, 10)).is_empty()
    assert e["density_after"] == {"min": 0.0, "max": 0.52, "mean": 0.26}
    assert e["misses"] == [
        miss((5, 0, 10, 5), "min", 0.0, 5),
        miss((5, 5, 10, 10), "min", 0.0, 5),
    ]
    assert e["target_reached"] is False

    free, _ = _left_half(tmp_path, enclosed=False, min_density=0.5)
    assert (free["fill_shape_count"], free["misses"], free["target_reached"]) == (
        52,
        [],
        True,
    )


def test_enclosed_fill_respects_the_maximum_and_adds_no_density_outside(tmp_path):
    e, out = _left_half(tmp_path, max_density=0.3)

    fill, _ = fill_in(out, (40, 4))
    assert e["fill_shape_count"] == 14
    covered = [density(fill, x, y, x + 5, y + 5) for y in (0, 5) for x in (0, 5)]
    assert covered == pytest.approx([0.28, 0.0, 0.28, 0.0])
    assert e["density_after"] == {"min": 0.0, "max": 0.28, "mean": 0.14}
    assert (e["misses"], e["target_reached"]) == ([], True)


def test_enclosed_fill_stops_at_the_minimum_inside_and_misses_it_outside(tmp_path):
    e, out = _left_half(tmp_path, min_density=0.2, max_density=0.3)

    fill, _ = fill_in(out, (40, 4))
    assert e["fill_shape_count"] == 10
    covered = [density(fill, x, y, x + 5, y + 5) for y in (0, 5) for x in (0, 5)]
    assert covered == pytest.approx([0.2, 0.0, 0.2, 0.0])
    assert e["density_after"] == {"min": 0.0, "max": 0.2, "mean": 0.1}
    assert e["misses"] == [
        miss((5, 0, 10, 5), "min", 0.0, 5),
        miss((5, 5, 10, 10), "min", 0.0, 5),
    ]
    assert e["target_reached"] is False


def test_fill_on_the_second_destination_counts_toward_the_maximum(tmp_path):
    """The window measures both destinations: 4 um^2 already on 10/5 leave
    room for 3 tiles where the empty window took 7."""
    e, out = _split_square(tmp_path, [(FIN_FILL2, (0, 0, 2, 2))], max_density=0.3)

    assert e["fill_shape_count"] == 3 + 3 * 7 == sum(e["fill_counts"].values())
    assert e["density_before"] == {"min": 0.0, "max": 0.16, "mean": 0.04}
    assert e["density_after"] == {"min": 0.28, "max": 0.28, "mean": 0.28}
    assert (e["misses"], e["target_reached"]) == ([], True)
    assert len(corners(out, FIN_FILL)) + len(corners(out, FIN_FILL2)) == 24 + 1
    both = _both(out)
    assert [density(both, x, y, x + 5, y + 5) for y in (0, 5) for x in (0, 5)] == (
        pytest.approx([0.28] * 4)
    )


def test_fill_on_the_second_destination_counts_toward_the_minimum(tmp_path):
    """Its window needs one more tile to reach the minimum, the others five
    each; stopping and the destination of the one tile both follow from the
    lattice."""
    e, out = _split_square(tmp_path, [(FIN_FILL2, (0, 0, 2, 2))], min_density=0.2)

    assert e["fill_shape_count"] == 1 + 3 * 5
    assert e["fill_counts"] == {"10/4": 8, "10/5": 8}
    assert (2, 0, 3, 1) in corners(out, FIN_FILL)
    assert [c for c in corners(out, FIN_FILL2) if c[0] < 5 and c[1] < 5] == [
        (0, 0, 2, 2)
    ]
    assert e["density_after"] == {"min": 0.2, "max": 0.2, "mean": 0.2}
    assert (e["misses"], e["target_reached"]) == ([], True)


def test_a_window_already_above_the_maximum_on_the_second_destination_is_a_miss(
    tmp_path,
):
    e, out = _split_square(tmp_path, [(FIN_FILL2, (6, 6, 9, 9))], max_density=0.3)

    assert e["misses"] == [miss((5, 5, 10, 10), "max", 0.36, 5)]
    assert e["target_reached"] is False
    assert ((_both(out) - region(6, 6, 9, 9)) & region(5, 5, 10, 10)).is_empty()
    assert e["fill_shape_count"] == 21 == sum(e["fill_counts"].values())
    assert e["density_after"] == {"min": 0.28, "max": 0.36, "mean": 0.3}


def test_fill_on_the_second_destination_alone_can_reach_the_minimum(tmp_path):
    """A window no new tile may enter meets its minimum through the fill
    already on 10/5, so it is not a miss."""
    e, out = _split_square(
        tmp_path,
        [(FIN_FILL2, (0, 0, 5, 1.5)), (NO_FILL, (0, 0, 5, 5))],
        min_density=0.3,
        exclude_layers=[[90, 5]],
    )

    assert (e["misses"], e["target_reached"]) == ([], True)
    assert e["density_after"] == {"min": 0.3, "max": 0.32, "mean": 0.315}
    assert (fill_in(out, FIN_FILL)[0] & region(0, 0, 5, 5)).is_empty()
    assert (0, 0, 5, 1.5) in corners(out, FIN_FILL2)
    assert ((_both(out) - region(0, 0, 5, 1.5)) & region(0, 0, 5, 5)).is_empty()


def test_stepped_limits_on_fill_enclosed_by_a_summed_minimum_producer(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        via_entry(
            enclosed_by=[{"fill_layer": list(FIN_FILL2), "margin_um": 0}],
            min_density=0.25,
            max_density=0.5,
            max_window_um=2,
            max_step_um=1,
        ),
        split_entry(sum_min_density={"layers": [[50, 0]], "min": 0.5}),
    )
    out = tmp_path / "out.gds"

    via, fin = run(src, path, out, extent_um=(0, 0, 4, 4), window_um=4)["layers"]

    assert (via["layer"], fin["layer"]) == ("30/0", "10/0")
    assert fin["target_reached"] is True
    assert via["target_reached"] is False
    assert via["misses"] == [miss((0, 0, 4, 4), "min", 0.1875, 4)]
    assert fin["fill_counts"] == {"10/4": 4, "10/5": 4}
    assert corners(out, VIA_FILL) == [(1, 0, 2, 1), (1, 1, 2, 2), (3, 0, 4, 1)]
