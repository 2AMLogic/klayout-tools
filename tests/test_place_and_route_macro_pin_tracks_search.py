"""Nearest manufacturing-grid origins for finite routing track patterns."""

from random import Random
from time import process_time

import pytest

import klayout_tools.place_and_route_pin_tracks as pin_tracks
from klayout_tools.place_and_route_macro_pin_tracks import parse_pin_track_report
from klayout_tools.place_and_route_pin_tracks import (
    Figure,
    TrackLayer,
    nearest_on_track_offset,
    off_track_pins,
)
from test_place_and_route_macro_pin_tracks import _MET4, TRACKS, figure, only, stdout


def test_the_nearest_offset_clears_the_off_track_pin_on_the_grid():
    off = {"C": [figure("met4", 2075, 1145, 2455, 1525)]}
    assert nearest_on_track_offset(off, TRACKS, origin=(0, 0), grid=5) == (0, -25)
    on = {"A": [figure("met3", 1190, 2000, 1570, 2380)]}
    assert nearest_on_track_offset(on, TRACKS, origin=(0, 0), grid=5) == (0, 0)


def test_pins_on_different_layers_take_an_offset_on_both_axes():
    pins = {
        "by_x": [figure("vx", 2075, 1000, 2455, 2000)],
        "by_y": [figure("hy", 2000, 1145, 3000, 1525)],
    }
    tracks = {
        "vx": TrackLayer("VERTICAL", x=_MET4),
        "hy": TrackLayer("VERTICAL", y=_MET4),
    }
    assert nearest_on_track_offset(pins, tracks, origin=(0, 0), grid=5) == (-35, -25)


@pytest.mark.parametrize(
    "tracks, expected",
    [
        (only(y=[(3, 1, 10)]), None),
        (only(y=[(-2, 1, 10)]), None),
        (only(y=[(3, 2, 7)]), (0, 10)),
        (only(x=[(-10, 2, 21)]), (-10, 0)),
    ],
)
def test_nearest_offset_with_narrow_pin_and_coarse_grid(tracks, expected):
    pins = {"A": [figure("met3", 0, 0, 1, 1)]}
    assert nearest_on_track_offset(pins, tracks, origin=(0, 0), grid=5) == expected


def test_far_pin_reaches_the_last_line_in_the_finite_pattern():
    far = {"A": [figure("met4", 50000, 50000, 50380, 50380)]}
    assert nearest_on_track_offset(far, TRACKS, origin=(0, 0), grid=5) == (0, -30480)


@pytest.mark.parametrize(
    "grid,offset", [(5, (0, -25)), (25, (0, -25)), (40, (0, -40)), (100, (0, -100))]
)
def test_the_offset_is_a_multiple_of_the_manufacturing_grid(grid, offset):
    """A coarser grid moves the offset to the grid's nearest step; an equal
    step on x loses the tie because the smaller |dx| is taken first."""
    off = {"C": [figure("met4", 2075, 1145, 2455, 1525)]}
    found = nearest_on_track_offset(off, TRACKS, origin=(0, 0), grid=grid)
    assert found == offset
    assert all(value % grid == 0 for value in found)


def test_nearest_origin_can_be_outside_a_window_with_a_feasible_corner():
    # (63, 63) is feasible in the initial 64-DBU window, but (0, 65) is closer.
    pins = {
        "A": [Figure("a", 0, 0, 0, 0)],
        "B": [Figure("b", 0, 0, 0, 0)],
    }
    tracks = {
        "a": TrackLayer("VERTICAL", ((63, 1, 1),), ((65, 1, 1),)),
        "b": TrackLayer("HORIZONTAL", y=((63, 2, 2),)),
    }
    assert nearest_on_track_offset(pins, tracks, origin=(0, 0), grid=1) == (0, 65)


