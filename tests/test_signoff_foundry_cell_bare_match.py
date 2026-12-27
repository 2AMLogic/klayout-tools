"""T1 item 3 foundry-cell exceptions: the bare-cell match (issue #11092).

``klt drc --engine klayout`` files a marker under the innermost instance
whose bbox contains it, whether or not that instance drew anything the rule
measures, so a stock cell's own marker can land under a neighbour. The
exception graded by ``signoff_foundry_cell.evaluate`` still covers such a
marker when a marker of the bare-cell report lands exactly on it through a
placement of the excepted cell. These cases continue
``test_signoff_foundry_cell_exception.py`` and sit in their own file only
because of the per-file size ratchet.
"""

import json
from collections import Counter

import klayout.db as kdb
import pytest

from klayout_tools._provenance import cell_geometry_digest, sha256_file
from klayout_tools.drc_attribution import attribute_to_instance
from klayout_tools.signoff import build_tier_report

#: A marker of ``PAD``, in ``PAD``'s own frame (database units).
BARE = (100, 100, 300, 100)

#: ``PAD`` placed once, at the identity: ``(trans, pitch, count)``.
HOME = (kdb.Trans(), None, 1)

OUTSIDE_CELL = "violation_outside_excepted_cell"


def _bbox(corners):
    return dict(zip(("left", "bottom", "right", "top"), corners, strict=True))


def _marker(corners, cell, rule="met4.2", **attribution):
    return {"rule": rule, "cell": cell, "bbox": _bbox(corners), **attribution}


def _moved(trans, corners=BARE):
    """``corners`` carried through the ``kdb.Trans`` ``trans``."""
    box = trans * kdb.Box(*corners)
    return box.left, box.bottom, box.right, box.top


def _under_overlap(corners, rule="met4.2"):
    """A block marker at ``corners`` that the ``klayout`` engine filed under
    the metal-only ``OVERLAP`` instance covering it."""
    return _marker(corners, "TOP", rule, source_cell="OVERLAP", source_path=["OVERLAP"])


def _layout(path, placed=(), *, nested=False, covered=None):
    """A stream holding ``PAD`` (a 1000 x 1000 box on (71, 20)) alone when
    nothing is placed, and otherwise a ``TOP`` that places ``PAD`` as each
    ``(trans, pitch, count)`` in ``placed`` -- an array when ``pitch`` is
    set -- optionally beneath a ``MID`` cell, and places a metal-only
    ``OVERLAP`` cell (a 200 x 200 box on (69, 20)) centred on ``covered``,
    a box in ``TOP``'s frame."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    pad = layout.create_cell("PAD")
    pad.shapes(layout.layer(71, 20)).insert(kdb.Box(0, 0, 1000, 1000))
    if placed or covered is not None:
        top = layout.create_cell("TOP")
        parent = top
        if nested:
            parent = layout.create_cell("MID")
            top.insert(kdb.CellInstArray(parent.cell_index(), kdb.Trans()))
        for trans, pitch, count in placed:
            if pitch is None:
                parent.insert(kdb.CellInstArray(pad.cell_index(), trans))
            else:
                parent.insert(
                    kdb.CellInstArray(
                        pad.cell_index(), trans, pitch, kdb.Vector(), count, 1
                    )
                )
        if covered is not None:
            overlap = layout.create_cell("OVERLAP")
            overlap.shapes(layout.layer(69, 20)).insert(kdb.Box(-100, -100, 100, 100))
            centre = kdb.Vector(
                (covered.left + covered.right) // 2, (covered.bottom + covered.top) // 2
            )
            top.insert(kdb.CellInstArray(overlap.cell_index(), kdb.Trans(centre)))
    layout.write(str(path))
    return str(path)


def _drc(layout, rule_counts, violations):
    return {
        "schema_version": 1,
        "file": layout,
        "deck": "sky130",
        "status": "violations",
        "violation_count": len(violations),
        "rule_counts": rule_counts,
        "violations": violations,
        "metrics": {"drc__error__count": len(violations)},
        "provenance": {
            "klt_version": "0.2.0",
            "klayout_version": "0.30.10",
            "pdk": None,
            "deck": {"name": "sky130", "content_hash": "sha256:deck"},
            "input": {"content_hash": "sha256:" + sha256_file(layout)},
        },
    }


def _case(tmp_path, block_markers, bare_markers, **block):
    """The block report and the ``PAD`` exception for a block whose report
    lists ``block_markers``; the block counts equal the bare counts."""
    counts = dict(Counter(marker["rule"] for marker in block_markers))
    block.setdefault("placed", [HOME])
    bare = _layout(tmp_path / "bare.gds")
    block_layout = _layout(tmp_path / "block.gds", **block)
    bare_report = tmp_path / "bare-drc.json"
    bare_report.write_text(json.dumps(_drc(bare, counts, bare_markers)))
    report = tmp_path / "block-drc.json"
    report.write_text(json.dumps(_drc(block_layout, counts, block_markers)))
    return report, {
        "cell": "PAD",
        "cell_hash": cell_geometry_digest(bare, "PAD"),
        "rules": counts,
        "bare_cell_layout": bare,
        "bare_cell_report": str(bare_report),
        "layout": block_layout,
    }


def _grade(report, *records):
    manifest = {
        "block": "b",
        "kind": "analog",
        "evidence": {
            "3": {"file": str(report), "foundry_cell_exceptions": list(records)}
        },
    }
    return next(i for i in build_tier_report(manifest)["items"] if i["id"] == 3)


def _overlapped(tmp_path, block_markers, bare_markers, **block):
    return _grade(*_case(tmp_path, block_markers, bare_markers, **block))


def _lapsed(item):
    return item["detail"]["foundry_cell_exceptions"]["lapsed"]


def test_containment_rule_files_the_cells_own_marker_under_the_overlap(tmp_path):
    """The layout is the one the issue describes: ``PAD``'s marker at ``BARE``
    lies under ``OVERLAP``, which drew nothing the rule measures, and the
    ``klayout`` engine's containment rule names ``OVERLAP``."""
    layout = kdb.Layout()
    layout.read(_layout(tmp_path / "block.gds", placed=[HOME], covered=kdb.Box(*BARE)))
    top = layout.cell("TOP")
    assert attribute_to_instance(top, kdb.Box(*BARE)) == ("OVERLAP", ["OVERLAP"])
    assert attribute_to_instance(top, kdb.Box(600, 600, 700, 600)) == ("PAD", ["PAD"])


