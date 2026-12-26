"""Per-instance attribution tests for ``klt drc``'s ``klayout`` engine
(issue #5661) -- split from test_drc_klayout_engine.py for the file-size
ratchet, mirroring tests/test_drc_klayout_abort.py's split."""

from __future__ import annotations

import re
from pathlib import Path

import klayout.db as kdb
import pytest

import klayout_tools.drc_klayout_engine as engine_module
from klayout_tools.drc import run_drc_klayout_engine
from test_drc_klayout_engine import (
    _SKIP_NO_KLAYOUT_BINARY,
    _stub_klayout_drc_subprocess,
    _write_deck_file,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

# --------------------------------------------------------------------------- #
# Issue #5661: per-instance attribution (`source_cell` / `source_path`)
# --------------------------------------------------------------------------- #


def _write_hierarchical_gds(path: Path) -> str:
    """TOP places CHILD (2 um square) twice -- at x=10 um and x=20 um -- and
    MID once at x=30 um; MID itself places CHILD at its origin. Coordinates
    are integer dbu at dbu=0.001, so 10000 dbu == 10 um."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    child = layout.create_cell("CHILD")
    mid = layout.create_cell("MID")
    child.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 2000, 2000))
    mid.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(10000, 0)))
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(20000, 0)))
    top.insert(kdb.CellInstArray(mid.cell_index(), kdb.Trans(30000, 0)))
    layout.write(str(path))
    return str(path)


def _rdb_with_boxes(items: list[tuple[str, tuple[float, float, float, float]]]) -> str:
    """An RDB with one `W.1` edge-pair item per ``(cell, (x0, y0, x1, y1))``
    entry, coordinates in micrometres (the RDB's own unit)."""
    body = "".join(
        f"""  <item>
   <category>'W.1'</category>
   <cell>{cell}</cell>
   <values>
    <value>edge-pair: ({x0},{y0};{x0},{y1})|({x1},{y1};{x1},{y0})</value>
   </values>
  </item>
"""
        for cell, (x0, y0, x1, y1) in items
    )
    return f"""<?xml version="1.0" encoding="utf-8"?>
<report-database>
 <description>stub</description>
 <categories>
  <category>
   <name>W.1</name>
   <description>min width</description>
  </category>
 </categories>
 <cells>
  <cell><name>TOP</name></cell>
 </cells>
 <items>
{body} </items>
</report-database>
"""


def _by_left(report: dict) -> dict:
    return {v["bbox"]["left"]: v for v in report["violations"]}


def test_klayout_engine_attributes_markers_to_containing_instance(
    tmp_path, monkeypatch
):
    rdb = _rdb_with_boxes(
        [
            ("TOP", (10.5, 0.5, 10.6, 1.0)),  # inside the first CHILD placement
            ("TOP", (20.5, 0.5, 20.6, 1.0)),  # inside the second placement
            ("TOP", (30.5, 0.5, 30.6, 1.0)),  # MID -> CHILD, nested
            ("TOP", (9.5, 0.5, 10.5, 1.0)),  # straddles the CHILD boundary
            ("TOP", (0.1, 0.1, 0.3, 0.9)),  # top-level geometry, no instance
        ]
    )
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=rdb)
    gds = _write_hierarchical_gds(tmp_path / "hier.gds")
    deck_file = _write_deck_file(tmp_path / "deck.lydrc")

    report = run_drc_klayout_engine(gds, deck_file)

    by_left = _by_left(report)
    assert len(by_left) == 5
    for left in (10500, 20500):
        assert by_left[left]["source_cell"] == "CHILD"
        assert by_left[left]["source_path"] == ["CHILD"]
    # Innermost instance wins, and the path runs from TOP's direct child down.
    assert by_left[30500]["source_cell"] == "CHILD"
    assert by_left[30500]["source_path"] == ["MID", "CHILD"]
    # Straddling and top-level markers have no single originating instance.
    for left in (9500, 100):
        assert by_left[left]["source_cell"] is None
        assert by_left[left]["source_path"] is None
    # The top-cell attribution is unchanged for every marker.
    assert {v["cell"] for v in report["violations"]} == {"TOP"}


def test_klayout_engine_marker_under_non_top_rdb_cell_stays_unattributed(
    tmp_path, monkeypatch
):
    # Same coordinates as an in-instance marker, but the deck reported them
    # under CHILD: they are in CHILD's frame, not TOP's, so the walk must not
    # claim an instance for them.
    rdb = _rdb_with_boxes([("CHILD", (10.5, 0.5, 10.6, 1.0))])
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=rdb)
    gds = _write_hierarchical_gds(tmp_path / "hier.gds")
    deck_file = _write_deck_file(tmp_path / "deck.lydrc")

    report = run_drc_klayout_engine(gds, deck_file)

    (violation,) = report["violations"]
    assert violation["cell"] == "CHILD"
    assert violation["source_cell"] is None
    assert violation["source_path"] is None