@pytest.mark.parametrize("origin", [(0, 0), (3, 1), (-2, 4)])
@pytest.mark.parametrize("grid", [2, 3, 5])
@pytest.mark.parametrize("unidirectional", [True, False])
def test_nearest_origin_agrees_with_exhaustive_grid_search(
    origin, grid, unidirectional
):
    tracks = {
        "v": TrackLayer("VERTICAL", ((-4, 4, 5),), ((-9, 2, 6),), unidirectional),
        "h": TrackLayer("HORIZONTAL", ((9, 1, 1),), ((-7, 5, 4),), unidirectional),
    }
    pins = {
        "A": [Figure("v", 2, 3, 4, 3), Figure("h", 4, 1, 5, 2)],
        "B": [Figure("h", -1, 5, 0, 7)],
        "C": [Figure("v", 1, -5, 2, -3)],
    }
    # All fixture track coordinates and figure edges are within 11 DBU of zero.
    feasible = []
    for x in range(-30, 31, grid):
        for y in range(-30, 31, grid):
            dx, dy = x - origin[0], y - origin[1]
            moved = {
                pin: [
                    Figure(f.layer, f.x0 + dx, f.y0 + dy, f.x1 + dx, f.y1 + dy)
                    for f in figures
                ]
                for pin, figures in pins.items()
            }
            if not off_track_pins(moved, tracks):
                feasible.append((dx * dx + dy * dy, abs(dx), abs(dy), dx, dy))
    expected = min(feasible)[-2:] if feasible else None
    assert nearest_on_track_offset(pins, tracks, origin=origin, grid=grid) == expected


def test_incompatible_pin_phases_remain_infeasible_across_a_long_track_pattern():
    pins = {"A": [Figure("m", 0, 0, 1, 1)], "B": [Figure("m", 3, 0, 4, 1)]}
    tracks = {"m": TrackLayer("VERTICAL", x=((0, 1_000_000, 10),))}
    assert nearest_on_track_offset(pins, tracks, origin=(0, 0), grid=1) is None


@pytest.mark.parametrize("origin,expected", [((1, 1), (1, -1)), ((20, 1), (-8, -1))])
def test_periodic_optimum_must_be_crossed_by_a_finite_track(origin, expected):
    # The first origin can use the closest repeated line. At the second,
    # extending the pitch would invent a closer line past the pattern's end.
    x, y = origin
    pins = {"A": [Figure("m", x, y, x, y)]}
    tracks = {"m": TrackLayer("VERTICAL", x=((2, 3, 5),))}
    assert nearest_on_track_offset(pins, tracks, origin=origin, grid=2) == expected


@pytest.mark.parametrize("count,layers,off", [(300, 2, 67), (100, 3, 35)])
def test_many_phase_infeasible_report(count, layers, off, monkeypatch, record_property):
    """Bound the search work on an infeasible report after OpenROAD exits,
    counted rather than timed: a CPU budget reads the whole worker's time.
    The three-layer fixture has thousands of distinct pin sets on each axis
    at the full common period."""
    rng = Random(10922)
    patterns = [(190, 1471, 680), (200, 1087, 920), (3600, 293, 3400)]
    grid = ["KLT_PIN_TRACKS UNITS 1000 5"]
    for index, (start, lines, step) in enumerate(patterns[:layers]):
        direction = "VERTICAL" if index == 1 else "HORIZONTAL"
        grid.append(f"KLT_PIN_TRACKS LAYER met{index + 3} {direction} 0")
        for axis in ("X", "Y"):
            grid.append(
                f"KLT_PIN_TRACKS PATTERN met{index + 3} {axis} {start} {lines} {step}"
            )
    figures = {}
    for index in range(count):
        layer = index % layers
        x = 5000 * (index % 20) + 5 * rng.randrange(620)
        y = 5000 * (index // 20) + 5 * rng.randrange(620)
        side = 1600 if layer == 2 else 380
        figures[f"P{index}"] = f"met{layer + 3} {x} {y} {x + side} {y + side}"
    text = stdout(
        [("u0", "blk", "BLOCK", dict.fromkeys(figures, True))],
        grid=grid,
        location=(200000, 200000),
        figures=figures,
    )
    # Every candidate pair the pairing step is handed; a Cartesian scan
    # compares them all. Only the search sets this number.
    pairs = 0
    nearest_pair = pin_tracks._nearest_pair

    def counted(xs, ys, all_pins):
        nonlocal pairs
        pairs += len(xs) * len(ys)
        return nearest_pair(xs, ys, all_pins)

    monkeypatch.setattr(pin_tracks, "_nearest_pair", counted)
    start_time = process_time()
    block = parse_pin_track_report(text, [{"instance": "u0"}])
    record_property("report_cpu_ms", (process_time() - start_time) * 1000)
    record_property("pair_count", pairs)
    assert block["off_track_pin_count"] == off
    assert block["macros"][0]["on_track_origin_um"] is None
    # Settled on a subset of the pins: 28,315 and 5,500. An unpruned search
    # over every pin at the common period: 14.9M and 108.9M.
    assert pairs < 1_000_000
