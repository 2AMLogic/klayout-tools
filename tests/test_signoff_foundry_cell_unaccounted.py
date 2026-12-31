"""T1 item 3 foundry-cell exceptions: which rules a lapse left unaccounted for
(issue #12360).

``violation_outside_excepted_cell`` alone does not say whether a marker filed
under an overlapping instance found its bare-cell match, so item 3 counts the
ones that did not, per rule. These cases reuse the layouts and reports of
``test_signoff_foundry_cell_bare_match.py``.
"""

import json
from collections import Counter
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import signoff_foundry_cell as foundry_cell
from klayout_tools._provenance import cell_geometry_digest, sha256_file
from klayout_tools.drc import run_drc
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_fleet_check import check_tier_report
from test_signoff_foundry_cell_bare_match import (
    BARE,
    OUTSIDE_CELL,
    _case,
    _grade,
    _marker,
    _under_overlap,
)

COUNTS = "unaccounted_rule_counts"

ELSEWHERE_ON_PAD = (800, 800, 850, 850)

#: A block marker that matches its bare marker, and one of another rule that
#: has none.
MIXED = [_under_overlap(BARE), _under_overlap(ELSEWHERE_ON_PAD, "other")]


def _rewrite(path, **fields):
    data = json.loads(Path(path).read_text())
    data.update(fields)
    Path(path).write_text(json.dumps(data))


def _mixed_case(tmp_path, block_markers=MIXED, bare_markers=None, **block):
    """The issue's reproduction: the exception states what the bare report
    lists (by default the ``met4.2`` marker of ``PAD``), whatever else the
    block report does."""
    if bare_markers is None:
        bare_markers = [_marker(BARE, "PAD")]
    report, exc = _case(tmp_path, block_markers, bare_markers, **block)
    exc["rules"] = dict(Counter(m["rule"] for m in bare_markers)) or {"met4.2": 1}
    _rewrite(exc["bare_cell_report"], rule_counts=exc["rules"])
    return report, exc


def _detail(report, *records):
    item = _grade(report, *records)
    assert (item["status"], item["reason"]) == ("unmet", "check_failed"), item
    assert item["citation"] is None
    return item["detail"]["foundry_cell_exceptions"]


def test_only_the_unmatched_rule_is_counted(tmp_path):
    assert _detail(*_mixed_case(tmp_path)) == {
        "applied": False,
        "lapsed": ["block_counts_differ", OUTSIDE_CELL],
        COUNTS: {"other": 1},
    }


def test_an_overlap_marker_that_misses_its_bare_match_is_counted_too(tmp_path):
    report, exc = _mixed_case(
        tmp_path, bare_markers=[_marker((600, 600, 700, 600), "PAD")]
    )
    assert _detail(report, exc)[COUNTS] == {"met4.2": 1, "other": 1}


@pytest.mark.parametrize("cell", ["TOP", "PAD"])
def test_a_duplicate_marker_leaves_one_occurrence_unaccounted(tmp_path, cell):
    bare = [_marker(BARE, "PAD"), _marker(ELSEWHERE_ON_PAD, "PAD")]
    report, exc = _case(tmp_path, [{**_under_overlap(BARE), "cell": cell}] * 2, bare)
    assert _detail(report, exc) == {
        "applied": False,
        "lapsed": [OUTSIDE_CELL],
        COUNTS: {"met4.2": 1},
    }


def test_occurrences_are_summed_across_report_cells(tmp_path):
    """One rule unmatched in two frames: ``TOP`` and the ``MID`` it holds."""
    stray = _under_overlap(ELSEWHERE_ON_PAD)
    report, exc = _mixed_case(
        tmp_path, [stray, stray, {**stray, "cell": "MID"}], nested=True
    )
    assert _detail(report, exc)[COUNTS] == {"met4.2": 3}