def test_klayout_engine_top_naming_child_attributes_within_that_subtree(
    tmp_path, monkeypatch
):
    # `--top MID`: the deck runs on MID's subtree, so MID is the frame the
    # RDB coordinates live in and CHILD (at MID's origin) is the instance.
    rdb = _rdb_with_boxes([("MID", (0.5, 0.5, 0.6, 1.0))]).replace(
        "<name>TOP</name>", "<name>MID</name>"
    )
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=rdb)
    gds = _write_hierarchical_gds(tmp_path / "hier.gds")
    deck_file = _write_deck_file(tmp_path / "deck.lydrc")

    report = run_drc_klayout_engine(gds, deck_file, top="MID")

    (violation,) = report["violations"]
    assert violation["cell"] == "MID"
    assert violation["source_cell"] == "CHILD"
    assert violation["source_path"] == ["CHILD"]


def test_attribute_violations_to_instances_empty_list_is_a_noop():
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    violations: list = []

    engine_module._attribute_violations_to_instances(violations, top)

    assert violations == []


def test_klayout_engine_coordinate_less_marker_stays_unattributed(
    tmp_path, monkeypatch
):
    # An item whose <value> carries no coordinate pair gets the parser's
    # all-zero bbox -- a location-unknown sentinel, not a coordinate. A
    # CHILD sits exactly on the origin here, so without the sentinel guard
    # the marker would be misattributed to that placement.
    rdb = _rdb_with_boxes([]).replace(
        " <items>\n </items>",
        """ <items>
  <item>
   <category>'W.1'</category>
   <cell>TOP</cell>
   <values>
    <value>drc-marker without any coordinate payload</value>
   </values>
  </item>
 </items>""",
    )
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=rdb)
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    child = layout.create_cell("CHILD")
    child.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 2000, 2000))
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    gds = tmp_path / "origin-child.gds"
    layout.write(str(gds))
    deck_file = _write_deck_file(tmp_path / "deck.lydrc")

    report = run_drc_klayout_engine(str(gds), deck_file)

    (violation,) = report["violations"]
    assert violation["cell"] == "TOP"
    assert violation["bbox"] == {"left": 0, "bottom": 0, "right": 0, "top": 0}
    assert violation["source_cell"] is None
    assert violation["source_path"] is None


# --------------------------------------------------------------------------- #
# Issue #11127: top-cell locations of child-cell markers
# (`placement_count` / `top_bbox`)
# --------------------------------------------------------------------------- #

#: A 4 x 0.1 um bar at the child's origin, in the RDB's micrometres and in dbu.
_BAR_UM = (0, 0, 4, 0.1)
_BAR = kdb.Box(0, 0, 4000, 100)


