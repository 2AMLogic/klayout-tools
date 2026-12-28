"""The engine's ``pplus.enclosing.comp.1`` / ``.far.1`` runner against the
pinned foundry ``PP.5b`` / ``PP.5di`` / ``PP.5dii`` expressions (issue #7969).

The expressions are transcribed verbatim from ``rule_decks/pplus.drc`` at
commit ``10ee7fc7`` (:func:`_foundry_pp5`) and run in-process, so the
comparison is of the ``PCOMP`` edge portions each check flags, not merely of
their number. The public-rule fixtures are in
``test_drc_implant_extension.py``.
"""

from __future__ import annotations

import random
from types import SimpleNamespace

import klayout.db as kdb
import pytest

from klayout_tools import drc_implant_extension as implant_extension
from klayout_tools.decks import get_deck
from klayout_tools.drc_implant_extension import _one_per_portion, run_implant_extension
from test_drc_implant_extension import (
    _BUTTED_NCOMP,
    _WELL_AROUND,
    _WELL_FROM_LEFT,
    _WELL_FROM_RIGHT,
    COMP,
    DWELL,
    FAR,
    LVPWELL,
    NPLUS,
    NWELL,
    PPLUS,
    STRICT,
    _counts,
    _layout,
    _pcomp_tap,
)

#: Contexts the two 0.16 um expressions cover together with the far one.
_WELLS = {
    "no-well": [],
    "inside-nwell": [(NWELL, _WELL_AROUND)],
    "well-from-left": [(NWELL, _WELL_FROM_LEFT)],
    "well-from-right": [(NWELL, _WELL_FROM_RIGHT)],
    "inside-dnwell": [(DWELL, kdb.Box(-3000, -3000, 6000, 5000))],
}


def _loaded(shapes):
    """``(cell, layout)`` for ``shapes``, in the order the checks take them."""
    layout, top = _layout(shapes)
    return top, layout


def _foundry_pp5(cell, layout):
    """The pinned ``PP.5b`` / ``PP.5di`` / ``PP.5dii`` expressions, verbatim:
    the DRC ``e.and(r)`` is ``e & r`` and ``e.not(r)`` is ``e - r``."""

    def region(layer):
        index = layout.find_layer(*layer)
        return (
            kdb.Region(cell.begin_shapes_rec(index)).merged()
            if index is not None
            else kdb.Region()
        )

    def um(nm):
        return round(nm / 1000 / layout.dbu)

    comp, nplus, pplus = region(COMP), region(NPLUS), region(PPLUS)
    nwell, dnwell, lvpwell = region(NWELL), region(DWELL), region(LVPWELL)
    pcomp = comp & pplus
    pplus_edges, nplus_edges = pplus.edges(), nplus.edges()
    slct = pplus_edges - (pplus_edges & (comp & nplus).edges())
    band = nwell.not_interacting(dnwell).sized(um(429))
    pp5b = pcomp.edges().enclosed_check(
        (slct & nwell) + ((slct - lvpwell) & dnwell),
        um(160),
        False,
        kdb.Edges.Projection,
    )
    pp_5d_pcomp = pcomp.outside(dnwell).edges() - nplus_edges
    background = pplus.outside(dnwell).edges()
    pp5di = (pp_5d_pcomp - band).enclosed_check(
        background, um(20), False, kdb.Edges.Projection
    )
    pp5dii = (pp_5d_pcomp & band).enclosed_check(
        background, um(160), False, kdb.Edges.Projection
    )
    return pp5b, pp5di, pp5dii


def _curated_pp5(cell, layout):
    """The two rules' ``EdgePairs``, straight from the engine's runner."""
    setup = SimpleNamespace(
        layout=layout, nominal_dbu_um=0.001, dbu_scale=0.001 / layout.dbu
    )
    deck = {rule.id: rule for rule in get_deck("gf180mcu")}
    comp = kdb.Region(cell.begin_shapes_rec(layout.find_layer(*COMP)))
    pplus = kdb.Region(cell.begin_shapes_rec(layout.find_layer(*PPLUS))).merged()
    return [
        run_implant_extension(cell, setup, deck[rule_id], comp & pplus, pplus)[0]
        for rule_id in (STRICT, FAR)
    ]