def _two_top_case(tmp_path, *, top=None, bare_rules=None):
    """PAD and OTHER each hold a narrow wire. Each report names the child
    as the source and its parent as the coordinate frame."""
    bare, block = tmp_path / "bare.gds", tmp_path / "block.gds"
    layout = kdb.Layout()
    for parent, child, layer, path in [
        ("PAD", "WIRE", 68, bare),
        ("OTHER", "STRAY", 70, block),
    ]:
        wire = layout.create_cell(child)
        wire.shapes(layout.layer(layer, 20)).insert(kdb.Box(100, 100, 200, 200))
        layout.create_cell(parent).insert(
            kdb.CellInstArray(wire.cell_index(), kdb.Trans())
        )
        layout.write(str(path))

    bare_drc = run_drc(str(bare), "sky130", rules=bare_rules)
    bare_report = tmp_path / "bare.json"
    bare_report.write_text(json.dumps(bare_drc))
    report = tmp_path / "block.json"
    report.write_text(json.dumps(run_drc(str(block), "sky130", top=top)))
    return report, {
        "cell": "PAD",
        "cell_hash": cell_geometry_digest(str(bare), "PAD"),
        "rules": bare_drc["rule_counts"],
        "bare_cell_layout": str(bare),
        "bare_cell_report": str(bare_report),
        "layout": str(block),
    }


def test_bare_markers_match_in_the_report_cell_itself(tmp_path):
    assert _detail(*_two_top_case(tmp_path)) == {
        "applied": False,
        "lapsed": ["block_counts_differ", OUTSIDE_CELL],
        COUNTS: {"met3.area.1": 1, "met3.width.1": 2},
    }


def test_only_same_frame_matches_preserve_the_outside_lapse(tmp_path):
    assert _detail(*_two_top_case(tmp_path, top="PAD")) == {
        "applied": False,
        "lapsed": [OUTSIDE_CELL],
        COUNTS: {},
    }


def test_a_bare_run_that_skipped_a_block_rule_leaves_no_count(tmp_path):
    assert _detail(*_two_top_case(tmp_path, bare_rules=["met1.width.1"])) == {
        "applied": False,
        "lapsed": ["block_counts_differ", OUTSIDE_CELL],
    }


@pytest.mark.parametrize(
    ("selection", "counts"),
    [
        (None, {}),
        ({"subset": True, "omitted": []}, {}),
        ({"subset": False, "omitted": []}, {COUNTS: {"other": 1}}),
    ],
)
def test_bare_rule_selection_uses_full_deck_semantics(tmp_path, selection, counts):
    report, exc = _mixed_case(tmp_path)
    _rewrite(exc["bare_cell_report"], rule_selection=selection)
    assert _detail(report, exc) == {
        "applied": False,
        "lapsed": ["block_counts_differ", OUTSIDE_CELL],
        **counts,
    }


def test_markers_attributed_to_or_beneath_the_cell_are_not_counted(tmp_path):
    inside = [
        _marker(ELSEWHERE_ON_PAD, "TOP", source_cell="PAD", source_path=["PAD"]),
        _marker(ELSEWHERE_ON_PAD, "TOP", source_cell="B", source_path=["PAD", "B"]),
        _marker(ELSEWHERE_ON_PAD, "TOP", source_cell=None, source_path=None),
    ]
    report, exc = _mixed_case(tmp_path, [*inside, *MIXED])
    assert _detail(report, exc)[COUNTS] == {"other": 1}


def test_a_count_mismatch_with_nothing_outside_adds_no_key(tmp_path):
    report, exc = _mixed_case(tmp_path, [_under_overlap(BARE)] * 2, [])
    _rewrite(report, violations=[_marker(BARE, "TOP", source_cell="PAD")])
    assert _detail(report, exc) == {
        "applied": False,
        "lapsed": ["block_counts_differ"],
    }


def _invalid_row(tmp_path, report, exc):
    rows = [*MIXED, {**_under_overlap(BARE), "bbox": None}]
    _rewrite(report, violations=rows)
    return [exc]


