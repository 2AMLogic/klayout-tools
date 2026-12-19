"""Unit tests for :mod:`klayout_tools.extract_dead_metal` (issue #5545).

The module is pure data shaping over the plain dicts ``_detect_dead_metal``
returns -- no KLayout dependency at all -- so its edge cases (two roles on one
stream layer, ordering, float summation, the empty case, the exact-equality
warning swap) are pinned here directly, without building a layout.

The end-to-end contract that `klt extract --omit-dead-metal` composes out of
these helpers lives in ``tests/test_extract_dead_metal_omit.py``.

The ``DrawnShapeIndex`` tests at the bottom (issue #8419) pin the ``shapes``
count itself: that the one-pass index agrees with the per-cluster
``Region.interacting`` it replaced on a fill-heavy fixture, and that it makes
no whole-region scan per cluster, which was the quadratic term.
"""

from __future__ import annotations

import klayout.db as kdb

from klayout_tools._drawn_shape_index import DrawnShapeIndex
from klayout_tools.extract_dead_metal import (
    dead_metal_warning,
    drop_dead_metal_rows,
    summarize_dead_metal,
)

# `extract_dead_metal.py`'s pure helpers, exercised without a layout: the
# roll-up is plain data shaping over `_detect_dead_metal`'s dict output, so the
# edge cases below are cheaper and sharper to pin here than via extraction.


def _cluster(role, layer, datatype, shapes, area):
    return {
        "role": role,
        "layer": layer,
        "datatype": datatype,
        "bbox_um": {"left": 0.0, "bottom": 0.0, "right": 1.0, "top": 1.0},
        "shapes": shapes,
        "area_um2": area,
    }


def test_summarize_dead_metal_groups_and_sorts_by_layer_datatype_role():
    """One row per distinct `(role, layer, datatype)`, sorted by `(layer,
    datatype, role)` -- two roles on one stream layer stay separate rows."""
    summary = summarize_dead_metal(
        [
            _cluster("via1", 68, 44, 3, 0.25),
            _cluster("metal2", 69, 20, 1, 0.5),
            _cluster("metal2", 69, 20, 2, 0.25),
            _cluster("metal2_alt", 69, 20, 1, 0.125),
        ]
    )

    assert [(r["layer"], r["datatype"], r["role"]) for r in summary["by_layer"]] == [
        (68, 44, "via1"),
        (69, 20, "metal2"),
        (69, 20, "metal2_alt"),
    ]
    assert summary["clusters"] == 4
    assert summary["shapes"] == 7
    assert summary["area_um2"] == 1.125
    met2 = summary["by_layer"][1]
    assert (met2["clusters"], met2["shapes"], met2["area_um2"]) == (2, 3, 0.75)


def test_summarize_dead_metal_rounds_float_summation_artifacts():
    """Areas are summed from already-rounded per-cluster values and re-rounded,
    so the field is a stable, diffable number rather than `0.30000000000000004`."""
    summary = summarize_dead_metal(
        [_cluster("metal1", 68, 20, 1, 0.1) for _ in range(3)]
    )
    assert summary["area_um2"] == 0.3
    assert summary["by_layer"][0]["area_um2"] == 0.3


def test_summarize_dead_metal_empty_is_zeroed_not_none():
    assert summarize_dead_metal([]) == {
        "clusters": 0,
        "shapes": 0,
        "area_um2": 0.0,
        "by_layer": [],
    }


def test_summarize_dead_metal_empty_total_area_is_a_float():
    """``0 == 0.0`` hides an int total; the documented example shows ``0.0``."""
    assert isinstance(summarize_dead_metal([])["area_um2"], float)


def test_drop_dead_metal_rows_is_a_no_op_without_the_flag():
    """`omit=False` returns the same list object and leaves `warnings` alone."""
    rows = [_cluster("metal1", 68, 20, 1, 0.5)]
    warnings = [dead_metal_warning(rows, omitted=False), "unrelated"]
    before = list(warnings)

    assert drop_dead_metal_rows(rows, warnings, False) is rows
    assert warnings == before


