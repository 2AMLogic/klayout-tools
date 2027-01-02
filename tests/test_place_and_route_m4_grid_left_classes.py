"""What ``m4_grid_repair.left_by_class`` says of the targets the ASAP7 M4
grid repair leaves (issue #12571).

The geometry is the issue's: a 24 nm M4 landing over x 3215-3299 carrying a
V3 (x 3267-3285) under a V4 (x 3264-3288), all three spanning the same 24 nm
in y, with no M4 wire -- what a V3/V4 stack joining a vertical M3 wire to a
vertical M5 wire leaves on M4. Its centre is put on an M4 track (12 + 48k
nm) and 12, 24 and 36 nm past one, beside a V3-only landing, a V4-only one
and a cut-free one with a neighbour in its spacing ring.

Two tiers, as in ``test_place_and_route_m4_grid.py``: unit checks on the
report and the drawn M4, and a differential oracle gated on the ``klayout``
binary -- the packaged deck's own counts for each stack, and what it says
of the band the pass refuses to draw.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.place_and_route_m4_grid import _LEFT_CLASSES
from klayout_tools.place_and_route_v3_landing import v3_landing_report
from test_place_and_route_m4_grid import (
    M4,
    V3,
    _Builder,
    _deck_counts,
    _needs_klayout,
    _nm,
)
from test_place_and_route_m4_grid_equivalence import (
    LEF_TO_GDS_WITH_V4,
    PIN,
    V4,
    _mixed_fixture,
)
from test_place_and_route_m4_grid_equivalence import (
    repair_m4_grid as _repair,
)

#: The landing's x extents (nm): the M4, and the two cuts on it.
_M4_X = (3215, 3299)
_V3_X = (3267, 3285)
_V4_X = (3264, 3288)

#: Stack centres (nm) and how far each is past the M4 track below it (tracks
#: at 12 + 48k nm): the rules the packaged deck flags on the landing.
_OFF_TRACK = {
    144: {"M4.AUX.1": 4, "M4.AUX.2": 4},  # 36 nm past: edges at 12 mod 24
    180: {"M4.AUX.1": 0, "M4.AUX.2": 4},  # 24 nm past: edges on the 24 nm grid
    216: {"M4.AUX.1": 4, "M4.AUX.2": 4},  # 12 nm past: edges at 12 mod 24
}
_ON_TRACK = 108


#: The JSON contract: these keys, in this order, on every report.
_CLASSES = ("v3_v4_stack", "v3_only", "neighbour_spacing", "other")


def _left(**counts: int) -> dict[str, int]:
    """A whole ``left_by_class``: every class, 0 unless named."""
    assert set(counts) <= set(_CLASSES)
    return dict.fromkeys(_CLASSES, 0) | counts


def test_class_names_and_order_are_the_documented_ones():
    assert _LEFT_CLASSES == _CLASSES


def _landing(
    b: _Builder, y: int, *, x: int = 0, v3: bool = True, v4: bool = True
) -> kdb.Box:
    """Draw one landing centred at ``y`` (shifted ``x`` nm) and return its
    M4 box."""
    b.box(M4, x + _M4_X[0], y - 12, x + _M4_X[1], y + 12)
    if v3:
        b.box(V3, x + _V3_X[0], y - 12, x + _V3_X[1], y + 12)
    if v4:
        b.box(V4, x + _V4_X[0], y - 12, x + _V4_X[1], y + 12)
    return kdb.Box(_nm(x + _M4_X[0]), _nm(y - 12), _nm(x + _M4_X[1]), _nm(y + 12))


def _run(b: _Builder) -> dict:
    return _repair(
        kdb,
        layout=b.layout,
        top_cell=b.top,
        variant="asap7A",
        lef_to_gds=LEF_TO_GDS_WITH_V4,
    )


def _one_left(**counts: int) -> dict:
    return {
        "status": "violations",
        "reason": None,
        "patches": 0,
        "targets": 1,
        "repaired": 0,
        "left": 1,
        "left_by_class": _left(**counts),
        "v3_landing_check": v3_landing_report("clean"),
    }


@pytest.mark.parametrize("y", sorted(_OFF_TRACK))
def test_off_track_stack_is_left_as_a_v3_v4_stack(y):
    """12, 24 and 36 nm past a track alike: the landing is a target, every
    band would move an M4 edge off the V3's, and it is counted once."""
    b = _Builder()
    landing = _landing(b, y)
    assert _run(b) == _one_left(v3_v4_stack=1)
    assert b.merged(M4) == [landing]