def _portions(*edge_pair_sets):
    """Canonical merged first edges: the ``PCOMP`` edge portions flagged."""
    edges = kdb.Edges()
    for edge_pairs in edge_pair_sets:
        for pair in edge_pairs.each():
            edges.insert(
                kdb.Edge(pair.first.x1, pair.first.y1, pair.first.x2, pair.first.y2)
            )
    return sorted(
        tuple(sorted(((e.x1, e.y1), (e.x2, e.y2)))) for e in edges.merged().each()
    )


def _differential_fixtures():
    """Uniform-margin taps in every context the expressions cover together:
    no well, a well around the tap, a well overlapping its left or its right
    part, a ``DNWELL`` around everything, and a butted right edge."""
    fixtures = [
        pytest.param(_pcomp_tap((margin,) * 4, extra), id=f"{well}-{margin}nm")
        for margin in (0, 10, 20, 80, 160, 200)
        for well, extra in _WELLS.items()
    ]
    fixtures += [
        pytest.param(
            _pcomp_tap((margin, margin, 0, margin), [*_WELLS[well], *_BUTTED_NCOMP]),
            id=f"{well}-butted-{margin}nm",
        )
        for margin in (80, 200)
        for well in ("inside-nwell", "inside-dnwell")
    ]
    return fixtures


@pytest.mark.parametrize("shapes", _differential_fixtures())
def test_flagged_portions_match_the_pinned_foundry_expressions(shapes):
    """Where the expressions cover a tap, the rules flag exactly the ``PCOMP``
    edge portions they flag -- ``PP.5b`` ∪ ``PP.5dii`` for the strict rule and
    ``PP.5di`` for the far one -- not merely the same number of them."""
    cell, layout = _loaded(shapes)
    pp5b, pp5di, pp5dii = _foundry_pp5(cell, layout)
    strict, far = _curated_pp5(cell, layout)
    assert _portions(strict) == _portions(pp5b, pp5dii)
    assert _portions(far) == _portions(pp5di)


def test_far_rule_excludes_butted_edges_and_uses_projection(tmp_path):
    flush = _pcomp_tap((200, 200, 0, 200), _BUTTED_NCOMP)
    stepped = [
        (COMP, kdb.Box(0, 0, 2000, 1000)),
        (PPLUS, kdb.Box(-200, -200, 2020, 600)),
        (PPLUS, kdb.Box(-200, 600, 2010, 1200)),
    ]
    for shapes, expected in (
        (flush, []),
        (stepped, [((2000, 600), (2000, 1000))]),
    ):
        assert _counts(tmp_path, shapes)[:2] == (0, len(expected))
        cell, layout = _loaded(shapes)
        assert _portions(_curated_pp5(cell, layout)[1]) == expected
        assert _portions(_foundry_pp5(cell, layout)[1]) == expected


@pytest.mark.parametrize(
    ("mask", "expected"),
    [
        ((0, 0, 1000, 1000), [((1000, 1000), (2000, 1000))]),
        (
            (0, 300, 1000, 700),
            [((1000, 700), (1000, 1000)), ((1000, 1000), (2000, 1000))],
        ),
    ],
)
def test_far_rule_cuts_both_the_well_band_and_the_butted_mask(mask, expected):
    cell, layout = _loaded(
        [
            (COMP, kdb.Box(0, 0, 2000, 1000)),
            (PPLUS, kdb.Box(1000, -10, 2160, 1010)),
            (NPLUS, kdb.Box(*mask)),
            (NWELL, kdb.Box(-2000, -1000, 3000, 100)),
        ]
    )
    assert _portions(_curated_pp5(cell, layout)[1]) == expected
    assert _portions(_foundry_pp5(cell, layout)[1]) == expected


def _canon(edge):
    """An orientation-free key for an edge: its sorted endpoints."""
    return tuple(sorted(((edge.x1, edge.y1), (edge.x2, edge.y2))))


