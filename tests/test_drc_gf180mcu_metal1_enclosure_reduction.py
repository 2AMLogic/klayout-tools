"""gf180mcu Metal1 enclosure checks keep their results (issue #9785).

`metal1.enclosing.contact.1` (CO.6, 5 nm) and `metal1.enclosing.via1.1`
(V1.3a, 0 nm) dominate the runtime of the full curated deck on a dense routed
layout, and nearly all of it is `Region.enclosing_check` examining millions of
cuts that sit well inside Metal1. `drc_enclosing_reduction` runs that primitive
only on the operands that can take part in an edge pair. That is a speed-up
only if the reported geometry is exactly the plain primitive's, so the margin
boundaries below are pinned from the pre-change behaviour and the reduction is
differentially tested against `Region.enclosing_check` itself.

The reduction costs the same extra passes whether or not it drops anything, so a
layout drawn at the deck's own minimum enclosure ran several times *slower*
(review of #9797). A sampled probe (`reduction_pays`) therefore picks the plain
primitive unless few cuts sit near a conductor edge; the gate tests below pin
that choice and that either route reports the same edge pairs.

These cases live beside, not inside, `test_drc_gf180mcu_cut_containment.py`
because that module sits just under the 500-line limit of CI's per-file size
ratchet.
"""

from __future__ import annotations

import random

import pytest

from klayout_tools import drc_enclosing_reduction as reduction
from klayout_tools.drc import run_drc
from klayout_tools.drc_enclosing_reduction import (
    enclosing_operands,
    reduction_pays,
    sampled_near_edge_cuts,
    two_layer_edge_pairs,
)
from test_drc_gf180mcu_cut_containment import (
    CONTACT,
    M1,
    M2,
    VIA1,
    _hits,
    _layout,
    kdb,
)

_M1_CONTACT = "metal1.enclosing.contact.1"
_M1_VIA1 = "metal1.enclosing.via1.1"


def _bboxes(report, rule_id):
    return sorted(
        (v["bbox"]["left"], v["bbox"]["bottom"], v["bbox"]["right"], v["bbox"]["top"])
        for v in _hits(report, rule_id)
    )


def _contact_on_m1(m1_box):
    return [(CONTACT, (0, 0, 220, 220)), (M1, m1_box)]


def _via1_on_m1(m1_box):
    return [(VIA1, (0, 0, 260, 260)), (M1, m1_box), (M2, (-900, -900, 1160, 1160))]


# (rule id, shapes, expected marker bboxes): the legal and the illegal side of
# the margin, a partly escaped cut and a fully orphaned one. CO.6 needs a 5 nm
# margin (a 5 nm margin is legal), V1.3a needs none.
_MARGIN_CASES = [
    pytest.param(_M1_CONTACT, _contact_on_m1((-6, -6, 226, 226)), [], id="co-6nm"),
    pytest.param(_M1_CONTACT, _contact_on_m1((-5, -5, 225, 225)), [], id="co-5nm"),
    pytest.param(
        _M1_CONTACT,
        _contact_on_m1((-4, -4, 224, 224)),
        [(-4, -3, 0, 223), (-3, -4, 223, 0), (-3, 220, 223, 224), (220, -3, 224, 223)],
        id="co-4nm-all-sides",
    ),
    pytest.param(
        _M1_CONTACT,
        _contact_on_m1((-3, -50, 270, 270)),
        [(-3, -4, 0, 224)],
        id="co-left-3nm",
    ),
    pytest.param(
        _M1_CONTACT,
        _contact_on_m1((0, 0, 220, 220)),
        [(0, 0, 0, 220), (0, 0, 220, 0), (0, 220, 220, 220), (220, 0, 220, 220)],
        id="co-flush",
    ),
    pytest.param(
        _M1_CONTACT,
        _contact_on_m1((-50, -50, 110, 270)),
        [(110, 0, 220, 220)],
        id="co-half-escaped",
    ),
    pytest.param(
        _M1_CONTACT,
        _contact_on_m1((5000, 0, 6000, 1000)),
        [(0, 0, 220, 220)],
        id="co-orphan",
    ),
    pytest.param(_M1_VIA1, _via1_on_m1((0, 0, 260, 260)), [], id="v1-flush"),
    pytest.param(_M1_VIA1, _via1_on_m1((-3, -3, 263, 263)), [], id="v1-3nm"),
    pytest.param(
        _M1_VIA1,
        _via1_on_m1((0, -50, 130, 310)),
        [(130, 0, 260, 260)],
        id="v1-half-escaped",
    ),
    pytest.param(
        _M1_VIA1,
        _via1_on_m1((5000, 0, 6000, 1000)),
        [(0, 0, 260, 260)],
        id="v1-orphan",
    ),
]