def _non_object_row(tmp_path, report, exc):
    _rewrite(report, violations=[*MIXED, "row"])
    return [exc]


def _no_input_hash(tmp_path, report, exc):
    _rewrite(report, provenance={})
    return [exc]


def _wrong_input_hash(tmp_path, report, exc):
    _rewrite(report, provenance={"input": {"content_hash": "sha256:other"}})
    return [exc]


def _listing(path, rows):
    """Replace a report's rows, with the totals it declares to match."""
    counts = dict(Counter(row["rule"] for row in rows))
    _rewrite(path, violations=rows, violation_count=len(rows), rule_counts=counts)


def _missing_report_cell(tmp_path, report, exc):
    _listing(report, [*MIXED, {**MIXED[0], "cell": "ELSEWHERE"}])
    return [exc]


def _one_record_without_layout(tmp_path, report, exc):
    return [exc, {**exc, "layout": str(tmp_path / "missing.gds")}]


def _one_record_without_bare_report(tmp_path, report, exc):
    return [exc, {**exc, "bare_cell_report": str(tmp_path / "missing.json")}]


def _capped_bare_report(tmp_path, report, exc):
    _rewrite(exc["bare_cell_report"], violations_truncated=True)
    return [exc]


def _bare_report_without_rows(tmp_path, report, exc):
    _listing(exc["bare_cell_report"], [])
    return [exc]


@pytest.mark.parametrize(
    "damage",
    [
        _invalid_row,
        _non_object_row,
        _no_input_hash,
        _wrong_input_hash,
        _missing_report_cell,
        _one_record_without_layout,
        _one_record_without_bare_report,
        _capped_bare_report,
        _bare_report_without_rows,
    ],
)
def test_an_incomplete_count_is_left_out(tmp_path, damage):
    """The marker still lapses the exception; no partial tally is published."""
    report, exc = _mixed_case(tmp_path)
    detail = _detail(report, *damage(tmp_path, report, exc))
    assert OUTSIDE_CELL in detail["lapsed"]
    assert COUNTS not in detail


@pytest.mark.parametrize(
    "rows",
    [
        [_marker((0, 0, 0, 0), "PAD")],
        [_marker(BARE, "PAD"), _marker((0, 0, 0, 0), "PAD")],
        [_marker(BARE, "PAD"), _marker(ELSEWHERE_ON_PAD, "PAD_SUBCELL")],
    ],
    ids=["only-row-unlocated", "one-row-unlocated", "row-in-another-frame"],
)
def test_a_bare_row_that_cannot_be_placed_leaves_no_count(tmp_path, rows):
    """Where that row sits decides what it matched, so no miss is definite."""
    report, exc = _mixed_case(tmp_path, bare_markers=rows)
    assert _detail(report, exc) == {
        "applied": False,
        "lapsed": ["block_counts_differ", OUTSIDE_CELL],
    }


def _bare_hash_not_a_string(exc):
    _rewrite(exc["bare_cell_report"], provenance={"input": {"content_hash": 17}})


def _bare_report_of_other_bytes(exc):
    stale = {"input": {"content_hash": "sha256:other"}}
    _rewrite(exc["bare_cell_report"], provenance=stale)


def _bare_layout_of_an_edited_cell(exc):
    """The report is re-pinned, so only the cell no longer matches."""
    path = exc["bare_cell_layout"]
    layout = kdb.Layout()
    layout.read(path)
    layout.cell("PAD").shapes(layout.layer(71, 20)).insert(kdb.Box(0, 0, 1200, 1000))
    layout.write(path)
    pinned = {"input": {"content_hash": "sha256:" + sha256_file(path)}}
    _rewrite(exc["bare_cell_report"], provenance=pinned)


