"""Min-area repair patch depth is even, so the far edge keeps its parity (#9260).

`klt gen-compose` moves a block onto a twice-as-coarse stream dbu only when
every coordinate halves exactly (#6062), and `gen_compose_dbu
.reconcile_block_dbu` refuses the whole block otherwise. The unrouted
single-pin net markers were the first `klt place-and-route` producer found to
emit an odd coordinate (#9197, fixed in #9203); the post-route minimum-area
repair pass's patches are the second: `_candidate_patch` places the patch's
far edge `depth` dbu past the polygon's bounding box, and `depth` is
`ceil(shortfall / span)` -- an arbitrary integer, so an odd depth against an
even bbox edge emitted an odd coordinate that took the block down with it.
The depth is now rounded up to the next even value.

The cases use an even-edged rectangular victim, whose span edges are already
even, so they pin the depth term only: a span edge taken from a polygon's own
odd boundary is not adjusted and is not covered here (#9272).

Split out of `tests/test_place_and_route_min_area.py` so the new coverage
carries no entry in that file's own per-file size ratchet
(`file-size-baseline.json`), the same way #9203's marker coverage was.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools import gen_compose_dbu
from klayout_tools.place_and_route_min_area import (
    _candidate_patch,
    _patch_is_safe,
    repair_min_area,
)
from test_place_and_route_min_area import _MET1, _one_layer_layout

#: A `0.20 x 0.20 um` met1 square: `40_000` dbu^2 against `met1.area.1`'s
#: `83_000` dbu^2 (`0.083 um^2`), so the repair owes `43_000` dbu^2 over a
#: `200` dbu shared edge -- `ceil(43_000 / 200) = 215`, an odd depth well
#: above the layer's `140` dbu `met1.width.1` floor, against even bbox edges
#: on all four sides. The pre-#9260 patch was `215` dbu deep; the even
#: rounding makes it `216`.
_VICTIM = kdb.Box(0, 0, 200, 200)
_SHORTFALL_DBU2 = 43_000
_MIN_WIDTH_DBU = 140

#: The patch each direction must emit: `216` dbu deep (the even rounding of
#: `215`), spanning the victim's full side, so every edge is even. Before
#: #9260 each far edge sat one dbu nearer the victim, i.e. odd.
_PATCHES = {
    (1, 0): kdb.Box(200, 0, 416, 200),
    (-1, 0): kdb.Box(-216, 0, 0, 200),
    (0, 1): kdb.Box(0, 200, 200, 416),
    (0, -1): kdb.Box(0, -216, 200, 0),
}

#: Per growth direction, already-compliant even-edged met1 boxes that put
#: every *earlier* direction's candidate patch within `met1.space.1` (140
#: dbu) of a neighbour while leaving the direction's own patch clear, so the
#: pass has to take that direction. Right is never blocked.
_RIGHT_BLOCKER = kdb.Box(416, 0, 1_000, 200)
_LEFT_BLOCKER = kdb.Box(-1_000, 0, -216, 200)
_TOP_BLOCKER = kdb.Box(0, 416, 200, 1_000)
_CASES = [
    pytest.param((1, 0), (), id="right"),
    pytest.param((-1, 0), (_RIGHT_BLOCKER,), id="left"),
    pytest.param((0, 1), (_RIGHT_BLOCKER, _LEFT_BLOCKER), id="up"),
    pytest.param((0, -1), (_RIGHT_BLOCKER, _LEFT_BLOCKER, _TOP_BLOCKER), id="down"),
]


def _edges(box: kdb.Box) -> tuple[int, int, int, int]:
    return (box.left, box.bottom, box.right, box.top)


@pytest.mark.parametrize("direction", _PATCHES)
def test_candidate_patch_keeps_every_edge_even_in_all_four_directions(
    direction,
):
    """Each of the four branches offsets one bbox edge by `depth`; with the
    depth rounded up to even, every emitted edge keeps its bbox edge's own
    parity instead of flipping it."""
    polygon = kdb.Polygon(_VICTIM)

    patch = _candidate_patch(
        kdb,
        polygon=polygon,
        direction=direction,
        shortfall_dbu2=_SHORTFALL_DBU2,
        min_width_dbu=_MIN_WIDTH_DBU,
    )

    assert patch == _PATCHES[direction]
    assert all(edge % 2 == 0 for edge in _edges(patch))


def test_candidate_patch_rounds_an_odd_width_floor_up_to_even():
    """`depth` is also the layer's width floor whenever that is the larger
    term, so an odd floor is rounded up the same way rather than passed
    through as an odd offset."""
    patch = _candidate_patch(
        kdb,
        polygon=kdb.Polygon(_VICTIM),
        direction=(1, 0),
        shortfall_dbu2=100,
        min_width_dbu=141,
    )

    assert patch == kdb.Box(200, 0, 342, 200)


@pytest.mark.parametrize(("direction", "blockers"), _CASES)
def test_repair_patches_halve_exactly_under_the_composers_2x_dbu_coarsening(
    tmp_path, direction, blockers
):
    """The refusal #9260 reports, on the repair pass's own output for an
    even-edged victim: every coordinate of the patched layout halves exactly
    under the composer's 2x dbu coarsening, whichever direction the patch
    grew in."""
    layout, top = _one_layer_layout([_VICTIM, *blockers])
    index = layout.find_layer(*_MET1)

    report = repair_min_area(
        kdb, layout=layout, top_cell=top, variant="sky130A", routing_layers={_MET1}
    )

    assert (report["status"], report["patches"], report["remaining"]) == (
        "clean",
        1,
        0,
    )
    originals = [_VICTIM, *blockers]
    drawn = [shape.box for shape in top.shapes(index).each()]
    assert [box for box in drawn if box not in originals] == [_PATCHES[direction]]

    out_path = tmp_path / "out.gds"
    layout.write(str(out_path))
    merged = kdb.Layout()
    merged.read(str(out_path))

    assert gen_compose_dbu.reconcile_block_dbu(merged, merged.top_cell(), 0.002) == 2
    halved = sorted(tuple(edge // 2 for edge in _edges(box)) for box in drawn)
    assert (
        sorted(
            _edges(shape.box)
            for shape in merged.top_cell().shapes(merged.find_layer(*_MET1)).each()
        )
        == halved
    )


def test_even_rounded_patch_is_still_gated_by_the_die_area():
    """The rounded patch is one dbu deeper than the raw one, so a die that
    admitted the `215` dbu patch refuses the even `216` dbu one:
    `_patch_is_safe` gates the rounded candidate exactly as it gated the raw
    one, rather than the rounding bypassing it."""
    polygon = kdb.Polygon(_VICTIM)
    patch = _candidate_patch(
        kdb,
        polygon=polygon,
        direction=(1, 0),
        shortfall_dbu2=_SHORTFALL_DBU2,
        min_width_dbu=_MIN_WIDTH_DBU,
    )
    layout, top = _one_layer_layout([_VICTIM])

    def safe(die_box: kdb.Box) -> bool:
        return _patch_is_safe(
            kdb,
            patch=patch,
            polygon=polygon,
            top_cell=top,
            layer_index=layout.find_layer(*_MET1),
            min_area_dbu2=83_000,
            min_space_dbu=140,
            die_box=die_box,
        )

    assert patch == _PATCHES[(1, 0)]
    assert not safe(kdb.Box(0, 0, 415, 200))
    assert safe(kdb.Box(0, 0, 416, 200))
