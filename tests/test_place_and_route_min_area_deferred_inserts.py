"""`min_area_repair` judges every candidate before it draws (issue #10927).

`_repair_one_layer` used to insert each accepted patch into ``top_cell`` and
query the same cell for the next candidate. On a cell whose shapes came from a
stream reader -- what the DEF→GDS merge hands the pass -- the first query
after an insert rebuilds the cell's whole shape index: about 10 ms per
violation at 320,000 shapes, so judging ``v`` violations among ``n`` shapes
cost ``v x n``, minutes to hours on a large block. The pass now keeps the
patches it has accepted in its own grid index and inserts them together, once
every candidate is judged.

The decisions must not change: a repair that traded an area violation for a
short would be worse than the violation. So these tests hold the pass to the
insert-as-you-go loop it replaced, copied here from the same candidate and
safety primitives.
"""

from __future__ import annotations

import itertools
import os
import random

import pytest

from klayout_tools import place_and_route, place_and_route_gds_merge
from klayout_tools.place_and_route_min_area import (
    _GROWTH_DIRECTIONS,
    _candidate_patch,
    _die_box,
    _patch_is_safe,
    _repair_one_layer,
    repair_min_area,
)
from klayout_tools.place_and_route_min_area_limits import plain_layer_limits
from klayout_tools.place_and_route_min_area_patches import AcceptedPatches
from test_place_and_route_min_area import _MET1, _MET5, _build_fixture

kdb = pytest.importorskip("klayout.db")

_LIMITS, _DBU_UM = plain_layer_limits("sky130A")
_AREA, _WIDTH, _SPACE = (
    round(_LIMITS[_MET1]["area"][0]),
    round(_LIMITS[_MET1]["width"]),
    round(_LIMITS[_MET1]["space"]),
)
_counter = itertools.count()


def _reference_layer(
    kdb,
    *,
    top_cell,
    layer_index,
    min_area_dbu2,
    min_width_dbu,
    min_space_dbu,
    die_box,
):
    """``_repair_one_layer`` as it was before #10927: an accepted patch goes
    into the cell at once, so the next candidate is judged against it there."""
    violations = (
        kdb.Region(top_cell.begin_shapes_rec(layer_index))
        .merged()
        .with_area(min_area_dbu2, None, True)
    )
    before = violations.count()
    if not before:
        return 0, 0, []
    patches_drawn = 0
    for polygon in violations.each_merged():
        for direction in _GROWTH_DIRECTIONS:
            candidate = _candidate_patch(
                kdb,
                polygon=polygon,
                direction=direction,
                shortfall_dbu2=min_area_dbu2 - int(polygon.area()),
                min_width_dbu=min_width_dbu,
            )
            if candidate is None:
                continue
            if _patch_is_safe(
                kdb,
                patch=candidate,
                polygon=polygon,
                top_cell=top_cell,
                layer_index=layer_index,
                min_area_dbu2=min_area_dbu2,
                min_space_dbu=min_space_dbu,
                die_box=die_box,
            ):
                top_cell.shapes(layer_index).insert(candidate)
                patches_drawn += 1
                break
    remaining = (
        kdb.Region(top_cell.begin_shapes_rec(layer_index))
        .merged()
        .with_area(min_area_dbu2, None, True)
    )
    return before, patches_drawn, list(remaining.each_merged())


def _layer(boxes: list, directory: str, *, stream: bool):
    """A one-layer top cell holding ``boxes``; read back from a GDS when
    ``stream``, the reader-built cell the merge hands the pass."""
    layout = kdb.Layout()
    layout.dbu = _DBU_UM
    top = layout.create_cell("top")
    index = layout.layer(kdb.LayerInfo(*_MET1))
    for box in boxes:
        top.shapes(index).insert(box)
    if stream:
        path = os.path.join(directory, f"cell{next(_counter)}.gds")
        options = kdb.SaveLayoutOptions()
        options.gds2_write_timestamps = False
        layout.write(path, options)
        layout = kdb.Layout()
        layout.read(path)
        top = layout.top_cell()
        index = layout.find_layer(*_MET1)
    return layout, top, index