def test_marker_under_overlapping_instance_is_met_by_the_bare_cell_match(tmp_path):
    item = _overlapped(
        tmp_path,
        [_under_overlap(BARE)],
        [_marker(BARE, "PAD")],
        covered=kdb.Box(*BARE),
    )
    assert item["status"] == "met", item
    assert item["citation"]["foundry_cell_exceptions"] == [
        {
            "cell": "PAD",
            "cell_hash": cell_geometry_digest(str(tmp_path / "bare.gds"), "PAD"),
            "rules": {"met4.2": 1},
            "bare_cell_report": str(tmp_path / "bare-drc.json"),
        }
    ]


@pytest.mark.parametrize(
    "orientation",
    [
        kdb.Trans.R0,
        kdb.Trans.R90,
        kdb.Trans.R180,
        kdb.Trans.R270,
        kdb.Trans.M0,
        kdb.Trans.M90,
    ],
)
def test_bare_cell_match_honours_the_placement_transform(tmp_path, orientation):
    trans = kdb.Trans(orientation, kdb.Vector(700, -300))
    item = _overlapped(
        tmp_path,
        [_under_overlap(_moved(trans))],
        [_marker(BARE, "PAD")],
        placed=[(trans, None, 1)],
    )
    assert item["status"] == "met", item


def test_bare_cell_match_honours_a_nested_placement(tmp_path):
    trans = kdb.Trans(kdb.Trans.R270, kdb.Vector(400, 400))
    item = _overlapped(
        tmp_path,
        [_under_overlap(_moved(trans))],
        [_marker(BARE, "PAD")],
        placed=[(trans, None, 1)],
        nested=True,
    )
    assert item["status"] == "met", item


def test_each_array_element_is_a_placement_of_its_own(tmp_path):
    """The bare marker accounts for one block marker per placement: both
    elements of an array carry it, to two different places."""
    trans = kdb.Trans(kdb.Trans.R90, kdb.Vector(-500, 300))
    pitch = kdb.Vector(2000, 0)
    block_markers = [
        _under_overlap(_moved(kdb.Trans(k * pitch) * trans)) for k in (0, 1)
    ]
    item = _overlapped(
        tmp_path,
        block_markers,
        [_marker(BARE, "PAD")],
        placed=[(trans, pitch, 2)],
    )
    assert item["status"] == "met", item


