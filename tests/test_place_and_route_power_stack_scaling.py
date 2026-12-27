"""Scaling and lookup tests for the ASAP7 power-stack repair (issue #11180).

The repair once asked a whole-layer ``Region`` question per via stack, so its
cost grew with targets x layer polygons. The scaling test compares each pass's
CPU time between two grid sizes, so it holds on a slow or loaded runner. The
rest pins :class:`PatchedLayer` to the whole-``Region`` operations it replaced.
"""

from __future__ import annotations

import gc
import random
import time

import klayout.db as kdb

from klayout_tools import place_and_route_power_stack as power_stack
from klayout_tools.place_and_route_power_stack_index import PatchedLayer

DBU = 0.00025
LAYERS = {"M3": (30, 0), "V3": (35, 0), "M4": (40, 0), "V4": (45, 0), "M5": (50, 0)}
_PASSES = ("_repair_m4_enclosure", "_repair_m5_enclosure", "_repair_m3_stubs")

#: Grid sides: 4x the stacks, so a linear pass grows ~4x and a quadratic one
#: ~16x. The limit sits between them with room for timer noise on both.
_SIDES = (20, 40)
_MAX_GROWTH = 9.0


def _box(x0: int, y0: int, x1: int, y1: int) -> kdb.Box:
    """A box given in nanometres (4 dbu each)."""
    return kdb.Box(4 * x0, 4 * y0, 4 * x1, 4 * y1)