def _write_placed_gds(path: Path, placements: list, child_name="CHILD") -> str:
    """TOP placing ``child_name`` (the bar) with each of ``placements``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    child = layout.create_cell(child_name)
    child.shapes(layout.layer(1, 0)).insert(_BAR)
    for trans in placements:
        top.insert(kdb.CellInstArray(child.cell_index(), trans))
    layout.write(str(path))
    return str(path)


def _located(tmp_path, monkeypatch, gds: str, cells: list[str], **kwargs) -> dict:
    """``{cell: violation}`` of a run whose RDB reports one bar marker under
    each of ``cells``."""
    rdb = _rdb_with_boxes([(cell, _BAR_UM) for cell in cells])
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=rdb)
    deck_file = _write_deck_file(tmp_path / "deck.lydrc")
    report = run_drc_klayout_engine(gds, deck_file, **kwargs)
    return {v["cell"]: v for v in report["violations"]}


def _location(violation: dict) -> tuple:
    box = violation["top_bbox"]
    if box is not None:
        box = (box["left"], box["bottom"], box["right"], box["top"])
    return (violation["placement_count"], box)


@pytest.mark.parametrize(
    ("trans", "expected"),
    [
        (kdb.Trans(10000, 0), (10000, 0, 14000, 100)),
        (kdb.Trans(kdb.Trans.R90, 10000, 0), (9900, 0, 10000, 4000)),
        (kdb.Trans(kdb.Trans.M0, 10000, 0), (10000, -100, 14000, 0)),
        (kdb.Trans(kdb.Trans.M45, 10000, 0), (10000, 0, 10100, 4000)),
        (kdb.ICplxTrans(2.0, 0, False, 10000, 0), (10000, 0, 18000, 200)),
    ],
)
def test_child_marker_is_transformed_into_top_coordinates(
    tmp_path, monkeypatch, trans, expected
):
    gds = _write_placed_gds(tmp_path / "one.gds", [trans])

    violation = _located(tmp_path, monkeypatch, gds, ["CHILD"])["CHILD"]

    assert _location(violation) == (1, expected)
    # The child-frame report is unchanged.
    assert violation["bbox"] == {"left": 0, "bottom": 0, "right": 4000, "top": 100}
    assert violation["source_cell"] is None
    assert violation["source_path"] is None


def _write_nested_array_gds(path: Path, *, reverse: bool = False) -> str:
    """MID holds a 3 x 2 array of the bar; TOP places MID at (0, 50 um) and
    rotated 180 degrees at (10 um, 0): 12 placements of CHILD."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    mid = layout.create_cell("MID")
    child = layout.create_cell("CHILD")
    child.shapes(layout.layer(1, 0)).insert(_BAR)
    mid.insert(
        kdb.CellInstArray(
            child.cell_index(),
            kdb.Trans(),
            kdb.Vector(10000, 0),
            kdb.Vector(0, 1000),
            3,
            2,
        )
    )
    mids = [kdb.Trans(0, 50000), kdb.Trans(kdb.Trans.R180, 10000, 0)]
    for trans in reversed(mids) if reverse else mids:
        top.insert(kdb.CellInstArray(mid.cell_index(), trans))
    layout.write(str(path))
    return str(path)


@pytest.mark.parametrize("reverse", [False, True])
def test_child_marker_counts_nested_arrayed_placements(tmp_path, monkeypatch, reverse):
    gds = _write_nested_array_gds(tmp_path / "nested.gds", reverse=reverse)

    violation = _located(tmp_path, monkeypatch, gds, ["CHILD"])["CHILD"]

    # Lowest placement: the rotated MID's far array corner, whatever the
    # instance order.
    assert _location(violation) == (12, (-14000, -1100, -10000, -1000))


def test_child_marker_matches_klayout_flattening_under_composed_transforms(
    tmp_path, monkeypatch
):
    # Mirrored, magnified and rotated arrays nested two deep; the oracle is
    # KLayout's own recursive shape walk over the bar.
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, mid, child = (layout.create_cell(n) for n in ("TOP", "MID", "CHILD"))
    layer = layout.layer(1, 0)
    child.shapes(layer).insert(_BAR)
    for parent, cell, trans, na, nb in (
        (mid, child, kdb.ICplxTrans(2.0, 90, True, 3000, -500), 3, 4),
        (mid, child, kdb.ICplxTrans(1.0, 180, False, -700, 900), 1, 1),
        (top, mid, kdb.ICplxTrans(1.0, 270, True, 40000, 100), 2, 3),
        (top, mid, kdb.ICplxTrans(0.5, 90, False, -9000, 0), 4, 2),
        (top, child, kdb.ICplxTrans(1.0, 0, True, 5000, 5000), 2, 2),
    ):
        steps = (kdb.Vector(-9000, 2000), kdb.Vector(1000, -8000))
        parent.insert(
            kdb.CellInstArray(cell.cell_index(), trans, *steps, na, nb)
            if na * nb > 1
            else kdb.CellInstArray(cell.cell_index(), trans)
        )
    gds = tmp_path / "composed.gds"
    layout.write(str(gds))
    flat = []
    walk = top.begin_shapes_rec(layer)
    while not walk.at_end():
        box = walk.shape().bbox().transformed(walk.trans())
        flat.append((box.left, box.bottom, box.right, box.top))
        walk.next()

    violation = _located(tmp_path, monkeypatch, str(gds), ["CHILD"])["CHILD"]

    assert len(flat) == 6 * 13 + 8 * 13 + 4
    assert _location(violation) == (len(flat), min(flat))