def test_marker_drawn_over_the_cell_without_a_bare_match_is_unmet(tmp_path):
    """A violation the overlapping instance drew over ``PAD`` lies inside
    ``PAD``'s bbox but matches no bare-cell marker, with the block counts
    equal to the excepted counts."""
    stranger = (150, 150, 250, 150)
    item = _overlapped(
        tmp_path,
        [_under_overlap(BARE), _under_overlap(stranger)],
        [_marker(BARE, "PAD"), _marker((600, 600, 700, 600), "PAD")],
        covered=kdb.Box(*BARE),
    )
    assert item["status"] == "unmet"
    assert _lapsed(item) == [OUTSIDE_CELL]


def test_marker_at_a_location_missing_from_the_bare_report_is_unmet(tmp_path):
    item = _overlapped(
        tmp_path,
        [_under_overlap(BARE)],
        [_marker((600, 600, 700, 600), "PAD")],
    )
    assert item["status"] == "unmet"
    assert _lapsed(item) == [OUTSIDE_CELL]


def test_marker_of_another_rule_at_a_bare_location_is_no_match(tmp_path):
    """Same place, different rule: the bare marker of one rule does not
    witness a block marker of another, whatever the counts."""
    other = (600, 600, 700, 600)
    item = _overlapped(
        tmp_path,
        [_under_overlap(BARE, "met5.1"), _marker(other, "TOP", source_cell="PAD")],
        [_marker(BARE, "PAD"), _marker(other, "PAD", "met5.1")],
    )
    assert item["status"] == "unmet"
    assert _lapsed(item) == [OUTSIDE_CELL]


def test_one_bare_marker_accounts_for_one_block_marker_per_placement(tmp_path):
    """Two identical markers at one spot need two bare markers there: one
    bare marker cannot cover a duplicate drawn over the cell."""
    outcomes = {}
    for name, bare_count in (("once", 1), ("twice", 2)):
        (tmp_path / name).mkdir()
        item = _overlapped(
            tmp_path / name,
            [_under_overlap(BARE)] * 2,
            [_marker(BARE, "PAD")] * bare_count,
        )
        outcomes[name] = (
            item["status"],
            _lapsed(item) if item["status"] == "unmet" else [],
        )
    assert outcomes == {
        "once": ("unmet", [OUTSIDE_CELL]),
        "twice": ("met", []),
    }


@pytest.mark.parametrize("form", ["instances", "records", "respelled_layout"])
def test_listing_a_cell_for_two_placements_keeps_the_per_placement_limit(
    tmp_path, form
):
    """A cell placed twice, listed either way issue #11091 allows, brings its
    bare marker once per placement: a marker at each placement is covered, two
    at one of them are not. Records of one cell that spell the block layout's
    path differently count no placement twice."""
    shift = kdb.Trans(kdb.Vector(2000, 0))
    outcomes = {}
    for name, second in (("each", _moved(shift)), ("duplicate", BARE)):
        case = tmp_path / name
        case.mkdir()
        report, exc = _case(
            case,
            [_under_overlap(BARE)],
            [_marker(BARE, "PAD")],
            placed=[HOME, (shift, None, 1)],
        )
        markers = [_under_overlap(BARE), _under_overlap(second)]
        report.write_text(json.dumps(_drc(exc["layout"], {"met4.2": 2}, markers)))
        records = {
            "instances": [{**exc, "instances": 2}],
            "records": [exc, exc],
            "respelled_layout": [exc, {**exc, "layout": f"{case}/./block.gds"}],
        }[form]
        item = _grade(report, *records)
        outcomes[name] = (
            item["status"],
            _lapsed(item) if item["status"] == "unmet" else [],
        )
    assert outcomes == {"each": ("met", []), "duplicate": ("unmet", [OUTSIDE_CELL])}


def test_bare_marker_reported_under_another_cell_is_no_match(tmp_path):
    """A bare marker's coordinates are in the frame of the cell it was
    reported under; under any cell but the excepted one they place it
    nowhere in particular."""
    item = _overlapped(
        tmp_path,
        [_under_overlap(BARE)],
        [_marker(BARE, "PAD_SUBCELL")],
    )
    assert item["status"] == "unmet"
    assert _lapsed(item) == [OUTSIDE_CELL]