def test_on_track_stack_is_no_target():
    b = _Builder()
    landing = _landing(b, _ON_TRACK)
    report = _run(b)
    assert (report["status"], report["targets"], report["left"]) == ("clean", 0, 0)
    assert report["left_by_class"] == _left()
    assert b.merged(M4) == [landing]


def test_v3_only_landing_is_told_from_the_stack():
    b = _Builder()
    landing = _landing(b, 144, v4=False)
    assert _run(b) == _one_left(v3_only=1)
    assert b.merged(M4) == [landing]


def test_v4_beside_the_v3_is_not_a_stack():
    """A wire with a V3 at one end and a V4 at the other carries both cuts,
    but not one over the other."""
    b = _Builder()
    b.box(M4, 0, 132, 600, 156)
    b.box(V3, 100, 132, 118, 156)
    b.box(V4, 400, 132, 424, 156)
    assert _run(b) == _one_left(v3_only=1)


def test_v4_only_landing_is_repaired_and_leaves_nothing():
    """The V4 does not hold the M4: without the V3 the same landing is
    grown onto the grid."""
    b = _Builder()
    _landing(b, 144, v3=False)
    report = _run(b)
    assert (report["status"], report["repaired"], report["left"]) == ("repaired", 1, 0)
    assert report["left_by_class"] == _left()
    assert b.merged(M4) == [
        kdb.Box(_nm(_M4_X[0]), _nm(96), _nm(_M4_X[1]), _nm(168)),
    ]


def test_spacing_blocked_target_is_told_from_the_stack():
    """The cut-free control: a conductor 20 nm from the landing's end is in
    every band's ring."""
    b = _Builder()
    landing = _landing(b, 144, v3=False, v4=False)
    b.box(M4, 3319, 144, 3600, 168)
    assert _run(b) == _one_left(neighbour_spacing=1)
    assert landing in b.merged(M4)


def test_stack_a_neighbour_also_blocks_is_still_counted_as_the_stack():
    """The neighbour refuses every band before the V3 is asked, and the
    stack is still what the target is counted as: the class is the
    target's own, not the first check that happened to refuse."""
    b = _Builder()
    _landing(b, 144)
    b.box(M4, 3319, 144, 3600, 168)
    assert _run(b) == _one_left(v3_v4_stack=1)


def test_target_whose_bands_fail_for_different_reasons_counts_once():
    """The first band's ring (from y 48) meets the on-track wire below, the
    second (ring from y 72) clears it and reaches a foreign V4 above, and
    each of the 88 taller ones fails one way or the other: one target, one
    class."""
    b = _Builder()
    b.box(M4, 0, 108, 300, 132)
    b.box(M4, 0, 48, 300, 72)
    b.box(V4, 96, 144, 120, 168)
    assert _run(b) == _one_left(neighbour_spacing=1)
    assert b.merged(M4) == [
        kdb.Box(0, _nm(48), _nm(300), _nm(72)),
        kdb.Box(0, _nm(108), _nm(300), _nm(132)),
    ]


def test_foreign_pin_label_under_every_patch_is_other():
    b = _Builder()
    b.box(M4, 0, 0, 900, 84)
    b.box(M4, 0, 84, 888, 96)
    b.top.shapes(b.layout.layer(*PIN)).insert(kdb.Text("OTHER", _nm(894), _nm(90)))
    assert _run(b) == _one_left(other=1)


def test_mixed_layout_reconciles_the_breakdown_with_the_totals():
    """Every case at once, 10 um apart: the three off-track stacks, the
    on-track one (no target), the V3-only, V4-only (repaired) and
    spacing-blocked controls, a plain off-grid stub (repaired) and a
    column with a foreign label in its notch."""
    b = _Builder()
    for i, y in enumerate(sorted(_OFF_TRACK)):
        _landing(b, y, x=i * 10000)
    _landing(b, _ON_TRACK, x=30000)
    _landing(b, 144, x=40000, v4=False)
    _landing(b, 144, x=50000, v3=False)
    _landing(b, 144, x=60000, v3=False, v4=False)
    b.box(M4, 63319, 144, 63600, 168)
    b.box(M4, 70000, 53988, 70300, 54012)
    b.box(M4, 80000, 0, 80900, 84)
    b.box(M4, 80000, 84, 80888, 96)
    b.top.shapes(b.layout.layer(*PIN)).insert(kdb.Text("OTHER", _nm(80894), _nm(90)))
    report = _run(b)
    assert report == {
        "status": "violations",
        "reason": None,
        "patches": 4,
        "targets": 8,
        "repaired": 2,
        "left": 6,
        "left_by_class": {
            "v3_v4_stack": 3,
            "v3_only": 1,
            "neighbour_spacing": 1,
            "other": 1,
        },
        "v3_landing_check": v3_landing_report("clean"),
    }
    assert tuple(report["left_by_class"]) == _CLASSES
    assert sum(report["left_by_class"].values()) == report["left"]
    assert report["targets"] == report["repaired"] + report["left"]