@pytest.mark.parametrize(
    ("damage", "token"),
    [
        (_bare_hash_not_a_string, "bare_cell_report_unreadable"),
        (_bare_report_of_other_bytes, "bare_cell_report_stale"),
        (_bare_layout_of_an_edited_cell, "bare_cell_layout_hash_mismatch"),
    ],
)
def test_a_rejected_bare_report_leaves_no_count(tmp_path, damage, token):
    """Its markers cannot be credited to the pinned cell, so they can take
    nothing off the tally."""
    report, exc = _mixed_case(tmp_path)
    damage(exc)
    assert _detail(report, exc) == {
        "applied": False,
        "lapsed": sorted([token, "block_counts_differ", OUTSIDE_CELL]),
    }


#: Four block markers, the first two matched by the two bare ones. Two are
#: unmatched, so the lapse stands when the last row is lost.
FOUR = [
    *MIXED,
    _under_overlap((600, 600, 650, 650), "third"),
    _under_overlap((400, 400, 450, 450), "fourth"),
]
TWO_BARE = [_marker(BARE, "PAD"), _marker(ELSEWHERE_ON_PAD, "PAD", "other")]


def _last_row_lost(data):
    del data["violations"][-1]


def _rows_beside_another_rules_total(data):
    data["rule_counts"] = {"elsewhere": len(data["violations"])}


def _no_declared_total(data):
    del data["violation_count"]


@pytest.mark.parametrize("side", ["block", "bare"])
@pytest.mark.parametrize(
    "damage",
    [_last_row_lost, _rows_beside_another_rules_total, _no_declared_total],
)
def test_rows_short_of_the_declared_totals_leave_no_count(tmp_path, side, damage):
    """A populated list can still be visibly incomplete, on either side."""
    report, exc = _mixed_case(tmp_path, FOUR, TWO_BARE)
    assert _detail(report, exc)[COUNTS] == {"fourth": 1, "third": 1}

    path = report if side == "block" else Path(exc["bare_cell_report"])
    data = json.loads(path.read_text())
    damage(data)
    path.write_text(json.dumps(data))

    detail = _detail(report, exc)
    assert OUTSIDE_CELL in detail["lapsed"]
    assert COUNTS not in detail


def test_a_bare_report_with_a_waived_marker_leaves_no_count(tmp_path):
    """The waived marker is not among the rows, so it cannot be matched."""
    report, exc = _mixed_case(tmp_path)
    _rewrite(exc["bare_cell_report"], waived_count=1)
    assert _detail(report, exc) == {
        "applied": False,
        "lapsed": ["block_counts_differ", OUTSIDE_CELL],
    }


def test_a_block_on_another_database_unit_is_not_counted(tmp_path):
    """The same geometry on a finer grid: its markers' coordinates are not the
    bare report's, so a miss says nothing about where they sit."""
    report, exc = _mixed_case(tmp_path)
    layout = kdb.Layout()
    layout.read(exc["layout"])
    options = kdb.SaveLayoutOptions()
    options.dbu = 0.0005
    layout.write(exc["layout"], options)
    finer = [_under_overlap(tuple(2 * v for v in BARE))]
    finer.append(_under_overlap(tuple(2 * v for v in ELSEWHERE_ON_PAD), "other"))
    _listing(report, finer)
    pinned = {"input": {"content_hash": "sha256:" + sha256_file(exc["layout"])}}
    _rewrite(report, provenance=pinned)

    assert _detail(report, exc) == {
        "applied": False,
        "lapsed": ["block_counts_differ", "cell_hash_mismatch", OUTSIDE_CELL],
    }


def test_a_block_snapshot_that_cannot_be_made_is_not_counted(tmp_path, monkeypatch):
    report, exc = _mixed_case(tmp_path)

    def unavailable(paths, expected):
        raise OSError("no space left on device")

    monkeypatch.setattr(foundry_cell, "_verified_block", unavailable)
    assert _detail(report, exc) == {
        "applied": False,
        "lapsed": ["block_counts_differ", OUTSIDE_CELL],
    }


