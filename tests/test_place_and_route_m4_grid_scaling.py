"""Scaling and lookup tests for the ASAP7 M4 track-grid repair (issue #11644).

The repair once asked the whole merged M4 layer a question per target (a
difference against the layer, an ``interacting`` and a merge per candidate)
and the whole V3, V4 and M4.pin layers one per candidate, so its cost grew
with targets x layer size and a large routed block never finished. The
scaling tests compare CPU time between two background sizes, so they hold on
a slow or loaded runner; the repairs are timed apart from the one-off scan
and index build, which are linear in the layer by design. The rest pins the
cut and label lookups to the whole-layer operations they replaced.
"""

from __future__ import annotations

import gc
import random
import time
from functools import cache

import klayout.db as kdb

from klayout_tools import place_and_route_m4_grid as m4_grid
from klayout_tools.place_and_route_m4_grid import _CutIndex, _LabelIndex

DBU = 0.00025
LAYERS = {"M4": (40, 0), "V3": (35, 0), "V4": (45, 0)}
PIN = (40, 251)

#: Off-grid targets, far from the background and from each other, so every
#: one is repaired and the repairs alone are what the first test times.
_TARGETS = 100

#: Background sizes: 4x the clean M4 polygons, each with its V3, V4 and
#: M4.pin label, so a per-target cost proportional to the layer grows ~4x
#: and a neighbourhood one stays flat. The limit sits well between them.
_BACKGROUNDS = (20_000, 80_000)
_MAX_REPAIR_GROWTH = 3.0

#: Targets and background both 4x: a pass linear in either grows ~4x, one
#: proportional to their product ~16x. The limit sits between.
_MAX_TOTAL_GROWTH = 9.0


def _nm(value: float) -> int:
    return int(round(value / 1000.0 / DBU))