def test_drop_dead_metal_rows_swaps_only_the_exact_warning_it_wrote():
    """The rewrite is an exact-equality swap of the string `dead_metal_warning`
    produced, so an unrelated warning that merely mentions dead metal is left
    untouched."""
    rows = [_cluster("metal1", 68, 20, 1, 0.5)]
    decoy = "dead_metal[] mentioned by some other diagnostic"
    warnings = [decoy, dead_metal_warning(rows, omitted=False)]

    assert drop_dead_metal_rows(rows, warnings, True) == []
    assert warnings == [decoy, dead_metal_warning(rows, omitted=True)]


def test_drop_dead_metal_rows_with_nothing_to_drop():
    """An empty list appended no warning in the first place, so the flag has
    nothing to rewrite and nothing to drop."""
    warnings = ["unrelated"]
    assert drop_dead_metal_rows([], warnings, True) == []
    assert warnings == ["unrelated"]


def test_dead_metal_warning_singular_and_plural_wording():
    """The counts are pluralised independently -- one cluster of two shapes
    reads "1 routing-stack cluster (2 shapes ...)"."""
    one = dead_metal_warning([_cluster("metal1", 68, 20, 2, 0.5)], omitted=False)
    assert one.startswith("1 routing-stack cluster (2 shapes on 68/20)")

    many = dead_metal_warning(
        [_cluster("metal1", 68, 20, 1, 0.5), _cluster("via1", 68, 44, 1, 0.25)],
        omitted=False,
    )
    assert many.startswith("2 routing-stack clusters (2 shapes on 68/20, 68/44)")


def test_dead_metal_warning_omitted_form_differs_only_in_its_tail():
    """Counts, layers and the whole explanatory body are byte-identical; only
    the closing pointer changes."""
    rows = [_cluster("metal1", 68, 20, 1, 0.5)]
    full = dead_metal_warning(rows, omitted=False)
    omitted = dead_metal_warning(rows, omitted=True)
    shared = "connection you intended is missing -- "

    assert full.split(shared)[0] == omitted.split(shared)[0]
    assert full.endswith("see dead_metal[] for the per-cluster layer/bbox/shape count.")
    assert "dead_metal[]" not in omitted.split(shared)[1]
    assert "dead_metal_summary" in omitted


# `shapes` attribution (issue #8419): `_detect_dead_metal` reports, per dead
# cluster, how many *drawn* polygons touch it. The first implementation asked
# `drawn.interacting(cluster).count()` once per cluster -- a whole-region scan
# each time, quadratic under `--abstract-cells` where every abstracted
# instance's interior wiring is a dead cluster. The tests below hold the
# indexed `DrawnShapeIndex` to that method's exact output and to a per-cluster
# cost bound that does not depend on the wall clock.


def _per_cluster_interacting(drawn: kdb.Region, dead: kdb.Region) -> list[int]:
    """The pre-#8419 count, verbatim: one whole-region ``interacting`` per
    cluster of ``dead`` over ``drawn`` under raw-polygon semantics."""
    return [
        drawn.interacting(kdb.Region(cluster)).count()
        for cluster in dead.merged().each()
    ]