def test_a_capped_block_report_is_not_counted(tmp_path):
    report, exc = _mixed_case(tmp_path)
    _rewrite(report, violations_truncated=True)
    assert _detail(report, exc) == {
        "applied": False,
        "lapsed": ["block_counts_differ", "violations_truncated"],
    }


def _manifest(report, exc, **keys):
    evidence = {"file": str(report), "foundry_cell_exceptions": [exc]}
    return {"block": "b", "kind": "analog", "evidence": {"3": evidence}, **keys}


def _item3(manifest):
    return next(i for i in build_tier_report(manifest)["items"] if i["id"] == 3)


def test_a_report_list_carries_the_failing_members_counts(tmp_path):
    report, exc = _mixed_case(tmp_path)
    manifest = _manifest(report, exc)
    manifest["evidence"]["3"] = [manifest["evidence"]["3"]]
    item = _item3(manifest)
    assert item["detail"]["foundry_cell_exceptions"][COUNTS] == {"other": 1}


@pytest.mark.parametrize("as_list", [False, True])
def test_a_redacting_manifest_states_only_how_many_rules(
    tmp_path, monkeypatch, as_list
):
    monkeypatch.setenv("KLT_SIGNOFF_COVERAGE_SALT", "salt-" * 8)
    report, exc = _mixed_case(
        tmp_path, bare_markers=[_marker((600, 600, 700, 600), "PAD")]
    )
    manifest = _manifest(report, exc, redact_coverage_names=True)
    if as_list:
        manifest["evidence"]["3"] = [manifest["evidence"]["3"]]
    detail = _item3(manifest)["detail"]["foundry_cell_exceptions"]
    assert detail == {
        "applied": False,
        "lapsed": ["block_counts_differ", OUTSIDE_CELL],
        "unaccounted_rule_count": 2,
    }


def _check(tmp_path, manifest, committed):
    path = tmp_path / "committed.json"
    path.write_text(json.dumps(committed))
    return check_tier_report(str(path), manifest)


def _lapse(committed):
    item = next(i for i in committed["items"] if i["id"] == 3)
    return item["detail"]["foundry_cell_exceptions"]


@pytest.mark.parametrize("redacted", [False, True])
def test_check_accepts_a_report_that_predates_the_counts(
    tmp_path, monkeypatch, redacted
):
    monkeypatch.setenv("KLT_SIGNOFF_COVERAGE_SALT", "salt-" * 8)
    report, exc = _mixed_case(tmp_path)
    keys = {"redact_coverage_names": True} if redacted else {}
    manifest = _manifest(report, exc, **keys)
    committed = build_tier_report(manifest)
    del _lapse(committed)["unaccounted_rule_count" if redacted else COUNTS]

    result = _check(tmp_path, manifest, committed)

    assert result["status"] == "match", result["drift"]
    assert result["doc_drift_fields"] == []


@pytest.mark.parametrize("detail", [None, "x", {"foundry_cell_exceptions": []}])
def test_check_reports_a_hand_edited_row_as_drift(tmp_path, detail):
    """A committed row with no lapse block to compare is ordinary drift."""
    report, exc = _mixed_case(tmp_path)
    manifest = _manifest(report, exc)
    committed = build_tier_report(manifest)
    next(i for i in committed["items"] if i["id"] == 3)["detail"] = detail

    assert _check(tmp_path, manifest, committed)["status"] == "drifted"


def test_check_still_compares_committed_counts_and_lapse_tokens(tmp_path):
    report, exc = _mixed_case(tmp_path)
    manifest = _manifest(report, exc)
    moved_count = build_tier_report(manifest)
    _lapse(moved_count)[COUNTS] = {"other": 2}
    assert _check(tmp_path, manifest, moved_count)["status"] == "drifted"

    moved_token = build_tier_report(manifest)
    del _lapse(moved_token)[COUNTS]
    _lapse(moved_token)["lapsed"] = [OUTSIDE_CELL]
    assert _check(tmp_path, manifest, moved_token)["status"] == "drifted"