@cache
def _background(count: int) -> tuple[kdb.Region, kdb.Region, kdb.Region, kdb.Texts]:
    """``count`` clean on-track M4 wires (far above the targets), each
    carrying a V3, a V4 and a pin label: one collection per layer, for a
    fresh layout to take in a single insert."""
    m4, v3, v4, labels = kdb.Region(), kdb.Region(), kdb.Region(), kdb.Texts()
    for i in range(count):
        x, y = (i % 400) * 1000, (5000 + (i // 400) * 4) * 48
        m4.insert(kdb.Box(_nm(x), _nm(y), _nm(x + 300), _nm(y + 24)))
        v3.insert(kdb.Box(_nm(x + 100), _nm(y + 3), _nm(x + 118), _nm(y + 21)))
        v4.insert(kdb.Box(_nm(x + 200), _nm(y + 6), _nm(x + 212), _nm(y + 18)))
        labels.insert(kdb.Text(f"L{i}", _nm(x + 150), _nm(y + 12)))
    return m4, v3, v4, labels


def _layout(targets: int, background: int) -> tuple[kdb.Layout, kdb.Cell]:
    """A fresh layout with ``targets`` off-grid 24 nm M4 stubs and
    ``background`` clean wires beside them."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("top")
    layer = {name: layout.layer(*ld) for name, ld in LAYERS.items()}
    for i in range(targets):
        x = i * 2000
        top.shapes(layer["M4"]).insert(
            kdb.Box(_nm(x), _nm(53988), _nm(x + 300), _nm(54012))
        )
    m4, v3, v4, labels = _background(background)
    top.shapes(layer["M4"]).insert(m4)
    top.shapes(layer["V3"]).insert(v3)
    top.shapes(layer["V4"]).insert(v4)
    top.shapes(layout.layer(*PIN)).insert(labels)
    return layout, top


def _seconds(targets: int, background: int, monkeypatch) -> tuple[float, float]:
    """CPU seconds of the whole pass on a fresh layout, and of the repairs
    alone (every ``_repair_polygon`` call, inclusive), checking it did the
    work."""
    layout, top = _layout(targets, background)
    spent = {"repairs": 0.0}
    real = m4_grid._repair_polygon

    def timed(*args, **kwargs):
        start = time.process_time()
        try:
            return real(*args, **kwargs)
        finally:
            spent["repairs"] += time.process_time() - start

    with monkeypatch.context() as patching:
        patching.setattr(m4_grid, "_repair_polygon", timed)
        # A full collection of a long test session's heap costs seconds and
        # would land on whichever part it interrupts.
        gc.collect()
        gc.disable()
        start = time.process_time()
        try:
            report = m4_grid.repair_m4_grid(
                kdb,
                layout=layout,
                top_cell=top,
                variant="asap7A",
                lef_to_gds=LAYERS,
            )
            total = time.process_time() - start
        finally:
            gc.enable()
    # Every background V3 sits inside its 24 nm wire, 3 nm from each edge:
    # the landing check (issue #12601) counts them all, in one pass over the
    # layer that the total below includes.
    landings = report.pop("v3_landing_check")
    assert (landings["cuts"], landings["edges"]) == (background, 2 * background)
    assert report == {
        "status": "repaired",
        "reason": None,
        "patches": 2 * targets,
        "targets": targets,
        "repaired": targets,
        "left": 0,
        "left_by_class": dict.fromkeys(m4_grid._LEFT_CLASSES, 0),
    }
    return total, spent["repairs"]


def test_each_targets_cost_does_not_grow_with_the_background(monkeypatch):
    small_background, large_background = _BACKGROUNDS

    def fastest(background: int) -> float:
        runs = [_seconds(_TARGETS, background, monkeypatch) for _ in range(2)]
        return min(repairs for _, repairs in runs)

    small, large = fastest(small_background), fastest(large_background)
    growth = large / small
    assert growth < _MAX_REPAIR_GROWTH, (growth, small, large)


def test_total_cost_grows_with_targets_and_background_not_their_product(
    monkeypatch,
):
    small_background, large_background = _BACKGROUNDS

    def fastest(targets: int, background: int) -> float:
        runs = [_seconds(targets, background, monkeypatch) for _ in range(2)]
        return min(total for total, _ in runs)

    small = fastest(_TARGETS, small_background)
    large = fastest(4 * _TARGETS, large_background)
    growth = large / small
    assert growth < _MAX_TOTAL_GROWTH, (growth, small, large)


def _same(first: kdb.Region, second: kdb.Region) -> bool:
    return (first ^ second).is_empty()


def _strings(texts: kdb.Texts) -> list[str]:
    return sorted(text.string for text in texts.each())


def test_cut_lookup_keeps_the_merged_semantics_of_the_whole_layer():
    """Two touching cuts are one polygon to ``Region.interacting``, so a
    patch that reaches only one of them is still refused when the other
    overlaps the target; the lookup must say the same."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("top")
    v3 = layout.layer(*LAYERS["V3"])
    for box in ((0, 0, 100, 100), (100, 0, 200, 100), (5000, 0, 5100, 100)):
        top.shapes(v3).insert(kdb.Box(*box))
    cuts = kdb.Region(top.begin_shapes_rec(v3))
    assert cuts.count() == 3
    index = _CutIndex(cuts)
    # The target overlaps the first cut of the pair only.
    target = kdb.Region(kdb.Box(0, -10, 100, 20))
    patch = kdb.Region(kdb.Box(0, 20, 300, 120))
    # Both cuts of the pair interact with the patch; merged, they are one
    # polygon that overlaps the target, so the patch is not refused.
    assert index.interacting(patch).count() == 1
    assert index.interacting(patch).not_overlapping(target).is_empty()
    for probe in (
        kdb.Region(kdb.Box(90, 50, 110, 60)),
        kdb.Region(kdb.Box(0, 100, 50, 200)),
        patch - kdb.Region(kdb.Box(100, 20, 200, 120)),
        kdb.Region(kdb.Box(0, 0, 6000, 10)),
    ):
        assert _same(index.interacting(probe), cuts.interacting(probe))


def test_label_lookup_counts_a_label_on_the_patch_edge():
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("top")
    pin = layout.layer(*PIN)
    for name, (x, y) in {
        "inside": (50, 50),
        "edge": (0, 50),
        "corner": (100, 100),
        "outside": (-1, 50),
        "far": (9000, 9000),
    }.items():
        top.shapes(pin).insert(kdb.Text(name, x, y))
    labels = kdb.Texts(top.begin_shapes_rec(pin))
    index = _LabelIndex(kdb, labels)
    box = kdb.Region(kdb.Box(0, 0, 100, 100))
    assert _strings(index.interacting(box)) == ["corner", "edge", "inside"]
    for probe in (
        box,
        box - kdb.Region(kdb.Box(40, 40, 60, 60)),
        kdb.Region(kdb.Box(-500, -500, 9500, 9500)),
    ):
        assert _strings(index.interacting(probe)) == _strings(labels.interacting(probe))
    assert _strings(
        index.interacting(box).not_interacting(kdb.Region(kdb.Box(0, 0, 100, 99)))
    ) == ["corner"]


def test_lookups_match_the_whole_layers_under_random_probes():
    rng = random.Random(11644)

    def cuts(boxes: int, span: int) -> tuple[kdb.Region, kdb.Texts]:
        layout = kdb.Layout()
        top = layout.create_cell("top")
        v3, pin = layout.layer(*LAYERS["V3"]), layout.layer(*PIN)
        # Cut boxes on a coarse lattice, so neighbours touch and overlap.
        for i in range(boxes):
            x, y = rng.randrange(0, span) * 40, rng.randrange(0, span) * 40
            width, height = rng.choice((40, 80)), rng.choice((40, 80))
            top.shapes(v3).insert(kdb.Box(x, y, x + width, y + height))
            top.shapes(pin).insert(
                kdb.Text(
                    f"p{i}", x + rng.randrange(-40, 81), y + rng.randrange(-40, 81)
                )
            )
        return kdb.Region(top.begin_shapes_rec(v3)), kdb.Texts(
            top.begin_shapes_rec(pin)
        )

    for _ in range(12):
        layer, labels = cuts(150, 40)
        cut_index, label_index = _CutIndex(layer), _LabelIndex(kdb, labels)

        def probe(longest: int) -> kdb.Region:
            x, y = rng.randrange(-800, 1800) * 20, rng.randrange(-800, 1800) * 20
            width, height = (
                rng.randrange(1, longest) * 10,
                rng.randrange(1, longest) * 10,
            )
            region = kdb.Region(kdb.Box(x, y, x + width, y + height))
            if rng.random() < 0.5:
                # A patch shape: the band minus a piece of the target.
                region -= kdb.Region(
                    kdb.Box(
                        x + width // 4, y + height // 4, x + 3 * width // 4, y + height
                    )
                )
            return region

        for _ in range(25):
            region, other = probe(600), probe(600)
            assert _same(cut_index.interacting(region), layer.interacting(region))
            assert _same(
                cut_index.interacting(region).not_overlapping(other),
                layer.interacting(region).not_overlapping(other),
            )
            found = label_index.interacting(region)
            assert _strings(found) == _strings(labels.interacting(region))
            assert _strings(found.not_interacting(other)) == _strings(
                labels.interacting(region).not_interacting(other)
            )