def test_portion_fusion_agrees_with_klayout_on_random_edge_sets():
    """The line sweep behind "one marker per edge portion" is hand-rolled
    integer geometry, so it is checked against KLayout's own
    ``Edges.merged()`` on random edge sets: the same fused portions, and on
    each the second edge of its longest contributing pair.  A zero-length
    first edge, which ``Edges.enclosed_check`` reports at some corners,
    follows ``Edges.merged()`` too: one on a portion's line joins it, any other
    stands alone."""
    rng = random.Random(7969)
    for _ in range(400):
        pairs = kdb.EdgePairs()
        for tag in range(rng.randrange(1, 12)):
            at, lo = rng.choice((0, 97, 203)), rng.randrange(-300, 300)
            hi = lo + rng.randrange(0, 400)
            first, second = rng.choice(
                (
                    (kdb.Edge(lo, at, hi, at), kdb.Edge(lo, 900 + tag, hi, 900 + tag)),
                    (kdb.Edge(at, lo, at, hi), kdb.Edge(900 + tag, lo, 900 + tag, hi)),
                    (
                        kdb.Edge(lo, lo + at, hi, hi + at),
                        kdb.Edge(lo, lo + 900 + tag, hi, hi + 900 + tag),
                    ),
                )
            )
            pairs.insert(kdb.EdgePair(first, second))
        contributing = [
            (
                kdb.Edge(p.first.x1, p.first.y1, p.first.x2, p.first.y2),
                kdb.Edge(p.second.x1, p.second.y1, p.second.x2, p.second.y2),
            )
            for p in pairs.each()
        ]
        fused = list(_one_per_portion([pairs]).each())
        expected = sorted(
            _canon(e) for e in kdb.Edges([f for f, _ in contributing]).merged().each()
        )
        assert sorted(_canon(pair.first) for pair in fused) == expected
        for pair in fused:
            inside = [
                (f, s)
                for f, s in contributing
                if kdb.Edges([f, pair.first]).merged().count() == 1
            ]
            longest = max(f.length() for f, _ in inside)
            if sum(f.length() == longest for f, _ in inside) == 1:
                tag = next(s for f, s in inside if f.length() == longest)
                assert _canon(pair.second) == _canon(tag)


def test_zero_length_first_edges_follow_klayout_merging():
    """``Edges.enclosed_check`` reports a zero-length first edge at some
    corners.  One on a portion's line joins that portion; one elsewhere, even
    repeated, is a single portion of its own -- ``Edges.merged()``'s reading."""
    pairs = kdb.EdgePairs()
    tag = kdb.Edge(0, 80, 1000, 80)
    firsts = (
        kdb.Edge(0, 0, 1000, 0),
        kdb.Edge(400, 0, 400, 0),
        kdb.Edge(700, 700, 700, 700),
        kdb.Edge(700, 700, 700, 700),
    )
    for first in firsts:
        pairs.insert(kdb.EdgePair(first, tag))
    fused = _one_per_portion([pairs])
    assert sorted(_canon(pair.first) for pair in fused.each()) == [
        ((0, 0), (1000, 0)),
        ((700, 700), (700, 700)),
    ]


def _exact(edge):
    """An edge with its direction kept, unlike :func:`_canon`."""
    return (edge.x1, edge.y1, edge.x2, edge.y2)


@pytest.mark.parametrize("endpoints", [(0, 0, 1000, 0), (1000, 1000, 0, 0)])
def test_corner_markers_at_both_endpoints_preserve_the_original_pair(endpoints):
    first = kdb.Edge(*endpoints)
    facing = kdb.Edge(first.p1 + kdb.Vector(0, 80), first.p2 + kdb.Vector(0, 80))
    pairs = kdb.EdgePairs()
    pairs.insert(kdb.EdgePair(first, facing))
    for point in (first.p1, first.p2):
        pairs.insert(kdb.EdgePair(kdb.Edge(point, point), kdb.Edge(point, point)))

    (fused,) = _one_per_portion([pairs]).each()
    assert _exact(fused.first) == _exact(first)
    assert _exact(fused.second) == _exact(facing)