def test_top_marker_gets_no_placement_fields(tmp_path, monkeypatch):
    gds = _write_placed_gds(tmp_path / "one.gds", [kdb.Trans()])

    violation = _located(tmp_path, monkeypatch, gds, ["TOP"])["TOP"]

    assert "placement_count" not in violation
    assert "top_bbox" not in violation


def test_child_marker_without_a_matching_placed_cell_is_not_located(
    tmp_path, monkeypatch
):
    # MID's subtree is selected: TOP-level siblings are not placed under it,
    # and NOPE is not in the layout at all.
    gds = _write_hierarchical_gds(tmp_path / "hier.gds")
    rdb = _rdb_with_boxes([("NOPE", _BAR_UM), ("TOP", _BAR_UM)]).replace(
        "<name>TOP</name>", "<name>MID</name>"
    )
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=rdb)
    deck_file = _write_deck_file(tmp_path / "deck.lydrc")

    report = run_drc_klayout_engine(gds, deck_file, top="MID")

    assert [_location(v) for v in report["violations"]] == [(None, None)] * 2


def test_child_marker_without_coordinates_is_not_located(tmp_path, monkeypatch):
    rdb = _rdb_with_boxes([("CHILD", _BAR_UM)])
    rdb = re.sub(r"<value>.*</value>", "<value>text: no place</value>", rdb)
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=rdb)
    gds = _write_placed_gds(tmp_path / "one.gds", [kdb.Trans()])
    deck_file = _write_deck_file(tmp_path / "deck.lydrc")

    (violation,) = run_drc_klayout_engine(gds, deck_file)["violations"]

    assert _location(violation) == (None, None)


def test_literal_colon_cell_name_that_also_reads_as_a_variant_is_ambiguous(
    tmp_path, monkeypatch
):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for name in ("CHILD", "CHILD:r0"):
        cell = layout.create_cell(name)
        cell.shapes(layout.layer(1, 0)).insert(_BAR)
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans()))
    gds = tmp_path / "colon.gds"
    layout.write(str(gds))

    violation = _located(tmp_path, monkeypatch, str(gds), ["CHILD:r0"])["CHILD:r0"]

    assert _location(violation) == (None, None)


#: Where `_write_placed_gds` puts the bar for each named orientation.
_PLACED = {
    "r0": kdb.Trans(10000, 0),
    "m0": kdb.Trans(kdb.Trans.M0, 20000, 0),
    "r90": kdb.Trans(kdb.Trans.R90, 30000, 0),
    "r180": kdb.Trans(kdb.Trans.R180, 40000, 0),
    "r0*2": kdb.ICplxTrans(2.0, 0, False, 50000, 0),
}
_PLACED_BOX = {
    "r0": (10000, 0, 14000, 100),
    "m0": (20000, -100, 24000, 0),
    "r90": (29900, 0, 30000, 4000),
    "r180": (36000, -100, 40000, 0),
    "r0*2": (50000, 0, 58000, 200),
}


