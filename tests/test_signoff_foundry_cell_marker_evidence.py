"""Placement evidence for T1 item 3 is bound to the checked block and marker."""

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import signoff_foundry_cell
from test_signoff_foundry_cell_bare_match import (
    BARE,
    HOME,
    OUTSIDE_CELL,
    _case,
    _grade,
    _lapsed,
    _layout,
    _marker,
    _overlapped,
    _under_overlap,
)

TRIANGLE = [[100, 100], [100, 300], [300, 100]]
SQUARE_BOUNDS = (100, 100, 300, 300)


@pytest.mark.parametrize(
    ("polygon", "expected"),
    [
        ([[300, 100], [100, 300], [100, 100]], "met"),  # same ring, reversed
        ([[100, 300], [300, 300], [300, 100]], "unmet"),  # complementary triangle
        (None, "unmet"),
        ([[100, 100], [100, 300], ["300", 100]], "unmet"),
    ],
)
def test_polygon_evidence_distinguishes_markers_with_the_same_bounds(
    tmp_path, polygon, expected
):
    item = _overlapped(
        tmp_path,
        [{**_under_overlap(SQUARE_BOUNDS), "polygon": polygon}],
        [_marker(SQUARE_BOUNDS, "PAD", polygon=TRIANGLE)],
    )
    assert item["status"] == expected, item
    if expected == "unmet":
        assert _lapsed(item) == [OUTSIDE_CELL]


def test_polygon_is_compared_in_the_block_frame_after_nonorthogonal_rotation(tmp_path):
    # At 45 degrees the triangle stops at y=283. Rotating its enclosing
    # square instead would put the top at y=424.
    item = _overlapped(
        tmp_path,
        [
            {
                **_under_overlap((-141, 141, 141, 283)),
                "polygon": [[141, 283], [-141, 283], [0, 141]],
            }
        ],
        [_marker(SQUARE_BOUNDS, "PAD", polygon=TRIANGLE)],
        placed=[(kdb.ICplxTrans(1, 45, False, 0, 0), None, 1)],
    )
    assert item["status"] == "met", item


@pytest.mark.parametrize(("shift", "expected"), [(0, "met"), (1, "unmet")])
def test_scaled_placement_compares_exact_block_coordinates(tmp_path, shift, expected):
    moved = tuple(v + shift for v in (300, 300, 900, 600))
    item = _overlapped(
        tmp_path,
        [_under_overlap(moved)],
        [_marker((100, 100, 300, 200), "PAD")],
        placed=[(kdb.ICplxTrans(3, 0, False, 0, 0), None, 1)],
    )
    assert item["status"] == expected, item
    if shift:
        assert _lapsed(item) == [OUTSIDE_CELL]


def test_a_different_assembly_cannot_supply_a_placement(tmp_path):
    report, exc = _case(
        tmp_path,
        [_under_overlap(BARE)],
        [_marker(BARE, "PAD")],
        placed=[(kdb.Trans(5000, 0), None, 1)],
        covered=kdb.Box(*BARE),
    )
    assert _lapsed(_grade(report, exc)) == [OUTSIDE_CELL]
    exc["layout"] = _layout(
        tmp_path / "other.gds", placed=[HOME], covered=kdb.Box(*BARE)
    )
    assert _lapsed(_grade(report, exc)) == [OUTSIDE_CELL]


def test_a_relocated_byte_identical_block_can_supply_the_placement(tmp_path):
    report, exc = _case(tmp_path, [_under_overlap(BARE)], [_marker(BARE, "PAD")])
    moved = Path(exc["layout"]).rename(tmp_path / "archived.gds")
    item = _grade(report, {**exc, "layout": str(moved)})
    assert item["status"] == "met", item


@pytest.mark.parametrize("input_pin", [None, "sha256:unknown", 42])
def test_block_placement_requires_a_verifiable_input_hash(tmp_path, input_pin):
    report, exc = _case(tmp_path, [_under_overlap(BARE)], [_marker(BARE, "PAD")])
    block = json.loads(report.read_text())
    block["provenance"]["input"]["content_hash"] = input_pin
    report.write_text(json.dumps(block))
    item = _grade(report, exc)
    assert item["status"] == "unmet"
    assert _lapsed(item) == [OUTSIDE_CELL]


@pytest.mark.parametrize("bad_rows", [7, {}, "bad", None])
def test_malformed_bare_marker_container_lapses_without_aborting(tmp_path, bad_rows):
    report, exc = _case(tmp_path, [_under_overlap(BARE)], [_marker(BARE, "PAD")])
    path = Path(exc["bare_cell_report"])
    bare = json.loads(path.read_text())
    bare["violations"] = bad_rows
    path.write_text(json.dumps(bare))
    item = _grade(report, exc)
    assert item["status"] == "unmet"
    assert _lapsed(item) == ["bare_cell_report_unreadable", OUTSIDE_CELL]


def test_replacing_the_block_during_grading_cannot_supply_new_placements(
    tmp_path, monkeypatch
):
    report, exc = _case(
        tmp_path,
        [_under_overlap(BARE)],
        [_marker(BARE, "PAD")],
        placed=[(kdb.Trans(5000, 0), None, 1)],
    )
    replacement = Path(_layout(tmp_path / "replacement.gds", placed=[HOME]))
    load_layout = signoff_foundry_cell.load_layout

    def replace_then_read(path, error_cls):
        replacement.replace(exc["layout"])
        return load_layout(path, error_cls)

    monkeypatch.setattr(signoff_foundry_cell, "load_layout", replace_then_read)
    assert _lapsed(_grade(report, exc)) == [OUTSIDE_CELL]


def test_shared_bounds_keep_a_separate_budget_for_each_polygon(tmp_path):
    other = [[100, 300], [300, 300], [300, 100]]
    block = {**_under_overlap(SQUARE_BOUNDS), "polygon": TRIANGLE}
    bare = [_marker(SQUARE_BOUNDS, "PAD", polygon=p) for p in (TRIANGLE, other)]
    item = _overlapped(tmp_path, [block, block], bare)
    assert _lapsed(item) == [OUTSIDE_CELL]