def test_bare_marker_without_a_location_is_no_match(tmp_path):
    """The ``klayout`` engine's all-zero bbox is a location-unknown
    sentinel, so it cannot witness a point marker at the placement's
    origin."""
    item = _overlapped(
        tmp_path,
        [_under_overlap((0, 0, 0, 0))],
        [_marker((0, 0, 0, 0), "PAD")],
    )
    assert item["status"] == "unmet"
    assert _lapsed(item) == [OUTSIDE_CELL]


@pytest.mark.parametrize(
    ("damage", "hash_lapse"),
    [("garbage", "cell_hash_mismatch"), ("missing", "layout_unreadable")],
)
def test_unreadable_block_layout_still_lapses(tmp_path, damage, hash_lapse):
    report, exc = _case(tmp_path, [_under_overlap(BARE)], [_marker(BARE, "PAD")])
    if damage == "garbage":
        (tmp_path / "block.gds").write_text("not a layout")
    else:
        (tmp_path / "block.gds").unlink()
    item = _grade(report, exc)
    assert item["status"] == "unmet"
    assert item["reason"] == "check_failed"
    assert _lapsed(item) == [hash_lapse, OUTSIDE_CELL]


def test_unreadable_bare_report_still_lapses(tmp_path):
    report, exc = _case(tmp_path, [_under_overlap(BARE)], [_marker(BARE, "PAD")])
    (tmp_path / "bare-drc.json").write_text("not json")
    item = _grade(report, exc)
    assert item["status"] == "unmet"
    assert _lapsed(item) == ["bare_cell_report_unreadable", OUTSIDE_CELL]


def test_matched_marker_adds_no_outside_cell_lapse_to_another_lapse(tmp_path):
    """When the cell was edited the hash alone is reported: the marker is
    still the cell's own, by the bare-cell match."""
    report, exc = _case(tmp_path, [_under_overlap(BARE)], [_marker(BARE, "PAD")])
    layout = kdb.Layout()
    layout.read(exc["layout"])
    layout.cell("PAD").shapes(layout.layer(71, 20)).insert(kdb.Box(0, 0, 1200, 1000))
    layout.write(exc["layout"])
    # Grade the edited layout's DRC run, so it can still establish placement.
    block = json.loads(report.read_text())
    block["provenance"]["input"]["content_hash"] = "sha256:" + sha256_file(
        exc["layout"]
    )
    report.write_text(json.dumps(block))
    item = _grade(report, exc)
    assert item["status"] == "unmet"
    assert _lapsed(item) == ["cell_hash_mismatch"]


def test_marker_under_a_cell_missing_from_the_layout_lapses(tmp_path):
    """A marker the deck reported under a cell the block layout does not
    hold is in a frame nothing can be placed in."""
    marker = {**_under_overlap(BARE), "cell": "ELSEWHERE"}
    item = _overlapped(tmp_path, [marker], [_marker(BARE, "PAD")])
    assert item["status"] == "unmet"
    assert _lapsed(item) == [OUTSIDE_CELL]


@pytest.mark.parametrize(
    "bbox",
    [
        None,
        {"left": 0, "bottom": 0, "right": 300},
        {"left": 0.5, "bottom": 100, "right": 300, "top": 100},
        {"left": "100", "bottom": "100", "right": "300", "top": "100"},
        [100, 100, 300, 100],
    ],
)
def test_marker_with_an_unusable_bbox_lapses_without_crashing(tmp_path, bbox):
    marker = {**_under_overlap(BARE), "bbox": bbox}
    item = _overlapped(tmp_path, [marker], [_marker(BARE, "PAD")])
    assert item["status"] == "unmet"
    assert _lapsed(item) == [OUTSIDE_CELL]


def test_null_source_cell_marker_is_still_graded_by_counts_alone(tmp_path):
    """A marker with no ``source_cell`` never needs a bare-cell match."""
    item = _overlapped(
        tmp_path,
        [_marker(BARE, "TOP", source_cell=None, source_path=None)],
        [_marker(BARE, "PAD")],
    )
    assert item["status"] == "met", item