def test_fused_portion_is_oriented_as_klayout_orients_its_own_pair():
    """KLayout reports an enclosure pair with its two edges running the same
    way, and every ``enclosed`` marker in the engine is rendered from a pair
    of that shape.  A portion is therefore reported exactly as the expression
    that flags it reports its own pair, on every side of the tap alike; a
    portion fused from several pairs takes the orientation of the pair whose
    second edge it keeps, whichever way round that pair runs."""
    cell, layout = _loaded(_pcomp_tap((80, 80, 80, 80), [(NWELL, _WELL_AROUND)]))
    pp5b, _, pp5dii = _foundry_pp5(cell, layout)
    own = {
        (_exact(pair.first), _exact(pair.second))
        for edge_pairs in (pp5b, pp5dii)
        for pair in edge_pairs.each()
    }
    strict, _far = _curated_pp5(cell, layout)
    fused = [(_exact(pair.first), _exact(pair.second)) for pair in strict.each()]
    assert len(fused) == 4, fused
    stray = [pair for pair in fused if pair not in own]
    assert not stray, stray

    for span in (
        (((0, 1000, 1500, 1000), 1080), ((900, 1000, 2000, 1000), 1180)),
        (((1500, 1000, 0, 1000), 1080), ((2000, 1000, 900, 1000), 1180)),
        (((2000, 1000, 400, 1000), 1180), ((0, 1000, 1500, 1000), 1080)),
    ):
        raw = kdb.EdgePairs()
        for (x1, y1, x2, y2), facing_y in span:
            raw.insert(
                kdb.EdgePair(
                    kdb.Edge(x1, y1, x2, y2), kdb.Edge(x1, facing_y, x2, facing_y)
                )
            )
        (pair,) = list(_one_per_portion([raw]).each())
        (x1, y1, x2, y2), facing_y = max(
            span, key=lambda run: abs(run[0][2] - run[0][0])
        )
        assert _exact(pair.first) == (
            (0, 1000, 2000, 1000) if x2 > x1 else (2000, 1000, 0, 1000)
        )
        assert _exact(pair.second) == (x1, facing_y, x2, facing_y)


def _parallel_lines(count):
    """The fixture of issue #7991: ``count`` rows, each a segment pair on its
    own horizontal line and a corner-point pair beyond the segment's end."""
    pairs = kdb.EdgePairs()
    for i in range(count):
        y = i * 10
        pairs.insert(
            kdb.EdgePair(kdb.Edge(0, y, 500, y), kdb.Edge(0, y + 80, 500, y + 80))
        )
        pairs.insert(
            kdb.EdgePair(kdb.Edge(600, y, 600, y), kdb.Edge(600, y + 80, 600, y + 80))
        )
    return pairs


def test_corner_lookup_probes_one_line_group_per_direction(monkeypatch):
    """A corner is answered from its own line's group, one span probe per
    represented direction, where the all-groups scan of issue #7991 visited
    every group for every corner.  The parallel-line fixture has one
    direction, so its 4,000 corners cost 4,000 probes, not 16 million visits."""
    probes = []
    within = implant_extension._within

    def counting(covers, along):
        probes.append(along)
        return within(covers, along)

    monkeypatch.setattr(implant_extension, "_within", counting)
    assert _one_per_portion([_parallel_lines(4000)]).count() == 8000
    assert len(probes) == 4000


@pytest.mark.parametrize(
    ("segments", "point", "absorbed"),
    [
        pytest.param(((0, 0, 100, 0), (200, 0, 300, 0)), (50, 0), True, id="inside"),
        pytest.param(((0, 0, 100, 0), (200, 0, 300, 0)), (0, 0), True, id="start"),
        pytest.param(((0, 0, 100, 0), (200, 0, 300, 0)), (100, 0), True, id="end"),
        pytest.param(((0, 0, 100, 0), (200, 0, 300, 0)), (150, 0), False, id="gap"),
        pytest.param(((0, 0, 100, 0), (200, 0, 300, 0)), (300, 0), True, id="last-end"),
        pytest.param(((0, 0, 100, 0), (200, 0, 300, 0)), (350, 0), False, id="beyond"),
        pytest.param(((0, 0, 100, 0), (200, 0, 300, 0)), (50, 1), False, id="off-line"),
        pytest.param(((100, 100, 0, 0),), (50, 50), True, id="rising-mid"),
        pytest.param(((100, 100, 0, 0),), (150, 150), False, id="rising-beyond"),
        pytest.param(((0, 100, 100, 0),), (50, 50), True, id="falling-mid"),
        pytest.param(((0, 100, 100, 0),), (100, 0), True, id="falling-end"),
        pytest.param(((0, 100, 100, 0),), (150, -50), False, id="falling-beyond"),
        pytest.param(((0, 100, 100, 0),), (50, 51), False, id="falling-off"),
    ],
)
def test_corner_joins_a_line_inside_or_at_the_end_of_any_of_its_spans(
    segments, point, absorbed
):
    """A corner joins a line's portion when it lies inside or at an end of
    any of the line's spans, and stands alone in a gap between them, beyond
    the last one or off the line -- on a diagonal alike, where it is
    projected along the canonical direction whichever way the line slopes."""
    pairs = kdb.EdgePairs()
    for x1, y1, x2, y2 in segments:
        pairs.insert(
            kdb.EdgePair(kdb.Edge(x1, y1, x2, y2), kdb.Edge(x1, y1 + 80, x2, y2 + 80))
        )
    pairs.insert(kdb.EdgePair(kdb.Edge(*point, *point), kdb.Edge(*point, *point)))
    lone = [
        pair for pair in _one_per_portion([pairs]).each() if not pair.first.length()
    ]
    assert [_exact(pair.first) for pair in lone] == (
        [] if absorbed else [(*point, *point)]
    )