@pytest.mark.parametrize("rule_id,shapes,expected", _MARGIN_CASES)
def test_metal1_enclosure_margin_geometry_is_pinned(
    tmp_path, rule_id, shapes, expected
):
    report = run_drc(_layout(tmp_path, "m.gds", shapes), "gf180mcu", rules=[rule_id])
    assert _bboxes(report, rule_id) == expected
    assert rule_id in report["coverage"]["rules_checked"]


def _random_region(rng, count, span, low, high, diagonal):
    region = kdb.Region()
    for _ in range(count):
        x, y = rng.randrange(span), rng.randrange(span)
        w, h = rng.randrange(low, high), rng.randrange(low, high)
        if diagonal and rng.random() < 0.4:
            skew = rng.randrange(1, 15)
            region.insert(
                kdb.Polygon(
                    [
                        kdb.Point(x, y),
                        kdb.Point(x + w, y),
                        kdb.Point(x + w + skew, y + h),
                        kdb.Point(x, y + h),
                    ]
                )
            )
        else:
            region.insert(kdb.Box(x, y, x + w, y + h))
    return region


def _random_enclosure_case(rng, diagonal):
    """A conductor (slivers and holes included) and cuts, many near its edges."""
    conductor = _random_region(rng, rng.randrange(1, 12), 400, 2, 220, diagonal)
    if rng.random() < 0.4:
        conductor -= _random_region(rng, rng.randrange(1, 4), 400, 5, 60, False)
    cuts = kdb.Region()
    for _ in range(rng.randrange(1, 25)):
        size = rng.choice([4, 6, 10, 22, 26])
        x, y = rng.randrange(-10, 420), rng.randrange(-10, 420)
        cuts.insert(kdb.Box(x, y, x + size, y + size))
    return conductor.merged(), cuts.merged()


def _pair_keys(edge_pairs):
    return sorted(str(pair.normalized()) for pair in edge_pairs.each())


def _force_reduction(monkeypatch):
    """Take the reduced route whatever the probe says: these random cases are
    far too small to sample, and would otherwise only compare plain to plain."""
    monkeypatch.setattr(reduction, "reduction_pays", lambda *args: True)


@pytest.mark.parametrize("seed", range(6))
def test_enclosing_reduction_matches_the_plain_primitive(seed, monkeypatch):
    """Over random conductors/cuts -- Manhattan and diagonal edges, slivers,
    holes, cuts straddling and clear of edges -- the reduced check reports the
    very edge pairs `Region.enclosing_check` does, at the deck's own thresholds
    (0 for V1.3a, 5 for CO.6) and beyond."""
    _force_reduction(monkeypatch)
    rng = random.Random(seed)
    exercised = 0
    for trial in range(60):
        conductor, cuts = _random_enclosure_case(rng, diagonal=trial % 3 == 0)
        for threshold in (0, 1, 3, 5, 9, 30):
            plain = _pair_keys(conductor.enclosing_check(cuts, threshold))
            assert (
                _pair_keys(
                    two_layer_edge_pairs("enclosing", conductor, cuts, threshold)
                )
                == plain
            )
            exercised += bool(plain)
    assert exercised > 30, "the differential never saw a violation"


@pytest.mark.parametrize("check", ["enclosed", "separation", "overlap"])
def test_other_two_layer_kinds_still_run_on_the_full_operands(check):
    """Only `enclosing` is reduced: the dispatcher hands every other kind to its
    plain primitive. `enclosed` measures the same facing edges from the other
    side, so reducing it by the `enclosing` operand rule would drop real pairs."""
    rng = random.Random(7)
    exercised = 0
    for trial in range(60):
        conductor, cuts = _random_enclosure_case(rng, diagonal=trial % 3 == 0)
        for threshold in (3, 9, 30):
            plain = _pair_keys(getattr(conductor, f"{check}_check")(cuts, threshold))
            got = two_layer_edge_pairs(check, conductor, cuts, threshold)
            assert _pair_keys(got) == plain
            exercised += bool(plain)
    assert exercised > 30, "the differential never saw a violation"


def test_enclosing_reduction_drops_operands_that_cannot_pair():
    """Only cuts within reach of a conductor edge, and only the conductor
    polygons near those cuts, survive -- the point of the reduction."""
    big = kdb.Box(0, 0, 100_000, 100_000)
    far_island = kdb.Box(500_000, 500_000, 501_000, 501_000)
    conductor = kdb.Region([big, far_island]).merged()
    deep = kdb.Box(50_000, 50_000, 50_220, 50_220)  # 50 um from any edge
    shy = kdb.Box(3, 50_000, 223, 50_220)  # 3 nm from the left edge
    clear = kdb.Box(-9_000, 50_000, -8_780, 50_220)  # 9 um outside
    cuts = kdb.Region([deep, shy, clear]).merged()

    near_conductor, near_cuts = enclosing_operands(conductor, cuts, 5)

    assert [p.bbox() for p in near_cuts.each()] == [shy]
    assert [p.bbox() for p in near_conductor.each()] == [big]