def _grid(side: int) -> tuple[kdb.Layout, kdb.Cell]:
    """``side`` x ``side`` isolated stacks, each a target of all three passes:
    a cut with no M4 enclosure, an M5 strap flush with the cut's bottom end
    (so the M5 patch is drawn), and a short M3 stub."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("top")
    index = {name: layout.layer(*ld) for name, ld in LAYERS.items()}
    for i in range(side):
        for j in range(side):
            x, y = i * 1000, j * 1000
            for name, box in (
                ("V4", _box(x, y, x + 216, y + 24)),
                ("M4", _box(x, y, x + 216, y + 24)),
                ("M5", _box(x, y, x + 216, y + 124)),
                ("V3", _box(x + 99, y + 3, x + 117, y + 21)),
                ("M3", _box(x + 99, y - 5, x + 117, y + 29)),
            ):
                top.shapes(index[name]).insert(box)
    return layout, top


def _pass_seconds(side: int, monkeypatch) -> dict[str, float]:
    """CPU seconds each pass spends on a fresh grid, checking it did the work."""
    spent: dict[str, float] = {}

    def timed(name, function):
        def wrapper(*args, **kwargs):
            # A full collection of a long test session's heap costs seconds and
            # would land on whichever pass it interrupts.
            gc.collect()
            gc.disable()
            start = time.process_time()
            try:
                return function(*args, **kwargs)
            finally:
                spent[name] = time.process_time() - start
                gc.enable()

        return wrapper

    layout, top = _grid(side)
    with monkeypatch.context() as patching:
        for name in _PASSES:
            patching.setattr(power_stack, name, timed(name, getattr(power_stack, name)))
        report = power_stack.repair_power_stack(
            kdb, layout=layout, top_cell=top, variant="asap7", lef_to_gds=LAYERS
        )
    done = {"targets": side * side, "repaired": side * side, "left": 0}
    for family in ("v4_m4_enclosure", "v4_m5_enclosure", "m3_stub_spacing"):
        assert report[family] == done, family
    assert report["patches"] == 3 * side * side
    return spent


def test_each_pass_scales_with_the_stack_count_not_its_square(monkeypatch):
    small_side, large_side = _SIDES

    def fastest(side: int) -> dict[str, float]:
        runs = [_pass_seconds(side, monkeypatch) for _ in range(2)]
        return {name: min(run[name] for run in runs) for name in _PASSES}

    small, large = fastest(small_side), fastest(large_side)
    growth = {name: large[name] / small[name] for name in _PASSES}
    assert max(growth.values()) < _MAX_GROWTH, (growth, small, large)


def _merged(*boxes: kdb.Box) -> kdb.Region:
    region = kdb.Region()
    for box in boxes:
        region.insert(box)
    return region.merged()


def _same(first: kdb.Region, second: kdb.Region) -> bool:
    return (first ^ second).is_empty()


def test_a_patch_joins_every_conductor_it_touches_corners_included():
    left, right = kdb.Box(0, 0, 100, 100), kdb.Box(300, 100, 400, 200)
    far = kdb.Box(9000, 0, 9100, 100)
    layer = PatchedLayer(kdb, _merged(left, right, far), DBU)
    assert _same(layer.polygons(left), _merged(left))
    # Overlaps ``left``, meets ``right`` at one corner only.
    bridge = kdb.Box(50, 0, 300, 100)
    layer.add(bridge)
    assert _same(layer.polygons(left), _merged(left, bridge, right))
    assert layer.polygons(left).count() == 1
    assert _same(
        layer.conductor(right, _box(0, 0, 100, 100)), _merged(left, bridge, right)
    )
    assert _same(layer.region(), _merged(left, bridge, right, far))


def test_an_isolated_patch_is_its_own_conductor_across_tiles():
    layer = PatchedLayer(kdb, kdb.Region(), DBU)
    # 5 um long at a 0.25 nm dbu: five tiles, negative coordinates included.
    patch = kdb.Box(-10000, 0, 10000, 40)
    layer.add(patch)
    for probe in (kdb.Box(-10000, 0, -9990, 10), kdb.Box(9990, 0, 10000, 10)):
        assert _same(layer.near(probe), _merged(patch))
        assert _same(layer.polygons(probe), _merged(patch))
    assert layer.near(kdb.Box(0, 4100, 10, 4110)).is_empty()


def test_a_ring_and_a_45_degree_polygon_stay_whole_conductors():
    ring = _merged(kdb.Box(0, 0, 4000, 4000)) - _merged(kdb.Box(100, 100, 3900, 3900))
    slant = kdb.Polygon([kdb.Point(5000, 0), kdb.Point(5400, 400), kdb.Point(5400, 0)])
    region = ring.dup()
    region.insert(slant)
    layer = PatchedLayer(kdb, region.merged(), DBU)
    corner = kdb.Box(0, 0, 10, 10)
    # Only the pieces near a query box come back, but the whole ring is one
    # conductor: its far side belongs to the polygon touching the near one.
    assert layer.near(corner).area() < ring.area()
    far_side = kdb.Box(3900, 2000, 4000, 2010)
    assert not layer.conductor(corner, far_side).is_empty()
    assert _same(layer.polygons(corner), ring)
    assert _same(layer.near(kdb.Box(5390, 0, 5400, 10)), kdb.Region(slant))


def test_lookups_match_the_whole_region_operations_under_random_patches():
    rng = random.Random(11180)

    def box(longest: int) -> kdb.Box:
        x, y = rng.randrange(-3000, 9000, 50), rng.randrange(-3000, 9000, 50)
        width, height = rng.randrange(50, longest, 50), rng.randrange(50, 400, 50)
        if rng.random() < 0.5:
            width, height = height, width
        return kdb.Box(x, y, x + width, y + height)

    for _ in range(20):
        whole = _merged(*(box(3000) for _ in range(40)))
        layer = PatchedLayer(kdb, whole, DBU)
        for _ in range(30):
            patch = box(600)
            layer.add(patch)
            whole = (whole + _merged(patch)).merged()
            at, zone = box(300), box(900)
            touching = whole.interacting(kdb.Region(at)).merged()
            clip = kdb.Region(zone)
            assert _same(layer.near(zone) & clip, whole & clip)
            assert _same(layer.conductor(at, zone) & clip, touching & clip)
            assert _same(layer.polygons(at), touching)
        assert _same(layer.region(), whole)