def _gds_bytes(layout, directory: str) -> bytes:
    path = os.path.join(directory, f"out{next(_counter)}.gds")
    options = kdb.SaveLayoutOptions()
    options.gds2_write_timestamps = False
    layout.write(path, options)
    with open(path, "rb") as handle:
        return handle.read()


def _shapes(top, index) -> list[str]:
    """The layer's shapes in the order the GDS writer emits them."""
    return [str(shape) for shape in top.shapes(index).each()]


def _seeded_boxes(rng: random.Random) -> list:
    """Sub-minimum-area shapes, crowded and overlapping, among compliant
    metal: many merged polygons, several candidates each, patches that can
    reach a neighbour or an earlier patch."""
    boxes = []
    for _ in range(rng.randint(2, 40)):
        x, y = rng.randrange(0, 3000), rng.randrange(0, 3000)
        width = rng.randint(40, 320)
        boxes.append(kdb.Box(x, y, x + width, y + rng.randint(40, 83_000 // width)))
    for _ in range(rng.randint(0, 6)):
        x, y = rng.randrange(-2500, 3000), rng.randrange(-2500, 3000)
        boxes.append(
            kdb.Box(x, y, x + rng.randint(400, 2400), y + rng.randint(400, 2400))
        )
    return boxes


@pytest.mark.parametrize("stream", [False, True], ids=["python-built", "stream-read"])
@pytest.mark.parametrize("seed", range(60))
def test_pass_decides_what_the_insert_as_you_go_loop_decided(
    tmp_path, stream: bool, seed: int
):
    """Same violations, same patches in the same order, same residual
    geometry, same bytes -- whichever candidate met an earlier patch."""
    boxes = _seeded_boxes(random.Random(seed))
    die_area = (0.0, 0.0, 2.5, 2.5) if seed % 3 == 0 else None
    die_box = None
    layouts = []
    for _ in range(2):
        layout, top, index = _layer(boxes, str(tmp_path), stream=stream)
        if die_area is not None and die_box is None:
            die_box = _die_box(kdb, die_area, layout.dbu)
        layouts.append((layout, top, index))
    arguments = {
        "layer_index": layouts[0][2],
        "min_area_dbu2": _AREA,
        "min_width_dbu": _WIDTH,
        "min_space_dbu": _SPACE,
        "die_box": die_box,
    }

    (layout, top, index) = layouts[0]
    drawn = _repair_one_layer(kdb, top_cell=top, **arguments)
    after = _shapes(top, index)
    gds = _gds_bytes(layout, str(tmp_path))

    (layout, top, index) = layouts[1]
    reference = _reference_layer(kdb, top_cell=top, **arguments)

    assert drawn[:2] == reference[:2]
    assert [str(polygon) for polygon in drawn[2]] == [
        str(polygon) for polygon in reference[2]
    ]
    assert after == _shapes(top, index)
    assert gds == _gds_bytes(layout, str(tmp_path))


def test_a_patch_that_would_meet_an_earlier_patch_is_refused(tmp_path):
    """Two violations 340 dbu apart. Either may grow into the gap -- the other
    is far enough -- but not both: the second patch would sit 60 dbu from the
    first, under met1's 140 dbu spacing. So the second violation grows
    upward, away from the gap. Without the check against the patch already
    accepted, the pass would author a short."""
    left = kdb.Box(0, 0, 290, 230)
    right = kdb.Box(630, 0, 920, 230)
    # Shuts ``right``'s growth to its own right; upward stays open.
    blocker = kdb.Box(1100, -500, 3000, 80)
    twin = [
        _layer([left, right, blocker], str(tmp_path), stream=True) for _ in range(2)
    ]
    arguments = {
        "layer_index": twin[0][2],
        "min_area_dbu2": _AREA,
        "min_width_dbu": _WIDTH,
        "min_space_dbu": _SPACE,
        "die_box": None,
    }

    layout, top, index = twin[0]
    before, patches, remaining = _repair_one_layer(kdb, top_cell=top, **arguments)

    reference = _reference_layer(kdb, top_cell=twin[1][1], **arguments)

    assert (before, patches) == reference[:2] == (2, 2)
    assert (
        [str(polygon) for polygon in remaining] == [str(p) for p in reference[2]] == []
    )
    assert _shapes(top, index) == _shapes(twin[1][1], twin[1][2])
    region = kdb.Region(top.begin_shapes_rec(index)).merged()
    assert region.count() == 3
    # Measured with KLayout's own spacing primitive, the way `klt drc` does.
    assert (
        region.space_check(
            _SPACE, False, kdb.Metrics.Euclidian, None, None, None
        ).count()
        == 0
    )


class _RecordingShapes:
    def __init__(self, shapes, calls: list[str]) -> None:
        self._shapes = shapes
        self._calls = calls

    def __getattr__(self, name):
        return getattr(self._shapes, name)

    def insert(self, shape, *rest):
        self._calls.append("insert")
        return self._shapes.insert(shape, *rest)


class _RecordingCell:
    """The real cell, logging every read of a layer and every insert."""

    def __init__(self, cell, calls: list[str]) -> None:
        self._cell = cell
        self._calls = calls

    def __getattr__(self, name):
        return getattr(self._cell, name)

    def begin_shapes_rec(self, index):
        self._calls.append("scan")
        return self._cell.begin_shapes_rec(index)

    def begin_shapes_rec_touching(self, index, box):
        self._calls.append("query")
        return self._cell.begin_shapes_rec_touching(index, box)

    def shapes(self, index=None):
        shapes = self._cell.shapes(index) if index is not None else self._cell.shapes()
        return _RecordingShapes(shapes, self._calls)


def test_no_layer_query_follows_an_insert_before_the_patches_are_drawn(tmp_path):
    """The cost was one index rebuild per violation: a query issued after an
    insert. Every candidate is now judged before the first patch is inserted;
    after the inserts only the re-measure reads the layer."""
    victims = [
        kdb.Box(20_000 + 1_000 * n, 20_000, 20_290 + 1_000 * n, 20_230)
        for n in range(3)
    ]
    background = [
        kdb.Box(x * 1_000, y * 1_000, x * 1_000 + 500, y * 1_000 + 500)
        for x in range(12)
        for y in range(12)
    ]
    layout, top, index = _layer([*background, *victims], str(tmp_path), stream=True)
    calls: list[str] = []

    report = repair_min_area(
        kdb,
        layout=layout,
        top_cell=_RecordingCell(top, calls),
        variant="sky130A",
        routing_layers={_MET1},
    )

    assert report["patches"] == 3
    assert calls == ["scan", *["query"] * 3, *["insert"] * 3, "scan"]


def test_merge_of_the_fixture_writes_the_bytes_the_reference_loop_wrote(
    tmp_path, monkeypatch
):
    """The whole merge on its own fixture, with the pass and with the
    reference loop: the same GDS bytes, on both repaired layers."""
    kwargs = _build_fixture(tmp_path)
    real = place_and_route_gds_merge.repair_min_area

    def reference(
        kdb_, *, layout, top_cell, variant, routing_layers, die_area_um, lef_step
    ):
        assert lef_step == 1
        limits, dbu_um = plain_layer_limits(variant)
        scale = dbu_um / layout.dbu
        die_box = (
            None if die_area_um is None else _die_box(kdb_, die_area_um, layout.dbu)
        )
        for layer in sorted(set(limits) & set(routing_layers)):
            layer_index = layout.find_layer(*layer)
            if layer_index is None:
                continue
            entry = limits[layer]
            _reference_layer(
                kdb_,
                top_cell=top_cell,
                layer_index=layer_index,
                min_area_dbu2=round(entry["area"][0] * scale * scale),
                min_width_dbu=round(entry["width"] * scale),
                min_space_dbu=round(entry["space"] * scale),
                die_box=die_box,
            )
        # Nothing is left for the real pass to do.
        report = real(
            kdb_,
            layout=layout,
            top_cell=top_cell,
            variant=variant,
            routing_layers=routing_layers,
            die_area_um=die_area_um,
            lef_step=lef_step,
        )
        assert report["patches"] == 0
        return report

    reference_out = str(tmp_path / "reference.gds")
    monkeypatch.setattr(place_and_route_gds_merge, "repair_min_area", reference)
    reference_info = place_and_route._merge_def_to_gds(
        **{**kwargs, "out_path": reference_out}
    )
    monkeypatch.setattr(place_and_route_gds_merge, "repair_min_area", real)
    info = place_and_route._merge_def_to_gds(**kwargs)

    with open(reference_out, "rb") as handle:
        reference_bytes = handle.read()
    with open(kwargs["out_path"], "rb") as handle:
        assert handle.read() == reference_bytes
    assert reference_bytes
    assert (info["min_area_repair"]["patches"], info["min_area_repair"]["status"]) == (
        2,
        "clean",
    )
    assert reference_info["min_area_repair"]["remaining"] == 0
    assert [rule["layer"] for rule in info["min_area_repair"]["rules"]] == [
        list(_MET1),
        list(_MET5),
    ]


# --------------------------------------------------------------------------- #
# The grid index the pass keeps between judging and inserting.
# --------------------------------------------------------------------------- #


def test_index_sees_a_patch_grown_by_the_spacing_on_every_side_and_sign():
    accepted = AcceptedPatches(clearance=_SPACE)
    assert len(accepted) == 0
    assert list(accepted) == []
    accepted.add(kdb.Box(0, 0, 290, 230))

    # A gap of exactly the spacing touches the grown patch and is allowed;
    # one database unit less shares area with it and is a conflict.
    assert not accepted.conflicts(kdb.Box(290 + _SPACE, 0, 700, 230))
    assert accepted.conflicts(kdb.Box(289 + _SPACE, 0, 700, 230))
    assert not accepted.conflicts(kdb.Box(-410 - _SPACE, 0, -_SPACE, 230))
    assert accepted.conflicts(kdb.Box(-410 - _SPACE, 0, 1 - _SPACE, 230))
    assert not accepted.conflicts(kdb.Box(0, 230 + _SPACE, 290, 600))
    assert accepted.conflicts(kdb.Box(0, 229 + _SPACE, 290, 600))
    assert not accepted.conflicts(kdb.Box(0, -370 - _SPACE, 290, -_SPACE))
    assert accepted.conflicts(kdb.Box(0, -370 - _SPACE, 290, 1 - _SPACE))
    assert not accepted.conflicts(kdb.Box(290 + _SPACE, 230 + _SPACE, 700, 600))
    # On top of it.
    assert accepted.conflicts(kdb.Box(100, 100, 200, 200))

    # Negative coordinates floor onto the same grid, and order is kept.
    far = kdb.Box(-5_000, -5_000, -4_700, -4_770)
    accepted.add(far)
    assert not accepted.conflicts(kdb.Box(-5_000, far.top + _SPACE, -4_700, -4_600))
    assert accepted.conflicts(kdb.Box(-5_000, far.top + _SPACE - 1, -4_700, -4_600))
    assert (len(accepted), list(accepted)) == (2, [kdb.Box(0, 0, 290, 230), far])


def test_index_agrees_with_klayout_s_own_region_intersection(tmp_path):
    """The pass's own predicate: a patch grown by the spacing, intersected
    with the accepted patches by ``Region#&``, is empty."""
    rng = random.Random(10927)
    accepted = AcceptedPatches(clearance=_SPACE)
    patches = [
        kdb.Box(x, y, x + rng.randint(1, 1_400), y + rng.randint(1, 1_400))
        for x, y in (
            (rng.randrange(-3_000, 3_000), rng.randrange(-3_000, 3_000))
            for _ in range(25)
        )
    ]
    for patch in patches:
        accepted.add(patch)
    region = kdb.Region(patches)

    for _ in range(2_000):
        x = rng.randrange(-5_000, 5_000)
        y = rng.randrange(-5_000, 5_000)
        candidate = kdb.Box(x, y, x + rng.randint(1, 3_000), y + rng.randint(1, 3_000))
        grown = kdb.Region(candidate.enlarged(_SPACE, _SPACE))
        assert accepted.conflicts(candidate) == (not (grown & region).is_empty())