def _enclosure_report(path, monkeypatch, *, reduced):
    if reduced:
        _force_reduction(monkeypatch)
    else:
        monkeypatch.setattr(
            "klayout_tools.drc.two_layer_edge_pairs",
            lambda check, region, other, d: getattr(region, f"{check}_check")(other, d),
        )
    return run_drc(path, "gf180mcu", rules=[_M1_CONTACT, _M1_VIA1])


@pytest.mark.parametrize("seed", range(3))
def test_metal1_enclosure_report_is_unchanged_by_the_reduction(
    tmp_path, monkeypatch, seed
):
    """The whole report -- violation order, polygons and counts -- is the plain
    primitive's on a routed-looking layout with a mix of legal, short, partly
    escaped and orphaned cuts."""
    rng = random.Random(100 + seed)
    shapes = [(M2, (-900, -900, 12_000, 12_000))]
    for _ in range(40):
        x, y = rng.randrange(0, 10_000, 10), rng.randrange(0, 10_000, 10)
        w, h = rng.randrange(300, 1_500, 10), rng.randrange(300, 1_500, 10)
        shapes.append((M1, (x, y, x + w, y + h)))
    for _ in range(120):
        x, y = rng.randrange(0, 11_000, 10), rng.randrange(0, 11_000, 10)
        shapes.append((CONTACT, (x, y, x + 220, y + 220)))
        shapes.append((VIA1, (x + 300, y, x + 560, y + 260)))
    path = _layout(tmp_path, "routed.gds", shapes)

    plain = _enclosure_report(path, monkeypatch, reduced=False)
    monkeypatch.undo()
    reduced = _enclosure_report(path, monkeypatch, reduced=True)

    assert plain["violation_count"] > 0
    assert reduced["violations"] == plain["violations"]
    assert reduced["rule_counts"] == plain["rule_counts"]


# -- the gate: the reduction only runs where it can pay (review of #9797) -----


def _strap_layout(near_straps, short_straps=(), straps=200, per=100, *, stubs=False):
    """`straps` Metal1 straps, each holding `per` 220-nm cuts, 20k cuts in all.

    The probe's bands each touch about one cut per strap, so it is the strap
    count that sets the sample size.

    A strap in `near_straps` is drawn at CO.6's own 5 nm minimum enclosure, so
    every one of its cuts sits within reach of an edge; one in `short_straps`
    at 4 nm, which CO.6 reports; the rest at a comfortable 60 nm.
    Optional stubs add eight conductor edges in the gap after each cut.
    """
    conductor, cuts = kdb.Region(), kdb.Region()
    for strap in range(straps):
        enc = 4 if strap in short_straps else 5 if strap in near_straps else 60
        y0 = strap * 1000
        conductor.insert(kdb.Box(0, y0, per * 440, y0 + 220 + 2 * enc))
        for i in range(per):
            x = enc + i * 440
            cuts.insert(kdb.Box(x, y0 + enc, x + 220, y0 + enc + 220))
            if stubs:
                conductor.insert(kdb.Box(x + 260, y0 - 40, x + 300, y0 + 260 + 2 * enc))
    return conductor.merged(), cuts.merged()


def _spy_on_the_reduction(monkeypatch):
    calls = []
    real = reduction.enclosing_operands

    def spy(region, other_region, d):
        calls.append(d)
        return real(region, other_region, d)

    monkeypatch.setattr(reduction, "enclosing_operands", spy)
    return calls


def test_a_minimum_enclosure_layout_takes_the_plain_route(monkeypatch):
    """Drawn at the deck's own minimum enclosure every cut is near an edge, so
    the reduction would keep them all and only add its passes (4.6x slower on
    200,000 cuts). The probe sees that and the plain primitive runs."""
    conductor, cuts = _strap_layout(near_straps=set(range(200)), short_straps={7})
    near, sampled = sampled_near_edge_cuts(conductor, cuts, 5)
    assert sampled >= reduction._PROBE_MIN_SAMPLE, "too few cuts to be judged"
    assert near == sampled
    assert not reduction_pays(conductor, cuts, 5)

    calls = _spy_on_the_reduction(monkeypatch)
    plain = _pair_keys(conductor.enclosing_check(cuts, 5))
    assert plain, "the 4 nm strap must be reported, or this compares nothing"
    assert _pair_keys(two_layer_edge_pairs("enclosing", conductor, cuts, 5)) == plain
    assert calls == []