def test_repeated_lone_corners_are_one_marker_with_the_first_facing_edge():
    """Corners repeated at one point no line holds are a single marker, and
    it keeps the facing edge of the first of them."""
    corner = kdb.Edge(150, 0, 150, 0)
    pairs = kdb.EdgePairs()
    pairs.insert(kdb.EdgePair(kdb.Edge(0, 0, 100, 0), kdb.Edge(0, 80, 100, 80)))
    for facing in (kdb.Edge(150, 90, 150, 90), kdb.Edge(150, 80, 150, 80)):
        pairs.insert(kdb.EdgePair(corner, facing))
    fused = [
        pair for pair in _one_per_portion([pairs]).each() if not pair.first.length()
    ]
    assert [(_exact(pair.first), _exact(pair.second)) for pair in fused] == [
        ((150, 0, 150, 0), (150, 90, 150, 90))
    ]


_HORIZONTAL = kdb.Edge(0, 50, 100, 50)
_DIAGONAL = kdb.Edge(0, 0, 100, 100)


@pytest.mark.parametrize(
    ("groups", "holder"),
    [
        pytest.param(
            ((_HORIZONTAL, 0, 100), (_DIAGONAL, 0, 200)),
            _HORIZONTAL,
            id="horizontal-first",
        ),
        pytest.param(
            ((_DIAGONAL, 0, 200), (_HORIZONTAL, 0, 100)), _DIAGONAL, id="diagonal-first"
        ),
        pytest.param(
            ((_HORIZONTAL, 0, 20), (_DIAGONAL, 0, 200)),
            _DIAGONAL,
            id="first-listed-misses",
        ),
        pytest.param(
            ((_DIAGONAL, 0, 20), (_HORIZONTAL, 0, 100)),
            _HORIZONTAL,
            id="first-listed-misses-diagonal",
        ),
    ],
)
def test_corner_on_lines_of_two_directions_joins_the_first_group_that_holds_it(
    groups, holder
):
    """A corner on lines of two directions has a candidate group per
    direction; it joins the one ``by_line`` lists first, as the all-groups
    scan chose, and a first-listed group whose spans miss it yields to the
    next.  The group's spans are the fusion's own list, so the corner lands
    in the portion that gets fused."""
    by_line = {
        implant_extension._line(first): [(lo, hi, first, first)]
        for first, lo, hi in groups
    }
    held = implant_extension._holder(
        implant_extension._line_index(by_line), kdb.Edge(50, 50, 50, 50)
    )
    assert held is not None
    assert held.spans is by_line[implant_extension._line(holder)]


def test_corner_where_two_portions_cross_is_absorbed():
    """End to end, a corner on a horizontal and a diagonal portion at once is
    absorbed rather than reported, and both portions come out as drawn."""
    pairs = kdb.EdgePairs()
    for first in (_HORIZONTAL, _DIAGONAL):
        pairs.insert(kdb.EdgePair(first, first.moved(0, 80)))
    pairs.insert(kdb.EdgePair(kdb.Edge(50, 50, 50, 50), kdb.Edge(50, 50, 50, 50)))
    fused = sorted(
        (_exact(pair.first), _exact(pair.second))
        for pair in _one_per_portion([pairs]).each()
    )
    assert fused == sorted(
        (_exact(first), _exact(first.moved(0, 80)))
        for first in (_HORIZONTAL, _DIAGONAL)
    )
