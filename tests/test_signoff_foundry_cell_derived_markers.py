"""Item 3 diagnostics for markers from native DRC decks."""

import klayout.db as kdb
import pytest

from test_signoff_foundry_cell_bare_match import (
    OUTSIDE_CELL,
    _marker,
    _moved,
    _under_overlap,
)
from test_signoff_foundry_cell_unaccounted import (
    COUNTS,
    ELSEWHERE_ON_PAD,
    _detail,
    _mixed_case,
    _rewrite,
)

DISPLACED = (2100, 100, 2300, 200)


@pytest.mark.parametrize("touches_pad", [False, True])
def test_a_displaced_bare_marker_matches_independently_of_other_rows(
    tmp_path, touches_pad
):
    stray = ELSEWHERE_ON_PAD if touches_pad else DISPLACED
    report, exc = _mixed_case(
        tmp_path,
        [_under_overlap(DISPLACED), _under_overlap(stray, "other")],
        [_marker(DISPLACED, "PAD")],
        covered=kdb.Box(*DISPLACED),
    )
    assert _detail(report, exc) == {
        "applied": False,
        "lapsed": ["block_counts_differ", OUTSIDE_CELL],
        COUNTS: {"other": 1},
    }


def test_a_displaced_marker_matches_once_per_nested_array_member(tmp_path):
    trans = kdb.Trans(kdb.Trans.R90, kdb.Vector(700, -300))
    pitch = kdb.Vector(4000, 0)
    first = _under_overlap(_moved(trans, DISPLACED))
    second = _under_overlap(_moved(kdb.Trans(pitch) * trans, DISPLACED))
    report, exc = _mixed_case(
        tmp_path,
        [first, first, second],
        [_marker(DISPLACED, "PAD")],
        placed=[(trans, pitch, 2)],
        nested=True,
    )
    assert _detail(report, exc)[COUNTS] == {"met4.2": 1}


def test_only_a_displaced_match_preserves_the_outside_lapse(tmp_path):
    report, exc = _mixed_case(
        tmp_path, [_under_overlap(DISPLACED)], [_marker(DISPLACED, "PAD")]
    )
    assert _detail(report, exc) == {
        "applied": False,
        "lapsed": [OUTSIDE_CELL],
        COUNTS: {},
    }


@pytest.mark.parametrize("side", ["block", "bare"])
def test_a_tolerated_deck_failure_leaves_no_count(tmp_path, side):
    report, exc = _mixed_case(tmp_path)
    detail = _detail(report, exc)
    assert detail.pop(COUNTS) == {"other": 1}

    path = report if side == "block" else exc["bare_cell_report"]
    _rewrite(
        path,
        engine="klayout",
        engine_deck_errors={"exit_status": 1, "error_lines": ["ERROR: stopped"]},
    )
    assert _detail(report, exc) == detail