def test_equivalence_fixture_breakdown_adds_up_to_left():
    """The fixture the whole-layer oracle is pinned on: its three left
    targets are the blocked stub, the V3-carrying one and the labelled
    column."""
    layout, top = _mixed_fixture()
    report = _repair(
        kdb,
        layout=layout,
        top_cell=top,
        variant="asap7A",
        lef_to_gds=LEF_TO_GDS_WITH_V4,
    )
    assert report["left"] == 3
    assert report["left_by_class"] == _left(v3_only=1, neighbour_spacing=1, other=1)


def test_reports_that_left_nothing_say_so_in_every_class():
    """Clean, repaired and both skips carry the whole breakdown, all 0."""
    clean = _Builder()
    clean.box(M4, 0, 54000, 300, 54024)
    no_m4 = _Builder()
    no_m4.box(V3, 0, 0, 18, 24)
    repaired = _Builder()
    repaired.box(M4, 0, 53988, 300, 54012)
    off_asap7 = _Builder()
    _landing(off_asap7, 144)
    unmapped = _Builder()
    _landing(unmapped, 144)
    reports = {
        "clean": _run(clean),
        "no M4 drawn": _run(no_m4),
        "repaired": _run(repaired),
        "not ASAP7": off_asap7.run(variant="sky130A"),
        "M4 unmapped": _repair(
            kdb,
            layout=unmapped.layout,
            top_cell=unmapped.top,
            variant="asap7A",
            lef_to_gds={"V3": V3, "V4": V4},
        ),
    }
    assert [report["status"] for report in reports.values()] == [
        "clean",
        "clean",
        "repaired",
        "skipped",
        "skipped",
    ]
    for name, report in reports.items():
        assert report["left"] == 0, name
        assert report["left_by_class"] == _left(), name


@_needs_klayout
@pytest.mark.parametrize("y", [_ON_TRACK, *sorted(_OFF_TRACK)])
def test_deck_flags_the_stack_the_pass_leaves_and_nothing_changes(y, tmp_path):
    """The packaged deck's counts for each stack are the issue's table --
    none on the track, ``M4.AUX.2`` off it, ``M4.AUX.1`` too where the
    edges are off the 24 nm grid, never ``V3.M4.AUX.2`` -- and identical
    after the pass."""
    b = _Builder()
    _landing(b, y)
    before = tmp_path / "stack.gds"
    b.layout.write(str(before))
    before_counts = _deck_counts(before)
    expected = _OFF_TRACK.get(y, {"M4.AUX.1": 0, "M4.AUX.2": 0})
    for rule in ("M4.AUX.1", "M4.AUX.2"):
        assert before_counts.get(rule, 0) == expected[rule], (rule, before_counts)
    assert before_counts.get("V3.M4.AUX.2", 0) == 0

    _run(b)
    after = tmp_path / "stack-after.gds"
    b.layout.write(str(after))
    assert _deck_counts(after) == before_counts


@_needs_klayout
@pytest.mark.parametrize("y, band", [(144, (96, 168)), (180, (120, 192))])
def test_deck_flags_v3_m4_aux2_on_the_band_the_pass_refuses(y, band, tmp_path):
    """Why the class is the V3's: drawn by hand, the first band the pass
    would try clears the M4 markers and puts ``V3.M4.AUX.2`` in their
    place -- on both V3 edges where the band grows both ways, on one where
    it keeps an edge."""
    b = _Builder()
    _landing(b, y)
    b.box(M4, _M4_X[0], band[0], _M4_X[1], band[1])
    gds = tmp_path / "forced.gds"
    b.layout.write(str(gds))
    counts = _deck_counts(gds)
    assert counts.get("M4.AUX.1", 0) == 0
    assert counts.get("M4.AUX.2", 0) == 0
    assert counts.get("V3.M4.AUX.2", 0) == (2 if y == 144 else 1)