def _fill_heavy_regions(n_macros: int) -> tuple[kdb.Region, kdb.Region]:
    """``(drawn, dead)`` in the shape ``_detect_dead_metal`` sees them.

    One macro stamp holds a 10x10 grid of isolated fill squares, a row of three
    abutting fill squares with a zero-width segment on its end, a square drawn
    twice with a zero-height segment across it, a point inside a fill square, a
    wire a black box cuts in half, a wire whose netted middle leaves both ends
    dead (the left one abutting a live pad, which a further dead square touches
    at one corner), a dead ring with a live square against its hole wall, and a
    45-degree diamond whose only contact with a live square is one vertex.
    The stamp is instanced ``n_macros`` times under every rotation and mirror,
    30 um apart so stamps never touch.
    """
    drawn: list[kdb.Polygon] = []
    netted: list[kdb.Polygon] = []
    mask: list[kdb.Polygon] = []

    def add(target: list[kdb.Polygon], t: kdb.Trans, box: kdb.Box) -> None:
        target.append(kdb.Polygon(box).transformed(t))

    for n in range(n_macros):
        t = kdb.Trans(n % 4, bool(n % 8 >= 4), 30000 * (n % 8), 30000 * (n // 8))
        for i in range(10):
            for j in range(10):
                add(
                    drawn,
                    t,
                    kdb.Box(i * 1000, j * 1000, i * 1000 + 500, j * 1000 + 500),
                )
        for x in (0, 500, 1000):  # abutting row: one cluster of three shapes
            add(drawn, t, kdb.Box(x, 10000, x + 500, 10500))
        add(drawn, t, kdb.Box(1500, 10000, 1500, 10500))  # zero-width segment: counts
        add(drawn, t, kdb.Box(2000, 10000, 2500, 10500))  # drawn twice: counts once
        add(drawn, t, kdb.Box(2000, 10000, 2500, 10500))
        add(drawn, t, kdb.Box(1900, 10250, 2600, 10250))  # zero-height: never counts
        add(drawn, t, kdb.Box(250, 250, 250, 250))  # point inside a fill square
        add(drawn, t, kdb.Box(4000, 10000, 8000, 10500))  # wire a black box cuts
        mask.append(kdb.Polygon(kdb.Box(4000, 10000, 5500, 10500)).transformed(t))
        add(drawn, t, kdb.Box(4000, 11000, 8000, 11500))  # netted middle, dead ends
        add(netted, t, kdb.Box(5000, 11000, 7000, 11500))
        add(drawn, t, kdb.Box(3500, 11000, 4000, 11500))  # live pad on the left end
        add(netted, t, kdb.Box(3500, 11000, 4000, 11500))
        add(drawn, t, kdb.Box(3000, 11500, 3500, 12000))  # dead square on its corner
        ring = kdb.Region(kdb.Box(9000, 10000, 10500, 11500)) - kdb.Region(
            kdb.Box(9300, 10300, 10200, 11200)
        )
        drawn.extend(polygon.transformed(t) for polygon in ring.each())
        add(drawn, t, kdb.Box(9300, 10300, 10200, 11200))  # live square in the hole
        add(netted, t, kdb.Box(9300, 10300, 10200, 11200))
        diamond = kdb.Polygon(
            [
                kdb.Point(11500, 10000),
                kdb.Point(12000, 10500),
                kdb.Point(11500, 11000),
                kdb.Point(11000, 10500),
            ]
        )
        drawn.append(diamond.transformed(t))
        add(drawn, t, kdb.Box(12000, 10500, 12500, 11000))  # live square, one vertex
        add(netted, t, kdb.Box(12000, 10500, 12500, 11000))

    drawn_region = kdb.Region(drawn)
    drawn_region.merged_semantics = False
    return drawn_region, (drawn_region - kdb.Region(mask)) - kdb.Region(netted)


def _counts_by_bbox(drawn: kdb.Region, dead: kdb.Region) -> dict[tuple, int]:
    """``shapes`` per cluster, keyed by its bbox corners (identity stamp)."""
    index = DrawnShapeIndex(drawn)
    counts: dict[tuple, int] = {}
    for cluster in dead.merged().each():
        box = cluster.bbox()
        counts[(box.left, box.bottom, box.right, box.top)] = index.count_touching(
            cluster
        )
    return counts


def test_drawn_shape_index_matches_per_cluster_interacting_on_fill_heavy_fixture():
    """Every cluster's ``shapes`` from the index equals the whole-region
    ``Region.interacting`` count it replaced, under every rotation and mirror
    the fixture stamps -- the edge sweep's verdicts on the degenerate shapes
    and on the point contact are themselves orientation-dependent (a
    zero-width segment turns zero-height at 90 degrees), so the index inherits
    KLayout's answer rather than recomputing one. The identity stamp's
    roll-up: 104 single-shape clusters, three of two, the row with its
    segment (four)."""
    for n_macros in (1, 6, 8):
        drawn, dead = _fill_heavy_regions(n_macros)
        index = DrawnShapeIndex(drawn)
        counts = [index.count_touching(cluster) for cluster in dead.merged().each()]

        assert counts == _per_cluster_interacting(drawn, dead)
        assert len(counts) == 108 * n_macros
        if n_macros == 1:
            assert sorted(counts) == sorted([1] * 104 + [2] * 3 + [4])


def test_drawn_shape_index_keeps_raw_polygon_and_touching_semantics():
    """The count is of drawn polygons, not merged geometry -- three abutting
    boxes are three, plus the zero-width segment on their end -- while an
    identical duplicate is one and a zero-height segment or a point is nothing,
    however much it overlaps; a cluster that is a fragment of a drawn wire
    counts the whole wire; and a live shape is counted when it shares an edge
    or a box corner with a dead one, but not when all it shares is one vertex
    of a non-Manhattan edge."""
    drawn, dead = _fill_heavy_regions(n_macros=1)
    fill = {
        (i * 1000, j * 1000, i * 1000 + 500, j * 1000 + 500): 1
        for i in range(10)
        for j in range(10)
    }

    assert _counts_by_bbox(drawn, dead) == {
        **fill,
        (0, 10000, 1500, 10500): 4,  # the row, with the zero-width segment
        (2000, 10000, 2500, 10500): 1,  # the duplicate, under a zero-height segment
        (5500, 10000, 8000, 10500): 1,  # the wire's right half: whole wire
        (4000, 11000, 5000, 11500): 2,  # left end: wire and the live pad
        (7000, 11000, 8000, 11500): 1,  # right end: wire alone
        (3000, 11500, 3500, 12000): 2,  # dead square on the live pad's corner
        (9000, 10000, 10500, 11500): 2,  # ring and the live square in its hole
        (11000, 10000, 12000, 11000): 1,  # diamond: its live square is one vertex
    }


def test_drawn_shape_index_scans_only_each_cluster_s_neighbourhood(monkeypatch):
    """The quadratic term was one ``Region.interacting`` over the whole ``drawn``
    region per cluster. The index still makes one ``interacting`` per cluster,
    but over the bbox-touching candidates only: exactly one
    ``Shapes.each_touching`` query and one scan per cluster, and the largest
    region any scan runs on is the fixture's neighbourhood (four shapes) at
    sixteen macros exactly as at two -- where the whole-region reference scans
    a region that grows with the macro count."""
    queries: list[int] = []
    scan_sizes: list[int] = []
    whole_region_sizes: dict[int, int] = {}
    interacting, each_touching = kdb.Region.interacting, kdb.Shapes.each_touching

    def recording(fn, sink, size):
        def wrapper(obj, *args, **kwargs):
            sink.append(size(obj))
            return fn(obj, *args, **kwargs)

        return wrapper

    monkeypatch.setattr(
        kdb.Region, "interacting", recording(interacting, scan_sizes, kdb.Region.count)
    )
    monkeypatch.setattr(
        kdb.Shapes, "each_touching", recording(each_touching, queries, kdb.Shapes.size)
    )

    for n_macros in (2, 16):
        drawn, dead = _fill_heavy_regions(n_macros)
        clusters = list(dead.merged().each())
        queries.clear()
        scan_sizes.clear()
        index = DrawnShapeIndex(drawn)
        counts = [index.count_touching(cluster) for cluster in clusters]

        assert len(queries) == len(scan_sizes) == len(clusters) == 108 * n_macros
        assert max(scan_sizes) == 4

        scan_sizes.clear()
        assert _per_cluster_interacting(drawn, dead) == counts
        assert set(scan_sizes) == {drawn.count()}
        whole_region_sizes[n_macros] = drawn.count()

    assert whole_region_sizes[16] > whole_region_sizes[2] > 4