def test_a_layout_with_few_cuts_near_an_edge_takes_the_reduced_route(monkeypatch):
    """The reported case: nearly every cut well inside its conductor. Six
    short straps in two hundred are still reduced, and still reported."""
    conductor, cuts = _strap_layout(
        near_straps=set(), short_straps={10, 50, 90, 110, 150, 190}
    )
    near, sampled = sampled_near_edge_cuts(conductor, cuts, 5)
    assert sampled >= reduction._PROBE_MIN_SAMPLE
    assert 0 < near <= reduction._MAX_NEAR_FRACTION * sampled
    assert reduction_pays(conductor, cuts, 5)

    calls = _spy_on_the_reduction(monkeypatch)
    plain = _pair_keys(conductor.enclosing_check(cuts, 5))
    assert plain, "the short straps must be reported, or this compares nothing"
    assert _pair_keys(two_layer_edge_pairs("enclosing", conductor, cuts, 5)) == plain
    assert calls == [5]


def test_edge_heavy_straps_skip_the_probe_and_use_the_plain_route(monkeypatch):
    conductor, cuts = _strap_layout(near_straps=(), short_straps={7}, stubs=True)
    near, sampled = sampled_near_edge_cuts(conductor, cuts, 5)
    assert sampled >= reduction._PROBE_MIN_SAMPLE
    assert 0 < near <= reduction._MAX_NEAR_FRACTION * sampled

    def unexpected_probe(*args):
        pytest.fail("the conductor edge count already rules out reduction")

    monkeypatch.setattr(reduction, "sampled_near_edge_cuts", unexpected_probe)
    calls = _spy_on_the_reduction(monkeypatch)
    plain = _pair_keys(conductor.enclosing_check(cuts, 5))
    assert plain
    assert _pair_keys(two_layer_edge_pairs("enclosing", conductor, cuts, 5)) == plain
    assert calls == []


def test_the_probe_estimates_the_share_the_reduction_would_keep(monkeypatch):
    """One strap in five at minimum enclosure: the sample's near-edge share is
    the share of cuts `enclosing_operands` keeps, and 20 % is past the gate."""
    conductor, cuts = _strap_layout(near_straps=set(range(0, 200, 5)))
    kept = enclosing_operands(conductor, cuts, 5)[1].count() / cuts.count()
    near, sampled = sampled_near_edge_cuts(conductor, cuts, 5)
    assert kept == pytest.approx(0.2)
    # Every strap repeats at one pitch, so the bands see only 32 distinct
    # x-offsets and the estimate is coarse (here 24 % for a true 20 %); a real
    # layout is not that regular. What matters is which side of the gate it
    # lands on, and that is far from 10 %.
    assert near / sampled == pytest.approx(kept, abs=0.06)
    assert not reduction_pays(conductor, cuts, 5)


def test_the_probe_is_deterministic():
    conductor, cuts = _strap_layout(near_straps=set(range(0, 200, 5)))
    first = sampled_near_edge_cuts(conductor, cuts, 5)
    assert sampled_near_edge_cuts(conductor, cuts, 5) == first


def test_the_probe_copes_with_a_single_column_of_cuts():
    """A bounding box one cut wide has no room to spread bands across."""
    conductor = kdb.Region(kdb.Box(-100, -100, 320, 3000 * 440))
    cuts = kdb.Region(
        [kdb.Box(0, i * 440, 220, i * 440 + 220) for i in range(3000)]
    ).merged()
    assert sampled_near_edge_cuts(conductor.merged(), cuts, 5) == (0, 3000)
    assert reduction_pays(conductor.merged(), cuts, 5)


def test_a_layout_too_small_to_sample_takes_the_plain_route(monkeypatch):
    """Below the sample floor the answer is the pre-reduction behaviour, which
    is cheap at that size -- and the probe never runs."""
    conductor, cuts = _random_enclosure_case(random.Random(3), diagonal=False)
    assert not reduction_pays(conductor, cuts, 5)
    calls = _spy_on_the_reduction(monkeypatch)
    plain = _pair_keys(conductor.enclosing_check(cuts, 5))
    assert _pair_keys(two_layer_edge_pairs("enclosing", conductor, cuts, 5)) == plain
    assert calls == []


@pytest.mark.parametrize("which", ["both", "no-cuts", "no-conductor"])
def test_empty_operands_take_the_plain_route(which):
    some = kdb.Region(kdb.Box(0, 0, 10, 10))
    region = kdb.Region() if which in ("both", "no-conductor") else some
    cuts = kdb.Region() if which in ("both", "no-cuts") else some
    assert not reduction_pays(region, cuts, 5)
    assert _pair_keys(two_layer_edge_pairs("enclosing", region, cuts, 5)) == _pair_keys(
        region.enclosing_check(cuts, 5)
    )