@pytest.mark.parametrize(
    ("placed", "variants", "expected"),
    [
        # A mirrored sibling proves the split keeps orientation.
        (["r0", "m0"], ["r0", "m0"], {"r0": ["r0"], "m0": ["m0"]}),
        (["r0", "r180"], ["r0", "r180"], {"r0": ["r0"], "r180": ["r180"]}),
        # Orientation and x/y-anisotropy splits agree on R0 and R90 alone ...
        (["r0", "r90"], ["r0", "r90"], {"r0": ["r0"], "r90": ["r90"]}),
        # ... but not once M0 is placed: `r0` may or may not include it.
        (["r0", "m0", "r90"], ["r0", "r90"], {"r0": None, "r90": ["r90"]}),
        # A lone `r0` could equally be a magnification split.
        (["r0", "m0"], ["r0"], {"r0": None}),
        (["r0", "r0*2"], ["r0", "r0*2"], {"r0": ["r0"], "r0*2": ["r0*2"]}),
        # Two splits: the second is read among siblings of the same prefix.
        (
            ["r0", "r90", "r0*2"],
            ["r0;r0", "r0;r90", "r0*2"],
            {"r0;r0": None, "r0;r90": None, "r0*2": ["r0*2"]},
        ),
        (
            ["r0", "m0", "r180"],
            ["r0;r0", "m0", "r180"],
            {"r0;r0": ["r0"], "m0": ["m0"]},
        ),
        # The entry written before the first split covers every placement.
        (["r0", "m0"], ["1", "r0", "m0"], {"1": ["r0", "m0"], "m0": ["m0"]}),
        # Not a key this module can read, or a grid (snapping) split.
        (["r0", "m0"], ["2", "bogus"], {"2": None, "bogus": None}),
        (
            ["r0", "m0"],
            ["r0", "m0", "r0(-0.002,0)"],
            {"r0": None, "m0": None, "r0(-0.002,0)": None},
        ),
    ],
)
def test_variant_cell_marker_covers_only_determined_placements(
    tmp_path, monkeypatch, placed, variants, expected
):
    gds = _write_placed_gds(tmp_path / "v.gds", [_PLACED[p] for p in placed])

    found = _located(tmp_path, monkeypatch, gds, [f"CHILD:{v}" for v in variants])

    for variant, names in expected.items():
        want = (None, None)
        if names is not None:
            want = (len(names), min(_PLACED_BOX[n] for n in names))
        assert _location(found[f"CHILD:{variant}"]) == want, variant


@_SKIP_NO_KLAYOUT_BINARY
def test_real_deep_mode_variant_names_are_located(tmp_path):
    """Pins KLayout's own variant naming: an edge-angle filter splits CHILD by
    orientation, and each split must land on that orientation's placements.
    The width check before it is renamed ``CHILD:1`` and covers all of them."""
    orientations = [kdb.Trans(r % 4, r >= 4, r * 10000, 0) for r in range(8)]
    # R0 twice, so one variant has two placements.
    gds = _write_placed_gds(
        tmp_path / "eight.gds", [*orientations, kdb.Trans(0, 20000)]
    )
    deck_file = _write_deck_file(
        tmp_path / "deck.drc",
        'source($input)\nreport("t", $report)\ndeep\n'
        'input(1, 0).width(0.15.um).output("W.1", "w")\n'
        'input(1, 0).edges.with_angle(0).output("E.1", "e")\n',
    )

    violations = run_drc_klayout_engine(gds, str(deck_file))["violations"]

    by_cell = {v["cell"]: v for v in violations}
    keys = [str(t).split()[0] for t in orientations]
    assert set(by_cell) == {f"CHILD:{key}" for key in ["1", *keys]}
    assert by_cell.pop("CHILD:1")["placement_count"] == 9
    assert sum(v["placement_count"] for v in by_cell.values()) == 9
    for violation in by_cell.values():
        box = violation["bbox"]
        edge = kdb.Box(box["left"], box["bottom"], box["right"], box["top"])
        key = violation["cell"].split(":")[1]
        placed = [
            t for t in [*orientations, kdb.Trans(0, 20000)] if str(t).split()[0] == key
        ]
        want = min(
            (b.left, b.bottom, b.right, b.top) for b in (t * edge for t in placed)
        )
        assert _location(violation) == (len(placed), want), key
